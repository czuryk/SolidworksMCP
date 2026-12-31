"""Print orientation and plate packing of triangle meshes.

Meshes are (N, 3, 3) triangles in mm. The model is Y up (SolidWorks); a print orientation is a rotation after which
the chosen face lies on the bed (-Z down), the long side of the smallest footprint rectangle along X. Without a
direction from the program the candidates are the flat faces of the convex hull (and the six axes): the least
overhang area beyond 45 degrees, then the largest contact with the bed, then the lowest height. Plates are packed on
a 0.5 mm raster by FFT (scipy.signal.fftconvolve) with the footprints turned by 0, 90, 180 and 270 degrees, the parts
gathered around the plate centre; a footprint is the convex hull of the part (conservative for L shapes).
"""

from __future__ import annotations

import math

import numpy as np

OVERHANG_DEG = 45.
LEAN_TOLERANCE_DEG = .1                     # a face at 45 degrees prints without support, whatever its facets round to
CONTACT_EPS_MM = .05
RES_MM = .5
GAP_MM = 15.
MAX_CANDIDATES = 16


def _unit(vector):
    vector = np.asarray(vector, float)
    length = float(np.linalg.norm(vector))
    if not math.isfinite(length) or length < 1e-12:
        raise ValueError('a direction has no length')
    return vector / length


def align_down(direction):
    """3 x 3 rotation taking the unit direction onto (0, 0, -1) (Rodrigues)."""
    a, b = _unit(direction), np.array([0., 0., -1.])
    v, c = np.cross(a, b), float(np.dot(a, b))
    if c < -1 + 1e-9:                       # pointing up: half a turn about X
        return np.diag([1., -1., -1.])
    k = np.array([[0, -v[2], v[1]], [v[2], 0, -v[0]], [-v[1], v[0], 0]])
    return np.eye(3) + k + k @ k / (1 + c)


def _faces(triangles):
    edges = triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0]
    cross = np.cross(*edges)
    area = np.linalg.norm(cross, axis=1) / 2.
    normal = np.divide(cross, (2 * area)[:, None], out=np.zeros_like(cross), where=area[:, None] > 1e-12)
    return normal, area


def candidates(triangles):
    """Directions to try as 'down': the largest flat faces of the convex hull, then the six axes."""
    found = []
    try:
        from scipy.spatial import ConvexHull
        hull = ConvexHull(triangles.reshape(-1, 3))
        normal, area = _faces(hull.points[hull.simplices])
        # The hull may wind a facet either way: point every normal away from the centre.
        centre = hull.points[hull.vertices].mean(axis=0)
        sign = np.sign(np.einsum('ij,ij->i', hull.points[hull.simplices].mean(axis=1) - centre, normal))
        normal = normal * np.where(sign == 0, 1, sign)[:, None]
        keys = np.round(normal / .02).astype(int)
        groups = {}
        for key, n, a in zip(map(tuple, keys), normal, area):
            entry = groups.setdefault(key, [np.zeros(3), 0.])
            entry[0] += n * a
            entry[1] += a
        for total, a in sorted(groups.values(), key=lambda item: -item[1])[:MAX_CANDIDATES]:
            found.append(_unit(total))
    except Exception:
        pass                                # a flat or degenerate mesh: the axes alone
    for axis in np.vstack([np.eye(3), -np.eye(3)]):
        if all(np.dot(axis, other) < .999 for other in found):
            found.append(axis)
    return found


def score(triangles, rotation, faces=None):
    """{contact_mm2, overhang_mm2, height_mm} of the mesh turned by rotation (down = -Z).

    Of a turn only the heights matter here: they are read from the points and normals (faces: what _faces answered for the
    mesh) as they are, a hose of half a million facets was turned 22 times in 11 s before."""
    normal, area = faces if faces is not None else _faces(triangles)
    up = np.asarray(rotation, float)[2]
    facing, z = normal @ up, (triangles.reshape(-1, 3) @ up).reshape(-1, 3)
    bottom = float(z.min())
    on_bed = facing < -.98
    on_bed[on_bed] = z[on_bed].max(axis=1) <= bottom + CONTACT_EPS_MM
    overhang = (facing < -math.sin(math.radians(OVERHANG_DEG + LEAN_TOLERANCE_DEG))) & ~on_bed
    return {'contact_mm2': float(area[on_bed].sum()), 'overhang_mm2': float(area[overhang].sum()),
            'height_mm': float(z.max() - bottom)}


def footprint_yaw(points):
    """Rotation about Z (radians) putting the long side of the smallest rectangle around the XY points along X."""
    hull = hull2d(points[:, :2])
    if len(hull) < 3:
        return 0.
    best = None
    for i in range(len(hull)):
        edge = hull[(i + 1) % len(hull)] - hull[i]
        if np.linalg.norm(edge) < 1e-9:
            continue
        angle = math.atan2(edge[1], edge[0])
        c, s = math.cos(-angle), math.sin(-angle)
        turned = hull @ np.array([[c, s], [-s, c]])
        size = turned.max(axis=0) - turned.min(axis=0)
        area = float(size[0] * size[1])
        if best is None or area < best[0] - 1e-9:
            best = (area, -angle if size[0] >= size[1] else -angle + math.pi / 2)
    return best[1] if best else 0.


def rotation_z(angle):
    c, s = math.cos(angle), math.sin(angle)
    return np.array([[c, -s, 0.], [s, c, 0.], [0., 0., 1.]])


def orientation(triangles, down=None):
    """(3 x 3 rotation model -> print, report): down from the program, else the best candidate face."""
    triangles = np.asarray(triangles, float).reshape(-1, 3, 3)
    faces = _faces(triangles)
    total = float(faces[1].sum())
    if down is not None:
        rotation = align_down(down)
        chosen, measured, reason = _unit(down), score(triangles, rotation, faces), 'program'
    else:
        best = None
        for direction in candidates(triangles):
            rotation = align_down(direction)
            measured = score(triangles, rotation, faces)
            # Overhangs cost support and surface; contact holds the part; a tall part prints longer and wobbles.
            rank = (measured['overhang_mm2'] - 1.5 * measured['contact_mm2']
                    + .25 * measured['height_mm'] * math.sqrt(max(total, 1e-9)))
            if measured['contact_mm2'] < 1.:
                rank += total                  # a point or an edge on the bed does not hold the part
            if best is None or rank < best[0] - 1e-9:
                best = (rank, direction, rotation, measured)
        _, chosen, rotation, measured = best
        reason = 'auto: least overhang beyond 45 degrees, largest contact, lowest height'
    yaw = rotation_z(footprint_yaw(triangles.reshape(-1, 3) @ rotation.T))
    return yaw @ rotation, {'down': [round(float(v), 4) for v in chosen], 'chosen': reason,
                            **{key: round(value, 2) for key, value in measured.items()}}


def hull2d(points):
    """Convex hull (counter-clockwise, no repeat) of 2D points: Andrew's monotone chain."""
    points = np.asarray(points, float)
    if len(points) > 1000:
        # The chain below is a Python loop: a mesh of 300 000 points took seconds.
        try:
            from scipy.spatial import ConvexHull
            points = points[ConvexHull(points).vertices]
        except Exception:
            pass                                # points on one line
    pts = np.unique(np.round(points, 6), axis=0)
    if len(pts) < 3:
        return pts
    pts = pts[np.lexsort((pts[:, 1], pts[:, 0]))]

    def half(sequence):
        chain = []
        for p in sequence:
            while len(chain) >= 2 and np.cross(chain[-1] - chain[-2], p - chain[-2]) <= 0:
                chain.pop()
            chain.append(p)
        return chain
    lower, upper = half(pts), half(pts[::-1])
    return np.array(lower[:-1] + upper[:-1])


def grown(hull, radius, samples=16):
    """The hull grown by radius (Minkowski sum with a disc, as the hull of shifted copies)."""
    if radius <= 0:
        return hull
    angles = np.linspace(0, 2 * math.pi, samples, endpoint=False)
    ring = np.stack([np.cos(angles), np.sin(angles)], axis=1) * radius / math.cos(math.pi / samples)
    return hull2d((hull[:, None, :] + ring[None, :, :]).reshape(-1, 2))


def raster(hull, res=RES_MM):
    """(grid, origin): cells of a convex polygon, the grid's cell (0, 0) at origin (its lower left corner)."""
    low, high = hull.min(axis=0), hull.max(axis=0)
    width, height = int(math.ceil((high[0] - low[0]) / res)) + 1, int(math.ceil((high[1] - low[1]) / res)) + 1
    xs = low[0] + (np.arange(width) + .5) * res
    ys = low[1] + (np.arange(height) + .5) * res
    gx, gy = np.meshgrid(xs, ys)
    inside = np.ones(gx.shape, bool)
    for i in range(len(hull)):
        a, b = hull[i], hull[(i + 1) % len(hull)]
        inside &= (b[0] - a[0]) * (gy - a[1]) - (b[1] - a[1]) * (gx - a[0]) >= -res * .75
    return inside, low


class Bed:
    """The area of a plate the parts may use (mm): the printable area both nozzles reach, without the excluded
    zones; reserve is the corner kept for the prime tower of a multi-colour plate."""

    def __init__(self, width, depth, usable, excluded=(), tower=(60., 45.)):
        self.width, self.depth = float(width), float(depth)
        self.usable = [float(v) for v in usable]
        self.excluded = [[float(v) for v in box] for box in excluded]
        x0, y0, x1, y1 = self.usable
        self.tower_at = (x1 - tower[0] - 10., y1 - tower[1] - 10.)
        self.reserve = (x1 - tower[0] - 20., y1 - tower[1] - 20., x1, y1)

    def grid(self, reserve=False, res=RES_MM):
        nx, ny = int(math.ceil(self.width / res)), int(math.ceil(self.depth / res))
        taken = np.ones((ny, nx), bool)
        x0, y0, x1, y1 = self.usable
        taken[int(math.ceil(y0 / res)):int(y1 / res), int(math.ceil(x0 / res)):int(x1 / res)] = False
        for bx0, by0, bx1, by1 in self.excluded + ([list(self.reserve)] if reserve else []):
            taken[max(0, int(by0 / res)):int(math.ceil(by1 / res)), max(0, int(bx0 / res)):int(math.ceil(bx1 / res))] = True
        return taken


def turn2d(points, degrees):
    angle = math.radians(degrees)
    c, s = math.cos(angle), math.sin(angle)
    return np.asarray(points, float) @ np.array([[c, s], [-s, c]])


def pack(items, bed, multi=False, gap=GAP_MM, res=RES_MM):
    """Place what fits of items (dicts with 'hull', the footprint around its centre) on one plate: sets 'rot'
    (degrees about Z) and 'xy' (the centre of the footprint box on the plate). Returns the items left over."""
    from scipy.signal import fftconvolve
    taken = bed.grid(reserve=multi, res=res)
    x0, y0, x1, y1 = bed.usable
    target = ((x0 + bed.reserve[0]) / 2. if multi else (x0 + x1) / 2., (y0 + y1) / 2.)
    left = []
    for item in sorted(items, key=lambda entry: -_area(entry['hull'])):
        best = None
        for rot in (0, 90, 180, 270):
            hull = turn2d(item['hull'], rot)
            low, high = hull.min(axis=0), hull.max(axis=0)
            kernel, origin = raster(grown(hull, gap / 2.), res)
            if kernel.shape[0] > taken.shape[0] or kernel.shape[1] > taken.shape[1]:
                continue
            hit = fftconvolve(taken.astype(np.float32), kernel[::-1, ::-1].astype(np.float32), mode='valid') > .5
            free = np.argwhere(~hit)
            if not len(free):
                continue
            # The centre of the footprint box for every free cell; the one nearest the target wins.
            cx = (low[0] + high[0]) / 2. - origin[0] + free[:, 1] * res
            cy = (low[1] + high[1]) / 2. - origin[1] + free[:, 0] * res
            distance = (cx - target[0]) ** 2 + (cy - target[1]) ** 2
            index = int(np.argmin(distance))
            if best is None or distance[index] < best[0] - 1e-6:
                best = (distance[index], rot, tuple(free[index]), kernel, (cx[index], cy[index]))
        if best is None:
            left.append(item)
            continue
        _, rot, (i, j), kernel, centre = best
        taken[i:i + kernel.shape[0], j:j + kernel.shape[1]] |= kernel
        item['rot'], item['xy'] = rot, (float(centre[0]), float(centre[1]))
    return left


def _area(hull):
    if len(hull) < 3:
        return 0.
    x, y = hull[:, 0], hull[:, 1]
    return float(abs(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1))) / 2.)


def plate_origin(index, count, width, depth, gap=.2):
    """Where Bambu Studio puts plate index of count: a grid of ceil(sqrt(count)) columns, 20 % apart."""
    columns = max(1, int(math.ceil(math.sqrt(count) - 1e-9)))
    row, column = divmod(index, columns)
    return column * width * (1 + gap), -row * depth * (1 + gap)
