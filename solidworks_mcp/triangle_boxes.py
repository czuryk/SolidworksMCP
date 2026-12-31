"""Every triangle of a surface nearer to a point than a given reach; COM-free.

compare_mesh measured the triangles of the nearest support points. Beside small details those places were all taken by
their facets, and the long face a point lies on was never measured: a part compared with itself was 1.49 mm off. The
first answer is an upper bound, so a second look needs only the triangles whose box is nearer than it. The boxes stand
in a tree, eight to a node, read level by level for all points at once.
"""

from __future__ import annotations

import numpy as np

GROUP = 8
BUNDLE = 16                     # neighbouring points that read the upper levels together
SPREAD = 6                      # nodes per bundle from which every point goes on alone
PAIRS_MAX = 8_000_000           # point-box pairs held at once; more points than that allows are split


def _morton(points):
    """Order along a space-filling curve: neighbours in space come near each other in the array."""
    low, high = points.min(axis=0), points.max(axis=0)
    cells = ((points - low) / max(float((high - low).max()), 1e-9) * 1023.).astype(np.uint64)
    code = np.zeros(len(points), np.uint64)
    for bit in range(10):
        for axis in range(3):
            code |= ((cells[:, axis] >> np.uint64(bit)) & np.uint64(1)) << np.uint64(3 * bit + axis)
    return code


def _expand(owner, node, size, child_count):
    """Every pair with the children of its node, in the order of the owners."""
    start = node * size
    counts = np.minimum(size, child_count - start)
    offset = np.arange(int(counts.sum())) - np.repeat(np.cumsum(counts) - counts, counts)
    return np.repeat(owner, counts), np.repeat(start, counts) + offset


def _near(low, high, node, place_low, place_high, owner, limit):
    """The pairs whose boxes are nearer than the limit (a square); axis by axis, most fall at the first."""
    total = np.zeros(len(owner))
    for axis in range(3):
        gap = np.maximum(low[node, axis] - place_high[owner, axis], place_low[owner, axis] - high[node, axis])
        np.maximum(gap, 0., out=gap)
        total += gap * gap
        keep = total < limit[owner]
        if not keep.all():
            owner, node, total = owner[keep], node[keep], total[keep]
    return owner, node


class TriangleBoxes:
    def __init__(self, triangles):
        low, high = triangles.min(axis=1), triangles.max(axis=1)
        # Large triangles apart from the small ones: one among them would widen the box of its whole node.
        size = np.linalg.norm(high - low, axis=1)
        order = np.lexsort((_morton((low + high) / 2.), np.floor(np.log2(np.maximum(size, 1e-6)) / 2.)))
        self.order = order
        self.levels = [(low[order], high[order])]
        while len(self.levels[-1][0]) > GROUP:
            low, high = self.levels[-1]
            starts = np.arange(0, len(low), GROUP)
            self.levels.append((np.minimum.reduceat(low, starts), np.maximum.reduceat(high, starts)))

    def within(self, points, reach):
        """(point index, triangle index) of every triangle whose box is nearer to a point than its reach (one value
        per point), in the order of the points."""
        points = np.asarray(points, float)
        reach = np.maximum(np.asarray(reach, float), 0.)
        if not len(points):
            return np.zeros(0, np.int64), np.zeros(0, np.int64)
        along = np.argsort(_morton(points), kind='stable')
        owner, triangle = self._sorted(points[along], reach[along])
        back = along[owner]
        order = np.argsort(back, kind='stable')
        return back[order], triangle[order]

    def _sorted(self, points, reach):
        """within() of points that stand along a space-filling curve: the upper levels are read once for a bundle of
        neighbours, the lower ones point by point."""
        limit = reach * reach
        starts = np.arange(0, len(points), BUNDLE)
        bundle_low, bundle_high = np.minimum.reduceat(points, starts), np.maximum.reduceat(points, starts)
        bundle_limit = np.maximum.reduceat(limit, starts)
        level = len(self.levels) - 1
        count = len(self.levels[level][0])
        owner, node = np.repeat(np.arange(len(starts)), count), np.tile(np.arange(count), len(starts))
        while True:
            owner, node = _near(*self.levels[level], node, bundle_low, bundle_high, owner, bundle_limit)
            if not level or len(owner) > SPREAD * len(starts):
                break
            level -= 1
            owner, node = _expand(owner, node, GROUP, len(self.levels[level][0]))
        # From here every point of a bundle on its own; the pairs come out in the order of the points.
        if len(owner) * BUNDLE > PAIRS_MAX and len(points) > BUNDLE:
            return self._halves(points, reach)
        order = np.lexsort((node, owner))
        owner, node = owner[order], node[order]
        nodes = np.repeat(node, np.minimum(BUNDLE, len(points) - starts[owner]))
        owner, _ = self._members(owner, len(points))
        owner, node = _near(*self.levels[level], nodes, points, points, owner, limit)
        while level:
            if len(owner) * GROUP > PAIRS_MAX and len(points) > BUNDLE:
                return self._halves(points, reach)
            level -= 1
            owner, node = _expand(owner, node, GROUP, len(self.levels[level][0]))
            owner, node = _near(*self.levels[level], node, points, points, owner, limit)
        return owner, self.order[node]

    @staticmethod
    def _members(bundle, count):
        start = bundle * BUNDLE
        counts = np.minimum(BUNDLE, count - start)
        offset = np.arange(int(counts.sum())) - np.repeat(np.cumsum(counts) - counts, counts)
        return np.repeat(start, counts) + offset, counts

    def _halves(self, points, reach):
        half = max(BUNDLE, len(points) // 2 // BUNDLE * BUNDLE)
        first, second = self._sorted(points[:half], reach[:half]), self._sorted(points[half:], reach[half:])
        return np.concatenate([first[0], second[0] + half]), np.concatenate([first[1], second[1]])
