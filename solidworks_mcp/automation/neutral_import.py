"""import_file: a STEP, IGES or Parasolid file opened as a new part, with the kernel diagnosis of its bodies (finishing
pass 6.46.0rc28).

Probed on SW2026 SP2.1 (13.12.2026, %TEMP%\\sw-mcp-finish\\probes\\i1a_files.py, i1b_import.py): ISldWorks.LoadFile4(path,
"r", ISldWorks.GetImportFileData(path), 0) opened STEP, IGES and Parasolid files of a box and a pin in 0.7-1.0 s with
no window, volumes exact. With 3D Interconnect on (swMultiCAD_Enable3DInterconnect, the user's setting) STEP and IGES
came in as one linked MBimport feature (a reference to the source file); with it off as BaseBody features, the body
names of the STEP kept (Box[1], Pin[1]); Parasolid always as BaseBody (Imported1, Imported2). The option "run import
diagnostics" (swImportNeutralRunDiagnostics) was on and clean files raised no prompt. LoadFile4 of a .stl path that did
not exist created an empty document and never returned (SolidWorks idle, no dialog, other COM clients served): the
path is checked before the call, and meshes are not imported (reference meshes are read without SolidWorks:
probe_reference, compare_mesh). During the call a watcher closes a modal dialog of SolidWorks that stays open (an
import diagnostics prompt on a faulty file has not been seen and would otherwise block the call).
"""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path

from ..shape_program import ProgramError
from .com_utils import com_get, detect_modal_dialog, is_rpc_disconnect, read_scope, typed

FORMATS = {'.step': 'step', '.stp': 'step', '.igs': 'iges', '.iges': 'iges', '.x_t': 'parasolid', '.x_b': 'parasolid'}
MESHES = {'.stl', '.obj', '.3mf', '.ply', '.wrl', '.vrml', '.off'}
INTERCONNECT = 'swMultiCAD_Enable3DInterconnect'
DIAGNOSTICS = 'swImportNeutralRunDiagnostics'
DIALOG_PATIENCE_SEC = 10.0
WATCH_STEP_SEC = 0.5
FAULT_DETAILS = 20


class DialogWatch:
    """A thread that closes a dialog of SolidWorks blocking its main window longer than DIALOG_PATIENCE_SEC during the
    import (WM_CLOSE: the Cancel of a message box) and records it. It lists top-level windows only (no control of
    another process is asked for its text: the full detect_modal_dialog doing that during the import of the probes
    held every call of the server about 45 s); a progress window of the import is never closed."""

    def __init__(self, patience=DIALOG_PATIENCE_SEC):
        self.patience, self.closed, self.seen = patience, [], []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name='import-dialog-watch', daemon=True)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        self._thread.join(2.)
        return False

    def _run(self):
        first = {}
        while not self._stop.is_set():
            try:
                blocked = bool(detect_modal_dialog(include_controls=False).get('modal'))
                windows = solidworks_dialogs() if blocked else []
            except Exception:
                windows = []
            now = time.perf_counter()
            for hwnd, title in windows:
                if title not in self.seen:
                    self.seen.append(title)
                if 'progress' in title.lower():
                    continue
                first.setdefault(hwnd, now)
                if now - first[hwnd] >= self.patience:
                    self._close(hwnd, title)
                    first.pop(hwnd, None)
            self._stop.wait(WATCH_STEP_SEC)

    def _close(self, hwnd, title):
        try:
            import win32con
            import win32gui
            win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
            self.closed.append({'title': title, 'hwnd': int(hwnd)})
        except Exception as exc:
            self.closed.append({'title': title, 'error': str(exc)[:160]})


def solidworks_dialogs():
    """[(hwnd, title)] of the visible top-level dialog windows (#32770) of SLDWORKS.exe."""
    import win32gui
    import win32process
    from .com_utils import _exe_name_for_pid
    found, owners = [], {}

    def collect(hwnd, _):
        if win32gui.IsWindowVisible(hwnd) and win32gui.GetClassName(hwnd) == '#32770':
            pid = win32process.GetWindowThreadProcessId(hwnd)[1]
            if pid not in owners:
                owners[pid] = _exe_name_for_pid(pid)
            if owners[pid] == 'sldworks.exe':
                found.append((hwnd, win32gui.GetWindowText(hwnd)))
        return True
    win32gui.EnumWindows(collect, None)
    return found


def check_source(path):
    """(Path, format) of an importable file, or ProgramError: an absolute path to an existing STEP, IGES or Parasolid
    file (LoadFile4 of a missing path hung SolidWorks' answer for good)."""
    if not isinstance(path, str) or not path or not Path(path).is_absolute():
        raise ProgramError('INVALID_PATH', 'path is the absolute path of a STEP, IGES or Parasolid file')
    source = Path(path)
    suffix = source.suffix.lower()
    if suffix in MESHES:
        raise ProgramError('MESH_IMPORT_NOT_SUPPORTED', 'A mesh is not imported into SolidWorks here: probe_reference '
                           'measures it and compare_mesh compares the built bodies with it, both without SolidWorks',
                           path=path)
    if suffix not in FORMATS:
        raise ProgramError('FORMAT_NOT_SUPPORTED', 'import_file opens STEP (.step, .stp), IGES (.igs, .iges) and '
                           'Parasolid (.x_t, .x_b) files', path=path, suffix=suffix)
    if not source.is_file() or source.stat().st_size == 0:
        raise ProgramError('FILE_NOT_FOUND', 'No such file (or it is empty): ' + path, path=path)
    return source, FORMATS[suffix]


def describe_bodies(automation, doc):
    """Solid bodies with volume, faces and kernel faults; sheet bodies by name. Typed wrappers only: com_get on the
    dynamic objects of a fresh import cost 4.6 s for two bodies (probe i4)."""
    from .model_inspection import FAULT_CODES
    part = typed(doc, 'IPartDoc')
    solids, faults = [], []
    for body in list(part.GetBodies2(0, False) or []) if part is not None else []:
        item = typed(body, 'IBody2')
        name = str(item.Name)
        report = typed(item.Check3, 'IFaultEntity') if not callable(item.Check3) else typed(item.Check3(),
                                                                                              'IFaultEntity')
        count = int(report.Count) if report is not None else 0
        solids.append({'name': name, 'volume_mm3': round(float(item.GetMassProperties(1.0)[3]) * 1e9, 4),
                       'faces': int(item.GetFaceCount()), 'faults': count})
        if count:
            codes = []
            for index in range(min(count, 8)):
                try:
                    label = FAULT_CODES.get(int(report.ErrorCode(index)), 'code')
                except Exception:
                    continue
                if label not in codes:
                    codes.append(label)
            faults.append({'body': name, 'count': count, 'codes': codes})
    sheets = [str(typed(body, 'IBody2').Name) for body in list(part.GetBodies2(1, False) or [])] \
        if part is not None else []
    return solids, sheets, faults


def tree_tail(doc, limit=12):
    """[name, type] of the features after the origin (what the import made). Typed IFeature: com_get on the dynamic
    features of a fresh import took 35 s for eleven of them (probe i4)."""
    found = []
    feature = typed(doc, 'IModelDoc2').FirstFeature()
    while feature is not None and len(found) < 400:
        item = typed(feature, 'IFeature')
        found.append([str(item.Name), str(item.GetTypeName2())])
        feature = item.GetNextFeature()
    names = [kind for _, kind in found]
    start = names.index('OriginProfileFeature') + 1 if 'OriginProfileFeature' in names else 0
    return found[start:start + limit]


def import_neutral(automation, path, interconnect=False, save_as=None):
    """Open a neutral CAD file as a new part (see the module text); the answer of import_file."""
    from .export_options import PreferenceScope
    source, kind = check_source(path)
    if save_as is not None:
        if not isinstance(save_as, str) or not Path(save_as).is_absolute() or \
                Path(save_as).suffix.lower() not in ('.sldprt', '.sldasm'):
            raise ProgramError('INVALID_PATH', 'save_as is a new absolute .SLDPRT path (.SLDASM for a STEP that holds an '
                               'assembly)')
        if Path(save_as).exists():
            raise ProgramError('OUTPUT_EXISTS', 'save_as names an existing file: give a new path', path=save_as)
    if not isinstance(interconnect, bool):
        raise ProgramError('INVALID_ARGUMENT', 'interconnect is true (a part linked to the file) or false')
    app = typed(automation.app, 'ISldWorks')
    started = time.perf_counter()
    scope = PreferenceScope(automation.app, 'import')
    options = {}
    try:
        # Import diagnostics of SolidWorks itself kept every call after a 2-file import of the probes waiting about
        # 45 s (the first COM read after LoadFile4 returned only then): it is off for the call, the kernel check below
        # diagnoses the bodies instead.
        scope.apply({INTERCONNECT: bool(interconnect), DIAGNOSTICS: False})
        options.update({INTERCONNECT: bool(interconnect), DIAGNOSTICS: False})
        data = app.GetImportFileData(str(source))
        with DialogWatch() as watch:
            answer = app.LoadFile4(str(source), 'r', data, 0)
    finally:
        restored = scope.restore()
    doc, errors = answer if isinstance(answer, tuple) else (answer, None)
    seconds = round(time.perf_counter() - started, 3)
    if doc is None:
        raise ProgramError('IMPORT_FAILED', 'SolidWorks opened nothing from ' + str(source), path=str(source),
                           errors=errors, dialogs_closed=watch.closed)
    doc = typed(doc, 'IModelDoc2')
    try:
        title = str(com_get(doc, 'GetTitle'))
    except Exception as exc:
        if is_rpc_disconnect(exc):
            raise
        title = None
    try:
        if int(com_get(doc, 'GetType', default=1) or 1) == 2:
            # A STEP of an assembly opens as an assembly.
            return _describe_assembly_import(automation, doc, source, kind, seconds, errors, options, restored, watch,
                                             save_as)
        return _describe_import(automation, doc, source, kind, seconds, errors, interconnect, options, restored, watch,
                                save_as)
    except ProgramError:
        raise
    except Exception as exc:
        if is_rpc_disconnect(exc):
            raise
        # The review of 6.46.0rc28: the part SolidWorks opened stays open; the failure names it, so the next call can
        # save or close it instead of finding an unnamed document.
        raise ProgramError('IMPORT_FAILED', f'{source.name} was opened as {title or "a new part"}, but describing or '
                           f'saving it failed: {type(exc).__name__}: {exc}'[:400], path=str(source),
                           document={'title': title, 'open': True}, stage='describe',
                           hint='the imported part is open: save_document keeps it, close_document drops it') from exc


def _describe_assembly_import(automation, doc, source, kind, seconds, errors, options, restored, watch, save_as):
    """The answer of import_neutral when the file held an assembly (describing
    it as a part failed with 'Invalid number of parameters'): its components and parts; save_as (.SLDASM) saves the
    assembly with the parts it references beside it."""
    from .assembly_reading import components
    with read_scope(automation):
        items = components(automation, doc, recursive=True)
        rows = [{'component': str(com_get(item, 'Name2', default='') or ''),
                 'file': str(com_get(item, 'GetPathName', default='') or '')} for item in items[:400]]
    answer = {'document': {'title': str(com_get(doc, 'GetTitle')), 'path': str(com_get(doc, 'GetPathName') or ''),
                           'type': 'assembly'},
              'source': str(source), 'format': kind, 'seconds': seconds, 'errors': errors, 'options_set': options,
              'options_restored': not (restored or {}).get('failed'), 'kind': 'assembly',
              'components': rows[:200], 'component_count': len(items),
              'parts': sorted({row['file'] for row in rows if row['file'].lower().endswith('.sldprt')})[:200]}
    if watch.seen:
        answer['dialogs_seen'] = watch.seen
    if watch.closed:
        answer['dialogs_closed'] = watch.closed
    if save_as is not None:
        target = Path(save_as)
        if target.suffix.lower() != '.sldasm':
            target = target.with_suffix('.SLDASM')
            answer['save_as_changed'] = 'the file holds an assembly: saved as .SLDASM'
        if target.exists():
            raise ProgramError('OUTPUT_EXISTS', 'save_as names an existing file: give a new path', path=str(target))
        # SolidWorks makes no folder: a save_as into a new folder failed for the assembly and every part (MCP check
        # of 6.46.0rc58).
        target.parent.mkdir(parents=True, exist_ok=True)
        import win32com.client
        import win32com.client.dynamic
        import pythoncom
        error = win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
        warning = win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
        empty = win32com.client.VARIANT(pythoncom.VT_DISPATCH, None)
        # The parts of an imported assembly are new documents SolidWorks names in its last folder (a live probe put
        # them in the folder of another project): each is saved beside the assembly first, under its own name, so
        # the assembly refers to them there. Late bound, as save_document does (the typed SaveAs3 returns its out
        # arguments instead of taking them).
        moved, seen = [], set()
        with read_scope(automation):
            models = [com_get(item, 'GetModelDoc2', default=None) for item in components(automation, doc,
                                                                                        recursive=True)]
        for model in models:
            if model is None:
                continue
            current = str(com_get(model, 'GetPathName', default='') or '')
            name = Path(current).name if current else str(com_get(model, 'GetTitle', default='') or '')
            if not name or name.lower() in seen:
                continue
            seen.add(name.lower())
            if not name.lower().endswith(('.sldprt', '.sldasm')):
                name += '.SLDPRT'
            place = target.parent / name
            if place.exists():
                raise ProgramError('OUTPUT_EXISTS', f'{place} exists: save the import into a new folder',
                                   path=str(place))
            part_error = win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
            part_warning = win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
            saved_part = win32com.client.dynamic.Dispatch(model._oleobj_).Extension.SaveAs(
                str(place), 0, 1, empty, part_error, part_warning)
            moved.append({'from': current, 'path': str(place), 'success': bool(saved_part) and place.is_file()})
        extension = win32com.client.dynamic.Dispatch(typed(doc, 'IModelDoc2')._oleobj_).Extension
        done = extension.SaveAs(str(target), 0, 1, empty, error, warning)
        with read_scope(automation):
            parts = sorted({str(com_get(item, 'GetPathName', default='') or '')
                            for item in components(automation, doc, recursive=True)})
        def number(value):
            while hasattr(value, 'value'):
                value = value.value
            try:
                return int(value or 0)
            except (TypeError, ValueError):
                return None
        answer['saved'] = {'path': str(target), 'success': bool(done) and target.is_file(), 'parts_saved': moved,
                           'error': number(error), 'warning': number(warning),
                           'parts': [{'path': path, 'on_disk': Path(path).is_file()} for path in parts[:200]
                                     if path.lower().endswith('.sldprt')]}
        answer['document'] = {'title': str(com_get(doc, 'GetTitle')), 'path': str(com_get(doc, 'GetPathName') or ''),
                              'type': 'assembly'}
        answer['parts'] = [item['path'] for item in answer['saved']['parts']]
        # The components name the files they refer to now, not the names SolidWorks first gave the parts in its last
        # folder (MCP check of 6.46.0rc58).
        now = {item['from'].lower(): item['path'] for item in moved if item.get('success') and item.get('from')}
        for item in answer.get('components') or []:
            item['file'] = now.get(str(item.get('file') or '').lower(), item.get('file'))
    return answer


def _describe_import(automation, doc, source, kind, seconds, errors, interconnect, options, restored, watch, save_as):
    """The answer of import_neutral for the part LoadFile4 opened: bodies, faults, the tree and the save."""
    solids, sheets, faults = describe_bodies(automation, doc)
    answer = {'document': {'title': str(com_get(doc, 'GetTitle')), 'path': str(com_get(doc, 'GetPathName') or '')},
              'source': str(source), 'format': kind, 'seconds': seconds, 'errors': errors,
              'interconnect': bool(interconnect), 'options_set': options,
              'options_restored': not (restored or {}).get('failed'), 'bodies': solids, 'sheets': sheets,
              'features': tree_tail(doc)}
    if watch.seen:
        answer['dialogs_seen'] = watch.seen
    if watch.closed:
        answer['dialogs_closed'] = watch.closed
    if faults:
        answer['kernel_faults'] = faults[:FAULT_DETAILS]
        answer['repair'] = ('execute_python: body_faults(body) names the faulty faces; delete_face(faces, '
                            'mode="patch") repairs one fault per pass; feature_health(bodies=true) checks again')
    if not solids and sheets:
        answer['hint'] = ('only sheet bodies came in: knit(name, sheets, solid=True) in execute_python closes them '
                          'into a solid when they form a closed shell')
    if save_as is not None:
        saved = automation.save_document(save_as)
        answer['saved'] = {'path': save_as, 'success': bool(saved.get('success')),
                           **({'message': saved.get('message')} if not saved.get('success') else {})}
        answer['document'] = {'title': str(com_get(doc, 'GetTitle')), 'path': str(com_get(doc, 'GetPathName') or '')}
    return answer


def fault_words(data):
    """What the kernel says of the imported solid bodies, for the message of the answer."""
    faulty = len(data.get('kernel_faults') or [])
    if faulty:
        return f", kernel faults in {faulty} bod{'y' if faulty == 1 else 'ies'}"
    return ', the kernel check could not be read' if data.get('kernel_unchecked') else ', no kernel faults'


class NeutralImportOperations:
    """import_file (expert tool)."""

    def import_file(self, path, interconnect=False, save_as=None, body=None, units=None):
        from .mesh_import import MESH_FORMATS, import_mesh
        mesh = isinstance(path, str) and Path(path).suffix.lower() in MESH_FORMATS
        try:
            if mesh and interconnect:
                raise ProgramError('INVALID_ARGUMENT', 'interconnect is for STEP and IGES files, not for a mesh',
                                   argument='interconnect')
            if not mesh and (body is not None or units is not None):
                raise ProgramError('INVALID_ARGUMENT', 'body and units are for a mesh (STL, 3MF, OBJ, PLY)',
                                   argument='body' if body is not None else 'units')
            if not self.is_connected:
                connected = self.connect()
                if not connected.get('success'):
                    return connected
            if mesh:
                # A mesh is cleaned and imported silently.
                data = import_mesh(self, path, body, units, save_as)
                cleaning = data['cleaning']
                message = (f"Imported {data['format']} as {data['document']['title']}: "
                           + ', '.join(f'{count} {label} bod{"y" if count == 1 else "ies"}'
                                       for label, count in data['bodies'].items())
                           + f"; {cleaning['facets_out']} facets"
                           + ('' if cleaning['watertight'] else ', open mesh')
                           + (fault_words(data) if data['bodies'].get('solid') else ''))
                return self._result(True, message, data=data)
            data = import_neutral(self, path, interconnect, save_as)
        except ProgramError as exc:
            return self._error(exc.code, str(exc), details=getattr(exc, 'details', {}) or None)
        except Exception as exc:
            if is_rpc_disconnect(exc):
                raise
            return self._error('IMPORT_FAILED', f'{type(exc).__name__}: {exc}'[:400])
        saved = data.get('saved') or {}
        if saved and not saved.get('success'):
            # A save_as that failed is no success (MCP check of 6.46.0rc58): the import stays open unsaved and, for
            # an assembly, its parts carry the names SolidWorks gave them in its last folder.
            return self._error('SAVE_FAILED', f"Imported {data['format']} as {data['document']['title']}, but saving "
                               f"it as {saved.get('path')} failed: it stays open unsaved and active; close it with "
                               'close_document (save=false, no document_path) or save it with save_document(filepath=...)',
                               details=data)
        if data.get('kind') == 'assembly':
            # H-19: an assembly STEP.
            return self._result(True, f"Imported {data['format']} as the assembly {data['document']['title']}: "
                                      f"{data['component_count']} component(s), {len(data['parts'])} part file(s)" +
                                      (f"; saved as {saved['path']}" if saved.get('success') else ''), data=data)
        bodies = len(data['bodies'])
        message = (f"Imported {data['format']} as {data['document']['title']}: {bodies} solid bod"
                   f"{'y' if bodies == 1 else 'ies'}, {len(data['sheets'])} sheet(s)" + fault_words(data))
        return self._result(True, message, data=data)
