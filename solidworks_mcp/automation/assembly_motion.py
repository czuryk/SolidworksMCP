"""Motion of an assembly without moving it: copies of the bodies of the
moving components are turned about the joint axis (or slid along it) position by position and measured against
copies of the other components, the first contact narrowed down by bisection (motion_rules.sweep). The model stays
where it is: no Transform2 is written, nothing is rebuilt.

Probed on SW2026 SP2.1 (12.12.2026, %TEMP%\\sw-mcp-asm\\probes p31, p32): IInterferenceDetectionMgr.
SetComponentsAndTransforms found no interference for a subassembly moved into a block (it did for parts in 06.12),
so the motion is measured on body copies; the bodies of a subassembly are those of the parts in it (GetChildren),
whose Transform2 is in the frame of the root assembly; IBody2.ApplyTransform of a turn about the axle axis moved the
copies; 24 positions of two bodies against one took 0.96 s (body_relations.measure_pair: Boolean intersection and
ClosestDistance).
"""

from __future__ import annotations

import time

from .assembly_reading import components as _tree_components
from .body_relations import CLEARANCE_SLACK_MM, box_distance, measure_pair
from .build_assembly import _assembly, _box, _name, _placed_copies, find_component
from .com_utils import array_r8, com_get, read_scope, typed
from .motion_rules import MotionError, motion_array, positions_of, sweep, unit

MARGIN_MM = 5.          # pairs whose boxes stay farther apart than this (plus the minimum clearance) are not measured


def native_sweep(automation, doc, moving, point, direction, kind, positions, min_clearance=0., ignore=(),
                 static=None):
    """Sweep the moving components (IComponent2) about or along the axis through point (mm) along direction against
    the static ones (default: every other top-level component), on copies of their bodies.
    {passed, margin_mm, closest, first_contact, contacts, moving, static, method, elapsed_ms, positions}
    (motion_rules.sweep)."""
    started = time.perf_counter()
    raw = com_get(automation.app, 'GetMathUtility')
    utility = typed(raw, 'IMathUtility') or raw
    ignored = {tuple(sorted(pair)) for pair in ignore or ()}
    with read_scope(automation):
        moving_names = [_name(item) for item in moving]
        if static is None:
            static = [item for item in _tree_components(automation, doc) if _name(item) not in moving_names]
        others = []
        for item in static:
            copies = [copy for _, copy in _placed_copies(item)]
            if copies:
                others.append((_name(item), copies, _box(copies)))
        bodies = [(_name(item), copy) for item in moving for _, copy in _placed_copies(item)]
        if not bodies:
            raise MotionError('NO_BODIES', 'the moving components have no solid bodies')
        current = [0.]
        margin = float(min_clearance) + MARGIN_MM

        def measure(position):
            delta = motion_array(kind, point, direction, position - current[0])
            transform = utility.CreateTransform(array_r8(delta))
            for _, copy in bodies:
                copy.ApplyTransform(transform)
            current[0] = position
            overlap, clearance, nearest, pairs = 0., None, None, {}
            for name, copy in bodies:
                box = _box([copy])
                for other, copies, other_box in others:
                    if tuple(sorted((name, other))) in ignored or box_distance(box, other_box) > margin:
                        continue
                    for item in copies:
                        evidence = measure_pair(doc, copy, item)
                        volume = float(evidence.get('intersection_volume_mm3') or 0.)
                        gap = evidence.get('clearance_mm')
                        key = (name, other)
                        if evidence['relation'] == 'OVERLAP' and volume > 0:
                            overlap, gap = overlap + volume, 0.
                            entry = pairs.get(key)
                            if entry is None or 'overlap_mm3' not in entry:
                                entry = pairs[key] = {'a': name, 'b': other, 'overlap_mm3': 0.}
                            entry['overlap_mm3'] = round(entry['overlap_mm3'] + volume, 4)
                        elif gap is not None and gap <= max(float(min_clearance), 0.) + CLEARANCE_SLACK_MM and \
                                key not in pairs:
                            pairs[key] = {'a': name, 'b': other, 'clearance_mm': round(gap, 6)}
                        if gap is not None and (clearance is None or gap < clearance):
                            clearance, nearest = gap, {'a': name, 'b': other}
            return {'overlap_mm3': overlap, 'clearance_mm': clearance, 'nearest': nearest,
                    'pairs': list(pairs.values())}
        result = sweep(positions, measure, float(min_clearance))
        bodies = others = None
    rows = result.pop('positions')
    return {**result, 'moving': moving_names, 'static': [_name(item) for item in static],
            'method': 'copies of the bodies (of a subassembly: of its parts) turned or slid position by position: '
                      'Boolean intersection and ClosestDistance; the model does not move',
            'elapsed_ms': round((time.perf_counter() - started) * 1000), 'positions': rows}


def axis_line(doc, axis):
    """(point mm, unit direction) of axis: (component, feature) with a reference axis or a port (its Z axis), or
    ((x, y, z), (dx, dy, dz)) in assembly mm."""
    from .assembly_mates import _entity_kind, entity_geometry
    if isinstance(axis, (list, tuple)) and len(axis) == 2 and all(isinstance(v, (list, tuple)) for v in axis):
        return [float(v) for v in axis[0]], unit([float(v) for v in axis[1]])
    if not isinstance(axis, (list, tuple)) or len(axis) != 2 or not isinstance(axis[1], str):
        raise MotionError('INVALID_JOINT', 'axis is (component, axis or port name) or ((x, y, z), (dx, dy, dz))')
    item = axis[0] if not isinstance(axis[0], str) else find_component(doc, axis[0])
    if item is None:
        raise MotionError('COMPONENT_NOT_FOUND', f'No component named {axis[0]!r}')
    item = typed(item, 'IComponent2') or item
    kind = _entity_kind(item, axis[1])
    feature = axis[1] + '_Axis' if kind == 'port' else axis[1]
    if kind not in ('port', 'axis'):
        raise MotionError('ENTITY_NOT_FOUND', f'{_name(item)} has no axis or port named {axis[1]!r}')
    line = entity_geometry(item, 'axis', feature)
    if line is None:
        raise MotionError('ENTITY_NOT_FOUND', f'the axis {feature!r} of {_name(item)} could not be read')
    return line['point'], unit(line['direction'])


def motion(moving, axis, angles=None, travel=None, min_clearance_mm=0., ignore=None, doc=None):
    """Turn (angles, degrees) or slide (travel, mm) the moving components (a component or a list; a subassembly
    moves as a whole) about or along axis without moving the model, and measure them against every other top-level
    component at each position: {passed, margin_mm, closest {position, clearance_mm, a, b}, first_contact {position,
    between, pairs} or None, contacts {count, runs, pairs} or None, positions [{position, clearance_mm (0 in an
    overlap), overlap_mm3, pairs}]}. axis: (component, axis or port name) or ((x, y, z), (dx, dy, dz)) mm; ignore:
    [(a, b)] pairs left out."""
    automation, doc = _assembly(doc)
    try:
        kind, positions = positions_of(angles, travel)
        items = []
        for target in (moving if isinstance(moving, (list, tuple)) else [moving]):
            found = find_component(doc, target) if isinstance(target, str) else (typed(target, 'IComponent2') or
                                                                                 target)
            if found is None:
                raise MotionError('COMPONENT_NOT_FOUND', f'No component named {target!r}')
            items.append(found)
        point, direction = axis_line(doc, axis)
        if isinstance(min_clearance_mm, bool) or not isinstance(min_clearance_mm, (int, float)) or \
                not 0 <= min_clearance_mm <= 100:
            raise MotionError('INVALID_CHECK', 'min_clearance_mm is 0 to 100')
        return native_sweep(automation, doc, items, point, direction, kind, positions, min_clearance_mm,
                            [tuple(pair) for pair in ignore or ()])
    except MotionError as exc:
        return {'passed': None, 'reason': exc.code, 'message': str(exc), **exc.details}


def children(target, doc=None):
    """Records of the components inside a subassembly component, every level ('sub-1/part-1'), with their
    placement in the frame of the root assembly."""
    from .assembly_reading import component_record
    automation, doc = _assembly(doc)
    item = find_component(doc, target) if isinstance(target, str) else (typed(target, 'IComponent2') or target)
    if item is None:
        raise ValueError(f'No component named {target!r}')
    found = []

    def walk(parent):
        for child in list(com_get(parent, 'GetChildren', default=None) or []):
            child = typed(child, 'IComponent2') or child
            found.append(component_record(child))
            walk(child)
    with read_scope(automation):
        walk(item)
    return found


HELPERS = {'motion': motion, 'children': children}
