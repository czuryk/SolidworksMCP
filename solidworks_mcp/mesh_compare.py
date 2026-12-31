"""Deviation between the built bodies and a reference 3D mesh; COM-free.

Both surfaces are sampled uniformly by area. Every sample is measured to the other surface
(exact point-to-triangle distance among candidates from a KD-tree of points spread over its
triangles) and signed by the normal of the nearest triangle, so a reference STL need not be
closed. Model samples outside the reference are extra material (MODEL_OUTSIDE_REFERENCE),
reference samples outside the model are a missing detail (REFERENCE_NOT_COVERED); each kind is
grouped into connected clusters with centre, box, area and depth.
"""

from __future__ import annotations

import math
import os
import uuid
from collections import Counter
from pathlib import Path

import numpy as np

from . import curved_mesh, facet_error, mesh_features as features
from .facet_winding import outward
from .shape_program import AXES, ProgramError

DEFAULT_SPACING_MM = .35
MIN_SAMPLES = 60000           # A small surface gets a finer default spacing to keep about this many points.
MAX_SAMPLES = 300000          # Per surface; the spacing grows when a surface needs more.
PROXY_SPACING_MM = .75        # Spacing of the points that pick candidate triangles.
CANDIDATES = 16               # Nearest proxy points whose triangles are measured exactly (more than a vertex fan).
LARGE_CANDIDATES = 8          # Plus the nearest proxies of large triangles (see Surface).
EXACT_ABOVE_MM = .001         # Answers above this are looked at again among all triangles nearer than them.
SAME_PLACE_MM = .02          # Of two triangles about as near as each other the one facing the point decides the side, at
                             # most this much farther: 1 % of 75 mm took the far face of a thin wall, and its inside.
CHUNK, LOOK_THREADS = 15000, 4
# Threads of the tree of support points for each of several pieces, one piece takes them all: a point far from a dense
# surface needs 0.1 ms there.
QUERY_THREADS, MANY_POINTS = max(1, (os.cpu_count() or 4) // LOOK_THREADS), 2000
BENT_SHARE, BENT_MM = .04, (.001, .02)      # The model is measured on its curved faces, not on the facets that show them,
                                            # to this share of the tolerance (curved_mesh).
MAX_CLUSTERS = 20
SPLIT_EXTENT_MM = 15.         # A wider region is split into its deeper cores (times the detail scale).
MESH_SUFFIXES = {'.stl', '.obj', '.ply', '.off', '.glb', '.gltf', '.3mf'}
# Screen (right, up) as (model axis, sign) and the look direction of each view.
VIEW_AXES = {
    'front': (('X', 1), ('Y', 1), ('Z', -1)), 'back': (('X', -1), ('Y', 1), ('Z', 1)),
    'right': (('Z', -1), ('Y', 1), ('X', -1)), 'left': (('Z', 1), ('Y', 1), ('X', 1)),
    'top': (('X', 1), ('Z', -1), ('Y', -1)), 'bottom': (('X', 1), ('Z', 1), ('Y', 1)),
}


def is_mesh_path(path):
    return isinstance(path, str) and Path(path).suffix.lower() in MESH_SUFFIXES


def transform_matrix(transform):
    """4x4 matrix of {matrix} | {translate, rotate_deg (extrinsic X, Y, Z), scale}; identity for None."""
    if transform is None:
        return np.eye(4)
    if not isinstance(transform, dict) or set(transform) - {'matrix', 'translate', 'rotate_deg', 'scale'}:
        raise ProgramError('INVALID_ARGUMENT', 'transform is {matrix} or {translate, rotate_deg, scale}')
    for key in ('translate', 'rotate_deg'):
        value = transform.get(key)
        if value is not None and not (isinstance(value, (list, tuple)) and len(value) == 3 and all(
                isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in value)):
            raise ProgramError('INVALID_ARGUMENT', f'transform.{key} is [x, y, z]: three finite numbers')
    if 'matrix' in transform:
        matrix = np.asarray(transform['matrix'], float)
        if matrix.shape != (4, 4) or not np.all(np.isfinite(matrix)):
            raise ProgramError('INVALID_ARGUMENT', 'transform.matrix is a finite 4x4 matrix (rows)')
        return matrix
    matrix = np.eye(4)
    scale = transform.get('scale', 1.)
    if isinstance(scale, bool) or not isinstance(scale, (int, float)) or not scale > 0:
        raise ProgramError('INVALID_ARGUMENT', 'transform.scale is a positive number (mm per reference unit)')
    rx, ry, rz = (math.radians(v) for v in transform.get('rotate_deg', (0, 0, 0)))
    cx, sx, cy, sy, cz, sz = math.cos(rx), math.sin(rx), math.cos(ry), math.sin(ry), math.cos(rz), math.sin(rz)
    rotation = (np.array([[cz, -sz, 0], [sz, cz, 0], [0, 0, 1]]) @ np.array([[cy, 0, sy], [0, 1, 0], [-sy, 0, cy]]) @
                np.array([[1, 0, 0], [0, cx, -sx], [0, sx, cx]]))
    matrix[:3, :3] = rotation * scale
    matrix[:3, 3] = np.asarray(transform.get('translate', (0, 0, 0)), float)
    return matrix


_REFERENCE_CACHE = {}
REFERENCE_CACHE_SIZE = 6       # probe_reference(meshes=...) loads several parts of one reference per call


def load_reference(path, transform=None):
    """(N, 3, 3) triangles of a reference mesh in model mm, outward wound where it encloses a volume.

    The last two loads are kept in memory (keyed by file, size, modification time and
    transform): a probe or comparison series does not parse a large STL every call.
    """
    import json
    source = Path(path)
    if not source.is_absolute() or not source.is_file():
        raise ProgramError('REFERENCE_NOT_FOUND', 'reference_mesh must be an existing absolute mesh path')
    if source.suffix.lower() not in MESH_SUFFIXES:
        raise ProgramError('INVALID_ARGUMENT', 'reference_mesh must be one of ' + ', '.join(sorted(MESH_SUFFIXES)))
    matrix = transform_matrix(transform)
    stat = source.stat()
    key = (str(source.resolve()).lower(), stat.st_size, stat.st_mtime_ns, json.dumps(matrix.round(12).tolist()))
    cached = _REFERENCE_CACHE.get(key)
    if cached is not None:
        _REFERENCE_CACHE[key] = _REFERENCE_CACHE.pop(key)          # Most recent last.
        triangles, info = cached
        return triangles.copy(), dict(info)
    triangles, info = _load_reference(source, matrix)
    _REFERENCE_CACHE[key] = (triangles, info)
    while len(_REFERENCE_CACHE) > REFERENCE_CACHE_SIZE:
        del _REFERENCE_CACHE[next(iter(_REFERENCE_CACHE))]
    return triangles.copy(), dict(info)


def _load_reference(source, matrix):
    import trimesh
    mesh = trimesh.load(str(source), force='mesh', process=True)
    if mesh is None or len(mesh.faces) == 0:
        raise ProgramError('REFERENCE_EMPTY', 'The reference mesh has no triangles')
    mesh.faces = outward(mesh.vertices, mesh.faces)     # signs follow the triangle normals
    vertices = np.asarray(mesh.vertices, float) @ matrix[:3, :3].T + matrix[:3, 3]
    triangles = vertices[np.asarray(mesh.faces)]
    if np.linalg.det(matrix[:3, :3]) < 0:
        triangles = triangles[:, ::-1]
    return triangles, {'path': str(source), 'triangles': int(len(triangles)), 'watertight': bool(mesh.is_watertight),
                       'transform': matrix.round(9).tolist()}


def fit_translation(model_triangles, reference, iterations=12, samples=20000, trim=.8):
    """Translation that moves the reference onto the model: trimmed point-to-surface ICP.

    Only a shift is fitted (the rotation stays as given). Each round measures reference samples
    to the model surface, keeps the closest trim share (extra or missing details do not pull)
    and moves by their mean offset. Returns (shift (3,), rms of the kept distances).
    """
    surface = Surface(model_triangles, PROXY_SPACING_MM * 2)
    points, _, _, _ = sample_surface(reference, 1., cap=samples, seed=3)
    shift = np.zeros(3)
    rms = None
    for _ in range(iterations):
        moved = points + shift
        signed, nearest = surface.signed_distance(moved, exact=False)      # most points decide, not one
        normals = surface.normals[nearest]
        keep = np.abs(signed) <= np.quantile(np.abs(signed), trim)
        # Point-to-plane step: move along the surface normals by the signed distance.
        step = -(normals[keep] * signed[keep, None])
        matrix = normals[keep].T @ normals[keep]
        delta = np.linalg.lstsq(matrix + 1e-9 * np.eye(3), normals[keep].T @ (-signed[keep]), rcond=None)[0]
        if not np.all(np.isfinite(delta)):
            delta = step.mean(axis=0)
        shift += delta
        rms = float(np.sqrt(np.mean(signed[keep] ** 2)))
        if np.linalg.norm(delta) < 1e-4:
            break
    return shift, rms


def _normals(triangles):
    cross = np.cross(triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0])
    length = np.linalg.norm(cross, axis=1)
    return np.divide(cross, length[:, None], out=np.zeros_like(cross), where=length[:, None] > 1e-15), length / 2


def auto_spacing(*surfaces):
    """Default sample spacing: 0.35 mm, finer on a small part so it still gets MIN_SAMPLES points."""
    areas = [float(_normals(np.asarray(t, float))[1].sum()) for t in surfaces if len(t)]
    if not areas or min(areas) <= 0:
        return DEFAULT_SPACING_MM
    return float(min(DEFAULT_SPACING_MM, max(.05, math.sqrt(min(areas) / MIN_SAMPLES))))


def sample_surface(triangles, spacing, cap=MAX_SAMPLES, seed=7):
    """Area-uniform points on a triangle soup: (points, triangle index, area per point, spacing used)."""
    _, areas = _normals(triangles)
    total = float(areas.sum())
    if total <= 0:
        raise ProgramError('MESH_EMPTY', 'The surface has no area')
    spacing = max(spacing, math.sqrt(total / cap))
    count = max(1, int(math.ceil(total / spacing ** 2)))
    rng = np.random.default_rng(seed)
    # Stratified positions along the cumulative area: every triangle gets its share of points.
    positions = (np.arange(count) + rng.random(count)) * (total / count)
    owner = np.minimum(np.searchsorted(np.cumsum(areas), positions, side='right'), len(areas) - 1)
    r1, r2 = np.sqrt(rng.random(count)), rng.random(count)
    a, b, c = triangles[owner, 0], triangles[owner, 1], triangles[owner, 2]
    points = a * (1 - r1)[:, None] + b * (r1 * (1 - r2))[:, None] + c * (r1 * r2)[:, None]
    return points, owner, total / count, spacing


def _proxies(triangles, spacing):
    """Points spread over every triangle (at most spacing apart along its edges) and their triangle."""
    edges = np.stack([np.linalg.norm(triangles[:, 1] - triangles[:, 0], axis=1),
                      np.linalg.norm(triangles[:, 2] - triangles[:, 1], axis=1),
                      np.linalg.norm(triangles[:, 0] - triangles[:, 2], axis=1)], axis=1)
    steps = np.clip(np.ceil(edges.max(axis=1) / spacing).astype(int), 1, 64)
    points, owners = [triangles.mean(axis=1)], [np.arange(len(triangles))]
    for n in np.unique(steps[steps > 1]):
        chosen = np.flatnonzero(steps == n)
        grid = [(i / n, j / n) for i in range(n + 1) for j in range(n + 1 - i)]
        u = np.array([g[0] for g in grid]); v = np.array([g[1] for g in grid])
        tri = triangles[chosen]
        spread = (tri[:, None, 0] * (1 - u - v)[None, :, None] + tri[:, None, 1] * u[None, :, None] +
                  tri[:, None, 2] * v[None, :, None])
        points.append(spread.reshape(-1, 3))
        owners.append(np.repeat(chosen, len(grid)))
    points, owners = np.vstack(points), np.concatenate(owners)
    # Each triangle's copy of a shared vertex or edge point moves a little into its own triangle:
    # the copies of a vertex where twenty facets meet are no longer one place, and the nearest
    # copy to a point is the one of the facet the point lies on.
    centre = triangles.mean(axis=1)[owners]
    offset = centre - points
    distance = np.linalg.norm(offset, axis=1)
    shift = np.minimum(.1 * spacing, .3 * distance) / np.maximum(distance, 1e-12)
    return points + offset * shift[:, None], owners


def _closest_on_triangles(p, a, b, c):
    """Closest points of triangles (a, b, c) to points p (Ericson), all arrays (..., 3)."""
    ab, ac, ap = b - a, c - a, p - a
    d1, d2 = (ab * ap).sum(-1), (ac * ap).sum(-1)
    bp = p - b
    d3, d4 = (ab * bp).sum(-1), (ac * bp).sum(-1)
    cp = p - c
    d5, d6 = (ab * cp).sum(-1), (ac * cp).sum(-1)
    va, vb, vc = d3 * d6 - d5 * d4, d5 * d2 - d1 * d6, d1 * d4 - d3 * d2
    eps = 1e-30
    denominator = va + vb + vc
    denominator = np.where(np.abs(denominator) < eps, eps, denominator)
    result = a + ab * (vb / denominator)[..., None] + ac * (vc / denominator)[..., None]
    w = (d4 - d3) / ((d4 - d3) + (d5 - d6) + eps)
    result = np.where(((va <= 0) & (d4 - d3 >= 0) & (d5 - d6 >= 0))[..., None], b + (c - b) * w[..., None], result)
    w = d2 / (d2 - d6 + eps)
    result = np.where(((vb <= 0) & (d2 >= 0) & (d6 <= 0))[..., None], a + ac * w[..., None], result)
    result = np.where(((d6 >= 0) & (d5 <= d6))[..., None], c, result)
    v = d1 / (d1 - d3 + eps)
    result = np.where(((vc <= 0) & (d1 >= 0) & (d3 <= 0))[..., None], a + ab * v[..., None], result)
    result = np.where(((d3 >= 0) & (d4 <= d3))[..., None], b, result)
    result = np.where(((d1 <= 0) & (d2 <= 0))[..., None], a, result)
    return result


class Surface:
    """A triangle surface prepared for nearest-point queries."""

    def __init__(self, triangles, spacing, candidates=None, parents=None):
        """parents: the number to answer for every triangle in place of its own (a refined mesh)."""
        from scipy.spatial import cKDTree
        self.candidates, self.parents = int(candidates or CANDIDATES), parents
        self.triangles = np.asarray(triangles, float)
        self.normals, self.areas = _normals(self.triangles)
        points, owner = _proxies(self.triangles, spacing)
        # One proxy per triangle and half-spacing cell: the barycentric grid of a long, thin facet
        # is hundreds of points a few micrometres apart across it, which took every nearest slot
        # and hid the facet actually under the point (0.3 mm errors on a flat side).
        cells = np.floor(points / (.5 * spacing)).astype(np.int64)
        _, first = np.unique(np.column_stack([owner, cells]), axis=0, return_index=True)
        points, owner = points[first], owner[first]
        # Neighbouring triangles share their edge points and each keeps its own copy: a point
        # beside an edge must reach the triangles on both sides (one owner per shared point made
        # the faces next to an edge invisible to the query and picked the wrong side).
        self.owner = owner
        self.tree = cKDTree(points)
        # Large triangles (a flat side of a CAD part) carry sparse proxies; the dense small facets
        # of a fillet beside them would take every nearest slot and the flat side would never be
        # measured (0.3 mm errors on a plane next to a 1 mm fillet). They get a search of their own.
        edges = np.linalg.norm(self.triangles - np.roll(self.triangles, 1, axis=1), axis=2).max(axis=1)
        large = edges[owner] > 2 * spacing
        self.large_tree, self.large_owner = None, None
        if large.any() and not large.all():
            self.large_tree, self.large_owner = cKDTree(points[large]), owner[large]
        self.boxes = None

    def _measure(self, points, owner, triangle):
        """(distance, side along the normal) of points[owner] to the triangles, pair by pair."""
        tri, place = self.triangles[triangle], points[owner]
        offset = place - _closest_on_triangles(place, tri[:, 0], tri[:, 1], tri[:, 2])
        return np.linalg.norm(offset, axis=1), np.einsum('ij,ij->i', offset, self.normals[triangle])

    def _look_again(self, points, signed, nearest):
        """The first answer comes from the triangles of the nearest support points and may be too large: beside
        small details their facets took every place, and the long face under the point was not measured (1.49 mm on a
        part compared with itself). Every triangle whose box is nearer than the first answer is measured here; the
        answers are changed in place."""
        length = np.abs(signed)
        chosen = np.flatnonzero(length > EXACT_ABOVE_MM)
        if not len(chosen):
            return
        owner, triangle = self.boxes.within(points[chosen], length[chosen] - EXACT_ABOVE_MM)
        if not len(owner):
            return
        least = length[chosen]
        np.minimum.at(least, owner, self._measure(points[chosen], owner, triangle)[0])
        better = np.flatnonzero(least < length[chosen] - EXACT_ABOVE_MM)
        if not len(better):
            return
        # The side and the triangle as in the first look: of those about as near as the nearest one, the triangle that
        # faces the point most squarely.
        rows, least = chosen[better], least[better]
        owner, triangle = self.boxes.within(points[rows], least * (1. + 1e-2) + 2e-6)
        distance, side = self._measure(points[rows], owner, triangle)
        facing = np.where(distance <= least[owner] + np.minimum(1e-2 * least[owner], SAME_PLACE_MM) + 1e-6,
                          np.abs(side) / np.maximum(distance, 1e-12), -1.)
        order = np.lexsort((facing, owner))
        best = order[np.append(np.flatnonzero(np.diff(owner[order])), len(order) - 1)]
        signed[rows] = np.where(side[best] >= 0, least, -least)
        nearest[rows] = triangle[best]

    def signed_distance(self, points, exact=True):
        """(signed distance, nearest triangle) of points; positive is outside, along the normal. exact=False leaves out
        the second look (_look_again): the answers are upper bounds then."""
        points = np.asarray(points, float)
        signed = np.empty(len(points))
        nearest = np.empty(len(points), dtype=np.int64)
        if exact and self.boxes is None and len(points):
            from .triangle_boxes import TriangleBoxes
            self.boxes = TriangleBoxes(self.triangles)

        starts = range(0, len(points), CHUNK)
        workers = 1 if len(points) < MANY_POINTS else QUERY_THREADS * (LOOK_THREADS if len(starts) == 1 else 1)

        def look(start):
            piece = slice(start, start + CHUNK)
            signed[piece], nearest[piece] = self._first_look(points[piece], workers)
            if exact:
                self._look_again(points[piece], signed[piece], nearest[piece])

        if len(starts) <= 1:
            for start in starts:
                look(start)
        else:
            # numpy and the tree let go of the interpreter in these array operations: four threads take a third of the
            # time.
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(LOOK_THREADS) as pool:
                list(pool.map(look, starts))
        return signed, nearest if self.parents is None else self.parents[nearest]

    def _first_look(self, points, workers=1):
        """signed_distance measured to the triangles of the nearest support points only."""
        count = min(self.candidates, len(self.owner))
        extra = min(LARGE_CANDIDATES, len(self.large_owner)) if self.large_tree is not None else 0
        _, index = self.tree.query(points, k=count, workers=workers)
        candidates = self.owner[index.reshape(len(points), count)]       # (P, k) triangle ids
        if extra:
            _, more = self.large_tree.query(points, k=extra, workers=workers)
            candidates = np.concatenate([candidates, self.large_owner[more.reshape(len(points), extra)]], axis=1)
        tri = self.triangles[candidates]                                 # (P, k, 3, 3)
        p = np.repeat(points[:, None, :], candidates.shape[1], axis=1)
        offset = p - _closest_on_triangles(p, tri[..., 0, :], tri[..., 1, :], tri[..., 2, :])
        distance = np.linalg.norm(offset, axis=-1)
        length = distance.min(axis=1)
        # The side: of the triangles about as near as the nearest, the one that faces the point most squarely. Beside
        # an edge two faces are almost equally near and the offset runs along one of them; its normal would give
        # either sign.
        side = np.einsum('pki,pki->pk', offset, self.normals[candidates])
        facing = np.abs(side) / np.maximum(distance, 1e-12)
        tie = distance <= (length + np.minimum(1e-2 * length, SAME_PLACE_MM))[:, None] + 1e-6
        best = np.argmax(np.where(tie, facing, -1.), axis=1)
        rows = np.arange(len(points))
        return np.where(side[rows, best] >= 0, length, -length), candidates[rows, best]


def _statistics(values):
    if not len(values):
        return None
    absolute = np.abs(values)
    return {'mean_mm': round(float(absolute.mean()), 4), 'p95_mm': round(float(np.percentile(absolute, 95)), 4),
            'max_mm': round(float(absolute.max()), 4), 'signed_mean_mm': round(float(values.mean()), 4)}


def _inside_boxes(points, boxes):
    mask = np.zeros(len(points), bool)
    for low, high in boxes:
        mask |= np.all((points >= low) & (points <= high), axis=1)
    return mask


def validate_boxes(boxes, name='exclude'):
    result = []
    for index, item in enumerate(boxes or []):
        box = item.get('bbox') if isinstance(item, dict) else item
        if (not isinstance(box, (list, tuple)) or len(box) != 2 or
                any(not isinstance(p, (list, tuple)) or len(p) != 3 for p in box) or
                any(isinstance(v, bool) or not isinstance(v, (int, float)) for p in box for v in p)):
            raise ProgramError('INVALID_ARGUMENT', f'{name}[{index}] is [[min x, y, z], [max x, y, z]] or {{bbox, label}}')
        low, high = np.minimum(box[0], box[1]), np.maximum(box[0], box[1])
        result.append((np.asarray(low, float), np.asarray(high, float)))
    return result


def validate_zones(items, name='exclude'):
    """Zones of exclude/include: boxes, cylinders, spheres, bodies and (resolved by the caller) components.

    Each item is [[min], [max]], {bbox, label}, {cylinder: {axis, center, radius, from, to}, label},
    {sphere: {center, radius}, label}, {body: name, label} or {component: name, bbox, label} (the
    caller puts the drafted box of the component in bbox). Returns [{'kind', ..., 'label'}].
    """
    zones = []
    for index, item in enumerate(items or []):
        label = item.get('label') if isinstance(item, dict) else None
        if isinstance(item, dict) and 'cylinder' in item:
            spec = item['cylinder']
            try:
                axis = spec.get('direction', spec.get('axis', 'Y'))
                direction = np.eye(3)[AXES.index(axis)] if isinstance(axis, str) else np.asarray(axis, float)
                direction = direction / np.linalg.norm(direction)
                center = np.asarray(spec['center'], float)
                radius = float(spec['radius'])
                low, high = float(spec.get('from', -1e9)), float(spec.get('to', 1e9))
                assert center.shape == (3,) and radius > 0 and high > low
            except Exception as exc:
                raise ProgramError('INVALID_ARGUMENT', f'{name}[{index}].cylinder is {{axis: X|Y|Z|[x,y,z], center, '
                                   'radius, from, to}') from exc
            zones.append({'kind': 'cylinder', 'axis': direction, 'center': center, 'radius': radius,
                          'range': (low, high), 'label': label or f'cylinder {index + 1}'})
        elif isinstance(item, dict) and 'sphere' in item:
            spec = item['sphere']
            try:
                center, radius = np.asarray(spec['center'], float), float(spec['radius'])
                assert center.shape == (3,) and radius > 0
            except Exception as exc:
                raise ProgramError('INVALID_ARGUMENT', f'{name}[{index}].sphere is {{center, radius}}') from exc
            zones.append({'kind': 'sphere', 'center': center, 'radius': radius, 'label': label or f'sphere {index + 1}'})
        elif isinstance(item, dict) and 'body' in item:
            if not isinstance(item['body'], str) or not item['body']:
                raise ProgramError('INVALID_ARGUMENT', f'{name}[{index}].body names a body')
            zones.append({'kind': 'body', 'body': item['body'], 'bbox': item.get('bbox'),
                          'label': label or item['body']})
        else:
            (low, high), = validate_boxes([item], name) if not (isinstance(item, dict) and 'component' in item) else \
                validate_boxes([{'bbox': item.get('bbox')}], name)
            zones.append({'kind': 'component' if isinstance(item, dict) and 'component' in item else 'box',
                          'low': low, 'high': high, 'label': label or (item.get('component') if isinstance(item, dict)
                                                                       and item.get('component') else f'box {index + 1}')})
    return zones


def zone_mask(points, zone, bodies=None):
    """Samples inside a zone; bodies: body name of every sample (model side) for body zones."""
    if zone['kind'] in {'box', 'component'}:
        return np.all((points >= zone['low']) & (points <= zone['high']), axis=1)
    if zone['kind'] == 'sphere':
        return np.linalg.norm(points - zone['center'], axis=1) <= zone['radius']
    if zone['kind'] == 'cylinder':
        offset = points - zone['center']
        along = offset @ zone['axis']
        radial = np.linalg.norm(offset - np.outer(along, zone['axis']), axis=1)
        return (radial <= zone['radius']) & (along >= zone['range'][0]) & (along <= zone['range'][1])
    if zone['kind'] == 'body':
        if bodies is not None:
            return np.asarray(bodies) == zone['body']
        if zone.get('bbox') is not None:
            low, high = np.asarray(zone['bbox'][0], float), np.asarray(zone['bbox'][1], float)
            return np.all((points >= low) & (points <= high), axis=1)
        return np.zeros(len(points), bool)
    return np.zeros(len(points), bool)


VISIBILITY_DIRECTIONS = [np.array(v, float) / np.linalg.norm(v) for v in (
    (1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1),
    (1, 1, 1), (1, 1, -1), (1, -1, 1), (1, -1, -1), (-1, 1, 1), (-1, 1, -1), (-1, -1, 1), (-1, -1, -1))]


def visible_samples(points, spacing):
    """Samples seen from outside along at least one of 14 directions (6 axes, 8 diagonals).

    A depth buffer of the samples themselves per direction: a sample is visible when nothing lies
    in front of it in its cell (two spacings wide). Inner faces of an assembly (a pin inside a
    rim, the seat of a tyre) are hidden from every direction and leave the comparison.
    """
    points = np.asarray(points, float)
    visible = np.zeros(len(points), bool)
    if not len(points):
        return visible
    cell = 2.5 * spacing
    for direction in VISIBILITY_DIRECTIONS:
        seed = np.eye(3)[int(np.argmin(np.abs(direction)))]
        u = np.cross(direction, seed)
        u /= np.linalg.norm(u)
        v = np.cross(direction, u)
        x, y, depth = points @ u, points @ v, points @ direction
        ix = np.floor((x - x.min()) / cell).astype(np.int64)
        iy = np.floor((y - y.min()) / cell).astype(np.int64)
        key = ix * (int(iy.max()) + 1) + iy
        front = np.full(int(key.max()) + 1, -np.inf)
        np.maximum.at(front, key, depth)
        visible |= depth >= front[key] - 2.5 * spacing
    return visible


def interface_samples(points, sample_bodies, triangles, triangle_bodies, tolerance, spacing):
    """Model samples inside another body or within tolerance of its surface: contact zones of an assembly."""
    result = np.zeros(len(points), bool)
    names = np.unique(triangle_bodies)
    if len(names) < 2:
        return result
    boxes = {}
    surfaces = {}
    for name in names:
        chosen = triangles[triangle_bodies == name]
        flat = chosen.reshape(-1, 3)
        boxes[name] = (flat.min(axis=0) - tolerance, flat.max(axis=0) + tolerance)
    for name in names:
        low, high = boxes[name]
        candidates = np.flatnonzero((sample_bodies != name) & np.all((points >= low) & (points <= high), axis=1))
        if not len(candidates):
            continue
        if name not in surfaces:
            surfaces[name] = Surface(triangles[triangle_bodies == name], max(spacing, PROXY_SPACING_MM))
        signed, _ = surfaces[name].signed_distance(points[candidates])
        result[candidates[signed < tolerance]] = True
    return result


TOUCH_MM = .02


def _joint_samples(points, part_of, reference, parts, keep, to_model, tolerance, spacing):
    """Samples of several reference meshes on their faces against each other, inside the model: deep in it with a gap
    of up to the tolerance between the meshes (a peg in its socket), at any depth where the meshes touch."""
    result = np.zeros(len(points), bool)
    for depth, gap in ((tolerance, tolerance), (TOUCH_MM, TOUCH_MM)):
        chosen = np.flatnonzero(keep & ~result & (to_model < -depth))
        if len(chosen):
            result[chosen] = interface_samples(points[chosen], part_of[chosen], reference, parts, gap, spacing)
    return result


def max_location(points, deviation, keep, owners=None):
    """Where the largest deviation is: point, value and the owning triangle, whatever the cluster areas."""
    index = np.flatnonzero(keep)
    if not len(index):
        return None
    worst = index[int(np.argmax(np.abs(deviation[index])))]
    return {'at_mm': [round(float(v), 3) for v in points[worst]], 'deviation_mm': round(float(deviation[worst]), 4),
            **({'_triangle': int(owners[worst])} if owners is not None else {})}


def _components(points, spacing):
    """Labels of the connected groups of points (neighbours within 2.5 spacings)."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    from scipy.spatial import cKDTree
    pairs = cKDTree(points).query_pairs(2.5 * spacing, output_type='ndarray')
    graph = coo_matrix((np.ones(len(pairs)), (pairs[:, 0], pairs[:, 1])), shape=(len(points), len(points)))
    return connected_components(graph, directed=False)


def _segments(points, depth, threshold, spacing, max_extent, levels=6):
    """Member index arrays of compact deviation regions.

    A connected region wider than max_extent (a whole dome a little off, say) hides the local
    defects inside it; its samples at least twice as deep are grouped again, up to levels times,
    so a missing disk or a stray plate is reported on its own. Each region keeps the threshold
    at which it was found.
    """
    found = []
    if not len(points):
        return found
    count, labels = _components(points, spacing)
    for label in range(count):
        members = np.flatnonzero(labels == label)
        chosen = points[members]
        extent = float(np.linalg.norm(chosen.max(axis=0) - chosen.min(axis=0)))
        if extent > max_extent and levels > 0:
            deeper = members[depth[members] >= 2 * threshold]
            if len(deeper) >= 4:
                for sub, level in _segments(points[deeper], depth[deeper], 2 * threshold, spacing, max_extent,
                                            levels - 1):
                    found.append((deeper[sub], level))
                continue
        found.append((members, threshold))
    return found


def clusters(points, depth, area, spacing, kind, minimum_area, threshold, max_extent=SPLIT_EXTENT_MM):
    """Compact groups of flagged samples: (records, dropped count)."""
    records, dropped = [], 0
    for members, level in _segments(points, depth, threshold, spacing, max_extent):
        if len(members) * area < minimum_area:
            dropped += 1
            continue
        chosen = points[members]
        deepest = members[int(np.argmax(depth[members]))]
        records.append({'kind': kind, 'center_mm': [round(float(v), 2) for v in chosen.mean(axis=0)],
                        'bbox_mm': [[round(float(v), 2) for v in chosen.min(axis=0)],
                                    [round(float(v), 2) for v in chosen.max(axis=0)]],
                        'area_mm2': round(float(len(members) * area), 2),
                        'max_depth_mm': round(float(depth[deepest]), 3),
                        'mean_depth_mm': round(float(depth[members].mean()), 3),
                        'deepest_at_mm': [round(float(v), 2) for v in points[deepest]],
                        **({'threshold_mm': round(level, 4)} if level != threshold else {}),
                        'samples': int(len(members)), '_members': members})
    return records, dropped


METRICS = ('distance', 'normal', 'subtolerance', 'creases')
ALL_METRICS = METRICS + ('silhouettes',)
DEFAULT_METRICS = METRICS


def validate_metrics(metrics):
    if metrics is None:
        return set(DEFAULT_METRICS)
    if not isinstance(metrics, (list, tuple)) or any(m not in ALL_METRICS for m in metrics):
        raise ProgramError('INVALID_ARGUMENT', 'metrics is a list of ' + ', '.join(ALL_METRICS))
    return set(metrics) | {'distance'}


def validate_accept(items):
    """Accepted zones: zones (as exclude) with max_mm and reason; [] for None."""
    zones = validate_zones(items, 'accept')
    for zone, item in zip(zones, items or []):
        limit = item.get('max_mm') if isinstance(item, dict) else None
        if limit is not None and (isinstance(limit, bool) or not isinstance(limit, (int, float)) or limit < 0):
            raise ProgramError('INVALID_ARGUMENT', 'accept[].max_mm is a non-negative number')
        zone['max_mm'] = None if limit is None else float(limit)
        zone['reason'] = str(item.get('reason') or '') if isinstance(item, dict) else ''
    return zones


def compare_meshes(model, reference, tolerance_mm=.2, exclude=None, spacing_mm=None,
                   max_clusters=MAX_CLUSTERS, include=None, visible_only=False, ignore_interfaces=False, *,
                   metrics=None, normal_threshold_deg=8., crease_angle_deg=25., crease_step_mm=None,
                   accept=None, sections=None, reference_oriented=True, max_findings=12, reference_parts=None,
                   ignore_inside=False, every_cluster=False):
    """model: {'triangles' (N,3,3), 'body' (N,) names index, 'bodies' [names], 'normals' (N,3,3) of the faces at the
    corners, ...}; reference (M,3,3). With the normals the model is measured on its curved faces, not on the facets that
    show them (curved_mesh).

    Returns the deviation statistics both ways and the clusters beyond tolerance_mm; cluster
    records carry '_members' (sample indices) and '_side' for the caller to name components.
    visible_only leaves out samples hidden from every outside direction on either surface;
    ignore_interfaces leaves out model samples inside or within tolerance of another model body.
    max_location names the largest deviation of each direction, whatever the cluster areas.

    Beyond distances (metrics): 'normal' compares the surface orientation at every reference
    sample with the model face nearest to it and groups regions turned by more than
    normal_threshold_deg, even within the distance tolerance (ORIENTATION findings);
    'subtolerance' groups regions offset to one side by more than 0.3 tolerance but less than
    the tolerance (SUBTOL_SYSTEMATIC); 'creases' finds the creases of both surfaces on sections
    along X, Y and Z and reports how far each reference crease line is from the model's
    (CREASE_SHIFT, CREASE_MISSING, CREASE_EXTRA). accept zones leave the statistics, maximum and
    clusters like exclude, but are measured on their own against max_mm. sections compares
    profiles station by station (creases and slopes).

    reference_parts (an index per reference triangle) names the mesh each triangle came from (reference_set): their
    faces against each other are no surface of the whole, so samples there deep inside the model are left out and
    'references' tells how much of every mesh the model covers; ignore_inside leaves out every reference sample deep
    inside the model. every_cluster lists clusters of any area. What the facets of a curved reference explain, by the
    bend of the model's face under them, is taken off the sub-tolerance offsets (reference_facets).

    Nothing is tuned to one model size or mesh density: spacing_mm=None picks 0.35 mm (finer on
    small parts), every other length follows detail_scale_mm (the size of the compared region),
    and normals are interpolated over the facets of smooth surfaces, so a coarse low-poly
    reference does not read as turned faces.
    """
    if isinstance(tolerance_mm, bool) or not isinstance(tolerance_mm, (int, float)) or not 0 < tolerance_mm <= 50:
        raise ProgramError('INVALID_ARGUMENT', 'tolerance_mm must be a number in (0, 50]')
    if spacing_mm is not None and (isinstance(spacing_mm, bool) or not isinstance(spacing_mm, (int, float))
                                   or not .05 <= spacing_mm <= 10):
        raise ProgramError('INVALID_ARGUMENT', 'sample_spacing_mm must be a number in [0.05, 10]')
    for name, value, low, high in (('normal_threshold_deg', normal_threshold_deg, .5, 60),
                                   ('crease_angle_deg', crease_angle_deg, 5, 150)):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
            raise ProgramError('INVALID_ARGUMENT', f'{name} must be a number in [{low}, {high}]')
    wanted = validate_metrics(metrics)
    excluded_zones = validate_zones(exclude)
    zones = validate_zones(include, 'include')
    accepted_zones = validate_accept(accept)
    model_triangles = np.asarray(model['triangles'], float)
    reference = np.asarray(reference, float)
    if spacing_mm is None:
        spacing_mm = auto_spacing(model_triangles, reference)
    curved, parents, corner_normals = model_triangles, None, model.get('normals')
    if corner_normals is not None:
        curved, parents = curved_mesh.refine(model_triangles, corner_normals, float(np.clip(BENT_SHARE * tolerance_mm,
                                                                                            *BENT_MM)), model.get('body'))
    model_points, model_owner, model_area, model_spacing = sample_surface(curved, spacing_mm)
    if parents is not None:
        model_owner = parents[model_owner]
    reference_points, reference_owner, reference_area, reference_spacing = sample_surface(reference, spacing_mm, seed=11)
    names = np.asarray(model.get('bodies') or [])
    triangle_bodies = names[np.asarray(model['body'])] if len(names) and 'body' in model else None
    sample_bodies = triangle_bodies[model_owner] if triangle_bodies is not None else None
    keep_model = np.ones(len(model_points), bool)
    keep_reference = np.ones(len(reference_points), bool)
    zone_counts = []
    for zone in excluded_zones:
        on_model = zone_mask(model_points, zone, sample_bodies)
        on_reference = zone_mask(reference_points, zone)
        zone_counts.append({'label': zone['label'], 'kind': zone['kind'],
                            'excluded_model': int((keep_model & on_model).sum()),
                            'excluded_reference': int((keep_reference & on_reference).sum())})
        keep_model &= ~on_model
        keep_reference &= ~on_reference
    if zones:
        # Only these zones are compared: a region under review, a suspected detail.
        inside_model = np.zeros(len(model_points), bool)
        inside_reference = np.zeros(len(reference_points), bool)
        for zone in zones:
            inside_model |= zone_mask(model_points, zone, sample_bodies)
            inside_reference |= zone_mask(reference_points, zone)
        keep_model &= inside_model
        keep_reference &= inside_reference
    filters = {}
    if visible_only:
        seen_model = visible_samples(model_points, model_spacing)
        seen_reference = visible_samples(reference_points, reference_spacing)
        filters['hidden'] = {'model': int((keep_model & ~seen_model).sum()),
                             'reference': int((keep_reference & ~seen_reference).sum())}
        keep_model &= seen_model
        keep_reference &= seen_reference
    if ignore_interfaces and sample_bodies is not None:
        contact = interface_samples(model_points, sample_bodies, model_triangles, triangle_bodies, tolerance_mm,
                                    model_spacing)
        filters['interfaces'] = {'model': int((keep_model & contact).sum())}
        keep_model &= ~contact
    # The size of the compared region sets every length below (1 for regions of 40-160 mm).
    bounds = _crease_bounds(model_points[keep_model], reference_points[keep_reference])
    extent = float((bounds[1] - bounds[0]).max()) if bounds is not None else 0.
    scale = features.detail_scale(extent)
    proxy = PROXY_SPACING_MM * min(scale, 1.)
    model_surface = Surface(curved, max(model_spacing, proxy), parents=parents)
    reference_surface = Surface(reference, max(reference_spacing, proxy))
    to_reference, nearest_reference = reference_surface.signed_distance(model_points)
    to_model, nearest_model = model_surface.signed_distance(reference_points)
    part_of = None if reference_parts is None else np.asarray(reference_parts)[reference_owner]
    if ignore_inside or part_of is not None:
        inner = to_model < -tolerance_mm
        if not ignore_inside:
            inner = _joint_samples(reference_points, part_of, reference, np.asarray(reference_parts), keep_reference,
                                   to_model, tolerance_mm, reference_spacing)
        filters['inside_model'] = {'reference': int((keep_reference & inner).sum())}
        keep_reference &= ~inner
    # Accepted zones: intentional differences measured on their own, out of max and clusters.
    accepted = []
    for zone in accepted_zones:
        on_model = keep_model & zone_mask(model_points, zone, sample_bodies)
        on_reference = keep_reference & zone_mask(reference_points, zone)
        values = np.concatenate([np.abs(to_reference[on_model]), np.abs(to_model[on_reference])])
        record = {'label': zone['label'], **({'reason': zone['reason']} if zone['reason'] else {}),
                  'samples': int(len(values))}
        if len(values):
            record.update(max_mm=round(float(values.max()), 3), mean_mm=round(float(values.mean()), 3))
            if zone['max_mm'] is not None:
                record['allowed_max_mm'] = zone['max_mm']
                record['passed'] = bool(values.max() <= zone['max_mm'])
        accepted.append(record)
        keep_model &= ~on_model
        keep_reference &= ~on_reference
    outside = keep_model & (to_reference > tolerance_mm)
    missing = keep_reference & (to_model > tolerance_mm)
    minimum = 0. if every_cluster else max(4 * max(model_spacing, reference_spacing) ** 2, .05)
    extra, dropped_extra = clusters(model_points[outside], to_reference[outside], model_area, model_spacing,
                                    'MODEL_OUTSIDE_REFERENCE', minimum, tolerance_mm, SPLIT_EXTENT_MM * scale)
    absent, dropped_absent = clusters(reference_points[missing], to_model[missing], reference_area,
                                      reference_spacing, 'REFERENCE_NOT_COVERED', minimum, tolerance_mm,
                                      SPLIT_EXTENT_MM * scale)
    outside_index, missing_index = np.flatnonzero(outside), np.flatnonzero(missing)
    for record in extra:
        record['_triangles'] = model_owner[outside_index[record['_members']]]
    for record in absent:
        record['_triangles'] = nearest_model[missing_index[record['_members']]]
    # Depth weighs more than area: a missing 2 mm detail outranks a broad, shallow offset.
    found = sorted(extra + absent, key=lambda item: -item['max_depth_mm'] * math.sqrt(item['area_mm2']))
    within = (np.abs(to_reference[keep_model]) <= tolerance_mm).mean() if keep_model.any() else None
    locations = {'model_to_reference': max_location(model_points, to_reference, keep_model, model_owner),
                 'reference_to_model': max_location(reference_points, to_model, keep_reference, nearest_model)}
    result = {
        'tolerance_mm': tolerance_mm,
        'metrics': sorted(wanted),
        'sample_spacing_mm': {'model': round(model_spacing, 4), 'reference': round(reference_spacing, 4)},
        'detail_scale_mm': round(scale, 3),
        'samples': {'model': int(keep_model.sum()), 'reference': int(keep_reference.sum()),
                    'excluded': int((~keep_model).sum() + (~keep_reference).sum()),
                    **({'zones': zone_counts} if zone_counts else {}), **filters},
        'max_location': {key: value for key, value in locations.items() if value is not None},
        'model_to_reference': _statistics(to_reference[keep_model]),
        'reference_to_model': _statistics(to_model[keep_reference]),
        'within_tolerance_share': None if within is None else round(float(within), 4),
        'cluster_counts': {'MODEL_OUTSIDE_REFERENCE': len(extra), 'REFERENCE_NOT_COVERED': len(absent),
                           'dropped_below_area': dropped_extra + dropped_absent,
                           'listed': min(len(found), max_clusters)},
        'clusters': found[:max_clusters],
    }
    if accepted:
        result['accepted'] = accepted
    if part_of is not None:
        from .reference_set import coverage
        result['references'] = coverage(part_of, keep_reference, to_model, reference_area, tolerance_mm)
    reference_normals, _ = _normals(reference)
    model_normals, _ = _normals(model_triangles)
    spacing = max(model_spacing, reference_spacing)
    findings = []
    angles = None
    near = max(2. * tolerance_mm, 2. * scale)
    if 'normal' in wanted or 'subtolerance' in wanted:
        # Normals of the smooth surfaces behind both meshes: facets of a coarse STL turn by up to
        # 10-15 degrees between neighbours, which would read as turned faces. Creases sharper than
        # the smoothing limit keep their own normals on each side.
        smoothing = min(15., .6 * crease_angle_deg)
        sample_normals = reference_normals[reference_owner]
        nearest_normals = model_normals[nearest_model]
        close = np.flatnonzero(keep_reference & (np.abs(to_model) <= near))
        if len(close):
            low, high = bounds if bounds is not None else (reference_points.min(0), reference_points.max(0))
            margin = 2. * scale + near
            for triangles, owners, points, target in (
                    (reference, reference_owner[close], reference_points[close], sample_normals),
                    (model_triangles, nearest_model[close], reference_points[close], nearest_normals)):
                cropped, index = features.crop_triangles(triangles, low, high, margin)
                position = np.full(len(triangles), -1, dtype=np.int64)
                position[index] = np.arange(len(index))
                local = position[owners]
                inside = local >= 0
                if inside.any():
                    corners = features.corner_normals(cropped, smoothing)
                    target[close[inside]] = features.interpolate_normals(cropped, corners, local[inside],
                                                                         points[inside])
    if 'normal' in wanted or 'subtolerance' in wanted:
        # Every reference sample belongs to the model face nearest to it: CAD faces when the model
        # has them, else smooth patches of its mesh. A face is the unit a modeller can change.
        faces = model.get('faces')
        if faces is not None and len(faces) == len(model_triangles):
            bodies_index = np.asarray(model.get('body', np.zeros(len(model_triangles), int)))
            face_ids = np.unique(np.column_stack([bodies_index, np.asarray(faces)]), axis=0,
                                 return_inverse=True)[1].reshape(-1)
        else:
            face_ids = features.smooth_patches(model_triangles)
        # Smooth patches of the reference, split along its crease bands (sharp or rounded creases).
        patch = np.full(len(reference_points), -1, dtype=np.int64)
        compared = np.flatnonzero(keep_reference & (np.abs(to_model) <= near))
        if len(compared):
            patch[compared] = features.surface_patches(reference_points[compared], sample_normals[compared],
                                                       reference_spacing, band_radius_mm=scale)
        # Samples on a crease band belong to no patch: the crease metric judges them.
        sample_face = np.where(patch >= 0, face_ids[nearest_model] * (int(patch.max()) + 2) + patch + 1, -1)
    if 'normal' in wanted:
        # Orientation at every reference sample: its own face against the nearest model face.
        gate = keep_reference & (np.abs(to_model) <= near)
        dots = np.einsum('ij,ij->i', sample_normals, nearest_normals)
        if not reference_oriented:
            dots = np.abs(dots)
        angles = np.degrees(np.arccos(np.clip(dots, -1., 1.)))
        result['normal'] = {**normal_statistics(angles[gate], np.abs(to_model[gate]), tolerance_mm,
                                                normal_threshold_deg), 'smoothed_below_deg': smoothing}
        findings.extend(face_orientation(reference_points, reference_area, gate, sample_face, angles,
                                         sample_normals, nearest_normals, to_model, nearest_model, tolerance_mm,
                                         normal_threshold_deg, min_area_mm2=max(6. * scale ** 2, 50 * spacing ** 2),
                                         spacing=reference_spacing))
    if 'subtolerance' in wanted:
        # The facets of a curved reference stand off the surface they were made from: a model on the true surface is
        # not offset by that much.
        off = _reference_facets(model_triangles, corner_normals, nearest_model, reference, reference_points,
                                reference_owner, keep_reference & (np.abs(to_model) <= 2. * tolerance_mm),
                                crease_angle_deg, reference_oriented)
        errors = facet_error.summary(np.abs(off), np.ones(len(off)))
        if errors:
            result['reference_facets'] = errors
        beyond = to_model + off
        findings.extend(face_offsets(reference_points, reference_area, keep_reference, sample_face, beyond,
                                     nearest_model, tolerance_mm,
                                     min_area_mm2=max(20. * scale ** 2, 150 * spacing ** 2),
                                     spacing=reference_spacing))
    if 'creases' in wanted:
        crease_result = compare_creases(model_triangles, reference, model_points[keep_model],
                                        reference_points[keep_reference], crease_angle_deg, crease_step_mm,
                                        tolerance_mm, model_normals=model_normals,
                                        reference_normals=reference_normals, scale=scale,
                                        model_bodies=model.get('body'), reference_bodies=reference_parts,
                                        surfaces=(model_surface, reference_surface))
        if crease_result is not None:
            summary, crease_findings, crease_points = crease_result
            result['creases'] = summary
            for record in crease_findings:
                points = record.pop('_triangles_points', None)
                if points is not None and len(points):
                    record['_triangles'] = model_surface.signed_distance(np.asarray(points, float))[1]
                elif record['kind'] == 'CREASE_EXTRA':
                    centre = np.asarray([record['center_mm']], float)
                    record['_triangles'] = model_surface.signed_distance(centre)[1]
            findings.extend(crease_findings)
            result['_creases'] = crease_points
    if sections:
        result['sections'] = compare_sections(model_triangles, reference, sections, crease_angle_deg, scale,
                                              model_bodies=model.get('body'), reference_bodies=reference_parts)
    result['finding_counts'] = dict(Counter(item['kind'] for item in findings))
    result['findings'] = interleave_findings(findings, max_findings)
    field_points = reference_points[keep_reference]
    result['_field'] = features.voxel_field(field_points, to_model[keep_reference],
                                            None if angles is None else angles[keep_reference],
                                            voxel_mm=max(2. * scale, 4 * spacing))
    result['_model_samples'] = (model_points, to_reference, keep_model)
    result['_reference_samples'] = (reference_points, to_model, keep_reference,
                                    None if angles is None else angles)
    return result


def _reference_facets(model_triangles, normals, nearest, reference, points, owner, chosen, crease_deg, oriented):
    """(P,) how far (mm, along the outside of the model) the surface a reference was made from stands off its facets at the
    samples, 0 where not chosen. The bend of the model's face there tells it (normals at its corners): a flat face between
    two rounds has none, though its neighbours turn from it as those of a curve do; the neighbours only bound it
    (facet_errors)."""
    off = np.zeros(len(points))
    if normals is None:
        return off
    rises, sinks = facet_error.facet_errors(reference, crease_deg)
    chosen = np.flatnonzero(chosen & (np.maximum(rises, sinks)[owner] > 1e-4))
    if not len(chosen):
        return off
    faces, place = np.unique(nearest[chosen], return_inverse=True)
    bends = curved_mesh.bending(model_triangles[faces], np.asarray(normals, float)[faces])
    height = curved_mesh.stand_off(reference[owner[chosen]], points[chosen], bends[place.reshape(-1)], crease_deg)
    above, below = rises[owner[chosen]], sinks[owner[chosen]]
    if not oriented:
        above = below = np.maximum(above, below)
    off[chosen] = np.clip(height, -below, above)
    return off


FINDING_ORDER = ('ORIENTATION', 'CREASE_SHIFT', 'SUBTOL_SYSTEMATIC', 'CREASE_MISSING', 'DETAIL_MISMATCH',
                 'CREASE_EXTRA')


def _by_face(indices, sample_face):
    """Sample indices grouped by their model face: [(face, members)]; samples of face -1 are left out."""
    indices = indices[sample_face[indices] >= 0]
    if not len(indices):
        return []
    faces = sample_face[indices]
    order = np.argsort(faces, kind='stable')
    indices, faces = indices[order], faces[order]
    cuts = np.flatnonzero(np.diff(faces)) + 1
    return [(int(group_faces[0]), members) for members, group_faces in
            zip(np.split(indices, cuts), np.split(faces, cuts))]


MAX_TURN_DEG = 60.


def face_orientation(points, area_per_sample, gate, sample_face, angles, own_normals, model_normals, to_model,
                     nearest_model, tolerance, threshold, *, min_area_mm2, spacing):
    """Regions of the reference turned by more than threshold against the nearest model faces.

    Turned samples are joined to turned neighbours; samples on a crease band of the reference
    (sample_face -1) are left out, so regions end at creases and a flat stretch between two
    turned bevels keeps them apart. A region turned as a whole (ORIENTATION) gets the turn of
    the mean normals; an uneven one (ribs, steps, grooves, another curvature) is DETAIL_MISMATCH.
    A sample whose nearest model face turns away by more than MAX_TURN_DEG belongs to another
    surface (beside a moved edge the nearest face is the neighbouring one): distances and
    creases judge it, a turned-face region does not take it in.
    """
    found = []
    flagged = gate & (angles > threshold) & (angles <= MAX_TURN_DEG) & (sample_face >= 0)
    pieces = []
    for turned, area, extent in features.regions(points, flagged, spacing, area_per_sample,
                                                 min_area_mm2=min_area_mm2, min_width_mm=2.5 * spacing):
        # A region facing several ways (both bevels joined over the chest) splits by direction.
        labels = features.normal_clusters(own_normals[turned])
        if labels.max() == 0:
            pieces.append((turned, area))
            continue
        for label in np.unique(labels):
            subset = np.zeros(len(points), bool)
            subset[turned[labels == label]] = True
            pieces.extend((members, sub_area) for members, sub_area, _ in
                          features.regions(points, subset, spacing, area_per_sample, min_area_mm2=min_area_mm2,
                                           min_width_mm=2.5 * spacing))
    for turned, area in pieces:
        own, near = own_normals[turned], model_normals[turned]
        # How much of the smooth patches it lies on is turned: a whole face or a corner of it.
        patch = np.isin(sample_face, np.unique(sample_face[turned])) & gate
        share = len(turned) / max(int(patch.sum()), 1)
        record = {'kind': 'ORIENTATION', **features.describe_region(points, turned, area),
                  'patch_share_turned': round(share, 3),
                  'mean_angle_deg': round(float(angles[turned].mean()), 1),
                  'p95_angle_deg': round(float(np.percentile(angles[turned], 95)), 1),
                  'distance_mean_mm': round(float(np.abs(to_model[turned]).mean()), 3),
                  'within_tolerance_share': round(float((np.abs(to_model[turned]) <= tolerance).mean()), 3)}
        if features.normal_coherence(own) > .9 and features.normal_coherence(near) > .9:
            # One reference face against one model face: say how it is turned.
            record.update(features.tilt_hint(features.mean_normal(own), features.mean_normal(near)))
        else:
            record['kind'] = 'DETAIL_MISMATCH'
            record['hint'] = ('surface detail differs: the reference has steps, ribs, grooves or another curvature '
                              'over this model face (the angle varies across it)')
        record['_triangles'] = nearest_model[turned]
        # Beyond 30 degrees the region is another surface rather than a turned one: area decides.
        record['severity'] = (min(record['mean_angle_deg'], 30.) * math.sqrt(record['area_mm2']) *
                              (.5 + record['within_tolerance_share']))
        found.append(record)
    return found


def face_offsets(points, area_per_sample, keep, sample_face, to_model, nearest_model, tolerance, *, min_area_mm2,
                 spacing, lower_share=.3):
    """Regions offset to one side by more than lower_share tolerance, yet within the tolerance."""
    found = []
    lower = lower_share * tolerance
    for sign, label in ((1, 'model inside the reference (too small)'), (-1, 'model outside the reference (too big)')):
        flagged = keep & (sample_face >= 0) & (np.abs(to_model) <= tolerance) & (to_model * sign > lower)
        for members, area, extent in features.regions(points, flagged, spacing, area_per_sample,
                                                      min_area_mm2=min_area_mm2, min_width_mm=4 * spacing):
            mean = float(to_model[members].mean())
            record = {'kind': 'SUBTOL_SYSTEMATIC', **features.describe_region(points, members, area),
                      'mean_signed_mm': round(-mean, 3),
                      'hint': f'surface uniformly {abs(mean):.2f} mm off: {label}',
                      '_triangles': nearest_model[members]}
            record['severity'] = abs(mean) / tolerance * 10 * math.sqrt(area)
            found.append(record)
    return found


def interleave_findings(findings, limit):
    """The worst findings of every kind in turn, so one kind of many small items cannot hide another."""
    by_kind = {}
    for item in sorted(findings, key=lambda item: -item.get('severity', 0)):
        by_kind.setdefault(item['kind'], []).append(item)
    kinds = [kind for kind in FINDING_ORDER if kind in by_kind] + sorted(set(by_kind) - set(FINDING_ORDER))
    result = []
    while len(result) < limit and any(by_kind.values()):
        for kind in kinds:
            if by_kind[kind] and len(result) < limit:
                result.append(by_kind[kind].pop(0))
    return result


def normal_statistics(angles, distances, tolerance, threshold):
    if not len(angles):
        return None
    return {'mean_deg': round(float(angles.mean()), 2), 'p95_deg': round(float(np.percentile(angles, 95)), 2),
            'share_gt_threshold': round(float((angles > threshold).mean()), 4),
            'share_gt_15': round(float((angles > 15).mean()), 4),
            'share_within_tolerance_but_turned': round(float(((distances <= tolerance) & (angles > threshold)).mean()), 4),
            'threshold_deg': threshold}


def _crease_bounds(*point_sets):
    chosen = [p for p in point_sets if len(p)]
    if not chosen:
        return None
    every = np.vstack(chosen)
    return every.min(axis=0), every.max(axis=0)


def compare_creases(model_triangles, reference, model_points, reference_points, crease_angle_deg, step_mm,
                    tolerance_mm, *, model_normals=None, reference_normals=None, window_mm=None, scale=None,
                    model_bodies=None, reference_bodies=None, surfaces=None):
    """Crease lines of the reference against those of the model inside the compared region.

    scale (detail_scale of the region) sets the default step, the crease window (2 scale), the
    search radius and the shortest line worth reporting; step_mm only makes the sections denser.
    surfaces: (Surface of the model, Surface of the reference); a crease without a near partner
    is looked at on them before it counts as moved, missing or extra (mesh_features.on_both).
    """
    bounds = _crease_bounds(model_points, reference_points)
    if bounds is None:
        return None
    low, high = bounds
    extent = float((high - low).max())
    scale = scale or features.detail_scale(extent)
    step = step_mm or scale
    window_mm = window_mm or 2. * scale
    shared = dict(step_mm=step, min_turn_deg=crease_angle_deg, window_mm=window_mm)
    ref = features.crease_points(reference, low, high, normals=reference_normals, bodies=reference_bodies, **shared)
    # The model's bodies are read as one outer skin where they touch, as the reference shows them.
    mod = features.crease_points(model_triangles, low, high, normals=model_normals, bodies=model_bodies, **shared)
    # Creases of excluded regions (outside the kept samples) are not compared.
    for item, samples in ((ref, reference_points), (mod, model_points)):
        if len(item['point']) and len(samples):
            from scipy.spatial import cKDTree
            near, _ = cKDTree(samples).query(item['point'], distance_upper_bound=1.5 * scale + window_mm)
            keep = np.isfinite(near)
            for key in item:
                item[key] = item[key][keep]
    threshold = max(.3 * scale, .5 * tolerance_mm)
    shift, matched = features.match_creases(ref, mod, search_mm=max(3. * scale, 2 * tolerance_mm + scale))
    known = None
    if surfaces is not None and len(shift):
        far = np.flatnonzero(~(shift <= threshold))
        if len(far):
            same = far[features.on_both(ref, far, surfaces[0], threshold / 2, crease_angle_deg)]
            shift[same], matched[same] = 0., -1
    if surfaces is not None and len(mod['turn_deg']):
        known = np.zeros(len(mod['turn_deg']), bool)
        loose = np.setdiff1d(np.arange(len(known)), matched)
        if len(loose):
            known[loose] = features.on_both(mod, loose, surfaces[1], threshold / 2, crease_angle_deg)
    lines, extra, line_count, extra_count = features.crease_lines(ref, mod, shift, matched, step_mm=step,
                                                                  threshold_mm=threshold, known=known)
    found = np.isfinite(shift)
    summary = {'step_mm': round(step, 3), 'crease_angle_deg': crease_angle_deg, 'window_mm': window_mm,
               'reference_points': int(len(shift)), 'model_points': int(len(mod['turn_deg'])),
               'matched_share': round(float(found.mean()), 3) if len(shift) else None,
               'lines': line_count, 'extra_lines': extra_count, 'shift_threshold_mm': threshold}
    if found.any():
        summary.update(mean_shift_mm=round(float(shift[found].mean()), 3),
                       p95_shift_mm=round(float(np.percentile(shift[found], 95)), 3))
    summary['lines_by_status'] = dict(Counter(line['status'] for line in lines))
    findings = []
    for line in lines:
        if line['status'] == 'MATCHED':
            continue
        members = line.pop('_members')
        record = {'kind': 'CREASE_SHIFT' if line['status'] == 'SHIFTED' else 'CREASE_MISSING', **line,
                  '_triangles_points': ref['point'][members]}
        length = line['points'] * step
        shift_value = line.get('mean_shift_mm') or 0
        # A long line matched all along is a sure shift; short or patchy ones may be mismatches.
        record['severity'] = ((shift_value / max(tolerance_mm, .05) * 8 + (4 if line['status'] == 'MISSING' else 0)) *
                              math.sqrt(max(length / scale, 1.)) * max(line['matched_share'], .25) ** 2)
        findings.append(record)
    for line in lines:
        line.pop('_members', None)
    for item in extra:
        if item['points'] * step < 3 * scale:
            continue
        findings.append({'kind': 'CREASE_EXTRA', **item, 'severity': 2 * math.sqrt(item['points'] * step / scale),
                         'hint': 'a crease on the model with none near it on the reference'})
    return summary, findings, {'reference': ref, 'model': mod, 'shift': shift}


SECTION_KEYS = frozenset({'axis', 'from', 'to', 'step', 'offsets', 'zone', 'window_mm', 'min_turn_deg'})


def compare_sections(model_triangles, reference, spec, crease_angle_deg, scale=1., model_bodies=None,
                     reference_bodies=None):
    """Profiles of both meshes on planes of one axis: creases and straight runs station by station.

    Step and crease window default to 2 scale (detail_scale of the zone, else of the compared region).
    """
    if not isinstance(spec, dict) or spec.get('axis') not in AXES:
        raise ProgramError('INVALID_ARGUMENT', 'sections is {axis: X|Y|Z, from, to, step} or {axis, offsets: [...]}')
    unknown = set(spec) - SECTION_KEYS
    if unknown:
        raise ProgramError('INVALID_ARGUMENT', f'sections: unknown keys {sorted(unknown)}; '
                                               f'allowed {sorted(SECTION_KEYS)}')
    axis = spec['axis']
    zone = spec.get('zone')
    if zone is not None:
        (low, high), = validate_boxes([zone], 'sections.zone')
        scale = features.detail_scale(float((high - low).max()))
    else:
        low = high = None
    if 'offsets' in spec:
        offsets = [float(v) for v in spec['offsets']]
    else:
        try:
            start, stop, step = float(spec['from']), float(spec['to']), float(spec.get('step', 2. * scale))
        except (KeyError, TypeError, ValueError) as exc:
            raise ProgramError('INVALID_ARGUMENT', 'sections needs from, to and step (mm)') from exc
        if step <= 0 or stop < start:
            raise ProgramError('INVALID_ARGUMENT', 'sections: step > 0 and to >= from')
        offsets = list(np.arange(start, stop + step / 2, step))
    if not 1 <= len(offsets) <= 60:
        raise ProgramError('INVALID_ARGUMENT', 'sections: 1 to 60 stations')
    window = float(spec.get('window_mm', 2. * scale))
    min_turn = float(spec.get('min_turn_deg', crease_angle_deg))
    rows = []
    for offset in offsets:
        row = {'at': round(offset, 4)}
        for name, triangles, bodies in (('reference', reference, reference_bodies),
                                        ('model', model_triangles, model_bodies)):
            row[name] = section_features(triangles, axis, offset, low, high, window, min_turn, bodies=bodies)
        row['creases'] = _pair_creases(row['reference']['creases'], row['model']['creases'], 1.5 * window)
        rows.append(row)
    a, b = features.PLANE_AXES[axis]
    return {'axis': axis, 'plane_axes': [features.AXIS_NAMES[a], features.AXIS_NAMES[b]],
            'slope': f'd{features.AXIS_NAMES[b]}/d{features.AXIS_NAMES[a]}', 'window_mm': round(window, 3),
            'stations': rows}


def section_features(triangles, axis, offset, low=None, high=None, window=2., min_turn=25., max_runs=8, bodies=None):
    """Creases and straight runs of one section of a mesh (optionally inside a box); bodies (a label per triangle): a
    section across touching bodies is read on the outline of their union."""
    index = AXES.index(axis)
    a, b = features.PLANE_AXES[axis]
    tri = triangles
    labels = None if bodies is None else np.asarray(bodies)
    if low is not None:
        tri, kept = features.crop_triangles(triangles, low, high, margin=window)
        labels = None if labels is None else labels[kept]
    near = (tri[:, :, index].min(axis=1) <= offset) & (tri[:, :, index].max(axis=1) >= offset)
    loops = features.section_loops(tri[near], axis, offset, None, None if labels is None else labels[near])
    creases, runs = [], []
    for points, closed in loops:
        corners = features.polyline_corners(points, closed, min_turn_deg=min_turn, window_mm=window)
        for corner in corners:
            if low is not None and not _in_plane_box(corner['at'], low, high, a, b):
                continue
            creases.append({'at': [round(corner['at'][0], 3), round(corner['at'][1], 3)],
                            'turn_deg': round(corner['turn_deg'], 1),
                            '_before': corner['before'], '_after': corner['after']})
        for run in features.straight_runs(points, closed, corners, min_length_mm=window / 2):
            middle = [(p + q) / 2 for p, q in zip(run['from'], run['to'])]
            if low is not None and not _in_plane_box(middle, low, high, a, b):
                continue
            runs.append(run)
    runs.sort(key=lambda r: -r['length_mm'])
    return {'creases': creases, 'runs': runs[:max_runs]}


def _in_plane_box(uv, low, high, a, b):
    return low[a] - 1e-9 <= uv[0] <= high[a] + 1e-9 and low[b] - 1e-9 <= uv[1] <= high[b] + 1e-9


def _pair_creases(reference, model, search=3.):
    """Reference creases with the nearest model crease of the same turning sense and directions."""
    pairs = []
    limit = math.cos(math.radians(35))
    for item in reference:
        best = None
        for other in model:
            if np.sign(other['turn_deg']) != np.sign(item['turn_deg']):
                continue
            if (np.dot(item['_before'], other['_before']) < limit or
                    np.dot(item['_after'], other['_after']) < limit):
                continue
            distance = math.dist(item['at'], other['at'])
            if distance <= search and (best is None or distance < best[0]):
                best = (distance, other)
        pairs.append({'reference': item['at'], 'turn_deg': item['turn_deg'],
                      'model': best[1]['at'] if best else None,
                      'shift_mm': round(best[0], 3) if best else None,
                      'delta': [round(best[1]['at'][0] - item['at'][0], 3),
                                round(best[1]['at'][1] - item['at'][1], 3)] if best else None})
    for side in (reference, model):
        for item in side:
            item.pop('_before', None)
            item.pop('_after', None)
    return pairs


def triangle_deviation(model_triangles, reference, spacing=PROXY_SPACING_MM, with_angles=False,
                       reference_oriented=True):
    """Signed distance of every model triangle centre to the reference (for heat maps).

    with_angles also returns the angle between each model triangle and the nearest reference face.
    """
    reference = np.asarray(reference, float)
    model_triangles = np.asarray(model_triangles, float)
    surface = Surface(reference, spacing)
    signed, nearest = surface.signed_distance(model_triangles.mean(axis=1))
    if not with_angles:
        return signed
    normals, _ = _normals(model_triangles)
    dots = np.einsum('ij,ij->i', normals, surface.normals[nearest])
    if not reference_oriented:
        dots = np.abs(dots)
    return signed, np.degrees(np.arccos(np.clip(dots, -1., 1.)))


def _view_frame(points, view, size, margin=.06):
    (ax, sx), (ay, sy), _ = VIEW_AXES[view]
    flat = np.column_stack((points[:, AXES.index(ax)] * sx, points[:, AXES.index(ay)] * sy))
    low, high = flat.min(axis=0), flat.max(axis=0)
    scale = size * (1 - 2 * margin) / max(float((high - low).max()), 1e-9)
    left = (size - (high[0] - low[0]) * scale) / 2 - low[0] * scale
    top = (size + (high[1] - low[1]) * scale) / 2 + low[1] * scale
    return {'px_per_mm': scale, 'origin_px': [float(left), float(top)]}


def _project(points, view, frame):
    (ax, sx), (ay, sy), _ = VIEW_AXES[view]
    x = points[..., AXES.index(ax)] * sx
    y = points[..., AXES.index(ay)] * sy
    return np.stack([frame['origin_px'][0] + x * frame['px_per_mm'], frame['origin_px'][1] - y * frame['px_per_mm']],
                    axis=-1)


GREY = np.array([205., 205., 205.])


def _color(values, tolerance, span):
    """Two levels: a pale tint that grows up to the tolerance, then a colour that saturates at span.

    Red: model outside the reference, blue: model inside it. A broad offset below the tolerance
    is still visible as a tint instead of plain grey.
    """
    values = np.asarray(values, float)
    magnitude = np.abs(values)
    outside = (values > 0)[:, None]
    pale = np.where(outside, np.array([240., 165., 160.]), np.array([165., 175., 240.]))
    strong = np.where(outside, np.array([215., 25., 25.]), np.array([25., 55., 215.]))
    t1 = np.clip(magnitude / max(tolerance, 1e-9), 0, 1)[:, None]
    t2 = np.clip((magnitude - tolerance) / max(span - tolerance, 1e-9), 0, 1)[:, None]
    rgb = np.where(magnitude[:, None] <= tolerance, GREY + (pale - GREY) * t1, pale + (strong - pale) * t2)
    return np.clip(rgb, 0, 255).astype(np.uint8)


def _angle_color(angles, threshold):
    """Grey below half the threshold, yellow at the threshold, red at three thresholds."""
    angles = np.asarray(angles, float)
    yellow, red = np.array([240., 200., 40.]), np.array([210., 30., 30.])
    t1 = np.clip((angles - threshold / 2) / max(threshold / 2, 1e-9), 0, 1)[:, None]
    t2 = np.clip((angles - threshold) / max(2 * threshold, 1e-9), 0, 1)[:, None]
    rgb = np.where(angles[:, None] <= threshold, GREY + (yellow - GREY) * t1, yellow + (red - yellow) * t2)
    return np.clip(rgb, 0, 255).astype(np.uint8)


def _draw_shaded(triangles, colors, view, size, frame=None):
    """Triangles drawn back to front with a light from the viewer; returns (image, draw, frame)."""
    from PIL import Image, ImageDraw
    triangles = np.asarray(triangles, float)
    frame = frame or _view_frame(triangles.reshape(-1, 3), view, size)
    _, _, (az, sz) = VIEW_AXES[view]
    depth = triangles[:, :, AXES.index(az)].mean(axis=1) * sz
    order = np.argsort(-depth)                              # Far first: the look direction is +sz.
    pixels = _project(triangles[order], view, frame)
    normals, _ = _normals(triangles[order])
    light = np.clip(.55 + .45 * np.abs(normals[:, AXES.index(az)]), 0, 1)
    shaded = (np.asarray(colors)[order] * light[:, None]).astype(np.uint8)
    image = Image.new('RGB', (size, size), (255, 255, 255))
    draw = ImageDraw.Draw(image)
    for triangle, color in zip(pixels, shaded):
        draw.polygon([tuple(p) for p in triangle], fill=tuple(int(c) for c in color))
    return image, draw, frame


def _mark(draw, view, frame, items):
    for number, item in enumerate(items, 1):
        x, y = _project(np.asarray(item['center_mm'], float), view, frame)
        kind = item.get('kind', '')
        color = ((200, 30, 30) if kind == 'MODEL_OUTSIDE_REFERENCE' else (30, 60, 200)
                 if kind == 'REFERENCE_NOT_COVERED' else (150, 40, 170))
        draw.ellipse([x - 9, y - 9, x + 9, y + 9], outline=color, width=3)
        draw.text((x + 11, y - 7), str(item.get('number', number)), fill=color)


def heat_map(model_triangles, deviation, view, path, tolerance, span, clusters_=(), size=1000):
    """Model triangles drawn back to front, coloured by their deviation; clusters numbered."""
    image, draw, frame = _draw_shaded(model_triangles, _color(np.asarray(deviation, float), tolerance, span),
                                      view, size)
    _mark(draw, view, frame, clusters_)
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    image.save(path)
    return {'view': view, 'path': str(path), 'kind': 'deviation_heat_map', **frame,
            'legend': f'red: model outside the reference, blue: model inside it; grey to pale up to the '
                      f'{tolerance} mm tolerance, full colour at {span} mm; circles mark the numbered clusters'}


def angle_map(model_triangles, angles, view, path, threshold, findings=(), size=1000):
    """Model triangles coloured by the angle between their face and the nearest reference face."""
    image, draw, frame = _draw_shaded(model_triangles, _angle_color(angles, threshold), view, size)
    _mark(draw, view, frame, findings)
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    image.save(path)
    return {'view': view, 'path': str(path), 'kind': 'normal_angle_map', **frame,
            'legend': f'grey: faces turned less than {threshold / 2:g} deg from the reference, yellow at '
                      f'{threshold:g} deg, red from {3 * threshold:g} deg; marks: numbered findings'}


def crease_overlay(model_triangles, reference_points, model_points, view, path, size=1000):
    """Shaded model with the reference creases (blue) and the model creases (red) on top."""
    colors = np.tile(GREY, (len(model_triangles), 1)).astype(np.uint8)
    image, draw, frame = _draw_shaded(model_triangles, colors, view, size)
    for points, color, radius in ((reference_points, (40, 90, 220), 2.4), (model_points, (220, 40, 40), 1.4)):
        if not len(points):
            continue
        for x, y in _project(np.asarray(points, float), view, frame):
            draw.ellipse([x - radius, y - radius, x + radius, y + radius], fill=color)
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    image.save(path)
    return {'view': view, 'path': str(path), 'kind': 'crease_overlay', **frame,
            'legend': 'blue: creases of the reference, red: creases of the model, on the shaded model'}


def section_segments(triangles, origin, normal):
    """Segments (S, 2, 3) where a plane cuts a triangle soup."""
    triangles = np.asarray(triangles, float)
    normal = np.asarray(normal, float) / np.linalg.norm(normal)
    side = (triangles - np.asarray(origin, float)) @ normal          # (N, 3)
    # A vertex exactly on the plane counts as just above it: every crossing edge is cut once.
    side = np.where(np.abs(side) < 1e-9, 1e-9, side)
    crossing = (side.min(axis=1) < 0) & (side.max(axis=1) > 0)
    tri, d = triangles[crossing], side[crossing]
    segments = []
    for i, j in ((0, 1), (1, 2), (2, 0)):
        cut = (d[:, i] < 0) != (d[:, j] < 0)
        t = np.where(cut, d[:, i] / np.where(cut, d[:, i] - d[:, j], 1), 0)
        segments.append(np.where(cut[:, None], tri[:, i] + (tri[:, j] - tri[:, i]) * t[:, None], np.nan))
    points = np.stack(segments, axis=1)                               # (S, 3 edges, 3)
    valid = ~np.isnan(points[..., 0])
    ordered = np.array([row[mask][:2] for row, mask in zip(points, valid) if mask.sum() >= 2])
    return ordered.reshape(-1, 2, 3)


ZONE_SLACK_MM = 1e-6      # a section in a face of the zone box (a flat zone) stays inside it


def crop_to_box(triangles, low, high):
    """The triangles whose bounding box meets the box [low, high]: only they can cut a section inside it."""
    triangles = np.asarray(triangles, float).reshape(-1, 3, 3)
    keep = np.all((triangles.min(axis=1) <= high + ZONE_SLACK_MM) & (triangles.max(axis=1) >= low - ZONE_SLACK_MM),
                  axis=1)
    return triangles[keep]


def clip_segments(segments, low, high):
    """The parts of 3D segments (S, 2, 3) inside the box [low, high] (Liang-Barsky); empty pieces are dropped."""
    segments = np.asarray(segments, float).reshape(-1, 2, 3)
    if not len(segments):
        return segments
    low, high = np.asarray(low, float) - ZONE_SLACK_MM, np.asarray(high, float) + ZONE_SLACK_MM
    start, step = segments[:, 0], segments[:, 1] - segments[:, 0]
    enter, leave = np.zeros(len(segments)), np.ones(len(segments))
    for axis in range(3):
        along = step[:, axis]
        flat = np.abs(along) < 1e-12
        safe = np.where(flat, 1., along)
        a, b = (low[axis] - start[:, axis]) / safe, (high[axis] - start[:, axis]) / safe
        enter = np.where(flat, enter, np.maximum(enter, np.minimum(a, b)))
        leave = np.where(flat, leave, np.minimum(leave, np.maximum(a, b)))
        # A segment parallel to this slab is inside it or wholly out.
        leave = np.where(flat & ((start[:, axis] < low[axis]) | (start[:, axis] > high[axis])), -1., leave)
    keep = leave - enter > 1e-12
    return np.stack([start + step * enter[:, None], start + step * leave[:, None]], axis=1)[keep]


def box_section_bounds(low, high, origin, normal, u, v):
    """[[u, v] min, max] of the polygon where the plane cuts the box [low, high]; None when the plane misses it."""
    corners = np.array([[x, y, z] for x in (low[0], high[0]) for y in (low[1], high[1]) for z in (low[2], high[2])],
                       float)
    side = (corners - origin) @ (np.asarray(normal, float) / np.linalg.norm(normal))
    tolerance = ZONE_SLACK_MM
    points = [corners[i] for i in range(8) if abs(side[i]) <= tolerance]
    for i in range(8):
        for j in range(i + 1, 8):
            if bin(i ^ j).count('1') == 1 and ((side[i] < -tolerance < tolerance < side[j]) or
                                               (side[j] < -tolerance < tolerance < side[i])):
                points.append(corners[i] + (corners[j] - corners[i]) * (side[i] / (side[i] - side[j])))
    if not points:
        return None
    relative = np.asarray(points) - origin
    flat = np.stack([relative @ u, relative @ v], axis=1)
    return flat.min(axis=0), flat.max(axis=0)


def plane_basis(normal):
    normal = np.asarray(normal, float) / np.linalg.norm(normal)
    seed = np.eye(3)[int(np.argmin(np.abs(normal)))]
    u = np.cross(normal, seed)
    u /= np.linalg.norm(u)
    return u, np.cross(normal, u)


def section_compare(model_triangles, reference, plane, directory=None, size=1000, zone=None):
    """Plane section of the model bodies and the reference: polylines, deviation and an image. zone
    [[min x, y, z], [max x, y, z]] cuts both sections to that box and frames the image on it (D3: without it a
    section of a whole car body answered for the whole car)."""
    if not isinstance(plane, dict):
        raise ProgramError('INVALID_ARGUMENT', 'plane is {axis: X|Y|Z, offset_mm} or {origin, normal}')
    if 'axis' in plane:
        if plane['axis'] not in AXES or set(plane) - {'axis', 'offset_mm'}:
            raise ProgramError('INVALID_ARGUMENT', 'plane is {axis: X|Y|Z, offset_mm}')
        normal = np.eye(3)[AXES.index(plane['axis'])]
        origin = normal * float(plane.get('offset_mm', 0.))
        # Keep the familiar orientation: X sections drawn as Z right, Y up; Y as X, Z; Z as X, Y.
        u, v = {'X': (np.array([0, 0, -1.]), np.array([0, 1., 0])), 'Y': (np.array([1., 0, 0]), np.array([0, 0, -1.])),
                'Z': (np.array([1., 0, 0]), np.array([0, 1., 0]))}[plane['axis']]
    else:
        from .model_probe import plane_keys
        if plane_keys(plane) != {'origin', 'normal'}:
            raise ProgramError('INVALID_ARGUMENT', 'plane is {origin: [x, y, z], normal: [x, y, z]}')
        origin, normal = np.asarray(plane['origin'], float), np.asarray(plane['normal'], float)
        if np.linalg.norm(normal) < 1e-9:
            raise ProgramError('INVALID_ARGUMENT', 'plane.normal must be nonzero')
        u, v = plane_basis(normal)
    frame = None
    if zone is not None:
        (low, high), = validate_boxes([zone], 'zone')
        frame = box_section_bounds(low, high, origin, normal, u, v)
        if frame is None:
            raise ProgramError('INVALID_ARGUMENT', 'zone does not meet the section plane',
                               zone=[low.tolist(), high.tolist()])
        model = clip_segments(section_segments(crop_to_box(model_triangles, low, high), origin, normal), low, high)
        other = clip_segments(section_segments(crop_to_box(reference, low, high), origin, normal), low, high)
    else:
        model = section_segments(model_triangles, origin, normal)
        other = section_segments(reference, origin, normal)
    if not len(model) and not len(other):
        raise ProgramError('SECTION_EMPTY', 'The plane cuts neither the model nor the reference' +
                           (' inside the zone' if zone is not None else ''))

    def flat(segments):
        relative = segments - origin
        return np.stack([relative @ u, relative @ v], axis=-1)
    model2, other2 = flat(model), flat(other)
    result = {'plane': {'origin_mm': [round(float(x), 4) for x in origin],
                        'normal': [round(float(x), 6) for x in normal / np.linalg.norm(normal)],
                        'u': [round(float(x), 6) for x in u], 'v': [round(float(x), 6) for x in v]},
              'model_segments': int(len(model)), 'reference_segments': int(len(other))}
    if frame is not None:
        result['zone'] = {'min': [round(float(x), 4) for x in low], 'max': [round(float(x), 4) for x in high],
                          'frame_uv_mm': [[round(float(x), 3) for x in frame[0]], [round(float(x), 3) for x in frame[1]]],
                          'note': 'both sections are cut to the zone; the image shows the zone'}
    if len(model) and len(other):
        from scipy.spatial import cKDTree

        def dense(segments2, step=.05):
            pieces = []
            for a, b in segments2:
                n = max(1, int(np.ceil(np.linalg.norm(b - a) / step)))
                pieces.append(a + (b - a) * np.linspace(0, 1, n + 1)[:, None])
            return np.vstack(pieces)
        model_points, other_points = dense(model2), dense(other2)
        to_reference, _ = cKDTree(other_points).query(model_points)
        to_model, _ = cKDTree(model_points).query(other_points)
        result['model_to_reference'] = {'mean_mm': round(float(to_reference.mean()), 4),
                                        'max_mm': round(float(to_reference.max()), 4),
                                        'max_at_uv_mm': [round(float(x), 2) for x in model_points[np.argmax(to_reference)]]}
        result['reference_to_model'] = {'mean_mm': round(float(to_model.mean()), 4),
                                        'max_mm': round(float(to_model.max()), 4),
                                        'max_at_uv_mm': [round(float(x), 2) for x in other_points[np.argmax(to_model)]]}
    everything = np.vstack([p.reshape(-1, 2) for p in (model2, other2) if len(p)])
    low, high = everything.min(axis=0), everything.max(axis=0)
    result['bounds_uv_mm'] = [[round(float(x), 3) for x in low], [round(float(x), 3) for x in high]]
    if frame is not None:
        low, high = frame
    if directory is not None:
        from PIL import Image, ImageDraw
        target = Path(directory)
        if not target.is_absolute():
            raise ProgramError('INVALID_PATH', 'directory must be absolute')
        target.mkdir(parents=True, exist_ok=True)
        scale = size * .88 / max(float((high - low).max()), 1e-9)
        offset = np.array([(size - (high[0] - low[0]) * scale) / 2 - low[0] * scale,
                           (size + (high[1] - low[1]) * scale) / 2 + low[1] * scale])
        image = Image.new('RGB', (size, size), 'white')
        draw = ImageDraw.Draw(image)
        for segments, color, width in ((other2, (52, 120, 196), 3), (model2, (226, 74, 51), 1)):
            for a, b in segments:
                pa = (offset[0] + a[0] * scale, offset[1] - a[1] * scale)
                pb = (offset[0] + b[0] * scale, offset[1] - b[1] * scale)
                draw.line([pa, pb], fill=color, width=width)
        path = target / f'section_{uuid.uuid4().hex[:10]}.png'
        image.save(path)
        result['images'] = [{'view': 'section', 'path': str(path), 'kind': 'section_overlay',
                             'px_per_mm': scale, 'legend': 'blue: reference section, red: model section; '
                                                           'u right, v up'}]
    return result


def render_silhouette(triangles, view, path, size=1200):
    """Black silhouette of a mesh on white in an orthographic view; returns the pixel frame."""
    from PIL import Image, ImageDraw
    triangles = np.asarray(triangles, float)
    frame = _view_frame(triangles.reshape(-1, 3), view, size)
    pixels = _project(triangles, view, frame)
    image = Image.new('RGB', (size, size), (255, 255, 255))
    draw = ImageDraw.Draw(image)
    for triangle in pixels:
        draw.polygon([tuple(p) for p in triangle], fill=(0, 0, 0), outline=(0, 0, 0))
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    image.save(path)
    return frame
