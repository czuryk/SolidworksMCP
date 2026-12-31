"""Pictures of triangle meshes with a depth buffer: every mesh its own colour, outlines, and sections filled by part;
COM-free.

render_colored draws the triangles from far to near by their middles, which is right for one body and wrong for an
assembly: the long face of a box covered the screw in front of it. Here the nearest triangle of every pixel wins: small
triangles are sampled finer than the pixels, all of one size at once, and a large one is drawn over its own window.
"""

from __future__ import annotations

import math

import numpy as np

SAMPLES = 1_500_000             # points held at once
STEP = .75                      # of a pixel between two samples of a triangle
LARGE_PX = 24.                  # a triangle with a longer edge is drawn over its window
CREASE_DEG = 25.                # an outline where the surface turns more between two pixels
INSIDE_PX = .1                  # how much nearer the inside of a cut part counts than the face it touches


def _groups(longest, step):
    """(triangle indices, count) of triangles whose edges are cut into count pieces to leave at most step between
    samples."""
    counts = np.maximum(np.ceil(longest / step), 1)
    # Powers of two: a few groups instead of one for every count.
    counts = 2 ** np.ceil(np.log2(counts)).astype(np.int64)
    for count in np.unique(counts):
        yield np.flatnonzero(counts == count), int(count)


def _grid(count):
    """(M, 2) barycentric places of a triangle whose edges are cut into count pieces."""
    i, j = np.meshgrid(np.arange(count + 1), np.arange(count + 1), indexing='ij')
    keep = i + j <= count
    return np.stack([i[keep], j[keep]], axis=1) / count


def front_triangles(triangles, project, size, scale=1., clip=None, nearer=None):
    """(H, W) index of the triangle every cell of a picture of size (width, height) shows, -1 for none. scale: cells per
    pixel. project(points) -> (N, 3): pixels right, pixels down, depth away from the eye. clip(points) -> bool of what a
    section leaves. nearer: mm every triangle counts nearer than it is (see inside_first)."""
    shape = (max(1, math.ceil(size[1] * scale)), max(1, math.ceil(size[0] * scale)))
    depth, front = np.full(shape[0] * shape[1], np.inf), np.full(shape[0] * shape[1], -1, np.int64)
    triangles = np.asarray(triangles, float).reshape(-1, 3, 3)
    if not len(triangles):
        return front.reshape(shape)
    seen = project(triangles.reshape(-1, 3)).reshape(-1, 3, 3) * [scale, scale, 1.]
    if nearer is not None:
        seen[:, :, 2] -= np.asarray(nearer, float)[:, None]
    inside = ((seen[:, :, 0].max(axis=1) >= 0) & (seen[:, :, 1].max(axis=1) >= 0) &
              (seen[:, :, 0].min(axis=1) <= shape[1]) & (seen[:, :, 1].min(axis=1) <= shape[0]))
    kept = np.flatnonzero(inside)
    longest = np.stack([np.linalg.norm(seen[kept][:, (k + 1) % 3, :2] - seen[kept][:, k, :2], axis=1)
                        for k in range(3)], axis=1).max(axis=1) if len(kept) else np.zeros(0)
    small = longest <= LARGE_PX
    for chosen, count in _groups(longest[small], STEP):
        chosen, grid = kept[small][chosen], _grid(count)
        share = max(1, SAMPLES // len(grid))
        for start in range(0, len(chosen), share):
            part = chosen[start:start + share]
            points, owner = _sampled(seen[part], grid), np.repeat(part, len(grid))
            if clip is not None:
                left = clip(_sampled(triangles[part], grid))
                points, owner = points[left], owner[left]
            col, row = np.floor(points[:, 0]).astype(np.int64), np.floor(points[:, 1]).astype(np.int64)
            good = (col >= 0) & (row >= 0) & (col < shape[1]) & (row < shape[0])
            cell, far, owner = row[good] * shape[1] + col[good], points[good, 2], owner[good]
            order = np.lexsort((far, cell))
            cell, far, owner = cell[order], far[order], owner[order]
            first = np.ones(len(cell), bool)
            first[1:] = cell[1:] != cell[:-1]
            cell, far, owner = cell[first], far[first], owner[first]
            nearer = far < depth[cell]
            depth[cell[nearer]], front[cell[nearer]] = far[nearer], owner[nearer]
    depth, front = depth.reshape(shape), front.reshape(shape)
    # The nearest first: most of what lies behind is then left out at a glance.
    large = kept[~small]
    for index in large[np.argsort(seen[large][:, :, 2].min(axis=1))]:
        _window(index, seen[index], triangles[index], depth, front, clip)
    return front


def inside_first(triangles, forward, px_per_mm):
    """nearer of front_triangles for a section: through the plane one looks at the inside of the part that is cut, and
    where that part stands on another their faces lie at one depth. The inside comes first, so the cut has one owner."""
    triangles = np.asarray(triangles, float).reshape(-1, 3, 3)
    normals = np.cross(triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0])
    return np.where(normals @ np.asarray(forward, float) > 0., INSIDE_PX / px_per_mm, 0.)


def _sampled(corners, grid):
    return (corners[:, None, 0] + grid[None, :, :1] * (corners[:, 1] - corners[:, 0])[:, None] +
            grid[None, :, 1:] * (corners[:, 2] - corners[:, 0])[:, None]).reshape(-1, 3)


def _window(index, seen, real, depth, front, clip):
    """One large triangle drawn at the middles of the cells of its window."""
    height, width = depth.shape
    left, top = np.maximum(np.floor(seen[:, :2].min(axis=0)).astype(int), 0)
    right, bottom = np.minimum(np.ceil(seen[:, :2].max(axis=0)).astype(int), [width, height])
    if right <= left or bottom <= top:
        return
    a, b = seen[1, :2] - seen[0, :2], seen[2, :2] - seen[0, :2]
    area = a[0] * b[1] - a[1] * b[0]
    if abs(area) < 1e-9:
        return
    x = np.arange(left, right) + .5 - seen[0, 0]
    y = (np.arange(top, bottom) + .5 - seen[0, 1])[:, None]
    u, v = (x * b[1] - y * b[0]) / area, (y * a[0] - x * a[1]) / area
    far = seen[0, 2] + u * (seen[1, 2] - seen[0, 2]) + v * (seen[2, 2] - seen[0, 2])
    room = depth[top:bottom, left:right]
    good = (u >= -1e-9) & (v >= -1e-9) & (u + v <= 1. + 1e-9) & (far < room)
    if clip is not None and good.any():
        shares = np.stack([u[good], v[good]], axis=1)
        good[good] = clip(real[0] + shares[:, :1] * (real[1] - real[0]) + shares[:, 1:] * (real[2] - real[0]))
    room[good] = far[good]
    front[top:bottom, left:right][good] = index


def fitted(points, forward, up, size, margin=.05):
    """The mapping (see shape_observation.frame_mapping) that shows points whole in a square picture of size px."""
    from .reference_probe import camera_basis
    forward, up, right = camera_basis(forward, up)
    points = np.asarray(points, float).reshape(-1, 3)
    u, v = points @ right, points @ -up
    low, high = np.array([u.min(), v.min()]), np.array([u.max(), v.max()])
    middle = (low + high) / 2.
    depth = points @ forward
    centre = middle[0] * right - middle[1] * up + (depth.min() + depth.max()) / 2. * forward
    return {'centre_mm': centre.tolist(), 'centre_px': [size / 2., size / 2.],
            'px_per_mm': size * (1. - 2. * margin) / max(float((high - low).max()), 1e-9),
            'right': right.tolist(), 'down': (-up).tolist()}


def projector(mapping, forward):
    """project() of a frame by its mapping and look direction."""
    centre, right, down = (np.asarray(mapping[key], float) for key in ('centre_mm', 'right', 'down'))
    forward = np.asarray(forward, float)
    axes = np.stack([right, down, forward / np.linalg.norm(forward)], axis=1)
    shift = np.array([*mapping['centre_px'], 0.])
    scale = np.array([mapping['px_per_mm'], mapping['px_per_mm'], 1.])
    return lambda points: (np.asarray(points, float) - centre) @ axes * scale + shift


def paint(meshes, colours, mapping, forward, size, clip=None, cut_normal=None):
    """(PIL image, owner index of every pixel) of meshes {name: triangles in mm} with colours {name: rgb}, as the frame
    of mapping shows them. clip and cut_normal: what a section leaves and the normal of its plane; the material it cuts
    is hatched in the colour of its part."""
    from PIL import Image
    names = list(meshes)
    triangles = np.concatenate([np.asarray(meshes[name], float).reshape(-1, 3, 3) for name in names]) if names else \
        np.zeros((0, 3, 3))
    starts = np.cumsum([0] + [len(np.asarray(meshes[name]).reshape(-1, 3, 3)) for name in names])
    width, height = (size, size) if isinstance(size, int) else size
    front = front_triangles(triangles, projector(mapping, forward), (width, height), 1., clip,
                            None if clip is None else inside_first(triangles, forward, mapping['px_per_mm']))
    picture = np.full((height, width, 3), 255.)
    shown = front >= 0
    owner = np.full(front.shape, -1, np.int64)
    if not shown.any():
        return Image.fromarray(picture.astype(np.uint8)), owner
    owner[shown] = np.searchsorted(starts, front[shown], side='right') - 1
    forward = np.asarray(forward, float) / np.linalg.norm(forward)
    down, right = np.asarray(mapping['down'], float), np.asarray(mapping['right'], float)
    normals = np.cross(triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0])
    length = np.linalg.norm(normals, axis=1, keepdims=True)
    normals = np.divide(normals, length, out=np.zeros_like(normals), where=length > 1e-15)
    seen = np.zeros((height, width, 3))
    seen[shown] = normals[front[shown]]
    # Looking at the inside of a wall through the plane of a section is looking at the cut itself.
    cut = shown & ((seen @ forward) > 1e-6) if clip is not None else np.zeros_like(shown)
    if cut_normal is not None:
        seen[cut] = -forward if abs(float(np.dot(cut_normal, forward))) < 1e-6 else np.asarray(cut_normal, float)
    key = -forward - .35 * down - .35 * right
    key /= np.linalg.norm(key)
    facing = np.abs(seen @ forward)
    light = np.clip(.38 + .42 * facing + .25 * np.clip(seen @ key, 0, 1), 0, 1.05)
    base = np.asarray([colours[name] for name in names], float)
    picture[shown] = np.clip(base[owner[shown]] * light[shown][:, None], 0, 255)
    if cut.any():
        rows, cols = np.indices(front.shape)
        stripes = (rows + cols) % 12 < 2
        flat = base[owner[cut]]
        picture[cut] = np.where(stripes[cut][:, None], flat * .55, flat + (255. - flat) * .35)
    picture[_outline(owner, seen, cut)] = 35.
    return Image.fromarray(picture.astype(np.uint8)), owner


def _outline(owner, normals, cut):
    """The pixels where another part, a cut or a turned surface begins."""
    line = np.zeros(owner.shape, bool)
    limit = math.cos(math.radians(CREASE_DEG))
    for axis in (0, 1):
        a = [slice(None), slice(None)]
        b = [slice(None), slice(None)]
        a[axis], b[axis] = slice(1, None), slice(None, -1)
        a, b = tuple(a), tuple(b)
        differs = (owner[a] != owner[b]) | (cut[a] != cut[b]) | (
            (np.einsum('ijk,ijk->ij', normals[a], normals[b]) < limit) & (owner[a] >= 0) & (owner[b] >= 0) &
            ~(cut[a] & cut[b]))
        line[a] |= differs
    return line
