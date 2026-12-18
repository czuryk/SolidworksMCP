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
from .build_assembly import (FAILING_UNMEASURED, _assembly, _box, _name, _placed_copies, failing_unmeasured,
                             find_component, split_unmeasured, unmeasured_components)
from .mesh_pairs import box_gap, pair_evidence
from .com_utils import array_r8, com_get, read_scope, typed
from .motion_rules import MotionError, motion_array, positions_of, sweep, unit

MARGIN_MM = 5.          # pairs whose boxes stay farther apart than this (plus the minimum clearance) are not measured


def native_sweep(automation, doc, moving, point, direction, kind, positions, min_clearance=0., ignore=(),
                 static=None, deadline=None, label=None, start_check=False, meshes=None, start_position=0.):
    """Sweep the moving components (IComponent2) about or along the axis through point (mm) along direction against
    the static ones (default: every other top-level component), on copies of their bodies.
    {passed, margin_mm, closest, first_contact, contacts, moving, static, method, elapsed_ms, positions}
    (motion_rules.sweep).

    every position is reported as progress (label, 'motion' by default);
    deadline (time.monotonic()) stops the sweep (partial); start_check aborts it when the pose as built overlaps.
    H-08: a component imported as graphics with a mesh (meshes {name: file}, or the <part>.mesh.stl beside its part)
    moves or stands by that mesh; its pairs are measured on meshes (the bodies of the others tessellated once at the
    start pose and moved with the joint), pairs of bodies as before."""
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
        # H-03 and H-08: what the copies cannot cover is named; a graphics component with a mesh is measured by it.
        unmeasured = unmeasured_components(automation, doc, items=list(moving) + list(static), meshes=meshes)
        mesh_moving, mesh_static, mesh_bodies, mesh_others = _mesh_items(moving, static, unmeasured, bodies, others)
        if not bodies and not mesh_moving:
            raise MotionError('NO_BODIES', 'the moving components have no solid bodies')
        # H-11: where the moving components stand on the joint (0: the start pose of the program).
        current = [float(start_position)]
        margin = float(min_clearance) + MARGIN_MM

        def measure(position):
            delta = motion_array(kind, point, direction, position - current[0])
            transform = utility.CreateTransform(array_r8(delta))
            for _, copy in bodies:
                copy.ApplyTransform(transform)
            current[0] = position
            pairs = {}
            overlap, clearance, nearest = measure_copies(doc, bodies, others, ignored, margin, min_clearance, pairs)
            if mesh_moving or mesh_static:
                # H-08: the pairs with a mesh, at this position of the joint (from the start pose).
                # The meshes were placed where the components stand (start_position on the joint).
                move = motion_array(kind, point, direction, position - float(start_position))
                movers = [(item, True) for item in mesh_moving] + [(item, False) for item in mesh_bodies]
                for mover, is_mesh in movers:
                    moved = mover.moved(move)
                    targets = list(mesh_static) + (list(mesh_others) if is_mesh else [])
                    for target in targets:
                        key = (mover.name, target.name)
                        if tuple(sorted(key)) in ignored or box_gap(moved.box, target.box) > margin:
                            continue
                        evidence = pair_evidence(moved, target, float(min_clearance))
                        volume = float(evidence.get('intersection_volume_mm3') or 0.) \
                            if evidence['relation'] == 'OVERLAP' else 0.
                        gap = 0. if volume > 0 else evidence.get('clearance_mm')
                        if evidence['relation'] == 'UNKNOWN':
                            pairs.setdefault(key, {'a': mover.name, 'b': target.name, 'unknown': True,
                                                   'method': 'mesh'})
                            continue
                        if volume > 0:
                            overlap += volume
                            entry = pairs.get(key)
                            if entry is None or 'overlap_mm3' not in entry:
                                entry = pairs[key] = {'a': mover.name, 'b': target.name, 'overlap_mm3': 0.,
                                                      'method': 'mesh'}
                            entry['overlap_mm3'] = round(entry['overlap_mm3'] + volume, 4)
                        elif gap is not None and gap <= max(float(min_clearance), 0.) + CLEARANCE_SLACK_MM and \
                                key not in pairs:
                            pairs[key] = {'a': mover.name, 'b': target.name, 'clearance_mm': round(gap, 6),
                                          'method': 'mesh'}
                        if gap is not None and (clearance is None or gap < clearance):
                            clearance, nearest = gap, {'a': mover.name, 'b': target.name}
            return {'overlap_mm3': overlap, 'clearance_mm': clearance, 'nearest': nearest,
                    'pairs': list(pairs.values())}
        stage = label or 'motion'
        runtime = getattr(automation, '_runtime', None)

        def progress(done, total):
            if runtime is not None:
                try:
                    runtime.record_progress(stage, completed=done, total=total, unit='positions')
                except Exception:
                    pass        # Telemetry never stops a check.
        result = sweep(positions, measure, float(min_clearance), progress=progress, deadline=deadline,
                       start_check=start_check)
        bodies = others = None
    rows = result.pop('positions')
    failing = failing_unmeasured(unmeasured)
    if failing:
        result.update(passed=False, reason='UNMEASURED')
    return {**result, 'moving': moving_names, 'static': [_name(item) for item in static],
            'unmeasured_components': split_unmeasured(unmeasured)[0],
            **({'mesh_components': [item.name for item in list(mesh_moving) + list(mesh_static)]}
               if mesh_moving or mesh_static else {}),
            'method': 'copies of the bodies (of a subassembly: of its parts) turned or slid position by position: '
                      'Boolean intersection and ClosestDistance; the model does not move' +
                      ('; components imported as graphics by their meshes (manifold3d)'
                       if mesh_moving or mesh_static else ''),
            'elapsed_ms': round((time.perf_counter() - started) * 1000), 'positions': rows}


def measure_copies(doc, bodies, others, ignored, margin, min_clearance, pairs):
    """(overlap mm3, least clearance, nearest {a, b}) of the moving copies bodies [(name, copy)] against others
    [(name, [copies], box)] where they are now; pairs {(a, b): entry} receives the overlaps and the clearances below
    min_clearance. Pairs in ignored (sorted tuples) and boxes farther apart than margin are left out. Shared by the
    motion of components (native_sweep) and of the bodies of a part (part_motion, R-06)."""
    overlap, clearance, nearest = 0., None, None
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
    return overlap, clearance, nearest


def _mesh_items(moving, static, unmeasured, bodies, others):
    """H-08: (moving meshes, static meshes, moving body tessellations, static body tessellations) as MeshItems at the
    start pose; the tessellations only when a mesh needs them (a static mesh: the moving bodies; a moving mesh: the
    static bodies)."""
    from .assembly_reading import transform_array
    from .mesh_pairs import MeshItem, part_triangles, placed
    from .native_mesh import body_mesh
    with_mesh = {entry['component']: entry['mesh'] for entry in unmeasured if entry.get('mesh')}
    if not with_mesh:
        return [], [], [], []

    def items_of(components):
        found = []
        for item in components:
            for target in [item] + _descendants(item):
                name = _name(target)
                if name in with_mesh:
                    triangles = part_triangles(with_mesh[name])
                    if triangles is not None and len(triangles):
                        found.append(MeshItem(name, placed(triangles, transform_array(target)),
                                              source=with_mesh[name]))
        return found
    mesh_moving, mesh_static = items_of(moving), items_of(static)
    mesh_bodies, mesh_others = [], []
    if mesh_static:
        grouped = {}
        for name, copy in bodies:
            grouped.setdefault(name, []).append(body_mesh(copy)['triangles'])
        mesh_bodies = [_solid_item(name, pieces) for name, pieces in grouped.items()]
    if mesh_moving:
        mesh_others = [_solid_item(name, [body_mesh(copy)['triangles'] for copy in copies])
                       for name, copies, _ in others]
    return mesh_moving, mesh_static, mesh_bodies, mesh_others


def _solid_item(name, pieces):
    """MeshItem of the tessellated bodies of one component: one closed solid per body, then their union."""
    import numpy as np
    from .mesh_pairs import MeshItem, solid_of
    solids = [solid_of(piece) for piece in pieces]
    item = MeshItem(name, np.vstack(pieces), solid=False, source='bodies')
    if solids and all(found is not None for found in solids):
        from manifold3d import Manifold, OpType
        item.solid = solids[0] if len(solids) == 1 else Manifold.batch_boolean(solids, OpType.Add)
    return item


def _descendants(item):
    from .assembly_reading import descendants
    try:
        return descendants(item)
    except Exception:
        return []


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
        # H-03: a sweep that could not run is not a pass.
        return {'passed': False, 'reason': exc.code, 'message': str(exc), **exc.details}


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
