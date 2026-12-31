"""The camera of a photograph from points known on the model, the model drawn over the photograph and the way back from a
pixel into the model; COM-free.

A user draws on a photo where a part goes; twelve scripts solved the camera again, and two parts were made twice because
the drawing was understood wrongly.
"""

from __future__ import annotations

import hashlib
import math
from pathlib import Path

import numpy as np

from .shape_program import ProgramError

FOCALS = (.6, 1., 1.6, 3., 8.)      # of the longer side of the picture, to start from
ORTHOGRAPHIC_FOCAL = 60.            # a camera farther than this many picture widths sees in parallel
GOOD_PX = 2.
OUTLIER = 4.                        # times the error left without a point, before it is called suspect
MAX_POINTS = 256


def _rotation(vector):
    """Rotation matrix of a rotation vector (Rodrigues)."""
    angle = float(np.linalg.norm(vector))
    if angle < 1e-12:
        return np.eye(3)
    x, y, z = np.asarray(vector, float) / angle
    cross = np.array([[0., -z, y], [z, 0., -x], [-y, x, 0.]])
    return np.eye(3) + math.sin(angle) * cross + (1. - math.cos(angle)) * cross @ cross


def _starts(model, px):
    """[(rows right, down, forward), px per mm] of parallel views that fit the points: one, or two mirrored ones when the
    points lie in a plane."""
    middle, centre = model.mean(axis=0), px.mean(axis=0)
    space, seen = model - middle, px - centre
    _, sizes, axes = np.linalg.svd(space, full_matrices=False)
    if sizes[1] < 1e-6 * max(sizes[0], 1e-12):
        raise ProgramError('POINTS_ON_A_LINE', 'the points lie on one line of the model: a camera needs points that spread '
                           'over a face at least, better over the depth')
    flat = sizes[2] < 1e-3 * sizes[0]
    found = np.linalg.lstsq(space, seen, rcond=1e-3 if flat else None)[0].T          # rows a and b: u and v per mm
    ways = [found]
    if flat:
        normal, (a, b) = axes[2], found
        # a and b miss their parts along the normal: |a| = |b| and a at right angles to b give two mirrored answers.
        p, q = float(a @ b), float(b @ b - a @ a)
        square = (q + math.hypot(q, 2. * p)) / 2.
        along = math.sqrt(max(square, 0.))
        other = -p / along if along > 1e-12 else math.sqrt(max(-q, 0.))
        ways = [np.array([a + side * along * normal, b + side * other * normal]) for side in (1., -1.)]
    answers = []
    for a, b in ways:
        scale = (np.linalg.norm(a) + np.linalg.norm(b)) / 2.
        if scale < 1e-12:
            continue
        right, down = a / np.linalg.norm(a), b / np.linalg.norm(b)
        u, _, v = np.linalg.svd(np.array([right, down]), full_matrices=False)
        right, down = u @ v                                                      # the nearest pair at right angles
        answers.append((np.array([right, down, np.cross(right, down)]), scale))
    return answers


def project(camera, points):
    """(N, 3) of model points: pixels right, pixels down, depth in mm in front of the eye."""
    points = np.asarray(points, float).reshape(-1, 3)
    axes = np.array([camera['right'], camera['down'], camera['direction']], float)
    if camera['kind'] == 'orthographic':
        local = (points - np.asarray(camera['centre_mm'], float)) @ axes.T
        return np.column_stack([np.asarray(camera['centre_px']) + camera['px_per_mm'] * local[:, :2], local[:, 2]])
    local = (points - np.asarray(camera['eye_mm'], float)) @ axes.T
    depth = local[:, 2]
    with np.errstate(divide='ignore', invalid='ignore'):
        flat = local[:, :2] / depth[:, None]
    bent = 1. + camera.get('k1', 0.) * (flat ** 2).sum(axis=1)
    return np.column_stack([np.asarray(camera['centre_px']) + camera['focal_px'] * flat * bent[:, None], depth])


def rays(camera, px):
    """(origins, unit directions) of the lines of sight through pixels."""
    px = np.asarray(px, float).reshape(-1, 2)
    right, down, forward = (np.asarray(camera[key], float) for key in ('right', 'down', 'direction'))
    offset = px - np.asarray(camera['centre_px'], float)
    if camera['kind'] == 'orthographic':
        at = np.asarray(camera['centre_mm'], float) + (offset @ np.array([right, down])) / camera['px_per_mm']
        return at - 1e4 * forward, np.repeat(forward[None], len(px), axis=0)
    flat = wanted = offset / camera['focal_px']
    for _ in range(20):                         # the lens bends the picture: undone step by step
        flat = wanted / (1. + camera.get('k1', 0.) * (flat ** 2).sum(axis=1))[:, None]
    ways = flat @ np.array([right, down]) + forward
    return np.repeat(np.asarray(camera['eye_mm'], float)[None], len(px), axis=0), \
        ways / np.linalg.norm(ways, axis=1)[:, None]


def _camera(kind, values, size, middle, free_centre, lens):
    """The camera a vector of unknowns stands for."""
    turn = _rotation(values[1][:3]) @ values[0]
    base = {'kind': kind, 'size_px': [int(v) for v in size], 'right': turn[0], 'down': turn[1], 'direction': turn[2]}
    x = values[1]
    if kind == 'orthographic':
        # The points of the picture move along the view as they like: its centre is taken beside the points.
        return {**base, 'px_per_mm': math.exp(x[3]), 'centre_px': [size[0] / 2. + x[4], size[1] / 2. + x[5]],
                'centre_mm': middle}
    centre = [size[0] / 2., size[1] / 2.]
    rest = list(x[7:])
    if free_centre:
        centre = [centre[0] + rest.pop(0), centre[1] + rest.pop(0)]
    eye = middle + turn.T @ np.array([x[4], x[5], -math.exp(x[6])])
    return {**base, 'focal_px': math.exp(x[3]), 'centre_px': centre, 'eye_mm': eye, **({'k1': rest.pop(0)} if lens else {})}


def _fitted(kind, model, px, size, free_centre=False, lens=False):
    """(camera, error of every point in px) with the least squares of the errors."""
    from scipy.optimize import least_squares
    middle, long = model.mean(axis=0), float(max(size))
    best, tried = None, False
    for turn, scale in _starts(model, px):
        centre = px.mean(axis=0) - np.asarray(size, float) / 2.
        tries = [None] if kind == 'orthographic' else FOCALS
        for focal in tries:
            if focal is None:
                start = [0., 0., 0., math.log(scale), centre[0], centre[1]]
            else:
                f = focal * long
                start = [0., 0., 0., math.log(f), -centre[0] / scale, -centre[1] / scale, math.log(f / scale)]
                start += [0., 0.] * free_centre + [0.] * lens

            def off(x, turn=turn):
                found = project(_camera(kind, (turn, x), size, middle, free_centre, lens), model)
                error = found[:, :2] - px
                behind = found[:, 2] <= 1e-6
                error[behind & (kind == 'perspective')] = 1e4
                return np.nan_to_num(error, nan=1e4, posinf=1e4, neginf=-1e4).ravel()
            if len(start) > 2 * len(model):
                continue
            tried = True
            try:
                solved = least_squares(off, start, method='lm', max_nfev=600)
                camera = _camera(kind, (turn, solved.x), size, middle, free_centre, lens)
            except (ValueError, OverflowError, np.linalg.LinAlgError):          # points no camera could have seen
                continue
            if best is None or solved.cost < best[0]:
                best = (float(solved.cost), camera, np.linalg.norm(solved.fun.reshape(-1, 2), axis=1))
    if best is None and tried:
        raise ProgramError('CAMERA_NOT_FOUND', 'no camera sees these model points at these pixels: check that every px '
                           'belongs to its model point and that model is in mm', argument='points')
    if best is None:
        raise ProgramError('TOO_FEW_POINTS', f'{len(model)} points are too few for this camera')
    return best[1], best[2]


def _rms(errors):
    return float(np.sqrt(np.mean(np.square(errors))))


def clean(camera):
    """The camera as numbers for an answer; the same dict goes back into the other tools."""
    digits = {'right': 9, 'down': 9, 'direction': 9, 'eye_mm': 4, 'centre_mm': 4, 'centre_px': 3, 'focal_px': 4,
              'px_per_mm': 7, 'k1': 7}
    found = {}
    for key, value in camera.items():
        if key in digits:
            value = [round(float(v), digits[key]) for v in value] if np.ndim(value) else round(float(value), digits[key])
        found[key] = value
    if 'down' in found:
        found['up'] = [-v if v else 0. for v in found['down']]
    return found


def solve_camera(points, size, kind='auto', cropped=False, lens=False):
    """{camera, rms_px, max_px, points: [{model, px, off_px}], suspect} of a picture of size (width, height)."""
    if not isinstance(points, (list, tuple)) or not 4 <= len(points) <= MAX_POINTS:
        raise ProgramError('TOO_FEW_POINTS', f'points is a list of 4 to {MAX_POINTS} of {{model: [x, y, z], px: [u, v]}}; '
                           '6 or more, spread over the depth, make a safe camera')
    try:
        model = np.array([[float(v) for v in item['model']] for item in points])
        px = np.array([[float(v) for v in item['px']] for item in points])
        assert model.shape == (len(points), 3) and px.shape == (len(points), 2) and np.isfinite(model).all() and \
            np.isfinite(px).all()
    except (KeyError, TypeError, ValueError, AssertionError):
        raise ProgramError('INVALID_ARGUMENT', 'every point is {model: [x, y, z] in mm, px: [u, v] of the picture}',
                           argument='points') from None

    def solved(model, px):
        found = {}
        if kind in ('auto', 'perspective'):
            free, bent = bool(cropped) and len(model) >= 6, bool(lens) and len(model) >= 7
            found['perspective'] = _fitted('perspective', model, px, size, free, bent)
        if kind in ('auto', 'orthographic'):
            found['orthographic'] = _fitted('orthographic', model, px, size)
        if len(found) == 1:
            return next(iter(found.values()))
        near, far = found['perspective'], found['orthographic']
        parallel = near[0]['focal_px'] > ORTHOGRAPHIC_FOCAL * max(size) or _rms(far[1]) <= 1.05 * _rms(near[1]) + .02
        return far if parallel else near
    camera, errors = solved(model, px)
    worst = int(np.argmax(errors))
    answer = {'camera': clean(camera), 'rms_px': round(_rms(errors), 3), 'max_px': round(float(errors[worst]), 3),
              'points': [{'model': [round(float(v), 4) for v in a], 'px': [round(float(v), 2) for v in b],
                          'off_px': round(float(e), 2)} for a, b, e in zip(model, px, errors)]}
    if len(model) >= 7 and errors[worst] > GOOD_PX:
        # One point named or clicked wrongly bends the whole camera: is all well without one of them?
        rest = []
        for index in np.argsort(errors)[::-1][:4]:
            kept = np.arange(len(model)) != index
            try:
                other = solved(model[kept], px[kept])
            except ProgramError:
                continue
            rest.append((_rms(other[1]), int(index), other[0]))
        if rest:
            left, index, other = min(rest, key=lambda item: item[0])
            if left * OUTLIER < _rms(errors):
                away = float(np.linalg.norm(project(other, model[index:index + 1])[0, :2] - px[index]))
                answer['suspect'] = {'point': index + 1, 'rms_px_without_it': round(left, 3), 'off_px': round(away, 1)}
    return answer


def camera_of(given):
    """The camera of an argument: an answer of solve_camera, its camera, or a frame of observe_model with mapping."""
    if isinstance(given, dict) and isinstance(given.get('camera'), dict):
        given = given['camera']
    if isinstance(given, dict) and isinstance(given.get('mapping'), dict):
        given = given['mapping']
    needed = {'perspective': ('focal_px', 'centre_px', 'eye_mm', 'right', 'down', 'direction'),
              'orthographic': ('px_per_mm', 'centre_px', 'centre_mm', 'right', 'down')}
    kind = given.get('kind', 'orthographic') if isinstance(given, dict) else None
    if kind not in needed or any(key not in given for key in needed[kind]):
        raise ProgramError('INVALID_CAMERA', 'camera is the one solve_camera answers with, or a picture of observe_model '
                           'with its mapping', argument='camera')
    found = {**given, 'kind': kind}
    for key in ('right', 'down', 'eye_mm', 'centre_mm', 'centre_px', 'direction'):
        if key in found:
            found[key] = np.asarray(found[key], float)
    if 'direction' not in found:
        found['direction'] = np.cross(found['right'], found['down'])
    return found


def image_size(path):
    """(width, height) of a picture file as it is shown (a phone turns its photos by a tag, not by the pixels)."""
    from PIL import Image, ImageOps
    file = Path(str(path))
    if not file.is_absolute() or not file.is_file():
        raise ProgramError('INVALID_PATH', f'image is the absolute path of a picture, not {path!r}', argument='image')
    try:
        with Image.open(file) as image:
            return ImageOps.exif_transpose(image).size
    except Exception as exc:
        raise ProgramError('IMAGE_READ_FAILED', f'{file.name} could not be read as a picture: {exc}'[:300]) from None


def overlay(image, camera, meshes, target, width=1600, fill=.18, points=None):
    """The picture with the visible edges of meshes {name: triangles in mm} over it, every component in its colour.
    Answers {path, sha256, size_px, colours, not_in_picture}."""
    from PIL import Image, ImageDraw, ImageOps
    from .mesh_painter import _outline, front_triangles
    from .reference_probe import PALETTE
    with Image.open(image) as source:
        photo = ImageOps.exif_transpose(source).convert('RGB')
    scale = min(1., width / max(photo.size))
    if 'size_px' in camera and tuple(int(v) for v in camera['size_px']) != photo.size:
        raise ProgramError('CAMERA_OF_ANOTHER_PICTURE', f"the camera is of a picture of {camera['size_px']} px, this one "
                           f'has {list(photo.size)}', argument='image')
    if scale < 1.:
        photo = photo.resize((round(photo.width * scale), round(photo.height * scale)), Image.LANCZOS)
    names, kept, missing = [], [], []
    for name, triangles in meshes.items():
        triangles = np.asarray(triangles, float).reshape(-1, 3, 3)
        seen = project(camera, triangles)
        depth = seen[:, 2].reshape(-1, 3)
        if camera['kind'] == 'perspective':
            front = (depth > 1e-3).all(axis=1)
            triangles, seen = triangles[front], seen.reshape(-1, 3, 3)[front].reshape(-1, 3)
        inside = len(seen) and ((seen[:, 0].max() >= 0) and (seen[:, 1].max() >= 0) and
                                (seen[:, 0].min() <= photo.width / scale) and (seen[:, 1].min() <= photo.height / scale))
        if inside:
            names.append(name)
            kept.append(triangles)
        else:
            missing.append(name)
    colours = {name: PALETTE[index % len(PALETTE)] for index, name in enumerate(names)}
    if names:
        every = np.concatenate(kept)
        starts = np.cumsum([0] + [len(item) for item in kept])

        def eye(at):
            seen = project(camera, at)
            # 1 / depth is straight across a flat triangle of a perspective picture, the depth itself is not.
            far = seen[:, 2] if camera['kind'] == 'orthographic' else -1. / seen[:, 2]
            return np.column_stack([seen[:, :2] * scale, far])
        front = front_triangles(every, eye, photo.size)
        shown = front >= 0
        owner = np.full(front.shape, -1, np.int64)
        owner[shown] = np.searchsorted(starts, front[shown], side='right') - 1
        normals = np.cross(every[:, 1] - every[:, 0], every[:, 2] - every[:, 0])
        normals /= np.maximum(np.linalg.norm(normals, axis=1), 1e-15)[:, None]
        turned = np.zeros((*front.shape, 3))
        turned[shown] = normals[front[shown]]
        edges = _outline(owner, turned, np.zeros_like(shown))
        # An outline pixel beside the part belongs to it, not to the photograph.
        near = owner.copy()
        for axis, step in ((0, 1), (0, -1), (1, 1), (1, -1)):
            moved = np.roll(owner, step, axis=axis)
            near = np.where((near < 0) & edges, moved, near)
        picture = np.asarray(photo, float).copy()
        table = np.asarray([colours[name] for name in names], float)
        if fill > 0:
            picture[shown] = (1. - fill) * picture[shown] + fill * table[owner[shown]]
        drawn = edges & (near >= 0)
        picture[drawn] = table[near[drawn]]
        thick = np.zeros_like(drawn)
        thick[1:] |= drawn[:-1]
        thick[:, 1:] |= drawn[:, :-1]
        again = np.roll(near, 1, axis=0)
        again = np.where(again < 0, np.roll(near, 1, axis=1), again)
        beside = thick & ~drawn & (again >= 0)
        picture[beside] = .3 * picture[beside] + .7 * table[again[beside]]
        photo = Image.fromarray(np.clip(picture, 0, 255).astype(np.uint8))
    if points:
        draw = ImageDraw.Draw(photo)
        for number, item in enumerate(points, start=1):
            u, v = (float(k) * scale for k in item['px'])
            x, y = (float(k) * scale for k in project(camera, [item['model']])[0, :2])
            draw.line([(u - 7, v), (u + 7, v)], fill=(255, 0, 0), width=2)
            draw.line([(u, v - 7), (u, v + 7)], fill=(255, 0, 0), width=2)
            draw.ellipse([x - 5, y - 5, x + 5, y + 5], outline=(0, 160, 0), width=2)
            draw.text((u + 9, v - 14), str(number), fill=(255, 0, 0))
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    photo.save(target)
    return {'path': str(target), 'sha256': hashlib.sha256(target.read_bytes()).hexdigest(), 'size_px': list(photo.size),
            'colours': {name: list(colour) for name, colour in colours.items()},
            **({'not_in_picture': missing} if missing else {})}


def on_plane(camera, px, point, normal):
    """The places of pixels on a plane; None where the line of sight runs along it or away from it."""
    normal = np.asarray(normal, float)
    size = float(np.linalg.norm(normal))
    if size < 1e-12:
        raise ProgramError('INVALID_PLANE', 'the normal of the plane is zero', argument='plane')
    normal, found = normal / size, []
    for origin, way in zip(*rays(camera, px)):
        slant = float(way @ normal)
        distance = float((np.asarray(point, float) - origin) @ normal) / slant if abs(slant) > 1e-6 else -1.
        found.append(origin + distance * way if distance > 0 else None)
    return found


def on_meshes(camera, px, meshes):
    """[(component, point, normal) or None]: what is seen at pixels."""
    from .surface_points import Facets
    names, found = list(meshes), []
    if not names:
        return [None] * len(np.asarray(px).reshape(-1, 2))
    every = np.concatenate([np.asarray(meshes[name], float).reshape(-1, 3, 3) for name in names])
    owner = np.repeat(np.arange(len(names)), [len(np.asarray(meshes[name]).reshape(-1, 3, 3)) for name in names])
    facets = Facets(every.reshape(-1, 3), np.arange(len(every) * 3).reshape(-1, 3))
    corners = np.cross(every[:, 1] - every[:, 0], every[:, 2] - every[:, 0])
    owner = owner[np.linalg.norm(corners, axis=1) > 1e-12]
    for origin, way in zip(*rays(camera, px)):
        met = facets.hit(origin, way)
        found.append(None if met is None else (names[int(owner[met[0]])], met[1], facets.normals[met[0]]))
    return found
