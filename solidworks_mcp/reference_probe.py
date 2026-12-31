"""Study a reference mesh numerically before and while modelling it; COM-free.

probe_reference answers the questions an agent otherwise scripts by hand: how does the
reference look from this camera (render, optionally beside the model), what are its profiles
(sections: creases, straight runs and their slopes, crossings), its relief over a region
(height_map: heights, slopes, recesses and bumps with their extents and depths), its edge lines
(feature_lines), the primitive that fits a region (fit: plane, sphere, cylinder, cone, torus),
its separate parts (components) and its mirror plane (symmetry).
"""

from __future__ import annotations

import math
import re
import time
import uuid
from pathlib import Path

import numpy as np

from . import mesh_features as features
from .mesh_compare import (Surface, _normals, load_reference, sample_surface, validate_boxes)
from .shape_program import ProgramError

MODES = ('render', 'sections', 'height_map', 'feature_lines', 'fit', 'components', 'symmetry', 'outermost_part_map',
         # A game scene (GLB) as a reference.
         'nodes', 'planes', 'centerline', 'outline')
NAMED_FRAMES = {'Front': ((0., 0., 0.), (1., 0., 0.), (0., 1., 0.), (0., 0., 1.)),
                'Top': ((0., 0., 0.), (1., 0., 0.), (0., 0., -1.), (0., 1., 0.)),
                'Right': ((0., 0., 0.), (0., 0., -1.), (0., 1., 0.), (1., 0., 0.))}
MAX_EXTRA_MESHES = 16          # meshes beside reference_mesh (D2)
FRAME_MODES = ('height_map', 'outermost_part_map')
MAX_BOUNDARIES = 12            # label pairs listed in the answer; all of them in the json file
MAX_LISTED_POLYLINES = 6       # polylines per pair in the answer
MAX_LISTED_POINTS = 60         # points per polyline in the answer (simplified further when needed)
LABEL_COLOURS = ((66, 133, 244), (234, 67, 53), (251, 188, 5), (52, 168, 83), (171, 71, 188), (0, 172, 193),
                 (255, 112, 67), (158, 157, 36), (92, 107, 192), (240, 98, 146), (121, 85, 72), (96, 125, 139))
VIEW_DIRECTIONS = {
    # Look direction from the eye into the model, and screen up.
    'front': ((0, 0, -1), (0, 1, 0)), 'back': ((0, 0, 1), (0, 1, 0)),
    'right': ((-1, 0, 0), (0, 1, 0)), 'left': ((1, 0, 0), (0, 1, 0)),
    'top': ((0, -1, 0), (0, 0, -1)), 'bottom': ((0, 1, 0), (0, 0, 1)),
    'isometric': ((-0.577, -0.577, -0.577), (0, 1, 0)),
    'iso_front_left': ((0.5, -0.35, -0.79), (0, 1, 0)),
    'iso_front_right': ((-0.5, -0.35, -0.79), (0, 1, 0)),
}
AXIS_DIRECTIONS = {'+X': (1, 0, 0), '-X': (-1, 0, 0), '+Y': (0, 1, 0), '-Y': (0, -1, 0),
                   '+Z': (0, 0, 1), '-Z': (0, 0, -1)}


def _round(value, digits=3):
    if isinstance(value, (list, tuple, np.ndarray)):
        return [_round(v, digits) for v in value]
    if isinstance(value, (float, np.floating)):
        return round(float(value), digits)
    if isinstance(value, (np.integer,)):
        return int(value)
    return value


def _zone(zone, name='zone'):
    if zone is None:
        return None
    (low, high), = validate_boxes([zone], name)
    return low, high


def _crop(triangles, zone):
    if zone is None:
        return triangles
    low, high = zone
    centres = triangles.mean(axis=1)
    keep = np.all((centres >= low) & (centres <= high), axis=1)
    return triangles[keep]


def _directory(directory):
    if directory is None:
        from .automation.runtime import default_state_dir
        return Path(default_state_dir()) / 'probe' / uuid.uuid4().hex[:10]
    target = Path(directory)
    if not target.is_absolute():
        raise ProgramError('INVALID_PATH', 'directory must be absolute')
    return target


# ---------------------------------------------------------------------------------------------
# render
# ---------------------------------------------------------------------------------------------

def camera_basis(direction, up=(0, 1, 0)):
    forward = np.asarray(direction, float)
    if np.linalg.norm(forward) < 1e-9:
        raise ProgramError('INVALID_ARGUMENT', 'camera direction must be nonzero')
    forward = forward / np.linalg.norm(forward)
    up = np.asarray(up, float)
    up = up - forward * (up @ forward)
    if np.linalg.norm(up) < 1e-6:
        seed = np.eye(3)[int(np.argmin(np.abs(forward)))]
        up = seed - forward * (seed @ forward)
    up = up / np.linalg.norm(up)
    right = np.cross(forward, up)
    return forward, up, right


def _cameras(views, cameras):
    result = []
    for view in views or []:
        if view not in VIEW_DIRECTIONS:
            raise ProgramError('INVALID_VIEWS', 'views are ' + ', '.join(VIEW_DIRECTIONS))
        result.append((view, *VIEW_DIRECTIONS[view]))
    for index, camera in enumerate(cameras or []):
        if not isinstance(camera, dict) or 'direction' not in camera or set(camera) - {'name', 'direction', 'up'}:
            raise ProgramError('INVALID_ARGUMENT', 'cameras[] is {name, direction: [x,y,z] from the eye into the '
                                                   'model (front is [0,0,-1]), up: [x,y,z]}')
        name = camera.get('name') or f'camera{index + 1}'
        # The name becomes part of an image file name.
        if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,39}', name):
            raise ProgramError('INVALID_ARGUMENT', 'cameras[].name: a letter, then up to 39 letters, digits, _ or -')
        result.append((name, camera['direction'], camera.get('up', (0, 1, 0))))
    if not result:
        result.append(('front', *VIEW_DIRECTIONS['front']))
    if len(result) > 6:
        raise ProgramError('INVALID_VIEWS', 'at most six views and cameras in one call')
    return result


def render_shaded(meshes, direction, up, size=900, frame_points=None, margin=.05):
    """Orthographic shaded images of several meshes with one camera and one scale: [PIL images], frame."""
    from PIL import Image, ImageDraw
    forward, screen_up, right = camera_basis(direction, up)
    every = np.vstack([m.reshape(-1, 3) for m in meshes if len(m)]) if frame_points is None else frame_points
    u, v = every @ right, every @ screen_up
    low, high = np.array([u.min(), v.min()]), np.array([u.max(), v.max()])
    scale = size * (1 - 2 * margin) / max(float((high - low).max()), 1e-9)
    offset = np.array([(size - (high[0] - low[0]) * scale) / 2 - low[0] * scale,
                       (size + (high[1] - low[1]) * scale) / 2 + low[1] * scale])
    key = -forward + .35 * screen_up - .35 * right
    key /= np.linalg.norm(key)
    images = []
    for triangles in meshes:
        image = Image.new('RGB', (size, size), (255, 255, 255))
        draw = ImageDraw.Draw(image)
        if len(triangles):
            normals, _ = _normals(triangles)
            facing = normals @ forward < 0             # Back faces of a closed mesh are hidden anyway.
            tri = triangles[facing]
            normals = normals[facing]
            depth = tri.mean(axis=1) @ forward
            order = np.argsort(-depth)
            tri, normals = tri[order], normals[order]
            px = np.stack([offset[0] + (tri @ right) * scale, offset[1] - (tri @ screen_up) * scale], axis=-1)
            light = np.clip(.18 + .52 * np.clip(-(normals @ forward), 0, 1) + .35 * np.clip(normals @ key, 0, 1), 0, 1)
            shade = (np.array([205., 210., 220.]) * light[:, None]).astype(np.uint8)
            for triangle, color in zip(px, shade):
                draw.polygon([tuple(p) for p in triangle], fill=tuple(int(c) for c in color))
        images.append(image)
    return images, {'px_per_mm': scale, 'origin_px': offset.tolist(), 'right': right.tolist(),
                    'up': screen_up.tolist(), 'direction': forward.tolist()}


PALETTE = [(31, 119, 180), (255, 127, 14), (44, 160, 44), (214, 39, 40), (148, 103, 189), (140, 86, 75),
           (227, 119, 194), (127, 127, 127), (188, 189, 34), (23, 190, 207), (57, 59, 121), (173, 73, 74),
           (99, 121, 57), (140, 109, 49), (123, 65, 115), (82, 84, 163), (206, 109, 189), (181, 207, 107)]


def render_colored(triangles, colors, direction, up, size=1000, labels=None, margin=.05):
    """Orthographic image of triangles with one colour each (light from the viewer); optional legend."""
    from PIL import Image, ImageDraw
    triangles = np.asarray(triangles, float)
    colors = np.asarray(colors, float)
    forward, screen_up, right = camera_basis(direction, up)
    every = triangles.reshape(-1, 3)
    u, v = every @ right, every @ screen_up
    low, high = np.array([u.min(), v.min()]), np.array([u.max(), v.max()])
    scale = size * (1 - 2 * margin) / max(float((high - low).max()), 1e-9)
    offset = np.array([(size - (high[0] - low[0]) * scale) / 2 - low[0] * scale,
                       (size + (high[1] - low[1]) * scale) / 2 + low[1] * scale])
    normals, _ = _normals(triangles)
    facing = normals @ forward < 0
    tri, normals, colors = triangles[facing], normals[facing], colors[facing]
    order = np.argsort(-(tri.mean(axis=1) @ forward))
    tri, normals, colors = tri[order], normals[order], colors[order]
    key = -forward + .35 * screen_up - .35 * right
    key /= np.linalg.norm(key)
    light = np.clip(.3 + .5 * np.clip(-(normals @ forward), 0, 1) + .25 * np.clip(normals @ key, 0, 1), 0, 1.05)
    shade = np.clip(colors * light[:, None], 0, 255).astype(np.uint8)
    px = np.stack([offset[0] + (tri @ right) * scale, offset[1] - (tri @ screen_up) * scale], axis=-1)
    image = Image.new('RGB', (size, size), (255, 255, 255))
    draw = ImageDraw.Draw(image)
    for triangle, color in zip(px, shade):
        draw.polygon([tuple(p) for p in triangle], fill=tuple(int(c) for c in color))
    for row, (text, color) in enumerate(labels or []):
        draw.rectangle([8, 8 + 16 * row, 20, 20 + 16 * row], fill=tuple(int(c) for c in color))
        draw.text((26, 8 + 16 * row), str(text), fill=(30, 30, 30))
    return image


def probe_render(reference, model, views, cameras, zone, size, directory):
    target = _directory(directory)
    target.mkdir(parents=True, exist_ok=True)
    ref = _crop(reference, zone)
    mod = _crop(model, zone) if model is not None else None
    if not len(ref):
        raise ProgramError('ZONE_EMPTY', 'The zone holds no reference triangles')
    # Frame on what is drawn: the zone's reference triangles (and model ones) with one scale.
    frame_points = None
    if zone is not None:
        frame_points = np.vstack([ref.reshape(-1, 3)] + ([mod.reshape(-1, 3)] if mod is not None and len(mod) else []))
    images = []
    for name, direction, up in _cameras(views, cameras):
        meshes = [ref] + ([mod] if mod is not None and len(mod) else [])
        rendered, frame = render_shaded(meshes, direction, up, size, frame_points)
        from PIL import Image, ImageDraw
        if len(rendered) == 2:
            combined = Image.new('RGB', (2 * size + 10, size), (255, 255, 255))
            combined.paste(rendered[0], (0, 0))
            combined.paste(rendered[1], (size + 10, 0))
            draw = ImageDraw.Draw(combined)
            draw.text((8, 6), 'reference', fill=(40, 40, 40))
            draw.text((size + 18, 6), 'model', fill=(40, 40, 40))
            image = combined
        else:
            image = rendered[0]
        path = target / f'reference_{name}.png'
        image.save(path)
        images.append({'view': name, 'path': str(path), 'kind': 'reference_render',
                       'px_per_mm': round(frame['px_per_mm'], 4), 'origin_px': _round(frame['origin_px'], 2),
                       'screen_right': _round(frame['right'], 4), 'screen_up': _round(frame['up'], 4),
                       'legend': ('left: reference, right: model, same camera and scale' if len(rendered) == 2
                                  else 'shaded reference; pixel = origin_px + (p . screen_right, -p . screen_up) * px_per_mm')})
    return {'images': images, 'triangles': int(len(ref))}


# ---------------------------------------------------------------------------------------------
# sections
# ---------------------------------------------------------------------------------------------

def simplify(points, tolerance):
    """Douglas-Peucker on a 2D polyline (open)."""
    points = np.asarray(points, float)
    if len(points) < 3:
        return points
    keep = np.zeros(len(points), bool)
    keep[0] = keep[-1] = True
    stack = [(0, len(points) - 1)]
    while stack:
        a, b = stack.pop()
        if b <= a + 1:
            continue
        segment = points[b] - points[a]
        length = np.linalg.norm(segment)
        rel = points[a + 1:b] - points[a]
        if length < 1e-12:
            distance = np.linalg.norm(rel, axis=1)
        else:
            distance = np.abs(rel[:, 0] * segment[1] - rel[:, 1] * segment[0]) / length
        index = int(np.argmax(distance))
        if distance[index] > tolerance:
            k = a + 1 + index
            keep[k] = True
            stack.extend([(a, k), (k, b)])
    return points[keep]


PROBE_SECTION_KEYS = frozenset({'axis', 'from', 'to', 'step', 'offsets', 'window_mm', 'min_turn_deg', 'at',
                                'polylines', 'polyline_tolerance_mm', 'max_runs'})


def probe_sections(reference, spec, zone, directory, image):
    if not isinstance(spec, dict) or spec.get('axis') not in features.AXES:
        raise ProgramError('INVALID_ARGUMENT', 'sections is {axis: X|Y|Z, from, to, step} or {axis, offsets: [...]}')
    unknown = set(spec) - PROBE_SECTION_KEYS
    if unknown:
        raise ProgramError('INVALID_ARGUMENT', f'sections: unknown keys {sorted(unknown)}; '
                                               f'allowed {sorted(PROBE_SECTION_KEYS)}')
    axis = spec['axis']
    index = features.AXES.index(axis)
    a, b = features.PLANE_AXES[axis]
    # Defaults follow the size of the region in the section plane (2 mm for 40-160 mm).
    scale = _scale(reference, zone, (a, b))
    if spec.get('offsets') is not None:
        offsets = [float(v) for v in spec['offsets']]
    else:
        try:
            start, stop, step = float(spec['from']), float(spec['to']), float(spec.get('step', 2. * scale))
        except (KeyError, TypeError, ValueError) as exc:
            raise ProgramError('INVALID_ARGUMENT', 'sections needs offsets or from, to and step (mm)') from exc
        if step <= 0 or stop < start:
            raise ProgramError('INVALID_ARGUMENT', 'sections: step > 0 and to >= from')
        offsets = list(np.arange(start, stop + step / 2, step))
    if not 1 <= len(offsets) <= 80:
        raise ProgramError('INVALID_ARGUMENT', 'sections: 1 to 80 stations')
    window = float(spec.get('window_mm', 2. * scale))
    min_turn = float(spec.get('min_turn_deg', 25.))
    detail = float(spec.get('polyline_tolerance_mm', .05))
    lines_at = spec.get('at') or {}
    tri = reference
    if zone is not None:
        tri, _ = features.crop_triangles(reference, zone[0], zone[1], margin=window)
    normals, _ = features.triangle_normals(tri) if len(tri) else (np.zeros((0, 3)), None)
    tmin, tmax = (tri[:, :, index].min(axis=1), tri[:, :, index].max(axis=1)) if len(tri) else (None, None)
    rows, drawn = [], []
    names = [features.AXIS_NAMES[a], features.AXIS_NAMES[b]]
    for offset in offsets:
        row = {'at': round(offset, 4), 'loops': [], 'creases': [], 'runs': []}
        if len(tri):
            near = np.flatnonzero((tmin <= offset) & (tmax >= offset))
            segments = features.axis_section(tri[near], axis, offset, normals[near])
        else:
            segments = np.zeros((0, 2, 2))
        polylines = features.chain_segments(segments)
        for points, closed in polylines:
            if zone is not None:
                inside = ((points[:, 0] >= zone[0][a]) & (points[:, 0] <= zone[1][a]) &
                          (points[:, 1] >= zone[0][b]) & (points[:, 1] <= zone[1][b]))
                if not inside.any():
                    continue
            corners = features.polyline_corners(points, closed, min_turn_deg=min_turn, window_mm=window)
            for corner in corners:
                u, v = corner['at']
                if zone is not None and not (zone[0][a] <= u <= zone[1][a] and zone[0][b] <= v <= zone[1][b]):
                    continue
                row['creases'].append({'at': _round([u, v]), 'turn_deg': round(corner['turn_deg'], 1)})
            for run in features.straight_runs(points, closed, corners, min_length_mm=max(scale, window / 2)):
                middle = [(p + q) / 2 for p, q in zip(run['from'], run['to'])]
                if zone is not None and not (zone[0][a] <= middle[0] <= zone[1][a] and
                                             zone[0][b] <= middle[1] <= zone[1][b]):
                    continue
                row['runs'].append(run)
            row['loops'].append({'closed': bool(closed), 'length_mm': round(features.polyline_length(points, closed), 2),
                                 'bbox': [_round(points.min(axis=0)), _round(points.max(axis=0))]})
            drawn.append((offset, points, closed))
        crossings = {}
        for key, values in (lines_at.items() if isinstance(lines_at, dict) else []):
            if key not in names:
                continue
            k = names.index(key)
            crossings[key] = {str(value): sorted(set(
                round(v, 3) for points, closed in polylines for v in features.crossings(points, closed, k, value)))
                for value in values}
        if crossings:
            row['crossings'] = crossings
        row['runs'] = sorted(row['runs'], key=lambda r: -r['length_mm'])[:int(spec.get('max_runs', 6))]
        if spec.get('polylines'):
            row['polylines'] = [_round(simplify(np.vstack([p, p[:1]]) if c else p, detail).tolist(), 3)
                                for _, p, c in drawn if _ == offset][:4]
        rows.append(row)
    result = {'axis': axis, 'plane_axes': names, 'slope': f'd{names[1]}/d{names[0]}',
              'crease_rule': f'tangent turn of at least {min_turn:g} deg within {window:g} mm, placed at the middle '
                             'of the turn (the corner itself when sharp)', 'stations': rows}
    if image and drawn:
        result['images'] = [_section_image(drawn, names, _directory(directory), axis)]
    return result


def _section_image(drawn, names, target, axis, size=1000):
    from PIL import Image, ImageDraw
    target.mkdir(parents=True, exist_ok=True)
    every = np.vstack([points for _, points, _ in drawn])
    low, high = every.min(axis=0), every.max(axis=0)
    scale = size * .9 / max(float((high - low).max()), 1e-9)
    offset = np.array([(size - (high[0] - low[0]) * scale) / 2 - low[0] * scale,
                       (size + (high[1] - low[1]) * scale) / 2 + low[1] * scale])
    image = Image.new('RGB', (size, size), 'white')
    draw = ImageDraw.Draw(image)
    stations = sorted({at for at, _, _ in drawn})
    for at, points, closed in drawn:
        t = stations.index(at) / max(len(stations) - 1, 1)
        color = (int(40 + 180 * t), 80, int(220 - 180 * t))
        path = np.vstack([points, points[:1]]) if closed else points
        px = [(offset[0] + p[0] * scale, offset[1] - p[1] * scale) for p in path]
        draw.line(px, fill=color, width=2)
    path = target / f'sections_{axis}_{uuid.uuid4().hex[:6]}.png'
    image.save(path)
    return {'view': f'sections_{axis}', 'path': str(path), 'kind': 'section_stack', 'px_per_mm': round(scale, 4),
            'legend': f'{names[0]} right, {names[1]} up; blue first station to red last'}


# ---------------------------------------------------------------------------------------------
# height_map
# ---------------------------------------------------------------------------------------------

def _plane_axes(direction):
    """In-plane axes (indices) and sign of a +/-axis direction for a height map."""
    if direction not in AXIS_DIRECTIONS:
        raise ProgramError('INVALID_ARGUMENT', 'direction is one of ' + ', '.join(AXIS_DIRECTIONS))
    axis = 'XYZ'.index(direction[1])
    a, b = features.PLANE_AXES['XYZ'[axis]]
    return axis, a, b, (1. if direction[0] == '+' else -1.)


def rasterize_heights(triangles, axis, a, b, sign, low, step, shape, max_cells=3_000_000):
    """Highest surface along sign * axis on a grid: (heights (H, W) with nan where nothing is hit)."""
    height = np.full(shape, -np.inf)
    if not len(triangles):
        return np.full(shape, np.nan)
    uv = (triangles[:, :, [a, b]] - np.array([low[0], low[1]])) / step
    depth = triangles[:, :, axis] * sign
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
        local = np.arange(int(n.sum())) - np.repeat(np.cumsum(n) - n, n)
        width = (umax - umin + 1)[owner]
        cu = umin[owner] + local % width
        cv = vmin[owner] + local // width
        p = np.column_stack([cu, cv]).astype(float)
        t = uv[owner]
        v0, v1, v2 = t[:, 0], t[:, 1], t[:, 2]
        d = (v1[:, 1] - v2[:, 1]) * (v0[:, 0] - v2[:, 0]) + (v2[:, 0] - v1[:, 0]) * (v0[:, 1] - v2[:, 1])
        good = np.abs(d) > 1e-12
        d = np.where(good, d, 1)
        l0 = ((v1[:, 1] - v2[:, 1]) * (p[:, 0] - v2[:, 0]) + (v2[:, 0] - v1[:, 0]) * (p[:, 1] - v2[:, 1])) / d
        l1 = ((v2[:, 1] - v0[:, 1]) * (p[:, 0] - v2[:, 0]) + (v0[:, 0] - v2[:, 0]) * (p[:, 1] - v2[:, 1])) / d
        l2 = 1 - l0 - l1
        inside = good & (l0 >= -1e-9) & (l1 >= -1e-9) & (l2 >= -1e-9)
        z = (l0 * depth[owner, 0] + l1 * depth[owner, 1] + l2 * depth[owner, 2])[inside]
        np.maximum.at(height, (cv[inside], cu[inside]), z)
    height[~np.isfinite(height)] = np.nan
    return height * sign


def _fit_plane_grid(us, vs, heights, trim=.8, rounds=3):
    """Robust least-squares plane h = c0 + c1 u + c2 v over the valid cells."""
    valid = np.isfinite(heights)
    u, v, h = us[valid], vs[valid], heights[valid]
    keep = np.ones(len(h), bool)
    coefficients = np.array([np.nanmedian(h), 0., 0.])
    for _ in range(rounds):
        if keep.sum() < 3:
            break
        design = np.column_stack([np.ones(keep.sum()), u[keep], v[keep]])
        coefficients = np.linalg.lstsq(design, h[keep], rcond=None)[0]
        residual = np.abs(h - (coefficients[0] + coefficients[1] * u + coefficients[2] * v))
        keep = residual <= np.quantile(residual, trim)
    return coefficients


def probe_height_map(reference, direction, zone, step, points, threshold, directory, image, base='plane'):
    if zone is None:
        raise ProgramError('INVALID_ARGUMENT', 'height_map needs zone: [[min x,y,z],[max x,y,z]] of the region')
    axis, a, b, sign = _plane_axes(direction)
    low3, high3 = zone
    step = float(step or max((high3[a] - low3[a]), (high3[b] - low3[b])) / 300.)
    width = int(math.floor((high3[a] - low3[a]) / step)) + 1
    rows = int(math.floor((high3[b] - low3[b]) / step)) + 1
    if width * rows > 1_500_000:
        raise ProgramError('INVALID_ARGUMENT', f'height_map grid of {width} x {rows} cells: use a larger step')
    tri = _crop(reference, zone)
    heights = rasterize_heights(tri, axis, a, b, sign, (low3[a], low3[b]), step, (rows, width))
    names = [features.AXIS_NAMES[a], features.AXIS_NAMES[b], features.AXIS_NAMES[axis]]
    us = low3[a] + step * np.arange(width)[None, :] + np.zeros((rows, 1))
    vs = low3[b] + step * np.arange(rows)[:, None] + np.zeros((1, width))
    valid = np.isfinite(heights)
    if not valid.any():
        raise ProgramError('ZONE_EMPTY', 'Nothing of the reference is seen from that direction inside the zone')
    gy, gx = np.gradient(np.where(valid, heights, np.nanmean(heights)), step)
    slope = np.hypot(gx, gy)
    threshold = float(threshold or .2 * features.detail_scale(max(high3[a] - low3[a], high3[b] - low3[b])))
    result = {'direction': direction, 'grid': {'axes': names[:2], 'step_mm': round(step, 4), 'cells': [width, rows],
                                               'origin': _round([low3[a], low3[b]], 4)},
              'height_axis': names[2],
              'heights': {'min': _round(np.nanmin(heights)), 'max': _round(np.nanmax(heights)),
                          'mean': _round(np.nanmean(heights)), 'coverage': round(float(valid.mean()), 4)},
              'slope': {'mean': _round(np.nanmean(slope[valid])), 'p95': _round(np.nanpercentile(slope[valid], 95))}}
    if base == 'plane':
        plane = _fit_plane_grid(us, vs, heights)
        residual = heights - (plane[0] + plane[1] * us + plane[2] * vs)
        result['base_plane'] = {
            'formula': f'{names[2]} = {plane[0]:.4f} + {plane[1]:.5f}*{names[0]} + {plane[2]:.5f}*{names[1]}',
            'tilt_deg': round(math.degrees(math.atan(math.hypot(plane[1], plane[2]))), 3)}
    else:
        # A face curved within the zone: the trimming of the plane above (the nearest 80 %, three rounds).
        from .model_probe import base_radii, base_surface, quadratic_formula
        coefficients, fitted = base_surface(us, vs, heights, 'quadratic', rounds=3, keep_share=.8)
        residual = heights - fitted
        c = [float(value) for value in coefficients]
        centre = ((low3[a] + high3[a]) / 2., (low3[b] + high3[b]) / 2.)
        fa, fb = c[1] + 2 * c[3] * centre[0] + c[4] * centre[1], c[2] + c[4] * centre[0] + 2 * c[5] * centre[1]
        result['base_surface'] = {
            'kind': 'quadratic', 'formula': quadratic_formula(c, names[2], names[:2]),
            'at': _round(list(centre), 4), 'tilt_deg': round(math.degrees(math.atan(math.hypot(fa, fb))), 3),
            # Heights are coordinates along the axis: toward the eye when direction is +axis, away when -axis.
            'radii': base_radii(c, centre, max(high3[a] - low3[a], high3[b] - low3[b]) / 2., threshold, sign),
            'radius_rule': f'at at ({names[0]}, {names[1]}): positive where the base bulges toward the eye (a crest), '
                           'negative where it hollows away; null where it sags less than the threshold over the zone'}
    # Recesses and bumps: connected cells beyond threshold from the robust base plane.
    found = []
    from scipy import ndimage
    for kind, mask in (('RECESS', residual < -threshold), ('BUMP', residual > threshold)):
        labels, count = ndimage.label(np.where(valid, mask, False))
        for label in range(1, count + 1):
            cells = labels == label
            n = int(cells.sum())
            if n * step * step < max(.2, 4 * step * step):
                continue
            values = residual[cells]
            cu, cv = us[cells], vs[cells]
            found.append({'kind': kind, 'area_mm2': round(n * step * step, 3),
                          names[0]: [round(float(cu.min()), 3), round(float(cu.max() + step), 3)],
                          names[1]: [round(float(cv.min()), 3), round(float(cv.max() + step), 3)],
                          'size_mm': [round(float(cu.max() - cu.min() + step), 3), round(float(cv.max() - cv.min() + step), 3)],
                          'centre': [round(float(cu.mean()), 3), round(float(cv.mean()), 3)],
                          'depth_mm' if kind == 'RECESS' else 'height_mm': round(float(np.abs(values).max()), 3),
                          'mean_mm': round(float(np.abs(values).mean()), 3),
                          **({'at_zone_edge': True} if (cells[0].any() or cells[-1].any() or cells[:, 0].any() or
                                                        cells[:, -1].any()) else {})})
    found.sort(key=lambda item: -item['area_mm2'])
    result['features'] = found[:12]
    result['feature_rule'] = (f'cells more than {threshold:g} mm from the robust base '
                              f'{"plane" if base == "plane" else "quadratic"}, joined to neighbours; at_zone_edge: the '
                              'region reaches the edge of the zone')
    if points:
        samples = []
        for point in points[:64]:
            iu = int(round((float(point[0]) - low3[a]) / step))
            iv = int(round((float(point[1]) - low3[b]) / step))
            inside = 0 <= iu < width and 0 <= iv < rows
            value = heights[iv, iu] if inside else np.nan
            samples.append({'at': _round(point, 4), names[2]: None if not np.isfinite(value) else round(float(value), 4),
                            'slope': None if not inside or not np.isfinite(value) else round(float(slope[iv, iu]), 4)})
        result['points'] = samples
    if image:
        result['images'] = [_height_image(heights, slope, residual, threshold, names, direction, _directory(directory))]
    return result


def _height_image(heights, slope, residual, threshold, names, direction, target):
    from PIL import Image
    target.mkdir(parents=True, exist_ok=True)
    valid = np.isfinite(heights)
    low, high = np.nanmin(heights), np.nanmax(heights)
    t = np.where(valid, (heights - low) / max(high - low, 1e-9), 0)
    # Height in grey shade plus residual colour: blue recess, red bump.
    base = (60 + 170 * t)
    rgb = np.stack([base, base, base], axis=-1)
    r = np.clip(residual / max(threshold * 3, 1e-9), -1, 1)
    rgb[..., 0] += np.where(r > 0, 120 * r, 0)
    rgb[..., 2] += np.where(r < 0, -120 * r, 0)
    rgb[~valid] = 255
    image = Image.fromarray(np.clip(rgb[::-1], 0, 255).astype(np.uint8))
    scale = max(1, int(900 / max(image.size)))
    if scale > 1:
        image = image.resize((image.size[0] * scale, image.size[1] * scale), Image.NEAREST)
    path = target / f'height_map_{direction.replace("+", "p").replace("-", "m")}_{uuid.uuid4().hex[:6]}.png'
    image.save(path)
    return {'view': f'height_map_{direction}', 'path': str(path), 'kind': 'height_map',
            'legend': f'{names[0]} right, {names[1]} up; grey brightness = {names[2]} height, '
                      'red above / blue below the base plane'}


# ---------------------------------------------------------------------------------------------
# feature_lines
# ---------------------------------------------------------------------------------------------

def probe_feature_lines(reference, zone, crease_angle, step, max_lines, directory, image):
    if zone is None:
        flat = reference.reshape(-1, 3)
        low, high = flat.min(axis=0), flat.max(axis=0)
    else:
        low, high = zone
    extent = float((np.asarray(high) - np.asarray(low)).max())
    step = float(step or max(.5 * features.detail_scale(extent), extent / 160.))
    points = features.crease_points(reference, low, high, step_mm=step, min_turn_deg=crease_angle)
    lines = []
    for members in features.chain_creases(points, step):
        pts = points['point'][members]
        order = np.argsort(points['offset'][members])
        pts = pts[order]
        length = float(np.linalg.norm(np.diff(pts, axis=0), axis=1).sum()) if len(pts) > 1 else 0.
        axis = int(np.bincount(points['axis'][members].astype(int), minlength=3).argmax())
        polyline = _simplify3d(pts, max(.05, step / 4))
        lines.append({'sliced_along': 'XYZ'[axis], 'length_mm': round(length, 2), 'points': int(len(members)),
                      'mean_turn_deg': round(float(np.abs(points['turn_deg'][members]).mean()), 1),
                      'convex': bool(np.mean(points['turn_deg'][members]) > 0),
                      'from': _round(pts[0]), 'to': _round(pts[-1]),
                      'polyline': _round(polyline[:40].tolist(), 2)})
    lines.sort(key=lambda item: -item['length_mm'])
    result = {'step_mm': round(step, 3), 'crease_angle_deg': crease_angle, 'lines_found': len(lines),
              'lines': lines[:max_lines],
              'rule': 'creases are tangent turns of sections along X, Y and Z (window 2 mm), joined from station to '
                      'station; convex=true is an outer edge, false a valley'}
    if image and len(points['point']):
        target = _directory(directory)
        target.mkdir(parents=True, exist_ok=True)
        images = []
        for view in ('front', 'right', 'top'):
            direction, up = VIEW_DIRECTIONS[view]
            (shaded,), frame = render_shaded([_crop(reference, (low, high))], direction, up, 900)
            from PIL import ImageDraw
            draw = ImageDraw.Draw(shaded)
            right, screen_up = np.array(frame['right']), np.array(frame['up'])
            for p in points['point']:
                x = frame['origin_px'][0] + (p @ right) * frame['px_per_mm']
                y = frame['origin_px'][1] - (p @ screen_up) * frame['px_per_mm']
                draw.ellipse([x - 1.6, y - 1.6, x + 1.6, y + 1.6], fill=(220, 40, 40))
            path = target / f'feature_lines_{view}.png'
            shaded.save(path)
            images.append({'view': view, 'path': str(path), 'kind': 'feature_lines',
                           'legend': 'red dots: crease points on the shaded reference'})
        result['images'] = images
    return result


def _simplify3d(points, tolerance):
    if len(points) < 3:
        return points
    keep = np.zeros(len(points), bool)
    keep[0] = keep[-1] = True
    stack = [(0, len(points) - 1)]
    while stack:
        a, b = stack.pop()
        if b <= a + 1:
            continue
        segment = points[b] - points[a]
        length = np.linalg.norm(segment)
        rel = points[a + 1:b] - points[a]
        distance = (np.linalg.norm(np.cross(rel, segment), axis=1) / length if length > 1e-12
                    else np.linalg.norm(rel, axis=1))
        index = int(np.argmax(distance))
        if distance[index] > tolerance:
            k = a + 1 + index
            keep[k] = True
            stack.extend([(a, k), (k, b)])
    return points[keep]


# ---------------------------------------------------------------------------------------------
# fit
# ---------------------------------------------------------------------------------------------

def _scale(reference, zone, axes=(0, 1, 2)):
    """detail_scale of the zone, or of the whole mesh, over the given axes."""
    if zone is not None:
        low, high = np.asarray(zone[0], float), np.asarray(zone[1], float)
    else:
        flat = reference.reshape(-1, 3)
        low, high = flat.min(axis=0), flat.max(axis=0)
    return features.detail_scale(float(max(high[i] - low[i] for i in axes)))


def _zone_samples(reference, zone, spacing=None, cap=60000):
    tri = _crop(reference, zone)
    if not len(tri):
        raise ProgramError('ZONE_EMPTY', 'The zone holds no reference triangles')
    spacing = spacing or .25 * _scale(reference, zone)
    points, owner, area, used = sample_surface(tri, spacing, cap=cap, seed=5)
    normals, _ = _normals(tri)
    return points, normals[owner], area, tri


def _unit(v):
    v = np.asarray(v, float)
    return v / np.linalg.norm(v)


def _orthonormal(axis):
    axis = _unit(axis)
    seed = np.eye(3)[int(np.argmin(np.abs(axis)))]
    u = _unit(np.cross(axis, seed))
    return u, np.cross(axis, u)


def _circle_fit(xy):
    """Algebraic circle through 2D points: centre, radius."""
    a = np.column_stack([xy[:, 0], xy[:, 1], np.ones(len(xy))])
    b = -(xy[:, 0] ** 2 + xy[:, 1] ** 2)
    c = np.linalg.lstsq(a, b, rcond=None)[0]
    centre = -c[:2] / 2
    radius = math.sqrt(max(centre @ centre - c[2], 0))
    return centre, radius


def _angles_to_axis(theta, phi):
    return np.array([math.sin(theta) * math.cos(phi), math.sin(theta) * math.sin(phi), math.cos(theta)])


def _axis_to_angles(axis):
    axis = _unit(axis)
    return math.acos(np.clip(axis[2], -1, 1)), math.atan2(axis[1], axis[0])


def fit_primitive(points, normals, kind):
    from scipy.optimize import least_squares
    centroid = points.mean(axis=0)
    if kind == 'plane':
        # Without full_matrices=False numpy also makes a square matrix of all points: 4 GB for 23 000, 29 GB for 60 000.
        _, _, vt = np.linalg.svd(points - centroid, full_matrices=False)
        normal = vt[2]
        if normal @ normals.mean(axis=0) < 0:
            normal = -normal
        residual = (points - centroid) @ normal
        return {'point': _round(centroid), 'normal': _round(normal, 5)}, residual
    if kind == 'sphere':
        a = np.column_stack([2 * points, np.ones(len(points))])
        b = (points ** 2).sum(axis=1)
        c = np.linalg.lstsq(a, b, rcond=None)[0]
        centre = c[:3]
        radius = math.sqrt(max(c[3] + centre @ centre, 1e-12))

        def res(x):
            return np.linalg.norm(points - x[:3], axis=1) - x[3]
        solved = least_squares(res, np.r_[centre, radius], loss='soft_l1', f_scale=.05)
        return {'center': _round(solved.x[:3]), 'radius': round(float(solved.x[3]), 4)}, res(solved.x)
    # Axis of revolution-like shapes: most perpendicular to the normals.
    _, vectors = np.linalg.eigh(normals.T @ normals)
    axis = vectors[:, 0]
    u, v = _orthonormal(axis)
    rel = points - centroid
    centre2, radius = _circle_fit(np.column_stack([rel @ u, rel @ v]))
    centre = centroid + centre2[0] * u + centre2[1] * v
    theta, phi = _axis_to_angles(axis)

    def axis_frame(x):
        a = _angles_to_axis(x[0], x[1])
        return a, x[2:5]

    if kind == 'cylinder':
        def res(x):
            a, c = axis_frame(x)
            rel = points - c
            radial = np.linalg.norm(rel - np.outer(rel @ a, a), axis=1)
            return radial - x[5]
        solved = least_squares(res, np.r_[theta, phi, centre, radius], loss='soft_l1', f_scale=.05)
        a, c = axis_frame(solved.x)
        along = (points - c) @ a
        c = c + a * along.mean()
        return {'axis': _round(a, 5), 'point_on_axis': _round(c), 'radius': round(float(solved.x[5]), 4),
                'length_mm': round(float(along.max() - along.min()), 3)}, res(solved.x)
    if kind == 'cone':
        along = rel @ axis
        radial = np.linalg.norm(rel - np.outer(along, axis), axis=1)
        slope = np.polyfit(along, radial, 1)[0] if np.ptp(along) > 1e-6 else 0.
        half = math.atan(abs(slope)) or 1e-3
        if slope < 0:
            axis = -axis
            theta, phi = _axis_to_angles(axis)
        apex = centre - axis * (radius / max(math.tan(half), 1e-6))

        def res(x):
            a = _angles_to_axis(x[0], x[1])
            rel = points - x[2:5]
            h = rel @ a
            r = np.linalg.norm(rel - np.outer(h, a), axis=1)
            return r * math.cos(x[5]) - h * math.sin(x[5])
        solved = least_squares(res, np.r_[theta, phi, apex, half], loss='soft_l1', f_scale=.05,
                               bounds=([-np.inf, -np.inf, -np.inf, -np.inf, -np.inf, 1e-4],
                                       [np.inf, np.inf, np.inf, np.inf, np.inf, math.pi / 2 - 1e-4]))
        a = _angles_to_axis(solved.x[0], solved.x[1])
        return {'axis': _round(a, 5), 'apex': _round(solved.x[2:5]),
                'half_angle_deg': round(math.degrees(solved.x[5]), 3)}, res(solved.x)
    if kind == 'torus':
        # Axis: the direction of least spread of the points (a fillet ring lies across it).
        _, vectors = np.linalg.eigh(np.cov(rel.T))
        axis = vectors[:, 0]
        u, v = _orthonormal(axis)
        centre2, ring = _circle_fit(np.column_stack([rel @ u, rel @ v]))
        centre = centroid + centre2[0] * u + centre2[1] * v
        theta, phi = _axis_to_angles(axis)
        rho = np.linalg.norm((points - centre) - np.outer((points - centre) @ axis, axis), axis=1)
        tube = max(float(np.std(rho)) * 2, .1)

        def res(x):
            a = _angles_to_axis(x[0], x[1])
            rel = points - x[2:5]
            h = rel @ a
            r = np.linalg.norm(rel - np.outer(h, a), axis=1)
            return np.hypot(r - x[5], h) - x[6]
        solved = least_squares(res, np.r_[theta, phi, centre, ring, tube], loss='soft_l1', f_scale=.05)
        a = _angles_to_axis(solved.x[0], solved.x[1])
        return {'axis': _round(a, 5), 'center': _round(solved.x[2:5]), 'major_radius': round(float(solved.x[5]), 4),
                'minor_radius': round(float(abs(solved.x[6])), 4)}, res(solved.x)
    raise ProgramError('INVALID_ARGUMENT', 'fit type is plane, sphere, cylinder, cone or torus')


def probe_fit(reference, zone, kinds, inlier_mm):
    if zone is None:
        raise ProgramError('INVALID_ARGUMENT', 'fit needs zone: the region of the reference to fit')
    points, normals, area, tri = _zone_samples(reference, zone)
    inlier_mm = inlier_mm or .1 * _scale(reference, zone)
    results = []
    for kind in kinds:
        try:
            parameters, residual = fit_primitive(points, normals, kind)
        except ProgramError:
            raise
        except Exception as exc:
            results.append({'type': kind, 'error': f'{type(exc).__name__}: {exc}'})
            continue
        residual = np.abs(residual)
        results.append({'type': kind, **parameters, 'rms_mm': round(float(np.sqrt(np.mean(residual ** 2))), 4),
                        'p95_mm': round(float(np.percentile(residual, 95)), 4),
                        'max_mm': round(float(residual.max()), 4),
                        'inlier_share': round(float((residual <= inlier_mm).mean()), 4)})
    # The simplest primitive that fits about as well as the best one: a cylinder of radius
    # 800 mm over a 40 mm patch is a plane.
    complexity = {'plane': 0, 'sphere': 1, 'cylinder': 2, 'cone': 3, 'torus': 4}
    fitted = [r for r in results if 'rms_mm' in r]
    best = None
    if fitted:
        lowest = min(r['rms_mm'] for r in fitted)
        good = [r for r in fitted if r['rms_mm'] <= 1.5 * lowest + .005 and
                r['inlier_share'] >= max(f['inlier_share'] for f in fitted) - .02]
        best = min(good, key=lambda r: complexity[r['type']])['type']
    return {'samples': int(len(points)), 'zone_area_mm2': round(float(len(points) * area), 2),
            'inlier_mm': round(float(inlier_mm), 6), 'fits': results, 'best': best,
            'best_rule': 'simplest primitive within 1.5x the lowest rms (+0.005 mm) and the highest inlier share'}


# ---------------------------------------------------------------------------------------------
# components and symmetry
# ---------------------------------------------------------------------------------------------

def probe_components(reference, zone, limit):
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    tri = _crop(reference, zone)
    if not len(tri):
        raise ProgramError('ZONE_EMPTY', 'The zone holds no reference triangles')
    keys = np.round(tri.reshape(-1, 3) / 1e-5).astype(np.int64)
    _, vertex = np.unique(keys, axis=0, return_inverse=True)
    vertex = vertex.reshape(-1, 3)
    count = len(tri)
    rows = np.repeat(np.arange(count), 3)
    vertices = int(vertex.max()) + 1
    # Triangles sharing a vertex: connected through the bipartite triangle-vertex graph.
    bip = coo_matrix((np.ones(3 * count), (rows, count + vertex.reshape(-1))),
                     shape=(count + vertices, count + vertices))
    labels = connected_components(bip, directed=False)[1][:count]
    _, areas = _normals(tri)
    signed = np.einsum('ij,ij->i', tri[:, 0], np.cross(tri[:, 1], tri[:, 2])) / 6
    parts = []
    for label in np.unique(labels):
        members = labels == label
        pts = tri[members].reshape(-1, 3)
        parts.append({'triangles': int(members.sum()), 'area_mm2': round(float(areas[members].sum()), 2),
                      'volume_mm3': round(float(abs(signed[members].sum())), 2),
                      'bbox': [_round(pts.min(axis=0), 2), _round(pts.max(axis=0), 2)],
                      'center': _round(pts.mean(axis=0), 2)})
    parts.sort(key=lambda item: -item['area_mm2'])
    return {'components': len(parts), 'listed': min(len(parts), limit), 'parts': parts[:limit],
            'note': 'triangles sharing a vertex are one component; volume is exact for closed parts only'}


def probe_symmetry(reference, zone, axes):
    tri = _crop(reference, zone)
    if not len(tri):
        raise ProgramError('ZONE_EMPTY', 'The zone holds no reference triangles')
    scale = _scale(reference, zone)
    points, owner, area, spacing = sample_surface(tri, .5 * scale, cap=40000, seed=9)
    surface = Surface(tri, max(spacing, .75 * scale))
    results = []
    for axis in axes:
        index = 'XYZ'.index(axis)
        offset = float((points[:, index].min() + points[:, index].max()) / 2)
        history = []
        for _ in range(8):
            mirrored = points.copy()
            mirrored[:, index] = 2 * offset - mirrored[:, index]
            # On the way the median decides; the exact distances of every round took minutes on 510 962 facets.
            distance, nearest = surface.signed_distance(mirrored, exact=False)
            history.append(float(np.median(np.abs(distance))))
            # Move the plane by half the mean signed offset along the axis of the matched points.
            closest_axis = mirrored[:, index] - distance * surface.normals[nearest][:, index]
            delta = float(np.median(closest_axis - mirrored[:, index])) / 2
            offset += delta
            if abs(delta) < 1e-4:
                break
        mirrored = points.copy()
        mirrored[:, index] = 2 * offset - mirrored[:, index]
        # Exact where the plane is about a symmetry; elsewhere the distances are millimetres and an upper bound will do.
        distance, _ = surface.signed_distance(mirrored, exact=history[-1] <= .2)
        absolute = np.abs(distance)
        results.append({'plane': f'{axis} = {offset:.4f}', 'axis': axis, 'offset_mm': round(offset, 4),
                        'mean_mm': round(float(absolute.mean()), 4), 'median_mm': round(float(np.median(absolute)), 4),
                        'p95_mm': round(float(np.percentile(absolute, 95)), 4),
                        'share_within_0_2mm': round(float((absolute <= .2).mean()), 4)})
    # By the mean: the median is 0 for every plane that half of the surface is symmetric about (a plate with a boss at
    # one side), and the first of them was named the best.
    results.sort(key=lambda r: (r['mean_mm'], r['median_mm']))
    return {'candidates': results, 'best': results[0]['plane'] if results else None,
            'method': 'mirror the sampled surface in each axis plane, refine the offset, measure the mirrored samples '
                      'against the surface (mean, median and p95 distance); the least mean is the best'}


# ---------------------------------------------------------------------------------------------
# several meshes, the outermost part map and a height map in a frame (D2)
# ---------------------------------------------------------------------------------------------

def load_meshes(reference_mesh, transform, meshes):
    """[(label, triangles, info)] of reference_mesh and the extra meshes [{path, label, transform}]. A label
    defaults to the file name without suffix, a transform to the top-level one; labels are unique."""
    items = [{'path': reference_mesh, 'transform': transform, 'label': None}]
    if meshes is not None:
        if not isinstance(meshes, list) or not 1 <= len(meshes) <= MAX_EXTRA_MESHES:
            raise ProgramError('INVALID_ARGUMENT', f'meshes is a list of 1-{MAX_EXTRA_MESHES} {{path, label, transform}}')
        for index, item in enumerate(meshes):
            if not isinstance(item, dict) or 'path' not in item or set(item) - {'path', 'label', 'transform', 'node'}:
                raise ProgramError('INVALID_ARGUMENT', f'meshes[{index}] is {{path, label, transform, node}}')
            if item.get('label') is not None and (not isinstance(item['label'], str) or not item['label'].strip()):
                raise ProgramError('INVALID_ARGUMENT', f'meshes[{index}].label is a non-empty name')
            items.append({'path': item['path'], 'label': item.get('label') or item.get('node'),
                          'transform': item['transform'] if 'transform' in item else transform,
                          **({'node': item['node']} if item.get('node') else {})})
    explicit = [item['label'] for item in items if item['label']]
    if len(set(explicit)) != len(explicit):
        raise ProgramError('INVALID_ARGUMENT', 'meshes need different labels')
    loaded, used = [], set(explicit)
    for item in items:
        if item.get('node'):
            triangles, info = node_triangles(item['path'], item['node'], item['transform'])
        else:
            triangles, info = load_reference(item['path'], item['transform'])
        label = item['label']
        if not label:
            label, base, number = Path(str(item['path'])).stem, Path(str(item['path'])).stem, 2
            while label in used:
                label, number = f'{base}_{number}', number + 1
            used.add(label)
        loaded.append((label, triangles, info))
    return loaded


def scene_nodes(path):
    """[{node, triangles, bbox_mm}] of the meshes of a GLB/glTF scene in its own units, world placement applied
    (R-12: a game scene of 23 meshes was taken apart by six scripts of the agent's own)."""
    import trimesh
    scene = trimesh.load(str(path), force='scene')
    found = []
    for node in scene.graph.nodes_geometry:
        transform, geometry = scene.graph[node]
        mesh = scene.geometry.get(geometry)
        if mesh is None or not hasattr(mesh, 'faces') or not len(mesh.faces):
            continue
        points = trimesh.transformations.transform_points(np.asarray(mesh.vertices, float), transform)
        found.append({'node': str(node), 'geometry': str(geometry), 'triangles': int(len(mesh.faces)),
                      'bbox_mm': [[round(float(v), 4) for v in points.min(axis=0)],
                                  [round(float(v), 4) for v in points.max(axis=0)]]})
    return found


def node_triangles(path, node, transform=None):
    """(triangles in model mm, info) of one node of a GLB/glTF scene."""
    import trimesh
    from .mesh_compare import transform_matrix
    scene = trimesh.load(str(path), force='scene')
    if node not in scene.graph.nodes_geometry:
        names = sorted(str(n) for n in scene.graph.nodes_geometry)
        raise ProgramError('UNKNOWN_NODE', f'{Path(str(path)).name} has no mesh node {node!r}', nodes=names[:64])
    matrix, geometry = scene.graph[node]
    mesh = scene.geometry[geometry]
    placed = trimesh.transformations.transform_points(np.asarray(mesh.vertices, float), matrix)
    outer = transform_matrix(transform)
    placed = placed @ outer[:3, :3].T + outer[:3, 3]
    triangles = placed[np.asarray(mesh.faces)]
    return triangles, {'path': str(path), 'node': node, 'triangles': int(len(triangles))}


def fit_scale(triangles, size_mm):
    """The factor that brings the largest extent of the triangles to size_mm (fit_size_mm)."""
    points = np.asarray(triangles, float).reshape(-1, 3)
    extent = float((points.max(axis=0) - points.min(axis=0)).max())
    if extent <= 0:
        raise ProgramError('REFERENCE_EMPTY', 'The reference has no extent to scale')
    return float(size_mm) / extent


def _corners(segment):
    """The points of a segment without its last, which the next segment starts with."""
    kind, *rest = segment
    if kind == 'circle':
        (u, v), radius = rest
        return [(u + radius * math.cos(k * math.pi / 8.), v + radius * math.sin(k * math.pi / 8.)) for k in range(16)]
    return rest[0][:-1] if kind == 'spline' else rest[:-1]


def probe_planes(reference, zone, limit=12, min_area_mm2=1.):
    """Flat regions: facets of one normal (within about 1 degree) and one offset (0.05 mm), largest first, each with
    its normal, offset, area, box and true border: notches and holes stay - the flat
    faces of a low-poly model ready for a plane of the program."""
    from .mesh_faces import Welded, border_loops, segments_of
    from .mesh_numbers import _area, _counted, _segments, _written, plane_of
    triangles = reference if zone is None else reference[_in_zone(reference, zone)]
    cross = np.cross(triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0])
    area = np.linalg.norm(cross, axis=1) / 2.
    keep = area > 1e-9
    triangles, cross, area = triangles[keep], cross[keep], area[keep]
    normal = cross / (2 * area)[:, None]
    offset = np.einsum('ij,ij->i', triangles.mean(axis=1), normal)
    keys = np.column_stack([np.round(normal / .02).astype(int), np.round(offset / .05).astype(int)])
    groups = {}
    for index, key in enumerate(map(tuple, keys)):
        groups.setdefault(key, []).append(index)
    found = []
    for members in sorted(groups.values(), key=lambda m: -float(area[m].sum()))[:limit]:
        total = float(area[members].sum())
        if total < min_area_mm2:
            break
        n = normal[members].mean(axis=0)
        n /= np.linalg.norm(n)
        points = triangles[members].reshape(-1, 3)
        centre = points.mean(axis=0)
        plane = plane_of({'origin': (n * float(centre @ n)).tolist(), 'normal': n.tolist()})
        piece, loops = Welded(triangles[members]), []
        for corners, closed in border_loops(piece, np.arange(len(piece.faces))):
            local = piece.points[corners] - plane['origin']
            flat = np.column_stack([local @ plane['x'], local @ plane['y']])
            if closed and abs(_area(flat)) > 1e-6:
                loops.append((_area(flat), _segments(segments_of(flat, True, .05))))
        # The face lies on the left of its border: a loop that runs the other way round is a hole in it.
        loops.sort(key=lambda item: -item[0])
        segments = [segment for _, loop in loops for segment in loop]

        flat = np.array([at for segment in (loops[0][1] if loops else ()) for at in _corners(segment)][:96]).reshape(-1, 2)
        outline = np.round(plane['origin'] + flat @ np.array([plane['x'], plane['y']]), 3).tolist()
        found.append({'normal': [round(float(x), 5) for x in n], 'offset_mm': round(float(np.dot(centre, n)), 4),
                      'area_mm2': round(total, 3), 'facets': len(members),
                      'bbox_mm': [[round(float(x), 3) for x in points.min(axis=0)],
                                  [round(float(x), 3) for x in points.max(axis=0)]],
                      'outline_mm': outline, 'plane': _written(plane),
                      'border': ' + '.join(('hole: ' if size < 0 else '') + _counted(loop) for size, loop in loops[:12]),
                      **({'segments': segments} if len(segments) <= 24 else {})})
    return {'planes': found, 'method': 'facets grouped by normal (0.02) and offset (0.05 mm); outline_mm: corners of the '
                                       'largest border; segments: all borders for model.outline on plane (left out above '
                                       '24: expert_tools mesh_geometry(mode="cad_faces") gives them)'}


def probe_centerline(reference, zone, inlier_mm=None):
    """The axis and radius of a tube-like part inside zone (a cylinder fit) with the ends of the axis where the points
    of the zone reach along it (R-12: pipe axes were found by sections of the agent's own)."""
    if zone is None:
        raise ProgramError('INVALID_ARGUMENT', 'centerline needs a zone around one straight run of the tube')
    found = probe_fit(reference, zone, ['cylinder'], inlier_mm)
    cylinder = next((item for item in found.get('fits') or [] if item.get('type') == 'cylinder'), None)
    if not cylinder or 'axis' not in cylinder:
        return {**found, 'centerline': None}
    axis = np.asarray(cylinder['axis'], float)
    axis /= np.linalg.norm(axis)
    point = np.asarray(cylinder.get('point_on_axis'), float)
    points = reference[_in_zone(reference, zone)].reshape(-1, 3)
    t = (points - point) @ axis
    ends = [point + axis * float(t.min()), point + axis * float(t.max())]
    return {**found, 'centerline': {'start_mm': [round(float(v), 4) for v in ends[0]],
                                    'end_mm': [round(float(v), 4) for v in ends[1]],
                                    'radius_mm': cylinder.get('radius'), 'rms_mm': cylinder.get('rms_mm')}}


def probe_outline(reference, zone, frame, section=False, simplify_mm=.05):
    """The outline of the zone projected on a frame (or cut by its plane with section=true) as polygons in the plane
    coordinates of the program (Front: X, Y; Top: X, -Z; Right: -Z, Y; or {origin, normal, x_dir}): outer loops and
    holes ready for model.outline(..., coords='plane') (R-12: built in shapely outside the server)."""
    from shapely.geometry import Polygon
    if isinstance(frame, dict) and frame.get('plane') in NAMED_FRAMES and len(frame) == 1:
        frame = frame['plane']
    if isinstance(frame, str) and frame in NAMED_FRAMES:
        origin, x, y, n = (np.asarray(v, float) for v in NAMED_FRAMES[frame])
    elif isinstance(frame, dict) and {'origin', 'normal'} <= set(frame):
        origin, n = np.asarray(frame['origin'], float), np.asarray(frame['normal'], float)
        n /= np.linalg.norm(n)
        x = np.asarray(frame.get('x_dir') or ([0., 0., -1.] if abs(n[0]) > .9 else [1., 0., 0.]), float)
        x = x - np.dot(x, n) * n
        x /= np.linalg.norm(x)
        y = np.cross(n, x)
    else:
        raise ProgramError('INVALID_ARGUMENT', "outline takes frame {plane: 'Front' | 'Top' | 'Right'} or "
                           '{origin, normal, x_dir}')
    triangles = reference if zone is None else reference[_in_zone(reference, zone)]
    if section:
        # An open mesh (a missing face, a zone cut out of a hull) gave no polygons.
        from .mesh_faces import Welded, strips
        from .mesh_numbers import _joined, section_chains
        mesh = Welded(triangles)
        plane = {'origin': origin, 'x': x, 'y': y, 'normal': n}
        chains, joins = _joined(section_chains(mesh, strips(mesh)[1], plane), math.inf)
        if not chains:
            return {'polygons': [], 'note': 'the plane does not cut the zone'}
        region = None
        # Loops one inside the other: every second one is a hole.
        for shape in sorted((Polygon(np.column_stack([(points - origin) @ x, (points - origin) @ y])).buffer(0)
                             for points, _ in chains), key=lambda item: -item.area):
            region = shape if region is None else region.symmetric_difference(shape)
        parts = list(region.geoms) if hasattr(region, 'geoms') else [region]
    else:
        from .projected_outline import covered
        parts = covered(np.stack([(triangles - origin) @ x, (triangles - origin) @ y], axis=-1))
    polygons = []
    for part in parts:
        if part.geom_type != 'Polygon' or part.area < 1e-6:
            continue
        part = part.simplify(simplify_mm)
        polygons.append({'outer': [[round(float(a), 4), round(float(b), 4)] for a, b in list(part.exterior.coords)[:-1]],
                         'holes': [[[round(float(a), 4), round(float(b), 4)] for a, b in list(ring.coords)[:-1]]
                                   for ring in part.interiors],
                         'area_mm2': round(float(part.area), 3)})
    polygons.sort(key=lambda item: -item['area_mm2'])
    gaps = [{'gap_mm': round(gap, 4), 'from': _round(a), 'to': _round(b)} for a, b, gap in joins] if section else []
    return {'frame': frame, 'section': bool(section), 'polygons': polygons[:32],
            **({'open_mesh': True, 'closed_by_lines': gaps[:20]} if gaps else {}),
            'note': "model.outline(name, plane, [('line', a, b) ...], coords='plane') takes each outer loop and its "
                    'holes'}


def _indexed(triangles):
    flat = np.asarray(triangles, float).reshape(-1, 3)
    vertices, inverse = np.unique(np.round(flat, 6), axis=0, return_inverse=True)
    return vertices, inverse.reshape(-1, 3)


def _in_zone(triangles, zone):
    """Mask of the triangles whose centroid lies inside zone ([[x0, y0, z0], [x1, y1, z1]])."""
    centre = np.asarray(triangles, float).mean(axis=1)
    low, high = np.asarray(zone[0], float), np.asarray(zone[1], float)
    return np.all((centre >= low) & (centre <= high), axis=1)


def frame_and_grid(frame, box, step_mm, direction, zone):
    """(frame, grid) of a map: the frame and box given, or a view along the axis direction onto the zone (the plane
    on the +direction face of the zone, rays toward -direction: the surface highest along direction is met)."""
    from .model_probe import parse_frame, parse_grid
    if frame is not None:
        if box is None:
            raise ProgramError('INVALID_ARGUMENT', 'frame needs box [a0, a1, b0, b1]: mm along its u and v')
        # '+Z' is the declared default of direction, which some clients fill in: it was not chosen.
        if direction not in (None, '+Z') or zone is not None:
            raise ProgramError('INVALID_ARGUMENT', 'frame and box set the region: leave out direction and zone')
        return parse_frame(frame), parse_grid(box, step_mm)
    if box is not None:
        raise ProgramError('INVALID_ARGUMENT', 'box [a0, a1, b0, b1] goes with frame; without one give zone')
    if zone is None:
        raise ProgramError('INVALID_ARGUMENT', 'give frame {origin, u, v, w} and box, or zone [[min], [max]] and '
                                               'direction')
    axis, a, b, sign = _plane_axes(direction or '+Z')
    low, high = zone
    origin = np.zeros(3)
    origin[axis] = high[axis] if sign > 0 else low[axis]
    parsed = parse_frame({'origin': origin.tolist(), 'u': np.eye(3)[a].tolist(), 'v': np.eye(3)[b].tolist(),
                          'w': (-sign * np.eye(3)[axis]).tolist()})
    extent = max(float(high[a] - low[a]), float(high[b] - low[b]))
    grid = parse_grid([float(low[a]), float(high[a]), float(low[b]), float(high[b])],
                      step_mm if step_mm is not None else max(extent / 300., 1e-3))
    return parsed, grid


def label_boundaries(label, depth, frame, grid, names):
    """Lines between neighbouring grid cells of different labels, per label pair: oriented with the first label on
    the left, in frame (a, b) and on the outermost surface. The cell edges form a staircase, as long as 8 r around a
    circle of radius r whatever the step; simplified within one step it measures the boundary within a few percent
    (a disc r 5: 31.9 mm at step 0.25, 32.5 at 0.5, against 31.4), and the length is taken from that line."""
    from .mesh_features import chain_segments, polyline_length
    a, b, step = np.asarray(grid['a'], float), np.asarray(grid['b'], float), float(grid['step'])
    pieces = {}
    left, right = label[:, :-1], label[:, 1:]
    for j, i in zip(*np.nonzero((left != right) & (left >= 0) & (right >= 0))):
        p, q = int(left[j, i]), int(right[j, i])
        x, low, high = a[i] + step / 2, b[j] - step / 2, b[j] + step / 2
        # Going +b the left side is -a, where p lies.
        pieces.setdefault((min(p, q), max(p, q)), []).append([[x, low], [x, high]] if p < q else [[x, high], [x, low]])
    below, above = label[:-1, :], label[1:, :]
    for j, i in zip(*np.nonzero((below != above) & (below >= 0) & (above >= 0))):
        p, q = int(below[j, i]), int(above[j, i])
        y, low, high = b[j] + step / 2, a[i] - step / 2, a[i] + step / 2
        # Going +a the left side is +b, where q lies.
        pieces.setdefault((min(p, q), max(p, q)), []).append([[low, y], [high, y]] if q < p else [[high, y], [low, y]])
    rows, columns = depth.shape

    def lift(points):
        """Model points on the outermost surface: the nearest of the four depths around each point."""
        result = []
        for pa, pb in points:
            i0 = int(np.clip(np.floor((pa - a[0]) / step), 0, columns - 1))
            j0 = int(np.clip(np.floor((pb - b[0]) / step), 0, rows - 1))
            block = depth[j0:min(j0 + 2, rows), i0:min(i0 + 2, columns)]
            finite = block[np.isfinite(block)]
            if not len(finite):
                result.append(None)
                continue
            result.append(_round(frame['origin'] + pa * frame['u'] + pb * frame['v'] + float(finite.min()) *
                                 frame['w'], 4))
        return result

    from .model_probe import _simplify2d
    boundaries = []
    for (p, q), segments in pieces.items():
        lines, total = [], 0.
        for points, closed in chain_segments(np.asarray(segments, float), tolerance=step * 1e-3):
            ring = np.vstack([points, points[:1]]) if closed else points
            simple = _simplify2d(ring, step)
            length = polyline_length(simple, False)
            total += length
            lines.append({'closed': bool(closed), 'length_mm': round(length, 3), 'points_ab': _round(simple, 4),
                          'points_mm': lift(simple)})
        lines.sort(key=lambda line: -line['length_mm'])
        boundaries.append({'between': [names[p], names[q]], 'length_mm': round(total, 3), 'polylines': lines})
    boundaries.sort(key=lambda item: -item['length_mm'])
    return boundaries


def _listed(boundaries):
    """The boundaries for the answer: the longest pairs and lines, each line at most MAX_LISTED_POINTS points."""
    from .model_probe import _simplify2d
    listed = []
    for item in boundaries[:MAX_BOUNDARIES]:
        lines = []
        for line in item['polylines'][:MAX_LISTED_POLYLINES]:
            line = dict(line)
            if len(line['points_ab']) > MAX_LISTED_POINTS:
                keep = np.linspace(0, len(line['points_ab']) - 1, MAX_LISTED_POINTS).round().astype(int)
                line['points_ab'] = [line['points_ab'][k] for k in keep]
                line['points_mm'] = [line['points_mm'][k] for k in keep]
                line['thinned'] = True
            lines.append(line)
        listed.append({**item, 'polylines': lines, 'polyline_count': len(item['polylines'])})
    return listed


def probe_outermost(parts, frame, grid, directory, image):
    """Which mesh is outermost at every node of the frame grid (met first along w), the area of each and the lines
    between them: where the reference changes from body to black plastic or lamp, the colour boundaries."""
    from .model_probe import bodies_depths, frame_record, grid_record, write_json, write_npz
    names = [name for name, _, _ in parts]
    depth, label, normal = bodies_depths([(name, triangles) for name, triangles, _ in parts], frame, grid)
    hit = int((label >= 0).sum())
    if not hit:
        raise ProgramError('ZONE_EMPTY', 'None of the meshes lies ahead of the frame plane inside the box')
    cell = float(grid['step']) ** 2
    counts = [(int((label == index).sum()), name) for index, name in enumerate(names)]
    boundaries = label_boundaries(label, depth, frame, grid, names)
    folder = _directory(directory)
    folder.mkdir(parents=True, exist_ok=True)
    result = {'frame': frame_record(frame), 'grid': grid_record(grid),
              'coverage': round(hit / label.size, 4),
              'labels': [{'label': name, 'area_mm2': round(count * cell, 3), 'share': round(count / hit, 4)}
                         for count, name in sorted(counts, key=lambda item: -item[0])],
              'boundaries': _listed(boundaries), 'boundary_pairs': len(boundaries),
              'rule': 'every grid node takes the label of the mesh met first along w; boundaries follow the cell '
                      'edges between labels, the first label of a pair on the left of the line',
              'npz_path': write_npz(folder, 'outermost', frame, grid, label=label, labels=np.array(names),
                                    depth=depth, normal=normal),
              'details_path': write_json(folder, 'outermost_boundaries', {'labels': names, 'boundaries': boundaries})}
    if image:
        result['images'] = [_label_image(label, names, boundaries, grid, folder)]
    return result


def _label_image(label, names, boundaries, grid, folder):
    from .model_probe import _upscaled
    rgb = np.full(label.shape + (3,), 255.)
    for index in range(len(names)):
        rgb[label == index] = LABEL_COLOURS[index % len(LABEL_COLOURS)]
    edge = np.zeros(label.shape, bool)
    edge[:, :-1] |= (label[:, :-1] != label[:, 1:]) & (label[:, :-1] >= 0) & (label[:, 1:] >= 0)
    edge[:-1, :] |= (label[:-1, :] != label[1:, :]) & (label[:-1, :] >= 0) & (label[1:, :] >= 0)
    rgb[edge] = (20, 20, 20)
    path = folder / f'outermost_{uuid.uuid4().hex[:6]}.png'
    _upscaled(rgb).save(path)
    legend = ', '.join(f'{name}: rgb{LABEL_COLOURS[i % len(LABEL_COLOURS)]}' for i, name in enumerate(names))
    return {'view': 'outermost_part_map', 'path': str(path), 'kind': 'label_map',
            'legend': f'a right, b up; {legend}; black: boundaries; white: none'}


def probe_height_frame(reference, frame, grid, points, threshold_mm, directory, image, base='plane'):
    """height_map of the reference in a frame of your own, as probe_model measures the built part: depths along w,
    the base (plane or quadratic), RECESS/BUMP, values at points (a, b), npz."""
    from .model_probe import frame_record, grid_record, height_image, height_summary, mesh_depths, public, write_npz
    depth, normal = mesh_depths(reference, frame, grid)
    summary = height_summary(depth, grid, frame, threshold_mm, points, base=base)
    if not summary['nodes_hit']:
        raise ProgramError('ZONE_EMPTY', 'Nothing of the reference lies ahead of the frame plane inside the box')
    folder = _directory(directory)
    folder.mkdir(parents=True, exist_ok=True)
    result = {'frame': frame_record(frame), 'grid': grid_record(grid), **public(summary),
              'npz_path': write_npz(folder, 'height_map', frame, grid, depth=depth, normal=normal)}
    if image:
        result['images'] = [height_image(depth, summary['_residual'], summary['_threshold'], folder, 'height_map')]
    return result


# ---------------------------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------------------------

def probe_reference(reference_mesh, mode, *, transform=None, zone=None, views=None, cameras=None, size=900,
                    sections=None, direction=None, step_mm=None, points=None, threshold_mm=None,
                    crease_angle_deg=25., max_lines=20, fit=None, inlier_mm=None, limit=30, axes=None,
                    directory=None, image=None, model_triangles=None, meshes=None, frame=None, box=None, base='plane',
                    section=False, fit_size_mm=None):
    if mode not in MODES:
        raise ProgramError('INVALID_ARGUMENT', 'mode is one of ' + ', '.join(MODES))
    if (frame is not None or box is not None) and mode not in FRAME_MODES + ('outline',):
        raise ProgramError('INVALID_ARGUMENT', 'frame and box apply to mode=height_map and outermost_part_map')
    if base not in ('plane', 'quadratic'):
        raise ProgramError('INVALID_ARGUMENT', 'base is plane (the default) or quadratic (a face curved within the zone)')
    if base != 'plane' and mode != 'height_map':
        raise ProgramError('INVALID_ARGUMENT', 'base applies to mode=height_map')
    # Numbers first: only render answers with images unless asked.
    image = (mode in ('render', 'outermost_part_map')) if image is None else bool(image)
    started = time.perf_counter()
    if mode == 'nodes':
        # R-12: the meshes of a GLB/glTF scene, to pick with meshes=[{path, node, label}].
        nodes = scene_nodes(reference_mesh)
        answer = {'mode': 'nodes', 'reference': str(reference_mesh), 'nodes': nodes[:200], 'count': len(nodes),
                  'units': 'the scene\'s own (a GLB has no unit), before transform',
                  'elapsed_ms': round((time.perf_counter() - started) * 1000)}
        if nodes:
            # MCP check of 6.46.0rc58: a scene in metres read as a 0.6 mm model with no word about it.
            low = np.min([item['bbox_mm'][0] for item in nodes], axis=0)
            high = np.max([item['bbox_mm'][1] for item in nodes], axis=0)
            size = float(np.max(high - low))
            answer['scene_size'] = round(size, 6)
            if size < 20.:
                answer['hint'] = (f'the scene is {size:g} units across: in metres it is {size * 1000:g} mm; pass '
                                  'fit_size_mm (its real size) or transform {scale: 1000} to the other modes')
        return answer
    parts = load_meshes(reference_mesh, transform, meshes)
    fitted = None
    if fit_size_mm is not None:
        # R-12: a reference without a scale (a game scene) brought to its real size by its largest extent.
        if isinstance(fit_size_mm, bool) or not isinstance(fit_size_mm, (int, float)) or not fit_size_mm > 0:
            raise ProgramError('INVALID_ARGUMENT', 'fit_size_mm is the real largest extent in mm')
        factor = fit_scale(np.concatenate([triangles for _, triangles, _ in parts]), fit_size_mm)
        parts = [(label, triangles * factor, item) for label, triangles, item in parts]
        fitted = {'scale': round(factor, 9), 'note': 'pass transform {scale: ...} (times any scale of transform) to '
                                                     'compare_mesh and the other tools for the same size'}
    reference = parts[0][1] if len(parts) == 1 else np.concatenate([triangles for _, triangles, _ in parts])
    info = dict(parts[0][2])
    if fitted:
        info['fitted_scale'] = fitted
    if len(parts) > 1:
        info['triangles'] = int(len(reference))
        info['meshes'] = [{'label': name, 'path': item['path'], 'triangles': item['triangles']}
                          for name, _, item in parts]
    box_zone = _zone(zone)
    if mode == 'outermost_part_map':
        if len(parts) < 2:
            raise ProgramError('INVALID_ARGUMENT', 'outermost_part_map needs meshes: [{path, label}] beside '
                                                   'reference_mesh')
        parsed, grid = frame_and_grid(frame, box, step_mm, direction, box_zone)
        data = probe_outermost(parts, parsed, grid, directory, image)
    elif mode == 'height_map' and frame is not None:
        parsed, grid = frame_and_grid(frame, box, step_mm, direction, box_zone)
        data = probe_height_frame(reference, parsed, grid, points, threshold_mm, directory, image, base)
    elif mode == 'render':
        if not isinstance(size, int) or not 256 <= size <= 1600:
            raise ProgramError('INVALID_ARGUMENT', 'size is an integer in [256, 1600]')
        data = probe_render(reference, model_triangles, views, cameras, box_zone, size, directory)
    elif mode == 'sections':
        data = probe_sections(reference, sections, box_zone, directory, image)
    elif mode == 'height_map':
        data = probe_height_map(reference, direction or '+Z', box_zone, step_mm, points, threshold_mm, directory,
                                image, base)
    elif mode == 'feature_lines':
        data = probe_feature_lines(reference, box_zone, float(crease_angle_deg), step_mm, int(max_lines), directory,
                                   image)
    elif mode == 'fit':
        kinds = fit or ['plane', 'sphere', 'cylinder']
        if not isinstance(kinds, list) or any(k not in {'plane', 'sphere', 'cylinder', 'cone', 'torus'} for k in kinds):
            raise ProgramError('INVALID_ARGUMENT', 'fit is a list of plane, sphere, cylinder, cone, torus')
        data = probe_fit(reference, box_zone, kinds, None if inlier_mm is None else float(inlier_mm))
    elif mode == 'components':
        data = probe_components(reference, box_zone, int(limit))
    elif mode == 'planes':
        data = probe_planes(reference, box_zone, int(limit))
    elif mode == 'centerline':
        data = probe_centerline(reference, box_zone, None if inlier_mm is None else float(inlier_mm))
    elif mode == 'outline':
        data = probe_outline(reference, box_zone, frame or {'plane': 'Front'}, section=bool(section))
    else:
        chosen = axes or ['X', 'Y', 'Z']
        if not isinstance(chosen, list) or any(a not in {'X', 'Y', 'Z'} for a in chosen):
            raise ProgramError('INVALID_ARGUMENT', 'axes is a list of X, Y, Z')
        data = probe_symmetry(reference, box_zone, chosen)
    return {'mode': mode, 'reference': {key: info[key] for key in ('path', 'triangles', 'watertight', 'meshes', 'fitted_scale')
                                        if key in info},
            **({'zone': [_round(box_zone[0]), _round(box_zone[1])]} if box_zone is not None else {}), **data,
            'elapsed_ms': round((time.perf_counter() - started) * 1000), 'cad_entities_created': 0}
