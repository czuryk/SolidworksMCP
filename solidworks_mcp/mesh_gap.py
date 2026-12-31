"""The least distance of two triangle surfaces, exact, 0 where they cross; open meshes included. COM-free.

A bought part imported as graphics is often an open mesh. Its distance to another part was measured with rays along every
edge and with the nearest points of up to 20000 vertices: nine positions of an AMS beside three such parts took 255 s
(acceptance of 6.46.0rc68 on a copy of the project, 28.12.2026), and the distance of two edges was missed. Here both
surfaces stand in trees of boxes, eight to a node, that are read together: a few of the nearest boxes are followed down
to their triangles first, then every pair of boxes farther apart than the distance found is dropped, and only the
triangles left at the end are measured. The boxes of slanted faces overlap: of their triangles those go too that lie
farther apart along the line of the nearest places found, the normal of either or the line of their centres.

Two threads with an even play between them are near each other everywhere: 4.6 million pairs of triangles for a nut on
a chimney, 49 s before those bounds and 11 s with them. Two closed solids are handed to manifold3d then: its search of
0.8 s needs a short distance to look within, and that is found by then (its search within a metre took minutes).
"""

from __future__ import annotations

from functools import cached_property

import numpy as np

from .triangle_boxes import GROUP, _expand, _morton

FIRST = 48                   # pairs of boxes followed down to their triangles first, for a distance to compare with
BLOCK = 20000                # and after that four times as many every time, up to these; the farther ones wait
LEAVES = 128                 # pairs of triangles measured at once to begin with, then four times as many every time
FINE_MM = 1e-5               # a pair has to be nearer than the least distance by this to be looked at
TOUCH_MM = 1e-4              # nothing nearer than this is looked for: two faces in contact, to the noise of their meshes
CHUNK = 16384                # pairs of triangles bounded at once: what fits the cache of a processor
MANY = 300000                # pairs of triangles looked at before two closed solids go to manifold3d
COARSE = 8000                # triangles of two solids below which manifold3d answers sooner itself
PLACE_MM = 1e-3              # and a place where the two are farther apart than manifold3d says by this is good enough
SLIVER = 1e-6                # twice the area of a triangle by the square of its longest side: below it has no normal
INSIDE = 1e-9                # share of an edge a point may lie outside of its triangle


class Surface:
    """Triangles (N, 3, 3) in mm with the tree of their boxes."""

    def __init__(self, triangles, order=None):
        triangles = np.asarray(triangles, dtype=float).reshape(-1, 3, 3)
        if order is None and not len(triangles):
            order = np.arange(0)                 # nothing is near a surface without triangles
        if order is None:
            low, high = triangles.min(axis=1), triangles.max(axis=1)
            # Large triangles apart from the small ones: one among them would widen the box of its whole node.
            size = np.linalg.norm(high - low, axis=1)
            order = np.lexsort((_morton((low + high) / 2.), np.floor(np.log2(np.maximum(size, 1e-6)) / 2.)))
            triangles = triangles[order]
        self.order, self.triangles = order, triangles
        self.levels = [(triangles.min(axis=1), triangles.max(axis=1))]
        while len(self.levels[-1][0]) > GROUP:
            low, high = self.levels[-1]
            starts = np.arange(0, len(low), GROUP)
            self.levels.append((np.minimum.reduceat(low, starts), np.maximum.reduceat(high, starts)))

    @cached_property
    def planes(self):
        """(unit normals, their products with a corner, centres) of the triangles; no normal for a sliver."""
        corner = self.triangles[:, 0]
        along, across = self.triangles[:, 1] - corner, self.triangles[:, 2] - corner
        normal = np.cross(along, across)
        length = np.sqrt(np.einsum('ij,ij->i', normal, normal))
        sides = np.maximum(np.einsum('ij,ij->i', along, along), np.einsum('ij,ij->i', across, across))
        flat = length <= SLIVER * sides
        normal = np.where(flat[:, None], 0., normal / np.where(flat, 1., length)[:, None])
        return normal, np.einsum('ij,ij->i', normal, corner), self.triangles.mean(axis=1)

    def moved(self, matrix):
        """The surface placed by a 3 x 4 matrix; the order of its triangles stays."""
        matrix = np.asarray(matrix, dtype=float)
        return Surface(self.triangles @ matrix[:, :3].T + matrix[:, 3], self.order)


def _box_gaps(first, second, i, j):
    """The squares of the distances of pairs of boxes."""
    gap = np.maximum(first[0][i] - second[1][j], second[0][j] - first[1][i])
    np.maximum(gap, 0., out=gap)
    return np.einsum('ij,ij->i', gap, gap)


def _bounded(first, second, i, j, limit):
    """The pairs of triangles that can be nearer than the limit, with the square of a distance each is not nearer
    than: how far apart the two lie along the normal of the second, of the first and along the line of their
    centres."""
    kept = []
    normals, others = first.planes, second.planes
    for start in range(0, len(i), CHUNK):
        one, other = i[start:start + CHUNK], j[start:start + CHUNK]
        a, b, bound = first.triangles[one], second.triangles[other], np.zeros(len(one))
        for step in range(3):
            if step < 2:
                (normal, at, _), rows, corners = (others, other, a) if step == 0 else (normals, one, b)
                height = np.einsum('nkc,nc->nk', corners, normal[rows]) - at[rows][:, None]
                apart = np.maximum(height.min(axis=1), -height.max(axis=1))
            else:
                line = others[2][other] - normals[2][one]
                length = np.sqrt(np.einsum('ij,ij->i', line, line))
                apart = np.einsum('nkc,nc->nk', b, line).min(axis=1) - np.einsum('nkc,nc->nk', a, line).max(axis=1)
                apart = apart / np.where(length > 0, length, 1.)
            near = apart < limit
            bound = np.maximum(bound, apart)[near]
            one, other, a, b = one[near], other[near], a[near], b[near]
        kept.append((one, other, bound * bound))
    return tuple(np.concatenate(part) for part in zip(*kept)) if kept else (i, j, np.zeros(0))


def _inside(points, corner, along, across):
    """Whether points (n, k, 3) lie over the triangles corner + u along + v across (n, 1, 3); never over one without
    area."""
    offset = points - corner
    a, b, c = (np.sum(x * y, axis=-1) for x, y in ((along, along), (along, across), (across, across)))
    p, q = np.sum(offset * along, axis=-1), np.sum(offset * across, axis=-1)
    area = a * c - b * b
    flat = area <= 1e-18 * np.maximum(a * c, 1e-30)
    area = np.where(flat, 1., area)
    u, v = (c * p - b * q) / area, (a * q - b * p) / area
    return ~flat & (u >= -INSIDE) & (v >= -INSIDE) & (u + v <= 1. + INSIDE)


def _over_faces(first, second):
    """For pairs of triangles (n, 3, 3): the distances of the corners of the first to the faces of the second they lie
    over (inf beside them) and the places there, and whether an edge of the first passes through the second and where."""
    corner = second[:, :1]
    along, across = second[:, 1:2] - corner, second[:, 2:3] - corner
    normal = np.cross(along, across)
    length = np.linalg.norm(normal, axis=-1, keepdims=True)
    normal = normal / np.where(length > 0, length, 1.)
    height = np.sum((first - corner) * normal, axis=-1)                               # (n, 3)
    places = first - height[..., None] * normal
    distance = np.where(_inside(first, corner, along, across), np.abs(height), np.inf)
    after = np.roll(height, -1, axis=1)
    crossing = height * after < 0
    share = np.where(crossing, height / np.where(crossing, height - after, 1.), 0.)
    points = first + share[..., None] * (np.roll(first, -1, axis=1) - first)
    return distance, places, crossing & _inside(points, corner, along, across), points


def _between_edges(first, second):
    """The distances (n, 9) of every edge of the first triangles to every edge of the second, with their places."""
    p, q = first[:, :, None], second[:, None]
    d1 = np.roll(first, -1, axis=1)[:, :, None] - p
    d2 = np.roll(second, -1, axis=1)[:, None] - q
    r = p - q
    a, e, b = np.sum(d1 * d1, axis=-1), np.sum(d2 * d2, axis=-1), np.sum(d1 * d2, axis=-1)
    c, f = np.sum(d1 * r, axis=-1), np.sum(d2 * r, axis=-1)
    a, e = np.broadcast_to(a, b.shape), np.broadcast_to(e, b.shape)
    safe_a, safe_e = np.where(a > 0, a, 1.), np.where(e > 0, e, 1.)
    area = a * e - b * b
    skew = area > 1e-12 * a * e
    s = np.where(skew, np.clip((b * f - c * e) / np.where(skew, area, 1.), 0., 1.), 0.)
    t = np.where(e > 0, (b * s + f) / safe_e, 0.)
    s = np.where(t < 0, np.clip(-c / safe_a, 0., 1.), np.where(t > 1, np.clip((b - c) / safe_a, 0., 1.), s))
    s = np.where(a > 0, s, 0.)
    t = np.clip(t, 0., 1.)
    on_first, on_second = p + s[..., None] * d1, q + t[..., None] * d2
    gap = on_first - on_second
    n = len(first)
    return np.sqrt(np.sum(gap * gap, axis=-1)).reshape(n, 9), on_first.reshape(n, 9, 3), on_second.reshape(n, 9, 3)


def triangle_gaps(first, second):
    """(distances, places on the first, places on the second) of pairs of triangles (n, 3, 3), 0 where they cross."""
    rows = np.arange(len(first))
    distance, on_first, on_second = _between_edges(first, second)
    best = distance.argmin(axis=1)
    least, p, q = distance[rows, best], on_first[rows, best], on_second[rows, best]
    for one, other, swapped in ((first, second, False), (second, first, True)):
        over, places, crossing, points = _over_faces(one, other)
        best = over.argmin(axis=1)
        nearer = over[rows, best] < least
        least = np.where(nearer, over[rows, best], least)
        corner, face = one[rows, best], places[rows, best]
        if swapped:
            corner, face = face, corner
        p, q = np.where(nearer[:, None], corner, p), np.where(nearer[:, None], face, q)
        through = crossing.any(axis=1)
        if through.any():
            at = points[rows, crossing.argmax(axis=1)]
            least = np.where(through, 0., least)
            p, q = np.where(through[:, None], at, p), np.where(through[:, None], at, q)
    return least, p, q


def least_gap(first, second, within=np.inf, solids=None):
    """(distance mm, place on the first, place on the second) of two Surface; 0 where they cross, at most TOUCH_MM where
    they touch. within: farther than this the distance is not needed, (inf, None, None) says that it is no less. solids:
    the same two as manifold3d solids, when both are closed: they give the distance of two that are near each other
    everywhere, and then its places are true to PLACE_MM."""
    found, seen, least = [np.inf, None, None], 0, None
    if not len(first.triangles) or not len(second.triangles):
        return tuple(found)
    reach, enough = within, TOUCH_MM

    def measure(i, j):
        """The triangles i of the first against j of the second."""
        nearest(*triangle_gaps(first.triangles[i], second.triangles[j]))

    def nearest(distance, p, q):
        index = int(distance.argmin())
        if distance[index] < found[0]:
            found[:] = float(distance[index]), p[index].tolist(), q[index].tolist()

    def wanted():
        """A pair is looked at only when it can be nearer than this."""
        return max(min(found[0], reach) - FINE_MM, 0.)

    def along_the_line(i, j):
        """Which pairs can still be nearer along the line of the nearest places found so far. Cheaper than the bounds
        of every pair, and it leaves little to them where the two are far apart."""
        if not 0 < found[0] < np.inf:
            return np.ones(len(i), bool)
        line = np.subtract(found[2], found[1]) / found[0]
        if len(i) * 2 < len(first.triangles) + len(second.triangles):
            return (second.triangles[j] @ line).min(axis=1) - (first.triangles[i] @ line).max(axis=1) < wanted()
        return (second.triangles @ line).min(axis=1)[j] - (first.triangles @ line).max(axis=1)[i] < wanted()

    def parted(count, i, j, gaps):
        """The nearest pairs, and the others."""
        if len(i) <= count:
            return (i, j, gaps), (i[:0], j[:0], gaps[:0])
        order = np.argpartition(gaps, count)
        near, far = order[:count], order[count:]
        return (i[near], j[near], gaps[near]), (i[far], j[far], gaps[far])
    tops = [len(surface.levels) - 1 for surface in (first, second)]
    counts = [len(surface.levels[top][0]) for surface, top in zip((first, second), tops)]
    waiting = [(*tops, np.repeat(np.arange(counts[0]), counts[1]), np.tile(np.arange(counts[1]), counts[0]), None)]
    block = FIRST
    while waiting and found[0] > enough:
        if solids is not None and least is None and seen > MANY:
            least = float(solids[0].min_gap(solids[1], min(found[0], within)))
            if least >= within:
                break
            reach = enough = max(least + PLACE_MM, TOUCH_MM)
            continue
        level, other, i, j, gaps = waiting.pop()
        if gaps is None:
            gaps = _box_gaps(first.levels[level], second.levels[other], i, j)
        near = gaps < wanted() ** 2
        i, j, gaps = i[near], j[near], gaps[near]
        if not len(i):
            continue
        if not level and not other:
            seen, size = seen + len(i), LEAVES
            while len(i) and found[0] > enough:
                (these, those, _), (i, j, gaps) = parted(size, i, j, gaps)
                measure(these, those)
                near = (gaps < wanted() ** 2) & along_the_line(i, j)
                i, j, gaps = i[near], j[near], gaps[near]
                if size == LEAVES and len(i) > LEAVES:
                    i, j, gaps = _bounded(first, second, i, j, wanted())
                size *= 4
            block = min(block * 4, BLOCK)
            continue
        (i, j, _), (later, later_other, gaps) = parted(block, i, j, gaps)
        if len(later):
            waiting.append((level, other, later, later_other, gaps))
        # A corner out of each box: the least distance is no more than that of any two of them.
        p, q = first.triangles[i * GROUP ** level, 0], second.triangles[j * GROUP ** other, 0]
        nearest(np.sqrt(np.einsum('ij,ij->i', p - q, p - q)), p, q)
        if level >= other:
            j, i = _expand(j, i, GROUP, len(first.levels[level - 1][0]))
            waiting.append((level - 1, other, i, j, None))
        else:
            i, j = _expand(i, j, GROUP, len(second.levels[other - 1][0]))
            waiting.append((level, other - 1, i, j, None))
    distance = found[0] if least is None else min(least, found[0])
    return (distance, found[1], found[2]) if distance < within else (np.inf, None, None)


def solid_triangles(solid):
    """(N, 3, 3) triangles (mm) of a manifold3d solid."""
    mesh = solid.to_mesh64()
    return np.asarray(mesh.vert_properties, dtype=float)[:, :3][np.asarray(mesh.tri_verts)]


def solids_gap(first, second, within):
    """The distance (mm) of two manifold3d solids that have nothing in common, `within` when it is no less. Their own
    min_gap is quick on small meshes, but looks at every pair of triangles nearer than that: 7.6 s for the pieces of a cut
    coil (29.12.2026)."""
    if first.is_empty() or second.is_empty():
        return within
    if first.num_tri() + second.num_tri() < COARSE:
        return min(float(first.min_gap(second, within)), within)
    found = least_gap(Surface(solid_triangles(first)), Surface(solid_triangles(second)), within, (first, second))
    return min(float(found[0]), within)


def piece_points(triangles, limit=64):
    """A vertex of every connected piece of a mesh, those of the largest pieces first."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    vertices, faces = np.unique(np.round(np.asarray(triangles, float).reshape(-1, 3), 5), axis=0, return_inverse=True)
    faces = faces.reshape(-1, 3)
    one, other = faces[:, [0, 1]].ravel(), faces[:, [1, 2]].ravel()
    links = coo_matrix((np.ones(len(one)), (one, other)), shape=(len(vertices), len(vertices)))
    _, piece = connected_components(links, directed=False)
    first = np.unique(piece, return_index=True)[1]
    return vertices[first[np.argsort(-np.bincount(piece), kind='stable')]][:limit]


def winding(points, triangles):
    """How many times closed surfaces go round each point: 0 outside of them all (the sum of the solid angles)."""
    turns = []
    for point in np.asarray(points, float):
        a, b, c = np.moveaxis(triangles - point, 1, 0)
        long_a, long_b, long_c = (np.linalg.norm(side, axis=1) for side in (a, b, c))
        over = np.einsum('ij,ij->i', a, np.cross(b, c))
        under = (long_a * long_b * long_c + np.einsum('ij,ij->i', a, b) * long_c +
                 np.einsum('ij,ij->i', b, c) * long_a + np.einsum('ij,ij->i', c, a) * long_b)
        turns.append(np.arctan2(over, under).sum() / (2. * np.pi))
    return np.array(turns)
