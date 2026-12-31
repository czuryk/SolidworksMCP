"""Planes, outlines, curves and extrudes with end conditions in shape programs.

COM-free geometry shared by the program checks, the build plan, the draft and the native build: plane
frames, outline loops with their checks, polygons, interior points and drafted profiles. Coordinates are
mm; plane coordinates (u, v) run along the x and y axes of the plane frame, its normal is x cross y.

These components are rebuilt when their resolved geometry changes: the numbers go into the topology key,
the native entities are plain lines, arcs, splines and planes without equations (a native change of a
global variable alone does not move them).

Measured on SW2026 SP2.1 (6.38): a plane through three 3D-sketch points (CreatePlaneThru3Points3) has
the normal of the three points' order and a sketch frame whose x axis is model X projected onto it
(Z when the normal is near X); its sketch origin is the model origin projected onto it. Lines, 3-point
arcs, circles and splines placed through ModelToSketchTransform close as drawn: a sketch has one region
per loop (a hole is a region of its own) and an extrude of it subtracts the holes.
"""

from __future__ import annotations

import math
from collections import OrderedDict

# Helpers make no body. A split region (S6, shape_regions) is one too: it splits the faces of its host, which keeps
# its body and name. A port is a coordinate system with its Z axis and the
# plane through its origin normal to that axis: what an assembly mates the part by.
# A cosmetic thread (H-20) is a SolidWorks annotation on a round edge of its host: no geometry, the host keeps its body.
HELPER_KINDS = frozenset({'plane', 'outline', 'curve', 'surface_curve', 'split_region', 'port', 'cosmetic_thread'})
# Surfaces (S5, shape_sheets): sheets, knits and thickened or cut solids; trim_sheet (S6) is a sheet as well.
SHEET_KINDS = frozenset({'boundary_surface', 'loft_surface', 'planar_surface', 'offset_surface', 'knit', 'thicken',
                         'cut_with_surface', 'trim_sheet'})
# An outline turned about an axis or carried along a curve, a body stretched by factors (shape_sweeps).
SWEPT_KINDS = frozenset({'revolve_outline', 'sweep', 'scale', 'loft_outlines'})
# A groove (S7, shape_recipes) cuts a tube along a line projected onto its host at every build.
FREEFORM_KINDS = HELPER_KINDS | {'extrude', 'groove'} | SHEET_KINDS | SWEPT_KINDS
OUTPUTS = {'plane': 'plane', 'outline': 'outline', 'curve': 'curve', 'surface_curve': 'curve', 'split_region': 'region',
           'port': 'port', 'cosmetic_thread': 'thread'}
# The native features of a port besides its coordinate system <name>: the Z axis, the plane normal to it through the
# origin and the 3D sketch they are built from (points and lines 10 mm long).
PORT_SUFFIXES = ('_Axis', '_Plane', '_Points')
# The standard planes as plane frames: their native sketch axes (shape_equations.PLANE_FRAMES).
STANDARD_PLANES = {
    'Front': {'origin': (0., 0., 0.), 'x_axis': (1., 0., 0.), 'y_axis': (0., 1., 0.), 'normal': (0., 0., 1.)},
    'Top': {'origin': (0., 0., 0.), 'x_axis': (1., 0., 0.), 'y_axis': (0., 0., -1.), 'normal': (0., 1., 0.)},
    'Right': {'origin': (0., 0., 0.), 'x_axis': (0., 0., -1.), 'y_axis': (0., 1., 0.), 'normal': (1., 0., 0.)},
}
TOLERANCE = 1e-6           # mm: segment ends meet
ON_PLANE = 1e-3            # mm: a model point given for an outline lies on its plane; it is drawn projected on it
                           # (1e-5 made programs write 13-18 digits)
ARC_SEGMENTS = 64          # draft polygon segments of a full circle
SPLINE_STEPS = 32          # draft polygon segments per spline span (fewer for a spline with many points)
SPLINE_POLYGON_POINTS = 2048   # at most this many draft polygon points per spline
MAX_POINTS = 256           # points of one spline or curve
MAX_SEGMENTS = 256         # segments of one outline
SURFACE_SPACING_MM = 2.0   # a surface curve is projected at points at most this far apart
FINE_ENDS = 8              # ... and its first and last step are cut into this many
DIRECTION_COS = 1e-3       # an extrude direction this close to the outline plane picks no side
SLANT_COS = math.sin(math.radians(5))   # an extrude runs aslant at least 5 degrees out of its plane
OPERATIONS = ('new', 'cut', 'join')
END_TYPES = ('blind', 'mid_plane', 'through_all', 'up_to_next', 'up_to_body', 'up_to_face', 'offset_from_face')
FACE_ENDS = ('up_to_face', 'offset_from_face')
# End conditions the draft can only estimate: they stop at native geometry.
ESTIMATED_ENDS = ('up_to_next', 'up_to_body', 'up_to_face', 'offset_from_face')
DRAFT_SIDES = ('outward', 'inward')


def output_of(kind, geometry=None):
    """What a component of this kind is: 'solid' (bodies), 'sheet' (surface bodies), 'plane', 'outline' or 'curve'.
    A mirror is what its seeds are; the program records that per component."""
    if kind in SHEET_KINDS:
        from .shape_sheets import sheet_output
        return sheet_output(kind, geometry)
    return OUTPUTS.get(kind, 'solid')


def node_outputs(nodes):
    """{component: output} of program nodes in order; a mirror makes what its seeds are."""
    outputs = {}
    for node in nodes:
        kind, geometry = node['kind'], node.get('geometry') or {}
        seeds = geometry.get('seeds') or []
        outputs[node['id']] = outputs.get(seeds[0], 'solid') if kind == 'mirror' and seeds else \
            output_of(kind, geometry)
    return outputs


def node_consumes(node):
    """Seeds an extrude or a surface component consumes, from its geometry alone (roles)."""
    kind, geometry = node.get('kind'), node.get('geometry') or {}
    seeds, roles = geometry.get('seeds') or [], geometry.get('roles') or {}
    if kind == 'extrude':
        return [seeds[i] for i in [roles.get('profile', 0)] + (roles.get('scope', [])
                                                              if geometry.get('operation') != 'new' else [])]
    if kind in ('knit', 'scale', 'loft_outlines'):
        return list(seeds)
    if kind == 'trim_sheet':
        return [seeds[roles['sheet']], seeds[roles['outline']]]
    if kind == 'cut_with_surface' and geometry.get('removes_sheet'):
        return [seeds[roles['target']], seeds[roles['sheet']]]
    picked = {'thicken': 'sheet', 'cut_with_surface': 'target', 'planar_surface': 'outline',
              'split_region': 'outline', 'revolve_outline': 'profile', 'sweep': 'profile'}.get(kind)
    return [seeds[roles[picked]]] if picked and picked in roles else []


def _error(code, message, **details):
    from .shape_program import ProgramError
    return ProgramError(code, message, **details)


# ---------------------------------------------------------------------------------------------
# Vectors
# ---------------------------------------------------------------------------------------------

def dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def sub(a, b):
    return tuple(x - y for x, y in zip(a, b))


def add(a, b):
    return tuple(x + y for x, y in zip(a, b))


def scale(a, k):
    return tuple(x * k for x in a)


def cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def norm(a):
    return math.sqrt(dot(a, a))


def unit(a, code='INVALID_DIRECTION', message='A direction must not be zero', **details):
    length = norm(a)
    if not math.isfinite(length) or length < 1e-12:
        raise _error(code, message, **details)
    return tuple(x / length for x in a)


def rounded(value, digits=9):
    """A JSON-stable copy for topology keys: floats rounded, tuples as lists."""
    if isinstance(value, float):
        result = round(value, digits)
        return 0.0 if result == 0 else result
    if isinstance(value, (list, tuple)):
        return [rounded(v, digits) for v in value]
    if isinstance(value, dict):
        return {k: rounded(v, digits) for k, v in value.items()}
    return value


# ---------------------------------------------------------------------------------------------
# Planes
# ---------------------------------------------------------------------------------------------

def default_x_axis(normal):
    """Model X projected onto the plane; -Z for a plane near Right, so a plane with the normal of a
    standard plane gets that plane's sketch axes."""
    for seed in ((1., 0., 0.), (0., 0., -1.), (0., 1., 0.)):
        along = dot(seed, normal)
        if abs(along) < .9:
            return unit(sub(seed, scale(normal, along)))
    raise AssertionError('no seed axis')       # pragma: no cover - three orthogonal seeds


def _in_plane_axis(x_dir, normal, name):
    along = dot(x_dir, normal)
    projected = sub(x_dir, scale(normal, along))
    if norm(projected) < 1e-9 * max(norm(x_dir), 1e-12):
        raise _error('INVALID_PLANE', f"plane '{name}': x_dir is parallel to the normal", component=name)
    return unit(projected)


def plane_frame(g, name='plane'):
    """{'origin', 'x_axis', 'y_axis', 'normal'} of a resolved plane node; a fit adds its residuals."""
    mode = g['mode']
    extra = {}
    if mode == 'normal':
        normal = unit(g['normal'], 'INVALID_PLANE', f"plane '{name}': the normal is zero", component=name)
        origin = tuple(g['origin'])
        x_axis = default_x_axis(normal) if g.get('x_dir') is None else _in_plane_axis(g['x_dir'], normal, name)
    elif mode == 'points':
        p0, p1, p2 = (tuple(p) for p in g['points'])
        u, w = sub(p1, p0), sub(p2, p0)
        if norm(u) < 1e-6 or norm(w) < 1e-6 or norm(sub(p2, p1)) < 1e-6:
            raise _error('INVALID_PLANE', f"plane '{name}': two of the three points coincide", component=name)
        normal_raw = cross(u, w)
        if norm(normal_raw) < 1e-9 * norm(u) * norm(w):
            raise _error('INVALID_PLANE', f"plane '{name}': the three points lie on one line", component=name)
        normal, origin = unit(normal_raw), p0
        x_axis = unit(u) if g.get('x_dir') is None else _in_plane_axis(g['x_dir'], normal, name)
    elif mode == 'fit':
        import numpy as np
        points = np.asarray(g['points'], float)
        center = points.mean(axis=0)
        _, values, vectors = np.linalg.svd(points - center)
        if len(values) < 2 or values[0] < 1e-9 or values[1] < 1e-9 * values[0]:
            raise _error('INVALID_PLANE', f"plane '{name}': the fit points lie on one line", component=name)
        normal = tuple(float(v) for v in vectors[2])
        # A fit has no side of its own: the largest component of the normal is positive.
        if normal[max(range(3), key=lambda i: abs(normal[i]))] < 0:
            normal = scale(normal, -1.)
        normal = unit(normal)
        origin = tuple(float(v) for v in center)
        distances = (points - center) @ np.asarray(normal)
        extra = {'fit_rms_mm': float(np.sqrt(np.mean(distances ** 2))),
                 'fit_max_mm': float(np.max(np.abs(distances)))}
        x_axis = default_x_axis(normal) if g.get('x_dir') is None else _in_plane_axis(g['x_dir'], normal, name)
    else:
        raise _error('INVALID_PLANE', f"plane '{name}': unknown definition {mode!r}", component=name)
    return {'origin': tuple(float(v) for v in origin), 'x_axis': x_axis, 'y_axis': cross(normal, x_axis),
            'normal': normal, **extra}


def port_frame(g, name='port'):
    """{'origin', 'x_axis', 'y_axis', 'z_axis'} of a resolved port node: z along axis, x along x_axis projected
    normal to it (by default model X projected, -Z for an axis near X, as for a plane with that normal), y = z x x."""
    z_axis = unit(g['axis'], 'INVALID_PORT', f"port '{name}': the axis is zero", component=name)
    if g.get('x_axis') is None:
        x_axis = default_x_axis(z_axis)
    else:
        along = dot(g['x_axis'], z_axis)
        projected = sub(g['x_axis'], scale(z_axis, along))
        if norm(projected) < 1e-9 * max(norm(g['x_axis']), 1e-12):
            raise _error('INVALID_PORT', f"port '{name}': x_axis is parallel to the axis", component=name)
        x_axis = unit(projected)
    return {'origin': tuple(float(v) for v in g['origin']), 'x_axis': x_axis, 'y_axis': cross(z_axis, x_axis),
            'z_axis': z_axis}


def to_model(frame, u, v, w=0.):
    o, x, y, n = frame['origin'], frame['x_axis'], frame['y_axis'], frame['normal']
    return tuple(o[i] + u * x[i] + v * y[i] + w * n[i] for i in range(3))


def to_plane(frame, point):
    """(u, v, distance from the plane) of a model point."""
    offset = sub(tuple(point), frame['origin'])
    return dot(offset, frame['x_axis']), dot(offset, frame['y_axis']), dot(offset, frame['normal'])


# ---------------------------------------------------------------------------------------------
# Outlines
# ---------------------------------------------------------------------------------------------

def _arc_circle(a, m, b):
    """(center, radius) of the circle through three plane points, or None when they are collinear."""
    ax, ay = a
    bx, by = m
    cx, cy = b
    d = 2 * (ax * (by - cy) + bx * (cy - ay) + cx * (ay - by))
    scale_ = max(math.dist(a, m), math.dist(m, b), math.dist(a, b))
    if abs(d) < 1e-9 * scale_ * scale_:
        return None
    ux = ((ax * ax + ay * ay) * (by - cy) + (bx * bx + by * by) * (cy - ay) + (cx * cx + cy * cy) * (ay - by)) / d
    uy = ((ax * ax + ay * ay) * (cx - bx) + (bx * bx + by * by) * (ax - cx) + (cx * cx + cy * cy) * (bx - ax)) / d
    return (ux, uy), math.dist((ux, uy), a)


def _arc_sweep(center, a, m, b):
    """(start angle, signed sweep) of the arc from a through m to b."""
    angle = lambda p: math.atan2(p[1] - center[1], p[0] - center[0])
    start, middle, end = angle(a), angle(m), angle(b)
    ccw = (end - start) % (2 * math.pi)
    through = (middle - start) % (2 * math.pi)
    return (start, ccw) if through < ccw else (start, ccw - 2 * math.pi)


def spline_steps(count, closed=False):
    """Draft polygon segments per span of a spline through count points."""
    spans = count if closed else count - 1
    return max(4, min(SPLINE_STEPS, SPLINE_POLYGON_POINTS // max(spans, 1)))


_spline_cache = OrderedDict()   # (points, closed, steps, min_chord) -> sample array; a program draws a curve many times
SPLINE_CACHE_SIZE = 512


def spline_samples(points, closed=False, steps=SPLINE_STEPS, min_chord=0.):
    """Points along an interpolating cubic spline through points (chord-length parameters); the last
    point is left out of a closed one. Natural ends for an open spline, periodic for a closed one.

    The spline SolidWorks draws through the same points (CreateSpline2): a closed one through
    (-6, 25), (6, 25), (6, 35), (-6, 35) encloses 184.555 mm2, these samples 184.555 with 256 steps per
    span and 184.538 with 64; an open one closed by a line, 133.759 against 133.763 and 133.757.
    """
    return [tuple(point) for point in spline_array(points, closed, steps, min_chord).tolist()]


def spline_array(points, closed=False, steps=SPLINE_STEPS, min_chord=0.):
    """spline_samples as a read-only (N, D) array; the last curves are remembered (12.3 of the 13.9 s run_program took
    on a large part went into the same splines, point by point)."""
    import numpy as np
    pts = np.asarray(points, float)
    key = (pts.shape, pts.tobytes(), bool(closed), int(steps), float(min_chord))
    known = _spline_cache.get(key)
    if known is not None:
        _spline_cache.move_to_end(key)
        return known
    samples = _spline(pts, closed, int(steps), min_chord)
    samples.setflags(write=False)
    _spline_cache[key] = samples
    while len(_spline_cache) > SPLINE_CACHE_SIZE:
        _spline_cache.popitem(last=False)
    return samples


def _spline(pts, closed, steps, min_chord):
    import numpy as np
    if closed:
        pts = np.vstack([pts, pts[:1]])
    n = len(pts) - 1                       # spans
    h = np.linalg.norm(np.diff(pts, axis=0), axis=1)
    if min_chord:
        # Coincident neighbours (curves that meet, through a surface) are a span of no length, not a failure.
        h = np.maximum(h, min_chord)
    if n == 1:
        lines = pts[0] + (pts[1] - pts[0]) * np.linspace(0, 1, steps + 1)[:, None]
        return lines[:-1] if closed else lines
    # Second derivatives M_i of each coordinate at the points: periodic (M_n = M_0, the neighbours of
    # point 0 are points n-1 and 1) or natural (M_0 = M_n = 0).
    size = n if closed else n + 1
    matrix = np.zeros((size, size))
    rhs = np.zeros((size, pts.shape[1]))
    for i in (range(n) if closed else range(1, n)):
        hp, hn = h[(i - 1) % n], h[i]
        previous, here, following = pts[(i - 1) % n], pts[i], pts[i + 1]
        left, right = ((i - 1) % n, (i + 1) % n) if closed else (i - 1, i + 1)
        matrix[i, left] += hp / 6
        matrix[i, i] += (hp + hn) / 3
        matrix[i, right] += hn / 6
        rhs[i] = (following - here) / hn - (here - previous) / hp
    if not closed:
        matrix[0, 0] = matrix[n, n] = 1.
    curvature = np.linalg.solve(matrix, rhs)
    if closed:
        curvature = np.vstack([curvature, curvature[:1]])
    # Every span at once: x runs over (spans, steps), the values over (spans, steps, coordinates). The order of the
    # operations is the one of the loop this replaces, so the samples are the same to the last bit.
    span = h[:, None, None]
    x = np.linspace(0, 1, steps, endpoint=False)[None, :, None] * span
    a, b, ma, mb = (item[:, None, :] for item in (pts[:-1], pts[1:], curvature[:-1], curvature[1:]))
    samples = (ma * (span - x) ** 3 / (6 * span) + mb * x ** 3 / (6 * span) +
               (a / span - ma * span / 6) * (span - x) + (b / span - mb * span / 6) * x).reshape(-1, pts.shape[1])
    return samples if closed else np.vstack([samples, pts[-1:]])


def _segment_polygon(segment):
    """Polygon points of one segment in plane coordinates, its end point left out (the next segment
    starts there); a full loop (circle, closed spline) gives its whole ring."""
    kind = segment['kind']
    if kind == 'line':
        return [segment['points'][0]]
    if kind == 'arc':
        center, radius = segment['center'], segment['radius']
        start, sweep = segment['start_angle'], segment['sweep']
        count = max(4, math.ceil(abs(sweep) / (2 * math.pi) * ARC_SEGMENTS))
        return [(center[0] + radius * math.cos(start + sweep * k / count),
                 center[1] + radius * math.sin(start + sweep * k / count)) for k in range(count)]
    if kind == 'circle':
        center, radius = segment['center'], segment['radius']
        return [(center[0] + radius * math.cos(2 * math.pi * k / ARC_SEGMENTS),
                 center[1] + radius * math.sin(2 * math.pi * k / ARC_SEGMENTS)) for k in range(ARC_SEGMENTS)]
    closed = bool(segment.get('closed'))
    samples = spline_samples(segment['points'], closed, spline_steps(len(segment['points']), closed))
    return samples if closed else samples[:-1]


def polygon_area(points):
    return sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(points, points[1:] + points[:1])) / 2


def point_in_polygon(point, polygon):
    x, y = point
    inside = False
    for (x1, y1), (x2, y2) in zip(polygon, polygon[1:] + polygon[:1]):
        if (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
            inside = not inside
    return inside


def _crossing(edges_a, edges_b, same, labels):
    """First proper crossing between two edge lists (numpy, one edge against all): (i, j, point) or None."""
    import numpy as np
    a = np.asarray([e[0] for e in edges_a], float)
    b = np.asarray([e[1] for e in edges_a], float)
    c = np.asarray([e[0] for e in edges_b], float)
    d = np.asarray([e[1] for e in edges_b], float)
    count_b = len(edges_b)

    def side(p, q, r):
        return (q[..., 0] - p[..., 0]) * (r[..., 1] - p[..., 1]) - (q[..., 1] - p[..., 1]) * (r[..., 0] - p[..., 0])
    low_b, high_b = np.minimum(c, d), np.maximum(c, d)
    for i in range(len(edges_a)):
        low, high = np.minimum(a[i], b[i]), np.maximum(a[i], b[i])
        near = np.all((low_b <= high + 1e-12) & (high_b >= low - 1e-12), axis=1)
        if same:
            # Neighbouring edges of one loop share a vertex by construction.
            near[i] = False
            near[(i + 1) % count_b] = False
            near[(i - 1) % count_b] = False
        candidates = np.flatnonzero(near)
        if not len(candidates):
            continue
        s1 = side(a[i], b[i], c[candidates])
        s2 = side(a[i], b[i], d[candidates])
        s3 = side(c[candidates], d[candidates], a[i])
        s4 = side(c[candidates], d[candidates], b[i])
        hit = np.flatnonzero((s1 * s2 < 0) & (s3 * s4 < 0))
        if len(hit):
            j = int(candidates[hit[0]])
            t = s3[hit[0]] / (s3[hit[0]] - s4[hit[0]])
            point = a[i] + t * (b[i] - a[i])
            return i, j, (float(point[0]), float(point[1]))
    return None


# Checked loops of outlines already planned, by their segments (6.46.0rc62): an edit plans the program five or six times.
_LOOP_CACHE = {}
LOOP_CACHE_SIZE = 2048


def outline_loops(segments, name='outline'):
    """Check plane-coordinate segments and group them into closed loops (outline_loops_checked); a valid outline is
    kept by its segments, so planning the same program again does not check it again. Errors are never kept: they
    name the outline."""
    import json
    try:
        key = json.dumps(segments, sort_keys=True, default=repr)
    except (TypeError, ValueError):
        key = None
    loops = _LOOP_CACHE.get(key) if key is not None else None
    if loops is None:
        loops = outline_loops_checked(segments, name)
        if key is not None:
            if len(_LOOP_CACHE) >= LOOP_CACHE_SIZE:
                _LOOP_CACHE.pop(next(iter(_LOOP_CACHE)))
            _LOOP_CACHE[key] = loops
    return [{**loop, 'polygon': list(loop['polygon']), 'edge_segments': list(loop['edge_segments']),
             'segments': [dict(segment) for segment in loop['segments']]} for loop in loops]


def outline_loops_checked(segments, name='outline'):
    """Check plane-coordinate segments and group them into closed loops.

    segments: [{'kind': 'line'|'arc'|'spline'|'circle', 'points' | 'center', 'radius', 'closed'}] with
    (u, v) points. Returns [{'segments': [...], 'polygon': [(u, v)], 'edge_segments': [segment numbers],
    'area', 'depth'}]: depth 0 is an outer loop, 1 a hole, 2 an island inside a hole and so on. Errors name the
    segment (1-based).
    """
    checked = []
    for number, segment in enumerate(segments, start=1):
        kind = segment['kind']
        where = f"outline '{name}', segment {number}"
        if kind == 'line':
            a, b = segment['points']
            if math.dist(a, b) < TOLERANCE:
                raise _error('INVALID_OUTLINE', f'{where}: the line has no length', component=name, segment=number,
                             at=list(a))
            checked.append({**segment, 'index': number})
        elif kind == 'arc':
            a, m, b = segment['points']
            circle = _arc_circle(a, m, b) if min(math.dist(a, m), math.dist(m, b), math.dist(a, b)) >= TOLERANCE \
                else None
            if circle is None:
                raise _error('INVALID_OUTLINE', f'{where}: the arc points coincide or lie on one line',
                             component=name, segment=number, at=list(m))
            center, radius = circle
            start, sweep = _arc_sweep(center, a, m, b)
            checked.append({**segment, 'index': number, 'center': center, 'radius': radius,
                            'start_angle': start, 'sweep': sweep})
        elif kind == 'spline':
            points = segment['points']
            closed = bool(segment.get('closed'))
            if len(points) < (3 if closed else 2) or len(points) > MAX_POINTS:
                raise _error('INVALID_OUTLINE', f'{where}: a spline needs {3 if closed else 2} to {MAX_POINTS} points'
                             + (' when it is closed' if closed else ''), component=name, segment=number)
            ring = list(points) + ([points[0]] if closed else [])
            for k, (p, q) in enumerate(zip(ring, ring[1:]), start=1):
                if math.dist(p, q) < TOLERANCE:
                    raise _error('INVALID_OUTLINE', f'{where}: spline points {k} and {k % len(points) + 1} coincide',
                                 component=name, segment=number, point=k, at=list(p))
            checked.append({**segment, 'index': number, 'closed': closed})
        elif kind == 'circle':
            if not segment['radius'] > 0:
                raise _error('INVALID_OUTLINE', f'{where}: the radius must be positive', component=name,
                             segment=number)
            checked.append({**segment, 'index': number})
        else:
            raise _error('INVALID_OUTLINE', f"{where}: unknown segment {kind!r}; use line, arc, spline or circle",
                         component=name, segment=number)
    loops, current = [], []

    def ends(segment):
        points = segment['points']
        return points[0], points[-1]
    for segment in checked:
        number = segment['index']
        if segment['kind'] == 'circle' or (segment['kind'] == 'spline' and segment['closed']):
            if current:
                raise _error('OUTLINE_OPEN', f"outline '{name}': the loop that starts at segment "
                             f"{current[0]['index']} does not close before segment {number}, a closed "
                             f"{segment['kind']}", component=name, segment=current[0]['index'],
                             at=list(ends(current[-1])[1]))
            loops.append([segment])
            continue
        start, end = ends(segment)
        if current and math.dist(ends(current[-1])[1], start) > TOLERANCE:
            gap = math.dist(ends(current[-1])[1], start)
            raise _error('OUTLINE_OPEN', f"outline '{name}': segment {number} does not start where segment "
                         f"{current[-1]['index']} ends (gap {gap:.6g} mm)", component=name, segment=number,
                         at=list(start), previous_end=list(ends(current[-1])[1]), gap_mm=gap)
        current.append(segment)
        if math.dist(end, ends(current[0])[0]) <= TOLERANCE:
            loops.append(current)
            current = []
    if current:
        gap = math.dist(ends(current[-1])[1], ends(current[0])[0])
        raise _error('OUTLINE_OPEN', f"outline '{name}': the loop that starts at segment {current[0]['index']} "
                     f"does not close (its end is {gap:.6g} mm from its start)", component=name,
                     segment=current[0]['index'], at=list(ends(current[-1])[1]), gap_mm=gap)
    if not loops:
        raise _error('INVALID_OUTLINE', f"outline '{name}' has no segments", component=name)
    result = []
    for loop in loops:
        polygon, edge_segments = [], []
        for segment in loop:
            points = _segment_polygon(segment)
            polygon.extend(points)
            edge_segments.extend([segment['index']] * len(points))
        edges = list(zip(polygon, polygon[1:] + polygon[:1]))
        found = _crossing(edges, edges, True, None)
        if found:
            i, j, at = found
            first, second = edge_segments[i], edge_segments[j]
            raise _error('OUTLINE_CROSSING', f"outline '{name}': segments {min(first, second)} and "
                         f"{max(first, second)} cross at (u {at[0]:.4g}, v {at[1]:.4g})" if first != second else
                         f"outline '{name}': segment {first} crosses itself at (u {at[0]:.4g}, v {at[1]:.4g})",
                         component=name, segments=sorted({first, second}), at=[round(at[0], 4), round(at[1], 4)])
        area = polygon_area(polygon)
        if abs(area) < 1e-9:
            raise _error('INVALID_OUTLINE', f"outline '{name}': the loop that starts at segment {loop[0]['index']} "
                         'encloses no area', component=name, segment=loop[0]['index'])
        result.append({'segments': loop, 'polygon': polygon, 'edge_segments': edge_segments, 'area': abs(area),
                       'edges': edges})
    # Loops whose boxes are apart cannot cross (the same 1e-12 as the edge test): a masonry outline of hundreds of
    # brick loops checked every pair one numpy call at a time (6.46.0rc62).
    boxes = [(min(p[0] for p in loop['polygon']), min(p[1] for p in loop['polygon']),
              max(p[0] for p in loop['polygon']), max(p[1] for p in loop['polygon'])) for loop in result]
    for k, loop in enumerate(result):
        for m in range(k + 1, len(result)):
            other, a, b = result[m], boxes[k], boxes[m]
            if a[2] < b[0] - 1e-12 or b[2] < a[0] - 1e-12 or a[3] < b[1] - 1e-12 or b[3] < a[1] - 1e-12:
                continue
            found = _crossing(loop['edges'], other['edges'], False, None)
            if found:
                i, j, at = found
                first, second = loop['edge_segments'][i], other['edge_segments'][j]
                raise _error('OUTLINE_CROSSING', f"outline '{name}': segments {first} and {second} of two loops "
                             f"cross at (u {at[0]:.4g}, v {at[1]:.4g})", component=name, segments=[first, second],
                             at=[round(at[0], 4), round(at[1], 4)])
    for loop in result:
        inside = [other for other in result if other is not loop and point_in_polygon(loop['polygon'][0],
                                                                                   other['polygon'])]
        loop['depth'] = len(inside)
        del loop['edges']
    return result


# The clearance grids of outlines already planned, by their geometry (6.46.0rc62): an edit plans the program five or six
# times (patched program, reconcile, update, draft, warnings), and the building of a game model (328 masonry outlines)
# spent 90 s of a 98 s edit scanning the same grids in Python.
_SCAN_CACHE = {}
SCAN_CACHE_SIZE = 4096


def wall_points(polygon, holes):
    """The middle of the wall opposite every edge: a frame thinner than the step of
    the grid has no grid point inside, and was refused as an outline without an area."""
    import numpy as np
    rings = [polygon] + [hole for hole in holes if point_in_polygon(hole[0], polygon)]
    edges = np.array([edge for ring in rings for edge in zip(ring, ring[1:] + ring[:1])], float)
    a, ab = edges[:, 0], edges[:, 1] - edges[:, 0]
    found = []
    for i, (p, d) in enumerate(zip(a, ab)):
        size = math.hypot(*d)
        if size < 1e-9:
            continue
        middle = p + d / 2
        for n in (np.array([-d[1], d[0]]) / size, np.array([d[1], -d[0]]) / size):      # both sides of the edge
            across = n[0] * ab[:, 1] - n[1] * ab[:, 0]
            with np.errstate(divide='ignore', invalid='ignore'):
                s = ((a[:, 0] - middle[0]) * ab[:, 1] - (a[:, 1] - middle[1]) * ab[:, 0]) / across
                t = ((a[:, 0] - middle[0]) * n[1] - (a[:, 1] - middle[1]) * n[0]) / across
            hit = (np.abs(across) > 1e-12) & (s > 1e-9) & (t >= 0) & (t <= 1)
            hit[i] = False
            if hit.any():
                q = tuple(float(v) for v in middle + n * s[hit].min() / 2)
                if point_in_polygon(q, polygon) and not any(point_in_polygon(q, hole) for hole in holes):
                    found.append(q)
    return found


def _clearances(points, edges):
    """The distance of every point to the nearest edge."""
    import numpy as np
    p = np.asarray(points, float)
    a = np.array([e[0] for e in edges], float)
    ab = np.array([e[1] for e in edges], float) - a
    length = (ab ** 2).sum(axis=1)
    qx, qy = p[:, 0][:, None], p[:, 1][:, None]
    with np.errstate(divide='ignore', invalid='ignore'):
        t = np.where(length < 1e-24, 0., ((qx - a[:, 0]) * ab[:, 0] + (qy - a[:, 1]) * ab[:, 1]) / length)
    t = np.clip(t, 0., 1.)
    return np.hypot(qx - (a[:, 0] + t * ab[:, 0]), qy - (a[:, 1] + t * ab[:, 1])).min(axis=1)


def _loop_scan(polygon, holes, grid):
    """(points [(u, v)], clearance array) of the grid points of one outer loop that lie inside it and outside the
    holes, in the order of the original scan (i outer, j inner; the same floating point as point_in_polygon). A wall
    between two grid lines has none: then the middles of the walls."""
    import numpy as np
    us, vs = [p[0] for p in polygon], [p[1] for p in polygon]
    u0, u1, v0, v1 = min(us), max(us), min(vs), max(vs)
    edges = list(zip(polygon, polygon[1:] + polygon[:1]))
    inner = [hole for hole in holes if point_in_polygon(hole[0], polygon)]
    for hole in inner:
        edges += list(zip(hole, hole[1:] + hole[:1]))
    grid_points = [(u0 + (u1 - u0) * i / grid, v0 + (v1 - v0) * j / grid)
                   for i in range(1, grid) for j in range(1, grid)]
    px = np.array([p[0] for p in grid_points])
    py = np.array([p[1] for p in grid_points])

    def inside(poly):
        ring = np.asarray(poly, float)
        x1, y1 = ring[:, 0][:, None], ring[:, 1][:, None]
        x2, y2 = np.roll(ring[:, 0], -1)[:, None], np.roll(ring[:, 1], -1)[:, None]
        with np.errstate(divide='ignore', invalid='ignore'):
            crossing = ((y1 > py) != (y2 > py)) & (px < x1 + (py - y1) * (x2 - x1) / (y2 - y1))
        return (np.count_nonzero(crossing, axis=0) % 2) == 1
    keep = inside(polygon)
    for hole in holes:
        keep &= ~inside(hole)
    points = [p for p, kept in zip(grid_points, keep) if kept]
    if not points:
        points = wall_points(polygon, holes)
        return points, (_clearances(points, edges) if points else np.zeros(0)), edges
    qx, qy = px[keep][:, None], py[keep][:, None]
    a = np.array([e[0] for e in edges], float)
    b = np.array([e[1] for e in edges], float)
    ab = b - a
    length = (ab ** 2).sum(axis=1)
    with np.errstate(divide='ignore', invalid='ignore'):
        t = np.where(length < 1e-24, 0., ((qx - a[:, 0]) * ab[:, 0] + (qy - a[:, 1]) * ab[:, 1]) / length)
    t = np.clip(t, 0., 1.)
    clearance = np.hypot(qx - (a[:, 0] + t * ab[:, 0]), qy - (a[:, 1] + t * ab[:, 1])).min(axis=1)
    return points, clearance, edges


def _scans(loops, grid):
    """The scan of every outer loop, kept by the geometry of the loops."""
    key = (grid, tuple((loop['depth'], tuple(map(tuple, loop['polygon']))) for loop in loops))
    found = _SCAN_CACHE.get(key)
    if found is None:
        # The holes of an island are the loops one level below it; its own hole holds it and is none of them.
        holes = {depth: [loop['polygon'] for loop in loops if loop['depth'] == depth + 1]
                 for depth in {loop['depth'] for loop in loops}}
        found = [(loop, _loop_scan(loop['polygon'], holes[loop['depth']], grid)) for loop in loops
                 if not loop['depth'] % 2]
        if len(_SCAN_CACHE) >= SCAN_CACHE_SIZE:
            _SCAN_CACHE.pop(next(iter(_SCAN_CACHE)))
        _SCAN_CACHE[key] = found
    return found


def interior_point(loops, grid=32):
    """A point of the profile region far from its edges, in plane coordinates: inside an outer loop, outside
    its holes. Rays from it check where an extrusion ends."""
    for loop, scan in sorted(_scans(loops, grid), key=lambda item: -item[0]['area']):
        points, clearance = scan[0], scan[1]
        if not points:
            continue
        # The point the original scan chose: among the near-best (numpy rounds the last bit differently) the exact
        # distances decide in scan order, so an end face found from this point stays where it was.
        best, best_distance = None, -1.
        for index in [int(i) for i in (clearance >= clearance.max() - 1e-9).nonzero()[0]]:
            p = points[index]
            distance = min(_point_segment(p, a, b) for a, b in scan[2])
            if distance > best_distance:
                best, best_distance = p, distance
        return best, best_distance
    raise _error('INVALID_OUTLINE', 'The outline has no area to extrude')


MOST_LOOP_POINTS = 12       # outlines of many loops: rays from this many of them check the end


def interior_points(loops, count=5, grid=32, room=0.):
    """Up to count points of the profile region well inside it and spread over it: one ray can meet an opening or merged
    material, the median of several does not.

    An outline of several loops has a point in every loop (at most
    MOST_LOOP_POINTS, spread over them: a grille of twelve slots was judged by the slots around one spot), and room
    is how far the walls of an inward draft come in: rays nearer than that to an edge end in the wall, not at the
    floor."""
    scans = _scans(loops, grid)
    candidates = []
    for loop, scan in scans:
        candidates += [(float(value), p) for value, p in zip(scan[1], scan[0])]
    if not candidates:
        return []
    candidates.sort(key=lambda item: -item[0])
    floor = .3 * candidates[0][0]
    if room > floor and candidates[0][0] > room:
        floor = room + .1 * (candidates[0][0] - room)
    chosen = [candidates[0][1]]
    pool = [p for clearance, p in candidates if clearance >= floor]
    filled = [(loop, scan) for loop, scan in scans if scan[0]]
    if len(filled) > 1:
        step = max(1., len(filled) / MOST_LOOP_POINTS)
        picked = [filled[int(i * step)] for i in range(min(len(filled), MOST_LOOP_POINTS))]
        best = [max(zip(scan[1], scan[0]), key=lambda item: item[0]) for _, scan in picked]
        chosen += [p for clearance, p in best if clearance > room and math.dist(p, chosen[0]) > 1e-6]
        chosen = chosen[:MOST_LOOP_POINTS]
        pool = [p for p in pool if p not in chosen]
    while len(chosen) < count and pool:
        far = max(pool, key=lambda p: min(math.dist(p, q) for q in chosen))
        if min(math.dist(far, q) for q in chosen) < 1e-6:
            break
        chosen.append(far)
        pool.remove(far)
    return chosen


def _point_segment(p, a, b):
    ab = (b[0] - a[0], b[1] - a[1])
    length = ab[0] ** 2 + ab[1] ** 2
    t = 0. if length < 1e-24 else max(0., min(1., ((p[0] - a[0]) * ab[0] + (p[1] - a[1]) * ab[1]) / length))
    return math.dist(p, (a[0] + t * ab[0], a[1] + t * ab[1]))


def offset_polygon(points, delta):
    """The polygon moved delta mm outward (counter-clockwise points; negative moves inward), vertex for vertex:
    each vertex goes to where its two offset edges meet. None when an edge turns over."""
    count = len(points)
    result = []
    for i in range(count):
        p0, p1, p2 = points[i - 1], points[i], points[(i + 1) % count]
        t1 = unit((p1[0] - p0[0], p1[1] - p0[1], 0.))
        t2 = unit((p2[0] - p1[0], p2[1] - p1[1], 0.))
        n1, n2 = (t1[1], -t1[0]), (t2[1], -t2[0])
        denominator = 1 + n1[0] * n2[0] + n1[1] * n2[1]
        if denominator < 1e-6:
            return None
        k = delta / denominator
        result.append((p1[0] + k * (n1[0] + n2[0]), p1[1] + k * (n1[1] + n2[1])))
    for i in range(count):
        old = (points[(i + 1) % count][0] - points[i][0], points[(i + 1) % count][1] - points[i][1])
        new = (result[(i + 1) % count][0] - result[i][0], result[(i + 1) % count][1] - result[i][1])
        if old[0] * new[0] + old[1] * new[1] <= 0:
            return None
    return result


# ---------------------------------------------------------------------------------------------
# Build plan entries
# ---------------------------------------------------------------------------------------------

def outline_frame(g, planned):
    """The plane frame of an outline: a standard plane or a planned plane component."""
    if g.get('plane') in STANDARD_PLANES:
        return dict(STANDARD_PLANES[g['plane']]), {'standard': g['plane']}
    plane = g['seeds'][0]
    return dict(planned[plane]['frame']), {'component': plane}


def outline_segments(g, frame, name):
    """The segments of a resolved outline node in plane coordinates (model points are projected)."""
    coords = g.get('coords', 'plane')
    result = []
    for number, segment in enumerate(g['segments'], start=1):
        def point(p):
            p = [float(v) for v in p]
            if coords == 'plane':
                return (p[0], p[1])
            u, v, w = to_plane(frame, p)
            if abs(w) > ON_PLANE:
                raise _error('OUTLINE_OFF_PLANE', f"outline '{name}', segment {number}: the point "
                             f"({p[0]:g}, {p[1]:g}, {p[2]:g}) is {w:.6g} mm from the plane", component=name,
                             segment=number, at=p, distance_mm=w)
            return (u, v)
        item = {'kind': segment['kind']}
        if segment['kind'] == 'circle':
            item.update(center=point(segment['center']), radius=float(segment['radius']))
        else:
            item['points'] = [point(p) for p in segment['points']]
            if segment['kind'] == 'spline':
                item['closed'] = bool(segment.get('closed'))
        result.append(item)
    return result


def plan_freeform(kind, name, g, planned):
    """The native definition of a freeform component from its resolved geometry; planned holds the
    definitions of the components before it (a plane for an outline, an outline for an extrude)."""
    if kind == 'plane':
        return {'frame': plane_frame(g, name)}
    if kind == 'port':
        return {'frame': port_frame(g, name)}
    if kind == 'cosmetic_thread':
        return {'host': g['seeds'][g['roles']['host']], **{key: g[key] for key in ('radius', 'pitch', 'length', 'depth',
                                                                                   'center', 'axis', 'internal')}}
    if kind == 'outline':
        frame, plane = outline_frame(g, planned)
        segments = outline_segments(g, frame, name)
        loops = outline_loops(segments, name)
        native = []
        for loop in loops:
            items = []
            for segment in loop['segments']:
                item = {'kind': segment['kind'], 'segment': segment['index']}
                if segment['kind'] == 'circle':
                    item.update(center=to_model(frame, *segment['center']), radius=segment['radius'])
                else:
                    item['points'] = [to_model(frame, *p) for p in segment['points']]
                    if segment['kind'] == 'spline':
                        item['closed'] = segment['closed']
                items.append(item)
            native.append(items)
        return {'plane': plane, 'frame': frame, 'loops': native,
                'polygons': [{'points': loop['polygon'], 'depth': loop['depth'], 'area': loop['area']}
                             for loop in loops]}
    if kind == 'curve':
        closed = bool(g.get('closed'))
        points = _curve_points(g['points'], name, kind, closed)
        return {'points': points, 'closed': closed,
                **({'runs': curve_runs(name, points, float(g['bend_radius']))} if g.get('bend_radius') is not None else {})}
    if kind in SWEPT_KINDS:
        from .shape_sweeps import plan
        return plan(kind, name, g, planned)
    if kind == 'surface_curve':
        points = _curve_points(g['points'], name, kind, False)
        jump = float(g['max_jump_mm'])
        if not jump > 0:
            raise _error('INVALID_CURVE', f"surface_curve '{name}': max_jump_mm must be positive (got {jump:g})",
                         component=name, value=jump)
        direction = None
        if g.get('direction') is not None:
            direction = unit(g['direction'], 'INVALID_DIRECTION', f"surface_curve '{name}': the direction is zero",
                             component=name)
        samples, source = surface_samples(points)
        return {'host': g['seeds'][0], 'points': points, 'samples': samples, 'source': source,
                'direction': direction, 'max_jump_mm': jump}
    if kind == 'extrude':
        return plan_extrude(name, g, planned)
    if kind in ('split_region', 'trim_sheet'):
        from .shape_regions import plan_region
        return plan_region(kind, name, g, planned)
    if kind == 'groove':
        from .shape_recipes import plan_groove
        return plan_groove(name, g, planned)
    if kind in SHEET_KINDS:
        from .shape_sheets import plan_sheet
        return plan_sheet(kind, name, g, planned)
    raise _error('UNSUPPORTED_SHAPE', kind)


def curve_runs(name, points, bend_radius):
    """The straight runs and arcs of a curve with bends (shape_pipe.pipe_segments)."""
    from .shape_pipe import pipe_segments
    if not bend_radius > 0:
        raise _error('INVALID_CURVE', f"curve '{name}': bend_radius must be positive (got {bend_radius:g})", component=name,
                     value=bend_radius)
    try:
        return pipe_segments(points, bend_radius)
    except ValueError as exc:
        code, message, details = exc.args
        raise _error(code, f"curve '{name}': {message}", component=name, **details) from None


def _curve_points(points, name, kind, closed):
    """Model points of a curve; neighbouring points (the last and the first of a closed one) must differ."""
    result = [tuple(float(v) for v in p) for p in points]
    ring = result + ([result[0]] if closed else [])
    for index, (a, b) in enumerate(zip(ring, ring[1:]), start=1):
        if math.dist(a, b) < 1e-5:
            raise _error('INVALID_CURVE', f"{kind} '{name}': points {index} and {index % len(result) + 1} coincide"
                         + (' (a closed curve closes itself: do not repeat the first point)'
                            if closed and index == len(result) else ''),
                         component=name, point=index, at=[round(v, 6) for v in a])
    return result


def dense_curve(points, spacing=SURFACE_SPACING_MM):
    """The open spline through points, FINE_ENDS samples per projection step (a step is at most spacing long,
    with at most MAX_POINTS kept samples), and the projection steps per span."""
    spans = len(points) - 1
    limit = max(1, (MAX_POINTS - 2 * FINE_ENDS) // spans)
    longest = max(math.dist(a, b) for a, b in zip(points, points[1:]))
    steps = max(1, min(math.ceil(longest / spacing), limit))
    coarse = spline_samples(points, False, steps)
    # The spline is longer than its chords: a second pass with the spacing actually reached.
    widest = max(math.dist(a, b) for a, b in zip(coarse, coarse[1:]))
    if widest > spacing * 1.05 and steps < limit:
        steps = min(math.ceil(steps * widest / spacing), limit)
    return spline_samples(points, False, steps * FINE_ENDS), steps


def kept_indices(first, last):
    """The dense samples first..last kept for projection: every FINE_ENDS-th one and all of the first and the
    last step, where the spline through the kept samples ends."""
    return sorted(set(range(first, min(first + FINE_ENDS, last) + 1)) | set(range(first, last + 1, FINE_ENDS)) |
                  set(range(max(last - FINE_ENDS, first), last + 1)))


def surface_samples(points, spacing=SURFACE_SPACING_MM):
    """Points along the curve through points, about spacing apart (at most MAX_POINTS), and for each the span
    it lies on (span k runs from point k to point k + 1).

    Projected one by one they keep the spline that joins them on a smooth host. Its natural ends do not: with
    even 2 mm steps a spline through points of a 10 mm circle leaves it by 0.012 mm in the first and last step,
    so those two steps are cut into FINE_ENDS (0.0002 mm)."""
    dense, steps = dense_curve(points, spacing)
    spans = len(points) - 1
    keep = kept_indices(0, len(dense) - 1)
    return [dense[i] for i in keep], [min(i // (steps * FINE_ENDS), spans - 1) + 1 for i in keep]


def check_projection(name, plan, projected):
    """The projected samples of a surface curve; CURVE_OFF_SURFACE when one misses its host or when the offset
    from a sample to its projection jumps by more than max_jump_mm against its neighbour (the projection
    left the face the curve follows)."""
    samples, source, limit = plan['samples'], plan['source'], plan['max_jump_mm']
    misses = [i for i, p in enumerate(projected) if p is None]
    if misses:
        spans = sorted({source[i] for i in misses})
        where = ', '.join(f'{k}-{k + 1}' for k in spans[:6]) + (' and more' if len(spans) > 6 else '')
        raise _error('CURVE_OFF_SURFACE', f"surface_curve '{name}': {len(misses)} of {len(samples)} projected "
                     f"points miss {plan['host']} (between points {where})", component=name, host=plan['host'],
                     spans=spans[:16], misses=len(misses), at=[round(v, 4) for v in samples[misses[0]]])
    offsets = [sub(p, s) for s, p in zip(samples, projected)]
    for i in range(1, len(offsets)):
        jump = norm(sub(offsets[i], offsets[i - 1]))
        if jump > limit:
            k = source[i]
            raise _error('CURVE_OFF_SURFACE', f"surface_curve '{name}': between points {k} and {k + 1} the "
                         f"projection onto {plan['host']} jumps {jump:.4g} mm (max_jump_mm {limit:g}); the curve "
                         'leaves the face it follows', component=name, host=plan['host'], span=k,
                         jump_mm=round(jump, 4), at=[round(v, 4) for v in projected[i]])
    return [tuple(float(v) for v in p) for p in projected]


def mesh_projection(samples, vertices, faces, direction=None):
    """Projections of points onto a closed triangle mesh (a draft solid): the first hit along direction (None
    for a miss) or, without a direction, the closest point."""
    import numpy as np
    import trimesh
    mesh = trimesh.Trimesh(np.asarray(vertices, float), np.asarray(faces, np.int64), process=False)
    points = np.asarray(samples, float)
    if direction is None:
        closest, _, _ = trimesh.proximity.closest_point(mesh, points)
        return [tuple(float(v) for v in p) for p in closest]
    return [None if t is None else tuple(float(v) for v in points[i] + t * np.asarray(direction, float))
            for i, t in enumerate(mesh_hits(mesh, points, direction))]


def mesh_hits(mesh, origins, direction, which='first'):
    """Per ray from origins along direction: the distance to its first hit on a trimesh mesh ('first') or to
    the first face it leaves the solid through ('exit'); None for a miss."""
    import numpy as np
    origins = np.asarray(origins, float)
    direction = np.asarray(direction, float)
    if not len(origins):
        return []
    locations, rays, triangles = mesh.ray.intersects_location(origins, np.tile(direction, (len(origins), 1)),
                                                              multiple_hits=True)
    result = [None] * len(origins)
    normals = mesh.face_normals
    for location, ray, triangle in zip(locations, rays, triangles):
        t = float(np.dot(location - origins[ray], direction))
        if t < -1e-9 or (which == 'exit' and float(np.dot(normals[triangle], direction)) <= 0):
            continue
        if result[ray] is None or t < result[ray]:
            result[ray] = max(t, 0.)
    return result


def plan_extrude(name, g, planned):
    """The native definition of an extrude: its outline, side of the plane, end, draft and scope."""
    seeds, roles = g['seeds'], g['roles']
    profile = seeds[roles['profile']]
    outline = planned[profile]
    frame = outline['frame']
    normal = frame['normal']
    operation = g['operation']
    until = dict(g.get('until') or {'type': 'blind'})
    kind = until['type']
    where = f"extrude '{name}'"
    depth = None if g.get('depth') is None else float(g['depth'])
    if kind in ('blind', 'mid_plane'):
        if depth is None or not depth > 0:
            raise _error('INVALID_EXTRUDE', f'{where}: {kind} needs depth > 0 (got {depth})', component=name,
                         value=depth)
    elif depth is not None:
        raise _error('INVALID_EXTRUDE', f'{where}: depth is for blind and mid_plane; {kind} ends by itself',
                     component=name)
    if kind == 'through_all' and operation != 'cut':
        raise _error('INVALID_EXTRUDE', f"{where}: through_all is for a cut; a boss ends at depth, at the next face "
                     "(up_to_next), at a body or at a face", component=name)
    along = None
    if g.get('along') is not None:
        along = unit(g['along'], 'INVALID_DIRECTION', f'{where}: along is zero', component=name)
        cosine = dot(along, normal)
        if abs(cosine) < SLANT_COS:
            raise _error('INVALID_DIRECTION', f'{where}: along leaves the plane of {profile} at '
                         f'{math.degrees(math.asin(min(1., abs(cosine)))):.3g} degrees; at least '
                         f'{math.degrees(math.asin(SLANT_COS)):.0f} are needed', component=name,
                         normal=rounded(list(normal), 6), direction=rounded(list(along), 6))
        if abs(cosine) > 1 - 1e-12:
            along = None                    # square to the plane: an extrude like any other
    elif g.get('direction') is None:
        cosine = 1.
    else:
        direction = unit(g['direction'], 'INVALID_DIRECTION', f'{where}: the direction is zero', component=name)
        cosine = dot(direction, normal)
        if abs(cosine) < DIRECTION_COS:
            raise _error('INVALID_DIRECTION', f'{where}: the direction lies in the plane of {profile} (cos '
                         f'{cosine:.2g} with its normal); it only picks the side of the plane the extrude runs to',
                         component=name, normal=rounded(list(normal), 6), direction=rounded(list(direction), 6))
    sign = 1 if cosine > 0 else -1
    draft = None
    if g.get('draft') is not None:
        angle, side = float(g['draft'][0]), g['draft'][1]
        if not 0 < angle < 90:
            raise _error('INVALID_DRAFT', f'{where}: the draft angle is between 0 and 90 degrees (got {angle:g})',
                         component=name, value=angle)
        if kind == 'mid_plane':
            raise _error('INVALID_DRAFT', f'{where}: a mid_plane extrude takes no draft here; extrude each side '
                         'from the plane with its own draft', component=name)
        draft = (angle, side)
    end = {'type': kind}
    loops = [{'polygon': p['points'], 'depth': p['depth'], 'area': p['area']} for p in outline['polygons']]
    point, clearance = interior_point(loops)
    interior = to_model(frame, *point)
    # An inward draft: the walls of a depth come in by depth x tan(angle).
    taper = math.tan(math.radians(draft[0])) if draft and draft[1] == 'inward' else 0.
    inside = interior_points(loops, room=(depth or 0.) * taper)
    interiors = [to_model(frame, *p) for p in inside]
    outlines = [edge for loop in loops for edge in zip(loop['polygon'], loop['polygon'][1:] + loop['polygon'][:1])]
    rooms = [round(float(value), 6) for value in _clearances(inside, outlines)] if inside and taper else []
    if 'next' in roles:
        end['next'] = [seeds[i] for i in roles['next']]
    if 'body' in roles:
        end['body'] = seeds[roles['body']]
    if 'face_host' in roles:
        # A face without an origin (model.face(host, direction=...), the recipes) is the one the ray from inside
        # the profile meets: it follows the outline when the outline moves.
        origin = interior if until.get('face_origin') is None else tuple(float(v) for v in until['face_origin'])
        end['face'] = {'host': seeds[roles['face_host']], 'origin': tuple(float(v) for v in origin),
                       'direction': unit(until['face_direction'], 'INVALID_DIRECTION',
                                         f'{where}: the direction of its face is zero', component=name)}
    if kind == 'offset_from_face':
        distance = float(until['distance'])
        if abs(distance) < 1e-6:
            raise _error('INVALID_EXTRUDE', f"{where}: offset_from_face needs a distance (it stops that far before "
                         "the face, a negative one runs past it); for 0 use ('up_to_face', face)", component=name)
        end.update(distance=distance, translate=bool(until.get('translate', True)))
    return {'profile': profile, 'operation': operation, 'end': end, 'depth': depth, 'draft': draft,
            'scope': [seeds[i] for i in roles.get('scope', [])], 'normal': normal,
            'direction': along or scale(normal, sign), 'sign': sign, 'interior': interior,
            **({'slant': along} if along else {}),
            'interior_clearance_mm': clearance, 'interiors': interiors, 'interior_rooms': rooms,
            'outer_loops': sum(1 for p in outline['polygons'] if not p['depth'] % 2),
            'levels': 1 + max(p['depth'] for p in outline['polygons']),
            **({'expected_bodies': int(g['expected_bodies'])} if g.get('expected_bodies') else {})}


def freeform_key(kind, freeform):
    """The numbers a freeform component is built from, for its topology key: when they change, it is rebuilt."""
    if kind in SHEET_KINDS:
        from .shape_sheets import sheet_key
        return sheet_key(kind, freeform)
    if kind in SWEPT_KINDS:
        from .shape_sweeps import key
        return key(freeform)
    if kind == 'outline':
        return rounded({'plane': freeform['plane'], 'frame': freeform['frame'], 'loops': freeform['loops']})
    if kind == 'surface_curve':
        return rounded({key: freeform.get(key) for key in ('host', 'points', 'direction', 'max_jump_mm',
                                                           'host_state')})
    if kind == 'extrude':
        # The points of the end check are no definition of the feature (interiors came with 6.46.0rc58: kept in the
        # key, they failed every definition edit of a part built before it, TOPOLOGY_CHANGE_REQUIRED).
        return rounded({key: value for key, value in freeform.items()
                        if key not in ('interior', 'interior_clearance_mm', 'interiors', 'interior_rooms', 'levels')})
    return rounded(freeform)


# ---------------------------------------------------------------------------------------------
# Draft of an extrude
# ---------------------------------------------------------------------------------------------

def extrude_contours(outline):
    """Plane-coordinate contours of an outline: outer loops counter-clockwise, holes clockwise, so that moving
    every contour outward by the same amount grows the region (offset_polygon)."""
    result = []
    for polygon in outline['polygons']:
        points = list(polygon['points'])
        hole = polygon['depth'] % 2 == 1
        if (polygon_area(points) > 0) == hole:
            points.reverse()
        result.append({'points': points, 'hole': hole, 'depth': polygon['depth']})
    return result


def draft_rate(plan):
    """mm the region grows per mm along the extrude: tan(angle) outward, negative inward, 0 without a draft."""
    if not plan.get('draft'):
        return 0.
    angle, side = plan['draft']
    return math.tan(math.radians(angle)) * (1. if side == 'outward' else -1.)


def ahead(plan):
    """The unit normal of the outline plane on the side an extrude runs to (its direction, unless it runs aslant)."""
    return scale(plan['normal'], plan['sign']) if 'normal' in plan else plan['direction']


def contour_ring(outline, plan, contour, w):
    """Model points of a contour at w mm along the extrude direction, drafted; None when the draft turns an
    edge over."""
    rate = draft_rate(plan)
    ring = contour['points'] if not rate else offset_polygon(contour['points'], rate * w)
    if ring is None:
        return None
    frame, sign = outline['frame'], plan['sign']
    if plan.get('slant'):
        return [add(to_model(frame, u, v), scale(plan['slant'], w)) for u, v in ring]
    return [to_model(frame, u, v, sign * w) for u, v in ring]


MAX_INSET_STEPS = 60


def _corner_rates(points):
    """(where every corner goes, how much every edge i -> i + 1 grows) per mm the polygon moves outward."""
    count, moves = len(points), []
    for i in range(count):
        p0, p1, p2 = points[i - 1], points[i], points[(i + 1) % count]
        t1 = unit((p1[0] - p0[0], p1[1] - p0[1], 0.))
        t2 = unit((p2[0] - p1[0], p2[1] - p1[1], 0.))
        n1, n2 = (t1[1], -t1[0]), (t2[1], -t2[0])
        denominator = 1 + n1[0] * n2[0] + n1[1] * n2[1]
        if denominator < 1e-6:
            return None, None
        moves.append(((n1[0] + n2[0]) / denominator, (n1[1] + n2[1]) / denominator))
    growth = []
    for i in range(count):
        a, b = points[i], points[(i + 1) % count]
        size = math.dist(a, b)
        run = ((b[0] - a[0]) / size, (b[1] - a[1]) / size)
        c, d = moves[i], moves[(i + 1) % count]
        growth.append((d[0] - c[0]) * run[0] + (d[1] - c[1]) * run[1])
    return moves, growth


def inset_steps(points, rate, start, stop):
    """[(w0, ring, w1, ring)] of a contour of a drafted extrude between two stations (mm along the extrude, the
    polygon as given at 0), the same corners at both ends of a step. An edge the
    draft closes up leaves the polygon at its station; the steps end where the polygon closes up altogether. None when
    a corner runs into another side: the region falls apart there."""
    from shapely.geometry import Polygon
    first = offset_polygon(points, rate * start) if start else list(points)
    if first is None:
        return None
    result, ring, at = [], [tuple(p) for p in first], start
    while at < stop - 1e-9 and len(ring) >= 3:
        if len(result) >= MAX_INSET_STEPS:
            return None
        moves, growth = _corner_rates(ring)
        if moves is None:
            return None
        lengths = [math.dist(ring[i], ring[(i + 1) % len(ring)]) for i in range(len(ring))]
        closing = [(-length / (grows * rate), i) for i, (length, grows) in enumerate(zip(lengths, growth))
                   if grows * rate < -1e-12]
        step = min([stop - at] + [value for value, _ in closing])
        there = [(p[0] + m[0] * rate * step, p[1] + m[1] * rate * step) for p, m in zip(ring, moves)]
        if step > 1e-9:
            middle = Polygon([(p[0] + m[0] * rate * step * .999, p[1] + m[1] * rate * step * .999)
                              for p, m in zip(ring, moves)])
            if not middle.is_valid:
                return None
            result.append((at, ring, at + step, there))
        at += step
        gone = {i for value, i in closing if value <= step + 1e-7}
        ring = [p for i, p in enumerate(there) if i not in gone]
        # Edges in one line after a corner left: one edge.
        kept = [p for i, p in enumerate(ring) if len(ring) > 2 and abs(
            (p[0] - ring[i - 1][0]) * (ring[(i + 1) % len(ring)][1] - p[1]) -
            (p[1] - ring[i - 1][1]) * (ring[(i + 1) % len(ring)][0] - p[0])) > 1e-12]
        ring = kept
        if len(ring) < 3 or abs(polygon_area(ring)) < 1e-9:
            break
    return result


def contour_steps(outline, plan, contour, start, stop):
    """The steps of a contour in model points: [[ring, ring]], or None."""
    steps = inset_steps(contour['points'], draft_rate(plan), start, stop)
    if not steps:
        return None
    frame, sign = outline['frame'], plan['sign']
    return [[[to_model(frame, u, v, sign * w) for u, v in ring] for w, ring in ((w0, a), (w1, b))]
            for w0, a, w1, b in steps]


def extrude_reach(plan, outline, boxes):
    """mm along the extrude direction from the outline plane to the farthest corner of the boxes."""
    origin, direction = outline['frame']['origin'], ahead(plan)
    if plan.get('slant'):
        direction = scale(direction, 1 / dot(direction, plan['slant']))
    reach = 0.
    for low, high in boxes:
        for corner in ((x, y, z) for x in (low[0], high[0]) for y in (low[1], high[1]) for z in (low[2], high[2])):
            reach = max(reach, dot(sub(corner, origin), direction))
    return reach


def profile_samples(outline, limit=200):
    """Points of the profile on its plane (model mm): outline vertices, at most limit of them."""
    frame = outline['frame']
    points = [p for polygon in outline['polygons'] for p in polygon['points']]
    step = max(1, len(points) // limit)
    return [to_model(frame, u, v) for u, v in points[::step]]


# ---------------------------------------------------------------------------------------------
# What covers an outline (SolidWorks refuses some end conditions without it)
# ---------------------------------------------------------------------------------------------

COVERAGE_INSET_MM = 0.02      # outline points move this far inside before their rays look for what covers it


def in_path(plan, outline, box, margin=1e-3):
    """Whether a box ((min x, y, z), (max x, y, z)) may meet the outline swept ahead along the extrude.

    Bodies off the path are left out before any mesh is built or united: an up_to_next extrude late in a large
    program has every earlier body as an input."""
    frame, direction = outline['frame'], plan['direction']
    origin, x_axis, y_axis = frame['origin'], frame['x_axis'], frame['y_axis']
    corners = [(x, y, z) for x in (box[0][0], box[1][0]) for y in (box[0][1], box[1][1])
               for z in (box[0][2], box[1][2])]
    ahead = [dot(sub(corner, origin), direction) for corner in corners]
    if max(ahead) < -margin:
        return False
    grow = max(0., draft_rate(plan)) * max(ahead) + margin
    points = [p for polygon in outline['polygons'] for p in polygon['points']]
    for axis, index in ((x_axis, 0), (y_axis, 1)):
        values = [dot(sub(corner, origin), axis) for corner in corners]
        low, high = min(p[index] for p in points) - grow, max(p[index] for p in points) + grow
        if max(values) < low or min(values) > high:
            return False
    return True


def coverage_samples(outline, plan):
    """Points of the profile a little inside its edges and just ahead of its plane: an outline flush with the edge
    of a body still counts as covered, and the body the outline lies on does not."""
    interior = plan['interior']
    ahead = scale(plan['direction'], 1e-3)
    result = []
    for point in profile_samples(outline) + [interior]:
        inward = sub(interior, point)
        length = norm(inward)
        if length > 1e-9:
            point = add(point, scale(inward, min(COVERAGE_INSET_MM, .1 * length) / length))
        result.append(add(point, ahead))
    return result


def end_coverage(plan, outline, meshes):
    """Which bodies (name -> trimesh mesh of the draft solid) cover the outline along the extrude.

    Returns {'rays', 'covering': names every ray meets, 'missing': {name: rays that miss it}, 'first': the body
    each ray meets first (None: nothing), 'interior': {name: distance along the ray from inside the profile}}."""
    samples = coverage_samples(outline, plan)
    hits = {key: mesh_hits(mesh, samples, plan['direction']) for key, mesh in meshes.items()}
    first = []
    for index in range(len(samples)):
        found = [(hits[key][index], key) for key in meshes if hits[key][index] is not None]
        first.append(min(found)[1] if found else None)
    return {'rays': len(samples), 'covering': [key for key in meshes if all(t is not None for t in hits[key])],
            'missing': {key: sum(t is None for t in hits[key]) for key in meshes}, 'first': first,
            'interior': {key: hits[key][-1] for key in meshes}}


def coverage_warning(name, plan, coverage, line=None):
    """EXTRUDE_END_UNCOVERED when SolidWorks will make nothing of an extrude (measured on SW2026 SP2.1, 6.38):

    - a boss up to a body that covers only part of the outline;
    - a boss up to next with no single body ahead covering the whole outline (it ends at the first body that
      does, following its faces);
    - a cut up to next whose first body covering the whole outline is outside its scope (the cut goes through
      that body and cuts the bodies in scope on the way).
    Returns None when nothing speaks against the build."""
    end = plan['end']
    face = "('up_to_face', model.face(...)), whose face is extended past its edges"
    base = {'code': 'EXTRUDE_END_UNCOVERED', 'component': name, 'end': end['type'], 'rays': coverage['rays'],
            **({'line': line} if line else {})}
    if end['type'] == 'up_to_body':
        body = end['body']
        if not coverage['missing'][body]:
            return None
        return {**base, 'target_component': body, 'rays_missing': coverage['missing'][body],
                'action': f'{body} covers only part of the outline: SolidWorks makes no boss up to it; move the '
                          f'outline under the body, end it at a depth or with {face}'}
    if plan['operation'] != 'cut':
        if coverage['covering']:
            return None
        return {**base, 'first_bodies': sorted({key for key in coverage['first'] if key}),
                'rays_missing': sum(key is None for key in coverage['first']),
                'action': 'no single body ahead covers the whole outline: SolidWorks makes no boss up to next; end '
                          f"it at a depth, with ('up_to_body', component) under the whole outline or with {face}"}
    covering = [key for key in coverage['covering'] if coverage['interior'][key] is not None]
    if not covering:
        return None
    nearest = min(covering, key=lambda key: coverage['interior'][key])
    if nearest in plan['scope']:
        return None
    return {**base, 'target_component': nearest, 'scope': list(plan['scope']),
            'action': f'a cut up to next goes through the first body ahead that covers the whole outline, {nearest}, '
                      'which is not in scope: SolidWorks makes nothing; add it to scope or end the cut at a depth, '
                      'through_all or a face'}


def freeform_hosts(kind, freeform):
    """Components whose live bodies the native build reads (they are rebuilt first when consumed)."""
    if kind in SHEET_KINDS:
        from .shape_sheets import sheet_hosts
        return sheet_hosts(kind, freeform)
    if kind in ('surface_curve', 'split_region', 'groove', 'cosmetic_thread'):
        return [freeform['host']]
    if kind == 'scale':
        return [freeform['source']]
    if kind != 'extrude':
        return []
    hosts = list(freeform['scope'])
    end = freeform['end']
    hosts += end.get('next') or []
    if end.get('body'):
        hosts.append(end['body'])
    if end.get('face'):
        hosts.append(end['face']['host'])
    return list(dict.fromkeys(hosts))


def next_tail(specs, changed):
    """Components after the first changed up_to_next extrude, in program order.

    up_to_next stops at whatever body comes next in the feature tree. A rebuilt component goes to the end of the
    tree, so when such an extrude is rebuilt, everything after it in the program is rebuilt after it again: the
    tree keeps the program order and the extrude meets the same bodies as in a fresh build."""
    order = [spec['id'] for spec in specs]
    for index, spec in enumerate(specs):
        end = (spec.get('freeform') or {}).get('end') or {}
        if spec['id'] in changed and spec['kind'] == 'extrude' and end.get('type') == 'up_to_next':
            return set(order[index + 1:])
    return set()


def freeform_reads(kind, freeform):
    """Hosts whose shape a component is fixed to when it is built: the host of a surface curve, the end body
    and the host of the end face of an extrude (not its scope: a cut follows its scope natively); a split region
    selects the faces of its host; a groove follows the line projected onto its host."""
    if kind in ('surface_curve', 'split_region', 'groove', 'cosmetic_thread'):
        return [freeform['host']]
    if kind != 'extrude':
        return []
    end = freeform['end']
    return [key for key in (end.get('body'), (end.get('face') or {}).get('host')) if key]


def freeform_consumes(kind, freeform):
    if kind in SHEET_KINDS:
        from .shape_sheets import sheet_consumes
        return sheet_consumes(kind, freeform)
    if kind == 'split_region':
        return [freeform['outline']]
    if kind == 'groove':
        return [freeform['host']]
    if kind in SWEPT_KINDS:
        from .shape_sweeps import consumes
        return consumes(kind, freeform)
    if kind != 'extrude':
        return []
    return [freeform['profile']] + (list(freeform['scope']) if freeform['operation'] in ('cut', 'join') else [])
