"""The shape a hose takes between two ports; COM-free.

Short PTFE tubes between fittings took 13 scripts of the report: shape, bend radius, length, clearances. A tube held at
both ends takes the shape of least bending energy its length allows: an elastic rod with clamped ends (its weight and
its twist are left out). Without a length the one that bends the tube most evenly is taken, the least energy times
length: a quarter circle between two ports at right angles.
"""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np

from ..shape_program import ProgramError
from .scene_meshes import file_of, placed_components, scene_meshes

NODES = 96                  # parts of the rod
END_DIAMETERS = 1.5         # beside a port the hose sits in its fitting: no clearance is asked there
LONGER = (1.08, 1.25, 1.5, 2., 3.)      # times the natural length, looking for a gentler bend
STRETCHED = .005            # a rod longer by more than this share did not get from port to port
STRETCH = (10., 100., 1000.)    # weights of an inextensible rod, one stage after the other
MAX_POINTS = 24             # what model.tube takes
SLACK_MM = .01
NEAR_MM = 10.
LISTED = 10


def _unit(value, what):
    vector = np.asarray(value, float)
    size = float(np.linalg.norm(vector)) if vector.shape == (3,) else 0.
    if not size > 1e-9 or not np.isfinite(vector).all():
        raise ProgramError('INVALID_PORT', f'{what} needs direction [x, y, z], not zero')
    return vector / size


class Rod:
    """The nodes of a rod from start (direction d0) to end (direction d1), solved by Levenberg-Marquardt. A node is
    tied to two neighbours on each side only: the normal equations are a band, with one column more when the length is
    looked for too."""

    def __init__(self, start, d0, end, d1, need=0., clearance=None, scale=1.):
        self.start, self.d0, self.end, self.d1 = start, d0, end, d1
        self.need, self.clearance, self.scale = need, clearance, scale
        n = NODES
        second = np.zeros((n + 1, n + 1))
        for i in range(1, n):
            second[i, i - 1:i + 2] = 1., -2., 1.
        half = math.sqrt(.5)                # the two ends count half in the sum over the length
        second[0, 0], second[0, 1] = -2. * half, 2. * half
        second[n, n], second[n, n - 1] = -2. * half, 2. * half
        self.second, self.inner = second, second[:, 1:n]
        square = self.inner.T @ self.inner
        self.bending = [np.repeat(np.diagonal(square, k), 3) for k in range(3)]
        self.last, self.gap = np.zeros((n + 1, 3)), np.full(n + 1, -np.inf)

    def _pressed(self, nodes, step):
        """(nodes that stand inside the clearance, how far, the way out of it). A node measured before is measured again
        only when it may have come close enough since: its distance changes by no more than it has moved."""
        spare = max(1, int(math.ceil(END_DIAMETERS * self.scale / step)))
        chosen = np.arange(spare, NODES + 1 - spare)
        chosen = chosen[(chosen >= 1) & (chosen <= NODES - 1)]
        moved = np.linalg.norm(nodes[chosen] - self.last[chosen], axis=1)
        chosen = chosen[self.gap[chosen] - moved < self.need]
        if not len(chosen):
            return None
        signed, nearest = self.clearance(nodes[chosen])
        self.last[chosen], self.gap[chosen] = nodes[chosen], signed
        inside = np.flatnonzero(signed < self.need)
        if not len(inside):
            return None
        from ..mesh_compare import _closest_on_triangles
        surface, points = self.clearance.surface, nodes[chosen[inside]]
        tri = surface.triangles[nearest[inside]]
        off = points - _closest_on_triangles(points, tri[:, 0], tri[:, 1], tri[:, 2])
        size_off = np.linalg.norm(off, axis=1)
        away = np.where((size_off > 1e-6)[:, None], off / np.maximum(size_off, 1e-12)[:, None] *
                        np.where(signed[inside] < 0., -1., 1.)[:, None], surface.normals[nearest[inside]])
        return chosen[inside], self.need - signed[inside], away

    def _system(self, nodes, size, weight, free):
        """(energy, band, gradient, border, corner, slope): the normal equations at a shape; the last three belong to
        the logarithm of the length and are None, 0, 0 when it is given."""
        n, step = NODES, size / NODES
        ends = np.zeros((n + 1, 3))
        ends[0], ends[n] = -math.sqrt(2.) * step * self.d0, math.sqrt(2.) * step * self.d1
        factor = n ** 1.5 / size
        bent = factor * (self.second @ nodes + ends)
        across = np.diff(nodes, axis=0)
        lengths = np.linalg.norm(across, axis=1)
        ways = across / np.maximum(lengths, 1e-12)[:, None]
        stretched, pull = weight * (lengths / step - 1.), weight / step
        energy = float((bent * bent).sum() + stretched @ stretched)

        def turned(values, along):
            """The part of the gradient of values at the bends and along the parts, node by node."""
            forces = pull * along[:, None] * ways
            return factor * (self.inner.T @ values) + forces[:-1] - forces[1:]
        gradient = turned(bent, stretched)
        each = pull ** 2 * ways[:, :, None] * ways[:, None, :]
        own, next_one = each[:-1] + each[1:], -each[1:-1]
        found = self._pressed(nodes, step) if self.clearance is not None else None
        if found is not None:
            rows, deep, away = found
            push = weight / self.scale
            energy += float(((push * deep) ** 2).sum())
            gradient[rows - 1] -= push ** 2 * deep[:, None] * away
            own[rows - 1] += push ** 2 * away[:, :, None] * away[:, None, :]
        band = np.zeros((7, 3 * (n - 1)))               # band[i - j, j] is the row i, column j of the matrix
        for k in range(3):
            band[3 * k, :3 * (n - 1 - k)] = factor ** 2 * self.bending[k]
        for a in range(3):
            for b in range(3):
                if a >= b:
                    band[a - b, b::3] += own[:, a, b]
                band[3 + a - b, b:3 * (n - 2):3] += next_one[:, a, b]
        if not free:
            return energy, band, gradient.ravel(), None, 0., 0.
        longer, thinner = factor * ends - bent, -weight * lengths / step
        return (energy, band, gradient.ravel(), turned(longer, thinner).ravel(),
                float((longer * longer).sum() + thinner @ thinner),
                float((longer * bent).sum() + thinner @ stretched))

    @staticmethod
    def _step(system, damping):
        """(change of the inner nodes, change of the logarithm of the length)."""
        from scipy.linalg import solveh_banded
        _, band, gradient, border, corner, slope = system
        band = band.copy()
        band[0] += damping * (band[0] + 1e-9)
        if border is None:
            return -solveh_banded(band, gradient, overwrite_ab=True, lower=True, check_finite=False).reshape(-1, 3), 0.
        solved = solveh_banded(band, np.stack([gradient, border], axis=1), overwrite_ab=True, lower=True,
                               check_finite=False)
        corner += damping * (corner + 1e-9)
        longer = -(slope - border @ solved[:, 0]) / (corner - border @ solved[:, 1])
        return -(solved[:, 0] + longer * solved[:, 1]).reshape(-1, 3), float(longer)

    def solve(self, nodes, size, free=False, stages=STRETCH):
        """(nodes, length) of the rod that starts from nodes; free: the length is looked for too."""
        nodes, size = np.array(nodes, float), float(size)
        for weight in stages:
            damping = 1e-3
            settled = 1e-6 if weight == STRETCH[-1] else 1e-3
            system = self._system(nodes, size, weight, free)
            energies = [system[0]]
            for _ in range(120):
                accepted = False
                while damping < 1e9:
                    try:
                        change, longer = self._step(system, damping)
                    except np.linalg.LinAlgError:
                        damping *= 10.
                        continue
                    trial = nodes.copy()
                    trial[1:-1] += change
                    length = size * math.exp(min(.3, max(-.3, longer)))
                    found = self._system(trial, length, weight, free)
                    if found[0] < energies[-1]:
                        accepted = True
                        break
                    damping *= 4.
                if not accepted:
                    break
                nodes, size, system = trial, length, found
                energies.append(found[0])
                damping = max(damping / 5., 1e-9)
                if energies[-2] - energies[-1] <= 1e-10 * max(energies[-2], 1e-6):
                    break
                # A rod that slides along an obstacle comes to rest slowly: what ten steps gain decides.
                if len(energies) > 10 and energies[-11] - energies[-1] <= settled * energies[-1]:
                    break
        return nodes, size


def _hermite(start, d0, end, d1, pull):
    t = np.linspace(0., 1., NODES + 1)[:, None]
    return (start * (2 * t ** 3 - 3 * t ** 2 + 1) + end * (3 * t ** 2 - 2 * t ** 3) +
            pull * d0 * (t ** 3 - 2 * t ** 2 + t) + pull * d1 * (t ** 3 - t ** 2))


def _even(points):
    """points of a line spread evenly along it, NODES + 1 of them."""
    points = np.asarray(points, float)
    along = np.concatenate([[0.], np.cumsum(np.linalg.norm(np.diff(points, axis=0), axis=1))])
    at = np.linspace(0., along[-1], NODES + 1)
    return np.stack([np.interp(at, along, points[:, k]) for k in range(3)], axis=1)


def _size(points):
    return float(np.linalg.norm(np.diff(points, axis=0), axis=1).sum())


def _starts(start, d0, end, d1, length=None):
    """Smooth lines between the ports to start from; with a length, about that long. A longer one is bent aside to
    either side, in the plane of the ports and across it: a rod pressed together has a shape on each side, and only one
    of them bends the least."""
    apart = max(float(np.linalg.norm(end - start)), 1e-6)
    if length is None:
        return [_even(_hermite(start, d0, end, d1, 1.3 * apart))]
    apart = max(apart, .1 * length)

    def reached(shape, high=.25):
        """shape(amount) with the amount that makes it as long as asked, or None."""
        while _size(shape(high)) < length:
            high *= 2.
            if high > 1e3:
                return None
        low = 0.
        for _ in range(30):
            middle = (low + high) / 2.
            low, high = (middle, high) if _size(shape(middle)) < length else (low, middle)
        return _even(shape(high))
    chord = (end - start) / np.linalg.norm(end - start) if np.linalg.norm(end - start) > 1e-6 else d0
    across = np.cross(chord, d0)
    if np.linalg.norm(across) < 1e-3:
        across = np.cross(chord, d1)
    if np.linalg.norm(across) < 1e-3:
        across = np.cross(chord, np.eye(3)[int(np.argmin(np.abs(chord)))])
    across /= np.linalg.norm(across)
    aside = np.cross(across, chord)
    plain = _hermite(start, d0, end, d1, min(1.3 * apart, length))
    bump = (.5 - .5 * np.cos(np.linspace(0., 2. * math.pi, NODES + 1)))[:, None]
    ways = [lambda amount: _hermite(start, d0, end, d1, amount * apart)]
    if _size(plain) < length:
        ways += [lambda amount, way=way: plain + amount * apart * bump * way for way in (aside, -aside, across)]
    return [nodes for nodes in (reached(way) for way in ways) if nodes is not None]


def bending_energy(nodes, d0, d1):
    """Bending energy times length: pi^2 / 4 for a quarter circle of any size."""
    curved = 1. / np.maximum(bends(nodes, d0, d1), 1e-9) ** 2
    curved[0], curved[-1] = curved[0] / 2., curved[-1] / 2.
    size = _size(nodes)
    return float(curved.sum() * size / NODES * size)


def bends(nodes, d0, d1):
    """(bend radius at every node, inf where straight)."""
    across = np.diff(nodes, axis=0)
    lengths = np.linalg.norm(across, axis=1)
    ways = np.concatenate([[d0], across / np.maximum(lengths, 1e-12)[:, None], [d1]])
    turn = 2. * np.arcsin(np.clip(np.linalg.norm(np.diff(ways, axis=0), axis=1) / 2., 0., 1.))
    turn[0], turn[-1] = 2. * turn[0], 2. * turn[-1]             # half a part of the rod on this side only
    step = lengths.mean()
    return np.where(turn > 1e-7, step / (2. * np.sin(np.maximum(turn, 1e-7) / 2.)), np.inf)


def _curve(nodes, d0, d1):
    """The rod as a function of its length: C2, with the directions of the ports at its ends."""
    from scipy.interpolate import CubicSpline
    along = np.concatenate([[0.], np.cumsum(np.linalg.norm(np.diff(nodes, axis=0), axis=1))])
    return CubicSpline(along, nodes, bc_type=((1, d0), (1, d1))), float(along[-1])


def tube_points(curve, size, grip, d0, d1, diameter):
    """(points for model.tube, how far its path is from the rod): as few as keep it within 0.4 % of the diameter."""
    from scipy.spatial import cKDTree
    total = size + 2. * grip

    def at(place):
        place = np.asarray(place, float) - grip
        found = curve(np.clip(place, 0., size))
        found = found + np.minimum(place, 0.)[:, None] * d0 + np.maximum(place - size, 0.)[:, None] * d1
        return found
    tree = cKDTree(at(np.linspace(0., total, 4001)))
    limit, best = max(.02, .004 * diameter), None
    for count in (2, *range(3, MAX_POINTS + 1)):
        points = at(np.linspace(0., total, count))
        ways = np.gradient(points, axis=0)
        t = np.linspace(0., 1., 13)[:, None, None]
        path = (points[:-1] * (2 * t ** 3 - 3 * t ** 2 + 1) + points[1:] * (3 * t ** 2 - 2 * t ** 3) +
                ways[:-1] * (t ** 3 - 2 * t ** 2 + t) + ways[1:] * (t ** 3 - t ** 2)).reshape(-1, 3)
        off = max(0., float(tree.query(path)[0].max()) - total / 8000.)
        if best is None or off < best[1]:
            best = points, off
        if off <= limit:
            break
    return best


def _obstacle_gaps(samples, meshes, radius, near):
    """[{obstacle, gap_mm, at}] of the nearest obstacles, and how many are farther than near mm. An open mesh has no
    inside: the hose is off it by its distance on either side, and a hose through it is at 0."""
    from .passage import Clearance, side_of
    from .motion_rules import MotionError
    order, farther = [], 0
    for name, triangles in meshes.items():
        points = np.asarray(triangles, float).reshape(-1, 3)
        low, high = points.min(axis=0), points.max(axis=0)
        apart = np.linalg.norm(np.maximum(0., np.maximum(low - samples, samples - high)), axis=1).min() - radius
        order.append((float(apart), name))
    found = []
    for apart, name in sorted(order):
        if apart > near or (len(found) >= LISTED and apart > sorted(item['gap_mm'] for item in found)[LISTED - 1]):
            farther += 1
            continue
        try:
            turn, closed = side_of(meshes[name])
            signed, _ = Clearance({name: meshes[name]}, {name: turn if closed else 0})(samples)
        except MotionError:
            continue
        worst = int(np.argmin(signed))
        found.append({'obstacle': name, 'gap_mm': round(float(signed[worst]) - radius, 3),
                      'at': [round(float(v), 3) for v in samples[worst]]})
    found.sort(key=lambda item: item['gap_mm'])
    return found[:LISTED], farther + max(0, len(found) - LISTED)


def lay_hose(start, d0, end, d1, diameter, min_bend_radius=None, length=None, meshes=None, clearance=0., grip=0.):
    """The answer of route_hose for ports (point, direction the hose runs there) and meshes {name: triangles in mm}."""
    from .passage import Clearance, find_passage, side_of
    from .motion_rules import MotionError
    start, end = np.asarray(start, float), np.asarray(end, float)
    apart, radius, meshes = float(np.linalg.norm(end - start)), diameter / 2., meshes or {}
    if apart < 1e-6 and length is None:
        raise ProgramError('INVALID_PORT', 'start and end are one point: give length')
    if length is not None and length < apart - 1e-6:
        raise ProgramError('HOSE_TOO_SHORT', f'the ports are {apart:.2f} mm apart: a hose of {length:g} mm does not reach',
                           shortest_mm=round(apart, 3))
    need = radius + clearance
    near, sides = {}, {}
    if meshes:
        reach = max(.75 * max(apart, length or 0.), 4. * need)
        low, high = np.minimum(start, end) - reach, np.maximum(start, end) + reach
        for name, triangles in meshes.items():
            tri = np.asarray(triangles, float)
            tri = tri[(tri.max(axis=1) >= low).all(axis=1) & (tri.min(axis=1) <= high).all(axis=1)]
            if len(tri):
                near[name], sides[name] = tri, side_of(triangles)[0]
    rod = Rod(start, d0, end, d1, need, Clearance(near, sides) if near else None, diameter)

    def tightest(nodes):
        return float(bends(nodes, d0, d1).min())

    def pressed(nodes):
        """How far the rod stands inside the clearance it needs, mm."""
        if rod.clearance is None:
            return 0.
        spare = max(1, int(math.ceil(END_DIAMETERS * diameter / (_size(nodes) / NODES))))
        inner = nodes[spare:NODES + 1 - spare]
        return max(0., need - float(rod.clearance(inner)[0].min())) if len(inner) else 0.

    def rank(found, slack=SLACK_MM):
        """The better shape first: whole, clear of the obstacles, then the one that bends the least."""
        nodes, size = found
        short, close = abs(_size(nodes) / size - 1.) > STRETCHED, pressed(nodes)
        return short, close > slack, round(close, 2) if close > slack else 0., bending_energy(nodes, d0, d1)

    def rough(found):
        """rank of a shape before the last stage, which still gives way a little."""
        return rank(found, SLACK_MM + .03 * diameter)

    def shape(size, more=(), starts=True):
        """(nodes, length) of the best shape of that length (None: of the length that bends most evenly). The last stage
        is for the shapes that can still be the best; starts that come to one shape are one."""
        found, free = [], size is None
        for guess in [*(_starts(start, d0, end, d1, size) if starts else ()), *more]:
            trial = guess, _size(guess) if free else size
            for stage in range(len(STRETCH) - 1):
                trial = rod.solve(*trial, free, STRETCH[stage:stage + 1])
                if any(np.abs(trial[0] - other[0]).max() < .02 * diameter for other in found):
                    break
            else:
                found.append(trial)
        best, reached = None, None
        for trial in sorted(found, key=rough):
            if best is not None and (rough(trial)[:2] != (False, False) or (
                    reached[:2] == (False, False) and rough(trial)[3] > 1.05 * reached[3])):
                break
            trial = rod.solve(*trial, free, STRETCH[-1:])
            if best is None or rank(trial) < reached:
                best, reached = trial, rank(trial)
        return best
    nodes, size = shape(length)
    if rank((nodes, size))[:2] != (False, False) and near:
        # The smooth line ran into an obstacle and is held on the wrong side of it: start from the widest way past it.
        try:
            way = find_passage(near, start, end, 2. * need)
        except MotionError:
            way = {}
        if len(way.get('points') or ()) >= 2:
            nodes, size = min((nodes, size), shape(length, [_even(way['points'])], starts=False), key=rank)
    lengthened, gentlest = False, None
    if length is None and min_bend_radius and tightest(nodes) < min_bend_radius * (1. - 1e-4):
        # A longer hose may bend less: the shortest one that keeps the radius.
        natural, low, fits = size, size, None
        best = (tightest(nodes), nodes, size)
        for share in LONGER:
            found, trial = shape(share * natural, [nodes])
            if rank((found, trial))[:2] != (False, False):
                low = trial
                continue
            if tightest(found) > best[0]:
                best = (tightest(found), found, trial)
            if tightest(found) >= min_bend_radius:
                fits = (found, trial)
                break
            low = trial
        if fits is not None:
            for _ in range(7):
                middle = (low + fits[1]) / 2.
                found, _ = rod.solve(fits[0], middle, stages=STRETCH[1:])
                if tightest(found) >= min_bend_radius and pressed(found) <= SLACK_MM:
                    fits = (found, middle)
                else:
                    low = middle
            best = (tightest(fits[0]), *fits)
            _, nodes, size = best
            lengthened = size > natural * (1. + 1e-6)
        elif best[2] > natural * (1. + 1e-6):
            gentlest = {'length_mm': round(best[2] + 2. * grip, 2), 'min_bend_radius_mm': round(best[0], 3)}
    if near and abs(_size(nodes) / size - 1.) > STRETCHED:
        # No way past the obstacles: the hose as it would lie without them, and what it runs into.
        rod.clearance = None
        nodes, size = shape(length)
    if abs(_size(nodes) / size - 1.) > STRETCHED:
        raise ProgramError('HOSE_TOO_SHORT', f'a hose of {size:.2f} mm does not get from port to port in these directions',
                           shortest_mm=round(_size(nodes), 2))
    radii = bends(nodes, d0, d1)
    curve, exact = _curve(nodes, d0, d1)
    worst = int(np.argmin(radii))
    straight = bool(not math.isfinite(radii[worst]) or radii[worst] > 1e5)
    samples = curve(np.linspace(0., exact, 801))
    along = np.linspace(0., exact, 801)
    free = samples[(along >= END_DIAMETERS * diameter) & (along <= exact - END_DIAMETERS * diameter)]
    gaps, farther = _obstacle_gaps(free if len(free) else samples[400:401], meshes, radius, max(NEAR_MM, clearance)) \
        if meshes else ([], 0)
    points, off = tube_points(curve, exact, grip, d0, d1, diameter)
    from ..shape_checks import bend_radii
    drawn = min(bend_radii(points.tolist()), default=math.inf)
    bends_well = min_bend_radius is None or straight or radii[worst] >= min_bend_radius * (1. - 1e-3)
    clear = not gaps or gaps[0]['gap_mm'] >= clearance - SLACK_MM
    return {'passed': bool(bends_well and clear),
            **({} if bends_well and clear else {'reason': 'TOUCHES' if not clear and gaps[0]['gap_mm'] < -SLACK_MM else
                                                'TOO_CLOSE' if not clear else 'BENDS_TOO_TIGHT'}),
            'length_mm': round(exact + 2. * grip, 3), 'straight': straight,
            'min_bend_radius_mm': None if straight else round(float(radii[worst]), 3),
            **({} if straight else {'tightest': {'at': [round(float(v), 3) for v in nodes[worst]],
                                                 'along_mm': round(grip + worst * exact / NODES, 2)}}),
            **({'lengthened': True} if lengthened else {}), **({'gentlest': gentlest} if gentlest else {}),
            'clearances': gaps, **({'farther': farther} if farther else {}),
            'points': [[round(float(v), 4) for v in point] for point in points],
            'tube': {'radius': round(radius, 4), 'off_mm': round(off, 3),
                     **({'min_bend_radius_mm': round(drawn, 3)} if math.isfinite(drawn) and not straight else {})}}


# ---------------------------------------------------------------------------------------------
# Ports of a call
# ---------------------------------------------------------------------------------------------

def port_of(given, what, leaving):
    """(point, direction the hose runs at this end) of start or end."""
    from .assembly_program import component_draft
    from .motion_rules import affine
    if not isinstance(given, dict):
        raise ProgramError('INVALID_PORT', f'{what} is {{point, direction}} or {{document_path, port}}')
    if given.get('port') is None:
        point = given.get('point')
        if not isinstance(point, (list, tuple)) or len(point) != 3:
            raise ProgramError('INVALID_PORT', f'{what} needs point [x, y, z] and direction, or document_path and port')
        return np.asarray(point, float), _unit(given.get('direction') or (0, 0, 0), what)
    file = file_of(given.get('document_path'), f'{what}.document_path')
    path, turn = str(file), None
    if given.get('component'):
        found = {name.casefold(): (inner, array) for name, inner, array in placed_components(file)}
        wanted = str(given['component']).casefold()
        if wanted not in found:
            raise ProgramError('UNKNOWN_COMPONENT', f"{what}: {file.name} has no component {given['component']}",
                               components=sorted(found)[:64])
        path, turn = found[wanted][0], affine(found[wanted][1])
    drafted = component_draft(path)
    ports = {name.casefold(): (name, frame) for (kind, name), frame in ((drafted or {}).get('entities') or {}).items()
             if kind == 'port'}
    name = str(given['port'])
    if name.casefold() not in ports:
        raise ProgramError('PORT_NOT_FOUND', f'{what}: {Path(path).name} has no port {name}',
                           ports=sorted(item[0] for item in ports.values())[:64])
    frame = ports[name.casefold()][1]
    point, out = np.asarray(frame['origin'], float), np.asarray(frame['z_axis'], float)
    if turn is not None:
        turn = np.asarray(turn, float)
        point, out = turn[:, :3] @ point + turn[:, 3], turn[:, :3] @ out
    # The axis of a port leads out of its part: the hose leaves along it at the start and comes against it at the end.
    way = 1. if leaving else -1.
    return point, out / np.linalg.norm(out) * (-way if given.get('reverse') else way)


def route_hose(start, end, diameter, min_bend_radius=None, length=None, obstacles=None, clearance=0., grip=0.):
    """The tool: (data, message)."""
    numbers = {'diameter': diameter, 'min_bend_radius': min_bend_radius, 'length': length}
    for name, value in numbers.items():
        if value is not None and not (isinstance(value, (int, float)) and math.isfinite(value) and value > 0):
            raise ProgramError('INVALID_NUMBER', f'{name} is a length above 0 in mm', argument=name)
    if clearance < 0 or grip < 0:
        raise ProgramError('INVALID_NUMBER', 'clearance and grip are 0 mm or more')
    if length is not None:
        length = length - 2. * grip
        if length <= 0:
            raise ProgramError('HOSE_TOO_SHORT', f'{2. * grip:g} mm of the hose sit in the fittings: length must be more')
    first, d0 = port_of(start, 'start', True)
    last, d1 = port_of(end, 'end', False)
    meshes, missing = scene_meshes(obstacles, 'obstacles')
    found = lay_hose(first, d0, last, d1, diameter, min_bend_radius, length, meshes, clearance, grip)
    data = {**found, 'start': {'point': [round(float(v), 4) for v in first], 'direction': [round(float(v), 6) for v in d0]},
            'end': {'point': [round(float(v), 4) for v in last], 'direction': [round(float(v), 6) for v in d1]},
            **({'not_measured': missing} if missing else {}),
            'method': 'an elastic rod held at both ends; its weight and twist are left out'}
    bend = 'straight' if found['straight'] else f"tightest bend R {found['min_bend_radius_mm']:g} mm"
    gap = f", nearest {found['clearances'][0]['obstacle']} {found['clearances'][0]['gap_mm']:g} mm" \
        if found['clearances'] else ''
    return data, (f"{'The hose fits' if found['passed'] else 'The hose does not fit (' + found['reason'] + ')'}: "
                  f"{found['length_mm']:g} mm long, {bend}{gap}")
