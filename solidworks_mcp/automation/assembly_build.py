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
from .com_utils import build_scope, close_name, com_get, read_scope, typed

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


PLACEMENT_TOLERANCE = 1e-6      # metres and the unitless rotation terms of Transform2.ArrayData


def dirty_reason(automation, doc, path):
    """Why a saved assembly with a program is dirty: (reason, facts).

    referenced_parts_rebuilt: its components, their placements, its mates and its feature count are those its program
    record wrote at the last build, and every part file is saved: SolidWorks marks the assembly changed only because
    a part it uses was rebuilt (an edit of that part's program). Saving it keeps nothing of its own.
    unsaved_parts: a component document has unsaved changes of its own (saving the assembly would not keep them).
    manual_changes: components, placements, mates or features differ from the record (a hand change, or a free
    component the solver moved after a part changed). no_program_record: nothing to compare with.
    """
    from .assembly_program import read_assembly_record
    from .assembly_reading import assembly_state
    record = read_assembly_record(path)
    if not record or not isinstance(record.get('names'), dict):
        return 'no_program_record', {}
    state = assembly_state(automation, doc)
    current = state.get('components') or {}
    names = record['names']
    facts = {}
    added = sorted(set(current) - set(names.values()))
    removed = sorted(name for name, native in names.items() if native not in current)
    if added:
        facts['components_added'] = added
    if removed:
        facts['components_removed'] = removed
    moved = []
    for name, native in names.items():
        key, wanted = current.get(native), (record.get('placed') or {}).get(name)
        if key is None or not wanted or key[2] is None:
            continue
        if any(abs(float(a) - float(b)) > PLACEMENT_TOLERANCE for a, b in zip(key[2], wanted[:12])):
            moved.append(name)
    if moved:
        facts['components_moved'] = moved
    unsaved = sorted(native for native, key in current.items() if len(key) > 6 and key[6] and key[6][2])
    natives = {str((entry or {}).get('native')) for entry in (record.get('mates') or {}).values()
               if isinstance(entry, dict) and entry.get('native')}
    present = {str(item[0]) for item in state.get('mates') or []}
    if natives and present != natives:
        facts.update({key: value for key, value in (('mates_added', sorted(present - natives)),
                                                    ('mates_removed', sorted(natives - present))) if value})
    if record.get('feature_count') is not None and state.get('feature_count') != record['feature_count']:
        facts['feature_count'] = {'record': record['feature_count'], 'now': state.get('feature_count')}
    if facts:
        return 'manual_changes', facts
    if unsaved:
        files = sorted({str(current[native][0]) for native in unsaved if current[native][0]})
        return 'unsaved_parts', {'unsaved_components': unsaved, **({'unsaved_documents': files} if files else {})}
    return 'referenced_parts_rebuilt', {}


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
            'align': mate.get('align'), 'name': mate['name'], 'min': mate.get('min'), 'max': mate.get('max'),
            **({'reverse': mate['reverse']} if 'reverse' in mate else {})}


def _make_mates(automation, doc, program, names, wanted, made, history=None):
    """Make the mates of the program named in wanted (program order), all in one go with one rebuild or, when they do
    not all hold then, one by one, each guarded by every mate made before it; MATE_FAILED (the failing mate deleted
    again) names the mate, its cause and the error SolidWorks gave."""
    from .assembly_mates import create_mate
    from .mates_together import create_mates
    cache = {}
    asked = [mate for mate in program.get('mates') or [] if mate['name'] in wanted]
    together = create_mates(automation, doc, [_mate_spec(mate, names) for mate in asked], guard=list(made.values()),
                            cache=cache)
    if together is not None:
        made.update({mate['name']: entry for mate, entry in zip(asked, together)})
        return made
    for mate in asked:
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


DRIFT_MM, DRIFT_DEG = .01, .01      # H-04 p. 4: a free component farther than this from its start pose is reported


def _mate_sides(mate):
    return [mate[side]['component'] for side in ('a', 'a2', 'b', 'b2') if isinstance(mate.get(side), dict)]


def _start_axes(item):
    return {'axes': [item['matrix'][0:3], item['matrix'][3:6], item['matrix'][6:9]]}


def _settle_free(automation, doc, program, names, made):
    """Free components whose mates do not hold go back to the start
    pose of the program (at, rotate), and the assembly is rebuilt once; the caller's _finish measures the mates again.

    A free component on a limit mate can come to rest anywhere in the range after a rebuild of other components: the
    flipper arms of 17.12 went to -83 degrees when two unrelated parts were replaced. Answers the components put back.
    """
    from .build_assembly import set_transform
    mates = _mates_summary(automation, doc, program, names, made or {})
    if mates is None:
        return []
    failing = {item['name'] for item in mates['items'] if not item['holds']}
    if not failing and not mates.get('over_defined'):
        return []
    by_name = {item['name']: item for item in program['components']}
    candidates = [name for mate in program.get('mates') or [] if mate['name'] in failing for name in _mate_sides(mate)]
    candidates += [name for name, native in names.items() if native in set(mates.get('over_defined') or ())]
    reset = []
    for name in candidates:
        item = by_name.get(name)
        if item is None or item['fixed'] or name in reset or not names.get(name):
            continue
        set_transform(names[name], at=item['at'], rotate=_start_axes(item), doc=doc)
        reset.append(name)
    if reset:
        (typed(doc, 'IModelDoc2') or doc).EditRebuild3()
    return reset


def _drift(doc, program, names):
    """H-04 p. 4: free components farther from their start pose than DRIFT_MM / DRIFT_DEG after the build:
    [{component, expected_at, actual_at, moved_mm, angle_deg}]."""
    from .assembly_reading import transform_array
    from .assembly_transforms import difference, placement
    drift = []
    assembly = typed(doc, 'IAssemblyDoc') or doc
    for item in program['components']:
        if item['fixed'] or not names.get(item['name']):
            continue
        found = assembly.GetComponentByName(names[item['name']])
        if found is None:
            continue
        actual = transform_array(typed(found, 'IComponent2') or found)
        change = difference(item['matrix'], actual)
        if change['moved_mm'] > DRIFT_MM or change['turned_deg'] > DRIFT_DEG:
            drift.append({'component': item['name'], 'expected_at': item['at'], 'actual_at': placement(actual)['at'],
                          'moved_mm': round(change['moved_mm'], 4), 'angle_deg': round(change['turned_deg'], 4)})
    return drift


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


# Above this many faces a part's mesh comes from one 3MF of its document (NativeStlSession) instead of a tessellation
# read face by face: the flipper arms of a printer accessory (16 178 faces, a mesh imported as solids) took 73 s face by
# face and 7.8 s as a 3MF; small parts stay faster face by face (6.46.0rc62).
NATIVE_MESH_FACES = 300
DRAFT_MESH_DEVIATION_MM = .05


def native_part_mesh(automation, model, bodies):
    """[triangles of each body] in part coordinates from one 3MF of the part document, or None when it fails."""
    import numpy as np
    import shutil
    import tempfile
    from .native_stl import NativeStlSession
    folder = Path(tempfile.mkdtemp(prefix='solidworks-mcp-part-mesh-'))
    try:
        settings = automation._resolve_stl_settings({'quality': 'custom', 'binary': True, 'preserve_origin': True,
                                                     'deviation_mm': DRAFT_MESH_DEVIATION_MM,
                                                     'angle_tolerance_deg': 10, 'max_triangles': 1000000}, 'mm')
        pieces = []
        with NativeStlSession(automation, model, settings,
                              bodies={str(com_get(body, 'Name')): body for body in bodies}) as session:
            for number, body in enumerate(bodies):
                target = folder / f'{number:03d}.stl'
                if not session.export(body, str(target)).get('ok') or not target.is_file():
                    return None
                pieces.append(np.asarray(automation._load_stl_triangles(str(target), 2000000), float).reshape(-1, 3, 3))
        return pieces or None
    except Exception:
        return None
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def keep_part_meshes(automation, doc, limit=64):
    """The tessellation of every part of the assembly without a shape
    program and without a mesh beside it, kept by part path (assembly_program.part_mesh_cache) for the drafts of the
    next analyze. Never fails the build."""
    import json
    import numpy as np
    from ..mesh_cleanup import write_binary_stl
    from .assembly_program import cached_part_mesh, part_mesh_cache
    from .assembly_reading import components as tree_components
    from .mesh_import import mesh_sidecar
    from .native_mesh import body_mesh
    done = set()
    try:
        for item in tree_components(automation, doc, recursive=True)[:limit * 4]:
            path = str(com_get(item, 'GetPathName', default='') or '')
            if not path.lower().endswith('.sldprt') or path.lower() in done or len(done) >= limit:
                continue
            done.add(path.lower())
            if Path(path).with_suffix('.shape.json').is_file() or mesh_sidecar(path).is_file() or \
                    cached_part_mesh(path) is not None:
                continue
            model = com_get(item, 'GetModelDoc2', default=None)
            bodies = list(com_get(model, 'GetBodies2', 0, True, default=None) or []) if model is not None else []
            bodies = [typed(body, 'IBody2') or body for body in bodies]
            pieces = native_part_mesh(automation, model, bodies) \
                if sum(int(com_get(body, 'GetFaceCount', default=0) or 0) for body in bodies) > NATIVE_MESH_FACES else None
            if pieces is None:
                pieces = []
                for body in bodies:
                    try:
                        pieces.append(body_mesh(body)['triangles'])
                    except Exception:
                        continue
            if not pieces:
                continue
            stl, facts = part_mesh_cache(path)
            stl.parent.mkdir(parents=True, exist_ok=True)
            write_binary_stl(stl, np.vstack(pieces))
            stat = Path(path).stat()
            facts.write_text(json.dumps({'path': path, 'size': stat.st_size, 'mtime_ns': stat.st_mtime_ns}),
                             encoding='utf-8')
    except Exception:
        pass                            # a draft aid: the build never depends on it


def _finish(automation, doc, path, code, program, names, status, started, extra=None, previous=None, made=None,
            clock=None, baseline=None, budget_sec=None, last=None):
    """Save, measure the checks and the mates, write the record. baseline: the check results of the last run (an
    edit), compared with this run's (answer baseline); last: the record of that run, whose results stand for the
    components that have not changed (check_reuse)."""
    from .assembly_reading import assembly_revision
    from .assembly_program import check_label, pocket_answers, unmeasured_of
    from .build_assembly import split_unmeasured, unmeasured_components
    clock = clock or _Clock()
    _save(doc)
    clock.lap('save')
    # The mates first. Components held by mates that do not hold stand
    # where no check means anything: the flipper edit of 17.12 swept 18 positions for 546 s, all in contact, and only
    # then said that the flip mate did not hold. Such a build skips the checks and answers MATE_NOT_HELD.
    mates = _mates_summary(automation, doc, program, names, made or {})
    clock.lap('mates_check')
    held = mates is None or (mates['holding'] == mates['count'] and not mates.get('over_defined'))
    # The components no check can measure, named in every answer.
    masters = {names[program['master']]} if program.get('master') in names else set()
    from .assembly_program import program_meshes
    unmeasured = unmeasured_components(automation, doc, expected_empty=masters, meshes=program_meshes(program, names))
    kept = {}
    if held:
        checks = native_checks(automation, doc, program, names, unmeasured, budget_sec, previous=last, state=kept)
    else:
        checks = [{**check, 'passed': False, 'skipped': True, 'reason': 'mates_not_held'}
                  for check in program['checks']]
    clock.lap('checks')
    revision = assembly_revision(automation, doc)
    keep_part_meshes(automation, doc)
    from .subassembly_draft import keep_subassemblies
    keep_subassemblies(automation, doc)
    record = _record(code, program, names, revision, previous, made, _placed(doc, program, names), checks)
    record.update(_observed(automation, doc, path))
    # H-02: dirty_reason compares the feature count of the saved assembly with this one.
    record['feature_count'] = int(com_get(doc, 'GetFeatureCount', default=0) or 0)
    if kept:
        record['check_state'] = kept
    write_assembly_record(path, record)
    if not held:
        failing = [item for item in mates['items'] if not item['holds']]
        raise ProgramError(
            'MATE_NOT_HELD', 'Mates do not hold after the build: ' + ', '.join(
                f"{item['name']} ({item.get('off') or 'error'})" for item in failing[:8]) +
            ('; over-defined: ' + ', '.join(mates['over_defined']) if mates.get('over_defined') else '') +
            '. The checks were skipped (they would measure components the mates do not hold)',
            mates=mates, checks='skipped', reason='mates_not_held', revision=revision, document=str(path),
            **({'history': extra['history']} if extra and extra.get('history') else {}))
    # H-03: a check passes only when it measured and passed (null, nothing measured, is not a pass).
    passed = all(item.get('passed') is True for item in checks) and (
        mates is None or (mates['holding'] == mates['count'] and not mates.get('over_defined')))
    components = _summary(program, names, doc)
    clock.lap('record')
    compared = compare_checks(baseline, checks) if baseline is not None else None
    inverse = {value: key for key, value in names.items()}
    # H-07: what the budget of the checks (or cancel_operation) left out.
    cut = [check_label(item) for item in checks if item.get('reason') in ('BUDGET', 'CANCELLED')]
    # H-04 p. 4: free components that stand away from their start pose (placed there by mates, or drifted).
    drift = _drift(doc, program, names)
    return {'status': status, 'kind': 'assembly', 'document': str(path), 'revision': revision,
            **({'checks_partial': True, 'not_checked': cut,
                'checks_stopped_by': next(item['reason'] for item in checks if item.get('reason') in
                                          ('BUDGET', 'CANCELLED'))} if cut else {}),
            **({'placement_drift': drift} if drift else {}),
            'name': program['name'], 'components': components, 'checks': checks,
            **({'mates': mates} if mates else {}), 'checks_passed': passed,
            'unmeasured_components': unmeasured_of(split_unmeasured(unmeasured)[0], inverse),
            **({'pockets': pocket_answers(program)} if program.get('pockets') else {}),
            **({'mesh_components': unmeasured_of(split_unmeasured(unmeasured)[1], inverse)}
               if split_unmeasured(unmeasured)[1] else {}),
            **({'baseline': compared} if compared is not None else {}), **(extra or {}),
            **({'parameters': {name: item['value'] for name, item in program['parameters'].items()}}
               if program.get('parameters') else {}),
            'record': str(sidecar(path)), 'elapsed_ms': round((time.monotonic() - started) * 1000),
            'timing_ms': clock.laps}


def _observed(automation, doc, path):
    """What the record keeps to recognise this state later: the revision with the state behind it and
    the bytes of the saved file."""
    from .assembly_identity import observed_entry
    from .assembly_reading import assembly_state, file_fingerprint
    try:
        fingerprint = file_fingerprint(str(path))
        return {'observed': observed_entry(str(path), assembly_state(automation, doc)),
                **({'native_file_sha256': fingerprint} if isinstance(fingerprint, str) else {})}
    except Exception:
        return {}


def _discard(automation, doc, path):
    """Undo a create that failed after its file was made: close the new assembly, delete its file and record."""
    try:
        automation.app.CloseDoc(close_name(doc))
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
    from .part_plans import refuse_unbuildable
    actions = part_actions(program, None, 'create')
    refuse_conflicts(actions)
    refuse_unbuildable(program, actions)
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


def begins(automation, phase):
    """The native work of a mutation starts here: a failure from now on says so in its answer (native_mutation_started),
    and its identical repeat is not run again by itself (request_execution.may_run_again)."""
    execution = getattr(automation, '_assembly_execution', None)
    if isinstance(execution, dict):
        execution.update(native_mutation_started=True, phase=phase)


def _create(automation, code, program, output_path, started, budget_sec=None, replace=False):
    if not isinstance(output_path, str) or not Path(output_path).is_absolute() or \
            Path(output_path).suffix.lower() != '.sldasm':
        raise ProgramError('INVALID_PATH', 'output_path is an absolute new .SLDASM path')
    if Path(output_path).exists():
        if not replace:
            raise ProgramError('OUTPUT_EXISTS', 'create makes a new assembly: the file exists (replace=true rebuilds '
                               'an assembly a program made, keeping it for revert)', path=output_path)
        from .assembly_replace import replace_assembly
        return replace_assembly(automation, code, program, output_path, started, _Clock(), budget_sec)
    from .same_name import program_files, refuse_taken
    refuse_taken(automation, program_files(program), 'the new assembly')
    begins(automation, 'create')
    Path(output_path).parent.mkdir(parents=True, exist_ok=True)
    clock = _Clock()
    parts, built = _build_parts(automation, program) if program.get('parts') else ([], [])
    if parts:
        clock.lap('parts')
    try:
        return _create_assembly(automation, code, program, output_path, started, clock, parts, budget_sec=budget_sec)
    except BaseException as exc:
        if built:
            # A create is all or nothing: the parts it built go with the assembly.
            from .assembly_parts import discard_parts
            removed = discard_parts(automation, built)
            if isinstance(exc, ProgramError):
                exc.details['discarded_parts'] = removed
        raise


def _require_added(added, words, **details):
    """The error of components that did not go in; a file of the same name from another folder has a code of its own."""
    if added.get('ok'):
        return
    named = added.get('reason') in ('DOCUMENT_NAME_TAKEN', 'COMPONENT_OTHER_FILE')
    raise ProgramError(added['reason'] if named else 'ASSEMBLY_FAILED', added['message'] if named else words,
                       **{key: added[key] for key in ('documents', 'close') if added.get(key)}, answer=added, **details)


def _create_assembly(automation, code, program, output_path, started, clock, parts, budget_sec=None):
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
            _require_added(added, 'The components were not placed')
            clock.lap('components')
            names = {item['name']: answer['component']
                     for item, answer in zip(program['components'], added['components'])}
            from .cancellation import check as stop_here
            stop_here('the ports and mates')            # The new file is discarded
            _make_ports(automation, doc, program, {port['name'] for port in program.get('ports') or []})
            clock.lap('ports')
            made = _make_mates(automation, doc, program, names,
                               {mate['name'] for mate in program.get('mates') or []}, {})
            clock.lap('mates')
            reset = _settle_free(automation, doc, program, names, made)
            extra = {**({'parts': parts} if parts else {}), **({'reset_to_start': reset} if reset else {})}
            return _finish(automation, doc, output_path, code, program, names, 'NATIVE_GEOMETRY_CREATED', started,
                           extra or None, made=made, clock=clock, budget_sec=budget_sec)
    except ProgramError as exc:
        # A create is all or nothing: the new file goes again, so the same output_path takes the corrected program.
        _discard(automation, doc, output_path)
        exc.details['discarded'] = str(output_path)
        raise


def moved_mesh_warnings(old, new, plan):
    """assembly_program.moved_mesh_warnings (A-1), imported when called: a server process that loaded an older
    assembly_program before this file changed on disk gives no warning instead of failing every assembly call (the
    MCP check of 6.46.0rc64 hit ImportError on a module-level import)."""
    try:
        from .assembly_program import moved_mesh_warnings as warnings_of
    except ImportError:
        return []
    return warnings_of(old, new, plan)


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


def _edit(automation, code, program, record, document_path, expected_revision, started, budget_sec=None):
    from .assembly_reading import assembly_revision
    clock = _Clock()
    doc = _active_assembly(automation, document_path)
    from .document_refresh import refuse_unsaved
    refuse_unsaved(automation, doc, document_path, 'Save the assembly before an edit of its program')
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
    from .same_name import loaded_files, program_files, refuse_mixed, refuse_taken
    refuse_mixed(doc, document_path)
    actions = part_actions(program, record['program'], 'edit') if program.get('parts') else []
    if actions:
        from .assembly_parts import refuse_conflicts
        from .part_plans import refuse_unbuildable
        refuse_conflicts(actions)
        refuse_unbuildable(program, actions)
    refuse_taken(automation, program_files(program), 'the assembly', held=loaded_files(doc),
                 reopened=any(item['action'] == 'rebuild' for item in actions))
    plan = plan_edit(record['program'], program, actions if program.get('parts') else None)
    # What can fail without SolidWorks comes before the history entry and the parts.
    # A-1: a bought part (a mesh) this edit moves while no check measures it.
    unchecked = moved_mesh_warnings(record['program'], program, plan)
    warnings = unchecked + [{'code': 'PART_CHANGED_OUTSIDE', 'component': item['component'], 'file': item['file'],
                 'message': 'the part was changed since this assembly built it; ' +
                            ('it was rebuilt from the assembly program (revert puts the change back)'
                             if item['action'] == 'rebuild' else 'it is kept as it is')}
                for item in actions if item.get('changed_outside')]
    rebuilt_files = {os.path.normcase(item['path']) for item in actions if item['action'] == 'rebuild'}
    clock.lap('open')
    begins(automation, 'native_edit')
    entry = keep_history(document_path)
    clock.lap('history')
    reports = []
    if plan.get('parts_build') or plan.get('parts_rebuild'):
        # AS6: the parts first (the assembly closed while a part is rebuilt); the history entry keeps their files.
        from .assembly_parts import update_parts
        doc, reports = update_parts(automation, program, actions, document_path, doc, entry)
        clock.lap('parts')
    try:
        return _change_assembly(automation, code, program, record, document_path, started, budget_sec, doc, names,
                                plan, actions, reports, warnings, rebuilt_files, entry, current, clock)
    except Exception as exc:
        # The entry of the history stays: mode=revert puts the assembly and the parts of this edit back.
        try:
            exc.details = {**(getattr(exc, 'details', None) or {}), 'history': str(entry),
                           **({'parts_changed': [{'component': item.get('component'), 'file': item.get('file'),
                                                  'action': item.get('action')} for item in reports]}
                              if reports else {})}
        except Exception:
            pass
        raise


def _change_assembly(automation, code, program, record, document_path, started, budget_sec, doc, names, plan, actions,
                     reports, warnings, rebuilt_files, entry, current, clock):
    """The changes of an edit in the assembly itself, after the history entry and the parts."""
    from .build_assembly import add_components, fix, set_transform
    # The tree and the graphics off inside one command scope, as for create.
    with read_scope(automation), build_scope(doc):
        model = typed(doc, 'IModelDoc2') or doc
        made = dict(record.get('mates') or {})
        # Parts changed on disk or in place (an edit of their own program): solved again.
        model.EditRebuild3()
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
            _require_added(added, 'Components were not placed', history=str(entry))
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
        # H-04 p. 2: a free component the rebuild left where its mates do not hold starts again from its start pose.
        reset = _settle_free(automation, doc, program, names, made)
        clock.lap('mates_settle')
        extra = {'plan': plan, 'history': str(entry), **({'reset_to_start': reset} if reset else {})}
        if actions:
            done = {item['component']: item for item in reports}
            extra['parts'] = [done.get(item['component']) or {'component': item['component'], 'file': item['file'],
                                                               'action': 'kept'} for item in actions]
        if warnings:
            extra['warnings'] = warnings
        return _finish(automation, doc, document_path, code, program, names, 'NATIVE_GEOMETRY_UPDATED', started,
                       extra, previous=current, made=made, clock=clock, baseline=record.get('checks') or [],
                       budget_sec=budget_sec, last=record)


BROKEN_MATE = 48            # swFeatureErrorMateBroken: an entity of the mate is gone (probe p41: a port rebuilt)


def _recheck_mates(automation, doc, program, plan, made, rebuilt_files):
    """AS6: a mate on a rebuilt part that no longer holds (its entity rebuilt, its intent off) is made again, and so
    is any mate of the program that SolidWorks calls broken or that is gone (probe p41: a port of a skeleton edited by
    its own program left both mates on it broken, error 48), or that the record does not have although the program does
    (it did not hold when a part was exchanged: held_replacement.mend_holders)."""
    for mate in program.get('mates') or []:
        if mate['name'] not in made and mate['name'] not in plan.get('mates_add', []):
            plan.setdefault('mates_add', []).append(mate['name'])
            plan.setdefault('mates_made_again', []).append(mate['name'])
    if not made:
        return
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


def _revert(automation, document_path, started, to=None):
    from .assembly_reading import assembly_revision
    entries = sorted(history_folder(document_path).glob('*.SLDASM'))
    if to is not None:
        # A named state (a pin or an id) stays kept, and what is there now goes into the history.
        from .state_history import find_state
        last = find_state(document_path, to)
    elif not entries:
        raise ProgramError('NO_HISTORY', 'No earlier state of this assembly is kept')
    else:
        last = entries[-1]
    doc = _active_assembly(automation, document_path)
    from .same_name import going_with, needed, refuse_taken
    refuse_taken(automation, needed(document_path, state=last), 'the assembly', reopened=True, leaving=going_with(doc))
    # AS6: the part files the edit rebuilt come back too; an open part with unsaved changes stops it first.
    from .assembly_parts import drop_entry_parts, refuse_dirty_parts, restore_parts
    manifest = refuse_dirty_parts(automation, last)
    if to is not None:
        from .document_refresh import refuse_unsaved
        refuse_unsaved(automation, doc, document_path, 'Save the assembly before a revert to a kept state, its state '
                                                       'now goes into the history')
    begins(automation, 'revert')
    if to is not None:
        from .assembly_parts import keep_entry_parts
        keep_entry_parts(keep_history(document_path), [item for item in (manifest or {}).get('rebuilt') or []
                                                       if Path(item['path']).is_file()])
    automation.app.CloseDoc(close_name(doc))
    shutil.copyfile(last, document_path)
    if last.with_suffix('.shape.json').is_file():
        shutil.copyfile(last.with_suffix('.shape.json'), sidecar(document_path))
    parts = restore_parts(automation, manifest)
    if to is None:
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
            'revision': assembly_revision(automation, doc), **({'restored_state': to} if to is not None else {}),
            'history_left': len(list(history_folder(document_path).glob('*.SLDASM'))), **parts,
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


def _progress_of(automation):
    """report(stage, done, total, **details) of a draft: the progress wait_operation shows."""
    runtime = getattr(automation, '_runtime', None)

    def report(stage, done, total, **details):
        if runtime is not None:
            try:
                runtime.record_progress(stage, completed=done, total=total, **details)
            except Exception:
                pass            # Telemetry never stops a draft.
    return report


def execute_assembly_program(automation, code=None, mode='analyze', output_path=None, document_path=None,
                             expected_revision=None, patch=None, parameters=None, checks_budget_sec=None,
                             replace=False, to=None, part_programs=None, poses=None, code_path=None):
    started = time.monotonic()
    if mode not in ('analyze', 'create', 'edit', 'revert'):
        raise ProgramError('INVALID_ARGUMENT', 'An assembly program takes mode analyze, create, edit or revert')
    if checks_budget_sec is not None and (isinstance(checks_budget_sec, bool) or
                                          not isinstance(checks_budget_sec, (int, float)) or
                                          not 1 <= checks_budget_sec <= 3600 or mode not in ('create', 'edit')):
        raise ProgramError('INVALID_ARGUMENT', 'checks_budget_sec is 1 to 3600 seconds, for create and edit of an '
                           'assembly program', argument='checks_budget_sec')
    if document_path is not None and (not isinstance(document_path, str) or not Path(document_path).is_absolute()):
        raise ProgramError('INVALID_PATH', 'document_path is the absolute path of the .SLDASM')
    if mode != 'analyze' and not automation.is_connected:
        # A server that has not talked to SolidWorks yet resolves no template (found through MCP after a restart).
        connected = automation.connect()
        if not connected.get('success'):
            raise ProgramError('SOLIDWORKS_UNAVAILABLE', str(connected.get('message') or 'SolidWorks is not connected'))
    if mode == 'revert':
        if parameters:
            raise ProgramError('INVALID_ARGUMENT', 'revert takes document_path and to only')
        return _revert(automation, document_path, started, to)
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
    if part_programs is not None or poses is not None:
        # Changed parts tried in the assembly before they are built.
        if mode != 'analyze' or record is None or not reused or parameters or part_programs is None:
            raise ProgramError('INVALID_ARGUMENT', 'part_programs (with poses) is for mode=analyze with document_path of a '
                               'built assembly, without code, patch and parameters', argument='part_programs')
        from .part_fit import fit
        return {'status': 'PROGRAM_VALIDATED', 'kind': 'assembly', 'name': record['program'].get('name'),
                'fit': fit(record, document_path, part_programs, poses, report=_progress_of(automation)),
                'elapsed_ms': round((time.monotonic() - started) * 1000)}
    target = output_path if mode == 'create' else (document_path or output_path)
    folder = str(Path(target).parent) if target else None

    def compiled(folder):
        return resolve(run_assembly_program(code, _overrides(record, code, patch, parameters, reused, folder), folder),
                       folder)
    if mode == 'analyze' and folder is None:
        # Without output_path the relative files are looked for beside the program file.
        from .subassembly_draft import compiled_in
        program, assumed = compiled_in(compiled, code_path)
    else:
        program, assumed = compiled(folder), None
    if mode == 'analyze':
        from .same_name import program_files, refuse_twins
        refuse_twins(program_files(program))
        answer = {'status': 'PROGRAM_VALIDATED', 'kind': 'assembly', 'name': program['name'],
                  **({'files_relative_to': assumed} if assumed else {}),
                  **({'stdout': program['stdout']} if program.get('stdout') else {}),
                  'program_hash': program_hash(program), **draft(program, _progress_of(automation)),
                  'elapsed_ms': round((time.monotonic() - started) * 1000)}
        actions = part_actions(program, record['program'] if record else None,
                               'edit' if record is not None else 'create') if program.get('parts') else None
        if actions is not None:
            from .part_plans import refuse_unbuildable
            refuse_unbuildable(program, actions)
            answer['parts'] = parts_answer(actions)
        if record is not None:
            answer['edit_plan'] = plan_edit(record['program'], program, actions)
            answer['warnings'] = list(answer.get('warnings') or []) + moved_mesh_warnings(
                record['program'], program, answer['edit_plan'])
        return answer
    if mode == 'create':
        return _create(automation, code, program, output_path, started, checks_budget_sec, replace)
    return _edit(automation, code, program, record, document_path, expected_revision, started, checks_budget_sec)
