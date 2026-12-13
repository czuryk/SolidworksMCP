"""Zones of faces and trimmed sheets: model.split_region and model.trim_sheet.

Pure and COM-free: the plans, the zone test the native build and the colours share, and the draft of a trimmed
sheet; mm. Measured on SW2026 SP2.1 (6.40, outputs/mcp640/probe_s6.py):
- a projected split line (IModelDoc2.InsertSplitLineProject(False, False); the outline sketch selected with mark 4,
  the faces with mark 1) splits every selected face wherever the outline projects onto it along the sketch normal:
  a rectangle in front of a cylinder split its front and its back face pieces; the directional variant did the
  same, and flipped toward the body it made nothing;
- an outline beside the selected faces makes no feature; a circle half off a face split the half lying on it;
- the split pieces belong to the split feature (type PLine); the body takes the name of that feature unless it
  has a name of its own: the old name is then refused directly and taken through a temporary name;
- Delete Face (IModelDocExtension.InsertDeleteFace(0), the pieces selected with mark 0, type DelFace) leaves the
  other pieces of a sheet as a sheet: a 40 x 30 sheet without a circle of radius 6 kept 1086.9027 mm2 (1200 - 36 pi).
A zone is what the outline sees of a body: a face belongs to it when an interior point of the face projects inside
the outline along the direction and is the first point of the body met there. It is found again after every build,
so the colour follows faces that later features rebuild or cut.
"""

from __future__ import annotations

import math

import numpy as np

from .shape_freeform import DIRECTION_COS, _error, dot, to_model, unit

SAMPLE_SPACING_MM = 0.5     # outline points cast onto the host about this far apart
MAX_SAMPLES = 4000          # ... and at most this many
HIT_TOLERANCE_MM = 1e-3     # a face point is the first point met along the direction within this


def plan_region(kind, name, g, planned):
    """split_region (host, outline) and trim_sheet (sheet, outline, keep)."""
    seeds, roles = g['seeds'], g.get('roles') or {}
    outline_key = seeds[roles['outline']]
    outline = planned[outline_key]
    frame = outline['frame']
    direction = None
    if g.get('direction') is not None:
        direction = unit(g['direction'], 'INVALID_DIRECTION', f"{kind} '{name}': the direction is zero",
                         component=name)
        if abs(dot(direction, frame['normal'])) < DIRECTION_COS:
            raise _error('INVALID_DIRECTION', f"{kind} '{name}': the direction lies in the plane of {outline_key}: it "
                         'must cross the plane to project the outline', component=name,
                         direction=[round(v, 6) for v in direction])
    plan = {'outline': outline_key, 'frame': frame, 'direction': direction,
            'polygons': [{'points': [tuple(float(c) for c in p) for p in polygon['points']],
                          'depth': polygon['depth']} for polygon in outline['polygons']]}
    if kind == 'split_region':
        plan['host'] = seeds[roles['host']]
    else:
        plan['sheet'] = seeds[roles['sheet']]
        plan['keep'] = tuple(float(v) for v in g['keep'])
    return plan


# ---------------------------------------------------------------------------------------------
# Projection and the zone test
# ---------------------------------------------------------------------------------------------

def plane_coords(plan, points, direction):
    """(u, v, t) of model points: where the line through each point along direction meets the outline plane, in plane
    coordinates, and how far the point lies along direction from there (negative: behind the plane)."""
    frame = plan['frame']
    origin, x, y, n = (np.asarray(frame[key], float) for key in ('origin', 'x_axis', 'y_axis', 'normal'))
    d = np.asarray(direction, float)
    p = np.asarray(points, float).reshape(-1, 3)
    t = ((p - origin) @ n) / float(d @ n)
    foot = p - t[:, None] * d - origin
    return foot @ x, foot @ y, t


def feet(plan, points, direction):
    """The points moved along direction onto the outline plane, and how far each was from it."""
    p = np.asarray(points, float).reshape(-1, 3)
    _, _, t = plane_coords(plan, p, direction)
    return p - t[:, None] * np.asarray(direction, float), t


def inside(u, v, polygons):
    """Inside the outline by the even-odd rule: in an outer loop and not in one of its holes."""
    u, v = np.atleast_1d(np.asarray(u, float)), np.atleast_1d(np.asarray(v, float))
    result = np.zeros(u.shape, bool)
    for polygon in polygons:
        pts = np.asarray(polygon['points'], float)
        for (a, b), (c, e) in zip(pts, np.roll(pts, -1, axis=0)):
            if b == e:
                continue
            crossing = ((b > v) != (e > v)) & (u < (c - a) * (v - b) / (e - b) + a)
            result ^= crossing
    return result


def zone_mask(plan, direction, samples, first_distances):
    """Which face points are in the zone: inside the outline seen along direction and the first point of the body
    met there. first_distances: per point, the distance from its foot on the plane to the first hit, or None."""
    u, v, t = plane_coords(plan, samples, direction)
    within = inside(u, v, plan['polygons'])
    seen = np.array([d is not None and abs(float(d) - float(ti)) <= HIT_TOLERANCE_MM + 1e-6 * abs(float(ti))
                     for d, ti in zip(first_distances, t)], bool)
    return within & seen & (t > -HIT_TOLERANCE_MM)


def outline_samples(plan, spacing=SAMPLE_SPACING_MM, limit=MAX_SAMPLES):
    """Model points along every loop of the outline about spacing apart (at most limit of them)."""
    loops = [np.asarray(polygon['points'], float) for polygon in plan['polygons']]
    perimeter = sum(float(np.linalg.norm(np.diff(np.vstack([loop, loop[:1]]), axis=0), axis=1).sum())
                    for loop in loops)
    step = max(spacing, perimeter / limit)
    points = []
    for loop in loops:
        ring = np.vstack([loop, loop[:1]])
        for a, b in zip(ring[:-1], ring[1:]):
            count = max(1, int(math.ceil(float(np.linalg.norm(b - a)) / step)))
            points.extend(a + (b - a) * k / count for k in range(count))
    return [to_model(plan['frame'], float(u), float(v)) for u, v in points]


def choose_direction(kind, name, plan, hits_along):
    """(direction, outline points that meet the body along it): the given direction, else the side of the outline
    plane where rays from the outline meet the body. hits_along(direction) counts those points."""
    if plan['direction'] is not None:
        count = hits_along(plan['direction'])
        if not count:
            raise _error('SPLIT_OUTSIDE_FACES', f"{kind} '{name}': the outline {plan['outline']} projected along "
                         f"{_vector(plan['direction'])} meets no face of {_target(plan)}", component=name,
                         outline=plan['outline'], target=_target(plan), direction=_vector(plan['direction']))
        return tuple(plan['direction']), count
    normal = tuple(float(v) for v in plan['frame']['normal'])
    back = tuple(-v for v in normal)
    ahead, behind = hits_along(normal), hits_along(back)
    if ahead and behind:
        raise _error('SPLIT_DIRECTION_AMBIGUOUS', f"{kind} '{name}': {_target(plan)} lies on both sides of the plane of "
                     f"{plan['outline']}: give direction=(x, y, z), the way from the outline to the faces",
                     component=name, outline=plan['outline'], target=_target(plan), normal=_vector(normal))
    if not ahead and not behind:
        raise _error('SPLIT_OUTSIDE_FACES', f"{kind} '{name}': the outline {plan['outline']} projected along its plane "
                     f'normal meets no face of {_target(plan)}', component=name, outline=plan['outline'],
                     target=_target(plan), normal=_vector(normal))
    return (normal, ahead) if ahead else (back, behind)


def _target(plan):
    return plan.get('host') or plan.get('sheet')


def _vector(v):
    return [round(float(c), 6) for c in v]


# ---------------------------------------------------------------------------------------------
# Draft: a trimmed sheet, and the coverage of an outline on a drafted body
# ---------------------------------------------------------------------------------------------

def mesh_hits(vertices, faces, origins, direction):
    """Per ray from origins along direction: the distance to the first triangle of the mesh, or None."""
    import trimesh
    mesh = trimesh.Trimesh(np.asarray(vertices, float), np.asarray(faces, np.int64), process=False)
    origins = np.asarray(origins, float).reshape(-1, 3)
    d = np.tile(np.asarray(direction, float), (len(origins), 1))
    locations, rays, _ = mesh.ray.intersects_location(origins, d, multiple_hits=True)
    best = [None] * len(origins)
    for location, ray in zip(locations, rays):
        distance = float((location - origins[ray]) @ d[ray])
        if distance >= -1e-9 and (best[ray] is None or distance < best[ray]):
            best[ray] = distance
    return best


def outline_hits(plan, vertices, faces, direction):
    """How many outline points meet the mesh along direction."""
    return sum(hit is not None for hit in mesh_hits(vertices, faces, outline_samples(plan, 1.0, 600), direction))


def _region_shape(polygons):
    from shapely.geometry import Polygon
    shape = None
    for polygon in polygons:
        ring = Polygon(polygon['points']).buffer(0)
        shape = ring if shape is None else shape.symmetric_difference(ring)
    return shape


def _pieces(geometry):
    if geometry is None or geometry.is_empty:
        return []
    if geometry.geom_type == 'Polygon':
        return [geometry]
    return [g for g in getattr(geometry, 'geoms', []) if g.geom_type == 'Polygon']


def _triangulate(piece):
    """Triangles (k, 3, 2) of a polygon with holes in its plane."""
    from manifold3d import triangulate
    from shapely.geometry.polygon import orient
    piece = orient(piece, 1.0)
    rings = [np.asarray(piece.exterior.coords, float)[:-1]] + [np.asarray(r.coords, float)[:-1]
                                                                for r in piece.interiors]
    rings = [ring for ring in rings if len(ring) >= 3]
    if not rings:
        return np.zeros((0, 3, 2))
    points = np.vstack(rings)
    triangles = np.asarray(triangulate(rings), np.int64).reshape(-1, 3)
    return points[triangles]


def _lift(points2, uv, xyz):
    """3D points of plane points inside a projected triangle (barycentric in its projection)."""
    a, b, c = uv
    matrix = np.array([[b[0] - a[0], c[0] - a[0]], [b[1] - a[1], c[1] - a[1]]])
    weights = np.linalg.solve(matrix, (np.asarray(points2, float) - a).T).T
    w0 = 1. - weights[:, 0] - weights[:, 1]
    return w0[:, None] * xyz[0] + weights[:, :1] * xyz[1] + weights[:, 1:] * xyz[2]


def _welded(triangles):
    triangles = np.asarray(triangles, float).reshape(-1, 3, 3)
    flat = triangles.reshape(-1, 3)
    keys = np.round(flat / 1e-7).astype(np.int64)
    _, first, inverse = np.unique(keys, axis=0, return_index=True, return_inverse=True)
    faces = inverse.reshape(-1, 3)
    keep = (faces[:, 0] != faces[:, 1]) & (faces[:, 1] != faces[:, 2]) & (faces[:, 0] != faces[:, 2])
    return flat[first], faces[keep]


def trim_draft(name, plan, sheet):
    """(vertices, faces) of a sheet trimmed by its outline: the triangles the outline sees are cut along the outline
    exactly (in the plane of the outline, along the direction), then the side of keep stays."""
    vertices, faces = np.asarray(sheet[0], float), np.asarray(sheet[1], np.int64)
    direction, _ = choose_direction('trim_sheet', name, plan,
                                    lambda d: outline_hits(plan, vertices, faces, d))
    d = np.asarray(direction, float)
    triangles = vertices[faces]
    centroids = triangles.mean(axis=1)
    foot, t = feet(plan, centroids, d)
    import trimesh
    mesh = trimesh.Trimesh(vertices, faces, process=False)
    first = mesh.ray.intersects_first(foot - d * 1e-6, np.tile(d, (len(foot), 1)))
    seen = (first == np.arange(len(faces))) & (t > -HIT_TOLERANCE_MM)
    region = _region_shape(plan['polygons'])
    from shapely.geometry import Polygon
    zone, rest = [], []
    for index, triangle in enumerate(triangles):
        if not seen[index]:
            rest.append(triangle)
            continue
        u, v, _ = plane_coords(plan, triangle, d)
        uv = np.column_stack([u, v])
        flat = Polygon(uv)
        if flat.area < 1e-12:
            (zone if inside(*uv.mean(axis=0), plan['polygons'])[0] else rest).append(triangle)
            continue
        for geometry, bucket in ((flat.intersection(region), zone), (flat.difference(region), rest)):
            for piece in _pieces(geometry):
                for tri2 in _triangulate(piece):
                    bucket.append(_lift(tri2, uv, triangle))
    closest, _, triangle_id = trimesh.proximity.closest_point(mesh, [plan['keep']])
    u, v, _ = plane_coords(plan, closest, d)
    keep_zone = bool(seen[int(triangle_id[0])] and inside(u, v, plan['polygons'])[0])
    kept = zone if keep_zone else rest
    if not kept:
        raise _error('TRIM_REMOVES_ALL', f"trim_sheet '{name}': nothing of {plan['sheet']} lies on the side of keep",
                     component=name, sheet=plan['sheet'])
    if not (rest if keep_zone else zone):
        raise _error('TRIM_REMOVES_NOTHING', f"trim_sheet '{name}': the outline {plan['outline']} leaves all of "
                     f"{plan['sheet']} on the side of keep", component=name, sheet=plan['sheet'])
    return _welded(kept)
