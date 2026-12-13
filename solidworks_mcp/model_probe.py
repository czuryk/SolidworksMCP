"""probe_model: measure the built part, or its draft, in a frame of
your own: rays, height maps, plane sections and a difference map against a reference mesh. This module is pure
(frames, grids, triangles rasterised in a frame, summaries, images and files); the native rays and the
tessellation of the built bodies come from automation/model_probe.py.

A frame is {origin, u, v, w}: rays start on the plane origin + a*u + b*v and run along w (default u x v). The
depth of a surface is its distance along w from that plane; heights are measured back toward the plane
(height = -depth), so a recess is lower and a bump higher than its surroundings. The plane should lie in front of
the surfaces: a ray meets only what lies ahead of it, the reference mesh is clipped at the plane the same way.
"""

from __future__ import annotations

import json
import math
import uuid
from pathlib import Path

import numpy as np

from .shape_program import ProgramError

MODES = ('rays', 'height_map', 'sections', 'diff_reference')
SOURCES = ('native', 'draft')
MAX_RAYS_LISTED = 1000          # rays answered one by one (mode rays)
MAX_CELLS = 250_000             # grid nodes of a height map (one native ray each)
DEFAULT_CELLS = 200             # nodes along the longer side of the box when step_mm is not given
DEFAULT_TOLERANCE_MM = .1       # diff_reference: differences below this are agreement
MAX_POLYLINE_POINTS = 400       # points of one section polyline in the answer (all of them in the json file)
CHAIN_TOLERANCE_MM = 1e-4       # section segment ends this close are one point
MAX_REGIONS = 12
STEEP_COSINE = math.cos(math.radians(75))     # diff_reference: a model face steeper than this to w is counted


def _round(value, digits=4):
    if isinstance(value, (list, tuple, np.ndarray)):
        return [_round(v, digits) for v in value]
    if isinstance(value, (float, np.floating)):
        return None if not math.isfinite(float(value)) else round(float(value), digits)
    if isinstance(value, np.integer):
        return int(value)
    return value


def _vector(value, name, unit=True):
    try:
        vector = np.asarray(value, float).reshape(3)
    except (TypeError, ValueError):
        raise ProgramError('INVALID_ARGUMENT', f'{name} is [x, y, z]') from None
    if not np.all(np.isfinite(vector)):
        raise ProgramError('INVALID_ARGUMENT', f'{name} must be finite')
    if unit:
        length = float(np.linalg.norm(vector))
        if length < 1e-9:
            raise ProgramError('INVALID_ARGUMENT', f'{name} must be nonzero')
        vector = vector / length
    return vector


# ---------------------------------------------------------------------------------------------
# Rays, frames and grids
# ---------------------------------------------------------------------------------------------

def parse_rays(rays):
    """(origins, unit directions) of rays = [{origin, direction}, ...]."""
    if not isinstance(rays, list) or not 1 <= len(rays) <= MAX_RAYS_LISTED:
        raise ProgramError('INVALID_ARGUMENT', f'rays is a list of 1 to {MAX_RAYS_LISTED} '
                                               '{"origin": [x,y,z], "direction": [x,y,z]}')
    origins, directions = [], []
    for index, ray in enumerate(rays):
        if not isinstance(ray, dict) or set(ray) != {'origin', 'direction'}:
            raise ProgramError('INVALID_ARGUMENT', f'rays[{index}] is {{"origin": [x,y,z], "direction": [x,y,z]}}')
        origins.append(_vector(ray['origin'], f'rays[{index}].origin', unit=False).tolist())
        directions.append(_vector(ray['direction'], f'rays[{index}].direction').tolist())
    return origins, directions


def parse_frame(frame):
    """{origin, u, v, w} with u a unit vector, v made orthogonal to u, w a unit vector (default u x v) that leaves
    the plane of u and v."""
    if not isinstance(frame, dict) or not {'origin', 'u', 'v'} <= set(frame) or set(frame) - {'origin', 'u', 'v', 'w'}:
        raise ProgramError('INVALID_ARGUMENT', 'frame is {origin: [x,y,z], u: [x,y,z], v: [x,y,z], w: [x,y,z] '
                                               '(optional, default u x v)}: rays start on the plane origin + a*u + '
                                               'b*v and run along w')
    origin = _vector(frame['origin'], 'frame.origin', unit=False)
    u = _vector(frame['u'], 'frame.u')
    v = _vector(frame['v'], 'frame.v')
    v = v - u * float(u @ v)
    if np.linalg.norm(v) < 1e-6:
        raise ProgramError('INVALID_ARGUMENT', 'frame.v must not be parallel to frame.u')
    v = v / np.linalg.norm(v)
    normal = np.cross(u, v)
    w = normal if frame.get('w') is None else _vector(frame['w'], 'frame.w')
    if abs(float(w @ normal)) < .05:
        raise ProgramError('INVALID_ARGUMENT', 'frame.w must leave the plane of u and v (rays run along w)')
    return {'origin': origin, 'u': u, 'v': v, 'w': w}


def frame_record(frame):
    return {key: _round(frame[key], 6) for key in ('origin', 'u', 'v', 'w')}


def parse_grid(box, step_mm=None):
    """The grid nodes a0 + i*step along u and b0 + j*step along v inside box = [a0, a1, b0, b1]."""
    if not isinstance(box, (list, tuple)) or len(box) != 4:
        raise ProgramError('INVALID_ARGUMENT', 'box is [a0, a1, b0, b1]: mm along frame u and v')
    try:
        a0, a1, b0, b1 = (float(x) for x in box)
    except (TypeError, ValueError):
        raise ProgramError('INVALID_ARGUMENT', 'box is [a0, a1, b0, b1]: four numbers') from None
    if not (a1 >= a0 and b1 >= b0) or not all(map(math.isfinite, (a0, a1, b0, b1))):
        raise ProgramError('INVALID_ARGUMENT', 'box is [a0, a1, b0, b1] with a1 >= a0 and b1 >= b0')
    extent = max(a1 - a0, b1 - b0)
    step = float(step_mm) if step_mm is not None else extent / DEFAULT_CELLS
    if not step > 0:
        raise ProgramError('INVALID_ARGUMENT', 'step_mm must be positive (a box without area needs step_mm)')
    count_a = int(math.floor((a1 - a0) / step + 1e-9)) + 1
    count_b = int(math.floor((b1 - b0) / step + 1e-9)) + 1
    if count_a * count_b > MAX_CELLS:
        raise ProgramError('INVALID_ARGUMENT', f'{count_a} x {count_b} grid nodes: at most {MAX_CELLS}; use a larger '
                                               'step_mm or a smaller box', cells=[count_a, count_b])
    return {'a': a0 + step * np.arange(count_a), 'b': b0 + step * np.arange(count_b), 'step': step,
            'box': [a0, a1, b0, b1]}


def grid_record(grid):
    return {'cells': [len(grid['a']), len(grid['b'])], 'step_mm': _round(grid['step'], 6),
            'box': _round(grid['box'], 6), 'nodes': 'a0 + i*step along u, b0 + j*step along v; arrays are [j, i]'}


def grid_starts(frame, grid):
    """Model points of the grid nodes on the frame plane, row by row ([j, i] order flattened)."""
    aa, bb = np.meshgrid(grid['a'], grid['b'])
    return frame['origin'] + aa.reshape(-1, 1) * frame['u'] + bb.reshape(-1, 1) * frame['v']


def to_frame(points, frame):
    """(a, b, depth) of model points: point = origin + a*u + b*v + depth*w."""
    matrix = np.column_stack([frame['u'], frame['v'], frame['w']])
    points = np.asarray(points, float)
    return (points.reshape(-1, 3) - frame['origin']) @ np.linalg.inv(matrix).T


def from_frame(a, b, depth, frame):
    return frame['origin'] + a * frame['u'] + b * frame['v'] + depth * frame['w']


# ---------------------------------------------------------------------------------------------
# Triangles in a frame
# ---------------------------------------------------------------------------------------------

def clip_front(local):
    """The parts of triangles (N, 3, 3) in frame coordinates that lie at depth >= 0, as triangles."""
    local = np.asarray(local, float).reshape(-1, 3, 3)
    depth = local[:, :, 2]
    front = depth >= 0
    count = front.sum(axis=1)
    pieces = [local[count == 3]]
    for inside in (1, 2):
        rows = local[count == inside]
        if not len(rows):
            continue
        d = rows[:, :, 2]
        flags = d >= 0
        # The lone vertex: the one in front (one inside) or the one behind (two inside).
        lone = np.argmax(flags if inside == 1 else ~flags, axis=1)
        index = np.arange(len(rows))
        p0 = rows[index, lone]
        p1 = rows[index, (lone + 1) % 3]
        p2 = rows[index, (lone + 2) % 3]
        d0, d1, d2 = p0[:, 2:3], p1[:, 2:3], p2[:, 2:3]
        q1 = p0 + (p1 - p0) * (d0 / (d0 - d1))
        q2 = p0 + (p2 - p0) * (d0 / (d0 - d2))
        if inside == 1:
            pieces.append(np.stack([p0, q1, q2], axis=1))
        else:
            pieces.append(np.stack([q1, p1, p2], axis=1))
            pieces.append(np.stack([q1, p2, q2], axis=1))
    return np.concatenate(pieces) if pieces else np.zeros((0, 3, 3))


def rasterize_first(local, low, step, shape, max_cells=3_000_000):
    """(depth, triangle) on the grid nodes low + (i, j) * step of triangles (N, 3, 3) in frame coordinates (a, b,
    depth): the smallest depth at every node and the index of the triangle that gives it (NaN and -1 where none)."""
    depth = np.full(shape, np.inf)
    winner = np.full(shape, -1, dtype=np.int64)
    flat_depth, flat_winner = depth.reshape(-1), winner.reshape(-1)
    if len(local):
        uv = (local[:, :, :2] - np.asarray(low, float)) / step
        z = local[:, :, 2]
        umin = np.clip(np.ceil(uv[:, :, 0].min(axis=1)), 0, shape[1] - 1).astype(np.int64)
        umax = np.clip(np.floor(uv[:, :, 0].max(axis=1)), -1, shape[1] - 1).astype(np.int64)
        vmin = np.clip(np.ceil(uv[:, :, 1].min(axis=1)), 0, shape[0] - 1).astype(np.int64)
        vmax = np.clip(np.floor(uv[:, :, 1].max(axis=1)), -1, shape[0] - 1).astype(np.int64)
        counts = np.maximum(umax - umin + 1, 0) * np.maximum(vmax - vmin + 1, 0)
        order = np.flatnonzero(counts > 0)
        start = 0
        while start < len(order):
            cumulative = np.cumsum(counts[order[start:]])
            stop = start + max(1, int(np.searchsorted(cumulative, max_cells)))
            chunk = order[start:stop]
            start = stop
            n = counts[chunk]
            owner = np.repeat(chunk, n)
            index = np.arange(int(n.sum())) - np.repeat(np.cumsum(n) - n, n)
            width = (umax - umin + 1)[owner]
            cu = umin[owner] + index % width
            cv = vmin[owner] + index // width
            t = uv[owner]
            v0, v1, v2 = t[:, 0], t[:, 1], t[:, 2]
            d = (v1[:, 1] - v2[:, 1]) * (v0[:, 0] - v2[:, 0]) + (v2[:, 0] - v1[:, 0]) * (v0[:, 1] - v2[:, 1])
            good = np.abs(d) > 1e-12
            d = np.where(good, d, 1)
            l0 = ((v1[:, 1] - v2[:, 1]) * (cu - v2[:, 0]) + (v2[:, 0] - v1[:, 0]) * (cv - v2[:, 1])) / d
            l1 = ((v2[:, 1] - v0[:, 1]) * (cu - v2[:, 0]) + (v0[:, 0] - v2[:, 0]) * (cv - v2[:, 1])) / d
            l2 = 1 - l0 - l1
            inside = good & (l0 >= -1e-9) & (l1 >= -1e-9) & (l2 >= -1e-9)
            cells = (cv * shape[1] + cu)[inside]
            values = (l0 * z[owner, 0] + l1 * z[owner, 1] + l2 * z[owner, 2])[inside]
            triangles = owner[inside]
            # The nearest triangle of every node in this chunk, then against what earlier chunks found.
            ranked = np.lexsort((values, cells))
            cells, values, triangles = cells[ranked], values[ranked], triangles[ranked]
            first = np.ones(len(cells), bool)
            first[1:] = cells[1:] != cells[:-1]
            cells, values, triangles = cells[first], values[first], triangles[first]
            better = values < flat_depth[cells]
            flat_depth[cells[better]] = values[better]
            flat_winner[cells[better]] = triangles[better]
    depth[~np.isfinite(depth)] = np.nan
    return depth, winner


def mesh_depths(triangles, frame, grid):
    """(depth, normal) of the first surface of a triangle mesh at every grid node: the depth along w (NaN where
    none) and the unit normal of the facet there, in model coordinates (NaN where none). The mesh is seen as the
    native rays see a body: only what lies ahead of the frame plane."""
    shape = (len(grid['b']), len(grid['a']))
    nothing = np.full(shape, np.nan), np.full(shape + (3,), np.nan)
    triangles = np.asarray(triangles, float).reshape(-1, 3, 3)
    if not len(triangles):
        return nothing
    local = clip_front(to_frame(triangles.reshape(-1, 3), frame).reshape(-1, 3, 3))
    if not len(local):
        return nothing
    depth, winner = rasterize_first(local, (grid['a'][0], grid['b'][0]), grid['step'], shape)
    # Facet normals in model coordinates (the frame need not be orthonormal: w may be oblique).
    model = frame['origin'] + local @ np.column_stack([frame['u'], frame['v'], frame['w']]).T
    normals = np.cross(model[:, 1] - model[:, 0], model[:, 2] - model[:, 0])
    lengths = np.linalg.norm(normals, axis=1, keepdims=True)
    normals = np.divide(normals, lengths, out=np.full_like(normals, np.nan), where=lengths > 1e-12)
    normal = np.full(shape + (3,), np.nan)
    hit = winner >= 0
    normal[hit] = normals[winner[hit]]
    return depth, normal


def bodies_depths(meshes, frame, grid):
    """(depth, body index, normal) of the first surface over several named meshes [(name, triangles)]."""
    shape = (len(grid['b']), len(grid['a']))
    depth = np.full(shape, np.inf)
    body = np.full(shape, -1, dtype=np.int16)
    normal = np.full(shape + (3,), np.nan)
    for index, (_, triangles) in enumerate(meshes):
        candidate, facets = mesh_depths(triangles, frame, grid)
        better = np.isfinite(candidate) & (candidate < depth)
        depth[better] = candidate[better]
        body[better] = index
        normal[better] = facets[better]
    depth[~np.isfinite(depth)] = np.nan
    return depth, body, normal


# ---------------------------------------------------------------------------------------------
# Summaries
# ---------------------------------------------------------------------------------------------

def _stats(values):
    values = values[np.isfinite(values)]
    if not len(values):
        return None
    return {'min': _round(values.min()), 'max': _round(values.max()), 'mean': _round(values.mean())}


def _node(grid, a, b):
    i = int(round((float(a) - grid['a'][0]) / grid['step']))
    j = int(round((float(b) - grid['b'][0]) / grid['step']))
    inside = 0 <= i < len(grid['a']) and 0 <= j < len(grid['b'])
    return (i, j) if inside else None


def _regions(mask, grid, frame, depth, kind, values=None, normal_values=None):
    """Connected cells of mask as regions: area, extent along u and v, centre (a, b and model mm); max_mm and
    mean_mm of values, max_normal_mm of normal_values."""
    from scipy import ndimage
    labels, count = ndimage.label(mask)
    step = grid['step']
    aa, bb = np.meshgrid(grid['a'], grid['b'])
    found = []
    for label in range(1, count + 1):
        cells = labels == label
        n = int(cells.sum())
        if n < 2:
            continue
        ca, cb = aa[cells], bb[cells]
        centre = [float(ca.mean()), float(cb.mean())]
        d = depth[cells]
        d = d[np.isfinite(d)]
        record = {'kind': kind, 'area_mm2': _round(n * step * step, 3), 'cells': n,
                  'a': _round([ca.min(), ca.max()], 3), 'b': _round([cb.min(), cb.max()], 3),
                  'size_mm': _round([ca.max() - ca.min() + step, cb.max() - cb.min() + step], 3),
                  'centre_ab': _round(centre, 3),
                  'centre_mm': _round(from_frame(centre[0], centre[1], float(d.mean()) if len(d) else 0., frame), 3)}
        if cells[0].any() or cells[-1].any() or cells[:, 0].any() or cells[:, -1].any():
            record['at_box_edge'] = True        # it may go on beyond the box
        if len(d):
            record['depth_mm'] = _round([d.min(), d.max()])
        if values is not None:
            v = np.abs(values[cells])
            record['max_mm'] = _round(v.max())
            record['mean_mm'] = _round(v.mean())
        if normal_values is not None:
            record['max_normal_mm'] = _round(np.abs(normal_values[cells]).max())
        found.append(record)
    found.sort(key=lambda item: -(item['area_mm2'] * (item.get('max_normal_mm') or item.get('max_mm') or 1)))
    return found


BASES = ('plane', 'quadratic')


def _unscaled(scaled, centre, scale):
    """Coefficients of h in a and b from those in x = (a - ca) / s and y = (b - cb) / s."""
    k = list(scaled) + [0.] * (6 - len(scaled))
    p, (ca, cb) = 1. / scale, centre
    c3, c4, c5 = k[3] * p * p, k[4] * p * p, k[5] * p * p
    c1 = k[1] * p - 2 * c3 * ca - c4 * cb
    c2 = k[2] * p - c4 * ca - 2 * c5 * cb
    c0 = k[0] - k[1] * p * ca - k[2] * p * cb + c3 * ca * ca + c4 * ca * cb + c5 * cb * cb
    return np.array([c0, c1, c2, c3, c4, c5][:len(scaled)])


def base_surface(aa, bb, height, kind='plane', rounds=5, keep_share=.5):
    """The robust base of the heights: the plane h = c0 + c1 a + c2 b, or with kind='quadratic' also c3 a^2 + c4 a b
    + c5 b^2 for a face curved within the box. Least trimmed squares: each round fits the keep_share of the nodes
    nearest to the last fit, so a recess or bump that covers less than half of the box does not tilt or bend it.
    (coefficients in a and b, the base on the grid). The fit runs in centred, scaled coordinates (well conditioned
    for the squares); the coefficients are given back in a and b."""
    if kind not in BASES:
        raise ProgramError('INVALID_ARGUMENT', 'base is plane or quadratic')
    terms = 3 if kind == 'plane' else 6
    valid = np.isfinite(height)
    a, b, h = aa[valid], bb[valid], height[valid]
    centre = ((float(np.min(aa)) + float(np.max(aa))) / 2., (float(np.min(bb)) + float(np.max(bb))) / 2.)
    scale = max(float(np.ptp(aa)), float(np.ptp(bb)), 1e-9) / 2.

    def design(x, y):
        x, y = (x - centre[0]) / scale, (y - centre[1]) / scale
        columns = [np.ones_like(x), x, y] + ([x * x, x * y, y * y] if terms == 6 else [])
        return np.column_stack(columns)
    scaled = np.zeros(terms)
    scaled[0] = float(np.median(h)) if len(h) else 0.
    keep = np.ones(len(h), bool)
    for _ in range(rounds):
        if keep.sum() < terms:
            break
        scaled = np.linalg.lstsq(design(a[keep], b[keep]), h[keep], rcond=None)[0]
        residual = np.abs(h - design(a, b) @ scaled)
        keep = residual <= np.quantile(residual, keep_share) + 1e-9
    fitted = (design(aa.ravel(), bb.ravel()) @ scaled).reshape(np.shape(aa))
    return _unscaled(scaled, centre, scale), fitted


def base_plane(aa, bb, height, rounds=5):
    """Plane h = c0 + c1 a + c2 b through the larger half of the nodes nearest to it (least trimmed squares): a
    recess or bump that covers less than half of the box does not tilt it."""
    return base_surface(aa, bb, height, 'plane', rounds)[0]


def base_radii(coefficients, at, half_extent, threshold, toward=1.):
    """Principal radii (mm) of a quadratic base h(a, b) at the point at = (a, b), with their directions in (a, b).

    The base is a Monge patch: the shape operator is the inverse of the first fundamental form times the second.
    toward is +1 when h grows toward the eye (the frame plane), -1 when it grows away. A radius is positive where the
    base bulges toward the eye (a crest), negative where it hollows away (a trough), None where its sag over
    half_extent stays within threshold (flat in that direction)."""
    c0, c1, c2, c3, c4, c5 = (float(c) * toward for c in coefficients)
    a, b = at
    fa, fb = c1 + 2 * c3 * a + c4 * b, c2 + c4 * a + 2 * c5 * b
    first = np.array([[1 + fa * fa, fa * fb], [fa * fb, 1 + fb * fb]])
    second = np.array([[2 * c3, c4], [c4, 2 * c5]]) / math.sqrt(1 + fa * fa + fb * fb)
    values, vectors = np.linalg.eig(np.linalg.solve(first, second))
    found = []
    for index in np.argsort(-np.abs(values.real)):
        kappa = float(values.real[index])
        vector = vectors[:, index].real
        vector = vector / (np.linalg.norm(vector) or 1.)
        if vector[np.argmax(np.abs(vector))] < 0:
            vector = -vector
        flat = abs(kappa) * half_extent * half_extent / 2. <= threshold
        found.append({'radius_mm': None if flat else _round(-1. / kappa, 3), 'direction_ab': _round(vector, 4)})
    return found


def quadratic_formula(coefficients, height, names=('a', 'b'), factor=1., digits=(4, 5, 6)):
    c = [factor * float(value) for value in coefficients]
    first, second = names
    return (f'{height} = {c[0]:.{digits[0]}f} + {c[1]:.{digits[1]}f}*{first} + {c[2]:.{digits[1]}f}*{second} + '
            f'{c[3]:.{digits[2]}f}*{first}^2 + {c[4]:.{digits[2]}f}*{first}*{second} + {c[5]:.{digits[2]}f}*{second}^2')


def quadratic_base_record(coefficients, grid, frame, threshold):
    """base_surface of a height map: the depth formula, the tilt and the principal radii at the box centre. Radii
    only when w is the normal of the frame plane: along an oblique w the heights are not distances to the plane."""
    centre = ((grid['box'][0] + grid['box'][1]) / 2., (grid['box'][2] + grid['box'][3]) / 2.)
    c = [float(value) for value in coefficients]
    fa, fb = c[1] + 2 * c[3] * centre[0] + c[4] * centre[1], c[2] + c[4] * centre[0] + 2 * c[5] * centre[1]
    record = {'kind': 'quadratic', 'depth_formula': quadratic_formula(c, 'depth', factor=-1.),
              'at_ab': _round(list(centre), 4), 'tilt_deg': _round(math.degrees(math.atan(math.hypot(fa, fb))), 3)}
    normal = np.cross(frame['u'], frame['v'])
    if abs(float(np.asarray(frame['w'], float) @ normal)) > .999:
        half = max(grid['box'][1] - grid['box'][0], grid['box'][3] - grid['box'][2]) / 2.
        record['radii'] = base_radii(c, centre, half, threshold)
        record['radius_rule'] = ('at at_ab: positive where the base bulges toward the frame plane (a crest), negative '
                                 'where it hollows away; null where it sags less than the threshold over the box')
    else:
        record['radii_note'] = 'w is oblique to the frame plane: no radii'
    return record


def height_summary(depth, grid, frame, threshold_mm=None, points=None, bodies=None, body=None, base='plane'):
    """Depths, the robust base of the heights (a plane, or a quadratic over a curved face) and the recesses and
    bumps from it, values at points."""
    from . import mesh_features as features
    valid = np.isfinite(depth)
    result = {'coverage': _round(float(valid.mean()), 4), 'nodes_hit': int(valid.sum()), 'nodes': int(depth.size),
              'depth_mm': _stats(depth)}
    if not valid.any():
        return result
    height = -depth
    aa, bb = np.meshgrid(grid['a'], grid['b'])
    coefficients, fitted = base_surface(aa, bb, height, base)
    residual = height - fitted
    extent = max(grid['box'][1] - grid['box'][0], grid['box'][3] - grid['box'][2], grid['step'])
    threshold = float(threshold_mm) if threshold_mm else .2 * features.detail_scale(extent)
    if base == 'plane':
        plane = coefficients
        result['base_plane'] = {'depth_formula': f'depth = {-plane[0]:.4f} + {-plane[1]:.5f}*a + {-plane[2]:.5f}*b',
                                'tilt_deg': _round(math.degrees(math.atan(math.hypot(plane[1], plane[2]))), 3)}
    else:
        result['base_surface'] = quadratic_base_record(coefficients, grid, frame, threshold)
    found = (_regions(valid & (residual < -threshold), grid, frame, depth, 'RECESS', residual) +
             _regions(valid & (residual > threshold), grid, frame, depth, 'BUMP', residual))
    found.sort(key=lambda item: -(item['area_mm2'] * (item.get('max_mm') or 1)))
    result['features'] = found[:MAX_REGIONS]
    shape = 'plane' if base == 'plane' else 'quadratic'
    result['feature_rule'] = (f'nodes more than {threshold:g} mm from the robust base {shape} of the heights, '
                              f'joined to neighbours; max_mm is the largest distance from that {shape}; at_box_edge: '
                              'the region reaches the edge of the box')
    if bodies is not None and body is not None:
        counts = {name: int((body == index).sum()) for index, name in enumerate(bodies)}
        result['first_body_nodes'] = {name: n for name, n in counts.items() if n}
    if points:
        samples = []
        for point in list(points)[:64]:
            if not isinstance(point, (list, tuple)) or len(point) != 2:
                raise ProgramError('INVALID_ARGUMENT', 'points are [a, b] pairs in the frame')
            node = _node(grid, point[0], point[1])
            record = {'at': _round(list(point), 4)}
            if node is not None and np.isfinite(depth[node[1], node[0]]):
                i, j = node
                record.update(node_ab=_round([grid['a'][i], grid['b'][j]], 4), depth_mm=_round(depth[j, i]),
                              point_mm=_round(from_frame(grid['a'][i], grid['b'][j], depth[j, i], frame)))
                if bodies is not None and body is not None and body[j, i] >= 0:
                    record['body'] = bodies[int(body[j, i])]
            else:
                record['depth_mm'] = None
            samples.append(record)
        result['points'] = samples
    result['_residual'], result['_threshold'] = residual, threshold
    return result


def _worst(values, mask, grid, frame, model_depth):
    """The node of mask with the largest |value|: its place and value."""
    worst = int(np.nanargmax(np.where(mask, np.abs(values), -1)))
    j, i = np.unravel_index(worst, values.shape)
    return {'ab': _round([grid['a'][i], grid['b'][j]], 4), 'value_mm': _round(values[j, i]),
            'model_mm': _round(from_frame(grid['a'][i], grid['b'][j], model_depth[j, i], frame))}


def diff_summary(model_depth, reference_depth, grid, frame, tolerance_mm=None, model_normal=None):
    """Model height minus reference height on one grid: statistics where both are seen, regions beyond tolerance
    and regions seen by one side only.

    The difference runs along w. Where the model face is steep to w (a wall or a silhouette seen at a grazing
    angle) a small sideways offset reads long along w: the draft of a smooth loft against the STL of the built one
    differed by 0.25 mm along w at its silhouette, 0.028 mm at the 95th percentile (6.42 MCP check). The tolerance
    and the regions therefore take the normal distance: the difference times the cosine between w and the normal
    of the model face (model_normal; 1 where it is unknown)."""
    tolerance = float(tolerance_mm or DEFAULT_TOLERANCE_MM)
    model, reference = np.isfinite(model_depth), np.isfinite(reference_depth)
    both = model & reference
    difference = np.where(both, reference_depth - model_depth, np.nan)
    facing = np.ones(model_depth.shape)
    if model_normal is not None:
        cosine = np.abs(np.asarray(model_normal, float) @ np.asarray(frame['w'], float))
        facing = np.where(np.isfinite(cosine), np.minimum(cosine, 1.), 1.)
    normal_difference = difference * facing
    result = {'tolerance_mm': tolerance,
              'coverage': {'nodes': int(model_depth.size), 'both': int(both.sum()),
                           'model_only': int((model & ~reference).sum()),
                           'reference_only': int((reference & ~model).sum()),
                           'neither': int((~model & ~reference).sum())},
              'sign': 'difference = model height - reference height along w: positive where the model stands out of '
                      'the reference toward the frame plane, negative where it lies under it; normal_mm is that '
                      'difference times the cosine between w and the model face'}
    if both.any():
        values = difference[both]
        absolute = np.abs(values)
        result['difference_mm'] = {
            'mean': _round(values.mean()), 'mean_abs': _round(absolute.mean()),
            'rms': _round(math.sqrt(float((values ** 2).mean()))), 'p95_abs': _round(np.percentile(absolute, 95)),
            'max_abs': _round(absolute.max()), 'max_at': _worst(difference, both, grid, frame, model_depth)}
        normal = np.abs(normal_difference[both])
        result['normal_mm'] = {
            'mean_abs': _round(normal.mean()), 'p95_abs': _round(np.percentile(normal, 95)),
            'max_abs': _round(normal.max()), 'within_tolerance_share': _round(float((normal <= tolerance).mean())),
            'max_at': _worst(normal_difference, both, grid, frame, model_depth),
            'steep_nodes': int((facing[both] < STEEP_COSINE).sum())}
    regions = (_regions(both & (normal_difference > tolerance), grid, frame, model_depth, 'MODEL_ABOVE', difference,
                        normal_difference) +
               _regions(both & (normal_difference < -tolerance), grid, frame, model_depth, 'MODEL_BELOW', difference,
                        normal_difference) +
               _regions(model & ~reference, grid, frame, model_depth, 'MODEL_ONLY') +
               _regions(reference & ~model, grid, frame, reference_depth, 'REFERENCE_ONLY'))
    result['regions_found'] = len(regions)
    result['regions'] = regions[:MAX_REGIONS]
    result['region_rule'] = (f'MODEL_ABOVE / MODEL_BELOW: neighbouring nodes whose surfaces lie more than {tolerance:g} '
                             'mm apart along the normal (max_mm along w, max_normal_mm along the normal); '
                             'MODEL_ONLY / REFERENCE_ONLY: nodes only one side covers (an outline that differs)')
    result['_difference'], result['_normal_difference'] = difference, normal_difference
    return result


# ---------------------------------------------------------------------------------------------
# Sections
# ---------------------------------------------------------------------------------------------

def plane_keys(plane):
    """The keys of a plane object the caller chose. offset_mm 0 is the declared default, which a client may fill in
    beside origin and normal (the Claude desktop app bridge does): it does not make {origin, normal} ambiguous."""
    keys = set(plane)
    if 'axis' not in plane and plane.get('offset_mm') in (0, None) and not isinstance(plane.get('offset_mm'), bool):
        keys.discard('offset_mm')
    return keys


def parse_plane(plane):
    """(origin, normal, u, v) of {axis, offset_mm} (u, v as section_reference draws them) or {origin, normal}."""
    from .mesh_compare import plane_basis
    from .shape_program import AXES
    if not isinstance(plane, dict):
        raise ProgramError('INVALID_ARGUMENT', 'plane is {axis: X|Y|Z, offset_mm} or {origin, normal}')
    if 'axis' in plane:
        if plane['axis'] not in AXES or set(plane) - {'axis', 'offset_mm'}:
            raise ProgramError('INVALID_ARGUMENT', 'plane is {axis: X|Y|Z, offset_mm}')
        normal = np.eye(3)[AXES.index(plane['axis'])]
        origin = normal * float(plane.get('offset_mm', 0.))
        u, v = {'X': ((0, 0, -1.), (0, 1., 0)), 'Y': ((1., 0, 0), (0, 0, -1.)),
                'Z': ((1., 0, 0), (0, 1., 0))}[plane['axis']]
        return origin, normal, np.asarray(u), np.asarray(v)
    if plane_keys(plane) != {'origin', 'normal'}:
        raise ProgramError('INVALID_ARGUMENT', 'plane is {origin: [x, y, z], normal: [x, y, z]}')
    origin = _vector(plane['origin'], 'plane.origin', unit=False)
    normal = _vector(plane['normal'], 'plane.normal')
    u, v = plane_basis(normal)
    return origin, normal, u, v


def section_segments_uv(triangles, origin, normal, u, v):
    """Oriented segments (S, 2, 2) in plane coordinates where the plane cuts a closed oriented mesh: the solid lies
    on the left, so an outer loop runs counter-clockwise and a hole clockwise."""
    triangles = np.asarray(triangles, float).reshape(-1, 3, 3)
    side = (triangles - origin) @ normal
    side = np.where(np.abs(side) < 1e-9, 1e-9, side)
    crossing = (side.min(axis=1) < 0) & (side.max(axis=1) > 0)
    if not crossing.any():
        return np.zeros((0, 2, 2))
    tri, d = triangles[crossing], side[crossing]
    face_normal = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    points = []
    for i, j in ((0, 1), (1, 2), (2, 0)):
        cut = (d[:, i] < 0) != (d[:, j] < 0)
        t = np.where(cut, d[:, i] / np.where(cut, d[:, i] - d[:, j], 1), 0)
        points.append(np.where(cut[:, None], tri[:, i] + (tri[:, j] - tri[:, i]) * t[:, None], np.nan))
    stacked = np.stack(points, axis=1)
    valid = ~np.isnan(stacked[..., 0])
    ok = valid.sum(axis=1) >= 2
    stacked, valid, face_normal = stacked[ok], valid[ok], face_normal[ok]
    order = np.argsort(~valid, axis=1, kind='stable')[:, :2]
    rows = np.arange(len(stacked))[:, None]
    ends3 = stacked[rows, order] - origin
    ends = np.stack([ends3 @ u, ends3 @ v], axis=-1)
    direction = ends[:, 1] - ends[:, 0]
    outward = np.stack([face_normal @ u, face_normal @ v], axis=-1)
    flip = (direction[:, 1] * outward[:, 0] - direction[:, 0] * outward[:, 1]) < 0
    ends[flip] = ends[flip][:, ::-1]
    return ends[np.linalg.norm(ends[:, 1] - ends[:, 0], axis=1) > 1e-9]


def _simplify2d(points, tolerance):
    from .reference_probe import _simplify3d
    padded = np.column_stack([points, np.zeros(len(points))])
    return _simplify3d(padded, tolerance)[:, :2]


def clip_segments(segments, window):
    """The parts of segments (S, 2, 2) in plane coordinates inside window = (u0, u1, v0,
    v1) (Liang-Barsky); a loop cut by the window becomes open polylines."""
    if len(segments) == 0:
        return segments
    u0, u1, v0, v1 = window
    start, delta = segments[:, 0], segments[:, 1] - segments[:, 0]
    low, high = np.zeros(len(segments)), np.ones(len(segments))
    keep = np.ones(len(segments), bool)
    for p, q in ((-delta[:, 0], start[:, 0] - u0), (delta[:, 0], u1 - start[:, 0]),
                 (-delta[:, 1], start[:, 1] - v0), (delta[:, 1], v1 - start[:, 1])):
        parallel = np.abs(p) < 1e-15
        keep &= ~(parallel & (q < 0))
        with np.errstate(divide='ignore', invalid='ignore'):
            ratio = np.where(parallel, 0., q / np.where(parallel, 1., p))
        entering = ~parallel & (p < 0)
        leaving = ~parallel & (p > 0)
        low = np.where(entering, np.maximum(low, ratio), low)
        high = np.where(leaving, np.minimum(high, ratio), high)
    keep &= low < high
    clipped = np.stack([start + delta * low[:, None], start + delta * high[:, None]], axis=1)[keep]
    return clipped[np.linalg.norm(clipped[:, 1] - clipped[:, 0], axis=1) > 1e-9]


def section_polylines(meshes, origin, normal, u, v, tolerance_mm=.005, window=None):
    """Per body: closed and open polylines of the plane section, outer loops and holes, lengths and areas; window
    (u0, u1, v0, v1) mm in the plane keeps only what lies inside it."""
    from .mesh_features import chain_segments, polyline_length
    bodies, full = [], []
    for name, triangles in meshes:
        segments = section_segments_uv(triangles, origin, normal, u, v)
        if window is not None:
            segments = clip_segments(segments, window)
        lines, raw = [], []
        for points, closed in chain_segments(segments, tolerance=CHAIN_TOLERANCE_MM):
            area = None
            if closed and len(points) >= 3:
                x, y = points[:, 0], points[:, 1]
                area = .5 * float(np.sum(x * np.roll(y, -1) - np.roll(x, -1) * y))
            ring = np.vstack([points, points[:1]]) if closed else points
            simple = _simplify2d(ring, tolerance_mm)
            if len(simple) > MAX_POLYLINE_POINTS:
                simple = _simplify2d(ring, tolerance_mm * len(simple) / MAX_POLYLINE_POINTS * 4)
            record = {'closed': bool(closed), 'length_mm': _round(polyline_length(points, closed), 4),
                      'points': int(len(points)),
                      'bounds_uv': [_round(points.min(axis=0), 4), _round(points.max(axis=0), 4)]}
            if area is not None:
                record.update(area_mm2=_round(abs(area), 4), role='outer' if area > 0 else 'hole')
            record['uv'] = _round(simple, 4)
            lines.append(record)
            raw.append({'closed': bool(closed), 'uv': _round(points, 6),
                        'xyz': _round(origin + points[:, :1] * u + points[:, 1:2] * v, 6)})
        if lines:
            bodies.append({'body': name, 'segments': int(len(segments)), 'polylines': lines})
            full.append({'body': name, 'polylines': raw})
    return bodies, full


# ---------------------------------------------------------------------------------------------
# Files and images
# ---------------------------------------------------------------------------------------------

def target_directory(directory, default):
    target = Path(directory) if directory is not None else Path(default)
    if not target.is_absolute():
        raise ProgramError('INVALID_PATH', 'directory must be absolute')
    target.mkdir(parents=True, exist_ok=True)
    return target


def write_npz(target, stem, frame, grid, **arrays):
    path = target / f'{stem}_{uuid.uuid4().hex[:8]}.npz'
    aa, bb = np.meshgrid(grid['a'], grid['b'])
    np.savez_compressed(path, a=aa, b=bb, origin=frame['origin'], u=frame['u'], v=frame['v'], w=frame['w'],
                        step=np.float64(grid['step']), **arrays)
    return str(path)


def write_json(target, stem, payload):
    path = target / f'{stem}_{uuid.uuid4().hex[:8]}.json'
    path.write_text(json.dumps(payload, indent=1), encoding='utf-8')
    return str(path)


def _upscaled(rgb):
    from PIL import Image
    image = Image.fromarray(np.clip(rgb[::-1], 0, 255).astype(np.uint8))
    scale = max(1, int(900 / max(image.size)))
    if scale > 1:
        image = image.resize((image.size[0] * scale, image.size[1] * scale), Image.NEAREST)
    return image


def height_image(depth, residual, threshold, target, stem):
    valid = np.isfinite(depth)
    height = -depth
    low, high = np.nanmin(height), np.nanmax(height)
    t = np.where(valid, (height - low) / max(high - low, 1e-9), 0)
    base = 60 + 170 * t
    rgb = np.stack([base, base, base], axis=-1)
    r = np.clip(np.nan_to_num(residual) / max(threshold * 3, 1e-9), -1, 1)
    rgb[..., 0] += np.where(r > 0, 120 * r, 0)
    rgb[..., 2] += np.where(r < 0, -120 * r, 0)
    rgb[~valid] = 255
    path = target / f'{stem}_{uuid.uuid4().hex[:6]}.png'
    _upscaled(rgb).save(path)
    return {'view': stem, 'path': str(path), 'kind': 'height_map',
            'legend': 'a (along u) right, b (along v) up; brighter = nearer the frame plane; red above, blue below '
                      'the base plane; white: no hit'}


def diff_image(difference, model_valid, reference_valid, tolerance, target, stem):
    both = model_valid & reference_valid
    rgb = np.full(difference.shape + (3,), 255.)
    scaled = np.clip(np.nan_to_num(difference) / max(5 * tolerance, 1e-9), -1, 1)
    calm = both & (np.abs(np.nan_to_num(difference)) <= tolerance)
    rgb[calm] = (205, 205, 205)
    above, below = both & ~calm & (scaled > 0), both & ~calm & (scaled < 0)
    rgb[above] = np.stack([np.full(above.sum(), 230.), 200 - 170 * scaled[above], 200 - 170 * scaled[above]], -1)
    rgb[below] = np.stack([200 + 170 * scaled[below], 200 + 170 * scaled[below], np.full(below.sum(), 230.)], -1)
    rgb[model_valid & ~reference_valid] = (240, 160, 40)
    rgb[reference_valid & ~model_valid] = (60, 170, 90)
    path = target / f'{stem}_{uuid.uuid4().hex[:6]}.png'
    _upscaled(rgb).save(path)
    return {'view': stem, 'path': str(path), 'kind': 'difference_map',
            'legend': f'a right, b up; the normal distance: grey within {tolerance:g} mm; red: the model stands out '
                      f'of the reference, blue: it lies under it (full colour at {5 * tolerance:g} mm); orange: '
                      'model only, green: reference only; white: neither'}


def section_image(bodies_full, target, stem, size=1000):
    from PIL import Image, ImageDraw
    colours = [(226, 74, 51), (52, 120, 196), (60, 160, 90), (200, 140, 40), (150, 80, 180), (60, 60, 60)]
    every = [np.asarray(line['uv'], float) for body in bodies_full for line in body['polylines']]
    if not every:
        return None
    stack = np.vstack(every)
    low, high = stack.min(axis=0), stack.max(axis=0)
    scale = size * .88 / max(float((high - low).max()), 1e-9)
    offset = np.array([(size - (high[0] - low[0]) * scale) / 2 - low[0] * scale,
                       (size + (high[1] - low[1]) * scale) / 2 + low[1] * scale])
    image = Image.new('RGB', (size, size), 'white')
    draw = ImageDraw.Draw(image)
    legend = []
    for index, body in enumerate(bodies_full):
        colour = colours[index % len(colours)]
        legend.append(f"{body['body']} {'#%02x%02x%02x' % colour}")
        for line in body['polylines']:
            points = np.asarray(line['uv'], float)
            if line['closed']:
                points = np.vstack([points, points[:1]])
            pixels = [(offset[0] + p[0] * scale, offset[1] - p[1] * scale) for p in points]
            draw.line(pixels, fill=colour, width=2)
    path = target / f'{stem}_{uuid.uuid4().hex[:6]}.png'
    image.save(path)
    return {'view': stem, 'path': str(path), 'kind': 'section', 'px_per_mm': _round(scale, 4),
            'legend': 'u right, v up; ' + ', '.join(legend)}


def public(result):
    """The answer without the arrays kept for images."""
    return {key: value for key, value in result.items() if not key.startswith('_')}
