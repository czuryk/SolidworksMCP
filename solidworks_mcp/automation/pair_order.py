"""The order a check measures its pairs of bodies in, and what it remembers of them. No SolidWorks here.

A check of an assembly used to measure every body of one component against every body of the other: 5516 pairs in an
assembly of 170 bodies, of which 363 had boxes nearer than the limit, and every pair repeated the kernel check and the
volumes of both bodies (137 pairs of components took 2130 s). A motion check did the opposite: a component whose box
lay farther than the minimum clearance plus 5 mm was left out, so an L-shaped frame 47 mm away was answered instead of
the part 27 mm away, or null.

Both take the pairs of bodies from the nearest boxes on now (nearest_first). The box of a body is a lower bound of its
distances, so the search ends at the first pair whose boxes lie farther apart than the least distance found. What a
run has read of a body copy (Check3, volume, box) and of a pair is kept in a PairMemory while the run lasts
(pair_memory); a turn or a slide of a copy changes its box and its pairs, not its volume.
"""

from __future__ import annotations

import threading
from contextlib import contextmanager

BOX_SLACK_MM = .1            # IBody2.GetBodyBox is approximate: the search goes this far past the least distance found
NESTED_SHARE = .01           # and a box counts as inside another within this share of its own diagonal

_SCOPE = threading.local()


def nearest_first(candidates, measure, keep=0., slack=BOX_SLACK_MM, best=None, stop=None, bounded=False):
    """Measure pairs from the nearest boxes on.

    candidates: [(distance of the boxes mm, pair)]; measure(pair) -> the clearance mm (0 for an overlap or a contact) or
    None for a pair that could not be measured. Every pair whose boxes lie within keep is measured (a check lists all of
    them); past keep the search ends at the first pair whose boxes lie farther apart than the least clearance found,
    because no later pair can be nearer. best: a clearance known already (of other pairs). stop() -> a reason to stop
    (a budget, a cancelled operation) or None, asked before every pair. bounded: the call is measure(pair, within), and
    past that distance (None: any) the clearance of the pair does not matter any more, only that it is no less.

    Answers (least clearance or None, its pair or None, pairs measured, [pairs a stop left out], the reason or None)."""
    nearest, measured = None, 0
    ordered = sorted(candidates, key=lambda entry: entry[0])
    for index, (gap, pair) in enumerate(ordered):
        if gap > keep and best is not None and gap >= best + slack:
            break
        reason = stop() if stop is not None else None
        if reason:
            left = [item for distance, item in ordered[index:]
                    if distance <= keep or best is None or distance < best + slack]
            return best, nearest, measured, left, reason
        value = measure(pair, None if best is None else max(best, keep)) if bounded else measure(pair)
        measured += 1
        if value is not None and (best is None or value < best):
            best, nearest = value, pair
    return best, nearest, measured, [], None


def may_be_nested(first, second):
    """Whether one of two boxes [x0, y0, z0, x1, y1, z1] could hold the other: the body of one can then lie wholly
    inside the other body although their surfaces are apart."""
    return _inside(first, second) or _inside(second, first)


def _inside(inner, outer):
    diagonal = sum((inner[i + 3] - inner[i]) ** 2 for i in range(3)) ** .5
    slack = max(BOX_SLACK_MM, NESTED_SHARE * diagonal)
    return all(inner[i] >= outer[i] - slack and inner[i + 3] <= outer[i + 3] + slack for i in range(3))


class PairMemory:
    """What one run of checks has read of its body copies and pairs. Every fact is read once; a reading that failed
    fails again without a new call."""

    def __init__(self):
        self._facts = {}
        self._pairs = {}

    def _of(self, body):
        # The body is held with its facts: the id of a released COM object could come back for another one.
        return self._facts.setdefault(id(body), {'body': body, 'moves': 0})

    def once(self, body, key, read):
        facts = self._of(body)
        if key not in facts:
            try:
                facts[key] = (read(body), None)
            except Exception as exc:
                facts[key] = (None, exc)
        value, error = facts[key]
        if error is not None:
            raise error
        return value

    def moved(self, body):
        """The copy was turned or slid: its box and its pairs are read again, its volume and kernel check stand."""
        facts = self._of(body)
        facts['moves'] += 1
        facts.pop('box', None)

    def pair(self, a, b, measure):
        """The evidence of a pair of copies that have not moved, measured once; a pair with a moved copy is measured
        at every position."""
        if self._of(a)['moves'] or self._of(b)['moves']:
            return measure()
        key, turned = (id(a), id(b)), (id(b), id(a))
        if key in self._pairs:
            return self._pairs[key]
        if turned in self._pairs:
            evidence = self._pairs[turned]
            points = evidence.get('closest_points_mm')
            return {**evidence, **({'closest_points_mm': list(reversed(points))} if points else {})}
        self._pairs[key] = measure()
        return self._pairs[key]


def current_memory():
    """The memory of the run on this thread, or None outside one."""
    return getattr(_SCOPE, 'memory', None)


@contextmanager
def pair_memory():
    """One run of checks: what is read of a body copy inside it is read once. A nested scope shares the outer one; the
    copies are released when the outer one ends."""
    memory = current_memory()
    if memory is not None:
        yield memory
        return
    memory = _SCOPE.memory = PairMemory()
    try:
        yield memory
    finally:
        _SCOPE.memory = None
