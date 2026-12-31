"""Where the camera stands while the sections of a loft are picked (COM-free).

SolidWorks resolves a pick in screen space. Two vertices in front of each other coincide there and the connector starts at
either one: the stations of a variable tube, whose vertices lie in front of each other in the Front view, gave a loft that
failed or twisted. A side of the section in front of the pick does the same: a plane leaning 45 degrees was seen from its
edge, its section was a line on the screen, and the loft joined its corners one off (28.12.2026).
"""

from __future__ import annotations

import math

import numpy as np

# Directions the camera may look along; others only where none of these shows the picks.
PICK_VIEWS = ((-1, -1, -1), (0, 0, -1), (0, -1, 0), (-1, 0, 0), (1, -1, -1), (-1, -1, 1))
LEAST_CLEAR = .2             # apparent distance of a pick from what may be taken for it, as a share of the true one
MORE_VIEWS = 200


def more_views(count=MORE_VIEWS):
    """Directions spread evenly over the half of a sphere that looks down; the opposite ones separate the same points."""
    k = np.arange(count) + .5
    down = 1 - k / count
    turn = k * math.pi * (3 - math.sqrt(5))
    flat = np.sqrt(1 - down * down)
    return [(float(a), float(b), float(c)) for a, b, c in zip(flat * np.cos(turn), -down, -flat * np.sin(turn))]


def _apart(points, starts, ends):
    """Distance of every point from the segment beside it in the list."""
    along = ends - starts
    length = np.maximum((along * along).sum(axis=1), 1e-30)
    share = np.clip(((points - starts) * along).sum(axis=1) / length, 0, 1)[:, None]
    return np.linalg.norm(points - starts - share * along, axis=1)


def _sides(sections, picks):
    """The sides of every section that do not end at its pick, each with that pick: (picks, starts, ends)."""
    rows = []
    for points, pick in zip(sections, picks):
        if len(points) < 3:
            continue
        for start, end in zip(points, list(points[1:]) + [points[0]]):
            if min(math.dist(start, pick), math.dist(end, pick)) >= 1e-9:
                rows.append((pick, start, end))
    rows = np.array(rows, float).reshape(-1, 3, 3)
    return rows[:, 0], rows[:, 1], rows[:, 2]


def pick_view(sections, picks):
    """Camera direction that shows every pick apart from all other section vertices and from the sides of its section.

    Returns the direction and the smallest apparent separation, 0 (coincident) to 1 (seen square on)."""
    vertices = np.array([point for points in sections for point in points], float).reshape(-1, 3)
    picks = np.asarray(picks, float).reshape(-1, 3)
    delta = (vertices[None] - picks[:, None]).reshape(-1, 3)
    size = np.linalg.norm(delta, axis=1)
    delta = delta[size >= 1e-9] / size[size >= 1e-9, None]
    sides = _sides(sections, picks)
    known = _apart(*sides)
    sides, known = [part[known >= 1e-9] for part in sides], known[known >= 1e-9]

    def separation(candidate):
        look = np.asarray(candidate, float) / np.linalg.norm(candidate)
        clear = float(np.sqrt(np.clip(1 - (delta @ look) ** 2, 0, None)).min()) if len(delta) else 1.
        if len(known):
            clear = min(clear, float((_apart(*[part - (part @ look)[:, None] * look for part in sides]) / known).min()))
        return clear

    def best_of(views):
        best = None
        for candidate in views:
            clear = separation(candidate)
            if best is None or clear > best[1] + 1e-9:
                best = candidate, clear
        return best
    best = best_of(PICK_VIEWS)
    if best[1] < LEAST_CLEAR:
        other = best_of(more_views())
        if other[1] > best[1] + 1e-9:
            return other
    return best
