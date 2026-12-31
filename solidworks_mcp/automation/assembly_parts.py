"""Parts built by shape programs inside an assembly program: create builds
them before the assembly, an edit rebuilds the ones whose program text or parameters changed (only those), and
revert puts the files of the parts back with the assembly (the set of files the edit changed).

Probed on SW2026 SP2.1 before it was written (12.12.2026, %TEMP%\\sw-mcp-asm\\probes p33, p34):

- Closing an assembly unloads its components (0.1 s). A part edited by its shape program while its assembly is closed,
  and the assembly opened again (open_document, about 1 s, no dialog), shows the new geometry at once.
- While an open assembly holds a part, the part file cannot be replaced (PermissionError), so the shape edit could not
  restore a failed part from its checkpoint: a part is rebuilt with its assembly closed, exactly as a part on its
  own, and a revert replaces the files with the assembly closed.
- A part edited in place while its assembly is open (its window opens; CloseDoc closes the window and the part stays
  loaded) leaves the assembly clean; EditRebuild3 of the assembly marks only the assembly changed, while
  ForceRebuild3(False) marks every part changed (not used).
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
from contextlib import contextmanager
from pathlib import Path

from ..shape_program import ProgramError
from .com_utils import close_name, com_get, read_scope, typed


@contextmanager
def no_restart(automation, reason):
    """While an assembly program builds or rebuilds its parts (its assembly closed meanwhile), the memory guard of a
    shape build does not restart SolidWorks, whatever its limit (half the physical memory, 4-24 GB, by default since
    6.46.0rc52, or SOLIDWORKS_MCP_AUTO_RESTART_ABOVE_GB): shape_service.prepare_build_memory answers
    SOLIDWORKS_AUTO_RESTART_SKIPPED naming the operation, and the report of the part keeps that note with its numbers
    (memory_guard)."""
    previous = getattr(automation, '_hold_restart', None)
    automation._hold_restart = reason
    try:
        yield
    finally:
        automation._hold_restart = previous


def _sha(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as stream:
        for block in iter(lambda: stream.read(1 << 20), b''):
            digest.update(block)
    return digest.hexdigest()


def _sidecar(path):
    return Path(path).with_suffix('.shape.json')


def open_document_of(automation, path):
    """The open document of path (loaded as a component or in its own window), or None."""
    try:
        found = typed(automation.app, 'ISldWorks').GetOpenDocumentByName(str(path))
    except Exception:
        found = None
    return found


def close_document(automation, path):
    """Close the document of path when it is open; True when it was."""
    doc = open_document_of(automation, path)
    if doc is None:
        return False
    automation.app.CloseDoc(close_name(doc))
    return True


def refuse_conflicts(actions):
    """PART_EXISTS before any change for a part file that holds another program or none."""
    conflicts = [item for item in actions if item['action'] == 'conflict']
    if conflicts:
        raise ProgramError('PART_EXISTS', 'The output files of part programs exist and hold another shape program or '
                           'other parameter values: ' + ', '.join(item['file'] for item in conflicts[:8]) +
                           '; choose another output_path or remove the file',
                           parts=[{'component': item['component'], 'path': item['path']} for item in conflicts[:16]])


def _warning_codes(answer):
    found = []
    for item in (answer.get('data') or {}).get('warnings') or []:
        code = item.get('code') if isinstance(item, dict) else None
        if code and code not in found:
            found.append(code)
    return found


GUARD_NOTE_KEYS = ('code', 'before_gb', 'limit_gb', 'limit_source', 'restarted', 'open_documents', 'after_restart_gb',
                   'message')


def _guard_note(answer):
    """The note of the memory guard of a part build with its numbers (6.46.0rc52): the report kept only the code, and
    what SolidWorks held at the restart of 6.46.0rc13 (above 10 GB, the last reading 8.48 GB) was never recorded."""
    for item in (answer.get('data') or {}).get('warnings') or []:
        if isinstance(item, dict) and str(item.get('code') or '').startswith('SOLIDWORKS_AUTO_RESTART'):
            return {key: item[key] for key in GUARD_NOTE_KEYS if key in item}
    return None


def _report_warnings(report, answer):
    """The warning codes of a part answer in its report, and the note of the memory guard with its numbers."""
    warnings = _warning_codes(answer)
    if warnings:
        report['warnings'] = warnings
    guard = _guard_note(answer)
    if guard:
        report['memory_guard'] = guard
    return report


def _failure(code, part, answer, what):
    data = answer.get('data') or {}
    error = data.get('error') or {}
    failure = ProgramError(code, f"{part['component']}: the shape program of {os.path.basename(part['path'])} {what}: "
                           f"{answer.get('error_name')}: {str(answer.get('message') or '')[:300]}",
                           component=part['component'], path=part['path'], part_error=answer.get('error_name'),
                           **({'code_path': part['source_path']} if part.get('source_path') else {}),
                           part_details={key: value for key, value in (error.get('details') or {}).items()
                                         if key in ('component', 'line', 'source_line', 'stage', 'native_error',
                                                    'feature', 'document_restored')},
                           **({'document_restored': error.get('document_restored')}
                              if error.get('document_restored') is not None else {}))
    failure.fix = error.get('fix')      # what resolves the error of the part resolves this one
    return failure


def build_part(automation, part):
    """Build a part program into its new output file (execute_model_code create) and close the part again."""
    started = time.monotonic()
    answer = automation.execute_model_code(code=part['text'], mode='create', output_path=part['path'],
                                           parameters=part.get('parameters') or None, observe=False)
    close_document(automation, part['path'])
    if not answer.get('success'):
        raise _failure('PART_BUILD_FAILED', part, answer, 'did not build')
    report = {'component': part['component'], 'file': os.path.basename(part['path']), 'action': 'built',
              'elapsed_ms': round((time.monotonic() - started) * 1000)}
    return _report_warnings(report, answer)


def edit_part(automation, part):
    """Rebuild an existing part from its program and values (the shape edit with code and parameters: the fewest
    native changes; a failed edit restores the part) with no assembly holding it; the part is closed again."""
    from .shape_observation import activate_target
    from .shape_parametric import observed_revision, read_record
    started = time.monotonic()
    was_open = open_document_of(automation, part['path']) is not None
    try:
        activate_target(automation, part['path'])
        doc, error = automation.get_active_doc()
        if error or doc is None:
            raise ProgramError('PART_EDIT_FAILED', f"{part['component']}: {os.path.basename(part['path'])} did not "
                               'open', component=part['component'], path=part['path'])
        with read_scope(automation):
            record = read_record(doc)
            if not record:
                raise ProgramError('PART_EXISTS', f"{part['component']}: {os.path.basename(part['path'])} holds no "
                                   'shape program', component=part['component'], path=part['path'])
            revision = observed_revision(doc, record)
        try:
            answer = automation._edit_shape_program(part['text'], part.get('parameters') or None, part['path'],
                                                    revision, False)
        except ProgramError as exc:
            answer = {'success': False, 'error_name': exc.code, 'message': str(exc),
                      'data': {'error': {'details': exc.details}}}
        if not answer.get('success'):
            raise _failure('PART_EDIT_FAILED', part, answer, 'could not be rebuilt')
        data = answer.get('data') or {}
        report = {'component': part['component'], 'file': os.path.basename(part['path']), 'action': 'rebuilt',
                  'strategy': data.get('edit_strategy'), 'elapsed_ms': round((time.monotonic() - started) * 1000)}
        rebuilt = list(data.get('rebuilt_components') or [])
        changed = rebuilt + [item for item in data.get('updated_components') or [] if item not in rebuilt]
        if changed:
            report['components_changed'] = changed[:16]
        return _report_warnings(report, answer)
    finally:
        if not was_open:
            close_document(automation, part['path'])


def _keep_copies(entry, parts):
    """Copies of the files of the parts an edit rebuilds, beside the history entry of the assembly."""
    folder = Path(str(entry) + '.parts')
    folder.mkdir(parents=True, exist_ok=True)
    kept = []
    for index, part in enumerate(parts, start=1):
        copy = folder / f'{index:03d}.SLDPRT'
        shutil.copyfile(part['path'], copy)
        sidecar = None
        if _sidecar(part['path']).is_file():
            sidecar = folder / f'{index:03d}.shape.json'
            shutil.copyfile(_sidecar(part['path']), sidecar)
        kept.append({'component': part['component'], 'path': part['path'], 'copy': str(copy),
                     'sidecar': str(sidecar) if sidecar else None, 'sha256_before': _sha(copy)})
    return kept


def manifest_path(entry):
    return Path(entry).with_suffix('.parts.json')


def keep_entry_parts(entry, parts):
    """Copies of part files ({component, path}) as they are now beside a history entry, with the manifest a revert to
    it reads."""
    if parts:
        manifest_path(entry).write_text(json.dumps({'rebuilt': _keep_copies(entry, parts), 'built': []}, indent=1),
                                        encoding='utf-8')


def drop_entry_parts(entry):
    """Remove the copies and the manifest of the parts of a history entry."""
    shutil.rmtree(str(entry) + '.parts', ignore_errors=True)
    try:
        manifest_path(entry).unlink()
    except OSError:
        pass


def _drop_part_history(path, sha):
    """Consume the newest entry of the part's own history when it is the state a revert puts back."""
    from .shape_service import history_entries
    entries = history_entries(Path(path))
    if entries and _sha(entries[-1]) == sha:
        for stale in (entries[-1], entries[-1].with_suffix('.shape.json')):
            try:
                stale.unlink()
            except OSError:
                pass


def _restore(automation, kept, only=None):
    """Copy the kept part files back (only those whose path is in only, when given) and consume the part's own
    history entry of the edit. A part that another open assembly holds is read again from its file (held_parts)."""
    from .held_parts import put_back
    for item in kept:
        if only is not None and item['path'] not in only:
            continue
        put_back(automation, item['path'], item['copy'])
        if item.get('sidecar'):
            shutil.copyfile(item['sidecar'], _sidecar(item['path']))
        _drop_part_history(item['path'], item['sha256_before'])


def _remove_built(built):
    removed = []
    for item in built:
        path = Path(item['path'])
        if path.is_file() and item.get('sha256_after') and _sha(path) != item['sha256_after']:
            continue                    # changed since the edit built it: kept
        for stale in (path, _sidecar(path)):
            try:
                stale.unlink()
                removed.append(str(stale))
            except OSError:
                pass
    return removed


def update_parts(automation, program, actions, assembly_path, doc, entry):
    """Build and rebuild the part programs an edit needs (actions of assembly_program.part_actions), before the
    assembly changes. A rebuild closes the assembly first (an open assembly locks the part files) and opens it again
    afterwards. On a failure the parts are put back, the assembly opened again, the history entry dropped (nothing
    changed) and the error raised. Answers (doc, reports); the manifest beside entry lets revert put the parts back."""
    from .assembly_build import _active_assembly
    by_component = {part['component']: part for part in program.get('parts') or []}
    rebuild = [by_component[item['component']] for item in actions if item['action'] == 'rebuild']
    build = [by_component[item['component']] for item in actions if item['action'] == 'build']
    if not rebuild and not build:
        return doc, []
    kept = _keep_copies(entry, rebuild)
    built, edited, reports, closed = [], set(), [], False
    try:
        _refuse_dirty([part['path'] for part in rebuild], automation)
        with no_restart(automation, f'An edit of {os.path.basename(str(assembly_path))} rebuilds its parts'):
            if rebuild and doc is not None:
                automation.app.CloseDoc(close_name(doc))
                closed = True
            for part in rebuild:
                reports.append(edit_part(automation, part))
                edited.add(part['path'])
            for part in build:
                reports.append(build_part(automation, part))
                built.append({'component': part['component'], 'path': part['path'],
                              'sha256_after': _sha(part['path'])})
    except BaseException:
        # Nothing of the assembly changed yet: the parts rebuilt so far go back (a part whose edit failed was put back
        # by that edit, the others were not touched) and the history entry is dropped.
        for path in edited:
            close_document(automation, path)
        try:
            _restore(automation, kept, edited)
        finally:
            _remove_built(built)
            if closed:
                try:
                    automation.open_document(str(assembly_path))
                except Exception:
                    pass
            drop_entry_parts(entry)
            for stale in (Path(entry), Path(entry).with_suffix('.shape.json')):
                try:
                    stale.unlink()
                except OSError:
                    pass
        raise
    for item in kept:
        item['sha256_after'] = _sha(item['path'])
    manifest_path(entry).write_text(json.dumps({'rebuilt': kept, 'built': built}, indent=1), encoding='utf-8')
    if doc is None:
        return None, reports                # The assembly is closed and made anew
    if closed:
        opened = automation.open_document(str(assembly_path))
        if not opened.get('success'):
            raise ProgramError('REOPEN_FAILED', 'The parts were rebuilt but the assembly did not open again',
                               answer=opened, history=str(entry))
    # A part built while the assembly stayed open was the active document for a while.
    doc = _active_assembly(automation, assembly_path)
    # The components show the parts as they are now; mates are solved again (only the assembly is marked changed).
    (typed(doc, 'IModelDoc2') or doc).EditRebuild3()
    return doc, reports


def _refuse_dirty(paths, automation, what='the edit rebuilds'):
    """PART_DIRTY when one of the parts is open with unsaved changes (closing it would lose them)."""
    dirty = []
    for path in paths:
        doc = open_document_of(automation, path)
        if doc is not None and bool(com_get(doc, 'GetSaveFlag', default=False)):
            dirty.append(path)
    if dirty:
        raise ProgramError('PART_DIRTY', f'Parts {what} have unsaved changes: ' +
                           ', '.join(os.path.basename(path) for path in dirty) + '; save or close them first',
                           parts=dirty)


def refuse_dirty_parts(automation, entry):
    """A revert replaces or removes part files: an open part with unsaved changes stops it before any change."""
    manifest = read_manifest(entry)
    _refuse_dirty([item['path'] for item in ((manifest or {}).get('rebuilt') or []) +
                   ((manifest or {}).get('built') or [])], automation, 'the revert puts back')
    return manifest


def discard_parts(automation, paths):
    """Undo the parts a failed create built: close them, delete the files, their records and timings."""
    removed = []
    for path in paths:
        close_document(automation, path)
        for stale in (Path(path), _sidecar(path)):
            try:
                stale.unlink()
                removed.append(str(stale))
            except OSError:
                pass
        folder = Path(path).parent / '.solidworks-mcp-history' / Path(path).stem
        if folder.is_dir() and all(item.name == 'timings.json' for item in folder.iterdir()):
            shutil.rmtree(folder, ignore_errors=True)
    return removed


def read_manifest(entry):
    path = manifest_path(entry)
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding='utf-8'))


def restore_parts(automation, manifest):
    """Put back the part files of a history entry (the assembly is closed): the rebuilt parts from their copies, the
    parts the edit built removed (unless changed since). Answers {restored, removed}."""
    if not manifest:
        return {}
    rebuilt, built = manifest.get('rebuilt') or [], manifest.get('built') or []
    for item in rebuilt + built:
        close_document(automation, item['path'])
    _restore(automation, rebuilt)
    removed = _remove_built(built)
    return {'parts_restored': [os.path.basename(item['path']) for item in rebuilt],
            **({'parts_removed': [os.path.basename(path) for path in removed if path.lower().endswith('.sldprt')]}
               if removed else {})}


# swEditPartCommandStatus_e (swconst.tlb)
EDIT_PART_STATUS = {-1: 'swEditPartFailure', -2: 'swEditPartAsmMustBeSaved', -3: 'swEditPartCompMustBeSelected',
                    -4: 'swEditPartCompMustBeResolved', -5: 'swEditPartCompMustHaveWriteAccess',
                    0: 'swEditPartSuccessful', 1: 'swEditPartCompNotPositioned'}


class InContextEdit:
    """What edit_component yields: part (the IModelDoc2 of the component's part, being edited in the context of the
    assembly), component (its name); after the block, result."""

    def __init__(self, component, part):
        self.component, self.part, self.result = component, part, None

    def __repr__(self):
        return f'InContextEdit({self.component!r})'


@contextmanager
def edit_component(target, doc=None):
    """The raw path of in-context editing (AS6; the assembly program never edits in context): IAssemblyDoc.EditPart2
    on the component's part when the block starts, EditAssembly when it ends, also when it raises (probe p34: 73 ms
    and 0.23 s, no dialog). Make features through edit.part (IModelDoc2 of the part: FeatureManager, SketchManager,
    its own planes, e.g. IPartDoc.FeatureByName('Top Plane')). A feature that uses geometry of another component
    makes an in-context external reference: edit.result {ok, component, part, entered_ms, references (of the part
    after the block), references_added, part_changed} says so. The part and the assembly are left changed and
    unsaved: save the assembly (Save3) to keep the change."""
    from .build_assembly import _as_component, _assembly, _name
    from .external_refs import references
    automation, doc = _assembly(doc)
    assembly = typed(doc, 'IAssemblyDoc') or doc
    model = typed(doc, 'IModelDoc2') or doc
    item = _as_component(target, doc)
    name = _name(item)
    if not str(com_get(item, 'GetPathName', default='') or '').lower().endswith('.sldprt'):
        raise ValueError(f'{name} is no part: edit_component edits the part of a component')
    current = assembly.GetEditTarget()
    if current is not None and str(com_get(current, 'GetTitle')) != str(com_get(doc, 'GetTitle')):
        raise ValueError(f"{com_get(current, 'GetTitle')} is being edited in context already: EditAssembly first")
    part_model = typed(com_get(item, 'GetModelDoc2', default=None), 'IModelDoc2')
    before = len(references(part_model)) if part_model is not None else 0
    model.ClearSelection2(True)
    data = com_get(com_get(model, 'SelectionManager'), 'CreateSelectData', default=None)
    if not item.Select4(False, data, False):
        raise RuntimeError(f'{name} could not be selected for EditPart2')
    started = time.perf_counter()
    status = int(assembly.EditPart2(True, False, 0))
    entered_ms = round((time.perf_counter() - started) * 1000)
    found = assembly.GetEditTarget()
    if status < 0 or found is None or str(com_get(found, 'GetTitle')) == str(com_get(doc, 'GetTitle')):
        model.ClearSelection2(True)
        raise RuntimeError(f'EditPart2 did not start editing {name}: {status} '
                           f'({EDIT_PART_STATUS.get(status, "unknown")})')
    edit = InContextEdit(name, typed(found, 'IModelDoc2') or found)
    failed = False
    try:
        yield edit
    except BaseException:
        failed = True
        raise
    finally:
        assembly.EditAssembly()
        model.ClearSelection2(True)
        back = assembly.GetEditTarget()
        part_model = typed(com_get(item, 'GetModelDoc2', default=None), 'IModelDoc2')
        found_references = references(part_model) if part_model is not None else []
        model.EditRebuild3()
        edit.part = None
        edit.result = {'ok': not failed and back is not None and
                       str(com_get(back, 'GetTitle')) == str(com_get(doc, 'GetTitle')),
                       'component': name, 'part': os.path.basename(str(com_get(item, 'GetPathName', default=''))),
                       'status': EDIT_PART_STATUS.get(status, status), 'entered_ms': entered_ms,
                       'references': found_references[:16], 'references_added': len(found_references) - before,
                       'part_changed': bool(com_get(part_model, 'GetSaveFlag', default=False))
                       if part_model is not None else None}


HELPERS = {'edit_component': edit_component}
