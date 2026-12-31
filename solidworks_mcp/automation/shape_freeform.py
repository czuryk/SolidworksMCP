"""Native planes, outlines, curves and extrudes of shape programs.

Every entity is placed from the resolved numbers of the program (shape_freeform.plan_freeform): planes through
three exact 3D-sketch points, outline entities mapped into the native sketch frame with ModelToSketchTransform,
splines through points, no equations. The components are rebuilt when those numbers change.

An extrude is built once with the flags that follow from its plan and then checked: the material it added or
removed lies on the side of the outline plane it was asked for (the centroid of the change), and along a ray
from a point inside the profile it ends where it should (depth, the end body or face, the offset). A variant
that fails is deleted again (its outline stays) and the other direction or offset side is tried once, then
EXTRUDE_DIRECTION_UNRESOLVED lists both attempts. Flags measured on SW2026 SP2.1 (6.37, extrude_checked): a boss
with Dir=False runs along the sketch normal, a cut against it; Ddir1=True grows the profile away from the
sketch; an offset cut past the face from above needed OffsetReverse1=True.
"""

from __future__ import annotations

import math

import pythoncom
from win32com.client import VARIANT

from ..shape_freeform import (FACE_ENDS, add, ahead, check_projection, dot, norm, scale, sub)
from ..shape_program import ProgramError
from .com_utils import array_r8, com_get, resolve_solidworks_constant, typed
from .shape_parametric import persist

END_TOLERANCE_MM = 0.02       # an extrude ends within this of where it should along the interior ray
FACE_TOLERANCE_MM = 1e-4      # a ray hit lies on the end face
NO_CHANGE_MM3 = 1e-6
# A variant whose change of volume is the draft's (manifold3d, exact for
# blind, mid_plane and through_all ends) within 2 % + 0.5 mm3 is the planned extrude, whatever one ray says.
DRAFT_VOLUME_RELATIVE, DRAFT_VOLUME_MM3 = .02, .5
# An extrude that ends at a face is drafted from rays against the draft of that face,
# so its volume counts within 1 %, and only when every ray met the face.
FACE_VOLUME_RELATIVE = .01


def build_freeform(c, spec):
    from ..shape_freeform import SHEET_KINDS, SWEPT_KINDS
    if spec['kind'] in ('split_region', 'trim_sheet'):
        from .shape_regions import build_region, build_trim
        return (build_region if spec['kind'] == 'split_region' else build_trim)(c, spec)
    if spec['kind'] == 'groove':
        from .shape_recipes import build_groove
        return build_groove(c, spec)
    if spec['kind'] == 'cosmetic_thread':
        from .shape_threads import build_cosmetic_thread
        return build_cosmetic_thread(c, spec)
    if spec['kind'] in SHEET_KINDS:
        from .shape_sheets import build_sheet
        return build_sheet(c, spec)
    if spec['kind'] in SWEPT_KINDS:
        from .shape_constructors import build
        return build(c, spec)
    {'plane': build_plane, 'port': build_port, 'outline': build_outline, 'curve': build_curve,
     'surface_curve': build_surface_curve, 'extrude': build_extrude}[spec['kind']](c, spec)


# ---------------------------------------------------------------------------------------------
# Native helpers
# ---------------------------------------------------------------------------------------------

def ray_hits(doc, bodies, origins, direction):
    """Per ray from origins (mm) along direction against the bodies: every hit ahead of it, nearest first, as
    {distance, point, normal, body (index), enter, exit}."""
    options = resolve_solidworks_constant('swRayPtsOptsENTRY_EXIT') | resolve_solidworks_constant('swRayPtsOptsNORMALS')
    enter, leave = (resolve_solidworks_constant('swRayPtsResultsENTER'),
                    resolve_solidworks_constant('swRayPtsResultsEXIT'))
    points = [origins] if isinstance(origins[0], (int, float)) else list(origins)
    results = [[] for _ in points]
    extension = typed(doc.Extension, 'IModelDocExtension')
    native_bodies = VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_DISPATCH, list(bodies))
    for start in range(0, len(points), 1000):
        chunk = points[start:start + 1000]
        count = int(extension.RayIntersections(
            native_bodies, array_r8([v / 1000. for p in chunk for v in p]), array_r8(list(direction) * len(chunk)),
            options, 1e-8, 1e-7, True) or 0)
        values = list(com_get(doc, 'GetRayIntersectionsPoints') or []) if count > 0 else []
        for hit in range(count if len(values) == 9 * count else 0):
            row = values[9 * hit:9 * hit + 9]
            ray = int(row[1])
            if not 0 <= ray < len(chunk):
                continue
            xyz = tuple(v * 1000. for v in row[3:6])
            distance = dot(sub(xyz, chunk[ray]), direction)
            if distance > -1e-6:
                flags = int(row[2])
                results[start + ray].append({'distance': distance, 'point': xyz, 'normal': tuple(row[6:9]),
                                             'body': int(row[0]), 'enter': bool(flags & enter),
                                             'exit': bool(flags & leave)})
    for hits in results:
        hits.sort(key=lambda item: item['distance'])
    return results


def live_body(c, component, role):
    """The one live body of a component, or an error naming the component that consumed it."""
    item = c.components.get(component) or {}
    bodies = item.get('bodies') or []
    if not bodies and item.get('consumed_by'):
        raise ProgramError('HOST_CONSUMED', f"{role} {component} is consumed by {item['consumed_by']}",
                           component=c.component, host=component, consumed_by=item['consumed_by'], stage=c.stage)
    c.require(len(bodies) == 1, f'{role} {component} must own one live body, it has {len(bodies)}',
              'EXTRUDE_BODY_SCOPE', host=component)
    body = c.a._find_body(c.doc, bodies[0])
    c.require(body is not None, f'The body {bodies[0]} of {component} is missing', 'NATIVE_BODY_MAPPING_STALE')
    return body


def component_bodies(c, component):
    """The live body objects of a component (none when it was consumed)."""
    found = []
    for name in (c.components.get(component) or {}).get('bodies') or []:
        body = c.a._find_body(c.doc, name)
        c.require(body is not None, f'The body {name} of {component} is missing', 'NATIVE_BODY_MAPPING_STALE')
        found.append(body)
    return found


def refplane_normal(feature):
    """The unit normal of a native reference plane: the third row of IRefPlane.Transform."""
    plane = typed(com_get(feature, 'GetSpecificFeature2'), 'IRefPlane')
    data = list(com_get(com_get(plane, 'Transform'), 'ArrayData'))
    return tuple(float(v) for v in data[6:9])


def mass(bodies):
    """(volume mm3, centroid mm) of bodies."""
    volume, moment = 0., [0., 0., 0.]
    for body in bodies:
        props = list(typed(body, 'IBody2').GetMassProperties(1.0))
        v = float(props[3]) * 1e9
        volume += v
        moment = [m + v * float(x) * 1000. for m, x in zip(moment, props[:3])]
    return volume, (tuple(m / volume for m in moment) if volume > 0 else None)


def face_on(face, point):
    q = typed(face, 'IFace2').GetClosestPointOn(*[v / 1000. for v in point])
    return q is not None and math.dist(point, [v * 1000. for v in q[:3]]) < FACE_TOLERANCE_MM


def find_face(c, body, face):
    """The face of the live host a model.face ray hits first (FACE_MISS, FACE_AMBIGUOUS)."""
    from .shape_anchor import face_at, ray_hit
    try:
        xyz = ray_hit(c.doc, body, face['origin'], face['direction'])
        return face_at(body, xyz), xyz
    except ProgramError as exc:
        code = 'FACE_MISS' if exc.code == 'ANCHOR_NO_HIT' else 'FACE_AMBIGUOUS'
        raise ProgramError(code, f"model.face on {face['host']}: " + (
            'the ray from origin along direction hits no face of it' if code == 'FACE_MISS' else
            'the ray touches an edge, a seam or a tangent face; move origin away from the boundary'),
            component=c.component, host=face['host'], origin=list(face['origin']),
            direction=list(face['direction']), stage=c.stage) from None


# ---------------------------------------------------------------------------------------------
# Planes, outlines, curves
# ---------------------------------------------------------------------------------------------

def build_plane(c, spec):
    name, frame = spec['id'], spec['freeform']['frame']
    feature = c.frame_plane(name, frame['origin'], frame['normal'])
    c.stage = 'native_plane'
    normal = refplane_normal(feature)
    deviation = max(abs(a - b) for a, b in zip(normal, frame['normal']))
    c.require(deviation < 1e-6, f'The native plane normal {normal} differs from {frame["normal"]}',
              'PLANE_NORMAL_MISMATCH', deviation=deviation)
    c.components[name] = {'feature': name, 'bodies': [], 'face_count': 0, 'output': 'plane',
                          'frame': {key: list(frame[key]) for key in ('origin', 'x_axis', 'y_axis', 'normal')},
                          'native_normal': list(normal), 'normal_deviation': deviation,
                          **({'fit_rms_mm': frame['fit_rms_mm'], 'fit_max_mm': frame['fit_max_mm']}
                             if 'fit_rms_mm' in frame else {})}


def build_port(c, spec):
    """A port: coordinate system, Z axis and plane from one 3D sketch, read back and
    checked against the frame (automation.ports); hidden with the other helpers when the part is finished."""
    from .ports import make_port, port_names
    name, frame = spec['id'], spec['freeform']['frame']
    c.stage = 'native_port'
    made = make_port(c.a, c.doc, name, frame, hide=False)
    names = port_names(name)
    c.support.extend(names[key] for key in ('sketch', 'coordinate_system', 'axis', 'plane')
                     if key in made.get('features', {}))
    c.require(made['ok'], made.get('message', 'The native port failed'), made.get('reason', 'PORT_NATIVE_FAILED'),
              **{key: made[key] for key in ('deviation_mm', 'deviation_cos', 'axis_cos', 'plane_cos') if key in made})
    c.doc.ClearSelection2(True)
    c.components[name] = {'feature': name, 'bodies': [], 'face_count': 0, 'output': 'port',
                          'frame': {key: list(frame[key]) for key in ('origin', 'x_axis', 'y_axis', 'z_axis')},
                          'port_features': {key: names[key] for key in ('axis', 'plane')},
                          'deviation_mm': made['deviation_mm']}


def _entities_off(c):
    """Sketch entities without automatic relations: (restore callable)."""
    sm = c.doc.SketchManager
    option = resolve_solidworks_constant('swSketchAutomaticRelations')
    old_relations = c.a.app.GetUserPreferenceToggle(option)
    old_add = sm.AddToDB
    c.a.app.SetUserPreferenceToggle(option, False)
    sm.AddToDB = True

    def restore():
        sm.AddToDB = old_add
        c.a.app.SetUserPreferenceToggle(option, old_relations)
    return restore


def outline_sketch(c, where, loops, name):
    """A sketch of these loops on the plane of an outline: (its segments, its regions)."""
    if 'standard' in where:
        plane = c.standard_plane(where['standard'])
    else:
        plane = c.a._find_feature(c.doc, where['component'])
        c.require(plane is not None, f"The plane {where['component']} has no native feature")
    sm = c.begin_profile(plane)
    restore = _entities_off(c)
    made = []
    try:
        for loop in loops:
            for item in loop:
                if item['kind'] == 'line':
                    entity = sm.CreateLine(*c.local(item['points'][0]), *c.local(item['points'][1]))
                elif item['kind'] == 'arc':
                    a, m, b = item['points']
                    entity = sm.Create3PointArc(*c.local(a), *c.local(b), *c.local(m))
                elif item['kind'] == 'circle':
                    entity = sm.CreateCircleByRadius(*c.local(item['center']), item['radius'] / 1000.)
                else:
                    points = list(item['points']) + ([item['points'][0]] if item.get('closed') else [])
                    entity = c.a._create_spline(sm, [c.local(p) for p in points])
                c.require(entity is not None, f"SolidWorks refused segment {item['segment']} ({item['kind']})",
                          'OUTLINE_NATIVE_FAILED', segment=item['segment'])
                made.append(entity)
    finally:
        restore()
    regions = int(typed(com_get(sm, 'ActiveSketch'), 'ISketch').GetSketchRegionCount())
    c.finish_sketch(name)
    return made, regions


def build_outline(c, spec):
    name, plan = spec['id'], spec['freeform']
    c.stage = 'native_outline'
    made, regions = outline_sketch(c, plan['plane'], plan['loops'], name)
    c.require(regions == len(plan['loops']), f'The native outline has {regions} regions, the program '
              f"{len(plan['loops'])} loops: segments overlap or a loop does not close natively",
              'OUTLINE_NATIVE_REGIONS', regions=regions, loops=len(plan['loops']))
    c.components[name] = {'feature': name, 'bodies': [], 'face_count': 0, 'output': 'outline',
                          'regions': regions, 'entities': len(made),
                          'plane': plan['plane'].get('standard') or plan['plane']['component']}


def _spline_sketch(c, name, points, closed):
    doc, sm = c.doc, c.doc.SketchManager
    doc.ClearSelection2(True)
    sm.Insert3DSketch(True)
    restore = _entities_off(c)
    try:
        coordinates = [[v / 1000. for v in p] for p in list(points) + ([points[0]] if closed else [])]
        if len(coordinates) == 2:
            entity = sm.CreateLine(*coordinates[0], *coordinates[1])
        else:
            entity = c.a._create_spline(sm, coordinates)
    finally:
        restore()
    c.require(entity is not None, 'SolidWorks refused the curve', 'CURVE_NATIVE_FAILED')
    return c.finish_sketch(name, True)


def _run_sketch(c, name, runs):
    """A 3D sketch of straight runs and arcs that meet in a tangent: the path of a curve with bends."""
    from ..shape_pipe import arc_point
    doc, sm = c.doc, c.doc.SketchManager
    doc.ClearSelection2(True)
    sm.Insert3DSketch(True)
    restore = _entities_off(c)
    try:
        for number, run in enumerate(runs, start=1):
            if run[0] == 'line':
                entity = sm.CreateLine(*[v / 1000. for p in run[1:3] for v in p])
            else:
                start, middle, end = (arc_point(run, run[5] * share) for share in (0., .5, 1.))
                entity = sm.Create3PointArc(*[v / 1000. for p in (start, end, middle) for v in p])
            c.require(entity is not None, f'SolidWorks refused piece {number} ({run[0]}) of the curve', 'CURVE_NATIVE_FAILED',
                      piece=number)
    finally:
        restore()
    return c.finish_sketch(name, True)


def build_curve(c, spec):
    name, plan = spec['id'], spec['freeform']
    c.stage = 'native_curve'
    if plan.get('runs'):
        _run_sketch(c, name, plan['runs'])
    else:
        _spline_sketch(c, name, plan['points'], plan['closed'])
    c.components[name] = {'feature': name, 'bodies': [], 'face_count': 0, 'output': 'curve',
                          'points': len(plan['points']), 'closed': plan['closed']}


def project_on_body(c, body, samples, direction):
    """Projections of model points onto a live body: first ray hit along direction, or the closest point."""
    if direction is not None:
        return [hits[0]['point'] if hits else None for hits in ray_hits(c.doc, [body], samples, direction)]
    faces = [typed(face, 'IFace2') for face in com_get(body, 'GetFaces') or []]
    result = []
    for point in samples:
        best = None
        for face in faces:
            q = face.GetClosestPointOn(*[v / 1000. for v in point])
            if q is None:
                continue
            xyz = tuple(v * 1000. for v in q[:3])
            if best is None or math.dist(point, xyz) < math.dist(point, best):
                best = xyz
        result.append(best)
    return result


def build_surface_curve(c, spec):
    name, plan = spec['id'], spec['freeform']
    c.stage = 'native_surface_curve'
    body = live_body(c, plan['host'], 'The host')
    projected = check_projection(name, plan, project_on_body(c, body, plan['samples'], plan['direction']))
    _spline_sketch(c, name, projected, False)
    gaps = [norm(sub(p, s)) for s, p in zip(plan['samples'], projected)]
    c.components[name] = {'feature': name, 'bodies': [], 'face_count': 0, 'output': 'curve',
                          'host': plan['host'], 'points': len(projected),
                          'projection': 'direction' if plan['direction'] is not None else 'closest_point',
                          'max_projection_mm': round(max(gaps), 4)}


# ---------------------------------------------------------------------------------------------
# Extrudes
# ---------------------------------------------------------------------------------------------

def _end_spec(c, plan):
    """The extrude_checked end, the objects it selects and where the extrude must end: mm along the ray from the
    interior point, or RayEnds with one distance per ray when they differ (an end on a curved face)."""
    end = plan['end']
    kind = end['type']
    native_end = {'type': kind, 'depth': plan['depth'] if kind in ('blind', 'mid_plane') else None}
    expected = {'blind': plan['depth']}.get(kind)
    record = {}
    origin, direction = plan['interior'], plan['direction']
    points = plan.get('interiors') or [origin]
    if kind == 'up_to_next':
        # SolidWorks stops at whatever body comes next (SW2026 SP2.1): a boss at the first face it meets, a cut
        # where it leaves the first body it enters, in scope or not.
        bodies = [body for key in end['next'] for body in component_bodies(c, key)]
        rays = ray_hits(c.doc, bodies, [origin] + points, direction) if bodies else []
        met = [next((h for h in ray if h['exit'] or plan['operation'] != 'cut'), None) for ray in rays]
        expected = RayEnds.of([None if h is None else h['distance'] for h in met]) if met else None
        if met and met[0] is not None:
            record = {'next_body': str(com_get(bodies[met[0]['body']], 'Name')),
                      'next_distance_mm': round(met[0]['distance'], 4)}
    if kind == 'up_to_body':
        target = live_body(c, end['body'], 'The end body')
        native_end['body'] = target
        hits = ray_hits(c.doc, [target], [origin] + points, direction)
        expected = RayEnds.of([h[0]['distance'] if h else None for h in hits])
    if kind in FACE_ENDS:
        host = live_body(c, end['face']['host'], 'The host of the end face')
        face, xyz = find_face(c, host, end['face'])
        native_end['face'] = face
        # One ray per loop of the outline. A grille on a curved side was refused
        # because the one point lay beside the face, and an end on a curved face is another distance at every ray.
        hits = [next((h for h in ray if face_on(face, h['point'])), None)
                for ray in ray_hits(c.doc, [host], [origin] + points, direction)]
        first = next((h for h in hits if h is not None), None)
        c.require(first is not None, f"The face of {end['face']['host']} at {[round(v, 3) for v in xyz]} is not ahead "
                  'of the outline along the extrude: no ray from inside the profile reaches it',
                  'FACE_BEHIND_PROFILE', interior=[round(v, 4) for v in origin], rays=len(hits),
                  direction=[round(v, 6) for v in direction], face_point=[round(v, 4) for v in xyz])
        ends = [None if h is None else h['distance'] for h in hits]
        record = {'face_point': [round(v, 4) for v in xyz], 'face_id': persist(c.doc, face),
                  'face_distance_mm': round(first['distance'], 4)}
        if kind == 'offset_from_face':
            native_end.update(offset=abs(end['distance']), translate=end['translate'])
            ends = [None if h is None else h['distance'] - end['distance'] / max(
                abs(dot(h['normal'], direction)) if not end['translate'] else 1., 1e-6) for h in hits]
        expected = RayEnds.of(ends)
    return native_end, expected, record


class RayEnds(list):
    """Where an extrude must end along the ray of every interior point (mm, None: that ray does not tell)."""

    @classmethod
    def of(cls, values):
        """values: for the interior point first, then for every point of interiors. One number when they agree."""
        found = [value for value in values if value is not None]
        if not found:
            return None
        if max(found) - min(found) <= 1e-4:
            return found[0]
        return cls(values[1:])


def _ray_ends(c, plan, bodies):
    """Per interior point, mm along the extrude direction from the outline plane to where the extrude ends there: the
    first face a boss leaves through, the floor a cut leaves; None without one."""
    direction, points = plan['direction'], plan.get('interiors') or [plan['interior']]
    cut, values = plan['operation'] == 'cut', []
    for point in points:
        hits = ray_hits(c.doc, bodies, point if cut else sub(point, scale(direction, 1e-3)), direction)[0] \
            if bodies else []
        if cut:
            floor = next((h for h in hits if h['distance'] > 1e-4), None)
            values.append(None if floor is None else floor['distance'])
        else:
            cap = next((h for h in hits if h['exit'] and h['distance'] > 2e-3), None)
            values.append(None if cap is None else cap['distance'] - 1e-3)
    return values


def _roomy(plan, values, expected):
    """The values of the rays that miss the walls of an inward draft: within depth x tan(angle) of an edge a ray ends
    in the wall. All of them when no ray has that room."""
    rooms, draft = plan.get('interior_rooms') or [], plan.get('draft')
    if not rooms or not draft or draft[1] != 'inward' or len(rooms) != len(values):
        return values
    slope = math.tan(math.radians(draft[0]))
    ends = expected if isinstance(expected, list) else [expected] * len(values)
    kept = [None if end is not None and room <= end * slope else value
            for value, room, end in zip(values, rooms, ends)]
    return kept if any(value is not None for value in kept) else values


def _compare_ends(c, plan, bodies, expected):
    """(measured, expected) mm of the ray with the median difference, for an end that is another at every ray."""
    values = _roomy(plan, _ray_ends(c, plan, bodies), expected)
    pairs = [(value, end) for value, end in zip(values, expected) if value is not None and end is not None]
    if plan['operation'] == 'cut':
        over = [pair for pair in pairs if pair[0] <= pair[1] + END_TOLERANCE_MM]
        pairs = over or pairs
    if not pairs:
        return None, next((end for end in expected if end is not None), None)
    pairs.sort(key=lambda pair: pair[0] - pair[1])
    return pairs[len(pairs) // 2]


def _measure_end(c, plan, bodies, expected=None):
    """mm along the extrude direction from the outline plane to where the extrude ends on the interior rays: the first
    face a boss leaves through, the floor a cut leaves; None without one. Rays from up to five interior points; a cut
    counts the rays over material (their floor no deeper than expected), the result is the median."""
    values = _roomy(plan, _ray_ends(c, plan, bodies), expected)
    found = sorted(value for value in values if value is not None)
    if plan['operation'] == 'cut' and expected is not None:
        over = [value for value in found if value <= expected + END_TOLERANCE_MM]
        found = over or found
    if not found:
        return None
    return found[len(found) // 2]


def draft_volume_delta(c, plan, name):
    """(volume change mm3 of the extrude in the exact draft, or None). R-02: the ray from one interior point is no
    proof of a wrong end (a joint over an opening ran on to the far wall, a join merged with the block under it); the
    draft of the whole program knows the exact change. Computed once per build, on the first ray that disagrees."""
    cache = getattr(c, '_draft_deltas', None)
    if cache is None:
        cache = {}
        program = getattr(c, 'program', None)
        try:
            from ..shape_draft import draft_components
            from ..shape_solids import available
            drafted = draft_components(program, time_budget=30.) if program and available() else {}
        except Exception:
            drafted = {}
        for key, item in drafted.items():
            solid = item.get('solid')
            if solid is not None:
                cache[(key, 'estimated') if item.get('estimated') else key] = float(solid.volume())
        c._draft_deltas = cache
    ends_at_face = plan['end']['type'] in FACE_ENDS
    if plan['end']['type'] not in ('blind', 'mid_plane', 'through_all') and not ends_at_face:
        return None
    made = cache.get(name, cache.get((name, 'estimated')) if ends_at_face else None)
    scope = [cache.get(key) for key in plan['scope']] if plan['operation'] != 'new' else []
    if made is None or any(value is None for value in scope):
        return None
    return made - sum(scope)


def _attempt(c, plan, sketch, native_end, flags, scope_objects, before, untouched, expected):
    """Build one variant and judge it: (feature, record, result bodies)."""
    from . import extrude_checked
    from .script_helpers import error_code
    doc = c.doc
    kind = 'cut' if plan['operation'] == 'cut' else 'boss'
    angle = plan['draft'][0] if plan['draft'] else 0.
    record = {'flags': {k: v for k, v in flags.items() if v is not None}}
    try:
        feature = extrude_checked.build(c.a, doc, kind, sketch, native_end, flags, angle, scope_objects,
                                        plan['operation'] == 'join')
    except LookupError as exc:
        doc.ClearSelection2(True)
        raise ProgramError('EXTRUDE_SELECTION_FAILED', str(exc), component=c.component, stage=c.stage) from None
    doc.ClearSelection2(True)
    if feature is None:
        record['reason'] = 'NO_FEATURE'
        return None, record, []
    bodies = c.bodies()
    names = {str(com_get(b, 'Name')) for b in bodies}
    result = [b for b in bodies if str(com_get(b, 'Name')) not in untouched]
    code, warning = error_code(feature)
    volume, centroid = mass(result)
    delta = volume - before[0]
    record.update(volume_delta_mm3=round(delta, 4), bodies=len(result))
    if code and not warning:
        from .feature_health import error_name
        record.update(reason='FEATURE_ERROR', code=code, code_name=error_name(code))
    elif not untouched.issubset(names):
        record['reason'] = 'SCOPE_VIOLATED'
    elif abs(delta) < NO_CHANGE_MM3:
        record['reason'] = 'NO_CHANGE'
    else:
        if plan['end']['type'] != 'mid_plane':
            # Centroid of the material added (boss) or taken away (cut), against the outline plane.
            moment = [volume * a - before[0] * b for a, b in zip(centroid or (0, 0, 0), before[1] or (0, 0, 0))]
            change = [m / delta for m in moment]
            side = dot(sub(change, plan['interior']), ahead(plan))
            record['side_mm'] = round(side, 4)
            if side <= 0:
                record['reason'] = 'WRONG_SIDE'
        if 'reason' not in record and expected is not None:
            if isinstance(expected, RayEnds):
                measured, expected = _compare_ends(c, plan, result, expected)
            else:
                measured = _measure_end(c, plan, result, expected)
            record.update(end_mm=None if measured is None else round(measured, 4), expected_end_mm=round(expected, 4))
            cut = plan['operation'] == 'cut'
            # A cut up to the next body goes through it: the ray then runs on at least to where that body ended.
            through = cut and plan['end']['type'] == 'up_to_next'
            # A blind cut may leave the body before its depth: no floor is no contradiction.
            if measured is None and not (cut and plan['end']['type'] in ('blind', 'up_to_next')):
                record['reason'] = 'END_NOT_FOUND'
            elif measured is not None and (measured < expected - END_TOLERANCE_MM if through else
                                           abs(measured - expected) > END_TOLERANCE_MM):
                record['reason'] = 'END_MISMATCH'
            if record.get('reason') in ('END_NOT_FOUND', 'END_MISMATCH'):
                # R-02: the ray may meet an opening or merged material; the exact draft volume decides.
                planned = draft_volume_delta(c, plan, c.component)
                if planned is not None:
                    record['draft_volume_delta_mm3'] = round(planned, 4)
                    share = FACE_VOLUME_RELATIVE if plan['end']['type'] in FACE_ENDS else DRAFT_VOLUME_RELATIVE
                    if abs(delta - planned) <= share * abs(planned) + DRAFT_VOLUME_MM3:
                        record['end_check'] = 'draft_volume'
                        record['ray_reason'] = record.pop('reason')
    if 'reason' in record:
        return feature, record, result
    record['ok'] = True
    return feature, record, result


def refusal_hint(plan, end_record):
    """Why SolidWorks made no feature in either direction, from what was measured on SW2026 SP2.1 (6.38), or None.

    A boss up to next ends at the first body ahead that covers the whole outline, following its faces, and is
    refused when no single body does (two plates each under half of it, a shelf under half of it). A cut up to
    next goes through the first body ahead that covers the whole outline and cuts the bodies in scope on the way;
    it is refused when that body is outside the scope. A boss up to a body is refused when the body covers only
    part of the outline; up to a face, the face is extended past its edges.
    """
    kind, operation = plan['end']['type'], plan['operation']
    first = end_record.get('next_body')
    where = (f'the first body along the extrude from inside the outline is {first}' if first else
             'nothing lies ahead of the outline along the extrude')
    face = "('up_to_face', model.face(...)), whose face is extended past its edges"
    if kind == 'up_to_next' and operation == 'cut':
        return ('a cut up to next goes through the first body ahead that covers the whole outline and cuts the bodies '
                f'in scope on the way; SolidWorks makes nothing when that body is not in scope ({where}): add it to '
                'scope, or end the cut at a depth, through_all or a face')
    if kind == 'up_to_next':
        return ('a boss up to next ends at the first body ahead that covers the whole outline; SolidWorks makes '
                f'nothing when no single body does ({where}): end it at a depth or with {face}')
    if kind == 'up_to_body' and operation != 'cut':
        return (f"SolidWorks makes no boss up to {plan['end']['body']} when that body covers only part of the "
                f'outline: move the outline under the body, end it at a depth or with {face}')
    return None


def initial_flags(plan, cosine):
    """The flags an extrude is built with first. cosine: of the native sketch normal and the extrude direction.

    A boss with Dir=False runs along the sketch normal, a cut against it (SW2026 SP2.1); Ddir1=True grows the
    profile away from the sketch (draft outward); an offset first stops before the face (OffsetReverse1=False).
    """
    along = cosine > 0
    boss = plan['operation'] != 'cut'
    end = plan['end']
    return {'reverse': False if end['type'] == 'mid_plane' else (not along if boss else along),
            'draft_outward': None if not plan['draft'] else plan['draft'][1] == 'outward',
            # A cut from above that runs past the face took OffsetReverse1=True (6.37, extrude_checked).
            'offset_reverse': end['distance'] < 0 if end['type'] == 'offset_from_face' else None}


def next_flags(plan, flags, attempts):
    """The variant after a rejected one, or None. The direction follows from the sketch normal, so the side of an
    offset is tried first (SolidWorks makes no feature, or one that ends on the other side of the face), then the
    other direction once."""
    same_direction = [a for a in attempts if a['flags']['reverse'] == flags['reverse']]
    if flags['offset_reverse'] is not None and len(same_direction) == 1 and \
            attempts[-1].get('reason') in ('END_MISMATCH', 'NO_FEATURE', 'NO_CHANGE', 'FEATURE_ERROR', 'END_NOT_FOUND'):
        return {**flags, 'offset_reverse': not flags['offset_reverse']}
    if plan['end']['type'] != 'mid_plane' and len({a['flags']['reverse'] for a in attempts}) == 1:
        return {**flags, 'reverse': not flags['reverse'], 'offset_reverse': attempts[0]['flags'].get('offset_reverse')}
    return None


def build_extrude(c, spec):
    from .shape_anchor import plane_basis
    doc, name, plan = c.doc, spec['id'], spec['freeform']
    c.stage = 'native_extrude'
    sketch = c.a._find_feature(doc, plan['profile'])
    c.require(sketch is not None, f"The outline {plan['profile']} has no native sketch", 'EXTRUDE_PROFILE_MISSING')
    normal = plane_basis(doc, sketch)[2]
    cosine = dot(normal, ahead(plan))
    c.require(abs(abs(cosine) - 1) < 1e-6, 'The native outline plane is not the planned one',
              'PROFILE_FRAME_MISMATCH', sketch_normal=[round(v, 9) for v in normal])
    scope_names = []
    for key in plan['scope']:
        owned = (c.components.get(key) or {}).get('bodies') or []
        if not owned:
            consumer = (c.components.get(key) or {}).get('consumed_by')
            raise ProgramError('COMPONENT_CONSUMED', f'The scope component {key} has no live body'
                               + (f'; {consumer} consumed it' if consumer else ''), component=name,
                               scope=key, consumed_by=consumer, stage=c.stage)
        scope_names += owned
    way = None
    if plan.get('slant'):
        # A line of its own gives the way of an extrude that runs aslant (selected with mark 16; the depth is
        # measured along it).
        from .shape_constructors import line_sketch
        way = line_sketch(c, name + '_Direction', plan['interior'], add(plan['interior'], scale(plan['slant'], 10.)))

    def resolve():
        # Body and face objects go stale when a rejected variant is deleted: find them again per attempt.
        objects = [c.a._find_body(doc, body) for body in scope_names]
        c.require(all(objects), 'A scope body is missing', 'NATIVE_BODY_MAPPING_STALE')
        ends, planned_end, facts = _end_spec(c, plan)
        # SolidWorks extrudes a sketch with an island inside a hole only by its contours (measured 28.12.2026).
        return objects, {**ends, 'way': way, 'all_contours': plan['levels'] > 2}, planned_end, facts
    scope_objects, native_end, expected, end_record = resolve()
    before_names = c.body_names()
    untouched = before_names - set(scope_names)
    before = mass(scope_objects) if scope_objects else (0., None)
    flags = initial_flags(plan, cosine)
    attempts, feature, result = [], None, []
    for _ in range(3):
        if attempts:
            scope_objects, native_end, expected, end_record = resolve()
        feature, record, result = _attempt(c, plan, sketch, native_end, flags, scope_objects, before, untouched,
                                           expected)
        attempts.append(record)
        if record.get('ok'):
            break
        if feature is not None:
            deleted = bool(c.a._delete_feature_object(doc, feature, str(com_get(feature, 'Name'))))
            restored = deleted and c.body_names() == before_names and (not scope_names or abs(
                mass([c.a._find_body(doc, body) for body in scope_names])[0] - before[0]) < 1e-3)
            c.require(restored, 'A rejected extrude variant could not be removed cleanly', 'EXTRUDE_ROLLBACK_FAILED',
                      attempts=attempts)
            feature = None
        flags = next_flags(plan, flags, attempts)
        if flags is None:
            break
    if feature is None:
        reasons = [a.get('reason') for a in attempts]
        text = refusal_hint(plan, end_record) if set(reasons) == {'NO_FEATURE'} else None
        hint = {'hint': text} if text else {}
        raise ProgramError('EXTRUDE_DIRECTION_UNRESOLVED' if 'WRONG_SIDE' in reasons or 'END_MISMATCH' in reasons
                           else 'EXTRUDE_FAILED', f'extrude {name}: no variant built as planned ('
                           + ', '.join(str(r) for r in reasons) + ')' + (f"; {hint['hint']}" if hint else ''),
                           component=name, stage=c.stage, attempts=attempts, end=plan['end']['type'],
                           sketch_normal=[round(v, 9) for v in normal],
                           direction=[round(v, 9) for v in plan['direction']], **hint)
    feature.Name = name
    planned = spec_bodies(c, plan, len(scope_names))
    from .boolean_crumbs import delete, without
    facts, crumbs = {}, []
    if plan['operation'] == 'cut':
        result, crumbs = without(result, planned, facts)
    c.require(len(result) == planned, f'extrude {name} made {len(result)} bodies, {planned} planned' + (
        ': the joined boss does not touch its scope body' if plan['operation'] == 'join' else
        (': the cut split a body; expected_bodies names how many it leaves when that is meant'
         if len(result) > planned else ': the cut left fewer bodies') if plan['operation'] == 'cut' else ''),
        'EXTRUDE_JOIN_DISCONNECTED' if plan['operation'] == 'join' else 'EXTRUDE_BODY_COUNT',
        bodies=len(result), planned=planned, attempts=attempts)
    outputs = []
    from .body_order import by_place
    for index, body in enumerate(by_place(result)):
        wanted = name if len(result) == 1 else f'{name}_{index + 1}'
        body.Name = wanted
        actual = str(com_get(body, 'Name'))
        c.require(actual == wanted, f'SolidWorks kept the body name {actual} instead of {wanted}',
                  'BODY_RENAME_REFUSED', requested=wanted, actual=actual)
        outputs.append(actual)
    for key in [plan['profile']] + (plan['scope'] if plan['operation'] != 'new' else []):
        c.components[key]['bodies'] = []
        c.components[key]['face_count'] = 0
        c.components[key]['consumed_by'] = name
    c.components[name] = {'feature': name, 'bodies': outputs,
                          'face_count': sum(int(com_get(b, 'GetFaceCount')) for b in result),
                          'dependencies': list(spec['seeds']), 'operation': plan['operation'],
                          'end': plan['end']['type'],
                          'extrude': {'flags': attempts[-1]['flags'], 'attempts': attempts,
                                      'sketch_normal': [round(v, 9) for v in normal],
                                      'direction': [round(v, 9) for v in plan['direction']], **end_record},
                          **({'boolean_diagnostics': facts} if facts else {})}
    if crumbs:
        delete(c, name, crumbs)
    doc.ClearSelection2(True)


def spec_bodies(c, plan, scope_bodies):
    if plan['operation'] == 'new':
        return plan['outer_loops']
    return 1 if plan['operation'] == 'join' else plan.get('expected_bodies') or scope_bodies
