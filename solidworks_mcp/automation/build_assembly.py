"""Helpers of execute_python for an assembly: components placed by
matrices, moved and fixed, their bodies in assembly coordinates, interference and clearance between components.

Every native call was probed on SolidWorks 2026 SP2.1 before it was written (12.12.2026, %TEMP%\\sw-mcp-asm\\probes):

- IAssemblyDoc.AddComponents3(paths VT_ARRAY|VT_BSTR, 16 numbers per component VT_ARRAY|VT_R8, coordinate systems
  VT_ARRAY|VT_BSTR of '') inserts many parts in one call, loads the files itself (invisible documents) and answers a
  tuple of components whose ArrayData reads back exactly; the components are not fixed. SolidWorks names a
  component after its file (block-1); a name given to its tree feature does not survive reopening (the plan's
  question 6), so the helpers answer the name SolidWorks gave.
- IComponent2.Select4(False, ISelectionMgr.CreateSelectData(), False) and IAssemblyDoc.FixComponent /
  UnfixComponent fix and release; IsFixed reads it back.
- IComponent2.Transform2 = IMathUtility.CreateTransform(16 numbers) moves a component, fixed or not; after
  EditRebuild3 the placement reads back as written (a component held by mates may be put back by the solver: the
  helper reads the placement again and says so).
- IComponent2.GetBodies3(swSolidBody, None) answers (bodies, ...) in part coordinates; a copy (IBody2.Copy2) moved
  by ApplyTransform(Transform2) lies in assembly coordinates, and a Boolean intersection of such copies gave the same
  132.104 mm3 as the interference manager (1.3-1.5 s per call), ClosestDistance of copies the 0.100 mm the
  clearance manager reported.
"""

from __future__ import annotations

import math
import os
import time

from .assembly_reading import (CONSTRAINED, LISTED, component_record, components as _tree_components, descendants,
                               is_assembly, transform_array)
from .assembly_transforms import PlacementError, difference, matrix16, placement, same_placement
from .com_utils import array_r8, com_get, read_scope, typed
from .script_helpers import _context

MODEL_SUFFIXES = ('.sldprt', '.sldasm')
SOLID, SHEET = 0, 1                    # swBodyType_e
MAX_COMPONENT_PAIRS = 400


def _assembly(doc=None):
    automation, doc = _context(doc)
    if doc is None:
        raise ValueError('No active document: run the script with execute_python(document_path=<the .SLDASM>)')
    if not is_assembly(doc):
        raise ValueError('The active document is not an assembly: run the script with '
                         'execute_python(document_path=<the .SLDASM>)')
    return automation, doc


def components(recursive=False, doc=None):
    """IComponent2 objects of the active assembly in the order of the FeatureManager tree; recursive adds the
    components inside subassemblies (their names are 'sub-1/part-1')."""
    automation, doc = _assembly(doc)
    return _tree_components(automation, doc, recursive=recursive)


def component(name, doc=None):
    """The component named name (IComponent2, e.g. 'block-1' or 'sub-1/part-1') or None."""
    automation, doc = _assembly(doc)
    return find_component(doc, str(name))


def find_component(doc, name):
    """A component by its Name2, nested ones too ('sub-1/part-1'): GetComponentByName finds only the top level
    (probe p31), a nested one is found through GetChildren of its parents."""
    assembly = typed(doc, 'IAssemblyDoc') or doc
    parts = name.split('/')
    found = assembly.GetComponentByName(parts[0])
    for depth in range(1, len(parts)):
        if found is None:
            return None
        wanted = '/'.join(parts[:depth + 1])
        found = next((child for child in (typed(item, 'IComponent2') or item for item in
                                          list(com_get(typed(found, 'IComponent2') or found, 'GetChildren',
                                                       default=None) or []))
                      if _name(child) == wanted), None)
    return (typed(found, 'IComponent2') or found) if found is not None else None


def _as_component(target, doc):
    if isinstance(target, str):
        found = component(target, doc)
        if found is None:
            raise ValueError(f'No component named {target!r}')
        return found
    return typed(target, 'IComponent2') or target


def _name(item):
    return str(com_get(item, 'Name2', default='') or '')


def transform_of(target, doc=None):
    """{component, at [x, y, z] mm, rotate [[axis, degrees], ...] (extrinsic X, Y, Z), axes (images of the part
    axes), fixed} of a component (object or name)."""
    automation, doc = _assembly(doc)
    item = _as_component(target, doc)
    return {'component': _name(item), **placement(transform_array(item)),
            'fixed': bool(com_get(item, 'IsFixed', default=False))}


def _resolve_file(doc, path):
    """An absolute model path; a relative one is taken from the folder of the (saved) assembly."""
    if not isinstance(path, str) or not path.strip():
        raise PlacementError('path is the file of a part or an assembly')
    if not os.path.isabs(path):
        folder = os.path.dirname(str(com_get(doc, 'GetPathName', default='') or ''))
        if not folder:
            raise PlacementError('a relative path needs a saved assembly: save it first or give an absolute path')
        path = os.path.join(folder, path)
    return os.path.normpath(path)


def add_components(items, doc=None):
    """Insert parts or subassemblies in one AddComponents3 call: items are {path, at=[0, 0, 0] mm, rotate=None,
    fixed=True}. Answers {ok, components: [{component, file, at, rotate, fixed, placed}], part_changed}; a refusal
    before anything changed has reason (FILE_NOT_FOUND, NOT_A_MODEL, INVALID_PLACEMENT)."""
    automation, doc = _assembly(doc)
    if not isinstance(items, (list, tuple)) or not items:
        return {'ok': False, 'reason': 'INVALID_PLACEMENT', 'message': 'items is a list of {path, at, rotate, fixed}',
                'part_changed': False}
    specs = []
    for index, item in enumerate(items):
        if not isinstance(item, dict) or 'path' not in item or set(item) - {'path', 'at', 'rotate', 'fixed'}:
            return {'ok': False, 'reason': 'INVALID_PLACEMENT', 'index': index, 'part_changed': False,
                    'message': 'every item is {path, at, rotate, fixed}'}
        try:
            path = _resolve_file(doc, item['path'])
            array = matrix16(item.get('at', (0., 0., 0.)), item.get('rotate'))
        except PlacementError as exc:
            return {'ok': False, 'reason': 'INVALID_PLACEMENT', 'index': index, 'message': str(exc),
                    'part_changed': False}
        if os.path.splitext(path)[1].lower() not in MODEL_SUFFIXES:
            return {'ok': False, 'reason': 'NOT_A_MODEL', 'index': index, 'path': path, 'part_changed': False,
                    'message': 'a component is a .SLDPRT or .SLDASM file'}
        if not os.path.isfile(path):
            return {'ok': False, 'reason': 'FILE_NOT_FOUND', 'index': index, 'path': path, 'part_changed': False}
        specs.append((path, array, bool(item.get('fixed', True))))
    import pythoncom
    from win32com.client import VARIANT
    assembly = typed(doc, 'IAssemblyDoc') or doc
    added = assembly.AddComponents3(VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_BSTR, [spec[0] for spec in specs]),
                                    VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8,
                                            [value for spec in specs for value in spec[1]]),
                                    VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_BSTR, [''] * len(specs)))
    found = [typed(item, 'IComponent2') or item for item in list(added or []) if item is not None]
    if len(found) != len(specs):
        return {'ok': False, 'reason': 'NOT_ADDED', 'requested': len(specs),
                'components': [_name(item) for item in found], 'part_changed': bool(found),
                'message': 'AddComponents3 inserted fewer components than asked'}
    answers = []
    for item, (path, array, fixed) in zip(found, specs):
        if fixed:
            _fix(doc, item, True)
        actual = transform_array(item)
        answer = {'component': _name(item), 'file': os.path.basename(path), **placement(actual),
                  'fixed': bool(com_get(item, 'IsFixed', default=False)), 'placed': same_placement(array, actual)}
        answer.pop('axes', None)
        if not answer['placed']:
            answer['requested'] = placement(array)
        answers.append(answer)
    ok = all(answer['placed'] and answer['fixed'] == spec[2] for answer, spec in zip(answers, specs))
    return {'ok': ok, 'components': answers, 'part_changed': True,
            **({} if ok else {'reason': 'PLACED_ELSEWHERE'})}


def add_component(path, at=(0., 0., 0.), rotate=None, fixed=True, doc=None):
    """Insert one part or subassembly with its origin at at (mm), turned by rotate ('y', 90 | [(axis, degrees), ...]
    | {'axes': rows}), fixed by default: {ok, component, file, at, rotate, fixed, placed, part_changed}."""
    answer = add_components([{'path': path, 'at': at, 'rotate': rotate, 'fixed': fixed}], doc)
    if not answer.get('components'):
        return answer
    return {'ok': answer['ok'], **answer['components'][0], 'part_changed': answer['part_changed'],
            **({'reason': answer['reason']} if 'reason' in answer else {})}


def _fix(doc, item, state):
    model = typed(doc, 'IModelDoc2') or doc
    model.ClearSelection2(True)
    data = com_get(com_get(model, 'SelectionManager'), 'CreateSelectData', default=None)
    selected = bool(item.Select4(False, data, False))
    assembly = typed(doc, 'IAssemblyDoc') or doc
    if selected:
        assembly.FixComponent() if state else assembly.UnfixComponent()
    model.ClearSelection2(True)
    return selected


def fix(target, state=True, doc=None):
    """Fix (state=True) or release a component: {ok, component, fixed, part_changed}."""
    automation, doc = _assembly(doc)
    item = _as_component(target, doc)
    before = bool(com_get(item, 'IsFixed', default=False))
    selected = _fix(doc, item, bool(state))
    after = bool(com_get(item, 'IsFixed', default=False))
    answer = {'ok': after == bool(state), 'component': _name(item), 'fixed': after, 'part_changed': after != before}
    if not answer['ok']:
        answer['reason'] = 'NOT_SELECTED' if not selected else 'REFUSED'
    return answer


SOLVING = {0: 'rigid', 1: 'flexible'}      # swComponentSolvingOption_e (SW2026 type library)
NO_SOLUTION = 5                            # swConstrainedStatus_e: swNoSolution


def constrained_states(item):
    """{name: GetConstrainedStatus} of a component and of every component inside it (None when unreadable)."""
    found = {}
    for each in [item] + descendants(item):
        try:
            found[_name(each)] = int(com_get(each, 'GetConstrainedStatus'))
        except Exception:
            found[_name(each)] = None
    return found


def newly_unsolved(before, after):
    """The names that read no solution after a change and did not before it."""
    return [name for name, status in after.items() if status == NO_SOLUTION and before.get(name) != NO_SOLUTION]


def solve_in_place(model, item):
    """Solve a component again where it stands: IComponent2.SetTransformAndSolve3 with the transform it has (this
    configuration), then EditRebuild3. True when SolidWorks accepted the solve."""
    try:
        done = bool(item.SetTransformAndSolve3(com_get(item, 'Transform2'), True))
    except Exception:
        done = False
    model.EditRebuild3()
    return done


def set_flexible(target, flexible=True, doc=None):
    """Make a subassembly component flexible (its own mates solve in this assembly, so its parts move against each
    other) or rigid again: {ok, component, solving, constrained, part_changed}; solved_again when it was solved again
    in place, NO_SOLUTION when SolidWorks leaves it or a part in it without a solution.

    Measured on SW2026 SP2.1 (13.12.2026, probe a1): IComponent2.Solving is read-only in the type library; the
    flexibility is written by IAssemblyDoc.CompConfigProperties6 on the selected component, with its suppression,
    visibility, referenced configuration, BOM and envelope flags given back as they were (they stayed unchanged), and
    only that instance changes (wheelsub-2 flexible, wheelsub-1 still rigid). The assembly is then dirty.
    Probe p7 (13.12.2026): an instance that no mate of this assembly ties and that is not fixed, turned flexible and
    rigid again, reads GetConstrainedStatus 5 (no solution) with every part in it, though nothing moved; EditRebuild3,
    ForceRebuild3, a Transform2 write, a save and reopen keep it (CompConfigProperties5 and 6 alike).
    SetTransformAndSolve3 with its own transform solves it again (2, under defined, kept by a save). A mated or fixed
    instance comes back solved, and that call left a mated one without a solution, so it runs only on a component the
    change left unsolved."""
    automation, doc = _assembly(doc)
    item = _as_component(target, doc)
    name = _name(item)
    if not list(com_get(item, 'GetChildren', default=None) or []) and \
            os.path.splitext(str(com_get(item, 'GetPathName', default='') or ''))[1].lower() != '.sldasm':
        return {'ok': False, 'reason': 'NOT_A_SUBASSEMBLY', 'component': name, 'part_changed': False,
                'message': 'only a subassembly component is rigid or flexible'}
    wanted = 1 if flexible else 0
    before = int(com_get(item, 'Solving', default=0) or 0)
    if before == wanted:
        return {'ok': True, 'component': name, 'solving': SOLVING[wanted], 'part_changed': False}
    # CompConfigProperties6 writes the referenced configuration too: it goes back as the component has it (the review
    # of 6.46.0rc33: UseNamedRefConfig was always True), and nothing is written when it cannot be read.
    use_named = com_get(item, 'UseNamedConfiguration', default=None)
    configuration = com_get(item, 'ReferencedConfiguration', default=None)
    if use_named is None or configuration is None or (bool(use_named) and not str(configuration)):
        return {'ok': False, 'reason': 'CONFIGURATION_UNREADABLE', 'component': name, 'part_changed': False,
                'message': 'the referenced configuration of the component could not be read, so it would not be kept'}
    model = typed(doc, 'IModelDoc2') or doc
    assembly = typed(doc, 'IAssemblyDoc') or doc
    states = constrained_states(item)
    model.ClearSelection2(True)
    data = com_get(com_get(model, 'SelectionManager'), 'CreateSelectData', default=None)
    if not bool(item.Select4(False, data, False)):
        return {'ok': False, 'reason': 'NOT_SELECTED', 'component': name, 'part_changed': False}
    try:
        assembly.CompConfigProperties6(
            int(com_get(item, 'GetSuppression2')), wanted, int(com_get(item, 'Visible')), bool(use_named),
            str(configuration), bool(com_get(item, 'ExcludeFromBOM', default=False)),
            bool(com_get(item, 'IsEnvelope', default=False)), 0)
    finally:
        model.ClearSelection2(True)
    model.EditRebuild3()
    item = find_component(doc, name) or item
    after = int(com_get(item, 'Solving', default=before) or 0)
    answer = {'ok': after == wanted, 'component': name, 'solving': SOLVING.get(after, str(after)),
              'part_changed': after != before}
    if not answer['ok']:
        answer['reason'] = 'REFUSED'
        return answer
    if newly_unsolved(states, constrained_states(item)):
        answer['solved_again'] = solve_in_place(model, item)
        item = find_component(doc, name) or item
    now = constrained_states(item)
    answer['constrained'] = CONSTRAINED.get(now.get(name), 'unknown')
    unsolved = newly_unsolved(states, now)
    if unsolved:
        # Not hidden: the solving stays as asked (part_changed), the answer names what has no solution and the way
        # back. Probe p7: fixing and releasing the instance solved a mated one that SetTransformAndSolve3 had left
        # unsolved, but not one without mates, so it is not tried here.
        answer.update(ok=False, reason='NO_SOLUTION', no_solution=unsolved[:LISTED],
                      message=f'{name} is {SOLVING[wanted]} now, but SolidWorks finds no solution for '
                              f'{", ".join(unsolved[:4])}, also after solving it again in place',
                      next=f'feature_health(document_path=<the .SLDASM>) names the mates with errors; '
                           f'set_flexible({name!r}, {not flexible}) makes it {SOLVING.get(before, before)} again')
    return answer


def set_transform(target, at=None, rotate=None, doc=None):
    """Place a component: at [x, y, z] mm (None keeps the position), rotate as in add_component (None keeps the
    rotation). Writes Transform2, rebuilds and reads the placement back: {ok, component, at, rotate, moved_mm,
    turned_deg, part_changed}; PLACED_ELSEWHERE when the placement read back differs (mates put it elsewhere)."""
    automation, doc = _assembly(doc)
    item = _as_component(target, doc)
    before = transform_array(item)
    try:
        wanted = matrix16(at if at is not None else [v * 1000. for v in before[9:12]], rotate)
    except PlacementError as exc:
        return {'ok': False, 'reason': 'INVALID_PLACEMENT', 'message': str(exc), 'component': _name(item),
                'part_changed': False}
    if rotate is None:
        wanted[0:9] = before[0:9]
    raw = com_get(automation.app, 'GetMathUtility')
    utility = typed(raw, 'IMathUtility') or raw
    item.Transform2 = utility.CreateTransform(array_r8(wanted))
    (typed(doc, 'IModelDoc2') or doc).EditRebuild3()
    after = transform_array(item)
    place = placement(after)
    change = difference(before, after)
    answer = {'ok': same_placement(wanted, after), 'component': _name(item), 'at': place['at'],
              'rotate': place['rotate'], **change, 'part_changed': not same_placement(before, after)}
    if not answer['ok']:
        answer.update(reason='PLACED_ELSEWHERE', requested=placement(wanted))
    return answer


def _bodies(item, kind=SOLID):
    got = item.GetBodies3(kind, None)
    found = got[0] if isinstance(got, tuple) else got
    return [typed(body, 'IBody2') or body for body in list(found or [])]


def bodies_of(target, kind='solid', doc=None):
    """Temporary copies of the bodies of a component in assembly coordinates (IBody2; measure them with volume,
    bbox or distance). The bodies of the part itself lie in part coordinates; a suppressed or lightweight component
    has none."""
    if kind not in ('solid', 'sheet'):
        raise ValueError("kind is 'solid' or 'sheet'")
    automation, doc = _assembly(doc)
    item = _as_component(target, doc)
    return [copy for _, copy in _placed_copies(item, SOLID if kind == 'solid' else SHEET)]


def _placed_copies(item, kind=SOLID):
    """[(body name, copy in assembly coordinates)] of a component; a subassembly has no bodies of its own and gives
    those of every part in it, whose Transform2 is already in the frame of the root assembly (probe p31)."""
    children = [typed(child, 'IComponent2') or child for child in list(com_get(item, 'GetChildren', default=None)
                                                                         or [])]
    if children:
        return [copy for child in children for copy in _placed_copies(child, kind)]
    transform = com_get(item, 'Transform2')
    copies = []
    for body in _bodies(item, kind):
        raw = body.Copy2(False)
        copy = typed(raw, 'IBody2') or raw
        if copy is None:
            continue
        copy.ApplyTransform(transform)
        copies.append((str(com_get(body, 'Name', default='') or ''), copy))
    return copies


def _box(bodies):
    boxes = [[float(v) * 1000. for v in list(com_get(body, 'GetBodyBox'))[:6]] for body in bodies]
    return [min(box[i] for box in boxes) for i in range(3)] + [max(box[i + 3] for box in boxes) for i in range(3)]


def _pair_evidence(doc, first, second, min_clearance_mm):
    """Overlap volume and least clearance of two components from every pair of their body copies."""
    from .body_relations import measure_pair
    volume, clearance, points, errors = 0., None, None, []
    for _, a in first:
        for _, b in second:
            evidence = measure_pair(doc, a, b, {'min_clearance_mm': min_clearance_mm})
            if evidence['relation'] == 'OVERLAP':
                volume += float(evidence['intersection_volume_mm3'] or 0.)
            elif evidence['relation'] in ('SEPARATED', 'CONTACT_OR_NEAR'):
                if clearance is None or evidence['clearance_mm'] < clearance:
                    clearance, points = evidence['clearance_mm'], evidence.get('closest_points_mm')
            else:
                errors.extend(item.get('code') for item in evidence['errors'])
    return volume, clearance, points, errors


def component_interference(automation, doc, names=None, min_clearance_mm=.1, max_pairs=200, manager=False):
    """Overlaps and clearances below min_clearance_mm among the top-level components (default all), measured on
    copies of their bodies in assembly coordinates; pairs whose boxes lie farther apart are skipped. manager=True
    also asks SolidWorks' interference manager (about 1.5 s) and says whether both agree."""
    from .body_relations import CLEARANCE_SLACK_MM, CONTACT_MM, box_distance
    started = time.perf_counter()
    if isinstance(min_clearance_mm, bool) or not isinstance(min_clearance_mm, (int, float)) or \
            not 0 <= min_clearance_mm <= 100:
        raise ValueError('min_clearance_mm is 0 to 100 mm')
    if isinstance(max_pairs, bool) or not isinstance(max_pairs, int) or not 1 <= max_pairs <= MAX_COMPONENT_PAIRS:
        raise ValueError(f'max_pairs is 1 to {MAX_COMPONENT_PAIRS}')
    with read_scope(automation):
        items = {_name(item): item for item in _tree_components(automation, doc)}
        if names is not None:
            missing = [name for name in names if name not in items]
            if missing:
                raise ValueError('No component named ' + ', '.join(map(repr, missing[:8])))
            items = {name: items[name] for name in names}
        copies, boxes, skipped = {}, {}, []
        for name, item in items.items():
            placed = _placed_copies(item)
            if not placed:
                skipped.append(name)
                continue
            copies[name] = placed
            boxes[name] = _box([copy for _, copy in placed])
        ordered = list(copies)
        margin = float(min_clearance_mm) + CLEARANCE_SLACK_MM
        candidates, pruned = [], 0
        for index, a in enumerate(ordered):
            for b in ordered[index + 1:]:
                gap = box_distance(boxes[a], boxes[b])
                if gap > margin:
                    pruned += 1
                else:
                    candidates.append((gap, a, b))
        candidates.sort()
        checked = candidates[:max_pairs]
        overlaps, close, unknown = [], [], []
        for _, a, b in checked:
            volume, clearance, points, errors = _pair_evidence(doc, copies[a], copies[b], min_clearance_mm)
            if volume > 0:
                overlaps.append({'a': a, 'b': b, 'volume_mm3': round(volume, 4)})
            elif clearance is not None and clearance + CLEARANCE_SLACK_MM < min_clearance_mm:
                close.append({'a': a, 'b': b, 'clearance_mm': round(clearance, 4),
                              **({'contact': True} if clearance <= CONTACT_MM else {}),
                              **({'points_mm': [[round(v, 3) for v in p] for p in points]} if points else {})})
            elif errors and clearance is None:
                unknown.append({'a': a, 'b': b, 'errors': errors[:3]})
        copies = None
    total = len(ordered) * (len(ordered) - 1) // 2
    answer = {'components': len(ordered), 'pairs': total, 'pruned_by_box': pruned, 'checked': len(checked),
              'not_checked': len(candidates) - len(checked), 'min_clearance_mm': float(min_clearance_mm),
              'overlaps': overlaps, 'too_close': close, 'unknown': unknown,
              'passed': not overlaps and not close and not unknown and len(candidates) == len(checked),
              'method': 'copies of the component bodies in assembly coordinates: Boolean intersection and '
                        'ClosestDistance (body_relations.measure_pair)',
              'elapsed_ms': round((time.perf_counter() - started) * 1000)}
    if skipped:
        answer['without_bodies'] = skipped[:24]
    if manager:
        answer['manager'] = manager_interference(doc, overlaps)
    return answer


def manager_interference(doc, overlaps=None):
    """SolidWorks' interference manager on the whole assembly: {count, items: [{components, volume_mm3}], agrees}
    (agrees: the same overlapping pairs and volumes within 0.1 % as the body copies found)."""
    started = time.perf_counter()
    manager = (typed(doc, 'IAssemblyDoc') or doc).InterferenceDetectionManager
    try:
        manager.TreatCoincidenceAsInterference = False
        manager.TreatSubAssembliesAsComponents = True
        manager.IncludeMultibodyPartInterferences = True
        manager.GetInterferenceCount()
        items = []
        for raw in list(manager.GetInterferences() or []):
            item = typed(raw, 'IInterference') or raw
            names = sorted(_name(typed(part, 'IComponent2') or part) for part in list(com_get(item, 'Components') or []))
            items.append({'components': names, 'volume_mm3': round(float(com_get(item, 'Volume')) * 1e9, 4)})
    finally:
        manager.Done()
    answer = {'count': len(items), 'items': items[:24], 'elapsed_ms': round((time.perf_counter() - started) * 1000)}
    if overlaps is not None:
        own = {tuple(sorted((item['a'], item['b']))): item['volume_mm3'] for item in overlaps}
        theirs = {}
        for item in items:
            key = tuple(item['components'][:2])
            theirs[key] = theirs.get(key, 0.) + item['volume_mm3']
        answer['agrees'] = set(own) == set(theirs) and all(
            math.isclose(own[key], theirs[key], rel_tol=1e-3, abs_tol=1e-3) for key in own)
    return answer


def clearance(a, b, doc=None):
    """The least distance between two components (all their bodies, in assembly coordinates) with its points, or
    the overlap volume when they interfere: {a, b, relation, clearance_mm, overlap_mm3, points_mm}."""
    automation, doc = _assembly(doc)
    first, second = _as_component(a, doc), _as_component(b, doc)
    with read_scope(automation):
        copies_a, copies_b = _placed_copies(first), _placed_copies(second)
        if not copies_a or not copies_b:
            return {'a': _name(first), 'b': _name(second), 'relation': 'UNKNOWN', 'reason': 'NO_BODIES'}
        volume, distance, points, errors = _pair_evidence(doc, copies_a, copies_b, 0.)
        copies_a = copies_b = None
    answer = {'a': _name(first), 'b': _name(second)}
    if volume > 0:
        answer.update(relation='OVERLAP', clearance_mm=0., overlap_mm3=round(volume, 4))
    elif distance is not None:
        answer.update(relation='SEPARATED' if distance > 1e-5 else 'CONTACT_OR_NEAR',
                      clearance_mm=round(distance, 6),
                      **({'points_mm': [[round(v, 4) for v in p] for p in points]} if points else {}))
    else:
        answer.update(relation='UNKNOWN', errors=errors[:3])
    return answer


def component_info(target=None, doc=None):
    """Records of the top-level components ({name, file, at, rotate, fixed, ...} as get_model_context lists them),
    or of one component."""
    automation, doc = _assembly(doc)
    if target is not None:
        return component_record(_as_component(target, doc))
    with read_scope(automation):
        return [component_record(item) for item in _tree_components(automation, doc)]


HELPERS = {'components': components, 'component': component, 'component_info': component_info,
           'transform_of': transform_of, 'add_component': add_component, 'add_components': add_components,
           'set_transform': set_transform, 'fix': fix, 'bodies_of': bodies_of, 'clearance': clearance,
           'set_flexible': set_flexible}
