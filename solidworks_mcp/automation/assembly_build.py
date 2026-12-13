"""execute_model_code for an assembly program: analyze, create, edit and
revert. The program, the draft and the edit plan are in assembly_program; this module makes the native changes.

AS4: the mates of the program are made after the components, one by one in program order, each checked against
its intent and against the mates made before it (assembly_mates.create_mate). A create whose mate fails is undone
as a whole (the new assembly is closed and its file deleted) and answers MATE_FAILED; an edit whose mate fails
answers MATE_FAILED with the history entry that mode="revert" puts back.

AS6: the part programs of the assembly program (asm.part_from_program) are built before the assembly by create
(assembly_parts.build_part; a create that fails removes them again) and rebuilt by an edit when their program text or
parameters changed, with the assembly closed meanwhile (assembly_parts.update_parts); the history entry of the edit
keeps the part files, so revert puts the whole set back. Every create and edit records the results of the checks;
an edit answers baseline: what changed against the last run (assembly_program.compare_checks)."""

from __future__ import annotations

import os
import shutil
import time
from pathlib import Path

from ..shape_program import ProgramError
from .assembly_program import (SCHEMA, compare_checks, draft, history_folder, keep_history, native_checks,
                               part_actions, parts_answer, plan_edit, program_hash, read_assembly_record, resolve,
                               run_assembly_program, sidecar, stored_program, write_assembly_record)
from .com_utils import build_scope, com_get, read_scope, typed

SILENT = 1


def _patched(source, patch):
    if not isinstance(patch, list) or not patch:
        raise ProgramError('INVALID_ARGUMENT', 'patch is a list of {old, new}')
    for item in patch:
        if not isinstance(item, dict) or set(item) != {'old', 'new'}:
            raise ProgramError('INVALID_ARGUMENT', 'every patch item is {old, new}')
        count = source.count(item['old'])
        if count != 1:
            raise ProgramError('PATCH_NOT_FOUND' if not count else 'PATCH_AMBIGUOUS',
                               f"old occurs {count} times in the program", old=item['old'][:200])
        source = source.replace(item['old'], item['new'])
    return source


def _items(program, names):
    return [{'path': component['path'], 'at': component['at'],
             'rotate': {'axes': [component['matrix'][0:3], component['matrix'][3:6], component['matrix'][6:9]]},
             'fixed': component['fixed']} for component in program['components'] if component['name'] in names]


def _summary(program, names, doc=None):
    """The components with their placement: the program's, or for a free component (placed by its mates) the one
    read back."""
    from .assembly_reading import transform_array
    from .assembly_transforms import placement
    answer = []
    for item in program['components']:
        entry = {'name': item['name'], 'component': names.get(item['name']), 'file': os.path.basename(item['path']),
                 'at': item['at'], 'rotate': item['rotate'], 'fixed': item['fixed']}
        if doc is not None and not item['fixed'] and names.get(item['name']):
            found = (typed(doc, 'IAssemblyDoc') or doc).GetComponentByName(names[item['name']])
            if found is not None:
                actual = placement(transform_array(typed(found, 'IComponent2') or found))
                if actual['at'] != item['at'] or actual['rotate'] != item['rotate']:
                    entry.update(at=actual['at'], rotate=actual['rotate'], placed_by='mates',
                                 start={'at': item['at'], 'rotate': item['rotate']})
        answer.append(entry)
    return answer


def _record(code, program, names, revision, previous=None, made=None, placed=None, checks=None):
    return {'schema': SCHEMA, 'name': program['name'], 'source': code, 'program': stored_program(program),
            'names': names, 'program_hash': program_hash(program), 'revision': revision, 'saved_at': time.time(),
            **({'mates': made} if made else {}), **({'placed': placed} if placed else {}),
            **({'checks': checks} if checks is not None else {}),
            **({'previous_revision': previous} if previous else {})}


def _placed(doc, program, names):
    """{program name: ArrayData} where every component stands after the build (mates solved): the draft of an
    assembly that has this one as a subassembly places its parts there."""
    from .assembly_reading import transform_array
    from .build_assembly import find_component
    found = {}
    for item in program['components']:
        component = find_component(doc, names[item['name']]) if names.get(item['name']) else None
        if component is not None:
            found[item['name']] = [round(v, 12) for v in transform_array(component)]
    return found


def _make_ports(automation, doc, program, wanted, history=None):
    """Build the ports of the assembly itself named in wanted (AS5: a subassembly is mated by its own port)."""
    from .ports import make_port
    for port in program.get('ports') or []:
        if port['name'] not in wanted:
            continue
        made = make_port(automation, doc, port['name'], port['frame'])
        if not made.get('ok'):
            raise ProgramError(made.get('reason') or 'PORT_NATIVE_FAILED', f"port {port['name']}: " +
                               str(made.get('message')), port=port['name'],
                               **({'history': history} if history else {}))


def _mate_spec(mate, names):
    """A program mate with the SolidWorks names of its components (assembly_mates.create_mate)."""
    side = lambda item: {'component': names[item['component']],
                         'entity': None if item['entity'] == 'component' else item['entity'], 'name': item['name']}
    if mate['kind'] == 'width':
        # 6.46.0rc48: the walls and the tab, two planes each.
        return {'kind': 'width', 'a': [side(mate['a']), side(mate['a2'])], 'b': [side(mate['b']), side(mate['b2'])],
                'name': mate['name']}
    return {'kind': mate['kind'], 'a': side(mate['a']), 'b': side(mate['b']), 'value': mate.get('value'),
            'align': mate.get('align'), 'name': mate['name'], 'min': mate.get('min'), 'max': mate.get('max')}


def _make_mates(automation, doc, program, names, wanted, made, history=None):
    """Make the mates of the program named in wanted (program order), each guarded by every mate made before it;
    MATE_FAILED (the failing mate deleted again) names the mate, its cause and the error SolidWorks gave."""
    from .assembly_mates import create_mate
    cache = {}
    for mate in program.get('mates') or []:
        if mate['name'] not in wanted:
            continue
        answer = create_mate(automation, doc, _mate_spec(mate, names), guard=list(made.values()), cache=cache)
        if not answer.get('ok'):
            answer.pop('made', None)
            raise ProgramError(answer.get('reason') or 'MATE_FAILED', f"{mate['name']} ({mate['kind']}): " +
                               str(answer.get('message') or answer.get('cause')), mate=mate['name'],
                               answer=answer, **({'history': history} if history else {}))
        made[mate['name']] = answer['made']
    return made


def _mates_summary(automation, doc, program, names, made):
    """{count, holding, items [{name, kind, mate, holds, off, error}], free_components, over_defined} of the mates
    of the program measured again on the finished assembly; None without mates."""
    if not program.get('mates'):
        return None
    from .assembly_mates import _errors, check_made
    from .assembly_reading import component_state
    errors = _errors(automation, doc)
    items, cache = [], {}
    for mate in program['mates']:
        entry = made.get(mate['name'])
        holds, reason, measured, error = (check_made(automation, doc, entry, errors, cache) if entry else
                                          (False, 'MISSING', None, None))
        item = {'name': mate['name'], 'kind': mate['kind'], 'mate': entry['native'] if entry else None,
                'holds': holds}
        if not holds:
            item['off'] = reason
        if error and error[0]:
            item.update(error=error[0], warning=error[1])
        items.append(item)
    assembly = typed(doc, 'IAssemblyDoc') or doc
    states = {}
    for name, native in names.items():
        found = assembly.GetComponentByName(native)
        if found is not None:
            states[name] = component_state(typed(found, 'IComponent2') or found)
    free = [name for name, state in states.items() if state['fixed'] is False and
            state['constrained'] == 'under_defined']
    over = [name for name, state in states.items() if state['constrained'] in ('over_defined', 'no_solution')]
    return {'count': len(items), 'holding': sum(1 for item in items if item['holds']), 'items': items,
            'free_components': free, **({'over_defined': over} if over else {})}


class _Clock:
    """Milliseconds per stage of a create or an edit (the answer's timing_ms)."""

    def __init__(self):
        self.last, self.laps = time.monotonic(), {}

    def lap(self, label):
        now = time.monotonic()
        self.laps[label] = self.laps.get(label, 0) + round((now - self.last) * 1000)
        self.last = now


def _save(doc):
    saved = (typed(doc, 'IModelDoc2') or doc).Save3(SILENT, 0, 0)
    if not (saved[0] if isinstance(saved, tuple) else saved):
        raise ProgramError('SAVE_FAILED', 'SolidWorks did not save the assembly')


def _finish(automation, doc, path, code, program, names, status, started, extra=None, previous=None, made=None,
            clock=None, baseline=None):
    """Save, measure the checks and the mates, write the record. baseline: the check results of the last run (an
    edit), compared with this run's (answer baseline)."""
    from .assembly_reading import assembly_revision
    clock = clock or _Clock()
    _save(doc)
    clock.lap('save')
    checks = native_checks(automation, doc, program, names)
    clock.lap('checks')
    mates = _mates_summary(automation, doc, program, names, made or {})
    clock.lap('mates_check')
    revision = assembly_revision(automation, doc)
    write_assembly_record(path, _record(code, program, names, revision, previous, made, _placed(doc, program, names),
                                        checks))
    passed = all(item.get('passed') is not False for item in checks) and (
        mates is None or (mates['holding'] == mates['count'] and not mates.get('over_defined')))
    components = _summary(program, names, doc)
    clock.lap('record')
    compared = compare_checks(baseline, checks) if baseline is not None else None
    return {'status': status, 'kind': 'assembly', 'document': str(path), 'revision': revision,
            'name': program['name'], 'components': components, 'checks': checks,
            **({'mates': mates} if mates else {}), 'checks_passed': passed,
            **({'baseline': compared} if compared is not None else {}), **(extra or {}),
            **({'parameters': {name: item['value'] for name, item in program['parameters'].items()}}
               if program.get('parameters') else {}),
            'record': str(sidecar(path)), 'elapsed_ms': round((time.monotonic() - started) * 1000),
            'timing_ms': clock.laps}


def _discard(automation, doc, path):
    """Undo a create that failed after its file was made: close the new assembly, delete its file and record."""
    try:
        automation.app.CloseDoc(str(com_get(doc, 'GetTitle')))
    except Exception:
        pass
    for item in (Path(path), sidecar(path)):
        try:
            item.unlink()
        except OSError:
            pass


def _build_parts(automation, program):
    """AS6: build the part programs whose files do not exist yet, before the assembly (PART_EXISTS before any change
    for a file that holds another program); a failure removes the parts built so far. Answers (reports, built)."""
    from .assembly_parts import build_part, discard_parts, no_restart, refuse_conflicts
    actions = part_actions(program, None, 'create')
    refuse_conflicts(actions)
    by_component = {part['component']: part for part in program.get('parts') or []}
    reports, built = [], []
    try:
        with no_restart(automation, f"A create of the assembly {program['name']!r} builds its parts"):
            for item in actions:
                if item['action'] == 'build':
                    reports.append(build_part(automation, by_component[item['component']]))
                    built.append(item['path'])
                else:
                    reports.append({'component': item['component'], 'file': item['file'], 'action': 'reused'})
    except BaseException as exc:
        removed = discard_parts(automation, built)
        if isinstance(exc, ProgramError):
            exc.details['discarded'] = removed
        raise
    return reports, built


def _create(automation, code, program, output_path, started):
    if not isinstance(output_path, str) or not Path(output_path).is_absolute() or \
            Path(output_path).suffix.lower() != '.sldasm':
        raise ProgramError('INVALID_PATH', 'output_path is an absolute new .SLDASM path')
    if Path(output_path).exists():
        raise ProgramError('OUTPUT_EXISTS', 'create makes a new assembly: the file exists', path=output_path)
    Path(output_path).parent.mkdir(parents=True, exist_ok=True)
    clock = _Clock()
    parts, built = _build_parts(automation, program) if program.get('parts') else ([], [])
    if parts:
        clock.lap('parts')
    try:
        return _create_assembly(automation, code, program, output_path, started, clock, parts)
    except BaseException as exc:
        if built:
            # A create is all or nothing: the parts it built go with the assembly.
            from .assembly_parts import discard_parts
            removed = discard_parts(automation, built)
            if isinstance(exc, ProgramError):
                exc.details['discarded_parts'] = removed
        raise


def _create_assembly(automation, code, program, output_path, started, clock, parts):
    from .build_assembly import add_components
    doc, info = automation._create_from_template('assembly')
    clock.lap('template')
    if doc is None:
        raise ProgramError('CAPABILITY_UNAVAILABLE', 'No assembly template', details=info)
    saved = (typed(com_get(doc, 'Extension'), 'IModelDocExtension') or com_get(doc, 'Extension')).SaveAs3(
        str(output_path), 0, SILENT, None, None, 0, 0)
    if not (saved[0] if isinstance(saved, tuple) else saved) or not Path(output_path).is_file():
        raise ProgramError('SAVE_FAILED', 'The new assembly was not saved', path=output_path)
    clock.lap('save_as')
    try:
        # One command scope with the tree and the graphics off, as a shape program is built: the mates take a third
        # of the time (probe p25) and every read of the checks a millisecond instead of tenths of a second.
        with read_scope(automation), build_scope(doc):
            added = add_components(_items(program, {item['name'] for item in program['components']}), doc=doc)
            if not added.get('ok'):
                raise ProgramError('ASSEMBLY_FAILED', 'The components were not placed', answer=added)
            clock.lap('components')
            names = {item['name']: answer['component']
                     for item, answer in zip(program['components'], added['components'])}
            _make_ports(automation, doc, program, {port['name'] for port in program.get('ports') or []})
            clock.lap('ports')
            made = _make_mates(automation, doc, program, names,
                               {mate['name'] for mate in program.get('mates') or []}, {})
            clock.lap('mates')
            return _finish(automation, doc, output_path, code, program, names, 'NATIVE_GEOMETRY_CREATED', started,
                           {'parts': parts} if parts else None, made=made, clock=clock)
    except ProgramError as exc:
        # A create is all or nothing: the new file goes again, so the same output_path takes the corrected program.
        _discard(automation, doc, output_path)
        exc.details['discarded'] = str(output_path)
        raise


def _active_assembly(automation, document_path):
    from .assembly_reading import is_assembly
    from .shape_observation import activate_target, canonical_path
    activate_target(automation, document_path)
    doc, error = automation.get_active_doc()
    if error or doc is None or canonical_path(automation._get_doc_path(doc)) != canonical_path(document_path):
        raise ProgramError('DOCUMENT_MISMATCH', 'The assembly did not become the active document')
    if not is_assembly(doc):
        raise ProgramError('ASSEMBLY_REQUIRED', 'document_path names no assembly')
    return doc


def _edit(automation, code, program, record, document_path, expected_revision, started):
    from .assembly_reading import assembly_revision
    from .build_assembly import add_components, fix, set_transform
    clock = _Clock()
    doc = _active_assembly(automation, document_path)
    if bool(com_get(doc, 'GetSaveFlag')):
        raise ProgramError('DOCUMENT_DIRTY', 'Save the assembly before an edit of its program')
    current = assembly_revision(automation, doc)
    if expected_revision not in (None, 'current') and expected_revision != current:
        raise ProgramError('STALE_REVISION', 'The assembly changed; read get_model_context again',
                           current_revision=current)
    names = dict(record['names'])
    missing = [name for name, component in names.items()
               if (typed(doc, 'IAssemblyDoc') or doc).GetComponentByName(component) is None]
    if missing:
        raise ProgramError('ASSEMBLY_DRIFT', 'Components of the record are gone from the assembly (changed by '
                           'hand?): ' + ', '.join(missing[:8]), missing=missing[:32])
    actions = part_actions(program, record['program'], 'edit') if program.get('parts') else []
    if actions:
        from .assembly_parts import refuse_conflicts
        refuse_conflicts(actions)
    plan = plan_edit(record['program'], program, actions if program.get('parts') else None)
    clock.lap('open')
    entry = keep_history(document_path)
    clock.lap('history')
    reports = []
    if plan.get('parts_build') or plan.get('parts_rebuild'):
        # AS6: the parts first (the assembly closed while a part is rebuilt); the history entry keeps their files.
        from .assembly_parts import update_parts
        doc, reports = update_parts(automation, program, actions, document_path, doc, entry)
        clock.lap('parts')
    warnings = [{'code': 'PART_CHANGED_OUTSIDE', 'component': item['component'], 'file': item['file'],
                 'message': 'the part was changed since this assembly built it; ' +
                            ('it was rebuilt from the assembly program (revert puts the change back)'
                             if item['action'] == 'rebuild' else 'it is kept as it is')}
                for item in actions if item.get('changed_outside')]
    rebuilt_files = {os.path.normcase(item['path']) for item in actions if item['action'] == 'rebuild'}
    # The tree and the graphics off inside one command scope, as for create.
    with read_scope(automation), build_scope(doc):
        model = typed(doc, 'IModelDoc2') or doc
        made = dict(record.get('mates') or {})
        # Parts changed on disk or in place (an edit of their own program): solved again.
        model.EditRebuild3()
        if made:
            _recheck_mates(automation, doc, program, plan, made, rebuilt_files)
        if plan.get('ports_remove'):
            from .ports import _delete, port_names
            for name in plan['ports_remove']:
                found = port_names(name)       # deleted in reverse order of making: plane, axis, system, sketch
                _delete(doc, [found[key] for key in ('sketch', 'coordinate_system', 'axis', 'plane')])
        from .assembly_mates import delete_mate
        for name in plan.get('mates_remove', []):
            found = made.pop(name, None)
            if found is not None and not delete_mate(doc, found['native']):
                raise ProgramError('REMOVE_FAILED', f"The mate {name} ({found['native']}) was not removed", mate=name,
                                   history=str(entry))
        for name in plan['remove']:
            component = typed((typed(doc, 'IAssemblyDoc') or doc).GetComponentByName(names[name]), 'IComponent2')
            model.ClearSelection2(True)
            data = com_get(com_get(model, 'SelectionManager'), 'CreateSelectData', default=None)
            component.Select4(False, data, False)
            deleted = (typed(com_get(model, 'Extension'), 'IModelDocExtension') or com_get(model, 'Extension')
                       ).DeleteSelection2(0)
            model.ClearSelection2(True)
            if not deleted or (typed(doc, 'IAssemblyDoc') or doc).GetComponentByName(names[name]) is not None:
                raise ProgramError('REMOVE_FAILED', f'{name} ({names[name]}) was not removed', component=name,
                                   history=str(entry))
            del names[name]
        if plan['add']:
            added = add_components(_items(program, set(plan['add'])), doc=doc)
            if not added.get('ok'):
                raise ProgramError('ASSEMBLY_FAILED', 'Components were not placed', answer=added, history=str(entry))
            order = [item['name'] for item in program['components'] if item['name'] in set(plan['add'])]
            names.update({name: answer['component'] for name, answer in zip(order, added['components'])})
        by_name = {item['name']: item for item in program['components']}
        mated = {side['component'] for mate in program.get('mates') or [] for side in (mate['a'], mate['b'])}
        for name in plan['move']:
            item = by_name[name]
            moved = set_transform(names[name], at=item['at'], rotate={'axes': [item['matrix'][0:3], item['matrix'][3:6],
                                                                               item['matrix'][6:9]]}, doc=doc)
            # A free component held by mates starts where at says and ends where its mates put it.
            if not moved.get('ok') and not (name in mated and not item['fixed']):
                raise ProgramError('PLACED_ELSEWHERE', f'{name} did not take its placement', answer=moved,
                                   history=str(entry))
        for name in plan['fix'] + plan['release']:
            fixed = fix(names[name], name in plan['fix'], doc=doc)
            if not fixed.get('ok'):
                raise ProgramError('FIX_FAILED', f'{name} kept its fixed state', answer=fixed, history=str(entry))
        kept = {mate['name'] for mate in program.get('mates') or []}
        made = {name: item for name, item in made.items() if name in kept}
        _make_ports(automation, doc, program, set(plan.get('ports_add', [])), str(entry))
        clock.lap('components')
        _make_mates(automation, doc, program, names, set(plan.get('mates_add', [])), made, str(entry))
        clock.lap('mates')
        extra = {'plan': plan, 'history': str(entry)}
        if actions:
            done = {item['component']: item for item in reports}
            extra['parts'] = [done.get(item['component']) or {'component': item['component'], 'file': item['file'],
                                                               'action': 'kept'} for item in actions]
        if warnings:
            extra['warnings'] = warnings
        return _finish(automation, doc, document_path, code, program, names, 'NATIVE_GEOMETRY_UPDATED', started,
                       extra, previous=current, made=made, clock=clock, baseline=record.get('checks') or [])


BROKEN_MATE = 48            # swFeatureErrorMateBroken: an entity of the mate is gone (probe p41: a port rebuilt)


def _recheck_mates(automation, doc, program, plan, made, rebuilt_files):
    """AS6: a mate on a rebuilt part that no longer holds (its entity rebuilt, its intent off) is made again, and so
    is any mate of the program that SolidWorks calls broken or that is gone (probe p41: a port of a skeleton edited by
    its own program left both mates on it broken, error 48)."""
    from .assembly_mates import _errors, check_made
    touched = {item['name'] for item in program['components'] if os.path.normcase(item['path']) in rebuilt_files}
    errors, cache = _errors(automation, doc), {}
    for mate in program.get('mates') or []:
        if mate['name'] not in made or mate['name'] in plan.get('mates_remove', []):
            continue
        near = bool({mate['a']['component'], mate['b']['component']} & touched)
        native = made[mate['name']].get('native')
        code = errors.get(native, (None, False))[0] if native else None
        if not near and code is not None and code != BROKEN_MATE:
            continue
        holds = check_made(automation, doc, made[mate['name']], errors, cache)[0]
        if not holds:
            plan.setdefault('mates_remove', []).append(mate['name'])
            plan.setdefault('mates_add', []).append(mate['name'])
            plan.setdefault('mates_made_again', []).append(mate['name'])


def _revert(automation, document_path, started):
    from .assembly_reading import assembly_revision
    entries = sorted(history_folder(document_path).glob('*.SLDASM'))
    if not entries:
        raise ProgramError('NO_HISTORY', 'No earlier state of this assembly is kept')
    last = entries[-1]
    doc = _active_assembly(automation, document_path)
    # AS6: the part files the edit rebuilt come back too; an open part with unsaved changes stops it first.
    from .assembly_parts import drop_entry_parts, refuse_dirty_parts, restore_parts
    manifest = refuse_dirty_parts(automation, last)
    automation.app.CloseDoc(str(com_get(doc, 'GetTitle')))
    shutil.copyfile(last, document_path)
    if last.with_suffix('.shape.json').is_file():
        shutil.copyfile(last.with_suffix('.shape.json'), sidecar(document_path))
    parts = restore_parts(automation, manifest)
    for stale in (last, last.with_suffix('.shape.json')):
        try:
            stale.unlink()
        except OSError:
            pass
    drop_entry_parts(last)
    opened = automation.open_document(str(document_path))
    if not opened.get('success'):
        raise ProgramError('REOPEN_FAILED', 'The earlier state was put back but did not open', answer=opened)
    doc = _active_assembly(automation, document_path)
    return {'status': 'NATIVE_GEOMETRY_REVERTED', 'kind': 'assembly', 'document': str(document_path),
            'revision': assembly_revision(automation, doc), 'history_left': len(entries) - 1, **parts,
            'elapsed_ms': round((time.monotonic() - started) * 1000)}


def _overrides(record, code, patch, parameters, reused, folder=None):
    """The parameter values an edit runs the program with (as a shape program edit does): the source reused keeps
    the recorded values, a patch keeps those whose default it did not change, new code takes its own defaults;
    parameters wins over all."""
    if record is None:
        return parameters
    stored = {name: item['value'] for name, item in (record['program'].get('parameters') or {}).items()}
    if reused:
        return {**stored, **(parameters or {})} or None
    if patch is not None:
        defaults = {name: item['default'] for name, item in
                    (run_assembly_program(code, None, folder).get('parameters') or {}).items()}
        recorded = {name: item['default'] for name, item in (record['program'].get('parameters') or {}).items()}
        kept = {name: value for name, value in stored.items()
                if name in defaults and defaults[name] == recorded.get(name)}
        return {**kept, **(parameters or {})} or None
    return parameters


def execute_assembly_program(automation, code=None, mode='analyze', output_path=None, document_path=None,
                             expected_revision=None, patch=None, parameters=None):
    started = time.monotonic()
    if mode not in ('analyze', 'create', 'edit', 'revert'):
        raise ProgramError('INVALID_ARGUMENT', 'An assembly program takes mode analyze, create, edit or revert')
    if document_path is not None and (not isinstance(document_path, str) or not Path(document_path).is_absolute()):
        raise ProgramError('INVALID_PATH', 'document_path is the absolute path of the .SLDASM')
    if mode != 'analyze' and not automation.is_connected:
        # A server that has not talked to SolidWorks yet resolves no template (found through MCP after a restart).
        connected = automation.connect()
        if not connected.get('success'):
            raise ProgramError('SOLIDWORKS_UNAVAILABLE', str(connected.get('message') or 'SolidWorks is not connected'))
    if mode == 'revert':
        if parameters:
            raise ProgramError('INVALID_ARGUMENT', 'revert takes document_path only')
        return _revert(automation, document_path, started)
    record = None
    if mode == 'edit' or (document_path and (patch is not None or code is None)):
        if not document_path:
            raise ProgramError('INVALID_ARGUMENT', 'edit takes document_path of the assembly')
        record = read_assembly_record(document_path)
        if record is None:
            raise ProgramError('NO_ASSEMBLY_PROGRAM', 'The assembly has no program record (.shape.json beside it): '
                               'it was not made by an assembly program')
    reused = False
    if patch is not None:
        code = _patched(record['source'], patch)
    elif code is None and record is not None:
        code, reused = record['source'], True
    target = output_path if mode == 'create' else (document_path or output_path)
    folder = str(Path(target).parent) if target else None
    program = run_assembly_program(code, _overrides(record, code, patch, parameters, reused, folder), folder)
    resolve(program, folder)
    if mode == 'analyze':
        answer = {'status': 'PROGRAM_VALIDATED', 'kind': 'assembly', 'name': program['name'],
                  'program_hash': program_hash(program), **draft(program),
                  'elapsed_ms': round((time.monotonic() - started) * 1000)}
        actions = part_actions(program, record['program'] if record else None,
                               'edit' if record is not None else 'create') if program.get('parts') else None
        if actions is not None:
            answer['parts'] = parts_answer(actions)
        if record is not None:
            answer['edit_plan'] = plan_edit(record['program'], program, actions)
        return answer
    if mode == 'create':
        return _create(automation, code, program, output_path, started)
    return _edit(automation, code, program, record, document_path, expected_revision, started)
