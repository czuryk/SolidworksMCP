"""
SolidWorks Document Operations
------------------------------
Create, open, save, and manage SolidWorks documents.
"""

import os
import logging
import traceback
from typing import Optional, Dict

import win32com.client
import pythoncom

from ..constants import SwErrors, SwDocumentTypes, SwFileTypes, SwSaveAsOptions
from ..utils import find_template
from .com_utils import app_scope, close_name, com_get, resolve_solidworks_constant, typed

logger = logging.getLogger(__name__)

# Native file extensions by document type (IModelDoc2.GetType): Save As refuses a mismatch (H-01).
DOCUMENT_KINDS = {1: 'a part', 2: 'an assembly', 3: 'a drawing'}
NATIVE_EXTENSIONS = {'.sldprt': 1, '.prtdot': 1, '.sldasm': 2, '.asmdot': 2, '.slddrw': 3, '.drwdot': 3}


def save_in_place(doc) -> Dict:
    """Save an open document to its own file, silently: {ok, errors, warnings, method}.

    Save3 has [in,out] errors/warnings parameters: the typed wrapper needs explicit placeholders and returns a
    tuple (ok, errors, warnings); the dynamic call without VARIANT out parameters raises Type mismatch. Works for
    any open document, not only the active one (restart_solidworks(save_unsaved=true) saves them all).
    """
    from .document_refresh import after_save, before_save
    # A save that changed nothing keeps the record of a part valid.
    before = before_save(doc)
    ok, errors_v, warnings_v, saved_via = False, 0, 0, ""
    md_typed = typed(doc, "IModelDoc2")
    if md_typed is not None:
        try:
            ret = md_typed.Save3(int(SwSaveAsOptions.swSaveAsOptions_Silent), 0, 0)
            if isinstance(ret, tuple):
                ok = bool(ret[0])
                errors_v = ret[1] if len(ret) > 1 else 0
                warnings_v = ret[2] if len(ret) > 2 else 0
            else:
                ok = bool(ret)
            saved_via = "IModelDoc2.Save3(typed)"
        except Exception as e:
            logger.debug(f"Typed Save3 failed: {e}")
    if not ok and not saved_via:
        # Dynamic fallback with VARIANT byref out-params
        try:
            errors = win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
            warnings = win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
            ok = bool(doc.Save3(int(SwSaveAsOptions.swSaveAsOptions_Silent), errors, warnings))
            errors_v = errors.value
            warnings_v = warnings.value
            saved_via = "Save3(dynamic)"
        except Exception as e:
            logger.debug(f"Dynamic Save3 failed: {e}")
    if ok:
        after_save(doc, before)
    return {'ok': ok, 'errors': errors_v, 'warnings': warnings_v, 'method': saved_via}


OPEN_SILENT = 1   # swOpenDocOptions_Silent
# swOpenDocOptions_OverrideDefaultLoadLightweight without LoadLightweight (128): the components of an assembly load
# fully resolved whatever the system option says (OpenDoc6(1 | 64) measured on SW2026).
OPEN_RESOLVED = 64
# swFileLoadWarning_e flags an open reports; the names come from the SolidWorks type library, these few are certain.
LOAD_WARNINGS = {1: 'IdMismatch', 2: 'ReadOnly', 4: 'SharingViolation', 32: 'NeedsRegen', 128: 'AlreadyOpen'}
_load_warning_names = None


def load_warning_names():
    """{bit: name} of swFileLoadWarning_e from swconst (the type library), else the certain few."""
    global _load_warning_names
    if _load_warning_names is None:
        names = dict(LOAD_WARNINGS)
        try:
            from .com_utils import get_constants_module
            module = get_constants_module()
            table = getattr(getattr(module, 'constants', None), '__dict__', {}) if module is not None else {}
            for name, value in table.items():
                if name.startswith('swFileLoadWarning_') and isinstance(value, int) and value > 0 and \
                        not value & (value - 1):
                    names[value] = name.removeprefix('swFileLoadWarning_')
        except Exception:
            pass
        _load_warning_names = names
    return _load_warning_names


# swFileLoadError_e (the type library has no table of them): the values seen and documented.
SAME_NAME_OPEN = 65536
LOAD_ERRORS = {1: 'generic error', 2: 'file not found', 1024: 'invalid file type', 8192: 'future version',
               SAME_NAME_OPEN: 'a document of the same name is already open'}


def load_error_name(value):
    """The swFileLoadError_e flags of value in words."""
    value = int(value or 0)
    names = [name for bit, name in sorted(LOAD_ERRORS.items()) if value & bit]
    return ', '.join(names) or str(value)


def missing_references(app, path, limit=200):
    """[{name, path}] of the files a document refers to that are not on disk (ISldWorks.GetDocumentDependencies2,
    every level); [] when they cannot be read."""
    try:
        # searchFlag false: the paths the document stores (searching put files of the same name elsewhere there).
        pairs = list(app.GetDocumentDependencies2(str(path), True, False, False) or [])
    except Exception:
        return []
    found, seen = [], set()
    for name, where in zip(pairs[0::2], pairs[1::2]):
        where = str(where or '')
        if not where or where.lower() in seen:
            continue
        seen.add(where.lower())
        if not os.path.isfile(where):
            found.append({'name': str(name or ''), 'path': where})
        if len(found) >= limit:
            break
    return found


def load_warnings(value):
    """The names of the swFileLoadWarning_e flags set in value (an unknown flag by its number)."""
    value = int(value or 0)
    if not value:
        return []
    names = load_warning_names()
    found = [name for bit, name in sorted(names.items()) if value & bit]
    rest = value & ~sum(bit for bit in names if value & bit)
    return found + ([str(rest)] if rest else [])


class DocumentOperations:
    """
    Mixin class for document operations

    Requires parent class to have:
    - self._sw_app: SolidWorks application object
    - self.is_connected: Connection status property
    - self.connect(): Connection method
    - self._result(): Result factory method
    - self._units: UnitConverter instance
    """

    def _resolve_document_template(self, document_type):
        """Resolve configured, discovered, or SOLIDWORKS-default template."""
        kind = str(document_type).lower()
        attributes = {
            "part": "part_template",
            "assembly": "assembly_template",
            "drawing": "drawing_template",
        }
        preference_names = {
            "part": "swDefaultTemplatePart",
            "assembly": "swDefaultTemplateAssembly",
            "drawing": "swDefaultTemplateDrawing",
        }
        if kind not in attributes:
            return None, "unsupported"
        configured = str(getattr(
            self._config, attributes[kind], "auto") or "auto")
        if configured.lower() != "auto":
            path = os.path.abspath(configured)
            return (path, "mcp_config") if os.path.isfile(path) else (
                None, "configured_path_missing")
        discovered = find_template(kind)
        if discovered and os.path.isfile(discovered):
            return os.path.abspath(discovered), "filesystem_discovery"
        try:
            preference = resolve_solidworks_constant(preference_names[kind])
            native_default = str(com_get(
                self._sw_app, "GetUserPreferenceStringValue", preference,
                default="") or "")
            if native_default and os.path.isfile(native_default):
                return os.path.abspath(native_default), "solidworks_user_preference"
        except (LookupError, OSError):
            pass
        return None, "not_configured"

    def _create_from_template(self, document_type):
        template, source = self._resolve_document_template(document_type)
        if not template:
            return None, self._error(
                "CAPABILITY_UNAVAILABLE",
                f"No valid {document_type} template is configured",
                recoverable=True,
                recommended_actions=[
                    "Set the default template in SOLIDWORKS System Options, "
                    "or configure its absolute path in solidworks_mcp/config.json."],
                details={"document_type": document_type,
                         "template_source": source})
        doc = self._sw_app.NewDocument(template, 0, 0, 0)
        if doc is None:
            return None, self._error(
                "COM_MEMBER_MISMATCH",
                f"SOLIDWORKS rejected the {document_type} template",
                recoverable=True,
                details={"template": template, "template_source": source})
        return doc, {"template": template, "template_source": source}

    def create_new_part(self) -> Dict:
        """
        Create a new part document

        Returns:
            Result dictionary with document info
        """
        try:
            if not self.is_connected:
                r = self.connect()
                if not r["success"]:
                    return r

            doc, template_info = self._create_from_template("part")
            if doc is None:
                return template_info

            # Set view
            try:
                doc.ShowNamedView2("*Isometric", 7)
                doc.ViewZoomtofit2()
            except:
                pass

            title = self._get_doc_title(doc)

            return self._result(True, f"Created part: {title}",
                              SwErrors.swSuccess,
                              {"name": title, "type": "Part",
                               **template_info})

        except Exception as e:
            logger.error(f"Create part error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFileLoadError)

    def create_new_assembly(self) -> Dict:
        """
        Create a new assembly document

        Returns:
            Result dictionary with document info
        """
        try:
            if not self.is_connected:
                r = self.connect()
                if not r["success"]:
                    return r

            doc, template_info = self._create_from_template("assembly")
            if doc is None:
                return template_info

            try:
                doc.ShowNamedView2("*Isometric", 7)
                doc.ViewZoomtofit2()
            except:
                pass

            title = self._get_doc_title(doc)

            return self._result(True, f"Created assembly: {title}",
                              SwErrors.swSuccess,
                              {"name": title, "type": "Assembly",
                               **template_info})

        except Exception as e:
            logger.error(f"Create assembly error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFileLoadError)

    def create_new_drawing(self, paper_size: str = "A4") -> Dict:
        """
        Create a new drawing document

        Args:
            paper_size: Paper size (A4, A3, A2, A1, Letter)

        Returns:
            Result dictionary with document info
        """
        try:
            if not self.is_connected:
                r = self.connect()
                if not r["success"]:
                    return r

            doc, template_info = self._create_from_template("drawing")
            if doc is None:
                return template_info

            title = self._get_doc_title(doc)

            return self._result(True, f"Created drawing: {title}",
                              SwErrors.swSuccess,
                              {"name": title, "type": "Drawing",
                               "paper_size": paper_size, **template_info})

        except Exception as e:
            logger.error(f"Create drawing error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFileLoadError)

    def open_document(self, filepath: str, options: int = None, external_references: str = 'skip') -> Dict:
        """
        Open an existing document

        Args:
            filepath: Path to SolidWorks file
            options: swOpenDocOptions_e flags for OpenDoc6 (1 = silent: errors are returned, not shown in
                dialogs; restart_solidworks reopens documents that way). Default: silent unless
                external_references is "ask".
            external_references: "skip" (default) opens silently and leaves referenced documents closed (no "Open
                External Referenced documents" dialog, which waited for a person on the car body); "load" opens
                silently with the referenced documents in memory (OpenDoc7); "ask" shows the SolidWorks dialogs as
                before.

        Returns:
            Result dictionary
        """
        try:
            if external_references not in ('skip', 'load', 'ask'):
                return self._error('INVALID_ARGUMENT', 'external_references is skip, load or ask')
            if options is None:
                options = 0 if external_references == 'ask' else OPEN_SILENT
            if not self.is_connected:
                r = self.connect()
                if not r["success"]:
                    return r

            if not os.path.exists(filepath):
                return self._result(False, f"File not found: {filepath}",
                                  SwErrors.swFileNotFoundError)

            # Determine document type from extension
            ext = os.path.splitext(filepath)[1].lower()
            if ext == '.sldasm' and external_references != 'ask':
                options = int(options) | OPEN_RESOLVED
            type_map = {
                ".sldprt": SwDocumentTypes.swDocPART,
                ".sldasm": SwDocumentTypes.swDocASSEMBLY,
                ".slddrw": SwDocumentTypes.swDocDRAWING,
            }
            doc_type = type_map.get(ext, SwDocumentTypes.swDocPART)

            if external_references != 'ask':
                from .same_name import refusal, taken_by_open
                others = taken_by_open(self, filepath)
                if others:
                    told, details = refusal(self, others, os.path.basename(filepath))
                    return self._error('DOCUMENT_NAME_TAKEN', told, details=details)

            # Open document
            errors = win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
            warnings = win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)

            if external_references == 'load':
                app = typed(self._sw_app, 'ISldWorks')
                spec = typed(app.GetOpenDocSpec(filepath), 'IDocumentSpecification')
                spec.DocumentType = int(doc_type)
                spec.Silent = True
                spec.LoadExternalReferencesInMemory = True
                doc = app.OpenDoc7(spec)
                errors.value, warnings.value = int(spec.Error or 0), int(spec.Warning or 0)
            else:
                doc = self._sw_app.OpenDoc6(filepath, int(doc_type), int(options), "", errors, warnings)

            if doc is None and errors.value != 0:
                # MCP check of 6.46.0rc58: an assembly whose part file is missing answered error 2 and still stood
                # open (changed) in SolidWorks; a document that is open is opened, with its load errors named.
                doc = self.open_document_at(filepath)
            load_errors = None
            if doc is not None and errors.value != 0:
                missing = missing_references(self._sw_app, filepath)
                load_errors = {'error_code': int(errors.value), 'error_name': load_error_name(errors.value),
                               **({'missing_references': missing[:64]} if missing else {})}
            if doc is None and int(errors.value) & SAME_NAME_OPEN:
                from .same_name import taken, to_close
                others = taken(self, [filepath])
                if others:
                    return self._error(
                        'DOCUMENT_NAME_TAKEN', f"{os.path.basename(filepath)} was not opened: {others[0]['open']} has the same "
                        'file name and is open, and SolidWorks opens one document of a name. Close that one first',
                        details={'documents': others[:12], 'close': to_close(self, others), 'error_code': int(errors.value)})
            if doc is None:
                # Say which referenced files are missing (a subassembly
                # that names the parts of a STEP by their first names: 'Failed to open (error 2)' and nothing else).
                missing = missing_references(self._sw_app, filepath)
                result = self._result(False, f"Failed to open (error {errors.value}: "
                                             f"{load_error_name(errors.value)})" +
                                      (f"; {len(missing)} referenced file(s) not found: " +
                                       ', '.join(os.path.basename(item['path']) for item in missing[:6])
                                       if missing else ''),
                                      SwErrors.swFileLoadError)
                if isinstance(result, dict):
                    result.setdefault('data', {}).update(
                        error_code=int(errors.value), error_name=load_error_name(errors.value),
                        **({'missing_references': missing[:64]} if missing else {}),
                        **({'warnings': load_warnings(warnings.value)} if warnings.value else {}))
                return result
            open_warnings = load_warnings(warnings.value)

            title = self._get_doc_title(doc)

            # OpenDoc6 can return an already loaded document without activating
            # it. Subsequent tools operate on ActiveDoc, so verify the target.
            requested=os.path.normcase(os.path.abspath(filepath))
            active=self._sw_app.ActiveDoc
            active_path=self._get_doc_path(active) if active is not None else ''
            activation_status=0
            if not active_path or os.path.normcase(os.path.abspath(active_path))!=requested:
                # The full path, as SolidWorks spells it, names this one of two open documents of one name.
                activated,activation_status=typed(self._sw_app,'ISldWorks').ActivateDoc3(
                    self._get_doc_path(doc) or os.path.basename(filepath),False,
                    resolve_solidworks_constant('swDontRebuildActiveDoc'),0)
                active=self._sw_app.ActiveDoc
                active_path=self._get_doc_path(active) if active is not None else ''
                if activated is None or not active_path or os.path.normcase(os.path.abspath(active_path))!=requested:
                    return self._error('DOCUMENT_ACTIVATION_FAILED',
                        'The opened file did not become the active document',
                        details={'requested_path':filepath,'active_path':active_path,
                                 'activation_status':activation_status})

            missing = (load_errors or {}).get('missing_references') or []
            message = f"Opened: {title}" + (
                f"; {len(missing)} referenced file(s) not found, their components hold no bodies: " +
                ', '.join(os.path.basename(item['path']) for item in missing[:6]) if missing else
                f" with load error {load_errors['error_code']} ({load_errors['error_name']})" if load_errors else '')
            other_files = []
            if ext == '.sldasm':
                # Opened by hand beside a document of the same name and saved, it refers to that folder for good.
                from .same_name import loaded_files, mixed_text, mixed_up, needed
                other_files = mixed_up(loaded_files(active), needed(filepath))
                if other_files:
                    message += '. ' + mixed_text(other_files)
            return self._result(True, message,
                              SwErrors.swSuccess,
                              {"name": title, "path": filepath,
                               **({"warnings": [{'code': 'COMPONENT_OTHER_FILE', 'documents': other_files[:12]}]}
                                  if other_files else {}),
                               "active_document_verified":True,
                               "activation_status":activation_status,
                               "external_references": external_references,
                               **({"open_warnings": open_warnings} if open_warnings else {}),
                               **({"load_errors": load_errors} if load_errors else {})})

        except Exception as e:
            logger.error(f"Open document error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFileLoadError)

    def save_document(self, filepath: str = None) -> Dict:
        """
        Save the active document
        FIXED v4.1: Use doc.SaveAs() as primary method (avoids COM type mismatch
        with Extension.SaveAs where None parameter fails in SW 2025).

        Args:
            filepath: Path to save (None = save in place)

        Returns:
            Result dictionary
        """
        try:
            doc, err = self.get_active_doc()
            if err:
                return err

            if filepath:
                # Ensure absolute path
                filepath = os.path.abspath(filepath)
                # A part was about to be saved under the path of an
                # assembly (the active document was not the one the caller meant).
                refused = self._save_as_refusal(doc, filepath)
                if refused is not None:
                    return refused

                # Ensure directory exists
                dir_path = os.path.dirname(filepath)
                if dir_path and not os.path.exists(dir_path):
                    os.makedirs(dir_path)

                saved = False
                method_used = ""

                # Method 1: doc.SaveAs (simplest, most reliable for SW 2025)
                try:
                    result = doc.SaveAs(filepath)
                    if result:
                        saved = True
                        method_used = "SaveAs"
                except Exception as e:
                    logger.debug(f"doc.SaveAs failed: {e}")

                # Method 2: Extension.SaveAs with proper VARIANT null dispatch
                if not saved:
                    try:
                        empty_export = win32com.client.VARIANT(pythoncom.VT_DISPATCH, None)
                        errors = win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
                        warnings = win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)

                        result = doc.Extension.SaveAs(
                            filepath, 0, 0, empty_export, errors, warnings
                        )
                        if result and errors.value == 0:
                            saved = True
                            method_used = "Extension.SaveAs"
                    except Exception as e:
                        logger.debug(f"Extension.SaveAs failed: {e}")

                # Method 3: Extension.SaveAs2
                if not saved:
                    try:
                        errors = win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
                        warnings = win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)

                        result = doc.Extension.SaveAs2(
                            filepath, 0, 0, None, "", False, errors, warnings
                        )
                        if result:
                            saved = True
                            method_used = "Extension.SaveAs2"
                    except Exception as e:
                        logger.debug(f"Extension.SaveAs2 failed: {e}")

                if not saved:
                    return self._result(False, "Save failed - all methods attempted",
                                      SwErrors.swFileSaveError)

                return self._result(True, f"Saved: {filepath} [{method_used}]",
                                  SwErrors.swSuccess,
                                  {"path": filepath, "method": method_used,
                                   "document": self._get_doc_title(doc)})
            else:
                # Save in place (save_in_place explains the Save3 out-parameters).
                saved = save_in_place(doc)
                ok, errors_v, warnings_v = saved['ok'], saved['errors'], saved['warnings']
                saved_via = saved['method']

                if not ok:
                    return self._result(False,
                        f"Save failed (errors={errors_v}, warnings={warnings_v})",
                        SwErrors.swFileSaveError,
                        {"errors": errors_v, "warnings": warnings_v})

                path = self._get_doc_path(doc)
                return self._result(True, f"Saved: {path}",
                                  SwErrors.swSuccess,
                                  {"path": path, "method": saved_via, "document": self._get_doc_title(doc),
                                   "errors": errors_v, "warnings": warnings_v})

        except Exception as e:
            logger.error(f"Save error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swFileSaveError)

    def _save_as_refusal(self, doc, filepath):
        """INVALID_TARGET when Save As would write the wrong kind of file or over another open document (H-01).

        A native extension must match the document type: a part saved as .SLDASM was what save_document did when a
        part was active and the caller meant the assembly. A filepath that is the file of another open document
        would overwrite it. Other extensions (STEP, STL, ...) export as before.
        """
        kind = int(com_get(doc, 'GetType', default=0) or 0)
        title = str(self._get_doc_title(doc) or '')
        extension = os.path.splitext(filepath)[1].lower()
        wanted = NATIVE_EXTENSIONS.get(extension)
        if wanted is not None and kind in DOCUMENT_KINDS and wanted != kind:
            return self._error(
                'INVALID_TARGET',
                f'Nothing saved: filepath has the extension of {DOCUMENT_KINDS[wanted]} ({extension}) but the '
                f'document to save, {title}, is {DOCUMENT_KINDS[kind]}. To save another open document pass its '
                f'document_path (save_document saves it in place)',
                details={'filepath': filepath, 'document': title, 'document_type': DOCUMENT_KINDS[kind],
                         'expected_extensions': [ext for ext, value in NATIVE_EXTENSIONS.items() if value == kind]})
        own = os.path.normcase(os.path.abspath(str(self._get_doc_path(doc) or '') or '?'))
        target = os.path.normcase(filepath)
        if target != own:
            other = self.open_document_at(filepath)
            if other is not None:
                return self._error(
                    'INVALID_TARGET',
                    f'Nothing saved: filepath is the file of another open document, '
                    f'{self._get_doc_title(other)}; Save As of {title} would overwrite it. To save that document '
                    f'pass document_path={filepath}',
                    details={'filepath': filepath, 'document': title,
                             'open_document': str(self._get_doc_title(other) or '')})
        return None

    def open_document_at(self, document_path):
        """The open document of a path (in its own window or loaded by an assembly or drawing), or None.

        Paths compare canonically (case and separators): SolidWorks reports a document under the spelling it was
        opened with.
        """
        app = self._sw_app
        if app is None or not document_path:
            return None
        wanted = os.path.normcase(os.path.abspath(str(document_path)))
        found = None
        with app_scope(app):
            try:
                documents = list(com_get(app, 'GetDocuments', default=None) or [])
            except Exception:
                documents = []
            for doc in documents:
                path = str(self._get_doc_path(doc) or '')
                if path and os.path.normcase(os.path.abspath(path)) == wanted:
                    found = doc
                    break
            documents = doc = None      # let go in here too: after the scope each of them costs a call of its own
        if found is not None:
            return found
        try:
            found = typed(app, 'ISldWorks').GetOpenDocumentByName(str(document_path))
        except Exception:
            found = None
        if found is not None:
            path = str(self._get_doc_path(found) or '')
            if path and os.path.normcase(os.path.abspath(path)) == wanted:
                return found
        return None

    def _open_document_names(self):
        """[{title, path}] of the open documents, for an answer that names them."""
        with app_scope(self._sw_app):
            try:
                documents = list(com_get(self._sw_app, 'GetDocuments', default=None) or [])
            except Exception:
                return []
            return [{'title': str(self._get_doc_title(doc) or ''), 'path': str(self._get_doc_path(doc) or '') or None}
                    for doc in documents]

    def _keep_active(self, path, title):
        """{'active_document': ...} once the document of path (or title) is active again after a close of another one,
        {'active_restore_error': ...} when SolidWorks keeps another document active."""
        current = self._sw_app.ActiveDoc
        same = lambda doc: doc is not None and (
            os.path.normcase(os.path.abspath(str(self._get_doc_path(doc) or '') or '?')) ==
            os.path.normcase(os.path.abspath(path)) if path else str(self._get_doc_title(doc) or '') == title)
        if not same(current):
            try:
                typed(self._sw_app, 'ISldWorks').ActivateDoc3(path or title, False,
                                                              resolve_solidworks_constant('swDontRebuildActiveDoc'), 0)
            except Exception as exc:
                return {'active_restore_error': str(exc)[:200]}
            current = self._sw_app.ActiveDoc
        if same(current):
            return {'active_document': path or title}
        return {'active_restore_error': 'SolidWorks kept another document active',
                'active_document': str(self._get_doc_path(current) or self._get_doc_title(current) or '')
                if current is not None else None}

    def close_document(self, save: bool = False, document_path: str = None) -> Dict:
        """
        Close the active document, or the open document of document_path.

        close_document(document_path=A) closed the active document B and
        reported "Closed: B" (unsaved changes of B lost). The document of document_path is now found by its path and
        never activated; a path that is not open is refused (DOCUMENT_NOT_OPEN). The answer names the document
        closed, whether it had unsaved changes (was_dirty) and whether they were discarded. A failed save leaves
        the document open.

        Args:
            save: Save before closing
            document_path: Absolute path of the open document to close (default: the active document)

        Returns:
            Result dictionary
        """
        try:
            if document_path is not None:
                if not isinstance(document_path, str) or not os.path.isabs(document_path):
                    return self._error('INVALID_PATH', 'document_path must be an absolute path; nothing was closed',
                                       details={'argument': 'document_path', 'document_path': document_path})
                if not self.is_connected:
                    connected = self.connect()
                    if not connected.get('success'):
                        return connected
                doc = self.open_document_at(document_path)
                if doc is None:
                    return self._error('DOCUMENT_NOT_OPEN', f'Nothing was closed: {document_path} is not open',
                                       details={'document_path': document_path,
                                                'open_documents': self._open_document_names()})
            else:
                doc, err = self.get_active_doc()
                if err:
                    return self._result(True, "No document to close")

            title = self._get_doc_title(doc)
            path = str(self._get_doc_path(doc) or '')
            was_dirty = bool(com_get(doc, 'GetSaveFlag', default=False))
            active = self._sw_app.ActiveDoc
            active_path = str(self._get_doc_path(active) or '') if active is not None else ''
            was_active = active is not None and (
                os.path.normcase(os.path.abspath(active_path)) == os.path.normcase(os.path.abspath(path))
                if path and active_path else str(self._get_doc_title(active) or '') == str(title or ''))

            saved = False
            if save and was_dirty:
                if not path:
                    return self._error('DOCUMENT_UNSAVED', f'Not closed: {title} was never saved, so save=true has no '
                                       'file to write; save_document(filepath=...) first, or close with save=false',
                                       details={'document': title})
                # save_in_place: raw doc.Save3(0,0,0) mishandles the [in,out] errors/warnings params (SW2026).
                outcome = save_in_place(doc)
                if not outcome['ok'] or bool(com_get(doc, 'GetSaveFlag', default=False)):
                    return self._error('SAVE_FAILED', f'Not closed: saving {title} failed, its changes are still open',
                                       details={'document': title, 'path': path, 'errors': outcome.get('errors'),
                                                'warnings': outcome.get('warnings')})
                saved = True

            # CloseDoc by path: by title it closed another open document of the same file name (live 18.12).
            self._sw_app.CloseDoc(close_name(doc, title))
            data = {"document": title, "path": path or None, "was_active": bool(was_active),
                    "was_dirty": was_dirty, "saved": saved,
                    "discarded_unsaved_changes": bool(was_dirty and not saved)}
            if active is not None and not was_active:
                # Live 18.12.2026 (probe p3): CloseDoc of a document that is not active left another one active (the
                # next window), not the one that was. The document that was active is made active again.
                data.update(self._keep_active(active_path, str(self._get_doc_title(active) or '')))
            message = f"Closed: {title}"
            if path:
                still = self.open_document_at(path)
                if still is not None and com_get(still, 'Visible', default=False):
                    return self._error('CLOSE_FAILED', f'{title} is still open after CloseDoc',
                                       details={**data, 'discarded_unsaved_changes': False})
                if still is not None:
                    # Its window is closed; an open assembly or drawing that uses it keeps it in memory.
                    data["still_loaded"] = True
                    message += " (its window; an open assembly or drawing keeps it loaded)"
            if data["discarded_unsaved_changes"]:
                message += "; its unsaved changes were discarded (save=false)"
            return self._result(True, message, SwErrors.swSuccess, data)

        except Exception as e:
            logger.error(f"Close error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swUnknownError)

    def get_document_info(self) -> Dict:
        """
        Get information about the active document.
        FIXED v5.0: GetType is a PROPERTY (int) in SW 2025/2026 dynamic COM -
        calling it as doc.GetType() raised "'int' object is not callable".
        All member access now goes through com_get().

        Returns:
            Result dictionary with document details
        """
        try:
            doc, err = self.get_active_doc()
            if err:
                return err

            type_names = {
                0: "None",
                1: "Part",
                2: "Assembly",
                3: "Drawing"
            }

            doc_type = com_get(doc, "GetType", default=-1)
            title = self._get_doc_title(doc)
            path = self._get_doc_path(doc)

            info = {
                "title": title,
                "path": path if path else "Not saved",
                "type": type_names.get(doc_type, "Unknown"),
                "type_code": doc_type,
            }

            # Extra diagnostics (best effort)
            try:
                info["feature_count"] = com_get(
                    doc, "GetFeatureCount", default=None)
            except Exception:
                pass
            try:
                active_sketch = doc.SketchManager.ActiveSketch
                info["has_active_sketch"] = active_sketch is not None
            except Exception:
                info["has_active_sketch"] = None
            if doc_type == int(SwDocumentTypes.swDocPART):
                try:
                    from .com_lists import solid_body_count
                    from .com_utils import read_scope
                    with read_scope(self):
                        info["solid_body_count"] = solid_body_count(doc)        # hidden ones too
                except Exception:
                    info["solid_body_count"] = None

            return self._result(True, f"{title} ({info['type']})",
                              SwErrors.swSuccess, info)

        except Exception as e:
            logger.error(f"Get info error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swUnknownError)

    def list_open_documents(self) -> Dict:
        """
        List all open documents

        Returns:
            Result dictionary with document list
        """
        try:
            if not self.is_connected:
                r = self.connect()
                if not r["success"]:
                    return r

            docs = []

            with app_scope(self._sw_app):
                # GetFirstDocument is a PROPERTY in SW 2025 COM, not a method.
                # Calling it as a method raises DISP_E_MEMBERNOTFOUND
                # (-2147352573, "Member not found").
                try:
                    doc = self._sw_app.GetFirstDocument
                except AttributeError:
                    doc = self._sw_app.GetFirstDocument()

                while doc:
                    try:
                        # GetTitle / GetType are properties in SW 2025
                        title = doc.GetTitle
                        try:
                            doc_type = doc.GetType
                        except:
                            doc_type = doc.GetType()

                        type_names = {1: "Part", 2: "Assembly", 3: "Drawing"}

                        docs.append({
                            "title": title,
                            "type": type_names.get(doc_type, "Unknown")
                        })
                    except:
                        pass

                    # GetNext is a PROPERTY in SW 2025 COM
                    try:
                        doc = doc.GetNext
                    except:
                        break

            return self._result(True, f"{len(docs)} document(s) open",
                              SwErrors.swSuccess, {"documents": docs})

        except Exception as e:
            logger.error(f"List documents error: {e}\n{traceback.format_exc()}")
            return self._result(False, f"Error: {e}", SwErrors.swUnknownError)
