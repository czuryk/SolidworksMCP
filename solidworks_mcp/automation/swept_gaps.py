"""Between two measured positions of a way (29.12.2026); COM-free.

asm.check.path and asm.check.insertion measure positions 2 mm or 2 degrees apart. A lid of 1 mm went through a rib of
0.5 mm between two of them and passed, and the tip of an arm of 300 mm moves 10 mm in 2 degrees. The gap of two
components changes by no more than one of them moves against the other: where their gaps at two positions together are
larger than that way, nothing is missed between them. Elsewhere this pair alone is measured in between, down to FINEST_MM
of its own way, so that a hinge with 0.2 mm around its pin does not make the whole arm slow.
"""

from __future__ import annotations

import numpy as np

FINEST_MM = .5                  # two parts meet for as long as both of them are thick along the way
MOST_PAIRS = 4000               # measures of one check


def _corners(box):
    low, high = np.asarray(box[:3], float), np.asarray(box[3:], float)
    return np.array([[(low, high)[(k >> axis) & 1][axis] for axis in range(3)] for k in range(8)])


def _placed(points, matrices):
    """(positions, 8, 3): the points under every 4 x 4 matrix."""
    return np.einsum('kij,pj->kpi', matrices[:, :3, :3], points) + matrices[:, None, :3, 3]


def _boxes_apart(points, box):
    """How far the boxes of placed corners are from a box: no more than the bodies are."""
    low, high = points.min(axis=1), points.max(axis=1)
    return np.linalg.norm(np.maximum(0., np.maximum(np.asarray(box[:3]) - high, low - np.asarray(box[3:]))), axis=1)


def _way(points):
    """How far the points go from every even position to the next one, by the odd position between them."""
    legs = np.linalg.norm(np.diff(points, axis=0), axis=2).max(axis=1)
    return legs[0::2] + legs[1::2]


class Between:
    """What a path leaves out between its positions, pair by pair."""

    def __init__(self, positions, boxes, matrices_at, measure, wanted=0., stop=None):
        """boxes {component: box where it stands}; matrices_at(position) -> {component: 4 x 4 matrix, mm} of the moving
        ones; measure(position, a, b, within) -> (gap mm, whether they are in each other's way); wanted: the clearance
        asked for; stop() -> a reason or None."""
        self.positions, self.boxes = [float(value) for value in positions], boxes
        self.measure, self.wanted, self.stop = measure, max(0., float(wanted)), stop
        self._matrices_at, self._known, self._corners = matrices_at, {}, {name: _corners(box) for name, box in boxes.items()}
        self.measured, self.coarsest = 0, 0.

    def _matrix(self, position, name):
        if position not in self._known:
            self._known[position] = self._matrices_at(position)
        return self._known[position].get(name)

    def _relative(self, positions, a, b):
        """The place of a as b sees it, at every position."""
        found = []
        for position in positions:
            first, second = self._matrix(position, a), self._matrix(position, b)
            first = np.eye(4) if first is None else first
            if second is not None:
                turned = second[:3, :3].T
                back = np.eye(4)
                back[:3, :3], back[:3, 3] = turned, -turned @ second[:3, 3]
                first = back @ first
            found.append(first)
        return np.array(found)

    def _seen(self, positions, a, b):
        """(how near the boxes are at the even positions, the way between them) of a pair: the smaller of the two ways,
        for the gap is the same from either side."""
        apart, ways = [], []
        for mover, other in ((a, b), (b, a)):
            points = _placed(self._corners[mover], self._relative(positions, mover, other))
            apart.append(_boxes_apart(points[0::2], self.boxes[other]))
            ways.append(_way(points))
        return np.maximum(*apart), np.minimum(*ways)

    def _gap(self, position, a, b, within):
        self.measured += 1
        return self.measure(position, a, b, within)

    def first(self, a, b, last=None):
        """(the first position between two given ones at which the pair is in each other's way, or None). last: the
        index of the position after which nothing matters any more."""
        ends = self.positions if last is None else self.positions[:last + 1]
        if len(ends) < 2:
            return None
        halves = [ends[0]] + [value for p, q in zip(ends, ends[1:]) for value in ((p + q) / 2., q)]
        apart, ways = self._seen(halves, a, b)
        unsure = np.flatnonzero((ways > FINEST_MM) & (apart[:-1] + apart[1:] < ways + 2. * self.wanted))
        gaps = {}
        for index in unsure:
            index = int(index)
            for end in (index, index + 1):
                if end not in gaps:
                    # Past the way the exact gap does not matter: it is known to be safe then.
                    gaps[end] = self._gap(ends[end], a, b, float(ways[index]) + 2. * self.wanted + 1.)[0]
            stack = [(ends[index], ends[index + 1], gaps[index], gaps[index + 1], float(ways[index]))]
            while stack:                            # the nearer half first: the first contact of the way is wanted
                p, q, gap_p, gap_q, way = stack.pop()
                if way <= FINEST_MM or gap_p + gap_q >= way + 2. * self.wanted:
                    continue
                reason = self.stop() if self.stop is not None else None
                if reason or self.measured >= MOST_PAIRS:
                    self.coarsest = max(self.coarsest, way)
                    continue
                middle = (p + q) / 2.
                gap, hit = self._gap(middle, a, b, way + 2. * self.wanted + 1.)
                if hit:
                    return middle
                quarters = [p, (p + middle) / 2., middle, (middle + q) / 2., q]
                _, (first, second) = self._seen(quarters, a, b)
                stack += [(middle, q, gap, gap_q, float(second)), (p, middle, gap_p, gap, float(first))]
        return None


def missed(positions, boxes, pairs, matrices_at, measure, wanted=0., last=None, stop=None):
    """({position: (a, b)} of the contacts between the positions of a path, the longest way (mm) that was left between
    two measures of a pair near each other, None when that is no more than FINEST_MM)."""
    between, found, order = Between(positions, boxes, matrices_at, measure, wanted, stop), {}, list(positions)
    for a, b in pairs:
        at = between.first(a, b, last)
        if at is not None:
            found.setdefault(at, (a, b))
            # Nothing after the first contact changes the answer.
            low = next(index for index, (p, q) in enumerate(zip(order, order[1:])) if min(p, q) <= at <= max(p, q))
            last = low + 1 if last is None else min(last, low + 1)
    return found, (round(between.coarsest, 2) if between.coarsest > FINEST_MM else None)
