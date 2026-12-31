"""The CAD faces of a part that came as triangles: planes, cylinders, cones, spheres and tori with their numbers and true
borders of lines and arcs; COM-free.

The triangles a CAD system writes have their corners on the exact surfaces, so nothing is guessed: a face is the set of
triangles whose corners lie on one surface. Neighbouring triangles in one plane make strips, and strips whose corners lie
on one circle make a cylinder.
"""

from __future__ import annotations

import math
import time

import numpy as np

STEP_DEG = 42.                 # neighbouring strips of a curved face turn by less
OFF_MM = .003                  # corners of one face lie on its surface within this
EXACT_MM = 2e-4                # and those of a CAD mesh in single precision within this
TIME_LIMIT = 25.               # seconds spent on faces that are no plane or cylinder
MAX_POINTS = 1500              # of a face used for one fit


class Welded:
    """A mesh with shared corners, its facet normals and the pairs of facets that share an edge."""

    def __init__(self, triangles):
        from scipy.sparse import coo_matrix
        from scipy.sparse.csgraph import connected_components
        from scipy.spatial import cKDTree
        corners = np.asarray(triangles, float).reshape(-1, 3)
        # STL holds single precision: 3e-5 mm at 300 mm.
        self.noise = max(2e-5, float(np.abs(corners).max(initial=0.)) * 1.2e-7)
        cell = max(1e-4, 4. * self.noise)
        keys = np.round(corners / cell).astype(np.int64)
        order = np.lexsort(keys.T)
        new = np.ones(len(keys), bool)
        new[1:] = np.any(keys[order][1:] != keys[order][:-1], axis=1)
        index = np.empty(len(keys), np.int64)
        index[order] = np.cumsum(new) - 1
        points = corners[order][new]
        if len(points) > 1:
            pairs = cKDTree(points).query_pairs(cell, output_type='ndarray')
            if len(pairs):                       # one corner written into two neighbouring cells
                count, label = connected_components(coo_matrix((np.ones(len(pairs)), pairs.T), (len(points),) * 2), False)
                first = np.full(count, -1)
                first[label[::-1]] = np.arange(len(points))[::-1]
                points, index = points[first], label[index]
        faces = index.reshape(-1, 3)
        real = (faces[:, 0] != faces[:, 1]) & (faces[:, 1] != faces[:, 2]) & (faces[:, 2] != faces[:, 0])
        cross = np.cross(points[faces[:, 1]] - points[faces[:, 0]], points[faces[:, 2]] - points[faces[:, 0]])
        double = np.linalg.norm(cross, axis=1)
        real &= double > 1e-10
        self.points, self.faces, self.kept = points, faces[real], np.flatnonzero(real)
        self.area = double[real] / 2.
        self.normals = cross[real] / double[real][:, None]
        corners = points[self.faces]
        longest = np.max([np.linalg.norm(corners[:, k] - corners[:, k - 1], axis=1) for k in range(3)], axis=0)
        self.height = 2. * self.area / longest
        # Directed edges; two facets of one edge make a pair.
        a, b = self.faces.ravel(), np.roll(self.faces, -1, axis=1).ravel()
        low, high = np.minimum(a, b), np.maximum(a, b)
        order = np.lexsort((high, low))
        low, high, owner = low[order], high[order], order // 3
        start = np.ones(len(low), bool)
        start[1:] = (low[1:] != low[:-1]) | (high[1:] != high[:-1])
        first = np.flatnonzero(start)
        count = np.diff(np.append(first, len(low)))
        two = first[count == 2]
        self.pairs = np.column_stack([owner[two], owner[two + 1]])
        self.pair_edge = np.column_stack([low[two], high[two]])
        self.turn = _turn(self.normals[self.pairs[:, 0]], self.normals[self.pairs[:, 1]])
        self.open_edges = int((count == 1).sum())
        # The facet beyond each side of a facet (-1: none) and how much the surface turns there.
        self.beyond, self.beyond_turn = np.full((len(self.faces), 3), -1), np.full((len(self.faces), 3), 9.)
        for one, other in ((two, two + 1), (two + 1, two)):
            self.beyond[order[one] // 3, order[one] % 3] = order[other] // 3
            self.beyond_turn[order[one] // 3, order[one] % 3] = self.turn


def _labels(count, pairs):
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    if not len(pairs):
        return count, np.arange(count)
    found, label = connected_components(coo_matrix((np.ones(len(pairs)), np.asarray(pairs).T), (count, count)), False)
    return found, label.astype(np.int64)


def _turn(first, second):
    return np.arctan2(np.linalg.norm(np.cross(first, second), axis=-1), np.einsum('...i,...i', first, second))


def strips(mesh):
    """(count, strip of every facet): the triangles that lie in one plane side by side."""
    a, b = mesh.pairs.T
    allowed = np.minimum(4e-4 + 2. * mesh.noise * (1. / mesh.height[a] + 1. / mesh.height[b]), math.radians(3.))
    return _labels(len(mesh.faces), mesh.pairs[mesh.turn < allowed])


# ---------------------------------------------------------------------------------------------
# One surface through corners
# ---------------------------------------------------------------------------------------------

def _frame(axis):
    """Two directions square to axis and to each other (np.cross is slow on single vectors)."""
    x, y, z = (float(v) for v in axis)
    if abs(x) <= abs(y) and abs(x) <= abs(z):
        size = math.hypot(y, z)
        a, b, c = 0., z / size, -y / size
    elif abs(y) <= abs(z):
        size = math.hypot(x, z)
        a, b, c = -z / size, 0., x / size
    else:
        size = math.hypot(x, y)
        a, b, c = y / size, -x / size, 0.
    return np.array([a, b, c]), np.array([y * c - z * b, z * a - x * c, x * b - y * a])


def _some(points):
    if len(points) <= MAX_POINTS:
        return points
    return points[np.random.default_rng(0).choice(len(points), MAX_POINTS, replace=False)]


def _turned(kind, points, axis, origin, numbers, rounds=40):
    """Least squares of the distances of points from a cylinder (radius), a cone (radius, slope) or a torus (radius,
    height, tube) by Gauss-Newton steps with the derivatives written out: the axis tilts and moves, the numbers follow."""
    numbers, damp, best = np.asarray(numbers, float), 1e-6, None
    for _ in range(rounds):
        first, second = _frame(axis)
        local = points - origin
        x, y, along = local @ first, local @ second, local @ axis
        out = np.maximum(np.hypot(x, y), 1e-12)
        cos, sin = x / out, y / out
        if kind == 'cylinder':
            off, by_out, by_along = out - numbers[0], np.ones(len(out)), np.zeros(len(out))
            rest = [-by_out]
        elif kind == 'cone':
            wide = math.hypot(1., numbers[1])
            off = (out - numbers[0] - along * numbers[1]) / wide
            by_out, by_along = np.full(len(out), 1. / wide), np.full(len(out), -numbers[1] / wide)
            rest = [-by_out, -along / wide - off * numbers[1] / wide ** 2]
        else:
            across, up = out - numbers[0], along - numbers[1]
            size = np.maximum(np.hypot(across, up), 1e-12)
            off, by_out, by_along = size - numbers[2], across / size, up / size
            rest = [-by_out, -by_along, -np.ones(len(out))]
        cost = float(off @ off)
        if best is None or cost < best[0]:
            gain = None if best is None else best[0] - cost
            best, damp = (cost, axis, origin, numbers), max(damp / 4., 1e-12)
            rows = np.column_stack([(by_along * out - by_out * along) * cos, (by_along * out - by_out * along) * sin,
                                    -by_out * cos, -by_out * sin, *rest])
            normal, slope = rows.T @ rows, rows.T @ off
            if gain is not None and gain <= 1e-9 * cost + 1e-18 * len(off):
                break
        else:
            damp *= 16.
            if damp > 1e6:
                break
        _, axis, origin, numbers = best
        step = np.linalg.solve(normal + damp * np.diag(np.diag(normal) + 1e-12), -slope)
        first, second = _frame(axis)
        axis = axis + step[0] * first + step[1] * second
        axis = axis / np.linalg.norm(axis)
        origin, numbers = origin + step[2] * first + step[3] * second, numbers + step[4:]
    _, axis, origin, numbers = best
    if kind == 'torus':
        return Surface(kind, axis=axis, origin=origin + numbers[1] * axis, radius=float(numbers[0]), tube=float(numbers[2]))
    return Surface(kind, axis=axis, origin=origin, radius=float(numbers[0]),
                   **({'slope': float(numbers[1])} if kind == 'cone' else {}))


def circle_through(flat):
    """(centre, radius) of the least squares circle through points of a plane."""
    middle = flat.mean(axis=0)
    local = flat - middle
    a, b, c = np.linalg.lstsq(np.column_stack([2. * local, np.ones(len(local))]), (local ** 2).sum(axis=1), rcond=None)[0]
    return middle + (a, b), math.sqrt(max(c + a * a + b * b, 0.))


class Surface:
    """type, numbers and off(points): how far points lie beside the surface."""

    def __init__(self, kind, **numbers):
        self.kind = kind
        self.__dict__.update(numbers)

    def off(self, points):
        if self.kind == 'plane':
            return (points - self.origin) @ self.axis
        if self.kind == 'sphere':
            return np.linalg.norm(points - self.origin, axis=1) - self.radius
        local = points - self.origin
        along = local @ self.axis
        out = np.linalg.norm(local - along[:, None] * self.axis, axis=1)
        if self.kind == 'cylinder':
            return out - self.radius
        if self.kind == 'cone':
            return (out - self.radius - along * self.slope) / math.hypot(1., self.slope)
        return np.hypot(out - self.radius, along) - self.tube

    def outward(self, points):
        """Unit directions away from the axis, the centre or the middle of the tube."""
        local = points - self.origin
        if self.kind == 'sphere':
            found = local
        else:
            along = local @ self.axis
            out = local - along[:, None] * self.axis
            if self.kind == 'cylinder':
                found = out
            else:
                size = np.maximum(np.linalg.norm(out, axis=1), 1e-12)[:, None]
                if self.kind == 'cone':
                    found = out / size - self.slope * self.axis
                else:
                    found = local - self.radius * out / size
        return found / np.maximum(np.linalg.norm(found, axis=1), 1e-12)[:, None]


def fit_cylinder(points, axis, enough):
    """The cylinder about a direction known from its strips; the direction itself is fitted when that leaves more than
    enough beside it. None when there are too few corners to tell."""
    if len(points) < 6:
        return None
    points = _some(points)
    first, second = _frame(axis)
    centre, radius = circle_through(np.column_stack([points @ first, points @ second]))
    origin = centre[0] * first + centre[1] * second + axis * float((points @ axis).mean())
    found = Surface('cylinder', axis=axis, origin=origin, radius=radius)
    return found if np.abs(found.off(points)).max() <= enough else _turned('cylinder', points, axis, origin, [radius])


def fit_sphere(points):
    points = _some(points)
    middle = points.mean(axis=0)
    local = points - middle
    a, b, c, d = np.linalg.lstsq(np.column_stack([2. * local, np.ones(len(local))]), (local ** 2).sum(axis=1), rcond=None)[0]
    return Surface('sphere', origin=middle + (a, b, c), radius=math.sqrt(max(d + a * a + b * b + c * c, 0.)),
                   axis=np.array([0., 0., 1.]))


def _axis_of(centres, normals, weight):
    """(axis, a point of it) the normals of a surface of revolution all meet."""
    middle = centres.mean(axis=0)
    size = float(np.linalg.norm(centres - middle, axis=1).max()) or 1.
    local = (centres - middle) / size
    rows = np.column_stack([np.cross(local, normals), normals]) * np.sqrt(weight)[:, None]
    found = np.linalg.svd(rows, full_matrices=False)[2][-1]
    axis, moment = found[:3], found[3:]
    long = np.linalg.norm(axis)
    if long < 1e-6:
        return None
    axis, moment = axis / long, moment / long
    return axis, middle + size * np.cross(axis, moment)


def fit_turned(points, centres, normals, weight, kinds=('cone', 'torus')):
    """A cone and a torus through corners, by the axis their normals meet."""
    start = _axis_of(centres, normals, weight)
    if start is None:
        return []
    axis, origin = start
    points = _some(points)
    origin = origin + axis * float((points - origin).mean(axis=0) @ axis)
    first, second = _frame(axis)
    along = (points - origin) @ axis
    out = np.linalg.norm(points - origin - along[:, None] * axis, axis=1)
    found = []
    slope, radius = np.polyfit(along, out, 1) if np.ptp(along) > 1e-6 else (0., float(out.mean()))
    centre, tube = circle_through(np.column_stack([out, along]))
    for kind, numbers in (('cone', [radius, slope]), ('torus', [centre[0], centre[1], tube])):
        if kind not in kinds or kind == 'torus' and not (tube < 1e4 and centre[0] > 0):
            continue
        try:
            found.append(_turned(kind, points, axis, origin, numbers))
        except np.linalg.LinAlgError:
            continue
    return found


# ---------------------------------------------------------------------------------------------
# The faces of a mesh
# ---------------------------------------------------------------------------------------------

class Faces:
    """found: [(kind, Surface or None, facet indices)] of a welded mesh; a kind without a surface is 'freeform'."""

    def __init__(self, mesh, tolerance=OFF_MM, time_limit=TIME_LIMIT):
        self.mesh, self.tolerance = mesh, tolerance
        self.deadline = time.perf_counter() + time_limit
        self.count, self.strip = strips(mesh)
        self.region = np.full(len(mesh.faces), -1, np.int64)
        self._seen = np.zeros(len(mesh.faces), bool)
        self._place = np.full(len(mesh.faces), -1, np.int64)
        self.facets = np.bincount(self.strip, minlength=self.count)
        self.area = np.bincount(self.strip, weights=mesh.area, minlength=self.count)
        order = np.argsort(self.strip, kind='stable')
        self._order, self._starts = order, np.searchsorted(self.strip[order], np.arange(self.count + 1))
        self.found, self.timed_out = [], False
        a, b = mesh.pairs.T
        # A sharp inner corner turns as much as a round one; only small turns belong to one curved face.
        self.bends = np.flatnonzero((self.strip[a] != self.strip[b]) & (mesh.turn < math.radians(STEP_DEG)) &
                                    (mesh.turn > 2e-4))
        if len(self.bends):
            self._cylinders()
            self._curves()
            sectors = self._sectors()
            self._others()
            for _, surface, members in sectors:
                left = members[self.region[members] < 0]
                if len(np.unique(self.strip[left])) >= 3:
                    self._put(surface, left)
        self._flat()

    # -- shared -------------------------------------------------------------------------------
    def _of(self, names):
        """The facets of strips."""
        names = np.asarray(names)
        sizes = self._starts[names + 1] - self._starts[names]
        inside = np.arange(sizes.sum()) - np.repeat(np.cumsum(sizes) - sizes, sizes)
        return self._order[np.repeat(self._starts[names], sizes) + inside]

    def _corners(self, members):
        return self.mesh.points[np.unique(self.mesh.faces[members])]

    def _on(self, surface, members, limit):
        """Those of members whose corners lie on surface and that face as it does."""
        mesh = self.mesh
        corners = mesh.points[mesh.faces[members]]
        near = (np.abs(surface.off(corners.reshape(-1, 3))).reshape(-1, 3) <= limit).all(axis=1)
        members, corners = members[near], corners[near]
        side = np.abs(np.einsum('ij,ij->i', surface.outward(corners.mean(axis=1)), mesh.normals[members]))
        return members[side > math.cos(math.radians(STEP_DEG / 2. + 4.))]

    def _take(self, surface, seed, limit):
        """The free facets joined to seed whose corners lie on surface."""
        mesh, seen = self.mesh, self._seen
        front = self._on(surface, seed, limit)
        tested, taken = [seed], [front]
        seen[seed] = True
        while len(front):
            more = np.unique(mesh.beyond[front])
            more = more[more >= 0]
            more = more[~seen[more] & (self.region[more] < 0)]
            seen[more] = True
            tested.append(more)
            front = self._on(surface, more, limit) if len(more) else more
            taken.append(front)
        seen[np.concatenate(tested)] = False
        return np.concatenate(taken)

    def _put(self, surface, members, kind=None):
        self.region[members] = len(self.found)
        self.found.append((kind or surface.kind, surface, members))

    def _groups(self, members):
        """Members joined over small turns, the largest group first."""
        if not len(members):
            return []
        place = self._place
        place[members] = np.arange(len(members))
        beyond = self.mesh.beyond[members]
        other = np.where(beyond >= 0, place[beyond], -1)
        place[members] = -1
        row, side = np.nonzero((other >= 0) & (self.mesh.beyond_turn[members] < math.radians(STEP_DEG)))
        _, label = _labels(len(members), np.column_stack([row, other[row, side]]))
        order = np.argsort(label, kind='stable')
        cut = np.flatnonzero(np.diff(label[order])) + 1
        return sorted((members[part] for part in np.split(order, cut)), key=len, reverse=True)

    def _limit(self, points):
        """How far corners may lie beside a curved surface through them: a tenth of how far they leave their plane. None
        when they hardly leave it, and any surface would do."""
        middle = points.mean(axis=0)
        some = _some(points)
        flat = np.linalg.svd(some - middle, full_matrices=False)[2][2]
        depth = float(np.ptp(points @ flat))
        return None if depth < 25. * self.mesh.noise else max(min(self.tolerance, .1 * depth), 2. * self.mesh.noise)

    # -- cylinders ----------------------------------------------------------------------------
    def _bent_pairs(self):
        """One row for every pair of neighbouring strips that turn a little: their shared edge, the circle through it and
        the far sides of both, and how well that circle is known."""
        mesh = self.mesh
        a, b = self.strip[mesh.pairs[self.bends].T]
        low, high = np.minimum(a, b), np.maximum(a, b)
        ends = mesh.points[mesh.pair_edge[self.bends]]
        long = np.linalg.norm(ends[:, 1] - ends[:, 0], axis=1)
        order = np.lexsort((-long, high, low))
        first = np.ones(len(order), bool)
        first[1:] = (low[order][1:] != low[order][:-1]) | (high[order][1:] != high[order][:-1])
        chosen = order[first]
        first_strip, second_strip = low[chosen], high[chosen]
        at = ends[chosen, 0]
        way = (ends[chosen, 1] - at) / long[chosen][:, None]
        far = []
        # The corners of every strip, to find how far it reaches from the shared edge.
        rows = np.unique(np.repeat(self.strip, 3) * len(mesh.points) + mesh.faces.ravel())
        owner, corner = rows // len(mesh.points), rows % len(mesh.points)
        starts = np.searchsorted(owner, np.arange(self.count + 1))
        for side in (first_strip, second_strip):
            sizes = starts[side + 1] - starts[side]
            pair = np.repeat(np.arange(len(side)), sizes)
            inside = np.arange(sizes.sum()) - np.repeat(np.cumsum(sizes) - sizes, sizes)
            local = mesh.points[corner[np.repeat(starts[side], sizes) + inside]] - at[pair]
            local -= np.einsum('ij,ij->i', local, way[pair])[:, None] * way[pair]
            reach = np.linalg.norm(local, axis=1)
            order = np.lexsort((-reach, pair))
            top = np.ones(len(order), bool)
            top[1:] = pair[order][1:] != pair[order][:-1]
            far.append(local[order][top])
        p, q = far
        cross = np.cross(p, q)
        double = (cross ** 2).sum(axis=1)
        good = double > 1e-18
        centre = np.zeros_like(p)
        centre[good] = np.cross((p[good] ** 2).sum(axis=1)[:, None] * q[good] -
                                (q[good] ** 2).sum(axis=1)[:, None] * p[good], cross[good]) / (2. * double[good])[:, None]
        radius = np.linalg.norm(centre, axis=1)
        chord = np.linalg.norm(p - q, axis=1)
        unsure = np.where(good, 3. * mesh.noise * (1. + 8. * radius ** 2 / np.maximum(chord, 1e-9) ** 2), np.inf)
        return {'first': first_strip, 'second': second_strip, 'at': at, 'way': way, 'long': long[chosen],
                'centre': at + centre, 'radius': radius, 'unsure': unsure,
                'widths': np.column_stack([np.linalg.norm(p, axis=1), np.linalg.norm(q, axis=1)]), 'good': good}

    def _cylinders(self):
        rows = self._bent_pairs()
        good = np.flatnonzero(rows['good'] & (rows['radius'] < 1e5) & (rows['unsure'] < .25 * rows['radius'] + .02))
        strip, pair = np.concatenate([rows['first'][good], rows['second'][good]]), np.concatenate([good, good])
        order = np.argsort(strip, kind='stable')
        strip, pair = strip[order], pair[order]
        start = np.flatnonzero(np.concatenate([[True], strip[1:] != strip[:-1]])) if len(strip) else np.zeros(0, int)
        size = np.diff(np.append(start, len(strip)))
        links = [], [], []
        for many in range(2, 13):
            groups = start[size == many]
            if not len(groups):
                continue
            i, j = np.triu_indices(many, 1)
            one, two = pair[groups[:, None] + i].ravel(), pair[groups[:, None] + j].ravel()
            parallel = np.linalg.norm(np.cross(rows['way'][one], rows['way'][two]), axis=1)
            tight = 2. * self.mesh.noise * (1. / rows['long'][one] + 1. / rows['long'][two]) + 2e-3
            room = rows['unsure'][one] + rows['unsure'][two] + .5 * self.tolerance
            apart = np.linalg.norm(np.cross(rows['centre'][one] - rows['centre'][two], rows['way'][one]), axis=1)
            lines = np.linalg.norm(np.cross(rows['at'][one] - rows['at'][two], rows['way'][one]), axis=1)
            same = (parallel < tight) & (np.abs(rows['radius'][one] - rows['radius'][two]) < room) & (apart < room) & \
                (lines > 1e-3)
            widths = np.column_stack([rows['widths'][one][same], rows['widths'][two][same]])
            for held, found in zip(links, (one[same], two[same], np.ptp(widths, axis=1) < .04 * widths.max(axis=1))):
                held.append(found)
        if not links[0] or not sum(map(len, links[0])):
            return
        one, two, even = (np.concatenate(item) for item in links)
        # Every row (a pair of strips) of one cylinder is joined to the next through the strip between them.
        _, label = _labels(len(rows['first']), np.column_stack([one, two]))
        order = np.argsort(label[one], kind='stable')
        cut = np.flatnonzero(np.diff(label[one][order])) + 1
        for members in sorted(np.split(order, cut), key=len, reverse=True):
            # Two rounds of one size on both sides of a flat face put four corners on a circle too: more is asked.
            if len(members) < 2 and not even[members[0]]:
                continue
            used = np.unique(np.concatenate([one[members], two[members]]))
            seed = self._of(np.unique(np.concatenate([rows['first'][used], rows['second'][used]])))
            seed = seed[self.region[seed] < 0]
            points = self._corners(seed)
            limit = self._limit(points) if len(points) >= 6 else None
            if limit is None:
                continue
            ways = rows['way'][used] * np.sign(rows['way'][used] @ rows['way'][used[np.argmax(rows['long'][used])]])[:, None]
            axis = (ways * rows['long'][used][:, None] ** 2).sum(axis=0)
            axis /= np.linalg.norm(axis)
            enough = min(limit, 4. * self.mesh.noise)
            try:
                surface = fit_cylinder(points, axis, enough)
                found = self._take(surface, seed, limit)
                if len(found) > len(seed):
                    surface = fit_cylinder(self._corners(found), surface.axis, enough) or surface
                    found = self._take(surface, found, limit)
            except (ValueError, np.linalg.LinAlgError):
                continue
            if len(found) and len(np.unique(self.strip[found])) >= 3:
                self._put(surface, found)

    def _drop(self, names):
        """Faces taken back: their facets are free again."""
        names = set(names)
        dropped = [item for k, item in enumerate(self.found) if k in names]
        self.found = [item for k, item in enumerate(self.found) if k not in names]
        for _, _, members in dropped:
            self.region[members] = -1
        for k, (_, _, members) in enumerate(self.found):
            self.region[members] = k
        return dropped

    def _run(self, axis, seed):
        """The free facets joined to seed over small turns whose normals are square to axis."""
        mesh, seen = self.mesh, self._seen
        tested, taken, front = [seed], [seed], seed
        seen[seed] = True
        while len(front):
            more = np.unique(mesh.beyond[front][mesh.beyond_turn[front] < math.radians(STEP_DEG)])
            more = more[more >= 0]
            more = more[~seen[more] & (self.region[more] < 0) & (self.facets[self.strip[more]] <= 4)]
            seen[more] = True
            tested.append(more)
            front = more[np.abs(mesh.normals[more] @ axis) < 2e-3 + 2. * mesh.noise / mesh.height[more]]
            taken.append(front)
        seen[np.concatenate(tested)] = False
        return np.concatenate(taken)

    def _curves(self):
        """A drawn-out curve that is no arc: a few of its strips lie on some cylinder by chance, and the curve goes on
        beyond them."""
        mesh, doubtful = self.mesh, []
        for k, (_, surface, members) in enumerate(self.found):
            many = len(np.unique(self.strip[members]))
            if many >= 6 and np.abs(surface.off(self._corners(members))).max() <= 10. * mesh.noise:
                continue
            strip = np.unique(self.strip[members])
            wide = 8. * np.median(self.area[strip])
            found = self._run(surface.axis, members)[len(members):]
            sizes = [len(np.unique(self.strip[part])) for part in self._groups(found[self.area[self.strip[found]] <= wide])]
            if max(sizes, default=0) >= 3:
                doubtful.append(k)
        for _, surface, members in self._drop(doubtful):
            if self.region[members[0]] >= 0:
                continue
            run = self._run(surface.axis, members)
            strip = np.unique(self.strip[run])
            run = run[self.area[self.strip[run]] <= 8. * np.median(self.area[strip])]
            part = next((item for item in self._groups(run) if np.isin(members[0], item)), run[:0])
            if len(np.unique(self.strip[part])) >= 6:
                self._put(Surface('extruded', axis=surface.axis, origin=surface.origin), part)
            else:
                self._put(surface, members)

    def _sectors(self):
        """Cylinders of one size side by side, each turned a little against the last: a ring or a ball between two of its
        meridians looks like that. They are taken back to be looked at together."""
        a, b = self.region[self.mesh.pairs[self.bends].T]
        both = (a >= 0) & (b >= 0) & (a != b)
        if not both.any():
            return []
        one, two = np.unique(np.sort(np.column_stack([a[both], b[both]]), axis=1), axis=0).T
        axis = np.array([surface.axis for _, surface, _ in self.found])
        radius = np.array([surface.radius if kind == 'cylinder' else -1. for kind, surface, _ in self.found])
        turn = _turn(axis[one], axis[two] * np.sign(np.einsum('ij,ij->i', axis[one], axis[two]))[:, None])
        same = (np.minimum(radius[one], radius[two]) > 0) & (turn > 1e-3) & (turn < math.radians(STEP_DEG)) & \
            (np.abs(radius[one] - radius[two]) < .02 * radius[one] + 2. * self.tolerance)
        return self._drop(np.unique(np.concatenate([one[same], two[same]])).tolist())

    # -- cones, spheres, tori -----------------------------------------------------------------
    def _fits(self, members):
        """(the simplest surface through all corners of the facets, how far corners may lie beside it) or None."""
        mesh = self.mesh
        points = self._corners(members)
        if len(points) < 9:
            return None
        limit = self._limit(points)
        if limit is None:
            return None
        ruled = self._ruled(members)
        if not ruled:
            ball = fit_sphere(points)
            if ball.radius < 1e4 and np.abs(ball.off(points)).max() <= limit:
                return ball, limit
        if len(points) < 12:
            return None
        centres = mesh.points[mesh.faces[members]].mean(axis=1)
        for surface in fit_turned(points, centres, mesh.normals[members], mesh.area[members], ('cone',) if ruled else
                                  ('cone', 'torus')):
            sound = surface.tube > 0 if surface.kind == 'torus' else abs(surface.slope) > 1e-4
            off = surface.off(points)
            if sound and np.isfinite(off).all() and np.abs(off).max() <= limit:
                return surface, limit
        return None

    def _ruled(self, members):
        """Whether every strip has neighbours on two sides only: a cylinder, a cone or a drawn-out curve. The two circles
        its corners lie on lie on a sphere and on a ring as well."""
        beyond = self.mesh.beyond[members]
        beyond = np.where(self.mesh.beyond_turn[members] < math.radians(STEP_DEG), beyond, -1)
        self._seen[members] = True
        inside = (beyond >= 0) & self._seen[beyond]
        self._seen[members] = False
        row, side = np.nonzero(inside)
        own, other = self.strip[members[row]], self.strip[beyond[row, side]]
        pairs = np.unique((own * self.count + other)[own != other])
        return not len(pairs) or np.bincount(np.unique(pairs // self.count, return_inverse=True)[1]).max() <= 2

    def _others(self):
        mesh = self.mesh
        a, b = mesh.pairs[self.bends].T
        joined = (self.region[a] < 0) & (self.region[b] < 0)
        bent = np.zeros(self.count, bool)
        bent[self.strip[a[joined]]] = bent[self.strip[b[joined]]] = True
        for group in self._groups(np.flatnonzero((self.region < 0) & bent[self.strip])):
            inside = np.unique(self.strip[group])
            if len(inside) < 4:
                continue
            fitted = self._fits(group)
            if fitted is not None:
                self._put(fitted[0], group)
                continue
            # A flat face runs smoothly into a round one: it is larger, or has more corners, than the facets of that.
            flat = (self.area[inside] > 8. * np.median(self.area[inside])) | (self.facets[inside] > 4)
            for part in self._groups(self._of(inside[~flat])):
                part = part[self.region[part] < 0]
                if len(np.unique(self.strip[part])) < 4:
                    continue
                fitted = self._fits(part)
                if fitted is not None:
                    self._put(fitted[0], self._take(fitted[0], part, fitted[1]))
                else:
                    self._pieces(part)

    def _pieces(self, group):
        """Several curved faces that run smoothly into each other: each from a few facets that lie on one surface."""
        mesh, tried = self.mesh, 0
        for start in group[np.argsort(-mesh.area[group])]:
            if tried > 60:
                return
            if time.perf_counter() > self.deadline:
                self.timed_out = True
                return
            if self.region[start] >= 0:
                continue
            tried += 1
            seed = np.array([start])
            for _ in range(5):
                more = mesh.beyond[seed][mesh.beyond_turn[seed] < math.radians(STEP_DEG)]
                seed = np.unique(np.concatenate([seed, more[self.region[more] < 0]]))
                if len(seed) > 40:
                    break
            fitted = self._fits(seed) if len(seed) >= 8 else None
            if fitted is None:
                continue
            surface, limit = fitted
            found = self._take(surface, seed, limit)
            again = self._fits(found) if len(found) > len(seed) else None
            if again is not None:
                surface = again[0]
                found = self._take(surface, found, again[1])
            if len(np.unique(self.strip[found])) >= 6:
                self._put(surface, found)
                tried = 0

    # -- planes and the rest ------------------------------------------------------------------
    def _flat(self):
        """What is left: strips alone are planes; many small ones side by side are a drawn-out or a free face."""
        mesh, planes = self.mesh, []
        for group in self._groups(np.flatnonzero(self.region < 0)):
            inside = np.unique(self.strip[group])
            if len(inside) >= 6:
                small = (self.area[inside] <= 8. * np.median(self.area[inside])) & (self.facets[inside] <= 4)
                rough = group[np.isin(self.strip[group], inside[small])]
                for part in self._groups(rough):
                    if len(np.unique(self.strip[part])) >= 6:
                        drawn = self._drawn_out(part)
                        self._put(drawn, part, None if drawn else 'freeform')
                inside = np.unique(self.strip[group[self.region[group] < 0]])
            planes += list(inside)
        for name in planes:
            members = self._order[self._starts[name]:self._starts[name + 1]]
            members = members[self.region[members] < 0]
            if not len(members):
                continue
            points = self._corners(members)
            normal = (mesh.normals[members] * mesh.area[members][:, None]).sum(axis=0)
            normal /= np.linalg.norm(normal)
            if len(points) > 3 and np.ptp(points @ normal) > 4. * mesh.noise:
                better = np.linalg.svd(_some(points) - points.mean(axis=0), full_matrices=False)[2][2]
                normal = better * np.sign(better @ normal)
            surface = Surface('plane', axis=normal, origin=normal * float((points @ normal).mean()))
            self._put(surface, members)

    def _drawn_out(self, members):
        """The direction a free curve was extruded along, when every normal is square to one."""
        mesh = self.mesh
        _, sizes, axes = np.linalg.svd(mesh.normals[members] * np.sqrt(mesh.area[members])[:, None], full_matrices=False)
        if sizes[2] > 2e-3 * sizes[0] or sizes[1] < 1e-3 * sizes[0]:
            return None
        return Surface('extruded', axis=axes[2], origin=mesh.points[mesh.faces[members[0], 0]])


# ---------------------------------------------------------------------------------------------
# Borders
# ---------------------------------------------------------------------------------------------

def border_loops(mesh, members):
    """[(corner indices, closed)] around a face, the face on the left of every loop seen from outside."""
    faces = mesh.faces[members]
    a, b = faces.ravel(), np.roll(faces, -1, axis=1).ravel()
    there = set(zip(a.tolist(), b.tolist()))
    follow = {}
    for start, end in zip(a.tolist(), b.tolist()):
        if (end, start) not in there:
            follow.setdefault(start, []).append(end)
    loops = []
    while follow:
        start = next(iter(follow))
        loop = [start]
        while True:
            ends = follow.get(loop[-1])
            if not ends:
                follow.pop(loop[-1], None)
                break
            step = ends[0]
            if len(ends) > 1 and len(loop) > 1:              # two loops touch in a corner: the sharpest turn stays inside
                back = mesh.points[loop[-2]] - mesh.points[loop[-1]]
                normal = mesh.normals[members].mean(axis=0)
                turns = [math.atan2(float(np.cross(mesh.points[e] - mesh.points[loop[-1]], back) @ normal),
                                    float((mesh.points[e] - mesh.points[loop[-1]]) @ back)) % (2. * math.pi) for e in ends]
                step = ends[int(np.argmin(turns))]
            ends.remove(step)
            if not ends:
                follow.pop(loop[-1])
            if step == start:
                break
            loop.append(step)
        closed = len(loop) > 2 and step == start if loop else False
        loops.append((loop, closed))
    return loops


def _line_reach(points, start, tolerance):
    """The last index a straight line from points[start] reaches with every point between on it."""
    count, reach = len(points), start + 1
    step = 1

    def fits(end):
        way = points[end] - points[start]
        long = float(np.linalg.norm(way))
        if long < 1e-9:
            return False
        local = points[start + 1:end] - points[start]
        along = local @ way / long
        beside = np.abs(local[:, 0] * way[1] - local[:, 1] * way[0]) / long
        return len(local) == 0 or (beside.max() <= tolerance and along.min() > 0 and along.max() < long and
                                   (np.diff(along) > 0).all())
    while reach + step < count and fits(reach + step):
        reach, step = reach + step, step * 2
    while step >= 1:
        if reach + step < count and fits(reach + step):
            reach += step
        step //= 2
    return reach


def _arc_through(points):
    """(centre, radius, worst corner beside it) of an arc through points that turn one way, else None."""
    ways = np.diff(points, axis=0)
    turns = ways[:-1, 0] * ways[1:, 1] - ways[:-1, 1] * ways[1:, 0]
    if (turns > 0).any() and (turns < 0).any():
        return None
    long = np.linalg.norm(ways, axis=1)
    angles = np.abs(np.arctan2(turns, (ways[:-1] * ways[1:]).sum(axis=1)))
    if angles.max(initial=0.) > math.radians(65.):
        return None
    centre, radius = circle_through(points)
    # Corners on a circle, and every chord short beside it: four corners of a rectangle lie on one too.
    if not 1e-6 < radius < 1e6 or long.max() > 1.1 * radius:
        return None
    if long[1:-1].size and long[1:-1].max() > 3. * max(np.median(long), 1e-9):
        return None
    return centre, radius, float(np.abs(np.linalg.norm(points - centre, axis=1) - radius).max())


def _arc_reach(points, start, tolerance):
    """The last index an arc from points[start] reaches (at least three chords), or start."""
    count = len(points)

    def fits(end):
        found = _arc_through(points[start:end + 1])
        return found is not None and found[2] <= tolerance
    reach, step = start + 3, 1
    if reach >= count or not fits(reach):
        return start
    while reach + step < count and fits(reach + step):
        reach, step = reach + step, step * 2
    while step >= 1:
        if reach + step < count and fits(reach + step):
            reach += step
        step //= 2
    return reach


def _turns(points):
    """The angle at every inner point of a run."""
    ways = np.diff(points, axis=0)
    return np.abs(np.arctan2(ways[:-1, 0] * ways[1:, 1] - ways[:-1, 1] * ways[1:, 0], (ways[:-1] * ways[1:]).sum(axis=1)))


def _pieces_of(points, tolerance):
    """[(kind, first index, last index)] of an open run of points: the fewest lines, arcs and splines."""
    count = len(points)
    # Corners of a real line or arc lie on it to the noise of the mesh. Within the tolerance alone a few chords of any
    # curve pass for one: such a piece costs more with every chord, so that a long curve becomes one spline.
    exact, reaches = min(EXACT_MM, tolerance), []
    for limit, dearer in ((exact, 0.), *(((tolerance, .2),) if tolerance > exact else ())):
        reaches.append(('line', 1., dearer, [_line_reach(points, k, limit) if k + 1 < count else k for k in range(count)]))
        reaches.append(('arc', 1.4, dearer, [_arc_reach(points, k, limit) for k in range(count)]))
    # A spline runs to the next corner of more than 30 degrees.
    turns = _turns(points)
    smooth = [count - 1] * count
    for k in range(count - 3, -1, -1):
        smooth[k] = k + 1 if turns[k] > math.radians(30.) else smooth[k + 1]
    cost, back = [0.] + [math.inf] * (count - 1), [None] * count
    for k in range(count - 1):
        if not math.isfinite(cost[k]):
            continue
        for kind, once, dearer, ends in reaches:
            reach = ends[k]
            for end in range(k + (3 if kind == 'arc' else 1), reach + 1):
                # A shorter arc or line is worth a look only near its end: a longer one never costs more.
                if end < reach - 1 and end > k + 3:
                    continue
                price = once + dearer * (end - k - 1)
                if cost[k] + price < cost[end] - 1e-12:
                    cost[end], back[end] = cost[k] + price, (kind, k)
        end = smooth[k]
        price = 3. + .25 * (end - k)            # dearer than the arcs and lines it could be, cheaper than chords
        if end - k >= 6 and cost[k] + price < cost[end] - 1e-12:
            cost[end], back[end] = cost[k] + price, ('spline', k)
    found, end = [], count - 1
    while end > 0:
        kind, start = back[end]
        found.append((kind, start, end))
        end = start
    return found[::-1]


def segments_of(points, closed, tolerance=OFF_MM):
    """Segments for model.outline of a run of points of a plane: ('line', a, b), ('arc', a, mid, b), ('spline', points),
    ('circle', centre, radius)."""
    points = np.asarray(points, float)
    if closed and len(points) >= 6:
        ring = np.vstack([points, points[:1]])
        whole = _arc_through(ring)
        if whole is not None and whole[2] <= tolerance and _arc_through(np.vstack([points[1:], points[:2]])) is not None:
            return [('circle', tuple(whole[0]), whole[1])]
    run, pieces = points, None
    if closed:
        start = int(np.argmax(_turns(np.vstack([points[-1:], points, points[:1]]))))
        for _ in range(2):
            points = np.roll(points, -start, axis=0)
            ring = np.vstack([points, points[:1]])
            tried = _pieces_of(ring, tolerance)
            if pieces is None or len(tried) < len(pieces):
                run, pieces = ring, tried
            start = tried[-1][1]                 # the sharpest corner may lie inside an arc: begin where a piece does
    else:
        pieces = _pieces_of(points, tolerance)
    found = []
    for kind, start, end in pieces:
        if kind == 'arc':
            centre, radius, _ = _arc_through(run[start:end + 1])
            middle = (end - start) // 2 + start
            way = run[middle] - centre
            found.append(('arc', tuple(run[start]), tuple(centre + way / np.linalg.norm(way) * radius), tuple(run[end])))
        elif kind == 'spline':
            found.append(('spline', [tuple(p) for p in run[start:end + 1]]))
        else:
            found.append(('line', tuple(run[start]), tuple(run[end])))
    return found
