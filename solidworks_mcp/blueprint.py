"""A scanned drawing laid on a view of the model; COM-free.

Scans are crooked, stretched and hold several views on a sheet. Points known on both give the way from the mm of a view to
the pixels of the scan. It is kept under a name, and later calls ask what the drawing shows in a window of mm, which drawn
lines have no edge in the model and which edges have no line.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import math
import re
from pathlib import Path

import numpy as np

from .shape_program import ProgramError

NEEDED = {'similarity': 2, 'affine': 3, 'homography': 4}
VIEWS = ('front', 'back', 'right', 'left', 'top', 'bottom')
CREASE_DEG = 25.
CLICK_PX = 3.                   # points given by hand are not farther off than this
MAX_LISTED = 40
MAX_LINE_POINTS = 20000
GRID_STEPS = (.5, 1., 2., 5., 10., 20., 50., 100., 200., 500., 1000.)


def view_axes(view):
    """(right, up) of the picture in model axes."""
    from .reference_probe import VIEW_DIRECTIONS, camera_basis
    if view not in VIEWS:
        raise ProgramError('INVALID_VIEWS', 'view is one of ' + ', '.join(VIEWS), argument='view')
    _, up, right = camera_basis(*VIEW_DIRECTIONS[view])
    return right, up


def _axis_name(axis):
    index = int(np.argmax(np.abs(axis)))
    return ('-' if axis[index] < 0 else '+') + 'XYZ'[index]


def moved(matrix, points):
    """Points of the plane through a 3x3 matrix."""
    points = np.asarray(points, float).reshape(-1, 2)
    found = np.column_stack([points, np.ones(len(points))]) @ np.asarray(matrix, float).T
    return found[:, :2] / found[:, 2:]


def _normalised(points):
    middle = points.mean(axis=0)
    size = float(np.sqrt(((points - middle) ** 2).sum(axis=1).mean())) or 1.
    return np.array([[1. / size, 0., -middle[0] / size], [0., 1. / size, -middle[1] / size], [0., 0., 1.]])


def _fit(kind, mm, px):
    """The 3x3 matrix from mm (right, up) to pixels (right, down) with the least squares of the errors in pixels."""
    if kind == 'similarity':
        x, y, one, none = mm[:, 0], mm[:, 1], np.ones(len(mm)), np.zeros(len(mm))
        rows = np.concatenate([np.column_stack([x, y, one, none]), np.column_stack([-y, x, none, one])])
        a, b, right, down = np.linalg.lstsq(rows, np.concatenate([px[:, 0], px[:, 1]]), rcond=None)[0]
        return np.array([[a, b, right], [b, -a, down], [0., 0., 1.]])
    if kind == 'affine':
        found = np.linalg.lstsq(np.column_stack([mm, np.ones(len(mm))]), px, rcond=None)[0].T
        return np.vstack([found, [0., 0., 1.]])
    from scipy.optimize import least_squares
    first, second = _normalised(mm), _normalised(px)
    a, b = moved(first, mm), moved(second, px)
    rows = []
    for (x, y), (u, v) in zip(a, b):
        rows += [[x, y, 1, 0, 0, 0, -u * x, -u * y, -u], [0, 0, 0, x, y, 1, -v * x, -v * y, -v]]
    start = np.linalg.svd(np.array(rows, float))[2][-1]
    if abs(start[8]) < 1e-12:
        raise ProgramError('POINTS_ON_A_LINE', 'the points do not spread over the drawing: no straightening fits them')
    start = start[:8] / start[8]
    solved = least_squares(lambda h: (moved(np.append(h, 1.).reshape(3, 3), a) - b).ravel(), start, method='lm') \
        if len(mm) > 4 else None
    h = np.append(solved.x if solved is not None else start, 1.).reshape(3, 3)
    found = np.linalg.inv(second) @ h @ first
    return found / found[2, 2]


def _spread(mm):
    sizes = np.linalg.svd(mm - mm.mean(axis=0), compute_uv=False)
    return len(sizes) > 1 and sizes[1] > 1e-3 * max(sizes[0], 1e-12)


def read_points(points, view):
    """(mm right/up, px) of a call: every point has px and either mm [right, up] of the view or model [x, y, z]."""
    right, up = view_axes(view)
    if not isinstance(points, (list, tuple)) or not 2 <= len(points) <= 200:
        raise ProgramError('TOO_FEW_POINTS', 'points is a list of 2 to 200 of {px: [u, v], mm: [right, up]}; four or more, '
                           'spread over the drawing, also straighten a stretched scan', argument='points')
    try:
        px = np.array([[float(v) for v in item['px']] for item in points])
        mm = np.array([[float(v) for v in item['mm']] if 'mm' in item else
                       [float(np.dot(item['model'], right)), float(np.dot(item['model'], up))] for item in points])
        assert px.shape == mm.shape == (len(points), 2) and np.isfinite(px).all() and np.isfinite(mm).all()
    except (KeyError, TypeError, ValueError, AssertionError):
        raise ProgramError('INVALID_ARGUMENT', 'every point is {px: [u, v], mm: [right, up]} (or model: [x, y, z] instead '
                           f'of mm); in view {view} right is {_axis_name(right)} and up is {_axis_name(up)}',
                           argument='points') from None
    return mm, px


def _simplest(tried, count):
    """The simplest fit the points do not speak against: a richer one always leaves less at its own points, so it is
    taken only when it leaves less than chance would (F test), or when the simpler is off by more than clicks are."""
    from scipy.stats import f as fisher
    names = list(tried)
    chosen = names[0]
    for name in names[1:]:
        simple, rich = (float((tried[key][1] ** 2).sum()) for key in (chosen, name))
        more, spare = 2 * (NEEDED[name] - NEEDED[chosen]), 2 * (count - NEEDED[name])
        off = math.sqrt(simple / max(1, spare + more))
        left = math.sqrt(rich / spare + .05 ** 2) if spare else 0.
        if off > CLICK_PX and left < .5 * off or \
                spare and (off * off * (spare + more) - rich) / more / left ** 2 > \
                fisher.ppf(.95 if name == 'affine' else .99, more, spare):
            chosen = name
    return chosen


def fit_drawing(mm, px, kind='auto'):
    """{fit, matrix, rms_px, max_px, max_mm, points, suspect, …} of points known on the drawing."""
    count = len(mm)
    if kind != 'auto' and kind not in NEEDED:
        raise ProgramError('INVALID_ARGUMENT', 'fit is auto, similarity, affine or homography', argument='fit')
    if kind != 'auto' and count < NEEDED[kind]:
        raise ProgramError('TOO_FEW_POINTS', f'{kind} needs {NEEDED[kind]} points, not {count}', argument='points')
    if np.linalg.norm(mm - mm[0], axis=1).max() < 1e-9:
        raise ProgramError('POINTS_ON_A_LINE', 'the points are one place of the view', argument='points')
    flat = not _spread(mm)
    if flat and kind in ('affine', 'homography'):
        raise ProgramError('POINTS_ON_A_LINE', f'the points lie on one line of the view: {kind} needs them spread over it',
                           argument='points')
    tried = {}
    for name, needed in NEEDED.items():
        if count >= needed and not (flat and name != 'similarity') and kind in ('auto', name):
            try:
                matrix = _fit(name, mm, px)
            except ProgramError:
                if kind != 'auto':
                    raise
                continue
            errors = np.linalg.norm(moved(matrix, mm) - px, axis=1)
            tried[name] = (matrix, errors)
    chosen = _simplest(tried, count) if kind == 'auto' else kind
    matrix, errors = tried[chosen]
    back = moved(np.linalg.inv(matrix), px)
    off = np.linalg.norm(back - mm, axis=1)
    middle = mm.mean(axis=0)
    ways = moved(matrix, np.array([middle, middle + (1., 0.), middle + (0., 1.)]))
    along, over = ways[1] - ways[0], ways[2] - ways[0]
    answer = {'fit': chosen, 'matrix': matrix, 'rms_px': round(float(np.sqrt((errors ** 2).mean())), 3),
              'max_px': round(float(errors.max()), 3), 'max_mm': round(float(off.max()), 3),
              'px_per_mm': [round(float(np.linalg.norm(along)), 4), round(float(np.linalg.norm(over)), 4)],
              'turn_deg': round(math.degrees(math.atan2(along[1], along[0])), 3),
              'points': [{'mm': [round(float(v), 4) for v in a], 'px': [round(float(v), 2) for v in b],
                          'off_px': round(float(e), 2), 'off_mm': round(float(o), 3)}
                         for a, b, e, o in zip(mm, px, errors, off)]}
    if 2 * count == 2 * NEEDED[chosen]:
        answer['unchecked'] = f'{count} points fit {chosen} exactly whatever they are: one more point shows the error'
    if count >= NEEDED[chosen] + 2 and errors.max() > 3.:
        rest = []
        for index in np.argsort(errors)[::-1][:4]:
            kept = np.arange(count) != index
            if not _spread(mm[kept]) and chosen != 'similarity':
                continue
            other = _fit(chosen, mm[kept], px[kept])
            left = float(np.sqrt((np.linalg.norm(moved(other, mm[kept]) - px[kept], axis=1) ** 2).mean()))
            rest.append((left, int(index), float(np.linalg.norm(moved(other, mm[index:index + 1])[0] - px[index]))))
        if rest and min(rest)[0] * 4. < float(np.sqrt((errors ** 2).mean())):
            left, index, away = min(rest)
            answer['suspect'] = {'point': index + 1, 'rms_px_without_it': round(left, 3), 'off_px': round(away, 1)}
    return answer


# ---------------------------------------------------------------------------------------------
# What a call asks of the drawing
# ---------------------------------------------------------------------------------------------

def _window(given, size, matrix):
    """[x0, y0, x1, y1] in mm of a call, or all of the scan."""
    if given is None:
        corners = moved(np.linalg.inv(matrix), [(0, 0), (size[0], 0), (size[0], size[1]), (0, size[1])])
        return [float(v) for v in (*corners.min(axis=0), *corners.max(axis=0))]
    try:
        x0, y0, x1, y1 = (float(v) for v in given)
    except (TypeError, ValueError):
        raise ProgramError('INVALID_ARGUMENT', 'window is [right0, up0, right1, up1] in mm of the view',
                           argument='window') from None
    window = [min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)]
    if not all(math.isfinite(v) for v in window) or window[2] - window[0] < 1e-3 or window[3] - window[1] < 1e-3:
        raise ProgramError('INVALID_ARGUMENT', 'window is [right0, up0, right1, up1] in mm of the view and has a size',
                           argument='window')
    return window


def straightened(image, matrix, window, scale):
    """The drawing in a window of mm, right and up as in the view, scale pixels to the mm."""
    from PIL import Image
    size = max(1, round((window[2] - window[0]) * scale)), max(1, round((window[3] - window[1]) * scale))
    to_mm = np.array([[1. / scale, 0., window[0]], [0., -1. / scale, window[3]], [0., 0., 1.]])
    whole = np.asarray(matrix, float) @ to_mm
    whole /= whole[2, 2]
    return image.transform(size, Image.PERSPECTIVE, tuple(whole.ravel()[:8]), resample=Image.BICUBIC,
                           fillcolor=(255, 255, 255) if image.mode == 'RGB' else 255)


def draw_grid(picture, window, scale):
    """mm lines over a straightened picture, numbered along the top and the left."""
    from PIL import ImageDraw
    draw = ImageDraw.Draw(picture, 'RGBA')
    step = next((item for item in GRID_STEPS if item * scale >= 55.), GRID_STEPS[-1])
    for axis in (0, 1):
        low, high = window[axis], window[axis + 2]
        for k in range(math.ceil(low / step - 1e-9), math.floor(high / step + 1e-9) + 1):
            value = k * step
            at = (value - low) * scale if axis == 0 else (high - value) * scale
            line = [(at, 0), (at, picture.height)] if axis == 0 else [(0, at), (picture.width, at)]
            draw.line(line, fill=(0, 90, 200, 150 if k == 0 else 70), width=1)
            draw.text((at + 2, 1) if axis == 0 else (2, at + 1), f'{value:g}', fill=(0, 60, 170, 255))
    return step


def strokes(picture, scale):
    """The drawn lines of a straightened picture: what is darker than its surroundings (lighter on a blue print)."""
    from scipy import ndimage
    grey = np.asarray(picture.convert('L'), float)
    if np.median(grey) < 110.:
        grey = 255. - grey
    around = ndimage.gaussian_filter(grey, max(6., 2.5 * scale), mode='nearest')
    dark = around - grey
    limit = max(22., .35 * float(np.percentile(dark, 99.5)))
    mask = dark > limit
    labels, count = ndimage.label(mask, structure=np.ones((3, 3)))
    if count:
        sizes = ndimage.sum_labels(mask, labels, np.arange(1, count + 1))
        speck = np.concatenate([[True], sizes < max(4., .35 * scale * scale)])
        mask &= ~speck[labels]
    return mask


def creases(triangles):
    """(M, 2, 3) edges of a mesh where its surface turns by more than CREASE_DEG or ends."""
    triangles = np.asarray(triangles, float).reshape(-1, 3, 3)
    if not len(triangles):
        return np.zeros((0, 2, 3))
    normals = np.cross(triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0])
    sizes = np.linalg.norm(normals, axis=1)
    kept = sizes > 1e-12
    triangles, normals = triangles[kept], normals[kept] / sizes[kept][:, None]
    points, index = np.unique(np.round(triangles.reshape(-1, 3), 4), axis=0, return_inverse=True)
    faces = index.reshape(-1, 3)
    edges = np.sort(np.concatenate([faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [2, 0]]]), axis=1)
    owner = np.tile(np.arange(len(faces)), 3)
    order = np.lexsort((edges[:, 1], edges[:, 0]))
    edges, owner = edges[order], owner[order]
    same = np.all(edges[1:] == edges[:-1], axis=1)
    first = np.flatnonzero(np.concatenate([[True], ~same]))
    count = np.diff(np.concatenate([first, [len(edges)]]))
    pair = count == 2
    turned = np.ones(len(first), bool)
    a, b = owner[first[pair]], owner[first[pair] + 1]
    turned[pair] = np.einsum('ij,ij->i', normals[a], normals[b]) < math.cos(math.radians(CREASE_DEG))
    return points[edges[first[turned]]]


def model_lines(meshes, view, window, scale):
    """(visible lines, all lines with the hidden ones) of {name: triangles} as pixels of the window."""
    from PIL import Image, ImageDraw
    from .mesh_painter import _outline, front_triangles
    right, up = view_axes(view)
    away = np.cross(up, right)                       # from the eye into the model
    size = max(1, round((window[2] - window[0]) * scale)), max(1, round((window[3] - window[1]) * scale))

    def eye(points):
        points = np.asarray(points, float).reshape(-1, 3)
        return np.column_stack([(points @ right - window[0]) * scale, (window[3] - points @ up) * scale, points @ away])
    names = list(meshes)
    if not names:
        none = np.zeros((size[1], size[0]), bool)
        return none, none.copy()
    every = np.concatenate([np.asarray(meshes[name], float).reshape(-1, 3, 3) for name in names])
    starts = np.cumsum([0] + [np.asarray(meshes[name]).reshape(-1, 3, 3).shape[0] for name in names])
    front = front_triangles(every, eye, size)
    shown = front >= 0
    owner = np.full(front.shape, -1, np.int64)
    owner[shown] = np.searchsorted(starts, front[shown], side='right') - 1
    normals = np.cross(every[:, 1] - every[:, 0], every[:, 2] - every[:, 0])
    normals /= np.maximum(np.linalg.norm(normals, axis=1), 1e-15)[:, None]
    turned = np.zeros((*front.shape, 3))
    turned[shown] = normals[front[shown]]
    seen = _outline(owner, turned, np.zeros_like(shown))
    canvas = Image.new('1', size)
    draw = ImageDraw.Draw(canvas)
    for name in names:
        ends = creases(meshes[name])
        if len(ends):
            flat = eye(ends)[:, :2].reshape(-1, 4)
            long = np.abs(flat[:, :2] - flat[:, 2:]).max(axis=1) > .3
            for line in flat[long]:
                draw.line([tuple(line[:2]), tuple(line[2:])], fill=1)
    return seen, seen | np.asarray(canvas, bool)


def _groups(mask, distance, window, scale, shortest):
    """[{from, to, length_mm, gap_mm}] of the connected pieces of a mask, the longest first."""
    from scipy import ndimage
    labels, count = ndimage.label(mask, structure=np.ones((3, 3)))
    found = []
    for index, box in enumerate(ndimage.find_objects(labels), start=1):
        if box is None or math.hypot(box[0].stop - box[0].start, box[1].stop - box[1].start) < shortest * scale:
            continue
        rows, columns = np.nonzero(labels[box] == index)
        places = np.column_stack([columns + box[1].start + .5, rows + box[0].start + .5]).astype(float)
        far = distance[rows + box[0].start, columns + box[1].start]
        a = places[np.argmax(((places - places.mean(axis=0)) ** 2).sum(axis=1))]
        b = places[np.argmax(((places - a) ** 2).sum(axis=1))]
        ends = [[round(float(window[0] + p[0] / scale), 2), round(float(window[3] - p[1] / scale), 2)] for p in (a, b)]
        length = float(np.linalg.norm(a - b)) / scale
        if length >= shortest:
            found.append({'from': ends[0], 'to': ends[1], 'length_mm': round(length, 2),
                          'gap_mm': round(float(np.median(far)) / scale, 2)})
    return sorted(found, key=lambda item: -item['length_mm'])


def compare_lines(picture, meshes, view, window, scale, max_gap, shortest):
    """(answer, painted picture): the drawn lines without an edge of the model and the edges without a line."""
    from PIL import Image
    from scipy import ndimage
    drawn = strokes(picture, scale)
    seen, every = model_lines(meshes, view, window, scale)
    everywhere = np.full(drawn.shape, np.inf)
    to_model = ndimage.distance_transform_edt(~every) if every.any() else everywhere
    to_drawn = ndimage.distance_transform_edt(~drawn) if drawn.any() else everywhere
    limit = max_gap * scale
    lonely, missing = drawn & (to_model > limit), seen & (to_drawn > limit)
    lines, edges = (_groups(mask, np.minimum(far, 1e9), window, scale, shortest)
                    for mask, far in ((lonely, to_model), (missing, to_drawn)))
    answer = {'max_gap_mm': max_gap, 'lines_without_edge': lines[:MAX_LISTED], 'edges_without_line': edges[:MAX_LISTED],
              'found': {'lines_without_edge': len(lines), 'edges_without_line': len(edges)}}
    if seen.any():
        off = to_drawn[seen] / scale
        answer['edges_on_a_line'] = round(float((off <= max_gap).mean()), 3)
        if np.isfinite(off).any():
            near = off[off <= max_gap]
            answer['median_off_mm'] = round(float(np.median(near)), 3) if len(near) else None
    painted = np.asarray(picture.convert('L').convert('RGB'), float) * .55 + 255. * .45
    for mask, colour in ((lonely, (235, 120, 0)), (seen & ~missing, (0, 150, 60)), (missing, (225, 0, 40))):
        painted[ndimage.binary_dilation(mask) if colour != (235, 120, 0) else mask] = colour
    return answer, Image.fromarray(painted.astype(np.uint8))


def refine(matrix, kind, mm, px, image, meshes, view, window, scale):
    """The fit moved so that the visible edges of the model lie on the drawn lines; points clicked 2-3 px off keep a
    weak hold on it."""
    from scipy import ndimage
    from scipy.optimize import least_squares
    drawn = strokes(image.convert('L'), max(1., float(np.linalg.norm(np.asarray(matrix)[:2, 0]))))
    seen, _ = model_lines(meshes, view, window, scale)
    rows, columns = np.nonzero(seen)
    if not drawn.any() or len(rows) < 20:
        raise ProgramError('NOTHING_TO_REFINE', 'refine lays the edges of the model on the lines of the drawing, and one of '
                           'them has none here')
    if len(rows) > MAX_LINE_POINTS:
        chosen = np.random.default_rng(0).choice(len(rows), MAX_LINE_POINTS, replace=False)
        rows, columns = rows[chosen], columns[chosen]
    lines = np.column_stack([window[0] + (columns + .5) / scale, window[3] - (rows + .5) / scale])
    field = ndimage.distance_transform_edt(~drawn)
    into = _normalised(lines)
    base = np.asarray(matrix, float) @ np.linalg.inv(into)
    base /= base[2, 2]
    size = float(np.linalg.norm(base[:2, 0]))
    here, marks = moved(into, lines), moved(into, mm)

    def turned(x):
        change = np.zeros((3, 3))
        if kind == 'similarity':
            # (1 + x0) turned by x1, in the pixels of the scan about the middle of the lines.
            middle = base[:2, 2]
            turn = np.array([[1. + x[0], -x[1]], [x[1], 1. + x[0]]])
            found = np.vstack([np.column_stack([turn @ base[:2, :2], middle + x[2:4] * size]), [0., 0., 1.]])
            return found
        change[:2, 0], change[:2, 1], change[:2, 2] = x[0:2] * size, x[2:4] * size, x[4:6] * size
        if kind == 'homography':
            change[2, :2] = x[6:8]
        found = base + change
        return found / found[2, 2]

    def off(x, reach):
        at = moved(turned(x), here) - .5
        away = ndimage.map_coordinates(field, [at[:, 1], at[:, 0]], order=1, mode='constant', cval=reach)
        landmarks = (moved(turned(x), marks) - px).ravel()
        return np.concatenate([np.minimum(away, reach) / math.sqrt(len(here)),
                               .15 * np.clip(landmarks, -20., 20.) / math.sqrt(len(landmarks))])
    x = np.zeros({'similarity': 4, 'affine': 6, 'homography': 8}[kind])
    for reach in (12., 8., 5., 4.):
        x = least_squares(lambda v: off(v, reach), x, diff_step=1e-4, x_scale=np.full(len(x), 1e-2), max_nfev=60,
                          method='trf').x
    found = turned(x) @ into
    return found / found[2, 2]


# ---------------------------------------------------------------------------------------------
# Kept under a name
# ---------------------------------------------------------------------------------------------

def _shelf():
    from .automation.runtime import default_state_dir
    return Path(default_state_dir()) / 'blueprints'


def kept_file(name):
    if not isinstance(name, str) or not re.fullmatch(r'[\w][\w .-]{0,63}', name) or name != name.strip():
        raise ProgramError('INVALID_ARGUMENT', 'name: up to 64 letters, digits, spaces, _ . or -', argument='name')
    return _shelf() / (name.casefold() + '.json')


def keep(name, record):
    from .automation.runtime import atomic_json_write
    file = kept_file(name)
    file.parent.mkdir(parents=True, exist_ok=True)
    atomic_json_write(file, record)


def kept(name):
    file = kept_file(name)
    if not file.is_file():
        there = sorted(item.stem for item in _shelf().glob('*.json')) if _shelf().is_dir() else []
        raise ProgramError('BLUEPRINT_NOT_FOUND', f'no drawing is kept as {name!r}: give image, view and points once',
                           name=name, kept=there)
    return json.loads(file.read_text(encoding='utf-8'))


def blueprint(name, image=None, view=None, points=None, fit='auto', window=None, meshes=None, max_gap=1., shortest=2.,
              refine_fit=False, width=1600, directory=None):
    """(data, message) of the tool blueprint."""
    from PIL import Image, ImageOps
    from .automation.runtime import default_state_dir
    from .photo_camera import image_size
    kept_file(name)
    new = image is not None or points is not None
    if new:
        if image is None or points is None:
            before = kept(name) if kept_file(name).is_file() else {}
            image, points = image or before.get('image'), points or before.get('points')
            view = view or before.get('view')
            if image is None or points is None:
                raise ProgramError('INVALID_ARGUMENT', 'a drawing needs image, view and points the first time',
                                   argument='points' if points is None else 'image')
        view = view or 'front'
        size = image_size(image)
        mm, px = read_points(points, view)
        found = fit_drawing(mm, px, fit)
        record = {'name': name, 'image': str(image), 'sha256': hashlib.sha256(Path(image).read_bytes()).hexdigest(),
                  'size_px': list(size), 'view': view, 'fit': found['fit'], 'matrix': found['matrix'].tolist(),
                  'points': [{'mm': item['mm'], 'px': item['px']} for item in found['points']],
                  'made': datetime.datetime.now().isoformat(timespec='seconds')}
        keep(name, record)
    else:
        record, found = kept(name), None
        if view is not None and view != record['view']:
            raise ProgramError('INVALID_ARGUMENT', f"{name} is kept as a drawing of view {record['view']}: one name holds "
                               'one view of the sheet', argument='view')
        if not Path(record['image']).is_file():
            raise ProgramError('INVALID_PATH', f"the scan {record['image']} is gone: give image and points again")
    matrix = np.asarray(record['matrix'], float)
    right, up = view_axes(record['view'])
    data = {'name': name, 'image': record['image'], 'view': record['view'],
            'axes': {'right': _axis_name(right), 'up': _axis_name(up)}, 'fit': record['fit']}
    if found is not None:
        data.update({key: value for key, value in found.items() if key not in ('matrix', 'fit')})
    elif hashlib.sha256(Path(record['image']).read_bytes()).hexdigest() != record['sha256']:
        data['warnings'] = [{'code': 'IMAGE_CHANGED', 'message': 'the scan is another file than the one the points were '
                                                                 'given for'}]
    with Image.open(record['image']) as source:
        scan = ImageOps.exif_transpose(source).convert('RGB')
    window = _window(window, scan.size, matrix)
    own = float(np.sqrt(abs(np.linalg.det(matrix[:2, :2]))))
    scale = min(width / max(window[2] - window[0], window[3] - window[1]), max(4. * own, 1e-6))
    if refine_fit:
        if not meshes:
            raise ProgramError('INVALID_ARGUMENT', 'refine lays the drawing on the edges of documents: give documents',
                               argument='documents')
        mm = np.array([item['mm'] for item in record['points']], float)
        px = np.array([item['px'] for item in record['points']], float)
        before = matrix
        matrix = refine(matrix, record['fit'], mm, px, scan, meshes, record['view'], window, scale)
        shift = np.linalg.norm(moved(np.linalg.inv(before), moved(matrix, mm)) - mm, axis=1)
        data['refined'] = {'moved_by_mm': round(float(shift.max()), 3)}
        record = {**record, 'matrix': matrix.tolist(), 'refined': True}
        keep(name, record)
    picture = straightened(scan, matrix, window, scale)
    target = Path(directory) if directory else Path(default_state_dir()) / 'photos'
    if not target.is_absolute():
        raise ProgramError('INVALID_PATH', 'directory must be absolute', argument='directory')
    target.mkdir(parents=True, exist_ok=True)
    stem = re.sub(r'[^\w-]+', '_', name)
    images = []

    def kept_picture(item, kind):
        path = target / f"{stem}_{kind}_{'_'.join(f'{v:g}' for v in np.round(window, 1))}.png"
        item.save(path)
        images.append({'view': record['view'], 'kind': kind, 'path': str(path), 'size_px': list(item.size),
                       'sha256': hashlib.sha256(path.read_bytes()).hexdigest()})
    data['window'] = [round(v, 3) for v in window]
    data['picture_px_per_mm'] = round(scale, 4)
    if meshes is not None:
        answer, painted = compare_lines(picture, meshes, record['view'], window, scale, float(max_gap), float(shortest))
        data.update(answer)
        data['colours'] = {'green': 'edge of the model on a line', 'red': 'edge without a line',
                           'orange': 'line without an edge'}
        draw_grid(painted, window, scale)
        kept_picture(painted, 'compared')
    else:
        data['grid_mm'] = draw_grid(picture, window, scale)
        kept_picture(picture, 'straightened')
    data['images'] = images
    if meshes is not None:
        count = data['found']
        message = (f"{name}: {count['lines_without_edge']} drawn lines have no edge of the model within {max_gap:g} mm, "
                   f"{count['edges_without_line']} edges have no line")
    elif found is not None:
        message = f"{name}: {found['fit']} through {len(found['points'])} points, worst {found['max_mm']} mm"
    else:
        message = f"{name}: the drawing in {data['window']} mm"
    return data, message
