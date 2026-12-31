"""Curvature and smoothness of faces: principal curvatures at a point,
a grid of samples over a face, ripples, and the continuity of neighbouring faces at the edges they share.

The car body agent judged the body surfaces by its own ISurface.Evaluate grids and its own zebra renders. Measured on
SW2026 SP2.1 (probe v1, %TEMP%\\sw-mcp-finish\\probes\\v1_eval.py, 13.12.2026):
- ISurface.EvaluateAtPoint(x, y, z) (m) answers 11 numbers: the surface normal, principal direction 1, principal
  direction 2 and the principal curvatures k1, k2 (1/m). A cylinder R10 read 0 along its axis and 100 around it, a
  sphere R15 66.67 twice, a lofted sheet 89.6 and -93.5 (a saddle); a positive value bends away from the normal
  (convex for an outward normal);
- the normal is the surface's: the bottom face of a cylinder read (0, 1, 0) like its top. IFace2.FaceInSurfaceSense()
  answered True exactly where that normal pointed into the body (probe v3, 11 faces of a cylinder, a sphere and a
  filleted box: the bottom of the cylinder and five planes of the box) and False where it pointed out, so the outward
  normal of a face is the surface normal turned round when it answers True, and so are the curvatures;
- ISurface.Evaluate(u, v, 2, 2) answers 30 numbers (the point, the derivatives up to the second, the normal);
  IFace2.GetUVBounds gives the parameter box of the face (a trimmed face is smaller than it: IFace2.GetClosestPointOn
  tells a point of the surface outside the face);
- every one of these calls takes 0.20-0.23 ms (the plan feared 2.7 ms a point), so a 12 x 12 grid costs about 0.1 s;
- the points of an edge come from IEdge.Evaluate2 over the range of IEdge.GetCurveParams3 (probe v4); the curve of
  IEdge.GetCurve() is parameterised differently.
"""

from __future__ import annotations

import math

from .com_utils import com_get, typed
from .feature_health import native, wrap
from . import script_helpers as helpers

INSIDE_TOLERANCE_M = 1e-6          # a surface point farther than 1 micrometre from the face is outside its trim
RIPPLE_SHARE = 0.05                # mean curvature below this share of the largest on the face counts as zero
RIPPLE_FLOOR_PER_MM = 1e-4         # ... and below this in any case (a radius of 10 m)
EDGE_SAMPLES = 9
SHARP_DEG = 5.                     # neighbours meeting at more than this are a corner, not a kink
TANGENT_DEG = 0.05                 # ... at less than this they are tangent (G1)
MAX_FACES = 5000                   # a shell of 1 000 faces takes about two minutes with its edges
MAX_GRID = 40


def _face(target):
    """IFace2 of a face object or of a dict that carries one (ray_cast(faces=True) hits, edges() items)."""
    if isinstance(target, dict):
        target = target.get('face')
    face = typed(wrap(target), 'IFace2') if target is not None else None
    if face is None:
        raise ValueError('expected a face (an IFace2, or a ray hit with face)')
    return face


def _reversed(face):
    """Whether the outward normal of the face is the surface normal turned round (FaceInSurfaceSense() True on
    SW2026, probe v3)."""
    try:
        return bool(face.FaceInSurfaceSense())
    except Exception:
        return False


def _surface(face):
    return typed(face.GetSurface(), 'ISurface')


def evaluate(face, surface, reverse, point_m):
    """(normal, direction1, direction2, k1, k2) of the face at a point on it (m); the outward normal, curvatures in
    1/mm, positive bends away from the outward normal (convex)."""
    values = [float(v) for v in list(surface.EvaluateAtPoint(*point_m) or [])]
    if len(values) < 11:
        raise RuntimeError('ISurface.EvaluateAtPoint gave no curvature')
    sign = -1. if reverse else 1.
    normal = [sign * v for v in values[0:3]]
    return normal, values[3:6], values[6:9], sign * values[9] / 1000., sign * values[10] / 1000.


def classify(k1, k2, flat=RIPPLE_FLOOR_PER_MM):
    small = [abs(k) <= flat for k in (k1, k2)]
    if all(small):
        return 'flat'
    if any(small):
        return 'cylindrical'
    if k1 > 0 and k2 > 0:
        return 'convex'
    if k1 < 0 and k2 < 0:
        return 'concave'
    return 'saddle'


def _radius(k):
    return round(1. / abs(k), 4) if abs(k) > 1e-12 else None


def _closest(face, point_mm):
    answer = list(face.GetClosestPointOn(*[float(v) / 1000. for v in point_mm]) or [])
    if len(answer) < 3:
        raise RuntimeError('IFace2.GetClosestPointOn gave no point')
    return [float(v) for v in answer[:3]]


def curvature(face, point=None, doc=None):
    """Principal curvatures of a face at its point nearest to point (mm; default the middle of its box):
    {point_mm, normal, k1_per_mm, k2_per_mm, r1_mm, r2_mm, direction1, direction2, mean_per_mm, gaussian_per_mm2, kind}.
    Signs follow the outward normal of the face: positive bends away from it (convex), negative towards it (concave);
    kind is flat, cylindrical, convex, concave or saddle; a radius is None where the curvature is 0."""
    face = _face(face)
    if point is None:
        box = [float(v) * 1000. for v in list(face.GetBox() or [])[:6]]
        point = [(box[i] + box[i + 3]) / 2. for i in range(3)]
    on = _closest(face, point)
    normal, d1, d2, k1, k2 = evaluate(face, _surface(face), _reversed(face), on)
    return {'point_mm': [round(v * 1000., 4) for v in on], 'normal': [round(v, 6) for v in normal],
            'k1_per_mm': round(k1, 8), 'k2_per_mm': round(k2, 8), 'r1_mm': _radius(k1), 'r2_mm': _radius(k2),
            'direction1': [round(v, 6) for v in d1], 'direction2': [round(v, 6) for v in d2],
            'mean_per_mm': round((k1 + k2) / 2., 8), 'gaussian_per_mm2': round(k1 * k2, 10),
            'kind': classify(k1, k2)}


def surface_grid(face, n=12, doc=None):
    """Samples of a face on an n x n grid of its surface parameters: {uv_bounds, n, samples: rows of {point_mm,
    normal, k1, k2, mean} (1/mm) or None where the grid point lies outside the trimmed face}, about 0.65 ms a sample."""
    if not isinstance(n, int) or isinstance(n, bool) or not 2 <= n <= MAX_GRID:
        raise ValueError(f'n is a whole number of grid points per side, 2..{MAX_GRID}')
    face = _face(face)
    surface = _surface(face)
    reverse = _reversed(face)
    bounds = [float(v) for v in list(face.GetUVBounds() or [])[:4]]
    if len(bounds) < 4:
        raise RuntimeError('IFace2.GetUVBounds gave no parameter box')
    u0, u1, v0, v1 = bounds
    rows = []
    for i in range(n):
        v = v0 + (v1 - v0) * (i + .5) / n
        row = []
        for j in range(n):
            u = u0 + (u1 - u0) * (j + .5) / n
            point = [float(x) for x in list(surface.Evaluate(u, v, 0, 0) or [])[:3]]
            if len(point) < 3:
                row.append(None)
                continue
            on = _closest(face, [x * 1000. for x in point])
            if math.dist(on, point) > INSIDE_TOLERANCE_M:
                row.append(None)
                continue
            normal, _, _, k1, k2 = evaluate(face, surface, reverse, point)
            row.append({'point_mm': [x * 1000. for x in point], 'normal': normal, 'k1': k1, 'k2': k2,
                        'mean': (k1 + k2) / 2.})
        rows.append(row)
    return {'uv_bounds': bounds, 'n': n, 'samples': rows}


def grid_metrics(grid):
    """Curvature range, ripples and the steepest change of mean curvature of one face grid (pure).

    ripples counts the sign changes of the mean curvature along every row and column of the grid, values below
    RIPPLE_SHARE of the largest on the face (and below RIPPLE_FLOOR_PER_MM) counting as zero; a sign change at the
    seam of a closed face is not counted (the grid does not wrap)."""
    samples = [item for row in grid['samples'] for item in row if item is not None]
    if not samples:
        return {'samples': 0}
    k = [value for item in samples for value in (item['k1'], item['k2'])]
    means = [item['mean'] for item in samples]
    largest = max(abs(value) for value in means)
    floor = max(RIPPLE_FLOOR_PER_MM, RIPPLE_SHARE * largest)
    lines = [list(row) for row in grid['samples']] + [list(column) for column in zip(*grid['samples'])]
    ripples, steepest, where = 0, 0., None
    for line in lines:
        last = None
        previous = None
        for item in line:
            if item is None:
                last, previous = None, None
                continue
            if previous is not None:
                gap = math.dist(item['point_mm'], previous['point_mm'])
                if gap > 1e-9:
                    slope = abs(item['mean'] - previous['mean']) / gap
                    if slope > steepest:
                        steepest, where = slope, item['point_mm']
            previous = item
            if abs(item['mean']) < floor:
                continue
            sign = 1 if item['mean'] > 0 else -1
            if last is not None and sign != last:
                ripples += 1
            last = sign
    kinds = {}
    for item in samples:
        kind = classify(item['k1'], item['k2'])
        kinds[kind] = kinds.get(kind, 0) + 1
    result = {'samples': len(samples), 'k_min_per_mm': round(min(k), 8), 'k_max_per_mm': round(max(k), 8),
              'mean_min_per_mm': round(min(means), 8), 'mean_max_per_mm': round(max(means), 8),
              'ripples': ripples, 'kinds': kinds}
    if where is not None:
        result['max_mean_change_per_mm2'] = round(steepest, 10)
        result['max_change_at_mm'] = [round(v, 3) for v in where]
    return result


def _edge_points(edge, count=EDGE_SAMPLES):
    """Points (m) along an edge, its ends left out. IEdge.Evaluate2 over UMinValue..UMaxValue of GetCurveParams3 runs
    from the start to the end of the edge; ICurve.Evaluate2 of GetCurve() over the same range does not (probe v4: a
    line of a filleted box read 10 mm past its end, an arc the other quarter of its circle)."""
    edge = typed(wrap(edge), 'IEdge')
    params = com_get(edge, 'GetCurveParams3')
    t0, t1 = float(params.UMinValue), float(params.UMaxValue)
    points = []
    for index in range(count):
        t = t0 + (t1 - t0) * (index + 1) / (count + 1)
        values = [float(v) for v in list(edge.Evaluate2(t, 0) or [])[:3]]
        if len(values) == 3:
            points.append(values)
    return points


def edge_continuity(edge, faces=None):
    """How two faces meet along their shared edge: {g1_max_deg (the largest angle between their normals),
    g2_max_jump_per_mm (the largest difference of their mean curvatures), at_mm, kind}: corner (above SHARP_DEG),
    kink (a near-tangent joint between TANGENT_DEG and SHARP_DEG: a smooth surface that is not quite tangent),
    tangent (G1, mean curvature jumps: a fillet on a plane), or smooth (G1 and the curvature carried on)."""
    pair = [typed(wrap(face), 'IFace2') for face in (faces or com_get(edge, 'GetTwoAdjacentFaces2') or [])
            if face is not None]
    if len(pair) != 2:
        return None
    data = [(face, _surface(face), _reversed(face)) for face in pair]
    worst_g1, worst_g2, at = 0., 0., None
    for point in _edge_points(edge):
        readings = []
        for face, surface, reverse in data:
            on = _closest(face, [v * 1000. for v in point])
            normal, _, _, k1, k2 = evaluate(face, surface, reverse, on)
            readings.append((normal, (k1 + k2) / 2.))
        (n1, h1), (n2, h2) = readings
        cos = max(-1., min(1., sum(a * b for a, b in zip(n1, n2))))
        angle = math.degrees(math.acos(cos))
        jump = abs(h1 - h2)
        if angle > worst_g1 or (at is None):
            worst_g1, at = max(worst_g1, angle), [round(v * 1000., 3) for v in point]
        worst_g2 = max(worst_g2, jump)
    if at is None:
        return None
    if worst_g1 > SHARP_DEG:
        kind = 'corner'
    elif worst_g1 > TANGENT_DEG:
        kind = 'kink'
    elif worst_g2 > RIPPLE_FLOOR_PER_MM:
        kind = 'tangent'
    else:
        kind = 'smooth'
    return {'g1_max_deg': round(worst_g1, 4), 'g2_max_jump_per_mm': round(worst_g2, 8), 'at_mm': at, 'kind': kind}


def _faces_of(target, doc):
    """[(body name, face index, IFace2)] of a body (name or object), a face, or a list of them."""
    items = target if isinstance(target, (list, tuple)) else [target]
    found = []
    for item in items:
        # A body object is told from a face by QueryInterface (cast): typed() wraps any object with the interface
        # asked for and never answers None, so a body was taken for a face (the review of 6.46.0rc24).
        if isinstance(item, str) or (not isinstance(item, dict) and helpers.cast(wrap(item), 'IBody2') is not None):
            body = helpers.as_body(item, doc)
            name = str(com_get(body, 'Name'))
            for index, face in enumerate(list(com_get(native(body, 'IBody2'), 'GetFaces', default=None) or [])):
                found.append((name, index, typed(face, 'IFace2')))
        else:
            face = _face(item)
            body = com_get(face, 'GetBody', default=None)
            found.append((str(com_get(body, 'Name', default='')) if body is not None else '', None, face))
    return found


def smoothness(target, grid=12, edges=True, doc=None):
    """Smoothness of a body or of faces in numbers (V3): per face its curvature range, ripples (sign changes of the
    mean curvature along the rows and columns of a grid x grid sample) and the steepest change of mean curvature; per
    edge between two of the faces how they meet (edge_continuity: corner, kink, tangent, smooth). Planes are counted
    and skipped. {faces: [...], edges: [...], summary: {faces, curved_faces, ripples, kinks, worst_kink, ...}}."""
    from .cancellation import check as stop_when_cancelled
    automation, doc = helpers._context(doc)
    report_progress = getattr(getattr(automation, '_runtime', None), 'record_progress', None)

    def tell(phase, done, total, unit):
        # More than 200 faces were refused; now they take their time and can be stopped.
        stop_when_cancelled()
        if report_progress is not None and (done % 20 == 0 or done == total):
            try:
                report_progress(phase, completed=done, total=total, unit=unit)
            except Exception:
                pass                # Telemetry never stops a measurement.
    faces = _faces_of(target, doc)
    if len(faces) > MAX_FACES:
        raise ValueError(f'{len(faces)} faces: smoothness takes up to {MAX_FACES}; name faces or a smaller body')
    report, planes = [], 0
    from .com_helpers import surface_kind
    for done, (body, index, face) in enumerate(faces):
        tell('smoothness_faces', done, len(faces), 'faces')
        try:
            kind = surface_kind(face)
        except Exception:
            kind = 'other'
        if kind == 'plane':
            planes += 1
            continue
        entry = {'body': body, 'face': index, 'surface': kind,
                 'area_mm2': round(float(face.GetArea()) * 1e6, 3)}
        try:
            entry.update(grid_metrics(surface_grid(face, grid)))
        except Exception as exc:
            entry['error'] = str(exc)[:200]
        report.append(entry)
    continuity = []
    if edges:
        # A face is found again by its area and box: every GetEdges / GetTwoAdjacentFaces2 gives new COM wrappers.
        positions = {_face_key(face): position for position, (_, _, face) in enumerate(faces)}
        seen = set()
        for done, (body, _, face) in enumerate(faces):
            tell('smoothness_edges', done, len(faces), 'faces')
            for edge in list(com_get(face, 'GetEdges', default=None) or []):
                neighbours = [typed(item, 'IFace2') for item in list(com_get(edge, 'GetTwoAdjacentFaces2',
                                                                             default=None) or []) if item is not None]
                if len(neighbours) != 2:
                    continue
                pair = [positions.get(_face_key(item)) for item in neighbours]
                if None in pair:
                    continue
                key = (tuple(sorted(pair)), _edge_key(edge))
                if key in seen:
                    continue
                seen.add(key)
                try:
                    facts = edge_continuity(edge, neighbours)
                except Exception as exc:
                    facts = {'error': str(exc)[:200]}
                if facts:
                    continuity.append({'body': body, 'faces': [faces[i][1] if faces[i][1] is not None else i
                                                               for i in sorted(pair)], **facts})
    kinks = [item for item in continuity if item.get('kind') == 'kink']
    summary = {'faces': len(faces), 'planes': planes, 'curved_faces': len(report),
               'ripples': sum(item.get('ripples', 0) for item in report), 'edges': len(continuity),
               'kinks': len(kinks), 'tangent_edges': sum(1 for item in continuity if item.get('kind') == 'tangent'),
               'smooth_edges': sum(1 for item in continuity if item.get('kind') == 'smooth')}
    if kinks:
        summary['worst_kink'] = max(kinks, key=lambda item: item['g1_max_deg'])
    rippled = [item for item in report if item.get('ripples')]
    if rippled:
        summary['most_ripples'] = max(rippled, key=lambda item: item['ripples'])
    return {'faces': report, 'edges': continuity, 'summary': summary, 'grid': grid,
            'method': 'ISurface.EvaluateAtPoint on a grid of the surface parameters inside the face (principal '
                      'curvatures, signs for the outward normal); edges sampled at 9 inner points on both faces'}


def _face_key(face):
    """A key of a face that survives new COM wrappers: its area and box (mm, rounded)."""
    box = [round(float(v) * 1000., 4) for v in list(face.GetBox() or [])[:6]]
    return (round(float(face.GetArea()) * 1e6, 4), tuple(box))


def _edge_key(edge):
    """A key of an edge: the ends of its parameter range and its start point (a closed edge has none)."""
    try:
        params = com_get(edge, 'GetCurveParams3')
        vertex = com_get(edge, 'GetStartVertex', default=None)
        start = tuple(round(float(v), 7) for v in list(com_get(vertex, 'GetPoint', default=None) or [])[:3]) \
            if vertex is not None else ()
        return (round(float(params.UMinValue), 9), round(float(params.UMaxValue), 9), start)
    except Exception:
        return id(edge)


def smoothness_options(value):
    """{bodies, grid, edges} of inspect_model(smoothness=...), or None when it is off."""
    from ..shape_program import ProgramError
    if value in (None, False):
        return None
    options = {} if value is True else value
    if not isinstance(options, dict) or set(options) - {'bodies', 'grid', 'edges'}:
        raise ProgramError('INVALID_ARGUMENT', 'smoothness is true or {bodies, grid, edges}')
    bodies = options.get('bodies')
    if bodies is not None and (not isinstance(bodies, list) or not bodies or
                               not all(isinstance(item, str) and item for item in bodies)):
        raise ProgramError('INVALID_ARGUMENT', 'smoothness.bodies is a list of body names')
    grid = options.get('grid', 12)
    if isinstance(grid, bool) or not isinstance(grid, int) or not 2 <= grid <= MAX_GRID:
        raise ProgramError('INVALID_ARGUMENT', f'smoothness.grid is a whole number 2..{MAX_GRID}')
    edges = options.get('edges', True)
    if not isinstance(edges, bool):
        raise ProgramError('INVALID_ARGUMENT', 'smoothness.edges is true or false')
    return {'bodies': bodies, 'grid': grid, 'edges': edges}


def compact_smoothness(facts, limit=12):
    """The summary, the faces with ripples or the widest curvature (at most limit) and the kinks and tangent edges."""
    faces = sorted(facts.get('faces') or [], key=lambda item: (-(item.get('ripples') or 0),
                                                               -abs(item.get('k_max_per_mm') or 0)))
    edges = [item for item in facts.get('edges') or [] if item.get('kind') in ('kink', 'tangent') or item.get('error')]
    edges.sort(key=lambda item: -(item.get('g1_max_deg') or 0))
    keep = ('body', 'face', 'surface', 'area_mm2', 'samples', 'k_min_per_mm', 'k_max_per_mm', 'ripples',
            'max_mean_change_per_mm2', 'max_change_at_mm', 'error')
    result = {'summary': facts.get('summary'), 'grid': facts.get('grid'),
              'faces': [{key: item[key] for key in keep if key in item} for item in faces[:limit]],
              'edges': edges[:limit]}
    if len(faces) > limit:
        result['faces_listed'] = limit
    if len(edges) > limit:
        result['edges_listed'] = limit
    return result


HELPERS = {'curvature': curvature, 'surface_grid': surface_grid, 'smoothness': smoothness}
