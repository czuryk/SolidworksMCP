"""Surfaces in shape programs: boundary, loft and planar surfaces, offsets, knits, thickened
sheets and cuts with a surface. Pure and COM-free: plans with their checks, and the draft meshes; mm.

Measured on SW2026 SP2.1 (6.39, outputs/mcp638/probe_s5*.py):
- a boundary surface (InsertNetBlend2) and a loft surface (InsertLoftRefSurface2) through three closed 3D splines
  are the same surface to 0.0001 mm, and between the curves they follow a natural cubic through the matching
  points of the curves: 7.3733 mm at the middle of a span where the natural cubic gives 7.375;
- a closed 3D spline (the first point repeated) is closed and periodic;
- a boundary surface whose dir2 curves miss the ends of the dir1 curves is refused (no feature);
- SetNetBlendCurveData (tangency) changed nothing in four variants: tangency is not offered;
- a planar surface on the open edge loop of a sheet closes it exactly; knit makes a solid only when
  ISurfaceKnitFeatureData.UseTryToFormSolid is set through ModifyDefinition (the call argument alone does not);
- thicken side 0 grows along the face normal of the sheet, 1 against it, 2 both ways; an offset with reverse=False
  moves along the normal; a surface cut (IFeatureManager.InsertCutSurface, feature scope) with flip=False keeps the
  side the normal of the cutting sheet points to; the cutting sheet stays a surface body.
"""

from __future__ import annotations

import math

import numpy as np

from .shape_freeform import _error, extrude_contours, norm, rounded, spline_samples, to_model

SHEET_OUTPUT_KINDS = frozenset({'boundary_surface', 'loft_surface', 'planar_surface', 'offset_surface', 'trim_sheet'})
ON_CURVE_MM = 0.005          # dir2 and guide curves meet the dir1 curves and profiles within this
DENSE_SPACING_MM = 0.1       # curves are sampled this densely for the checks
ALONG = 64                   # draft samples along a curve
ACROSS_STEPS = 12            # draft steps between neighbouring curves
KNIT_TOLERANCE_MM = 0.05
KNIT_GAP_MM = 0.1
JUNCTION_MM = 0.01           # a corner within this of another sheet's edge is on it


def sheet_output(kind, geometry):
    """'sheet' or 'solid': what a surface component makes."""
    if kind in SHEET_OUTPUT_KINDS:
        return 'sheet'
    if kind == 'knit':
        return 'solid' if (geometry or {}).get('solid', True) else 'sheet'
    return 'solid'


# ---------------------------------------------------------------------------------------------
# Curves as polylines
# ---------------------------------------------------------------------------------------------

def curve_polyline(plan, dense=False):
    """(points (k, 3), closed) of a curve, surface curve or one-loop outline plan; dense: about DENSE_SPACING_MM
    apart (for the checks), else about 24 per span."""
    if 'loops' in plan:
        if len(plan['polygons']) != 1:
            return None, None
        frame = plan['frame']
        return np.asarray([to_model(frame, u, v) for u, v in plan['polygons'][0]['points']], float), True
    if 'samples' in plan:                       # a surface curve: the curve before its projection
        return np.asarray(plan['samples'], float), False
    points, closed = plan['points'], bool(plan['closed'])
    spans = len(points) if closed else len(points) - 1
    longest = max(math.dist(a, b) for a, b in zip(points, points[1:] + (points[:1] if closed else [])))
    steps = min(2000, max(4, math.ceil(longest * 1.3 / DENSE_SPACING_MM))) if dense else 24
    if spans * steps > 200000:
        steps = max(4, 200000 // spans)
    return np.asarray(spline_samples(points, closed, steps), float), closed


def resample(points, count, closed):
    """count points along a polyline, evenly by arc length, from its first point."""
    ring = np.vstack([points, points[:1]]) if closed else np.asarray(points, float)
    lengths = np.linalg.norm(np.diff(ring, axis=0), axis=1)
    s = np.concatenate([[0.], np.cumsum(lengths)])
    t = np.linspace(0., s[-1], count + 1)[:-1] if closed else np.linspace(0., s[-1], count)
    return np.column_stack([np.interp(t, s, ring[:, k]) for k in range(3)])


def point_polyline_distance(point, polyline):
    """Distance from a point to a polyline (k, 3)."""
    a, b = polyline[:-1], polyline[1:]
    ab = b - a
    length = np.einsum('ij,ij->i', ab, ab)
    t = np.clip(np.einsum('ij,ij->i', point - a, ab) / np.where(length > 0, length, 1.), 0., 1.)
    closest = a + ab * t[:, None]
    return float(np.min(np.linalg.norm(closest - point, axis=1)))


def polyline_gap(first, second):
    """Smallest distance between two polylines (the places where they cross give about 0)."""
    from scipy.spatial import cKDTree
    tree = cKDTree(second)
    distance, index = tree.query(first)
    best = float('inf')
    for i in np.argsort(distance)[:8]:
        lo, hi = max(int(index[i]) - 2, 0), min(int(index[i]) + 3, len(second))
        for k in range(max(i - 2, 0), min(i + 2, len(first) - 1)):
            best = min(best, segment_distance(first[k], first[k + 1], second[lo:hi]))
    return best


def segment_distance(p, q, polyline):
    """Smallest distance between the segment p-q and the segments of a short polyline."""
    best = float('inf')
    for a, b in zip(polyline[:-1], polyline[1:]):
        best = min(best, _segments(p, q, a, b))
    return best


def _segments(p1, q1, p2, q2):
    d1, d2, r = q1 - p1, q2 - p2, p1 - p2
    a, e, f = float(d1 @ d1), float(d2 @ d2), float(d2 @ r)
    if a < 1e-18 and e < 1e-18:
        return float(np.linalg.norm(r))
    if a < 1e-18:
        s, t = 0., min(max(f / e, 0.), 1.)
    else:
        c = float(d1 @ r)
        if e < 1e-18:
            s, t = min(max(-c / a, 0.), 1.), 0.
        else:
            b = float(d1 @ d2)
            denom = a * e - b * b
            s = min(max((b * f - c * e) / denom, 0.), 1.) if denom > 1e-18 else 0.
            t = (b * s + f) / e
            if t < 0.:
                s, t = min(max(-c / a, 0.), 1.), 0.
            elif t > 1.:
                s, t = min(max((b - c) / a, 0.), 1.), 1.
    return float(np.linalg.norm(p1 + d1 * s - (p2 + d2 * t)))


def newell_normal(points):
    p = np.asarray(points, float)
    q = np.roll(p, -1, axis=0)
    return np.array([np.sum((p[:, 1] - q[:, 1]) * (p[:, 2] + q[:, 2])),
                     np.sum((p[:, 2] - q[:, 2]) * (p[:, 0] + q[:, 0])),
                     np.sum((p[:, 0] - q[:, 0]) * (p[:, 1] + q[:, 1]))])


# ---------------------------------------------------------------------------------------------
# Plans
# ---------------------------------------------------------------------------------------------

def _curves(name, g, role, planned, what):
    keys = [g['seeds'][i] for i in g['roles'][role]]
    result = []
    for number, key in enumerate(keys, start=1):
        points, closed = curve_polyline(planned[key], dense=True)
        if points is None:
            raise _error('INVALID_SURFACE', f"{what} '{name}': {role} {number}, {key}, is an outline with "
                         f"{len(planned[key]['polygons'])} loops; a surface takes an outline of one loop",
                         component=name, curve=key)
        result.append({'key': key, 'points': points, 'closed': closed})
    return keys, result


def _check_directions(name, curves, role, what):
    """Neighbouring curves run the same way: a reversed one twists the surface."""
    for k, (a, b) in enumerate(zip(curves, curves[1:]), start=2):
        if a['closed']:
            if np.dot(newell_normal(a['points']), newell_normal(b['points'])) < 0:
                raise _error('SURFACE_CURVE_REVERSED', f"{what} '{name}': {role} curve {k}, {b['key']}, runs round the "
                             f"other way than {a['key']}: give its points in the same turning sense",
                             component=name, curve=b['key'], index=k)
            continue
        pa, pb = a['points'], b['points']
        same = np.linalg.norm(pa[0] - pb[0]) + np.linalg.norm(pa[-1] - pb[-1])
        crossed = np.linalg.norm(pa[0] - pb[-1]) + np.linalg.norm(pa[-1] - pb[0])
        if crossed < same:
            raise _error('SURFACE_CURVE_REVERSED', f"{what} '{name}': {role} curve {k}, {b['key']}, runs the other way "
                         f"than {a['key']} (its start lies at the end of {a['key']}): reverse its points",
                         component=name, curve=b['key'], index=k)


def _crossings(name, rows, cross_curves, cross_role, what, ends_code, apart_code):
    """Where each cross curve (dir2 or guide) meets the row curves: 'start', 'end' or 'middle'."""
    result = []
    for j, curve in enumerate(cross_curves, start=1):
        polyline = curve['points']
        starts = [point_polyline_distance(row['points'][0], polyline) for row in rows]
        ends = [point_polyline_distance(row['points'][-1], polyline) for row in rows]
        if not rows[0]['closed'] and max(starts) <= ON_CURVE_MM:
            result.append('start')
            continue
        if not rows[0]['closed'] and max(ends) <= ON_CURVE_MM:
            result.append('end')
            continue
        if j in (1, len(cross_curves)) and ends_code and not rows[0]['closed']:
            side, gaps = ('start', starts) if min(starts) <= min(ends) else ('end', ends)
            worst = int(np.argmax(gaps))
            raise _error(ends_code, f"{what} '{name}': the {side} of {rows[worst]['key']} is {gaps[worst]:.4g} mm from "
                         f"{cross_role} curve {j}, {curve['key']} (at most {ON_CURVE_MM} mm): the {cross_role} curves "
                         f"run through the ends of the curves they join", component=name, curve=rows[worst]['key'],
                         cross_curve=curve['key'], end=side, gap_mm=round(gaps[worst], 6),
                         at=[round(float(v), 4) for v in rows[worst]['points'][0 if side == 'start' else -1]])
        gaps = [polyline_gap(row['points'], polyline) for row in rows]
        worst = int(np.argmax(gaps))
        if gaps[worst] > ON_CURVE_MM:
            raise _error(apart_code, f"{what} '{name}': {cross_role} curve {j}, {curve['key']}, passes "
                         f"{gaps[worst]:.4g} mm from {rows[worst]['key']} (at most {ON_CURVE_MM} mm): it must cross "
                         'every curve it runs across', component=name, curve=rows[worst]['key'],
                         cross_curve=curve['key'], gap_mm=round(gaps[worst], 6))
        result.append('middle')
    return result


def plan_through_curves(kind, name, g, planned):
    """boundary_surface (dir1, dir2) and loft_surface (profiles, guides)."""
    loft = kind == 'loft_surface'
    what = 'loft_surface' if loft else 'boundary_surface'
    row_role, cross_role = ('profiles', 'guides') if loft else ('dir1', 'dir2')
    row_keys, rows = _curves(name, g, row_role, planned, what)
    cross_keys, crosses = _curves(name, g, cross_role, planned, what)
    if len(rows) < 2:
        raise _error('INVALID_SURFACE', f"{what} '{name}' needs at least two {row_role} curves", component=name)
    closed = {row['closed'] for row in rows}
    if len(closed) > 1:
        raise _error('INVALID_SURFACE', f"{what} '{name}': the {row_role} curves are all closed or all open",
                     component=name)
    closed = closed.pop()
    if closed and crosses and not loft:
        raise _error('INVALID_SURFACE', f"boundary_surface '{name}': dir2 curves join open dir1 curves; for closed "
                     'ones use dir1 alone or loft_surface with guides', component=name)
    for row in rows:
        if len(row['points']) < 2 or float(np.max(np.ptp(row['points'], axis=0))) < 1e-6:
            raise _error('INVALID_SURFACE', f"{what} '{name}': {row['key']} has no length", component=name,
                         curve=row['key'])
    _check_directions(name, rows, row_role, what)
    places = _crossings(name, rows, crosses, cross_role, what,
                        None if loft else 'BOUNDARY_ENDS_OFF_CURVE',
                        'LOFT_GUIDE_APART' if loft else 'BOUNDARY_CURVES_APART')
    return {row_role: row_keys, cross_role: cross_keys, 'closed': closed, 'crossings': places}


def plan_sheet(kind, name, g, planned):
    """The native definition of a surface component from its resolved geometry."""
    seeds, roles = g['seeds'], g.get('roles') or {}
    if kind in ('boundary_surface', 'loft_surface'):
        return plan_through_curves(kind, name, g, planned)
    if kind == 'planar_surface':
        if 'outline' in roles:
            return {'outline': seeds[roles['outline']]}
        return {'sheet': seeds[roles['sheet']], 'at': tuple(float(v) for v in g['at'])}
    if kind == 'offset_surface':
        distance = float(g['distance'])
        if distance < 0:
            raise _error('INVALID_SURFACE', f"offset_surface '{name}': the distance is not negative; toward picks the "
                         'side', component=name, value=distance)
        if distance > 0 and g.get('toward') is None:
            raise _error('INVALID_SURFACE', f"offset_surface '{name}': toward=(x, y, z), a point on the side the "
                         'offset goes to, is needed for a distance above 0', component=name)
        return {'source': seeds[roles['source']], 'distance': distance,
                'toward': None if g.get('toward') is None else tuple(float(v) for v in g['toward'])}
    if kind == 'knit':
        tolerance = float(g.get('tolerance_mm', KNIT_TOLERANCE_MM))
        if not 0 < tolerance <= 1:
            raise _error('INVALID_SURFACE', f"knit '{name}': tolerance_mm is above 0 and at most 1", component=name)
        return {'sheets': list(seeds), 'solid': bool(g.get('solid', True)), 'tolerance_mm': tolerance}
    if kind == 'thicken':
        thickness = float(g['thickness'])
        if not thickness > 0:
            raise _error('INVALID_SURFACE', f"thicken '{name}': the thickness must be positive", component=name,
                         value=thickness)
        both = bool(g.get('both'))
        if both == (g.get('toward') is not None):
            raise _error('INVALID_SURFACE', f"thicken '{name}' takes toward=(x, y, z), a point on the side the "
                         'material grows to, or both=True', component=name)
        return {'sheet': seeds[roles['sheet']], 'thickness': thickness, 'both': both,
                'toward': None if both else tuple(float(v) for v in g['toward'])}
    if kind == 'cut_with_surface':
        return {'target': seeds[roles['target']], 'sheet': seeds[roles['sheet']],
                'keep': tuple(float(v) for v in g['keep'])}
    raise _error('UNSUPPORTED_SHAPE', kind)


def sheet_consumes(kind, plan):
    if kind == 'trim_sheet':
        return [plan['sheet'], plan['outline']]
    if kind == 'planar_surface':
        return [plan['outline']] if 'outline' in plan else []
    if kind == 'knit':
        return list(plan['sheets'])
    if kind == 'thicken':
        return [plan['sheet']]
    if kind == 'cut_with_surface':
        return [plan['target']]
    return []


def sheet_hosts(kind, plan):
    """Components whose live bodies the native build reads."""
    if kind == 'trim_sheet':
        return [plan['sheet']]
    if kind == 'planar_surface':
        return [plan['sheet']] if 'sheet' in plan else []
    if kind == 'offset_surface':
        return [plan['source']]
    if kind == 'knit':
        return list(plan['sheets'])
    if kind == 'thicken':
        return [plan['sheet']]
    if kind == 'cut_with_surface':
        return [plan['target'], plan['sheet']]
    return []


def sheet_key(kind, plan):
    if kind in ('boundary_surface', 'loft_surface'):
        return rounded({key: value for key, value in plan.items() if key != 'crossings'})
    return rounded(plan)


# ---------------------------------------------------------------------------------------------
# Draft meshes
# ---------------------------------------------------------------------------------------------

def grid_mesh(grid, closed_along):
    """Vertices and triangles of a (rows, columns, 3) grid; closed_along joins the last column to the first."""
    rows, columns = grid.shape[:2]
    vertices = grid.reshape(-1, 3)
    faces = []
    last = columns if closed_along else columns - 1
    for a in range(rows - 1):
        for j in range(last):
            k = (j + 1) % columns
            p, q, r, s = a * columns + j, a * columns + k, (a + 1) * columns + k, (a + 1) * columns + j
            faces += [(p, q, r), (p, r, s)]
    return vertices, np.asarray(faces, np.int64)


def _edge_rows(curve, rows_count, steps):
    """A cross curve (its 'points') resampled with steps samples by arc length between the places nearest to its
    anchors (the ends of the row curves it joins, in row order)."""
    points = np.asarray(curve['points'], float)
    a, b = points[:-1], points[1:]
    ab = b - a
    lengths = np.linalg.norm(ab, axis=1)
    s = np.concatenate([[0.], np.cumsum(lengths)])
    stations = []
    for anchor in curve['anchors']:
        t = np.clip(np.einsum('ij,ij->i', anchor - a, ab) / np.where(lengths > 0, lengths ** 2, 1.), 0., 1.)
        k = int(np.argmin(np.linalg.norm(a + ab * t[:, None] - anchor, axis=1)))
        stations.append(s[k] + t[k] * lengths[k])
    samples = np.concatenate([np.linspace(t0, t1, steps + 1)[:-1] for t0, t1 in zip(stations, stations[1:])] +
                             [[stations[-1]]])
    return np.column_stack([np.interp(samples, s, points[:, k]) for k in range(3)])


def skin_mesh(plan, planned, kind):
    """(vertices, faces, estimated) of a boundary or loft surface: every row curve resampled by arc length from its
    start, a natural cubic through the matching points across them; dir2 curves or guides that run through the
    starts or the ends of the row curves pull the side edges onto themselves (a Coons blend)."""
    loft = kind == 'loft_surface'
    row_keys = plan['profiles' if loft else 'dir1']
    cross_keys = plan['guides' if loft else 'dir2']
    closed = plan['closed']
    rows = []
    for key in row_keys:
        points, is_closed = curve_polyline(planned[key])
        rows.append(resample(points, ALONG, closed))
    columns = []
    for j in range(ALONG):
        # Neighbouring curves that meet (a patch narrowing to a point) leave a span of no length there.
        column = [tuple(p) for p in (row[j] for row in rows)]
        columns.append(np.asarray(spline_samples(column, False, ACROSS_STEPS, min_chord=1e-9), float))
    grid = np.stack(columns, axis=1)
    # A cross curve between the ends is followed natively, not by this draft.
    estimated = 'middle' in plan['crossings']
    if cross_keys and not closed:
        along = np.linspace(0., 1., ALONG)
        for key, place in zip(cross_keys, plan['crossings']):
            if place == 'middle':
                continue
            points, _ = curve_polyline(planned[key])
            column = 0 if place == 'start' else ALONG - 1
            anchors = grid[::ACROSS_STEPS, column]
            edge = _edge_rows({'points': points, 'anchors': anchors}, len(rows), ACROSS_STEPS)
            error = edge - grid[:, column]
            weight = (1. - along) if place == 'start' else along
            grid = grid + error[:, None, :] * weight[None, :, None]
    elif cross_keys:
        estimated = True
    vertices, faces = grid_mesh(grid, closed)
    return vertices, faces, bool(estimated)


def boundary_loops(vertices, faces):
    """Vertex index loops of the open edges of a mesh."""
    edges = np.sort(np.concatenate([faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [2, 0]]]), axis=1)
    unique, counts = np.unique(edges, axis=0, return_counts=True)
    open_edges = unique[counts == 1]
    neighbours = {}
    for a, b in open_edges:
        neighbours.setdefault(int(a), []).append(int(b))
        neighbours.setdefault(int(b), []).append(int(a))
    loops, seen = [], set()
    for start in neighbours:
        if start in seen:
            continue
        loop, previous, current = [start], None, start
        seen.add(start)
        while True:
            options = [v for v in neighbours[current] if v != previous]
            if not options:
                break
            following = options[0]
            if following == start:
                break
            if following in seen:
                break
            loop.append(following)
            seen.add(following)
            previous, current = current, following
        loops.append(loop)
    return loops


def cap_mesh(points, name='planar_surface'):
    """A planar loop of points triangulated in its own plane; the cap keeps the points as they are."""
    from manifold3d import triangulate
    pts = np.asarray(points, float)
    center = pts.mean(axis=0)
    _, _, vectors = np.linalg.svd(pts - center)
    normal = vectors[2]
    deviation = float(np.max(np.abs((pts - center) @ normal)))
    if deviation > 0.05:
        raise _error('PLANAR_SURFACE_NOT_PLANAR', f"planar_surface '{name}': the loop is not planar (its points lie "
                     f'up to {deviation:.3g} mm off their plane)', component=name, deviation_mm=round(deviation, 4))
    flat = np.column_stack([(pts - center) @ vectors[0], (pts - center) @ vectors[1]])
    area = np.sum(flat[:, 0] * np.roll(flat[:, 1], -1) - np.roll(flat[:, 0], -1) * flat[:, 1])
    order = np.arange(len(pts)) if area > 0 else np.arange(len(pts))[::-1]
    triangles = np.asarray(triangulate([flat[order]]), np.int64).reshape(-1, 3)
    return pts, order[triangles]


def outline_sheet(plan):
    """Triangles of a planar outline in model coordinates (holes left open)."""
    from manifold3d import triangulate
    contours = extrude_contours(plan)
    flat = [np.asarray(c['points'], float) for c in contours]
    triangles = np.asarray(triangulate(flat), np.int64).reshape(-1, 3)
    points = np.vstack(flat)
    frame = plan['frame']
    vertices = np.asarray([to_model(frame, u, v) for u, v in points], float)
    return vertices, triangles


def nearest_loop(vertices, faces, at):
    loops = boundary_loops(vertices, faces)
    if not loops:
        return None
    return min(loops, key=lambda loop: float(np.min(np.linalg.norm(vertices[loop] - np.asarray(at), axis=1))))


def oriented_normals(vertices, faces):
    """Vertex normals of a mesh whose triangles are wound consistently (trimesh)."""
    import trimesh
    mesh = trimesh.Trimesh(vertices, faces, process=False)
    trimesh.repair.fix_winding(mesh)
    return np.asarray(mesh.faces, np.int64), np.asarray(mesh.vertex_normals, float)


def side_sign(vertices, normals, point):
    """+1 when point lies on the side the normals point to (at the vertex nearest to it), -1 otherwise."""
    k = int(np.argmin(np.linalg.norm(vertices - np.asarray(point, float), axis=1)))
    return 1. if float(np.dot(normals[k], np.asarray(point, float) - vertices[k])) >= 0 else -1.


def offset_sheet(vertices, faces, distance, toward):
    faces, normals = oriented_normals(vertices, faces)
    if distance == 0:
        return vertices.copy(), faces
    return vertices + side_sign(vertices, normals, toward) * distance * normals, faces


def merged(meshes, tolerance=KNIT_TOLERANCE_MM):
    """One mesh from several, vertices nearer than tolerance welded."""
    from scipy.sparse.csgraph import connected_components
    from scipy.sparse import coo_matrix
    from scipy.spatial import cKDTree
    vertices = np.vstack([m[0] for m in meshes])
    offsets = np.cumsum([0] + [len(m[0]) for m in meshes[:-1]])
    faces = np.vstack([m[1] + o for m, o in zip(meshes, offsets)])
    pairs = np.asarray(sorted(cKDTree(vertices).query_pairs(tolerance)), np.int64).reshape(-1, 2)
    graph = coo_matrix((np.ones(len(pairs)), (pairs[:, 0], pairs[:, 1])), shape=(len(vertices),) * 2)
    _, labels = connected_components(graph, directed=False)
    welded = np.zeros((labels.max() + 1, 3))
    np.add.at(welded, labels, vertices)
    welded /= np.bincount(labels)[:, None]
    faces = labels[faces]
    keep = (faces[:, 0] != faces[:, 1]) & (faces[:, 1] != faces[:, 2]) & (faces[:, 0] != faces[:, 2])
    return welded, faces[keep]


def closed_solid(vertices, faces):
    """A manifold3d solid of a watertight mesh (wound outward), or None."""
    import trimesh
    from manifold3d import Manifold, Mesh
    mesh = trimesh.Trimesh(vertices, faces, process=False)
    if not mesh.is_watertight:
        return None
    trimesh.repair.fix_normals(mesh)
    if mesh.volume < 0:
        mesh.invert()
    solid = Manifold(Mesh(vert_properties=np.asarray(mesh.vertices, np.float32),
                          tri_verts=np.asarray(mesh.faces, np.uint32)))
    return None if solid.is_empty() else solid


def open_edge_count(vertices, faces):
    edges = np.sort(np.concatenate([faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [2, 0]]]), axis=1)
    _, counts = np.unique(edges, axis=0, return_counts=True)
    return int(np.sum(counts == 1))


def shell_solid(vertices, faces, low, high):
    """The solid between the sheet moved low and high mm along its normals (low < high)."""
    faces, normals = oriented_normals(vertices, faces)
    inner, outer = vertices + low * normals, vertices + high * normals
    count = len(vertices)
    loops = boundary_loops(vertices, faces)
    if not loops:
        a, b = closed_solid(outer, faces), closed_solid(inner, faces)
        if a is None or b is None:
            return None
        bigger, smaller = (a, b) if a.volume() >= b.volume() else (b, a)
        return bigger - smaller
    walls = []
    for loop in loops:
        for i in range(len(loop)):
            p, q = loop[i], loop[(i + 1) % len(loop)]
            walls += [(p, q, q + count), (p, q + count, p + count)]
    stacked = np.vstack([inner, outer])
    all_faces = np.vstack([faces[:, ::-1], faces + count, np.asarray(walls, np.int64)])
    return closed_solid(stacked, all_faces)


def slab_solid(vertices, faces, direction, length):
    """The solid swept by the sheet along a constant direction: what a surface cut takes away."""
    faces, _ = oriented_normals(vertices, faces)
    count = len(vertices)
    moved = vertices + np.asarray(direction, float) * length
    walls = []
    for loop in boundary_loops(vertices, faces):
        for i in range(len(loop)):
            p, q = loop[i], loop[(i + 1) % len(loop)]
            walls += [(p, q, q + count), (p, q + count, p + count)]
    return closed_solid(np.vstack([vertices, moved]), np.vstack([faces[:, ::-1], faces + count,
                                                                np.asarray(walls, np.int64).reshape(-1, 3)]))


def draft_sheet(kind, name, plan, plans, items):
    """Draft of a surface component: {'sheet': (vertices, faces) | None, 'solid': Manifold | None, 'estimated'}.

    items: the drafted components so far (their 'sheet' and 'solid')."""
    if kind == 'trim_sheet':
        from .shape_regions import trim_draft
        source = items[plan['sheet']].get('sheet')
        if source is None:
            return {'sheet': None, 'solid': None, 'estimated': True}
        sheet = trim_draft(name, plan, source)
        return {'sheet': sheet, 'solid': None, 'estimated': bool(items[plan['sheet']].get('estimated'))}
    if kind in ('boundary_surface', 'loft_surface'):
        vertices, faces, estimated = skin_mesh(plan, plans, kind)
        return {'sheet': (vertices, faces), 'solid': None, 'estimated': estimated}
    if kind == 'planar_surface':
        if 'outline' in plan:
            return {'sheet': outline_sheet(plans[plan['outline']]), 'solid': None, 'estimated': False}
        source = items[plan['sheet']].get('sheet')
        if source is None:
            return {'sheet': None, 'solid': None, 'estimated': True}
        loop = nearest_loop(source[0], source[1], plan['at'])
        if loop is None:
            raise _error('PLANAR_SURFACE_NO_LOOP', f"planar_surface '{name}': {plan['sheet']} has no open edge to close",
                         component=name, sheet=plan['sheet'])
        return {'sheet': cap_mesh(source[0][loop], name), 'solid': None,
                'estimated': bool(items[plan['sheet']].get('estimated'))}
    if kind == 'offset_surface':
        source = items[plan['source']].get('sheet')
        if source is None:
            return {'sheet': None, 'solid': None, 'estimated': True}
        # A copy (distance 0) is exact; a moved sheet follows the vertex normals of the draft mesh.
        return {'sheet': offset_sheet(source[0], source[1], plan['distance'], plan['toward']), 'solid': None,
                'estimated': plan['distance'] > 0 or bool(items[plan['source']].get('estimated'))}
    if kind == 'knit':
        sheets = [items[key].get('sheet') for key in plan['sheets']]
        if any(sheet is None for sheet in sheets):
            return {'sheet': None, 'solid': None, 'estimated': True}
        vertices, faces = merged(sheets, max(plan['tolerance_mm'], 1e-4))
        estimated = any(items[key].get('estimated') for key in plan['sheets'])
        if not plan['solid']:
            return {'sheet': (vertices, faces), 'solid': None, 'estimated': estimated}
        solid = closed_solid(vertices, faces)
        return {'sheet': None, 'solid': solid, 'estimated': estimated or solid is None,
                'open_edges': open_edge_count(vertices, faces), 'mesh': (vertices, faces)}
    if kind == 'thicken':
        source = items[plan['sheet']].get('sheet')
        if source is None:
            return {'sheet': None, 'solid': None, 'estimated': True}
        t = plan['thickness']
        if plan['both']:
            low, high = -t, t
        else:
            fixed, normals = oriented_normals(source[0], source[1])
            sign = side_sign(source[0], normals, plan['toward'])
            low, high = (0., t) if sign > 0 else (-t, 0.)
        return {'sheet': None, 'solid': shell_solid(source[0], source[1], low, high), 'estimated': True}
    if kind == 'cut_with_surface':
        source = items[plan['sheet']].get('sheet')
        target = items[plan['target']].get('solid')
        if source is None or target is None:
            return {'sheet': None, 'solid': None, 'estimated': True}
        fixed, normals = oriented_normals(source[0], source[1])
        sign = side_sign(source[0], normals, plan['keep'])
        direction = -sign * normals.mean(axis=0)
        if norm(tuple(direction)) < 1e-9:
            return {'sheet': None, 'solid': None, 'estimated': True}
        box = target.bounding_box()
        reach = 2 * math.dist(box[:3], box[3:]) + 1.
        slab = slab_solid(source[0], source[1], direction / np.linalg.norm(direction), reach)
        return {'sheet': None, 'solid': None if slab is None else target - slab, 'estimated': True}
    raise _error('UNSUPPORTED_SHAPE', kind)


def mirror_sheet(sheet, plane):
    axis = {'Right': 0, 'Top': 1, 'Front': 2}[plane]
    vertices = sheet[0].copy()
    vertices[:, axis] *= -1
    return vertices, sheet[1][:, ::-1]


# ---------------------------------------------------------------------------------------------
# Warnings
# ---------------------------------------------------------------------------------------------

def ripple_warning(name, plan, line=None):
    """BOUNDARY_DIR2_RIPPLE_RISK: dir2 curves across more than two dir1 curves (car body: a clean skin needs dir1
    alone)."""
    if plan.get('dir2') and len(plan.get('dir1') or []) > 2:
        return {'code': 'BOUNDARY_DIR2_RIPPLE_RISK', 'component': name, 'dir1': len(plan['dir1']),
                'dir2': len(plan['dir2']), **({'line': line} if line else {}),
                'action': 'dir2 curves across more than two dir1 curves ripple the surface between them (car body): use the '
                          'dir1 curves alone, or split it into patches of two dir1 curves'}
    return None


def corners(vertices, faces, angle_deg=30.):
    """Points of the open edge loops of a mesh where the loop turns more than angle_deg."""
    found = []
    for loop in boundary_loops(vertices, faces):
        points = vertices[loop]
        for i in range(len(points)):
            a, b = points[i - 1] - points[i], points[(i + 1) % len(points)] - points[i]
            la, lb = np.linalg.norm(a), np.linalg.norm(b)
            if la < 1e-9 or lb < 1e-9:
                continue
            turn = 180. - math.degrees(math.acos(max(-1., min(1., float(a @ b) / (la * lb)))))
            if turn > angle_deg:
                found.append(points[i])
    return np.asarray(found, float).reshape(-1, 3)


def junction_warnings(name, keys, sheets, line=None):
    """KNIT_T_JUNCTION: a corner of one sheet lies inside an open edge of another (the knit tears the edge there)."""
    found = []
    edges, turns = {}, {}
    for key, sheet in zip(keys, sheets):
        loops = boundary_loops(sheet[0], sheet[1])
        edges[key] = [sheet[0][loop + loop[:1]] for loop in loops]
        turns[key] = corners(sheet[0], sheet[1])
    for key in keys:
        for point in turns[key]:
            for other in keys:
                if other == key:
                    continue
                near_edge = min((point_polyline_distance(point, loop) for loop in edges[other]), default=float('inf'))
                if near_edge > JUNCTION_MM:
                    continue
                other_corners = turns[other]
                gap = float(np.min(np.linalg.norm(other_corners - point, axis=1))) if len(other_corners) else float('inf')
                if gap > 10 * JUNCTION_MM:
                    found.append({'code': 'KNIT_T_JUNCTION', 'component': name, 'sheets': [key, other],
                                  'at': [round(float(v), 4) for v in point], **({'line': line} if line else {}),
                                  'action': f'a corner of {key} lies inside an open edge of {other}: SolidWorks tears '
                                            'the edge there when it knits; split the long edge at the corner (one curve '
                                            'per patch side) or move the corner to its end'})
                    if len(found) >= 8:
                        return found
    return found
