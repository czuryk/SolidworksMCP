"""revolve_checked: a boss or a cut revolved about an axis, its result checked against the theorem of Pappus (the
revolved cut was switched off in the server until 6.46.0rc21).

Measured on SW2026 SP2.1 (13.12.2026, probes r1-r5 in %TEMP%\\sw-mcp-finish\\probes):
- FeatureRevolve2 with IsCut=True makes a cut only with Merge=True: with Merge=False no feature in any variant (the
  centerline of the profile, a scope, a quarter turn, an external axis); FeatureRevolveCut, FeatureRevolveCut2 and
  IModelDoc2.FeatureRevolveCut2 make the same cut (the last answers 0, not the feature);
- a feature scope takes the bodies with mark 1: a scoped cut took 8931.4165 mm3 from Block alone and left Far, a scoped
  merged boss joined Block alone; with mark 8 (the mark of extrusions and sweeps) the cut makes no feature and the
  merged boss makes a new body;
- the axis is the one centerline of the profile sketch or a reference axis (RefAxis) selected with mark 4 or 16; a
  line of another sketch is no axis for any mark (0, 1, 2, 4, 16), a reference axis through it is (InsertAxis2);
  IRefAxis.GetRefAxisParams gives its two points (m, model coordinates);
- the face of a sketch region (ISketchRegion.GetFirstLoop().GetFace()) is in model coordinates and tessellates, so the
  volume follows from Pappus: area x distance of the centroid from the axis x angle. A ring 5..10 x 10 about Y cut
  2356.1945 mm3 = pi (10^2 - 5^2) 10; a 10 x 10 square on Top 15 mm from its centerline revolved to 9424.7780 mm3 =
  100 x 2 pi x 15.

The review of 6.46.0rc21 (probe p1 in %TEMP%\\sw-mcp-fixes\\probes, 13.12.2026): two concentric circles R10 and R5
are two regions, the disk (78.54 mm2) and the ring (235.62 mm2), and the revolve of the sketch fills the ring only
(29608.81 mm3 = 75 pi x 2 pi x 20: the odd-even rule; a square with a square hole the same), so a region inside an even
number of contours is a hole and adds nothing to Pappus. A revolved cut under 360 degrees goes the way SolidWorks
chooses: a probe point in material on the other side stays in material, so only a cut that leaves every probe point
in material is off its axis.
"""

from __future__ import annotations

import math
import time

from . import body_guard
from . import extrude_checked as ec
from . import script_helpers as helpers
from .com_utils import com_get, create_select_data, is_rpc_disconnect
from .feature_health import error_name, native

KINDS = ('boss', 'cut')
PROFILE_MARK, AXIS_MARK, SCOPE_MARK = 0, 4, 1
VOLUME_TOLERANCE = 0.01      # share of the Pappus volume: the centroid of a region with arcs comes from its
                             # tessellation
AXIS_TOLERANCE_MM = 1e-4
SKETCH_TYPES = ('ProfileFeature',)
AXIS_TYPES = ('RefAxis',)


# ---------------------------------------------------------------------------------------------
# Geometry (pure)
# ---------------------------------------------------------------------------------------------

def _sub(a, b):
    return [x - y for x, y in zip(a, b)]


def _dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def _cross(a, b):
    return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]


def _norm(a):
    return math.sqrt(_dot(a, a))


def _unit(a):
    length = _norm(a)
    if length < 1e-12:
        raise ValueError('the axis has no length')
    return [v / length for v in a]


def triangles_moment(triangles):
    """(area mm2, centroid mm, normal) of triangles [[p0, p1, p2], ...] (mm) of one planar face."""
    area, moment, normal = 0., [0., 0., 0.], [0., 0., 0.]
    for p0, p1, p2 in triangles:
        cross = _cross(_sub(p1, p0), _sub(p2, p0))
        part = _norm(cross) / 2.
        area += part
        for k in range(3):
            moment[k] += part * (p0[k] + p1[k] + p2[k]) / 3.
            normal[k] += cross[k]
    if area <= 0:
        return 0., None, None
    length = _norm(normal)
    return area, [v / area for v in moment], ([v / length for v in normal] if length > 0 else None)


def distance_to_axis(point, axis):
    """Distance (mm) of a point from the line axis = (point, unit direction)."""
    origin, direction = axis
    offset = _sub(point, origin)
    return _norm(_cross(offset, direction))


def axis_side(points, axis, normal):
    """The side of the axis a region lies on in its plane: 1 or -1, 0 when it lies on both sides, None when the axis
    is not in the plane of the region."""
    origin, direction = axis
    if normal is None or abs(_dot(direction, normal)) > 1e-6 or abs(_dot(_sub(origin, points[0]), normal)) > 1e-3:
        return None
    side = _cross(direction, normal)
    values = [_dot(_sub(point, origin), side) for point in points]
    low, high = min(values) < -AXIS_TOLERANCE_MM, max(values) > AXIS_TOLERANCE_MM
    return 0 if low and high else -1 if low else 1 if high else None


def crosses_axis(found_regions, axis):
    """Indices of the regions that make the profile cross the axis: a region on both sides, or regions on both sides
    (a centerline splits the region it crosses in two on SW2026: a 10 x 10 square across it read as two regions of
    50 mm2). SolidWorks makes no revolve then, and Pappus would count the overlap twice."""
    sides = {}
    for index, region in enumerate(found_regions):
        if region.get('points'):
            side = axis_side(region['points'], axis, region.get('normal'))
            if side is not None:
                sides[index] = side
    if any(side == 0 for side in sides.values()):
        return sorted(index for index, side in sides.items() if side == 0)
    if len(set(sides.values())) > 1:
        return sorted(sides)
    return []


def _key(point, digits=6):
    return tuple(round(float(v), digits) + 0. for v in point)


def boundary_loops(triangles):
    """The boundary of a tessellated planar face as loops of segments [(a, b), ...] (mm): the triangle edges used once,
    grouped where they share an end (the outer loop and one per hole). Pure."""
    used = {}
    for triangle in triangles:
        keys = [_key(point) for point in triangle]
        for a, b in ((keys[0], keys[1]), (keys[1], keys[2]), (keys[2], keys[0])):
            edge = (a, b) if a <= b else (b, a)
            used[edge] = used.get(edge, 0) + 1
    edges = [edge for edge, count in used.items() if count == 1]
    parent = {}

    def find(item):
        parent.setdefault(item, item)
        while parent[item] != item:
            parent[item] = parent[parent[item]]
            item = parent[item]
        return item
    for a, b in edges:
        parent[find(a)] = find(b)
    loops = {}
    for a, b in edges:
        loops.setdefault(find(a), []).append((list(a), list(b)))
    return list(loops.values())


def outer_loop(triangles):
    """The outer boundary loop of a tessellated planar face (the loop of the largest extent), [] without one."""
    loops = boundary_loops(triangles)
    if not loops:
        return []

    def extent(loop):
        points = [point for segment in loop for point in segment]
        return sum((max(p[k] for p in points) - min(p[k] for p in points)) ** 2 for k in range(3))
    return max(loops, key=extent)


def _plane_axes(normal):
    n = _unit(normal)
    u = _unit(_cross(n, [1., 0., 0.] if abs(n[0]) < 0.9 else [0., 1., 0.]))
    return u, _cross(n, u)


def inside_loop(point, loop, normal):
    """Whether point lies inside the closed loop of segments: even-odd crossings in the plane of normal. Pure."""
    u, v = _plane_axes(normal)
    px, py = _dot(point, u), _dot(point, v)
    inside = False
    for a, b in loop:
        ax, ay, bx, by = _dot(a, u), _dot(a, v), _dot(b, u), _dot(b, v)
        if (ay > py) != (by > py) and px < ax + (py - ay) * (bx - ax) / (by - ay):
            inside = not inside
    return inside


def nesting(found_regions):
    """The depth of each region (in place): 1 + the regions whose outer loop encloses a point inside it. A sketch of
    nested contours revolves by the odd-even rule (the review of 6.46.0rc21, probe p1: two concentric circles gave a
    disk and a ring of their own, and SolidWorks revolved the ring), so odd depths are material, even ones holes."""
    for index, item in enumerate(found_regions):
        point, normal = item.get('inner_mm'), item.get('normal')
        depth = 1
        if point is not None and normal is not None:
            depth += sum(1 for other, entry in enumerate(found_regions)
                         if other != index and entry.get('outer') and inside_loop(point, entry['outer'], normal))
        item['depth'] = depth
    return found_regions


def material(found_regions):
    """The regions a revolve of the whole sketch fills: those of odd depth (nesting)."""
    return [item for item in found_regions if item.get('depth', 1) % 2 == 1]


def pappus(regions, axis, angle_deg):
    """Volume (mm3) of regions [{area_mm2, centroid_mm, depth}] revolved by angle_deg about axis (a region of even
    depth is a hole: nesting), or None without an axis or a centroid."""
    if axis is None or not regions or any(region.get('centroid_mm') is None for region in regions):
        return None
    if crosses_axis(regions, axis):
        return None
    turn = math.radians(angle_deg)
    return sum(region['area_mm2'] * distance_to_axis(region['centroid_mm'], axis) * turn
               for region in material(regions))


def rotate(point, axis, angle_rad):
    """point turned by angle_rad about axis (right hand, Rodrigues)."""
    origin, k = axis
    v = _sub(point, origin)
    cos, sin = math.cos(angle_rad), math.sin(angle_rad)
    cross = _cross(k, v)
    dot = _dot(k, v)
    return [origin[i] + v[i] * cos + cross[i] * sin + k[i] * dot * (1 - cos) for i in range(3)]


def inner_point(triangles):
    """A point inside a region: the centroid of its largest triangle (the centroid of an L or C shaped region lies
    outside it)."""
    best, point = -1., None
    for p0, p1, p2 in triangles:
        part = _norm(_cross(_sub(p1, p0), _sub(p2, p0)))
        if part > best:
            best, point = part, [(p0[k] + p1[k] + p2[k]) / 3. for k in range(3)]
    return point


def probe_points(region, axis, angle_deg):
    """Points that the revolved region fills: a point inside it turned by half the angle both ways (the direction of
    a partial revolve is SolidWorks' choice), one point for a full turn."""
    point = region.get('inner_mm') or region['centroid_mm']
    half = math.radians(angle_deg) / 2.
    if angle_deg >= 360. - 1e-9:
        return [rotate(point, axis, half)]
    return [rotate(point, axis, half), rotate(point, axis, -half)]


def cut_verdict(before, after):
    """(True, None) when a probe point that was in material is emptied by the cut; (False, None) when every probe point
    was in material and stays; (None, why) when the rays tell nothing. A revolved cut under 360 degrees goes the way
    SolidWorks chooses, so a point in material on the side it did not take stays in material (the review of
    6.46.0rc21: such a cut was refused as OFF_AXIS). Pure."""
    was = [index for index, state in enumerate(before or []) if state is True]
    if not was:
        return None, 'no probe point of the profile was in material before the cut'
    if any(after[index] is False for index in was):
        return True, None
    if len(was) == len(after) and all(after[index] is True for index in was):
        return False, None
    return None, ('a point in material before the cut lies on the side a revolve under 360 degrees did not take, or '
                  'its ray touched an edge: the rays cannot tell')


def volume_problem(kind, merge, delta, expected):
    """The volume of the revolve against Pappus: a new body equals it within 1 %, a cut removes and a merged boss
    adds at most that (and something)."""
    if not expected:
        return None
    limit = expected * (1 + VOLUME_TOLERANCE)
    changed = -delta if kind == 'cut' else delta
    exact = kind == 'boss' and not merge
    if exact and abs(changed - expected) <= expected * VOLUME_TOLERANCE:
        return None
    if not exact and 0 < changed <= limit:
        return None
    return {'check': 'volume_pappus', 'expected_mm3': round(expected, 4), 'actual_mm3': round(changed, 4),
            'note': ('the new body differs from area x centroid distance x angle' if exact else
                     'the revolve changed more than the revolved region holds' if changed > limit else
                     'the revolve changed no volume') +
                    ': another sketch or axis was revolved, or the angle is not the one asked for'}


# ---------------------------------------------------------------------------------------------
# Native reads
# ---------------------------------------------------------------------------------------------

def sketch_feature(target, doc):
    item = helpers.as_feature(target, doc)
    kind = str(com_get(item, 'GetTypeName2', default='') or '')
    if kind not in SKETCH_TYPES:
        raise ValueError(f'sketch is a 2D profile sketch, not a {kind or "feature"}')
    return item


def _sketch(feature):
    return native(com_get(native(feature, 'IFeature'), 'GetSpecificFeature2'), 'ISketch')


def regions(feature):
    """[{area_mm2, centroid_mm, normal, points, inner_mm, outer}] of the closed regions of a sketch (model mm): the area
    of the region face (exact; a face with a hole is the ring), the centroid, the points and the outer boundary loop
    from its tessellation (nesting reads the loops)."""
    found = []
    for region in list(com_get(_sketch(feature), 'GetSketchRegions', default=None) or []):
        loop = native(region, 'ISketchRegion').GetFirstLoop()
        face = native(native(loop, 'ILoop2').GetFace(), 'IFace2') if loop is not None else None
        if face is None:
            continue
        values = [float(v) * 1000. for v in list(face.GetTessTriangles(True) or [])]
        points = [values[i:i + 3] for i in range(0, len(values) - 2, 3)]
        triangles = [points[i:i + 3] for i in range(0, len(points) - 2, 3)]
        _, centroid, normal = triangles_moment(triangles)
        found.append({'area_mm2': float(face.GetArea()) * 1e6, 'centroid_mm': centroid, 'normal': normal,
                      'points': points, 'inner_mm': inner_point(triangles), 'outer': outer_loop(triangles)})
    return found


def _line_points(segment):
    line = helpers.cast(segment, 'ISketchLine')
    return [helpers._xyz_mm(line.GetStartPoint2()), helpers._xyz_mm(line.GetEndPoint2())]


def centerlines(feature):
    """Model points [[a, b], ...] (mm) of the construction lines of a sketch (its centerlines)."""
    sketch = _sketch(feature)
    found = []
    for segment in list(com_get(sketch, 'GetSketchSegments', default=None) or []):
        # GetType is a property on the dynamic dispatch of SW2026.
        if int(com_get(segment, 'GetType')) != 0 or not bool(com_get(segment, 'ConstructionGeometry', default=False)):
            continue
        found.append(helpers.sketch_to_model(sketch, _line_points(segment)))
    return found


def ref_axis_line(feature):
    """(point, unit direction) of a reference axis (IRefAxis.GetRefAxisParams, m)."""
    params = [float(v) * 1000. for v in list(native(com_get(native(feature, 'IFeature'), 'GetSpecificFeature2'),
                                                     'IRefAxis').GetRefAxisParams() or [])[:6]]
    if len(params) < 6:
        raise ValueError('the reference axis gives no points')
    return params[:3], _unit(_sub(params[3:6], params[:3]))


def axis_through_line(sketch_item, name, doc):
    """A reference axis through the one line of a sketch (InsertAxis2 with the line selected): a revolve takes no line
    of another sketch as its axis on SW2026. The new axis feature, named name."""
    sketch = _sketch(sketch_item)
    lines = [item for item in list(com_get(sketch, 'GetSketchSegments', default=None) or [])
             if int(com_get(item, 'GetType')) == 0]
    if len(lines) != 1:
        raise ValueError(f'axis sketch {com_get(sketch_item, "Name")} has {len(lines)} lines; give one line or a '
                         'reference axis')
    segment_name = str(native(lines[0], 'ISketchSegment').GetName())
    sketch_name = str(com_get(sketch_item, 'Name'))
    doc.ClearSelection2(True)
    extension = native(doc.Extension, 'IModelDocExtension')
    if not extension.SelectByID2(f'{segment_name}@{sketch_name}', 'EXTSKETCHSEGMENT', 0, 0, 0, False, 0, None, 0):
        raise ValueError(f'cannot select the line of {sketch_name}')
    made = native(doc, 'IModelDoc2').InsertAxis2(True)
    doc.ClearSelection2(True)
    feature = extension.GetLastFeatureAdded()
    if not made or feature is None or str(com_get(feature, 'GetTypeName2', default='')) not in AXIS_TYPES:
        raise ValueError(f'no reference axis through the line of {sketch_name}')
    try:
        native(feature, 'IFeature').Name = name
    except Exception as exc:
        # B10 of the review: the axis made here goes again when it cannot be named.
        if not is_rpc_disconnect(exc):
            from .build_edges import _delete
            _delete(doc, feature)
        raise
    return feature


def axis_spec(axis, profile, doc, name):
    """{feature, line, source, created, cause}: the reference axis to select (None for the centerline of the profile)
    and the axis line for Pappus. axis None takes the one centerline of the profile sketch; a reference axis name; a
    sketch name with one line gets a reference axis through it (created, deleted again when the revolve fails)."""
    if axis is None:
        lines = centerlines(profile)
        if len(lines) == 1:
            a, b = lines[0]
            return {'feature': None, 'line': (a, _unit(_sub(b, a))), 'source': 'centerline', 'created': False}
        return {'feature': None, 'line': None, 'source': 'centerline', 'created': False,
                'cause': 'NO_AXIS' if not lines else 'SEVERAL_CENTERLINES'}
    item = helpers.as_feature(axis, doc)
    kind = str(com_get(item, 'GetTypeName2', default='') or '')
    if kind in AXIS_TYPES:
        return {'feature': item, 'line': ref_axis_line(item), 'source': 'reference_axis', 'created': False}
    if kind in ('ProfileFeature', '3DProfileFeature'):
        made = axis_through_line(item, name, doc)
        try:
            line = ref_axis_line(made)
        except Exception as exc:
            if not is_rpc_disconnect(exc):
                from .build_edges import _delete
                _delete(doc, made)
            raise
        return {'feature': made, 'line': line, 'source': 'line', 'created': True}
    raise ValueError(f'axis is a reference axis or a sketch with one line, not a {kind or "feature"}')


# ---------------------------------------------------------------------------------------------
# The native revolve
# ---------------------------------------------------------------------------------------------

def build_revolve(doc, kind, profile, axis_feature=None, angle_deg=360., scope=(), merge=False, reverse=False):
    """One FeatureRevolve2: the profile sketch (mark 0), a reference axis (mark 4) when the profile has no
    centerline, the scope bodies (mark 1, AutoSelect off). A cut needs Merge=True on SW2026. The feature or None;
    LookupError when a selection fails."""
    doc.ClearSelection2(True)
    try:
        if not native(profile, 'IFeature').Select2(False, PROFILE_MARK):
            raise LookupError('the profile sketch')
        if axis_feature is not None and not native(axis_feature, 'IFeature').Select2(True, AXIS_MARK):
            raise LookupError('the axis')
        for body in scope:
            if not native(body, 'IBody2').Select2(True, create_select_data(doc, SCOPE_MARK)):
                raise LookupError(f"the body {com_get(body, 'Name')}")
        manager = native(doc.FeatureManager, 'IFeatureManager')
        scoped = bool(scope)
        return manager.FeatureRevolve2(True, True, False, kind == 'cut', bool(reverse), False, 0, 0,
                                       math.radians(angle_deg), 0., False, False, 0., 0., 0, 0., 0.,
                                       True if kind == 'cut' else bool(merge), scoped, not scoped)
    finally:
        doc.ClearSelection2(True)


# ---------------------------------------------------------------------------------------------
# The helper
# ---------------------------------------------------------------------------------------------

def _bodies(doc, names):
    found = []
    for name in names:
        try:
            found.append(helpers.as_body(name, doc))
        except ValueError:
            continue
    return found


def _refused(answer, **facts):
    answer.update(ok=False, **facts)
    return answer


def _drop_axis(automation, doc, spec):
    """Delete the reference axis the helper made (once)."""
    if spec and spec.get('created') and spec.get('feature') is not None and not spec.get('dropped'):
        spec['dropped'] = True
        automation._delete_feature_object(doc, spec['feature'], str(com_get(spec['feature'], 'Name')))


def _abandon(automation, doc, feature, spec):
    """After an exception inside the helper (B10 of the review): the revolve it made and the axis it made go again,
    each tried whatever the other does."""
    if feature is not None:
        try:
            automation._delete_feature_object(doc, feature, str(com_get(feature, 'Name')))
        except Exception as exc:
            if is_rpc_disconnect(exc):
                raise
    try:
        _drop_axis(automation, doc, spec)
    except Exception as exc:
        if is_rpc_disconnect(exc):
            raise


def _diagnose(automation, doc, kind, profile, axis, found_regions, spec, angle, scope, reverse):
    """Why SolidWorks made no revolve: no region, no axis or several centerlines, a profile across the axis; for a
    cut, whether the same revolve builds as a new body (then it misses the bodies in scope)."""
    diagnosis = {}
    if not found_regions:
        diagnosis['cause'] = 'NO_CLOSED_REGION'
        return diagnosis
    if spec.get('cause'):
        diagnosis['cause'] = spec['cause']
        return diagnosis
    line = spec.get('line')
    if line is not None:
        crossing = crosses_axis(found_regions, line)
        if crossing:
            diagnosis.update(cause='PROFILE_CROSSES_AXIS', regions=crossing)
            return diagnosis
        diagnosis['min_distance_to_axis_mm'] = round(min(distance_to_axis(point, line) for region in found_regions
                                                         for point in region['points']), 4)
    if kind == 'cut':
        try:
            trial = build_revolve(doc, 'boss', profile, spec.get('feature'), angle, (), False, reverse)
        except LookupError:
            trial = None
        diagnosis['revolve_builds_as_body'] = trial is not None
        if trial is not None:
            automation._delete_feature_object(doc, trial, str(com_get(trial, 'Name')))
            diagnosis['cause'] = 'CUT_MISSES_BODIES'
    return diagnosis


def revolve_checked(kind, sketch, axis=None, angle=360., scope=None, merge=False, expect=None, name=None, guard=True,
                    reverse=False, doc=None):
    """A boss or a cut revolving a closed profile sketch about an axis, checked against Pappus (mm, degrees).

    axis: None for the one centerline of the profile sketch, a reference axis name, or a sketch with one line (a
    reference axis through it is made, named <name>_Axis, and kept with the revolve). angle: degrees (360 a full
    turn), reverse turns the other way. scope: the bodies a cut may change or a merged boss may join (feature scope,
    mark 1); merge False | True | a body name (that body only); default a new body. expect: as extrude_checked;
    name: the feature, and the new body of an unmerged boss gets it as a name of its own. Checks: no feature error;
    the volume against area x centroid distance x angle of the regions (nested contours by the odd-even rule: a hole
    counts nothing; a new body within 1 %, a cut removes and a merged boss adds at most that: VOLUME_OFF_AXIS); a
    point of the profile turned by half the angle lies inside a boss, and a cut empties one of the probe points that
    were in material (OFF_AXIS only when every probe point was in material and stays: under 360 degrees the side the
    cut takes is SolidWorks' choice; about_axis_skipped says why the rays told nothing); the guard; expect. A revolve
    that fails a check is deleted again (part_changed false), and on an exception the revolve and the axis it made go
    again. NO_FEATURE comes with diagnosis: NO_CLOSED_REGION, NO_AXIS, SEVERAL_CENTERLINES, PROFILE_CROSSES_AXIS,
    CUT_MISSES_BODIES (the same revolve builds as a body). Returns {ok, feature, expected_volume_mm3,
    volume_delta_mm3, checks, bodies, ...} or {ok: false, reason, problems, diagnosis, part_changed}."""
    if kind not in KINDS:
        raise ValueError("kind is 'boss' or 'cut'")
    if not ec._positive(angle) or angle > 360:
        raise ValueError('angle is degrees in (0, 360]')
    merge, scope = ec.merge_spec(kind, merge, scope)
    checks = ec.expect_spec(expect)
    started = time.perf_counter()
    automation, doc = helpers._context(doc)
    profile = sketch_feature(sketch, doc)
    profile_name = str(com_get(profile, 'Name'))
    scope_names = [str(com_get(helpers.as_body(body, doc), 'Name')) for body in scope]
    answer = {'kind': kind, 'sketch': profile_name, 'angle_deg': float(angle),
              **({'merge_with': scope_names} if merge and scope_names else {})}
    if name:
        from .build_helpers import exists
        if exists(name, doc):
            return _refused(answer, reason='NAME_TAKEN', name=name, part_changed=False)
    tag = name or f'{profile_name}_Revolve'
    found_regions = nesting(regions(profile))
    spec = axis_spec(axis, profile, doc, f'{tag}_Axis')
    feature = None
    try:
        answer['axis'] = {'source': spec['source'],
                          **({'name': str(com_get(spec['feature'], 'Name'))} if spec.get('feature') is not None else {}),
                          **({'point_mm': [round(v, 4) for v in spec['line'][0]],
                              'direction': [round(v, 6) for v in spec['line'][1]]} if spec.get('line') else {})}
        expected = pappus(found_regions, spec.get('line'), angle)
        answer['expected_volume_mm3'] = round(expected, 4) if expected else None
        before = ec.solid_state(automation, doc)
        states_before = body_guard.read_states(automation, doc) if guard else None
        from .sweep_checked import inside
        holes = len(found_regions) - len(material(found_regions))
        if holes:
            answer['hole_regions'] = holes
        filled = material(found_regions) or found_regions
        largest = max(filled, key=lambda item: item['area_mm2']) if filled else None
        samples = (probe_points(largest, spec['line'], angle)
                   if largest is not None and spec.get('line') and (largest.get('inner_mm') or largest.get('centroid_mm'))
                   else [])
        targets = _bodies(doc, scope_names) if scope_names else None
        rays_before = inside(samples, targets or automation._get_solid_bodies(doc) or [], doc) \
            if kind == 'cut' and samples else None
        try:
            feature = build_revolve(doc, kind, profile, spec.get('feature'), angle, _bodies(doc, scope_names), merge,
                                    reverse)
        except LookupError as exc:
            _drop_axis(automation, doc, spec)
            return _refused(answer, reason='SELECTION_FAILED', error=f'cannot select {exc}', part_changed=False)
        if feature is None:
            diagnosis = _diagnose(automation, doc, kind, profile, axis, found_regions, spec, angle,
                                  _bodies(doc, scope_names), reverse)
            _drop_axis(automation, doc, spec)
            hint = 'SolidWorks made no revolve' + (f" ({diagnosis['cause']})" if diagnosis.get('cause') else '')
            return _refused(answer, reason='NO_FEATURE', diagnosis=diagnosis, hint=hint, part_changed=False,
                            elapsed_sec=round(time.perf_counter() - started, 3))
        code, warning = helpers.error_code(feature)
        renamed = ec.keep_scope_names(scope_names, before['names'], doc) if scope_names else []
        state = ec.solid_state(automation, doc)
        delta = state['volume_mm3'] - before['volume_mm3']
        measured = {'volume_delta_mm3': round(delta, 4), 'bodies': len(state['names'])}
        found = []
        about_axis = False
        if code and not warning:
            found.append({'check': 'feature_error', 'code': code, 'code_name': error_name(code)})
        elif abs(delta) < ec.NO_CHANGE_MM3:
            found.append({'check': 'no_change'})
        else:
            problem = volume_problem(kind, merge, delta, expected)
            if problem:
                found.append(problem)
            if samples:
                added = [n for n in state['names'] if n not in before['names']]
                result_bodies = (_bodies(doc, added) if kind == 'boss' and not merge else
                                 _bodies(doc, scope_names or state['names']))
                try:
                    after = inside(samples, result_bodies, doc)
                    measured['axis_points_inside'] = after
                    if kind == 'boss':
                        about_axis = True
                        if not any(state_ is True for state_ in after):
                            found.append({'check': 'about_axis',
                                          'points': [[round(v, 3) for v in p] for p in samples],
                                          'note': 'a point of the profile turned by half the angle is not inside the '
                                                  'revolved body: another sketch or axis was revolved'})
                    else:
                        verdict, why = cut_verdict(rays_before, after)
                        if verdict is None:
                            measured['about_axis_skipped'] = why
                        else:
                            about_axis = True
                        if verdict is False:
                            was = [index for index, state_ in enumerate(rays_before or []) if state_ is True]
                            found.append({'check': 'about_axis', 'points': [[round(v, 3) for v in samples[i]]
                                                                            for i in was],
                                          'note': 'every point of the profile turned by half the angle that was in '
                                                  'material is still in material after the cut: another sketch or '
                                                  'axis was revolved'})
                except Exception as exc:
                    measured['rays_error'] = str(exc)[:200]
            if checks['probes'] or checks['volume_delta'] is not None or checks['bodies'] is not None:
                expected_measure, _ = ec.measure(automation, doc, checks, before)
                found += ec.problems(checks, expected_measure)
                measured['probes'] = expected_measure['probes']
            if states_before is not None:
                found += ec.guard_check(states_before, body_guard.read_states(automation, doc), kind, scope_names, merge,
                                        checks['bodies'])
        answer['measured'] = measured
        if found:
            restored = ec.drop(automation, doc, feature, before)
            _drop_axis(automation, doc, spec)
            reasons = {'volume_pappus': 'VOLUME_OFF_AXIS', 'about_axis': 'OFF_AXIS', **ec.REASONS}
            answer.update(reason=reasons.get(found[0]['check'], 'CHECK_FAILED'), problems=found,
                          part_changed=not restored, elapsed_sec=round(time.perf_counter() - started, 3))
            if not restored:
                answer.update(reason='ROLLBACK_INCOMPLETE',
                              hint='The rejected revolve could not be removed cleanly: check the tree (feature_health)')
            elif any(item['check'] in ('other_bodies', 'new_bodies') for item in found):
                answer['hint'] = 'The revolve was deleted again; ' + ec.GUARD_HINT
            else:
                answer['hint'] = 'The revolve was deleted again: read problems'
            return _refused(answer)
        feature_name = str(com_get(feature, 'Name'))
        result_body = None
        if kind == 'boss' and not merge:
            added = [n for n in state['names'] if n not in before['names']]
            result_body = added[0] if len(added) == 1 else None
            if name and result_body:
                # A name of its own: a body called after its feature takes the name of the next feature that changes it.
                # A refusal is reported, the name read back after the feature took its own.
                body_rename = ec.refused_rename(helpers.rename_body(result_body, name, doc))
                if body_rename:
                    answer['body_rename'] = body_rename
        if name:
            feature_name, rename_warning = automation._rename_feature_safe(doc, feature, name)
            if rename_warning:
                answer['rename_warning'] = rename_warning
            if scope_names:
                renamed += ec.keep_scope_names(scope_names, before['names'], doc)
            state = ec.solid_state(automation, doc)
            if result_body:
                result_body = ec.new_body(state['names'], before['names'], result_body)
        passed = ['feature_error'] + (['volume_pappus'] if expected else []) + (['about_axis'] if about_axis else []) + \
            (['guard'] if states_before is not None else []) + \
            (['expect'] if checks['probes'] or checks['volume_delta'] is not None or checks['bodies'] is not None else [])
        answer.update(ok=True, feature=feature_name, volume_delta_mm3=round(delta, 4), bodies=state['names'],
                      **({'result_body': result_body} if result_body else {}),
                      **({'scope_names': renamed} if renamed else {}), checks=passed,
                      part_changed=True, elapsed_sec=round(time.perf_counter() - started, 3))
        if kind == 'boss' and merge and not scope_names:
            lost = [n for n in before['names'] if n not in state['names']]
            if lost:
                answer['names_lost'] = lost
        return answer

    except Exception as exc:
        # B10 of the review: the revolve and the reference axis made for it go again, whatever raised.
        if not is_rpc_disconnect(exc):
            _abandon(automation, doc, feature, spec)
        raise

HELPERS = {'revolve_checked': revolve_checked}
