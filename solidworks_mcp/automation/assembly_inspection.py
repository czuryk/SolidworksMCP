"""inspect_model of an assembly: interference of every pair of components
and body_pairs whose endpoints are components, measured on copies of their bodies in assembly coordinates (the
measures of build_assembly, probed on SW2026: the same volumes as SolidWorks' interference manager and the same
0.100 mm as its clearance manager). 6.46.0rc15 (the rest of AS5): motion turns or slides components about or along
an axis position by position without moving the model (assembly_motion.motion, the script helper) and answers the
summary a motion check of an assembly program answers; verbose=true keeps every position.
"""

from __future__ import annotations

import math

from ..shape_program import ProgramError
from .com_utils import com_get, read_scope

PART_ONLY = ('sections', 'printability', 'insertion', 'components')
MOTION_KEYS = {'moving', 'axis', 'angles', 'travel', 'min_clearance_mm', 'ignore'}


def _vector(value, what):
    if not isinstance(value, (list, tuple)) or len(value) != 3 or any(
            isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in value):
        raise ProgramError('INVALID_ARGUMENT', f'motion: {what} is [x, y, z]')
    return [float(v) for v in value]


def motion_options(motion):
    """The motion argument of inspect_model checked before any read: {moving [names], axis (component, feature) or
    ((point), (direction)), kind, positions, min_clearance_mm, ignore [(a, b)]}; None without one."""
    if motion is None:
        return None
    if isinstance(motion, dict) and 'joints' in motion:
        # Joints of bodies inside a part.
        from .part_motion import part_motion_options
        return part_motion_options(motion)
    from .motion_rules import MotionError, positions_of
    if not isinstance(motion, dict) or set(motion) - MOTION_KEYS:
        raise ProgramError('INVALID_ARGUMENT', 'motion is {moving, axis, angles or travel, min_clearance_mm, ignore}',
                           unknown=sorted(set(motion) - MOTION_KEYS) if isinstance(motion, dict) else None)
    moving = motion.get('moving')
    moving = [moving] if isinstance(moving, str) else moving
    if not isinstance(moving, list) or not moving or len(moving) > 16 or \
            any(not isinstance(name, str) or not name for name in moving):
        raise ProgramError('INVALID_ARGUMENT', 'motion: moving is a list of component names (as get_model_context '
                           'lists them, e.g. wheel-1 or car-1/wheel-1)')
    axis = motion.get('axis')
    if isinstance(axis, dict) and set(axis) == {'component', 'feature'} and \
            all(isinstance(axis[key], str) and axis[key] for key in axis):
        line = (axis['component'], axis['feature'])
    elif isinstance(axis, dict) and set(axis) == {'point', 'direction'}:
        line = (_vector(axis['point'], 'axis point'), _vector(axis['direction'], 'axis direction'))
        if math.sqrt(sum(v * v for v in line[1])) < 1e-12:
            raise ProgramError('INVALID_ARGUMENT', 'motion: the axis direction is zero')
    else:
        raise ProgramError('INVALID_ARGUMENT', 'motion: axis is {component, feature} (a reference axis or a port of '
                           'that component) or {point, direction} in assembly mm')
    try:
        kind, positions = positions_of(motion.get('angles'), motion.get('travel'))
    except MotionError as exc:
        raise ProgramError('INVALID_ARGUMENT', f'motion: {exc}') from None
    clearance = motion.get('min_clearance_mm', 0.)
    if isinstance(clearance, bool) or not isinstance(clearance, (int, float)) or not 0 <= clearance <= 100:
        raise ProgramError('INVALID_ARGUMENT', 'motion: min_clearance_mm is 0 to 100')
    ignore = []
    for pair in motion.get('ignore') or []:
        if not isinstance(pair, (list, tuple)) or len(pair) != 2 or not all(isinstance(v, str) for v in pair):
            raise ProgramError('INVALID_ARGUMENT', 'motion: ignore is a list of [component, component] pairs')
        ignore.append(tuple(pair))
    return {'moving': moving, 'axis': line, 'kind': kind, 'positions': positions,
            'min_clearance_mm': float(clearance), 'ignore': ignore}


def _motion(doc, motion):
    """The motion of inspect_model: the sweep of the script helper motion, its rows kept in positions (the compact
    answer gives their span); a sweep that cannot be made is the error of the call."""
    from .assembly_motion import motion as sweep
    found = sweep(motion['moving'], motion['axis'], motion['positions'] if motion['kind'] == 'turn' else None,
                  motion['positions'] if motion['kind'] == 'slide' else None, motion['min_clearance_mm'],
                  motion['ignore'], doc=doc)
    if found.get('reason') and 'positions' not in found:
        # A sweep that could not be made (no axis, no bodies). A sweep that ran keeps its reason in the answer
        # (UNMEASURED components, BUDGET).
        details = {key: value for key, value in found.items() if key not in ('passed', 'reason', 'message')}
        raise ProgramError(found['reason'], f"motion: {found.get('message')}", **details)
    return {'motion': motion['kind'], **found, 'min_clearance_mm': motion['min_clearance_mm'],
            **({'ignore': [list(pair) for pair in motion['ignore']]} if motion['ignore'] else {})}


def _refuse(name):
    instead = {'insertion': "asm.check.insertion('lid-1', direction=(0, 0, -1), distance=40)"}.get(name)
    raise ProgramError('ASSEMBLY_NOT_SUPPORTED', f'{name} of inspect_model measures the bodies of a part; on an '
                       'assembly inspect_model takes interference (component names in bodies), body_pairs whose '
                       'endpoints are {"component": name}, motion and checks' + (
                           f': checks="{instead}"' if instead else ''), option=name)


def _clearance_check(query, volume, distance, unmeasured=False):
    """The clearance_check of a pair of components. unmeasured: a pair of their bodies could not be measured, so
    a distance within the limits passes nothing (passed null, reason UNMEASURED); one that fails them still fails."""
    from .body_relations import CLEARANCE_SLACK_MM
    low, high = query.get('min_clearance_mm', 0), query.get('max_clearance_mm', math.inf)
    if volume > 0:
        passed, strict = False, None
    elif distance is None:
        passed, strict = None, None
    else:
        strict = low <= distance <= high
        passed = distance + CLEARANCE_SLACK_MM >= low and distance - CLEARANCE_SLACK_MM <= high
    check = {**{key: query[key] for key in ('min_clearance_mm', 'max_clearance_mm') if key in query},
             'passed': passed, 'numeric_slack_mm': CLEARANCE_SLACK_MM}
    if distance is not None:
        check['raw_mm'] = round(distance, 6)
    if unmeasured and passed is not False:
        check.update(passed=None, reason='UNMEASURED')
    elif passed and strict is False:
        check['within_numeric_tolerance'] = True
    return check


def _joined(copies):
    """One tessellation {triangles, normals} of body copies (H-18: zone and local_minima of components)."""
    import numpy as np
    from .native_mesh import body_mesh
    meshes = [body_mesh(copy) for _, copy in copies]
    return {'triangles': np.vstack([mesh['triangles'] for mesh in meshes]),
            'normals': np.vstack([mesh['normals'] for mesh in meshes])}


def _pairs(automation, doc, queries):
    from .pair_order import pair_memory
    with pair_memory():
        return _measured_pairs(automation, doc, queries)


def _measured_pairs(automation, doc, queries):
    from .assembly_reading import components, known_names
    from .build_assembly import _pair_evidence, _placed_copies, find_component
    found = {str(com_get(item, 'Name2')): item for item in components(automation, doc)}
    results, cache = [], {}

    def copies(ref):
        if set(ref) != {'component'}:
            raise ProgramError('ASSEMBLY_NOT_SUPPORTED', 'An endpoint of body_pairs on an assembly is {"component": '
                               'name}: a component of the assembly', endpoint=ref)
        name = known_names(doc, [ref['component']], found)[0]
        if name not in found and '/' in name:
            # A part inside a subassembly, 'sub-1/part-1'.
            nested = find_component(doc, name)
            if nested is not None:
                found[name] = nested
        if name not in found:
            raise ProgramError('UNKNOWN_COMPONENT', f'No component named {name} (a part inside a subassembly is '
                               "'sub-1/part-1')", known=sorted(found)[:64])
        if name not in cache:
            cache[name] = _placed_copies(found[name])
            if not cache[name]:
                raise ProgramError('BODY_NOT_FOUND', f'Component {name} has no bodies (suppressed, lightweight or '
                                   'empty)', component=name)
        return name, cache[name]

    for query in queries:
        a, first = copies(query['a'])
        b, second = copies(query['b'])
        if a == b:
            raise ProgramError('BODY_PAIR_SCOPE', 'Choose two distinct components')
        detail = {}
        volume, distance, points, errors = _pair_evidence(doc, first, second, query.get('min_clearance_mm', 0.),
                                                          detail=detail)
        relation = ('OVERLAP' if volume > 0 else 'UNKNOWN' if distance is None else
                    'SEPARATED' if distance > 1e-5 else 'CONTACT_OR_NEAR')
        item = {'id': query['id'], 'a': query['a'], 'b': query['b'], 'relation': relation,
                'clearance_mm': 0. if volume > 0 else (round(distance, 6) if distance is not None else None),
                'intersection_volume_mm3': round(volume, 6),
                'method': 'copies of the component bodies in assembly coordinates: ClosestDistance, and the Boolean '
                          'intersection where bodies touch or one could hold the other'}
        if detail.get('nearest') and volume == 0:
            item['nearest_bodies'] = list(detail['nearest'])
        if points:
            item['closest_points_mm'] = [[round(v, 4) for v in point] for point in points]
        if errors:
            item.update(errors=errors[:3], unmeasured_bodies=detail.get('failed', [])[:8])
        if 'min_clearance_mm' in query or 'max_clearance_mm' in query:
            item['clearance_check'] = _clearance_check(query, volume, distance, bool(errors))
        if query.get('fit_check'):
            from .fit_checks import analytic_faces, coaxial_fits
            fits = []
            for _, body_a in first:
                for _, body_b in second:
                    fits.extend(coaxial_fits(analytic_faces(body_a), analytic_faces(body_b)))
            item['fit_check'] = {'fits': fits, 'method': 'analytic cylinders of the body copies, coaxial within '
                                                         '0.25 mm and 1 deg; radial = hole minus pin radius'}
        if query.get('zone') or query.get('local_minima'):
            # H-18: zone and local_minima on the tessellation of the body copies in assembly coordinates.
            from .body_relations import _failure, zone_and_minima
            try:
                item.update(zone_and_minima(query, _joined(first), _joined(second)))
            except Exception as exc:
                item['local_error'] = _failure('local', exc)
        results.append(item)
    return results


def _facts(automation, doc):
    """Component facts when no check is asked: name, file, bodies, volume and box in assembly coordinates."""
    from .assembly_reading import components
    from .build_assembly import _box, _placed_copies
    facts = []
    for item in components(automation, doc):
        copies = _placed_copies(item)
        fact = {'name': str(com_get(item, 'Name2')), 'file': str(com_get(item, 'GetPathName')).split('\\')[-1],
                'bodies': len(copies)}
        if copies:
            box = _box([copy for _, copy in copies])
            fact.update(volume_mm3=round(sum(float(com_get(copy, 'GetMassProperties', 1.0)[3]) * 1e9
                                             for _, copy in copies), 6),
                        bbox={'min': [round(v, 4) for v in box[:3]], 'max': [round(v, 4) for v in box[3:]]})
        facts.append(fact)
    return facts


def inspect_assembly(automation, doc, document_path, revision, components=None, sections=None, precision='summary',
                     body_pairs=None, printability=None, interference=None, insertion=None, motion=None, checks=None):
    """The answer of inspect_model for an assembly (the options are validated by the caller)."""
    meshes = precision == 'tessellation'
    for name, value in (('sections', sections), ('printability', printability), ('insertion', insertion),
                        ('components', None if meshes else components)):
        if value not in (None, [], ()):
            _refuse(name)
    if precision not in ('summary', 'tessellation'):
        _refuse(f'precision={precision}')
    answer = {'document': str(document_path), 'revision': revision, 'kind': 'assembly'}
    with read_scope(automation):
        if interference is not None:
            from .build_assembly import component_interference
            answer['interference'] = component_interference(
                automation, doc, interference.get('bodies'), interference['min_clearance_mm'],
                interference['max_pairs'], internal=bool(interference.get('include_internal')))
        if body_pairs:
            answer['body_pairs'] = _pairs(automation, doc, body_pairs)
        if interference is None and not body_pairs and motion is None and not meshes and checks is None:
            answer['components'] = _facts(automation, doc)
    if meshes:
        # The export mesh of every part in one call.
        from .mesh_health import assembly_meshes
        answer['tessellation'] = assembly_meshes(automation, doc, components)
    if motion is not None:
        # The sweep opens its own command scope (assembly_motion.native_sweep).
        answer['motion'] = _motion(doc, motion)
    if checks is not None:
        # The checks of an assembly program without an edit.
        from .live_checks import run_checks
        answer.update(run_checks(automation, doc, document_path, checks))
    return answer
