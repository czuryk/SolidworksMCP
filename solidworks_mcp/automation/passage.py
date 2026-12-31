"""A way for a wire through an assembly; COM-free.

The space between the parts is cut into cells, every cell knows how far it is from the nearest surface, and the way
from start to end that stays farthest from the surfaces at its narrowest place is taken; that place is then measured
exactly on the triangles. A route found on the cells alone is off by half a cell, a whole wire at 2 mm.

The points of the way are moved to the middle of their gaps square to the way only, and the lines between them are
measured too. Free to move along it they left the narrow place, and the check let a wire of 2.4 mm through a hole of
2 mm in a thin plate (29.12.2026).
"""

from __future__ import annotations

import math

import numpy as np

from .motion_rules import MotionError

MAX_CELLS = 8_000_000
CELLS_PER_DIAMETER = 5.
MARGIN_MM = 25.
MAX_ROUTE_POINTS = 200       # in the answer; model.tube takes 64 of them in one piece
NARROWEST = 12
SLACK_MM = .01
WAYS = 4                     # ways tried when the first one is too narrow


def _surface_cells(triangles, low, step, shape):
    """True for every cell of the grid a triangle passes through."""
    taken = np.zeros(shape, bool)
    high = low + step * np.asarray(shape)
    near = triangles[(triangles.max(axis=1) >= low - step).all(axis=1) & (triangles.min(axis=1) <= high + step).all(axis=1)]
    if not len(near):
        return taken
    edges = np.stack([np.linalg.norm(near[:, (k + 1) % 3] - near[:, k], axis=1) for k in range(3)], axis=1)
    counts = np.maximum(1, np.ceil(edges.max(axis=1) / (.9 * step)).astype(int))
    for count in np.unique(counts):
        chosen = near[counts == count]
        grid = np.array([(i / count, j / count) for i in range(count + 1) for j in range(count + 1 - i)])
        for start in range(0, len(chosen), max(1, 2_000_000 // len(grid))):
            tri = chosen[start:start + max(1, 2_000_000 // len(grid))]
            points = (tri[:, None, 0] + grid[None, :, :1] * (tri[:, 1] - tri[:, 0])[:, None] +
                      grid[None, :, 1:] * (tri[:, 2] - tri[:, 0])[:, None]).reshape(-1, 3)
            cells = np.floor((points - low) / step).astype(np.int64)
            cells = cells[((cells >= 0) & (cells < shape)).all(axis=1)]
            taken[cells[:, 0], cells[:, 1], cells[:, 2]] = True
    return taken


def _walk(free, start, end):
    """The cells of a shortest way through free cells (26 neighbours), or None."""
    # A rim of taken cells: the neighbours of a cell are then fixed steps along the flat array.
    padded = np.pad(free, 1)
    shape = padded.shape
    strides = np.array([shape[1] * shape[2], shape[2], 1], np.int64)
    flat = padded.ravel()
    first, last = (int(np.dot(np.asarray(cell) + 1, strides)) for cell in (start, end))
    if not flat[first] or not flat[last]:
        return None
    moves = np.array([(x, y, z) for x in (-1, 0, 1) for y in (-1, 0, 1) for z in (-1, 0, 1) if (x, y, z) != (0, 0, 0)],
                     np.int64) @ strides
    wave = np.full(flat.size, -1, np.int32)
    wave[first] = 0
    front, count = np.array([first], np.int64), 0
    while len(front) and wave[last] < 0:
        count += 1
        reached = []
        for move in moves:                      # written at once: a cell already reached is not taken twice
            near = front + move
            near = near[flat[near] & (wave[near] < 0)]
            wave[near] = count
            reached.append(near)
        front = np.concatenate(reached)
    if wave[last] < 0:
        return None
    way = [last]
    while way[-1] != first:
        near = way[-1] + moves
        way.append(int(near[np.argmax(wave[near] == wave[way[-1]] - 1)]))
    way = np.asarray(way[::-1])
    return np.stack([way // strides[0], way // strides[1] % shape[1], way % shape[2]], axis=1) - 1


def side_of(triangles):
    """(turn, closed) of a mesh. turn: 1 its triangles face outwards, -1 inwards, 0 it has no inside (a sheet).

    Over a closed surface the area vectors sum up to nothing and their products with the places to the volume times the
    unit matrix, whatever the shape: no sorting of a million edges is needed to see a hole."""
    tri = np.asarray(triangles, float)
    if not len(tri):
        return 0, False
    tri = tri - tri.reshape(-1, 3).mean(axis=0)
    area = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]) / 2.
    whole, extent = float(np.linalg.norm(area, axis=1).sum()), float(np.ptp(tri.reshape(-1, 3), axis=0).max())
    moment = area.T @ tri.mean(axis=1)
    volume, scale = float(np.trace(moment)) / 3., max(whole * extent, 1e-300)
    closed = bool(np.abs(area.sum(axis=0)).max() <= 1e-5 * whole and
                  np.abs(moment - volume * np.eye(3)).max() <= 1e-5 * scale)
    return (0 if abs(volume) < 1e-3 * scale and not closed else 1 if volume > 0. else -1), closed


class Clearance:
    """How far points are from the surfaces of the components (exact), and whose surface is the nearest. sides {name:
    turn of side_of}: a mesh turned inside out is turned back, one without an inside has only distances above 0."""

    def __init__(self, meshes, sides=None):
        from ..mesh_compare import Surface
        self.names = list(meshes)
        self.owner = np.repeat(np.arange(len(meshes)), [len(tri) for tri in meshes.values()])
        turns = [1 if sides is None else sides[name] for name in self.names]
        self.sheets = np.array([turn == 0 for turn in turns], bool)
        self.surface = Surface(np.concatenate([np.asarray(tri, float)[:, ::-1] if turn < 0 else np.asarray(tri, float)
                                               for turn, tri in zip(turns, meshes.values())]), 2.)

    def __call__(self, points):
        signed, nearest = self.surface.signed_distance(np.asarray(points, float))
        if self.sheets.any():
            signed = np.where(self.sheets[self.owner[nearest]], np.abs(signed), signed)
        return signed, nearest

    def name(self, triangle):
        return self.names[int(self.owner[triangle])]


def _centred(points, ways, steps, free):
    """(points moved square to the way there to where they are farthest from every surface, how far that is). steps: one
    length for all of them, or one of each, for every round."""
    ways = ways / np.maximum(np.linalg.norm(ways, axis=1), 1e-12)[:, None]
    across = np.cross(ways, np.eye(3)[np.abs(ways).argmin(axis=1)])
    across /= np.maximum(np.linalg.norm(across, axis=1), 1e-12)[:, None]
    up, turns, rows = np.cross(ways, across), np.arange(8) * np.pi / 4., np.arange(len(points))
    ring = [(0., 0.), *zip(np.cos(turns), np.sin(turns))]
    offsets = np.stack([x * across + y * up for x, y in ring], axis=1)
    found = None
    for step in steps:
        trial = points[:, None] + offsets * np.broadcast_to(step, len(points))[:, None, None]
        gaps = free(trial.reshape(-1, 3)).reshape(len(points), -1)
        best = gaps.argmax(axis=1)
        points, found = trial[rows, best], gaps[rows, best]
    return points, found


def _widened(points, radius, step, free):
    """The points of a route moved within a cell or two to the middle of the gaps they go through."""
    points = np.array(points, float)
    if len(points) < 3:
        return points
    inner, last = np.arange(1, len(points) - 1), len(points) - 1
    for scale in (.7, .7, .35, .17, .08, .04, .02, .01):
        values = free(points[inner])
        # The narrowest places whatever their width: they answer how thick a wire would go through.
        limit = max(1.5 * radius, float(np.partition(values, min(NARROWEST, len(values)) - 1)[:NARROWEST].max()))
        narrow = inner[values <= limit]
        ways = points[np.minimum(narrow + 3, last)] - points[np.maximum(narrow - 3, 0)]
        points[narrow] = _centred(points[narrow], ways, [step * scale], free)[0]
    return points


def _measured(points, reach):
    """Which points of a way are measured: those farther than reach from its ends, or else its middle."""
    along = np.concatenate([[0.], np.cumsum(np.linalg.norm(np.diff(points, axis=0), axis=1))])
    chosen = (along >= reach) & (along <= along[-1] - reach)
    if not chosen.any():
        chosen[int(np.abs(along - along[-1] / 2.).argmin())] = True
    return chosen


def _narrowest(points, reach, exact, free):
    """(points, how far each is from the surfaces, the narrowest one) of a way. Along a line the distance changes no
    faster than the place: wherever a narrower place can hide between two points, their middle is measured as well, and
    moved to the middle of its gap."""
    values = free(points)
    for _ in range(16):
        inside = _measured(points, reach)
        least, steps = float(values[inside].min()), np.linalg.norm(np.diff(points, axis=0), axis=1)
        unsure = np.flatnonzero(inside[:-1] & inside[1:] & (steps > exact) &
                                (values[:-1] + values[1:] - steps < 2. * (least - exact)))
        if not len(unsure):
            break
        middle, ways = (points[unsure] + points[unsure + 1]) / 2., points[unsure + 1] - points[unsure]
        found = free(middle)
        low = found < least
        if low.any():
            middle[low], found[low] = _centred(middle[low], ways[low], [steps[unsure][low] * share for share in
                                                                        (.5, .25, .12, .06, .03)], free)
        points, values = np.insert(points, unsure + 1, middle, axis=0), np.insert(values, unsure + 1, found)
    inside = np.flatnonzero(_measured(points, reach))
    return points, values, int(inside[values[inside].argmin()])


def _stays_clear(start, end, radius, free):
    """Whether the straight line between two points keeps radius from every surface. Along it the distance changes no
    faster than the place: a stretch is clear when the distances at its ends say so, the others are halved."""
    length = float(np.linalg.norm(end - start))
    if length < 1e-9:
        return True
    along, at = (end - start) / length, np.linspace(0., length, 5)
    values = free(start + at[:, None] * along)
    while float(values.min()) >= radius:
        steps = np.diff(at)
        unsure = np.flatnonzero((values[:-1] + values[1:] - steps < 2. * radius) & (steps > max(.05 * radius, .02)))
        if not len(unsure):
            return True
        middle = (at[unsure] + at[unsure + 1]) / 2.
        found = free(start + middle[:, None] * along)
        at, values = np.insert(at, unsure + 1, middle), np.insert(values, unsure + 1, found)
    return False


def _shortened(points, values, radius, free):
    """The route with as few points as keep it clear of the surfaces. values: how far its points are from them."""
    clear = values >= radius                    # its ends stand on a surface: from there it goes on cell by cell
    kept, here = [0], 0
    while here < len(points) - 1:
        ahead = len(points) - 1 if clear[here] else here + 1
        while ahead > here + 1 and not (clear[ahead] and _stays_clear(points[here], points[ahead], radius, free)):
            ahead -= max(1, (ahead - here) // 8)
        here = max(ahead, here + 1)
        kept.append(here)
    return points[kept]


def find_passage(meshes, start, end, diameter, margin=None, step=None):
    """The widest way of a wire of diameter mm from start to end past meshes {component: triangles in mm}. {passed,
    widest_mm (the wire that just goes through), narrowest {at, free_mm, beside}, length_mm, points, cell_mm,
    ends_not_measured_mm (a wire starts in a hole or a plug: how far from its two ends nothing is measured)}; without
    any way: passed False, widest_mm 0, reached [x, y, z] (as near to the end as it gets)."""
    from scipy import ndimage
    start, end, radius = np.asarray(start, float), np.asarray(end, float), diameter / 2.
    reach = max(MARGIN_MM, .25 * float(np.linalg.norm(end - start))) if margin is None else float(margin)
    low, high = np.minimum(start, end) - reach, np.maximum(start, end) + reach
    cell = max(diameter / CELLS_PER_DIAMETER, float(np.prod(high - low) / MAX_CELLS) ** (1 / 3)) if step is None else step
    shape = tuple(int(v) for v in np.maximum(3, np.ceil((high - low) / cell)))
    if np.prod(shape, dtype=float) > 4 * MAX_CELLS:
        raise MotionError('PATH_TOO_LONG', f'a step of {cell:g} mm makes {np.prod(shape, dtype=float):.2g} cells: take a '
                          'larger one or a smaller margin')
    if cell > radius:
        raise MotionError('PATH_TOO_LONG', f'the way is too long for a wire of {diameter:g} mm (cells of {cell:.2f} mm): '
                          'split it into parts', cell_mm=round(cell, 3))
    clearance = Clearance(meshes) if meshes else None
    cells = [tuple(int(v) for v in np.clip(np.floor((point - low) / cell), 0, np.asarray(shape) - 1))
             for point in (start, end)]
    apart = np.zeros(shape, bool)
    for triangles in meshes.values():
        apart |= _surface_cells(triangles, low, cell, shape)
    room = ndimage.distance_transform_edt(~apart, sampling=cell) if apart.any() else np.full(shape, np.inf)
    # A wire starts at a hole or a plug, on a surface: beside its two ends only the surfaces themselves stop it.
    for point, at in zip((start, end), cells):
        span = int(math.ceil(1.5 * diameter / cell))
        box = tuple(slice(max(0, at[k] - span), min(shape[k], at[k] + span + 1)) for k in range(3))
        centres = np.stack(np.meshgrid(*[low[k] + (np.arange(box[k].start, box[k].stop) + .5) * cell for k in range(3)],
                                       indexing='ij'), axis=-1)
        near = np.linalg.norm(centres - point, axis=-1) <= 1.5 * diameter
        room[box] = np.where(near & ~apart[box], np.maximum(room[box], 10. * diameter), room[box])
        room[at] = 10. * diameter

    def joined(limit):
        labels, _ = ndimage.label(room >= limit, structure=np.ones((3, 3, 3)))
        return labels[cells[0]] and labels[cells[0]] == labels[cells[1]]
    if not joined(1e-9):
        labels, _ = ndimage.label(room >= 1e-9, structure=np.ones((3, 3, 3)))
        ours = np.argwhere(labels == labels[cells[0]])
        nearest = ours[np.argmin(np.linalg.norm(ours - np.asarray(cells[1]), axis=1))]
        return {'passed': False, 'widest_mm': 0., 'reached': [round(float(v), 2) for v in low + (nearest + .5) * cell],
                'cell_mm': round(cell, 3)}
    if clearance is None:
        return {'passed': True, 'widest_mm': None, 'length_mm': round(math.dist(start, end), 3),
                'points': [start.tolist(), end.tolist()], 'cell_mm': round(cell, 3)}
    free, best = lambda places: np.abs(clearance(places)[0]), None
    for _ in range(WAYS):
        least, most = 1e-9, 4. * diameter
        if joined(most):
            least = most
        else:
            for _ in range(9):
                middle = (least + most) / 2.
                least, most = (middle, most) if joined(middle) else (least, middle)
        if best is not None and least < radius - 1.75 * cell:
            break                               # the distances of the cells are true to that: no wider way is left
        way = _walk(room >= least, *cells)
        points = low + (way + .5) * cell if len(way) > 1 else np.stack([start, end])
        points[0], points[-1] = start, end
        points = _widened(points, radius, cell, free)
        points, values, worst = _narrowest(points, 1.5 * diameter, max(.005, .005 * diameter), free)
        if best is None or values[worst] > best[1][best[2]]:
            best = points, values, worst
        if 2. * float(best[1][best[2]]) >= diameter - SLACK_MM:
            break
        # Too narrow: the cells cannot tell two gaps of nearly one size apart, so this one is closed for the next try.
        place, wide = points[worst], float(values[worst]) + 1.5 * cell
        from_low, to_high = (np.clip(np.floor((place + sign * wide - low) / cell).astype(int), 0, np.asarray(shape) - 1)
                             for sign in (-1, 1))
        box = tuple(slice(a, b + 1) for a, b in zip(from_low, to_high))
        centres = np.stack(np.meshgrid(*[low[k] + (np.arange(box[k].start, box[k].stop) + .5) * cell for k in range(3)],
                                       indexing='ij'), axis=-1)
        room[box] = np.where(np.linalg.norm(centres - place, axis=-1) <= wide, 0., room[box])
        if not joined(1e-9):
            break
    points, values, worst = best
    gap = 2. * float(values[worst])
    passed = gap >= diameter - SLACK_MM
    # The way of the wire, or of the widest one that goes through.
    fitting = min(radius, gap / 2.) - SLACK_MM
    route = _shortened(points, values, fitting, free) if fitting > 0. else points
    length = float(np.linalg.norm(np.diff(route, axis=0), axis=1).sum())
    left_out = len(route) - MAX_ROUTE_POINTS
    if left_out > 0:
        # Every second point of a way with more than 32 went out here, and the line between the others through the walls
        # of a labyrinth (29.12.2026).
        route = route[np.linspace(0, len(route) - 1, MAX_ROUTE_POINTS).round().astype(int)]
    return {'passed': passed, 'widest_mm': round(gap, 3),
            'narrowest': {'at': [round(float(v), 3) for v in points[worst]], 'free_mm': round(gap, 3),
                          'beside': clearance.name(clearance(points[worst:worst + 1])[1][0])},
            'length_mm': round(length, 2), 'points': [[round(float(v), 3) for v in point] for point in route],
            **({'points_left_out': left_out} if left_out > 0 else {}), 'cell_mm': round(cell, 3),
            'ends_not_measured_mm': round(min(1.5 * diameter, length / 2.), 2)}
