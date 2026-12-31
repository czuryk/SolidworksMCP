"""Positions of a mechanism, a way in and room for a tool, measured without moving the assembly. No SolidWorks here.

asm.check.motion turns or slides one joint. A tower that folds on two joints, a hatch that is lifted and then turned, a
hook that goes in tilted and is turned home, and a lid pushed into its box had to be checked by scripts. Here

- Mechanism: the joints of a program with their axes where the program places the components, and how every component
  stands when the joints take some values (deltas). A joint whose axis stands on a component another joint moves rides on
  that joint; of two joints that move the same components the later one rides on the earlier one.
- joint_path, placement_path, insertion_path: the positions between the given poses, close enough to each other.
- sweep_solids: the motion rules (motion_rules.sweep) over such positions, on closed solids (manifold3d): the drafts of
  the part programs in analyze, the tessellated bodies in create and edit.
- tool_access: the cylinder of a screwdriver over a screw against everything else, and how much thread bites.
"""

from __future__ import annotations

import math

from .assembly_transforms import (PlacementError, apply, matrix16, multiply, placement, rotation, transpose, vector)
from .motion_rules import MAX_POSITIONS, MotionError, affine, compose, motion_array, sweep, unit

DEFAULT_STEP = 2.               # mm or degrees between two measured positions
THIN_MM = .02                   # an overlap thinner than this is two surfaces that touch (the chords of a mesh)
STATIONS = 60                   # along a screw, to find its shank and what bites into it
RING_POINTS = 24
BITE_SHARE = .25
AWAY = .01                      # mm or degrees: a joint this far from its start pose is said to stand elsewhere
ARM_MM = 100.                   # what a turn weighs against a shift when the joints of a standing mechanism are found


def joint_array(joint, value):
    """ArrayData of one joint at value: degrees of a turn or a screw, mm of a slide."""
    return motion_array(joint['kind'], joint['point'], joint['direction'], value, joint.get('lead') or 0.)


class Mechanism:
    """The joints of a program that move together."""

    def __init__(self, joints, line_of):
        """joints: the records of the program; line_of(joint) -> (point mm, direction) where the program places it."""
        self.joints, self.moving = {}, {}
        carriers = {}
        for joint in joints:
            point, direction = line_of(joint)
            self.joints[joint['name']] = {**joint, 'point': [float(v) for v in point], 'direction': unit(direction)}
            self.moving[joint['name']] = set(joint['moving'])
            carriers[joint['name']] = (joint.get('entity') or {}).get('component')
        names = list(self.joints)
        rides = {name: {other for other in names if other != name and carriers[name] in self.moving[other]}
                 for name in names}
        for index, name in enumerate(names):
            for other in names[:index]:
                same = self.moving[name] == self.moving[other]
                if same and name not in rides[other]:
                    rides[name].add(other)
            for other in names:
                if other != name and self.moving[name] < self.moving[other] and name not in rides[other]:
                    rides[name].add(other)
        for _ in names:                             # what a joint carries includes what stands on it
            for name in names:
                rides[name] |= {far for near in rides[name] for far in rides[near]}
        looped = sorted(name for name in names if name in rides[name])
        if looped:
            raise MotionError('INVALID_JOINT', 'joints ride on each other: ' + ', '.join(looped), joints=looped)
        for name in names:
            for other in rides[name]:
                self.moving[other] |= self.moving[name]
        self.order = sorted(names, key=lambda name: (len(rides[name]), names.index(name)))

    def deltas(self, values):
        """{component: ArrayData} of how each moving component stands away from its place in the program."""
        found = {}
        for name in self.order:                     # from the base to the tip (product of exponentials)
            value = float(values.get(name) or 0.)
            own = joint_array(self.joints[name], value) if value else None
            for component in self.moving[name]:
                before = found.setdefault(component, matrix16())
                if own is not None:
                    found[component] = compose(before, own)
        return found

    def group(self, component):
        """What moves a component: components of one group never move against each other."""
        return frozenset(name for name, moving in self.moving.items() if component in moving)

    def _put_back(self, lines, values):
        """The axes read where the mechanism stands (lines), as they are in its start pose: an axis on a component that
        the joints under it have moved goes back with that component."""
        for name in self.order:
            joint = self.joints[name]
            joint['point'], joint['direction'] = lines[name]
            moved = self.deltas({key: value for key, value in values.items() if key != name}).get(
                (joint.get('entity') or {}).get('component'))
            if moved is not None:
                back = inverse(moved)
                joint['point'] = apply(back, joint['point'])
                joint['direction'] = [sum(back[k * 3 + i] * joint['direction'][k] for k in range(3)) for i in range(3)]

    def settle(self, start, now):
        """{joint: value} of how a built mechanism stands: the values that take its components from their places in the
        program (start) nearest to where they are (now), ArrayData by component. The axes, read where they stand, are put
        back to the start pose."""
        import numpy as np
        lines = {name: (joint['point'], joint['direction']) for name, joint in self.joints.items()}
        known = [name for name in sorted({c for moving in self.moving.values() for c in moving})
                 if name in start and name in now]

        def off(values):
            found = dict(zip(self.order, values))
            self._put_back(lines, found)
            deltas, rows = self.deltas(found), []
            for name in known:
                got = compose(deltas[name], start[name])
                rows += [ARM_MM * (a - b) for a, b in zip(got[:9], now[name][:9])]
                rows += [1000. * (a - b) for a, b in zip(got[9:12], now[name][9:12])]
            return np.asarray(rows or [0.])
        best = [0.] * len(self.order)
        least = float(np.abs(off(best)).max())
        if least > AWAY:
            from itertools import product
            from scipy.optimize import least_squares
            turns = [(0., 90., -90., 180.) if self.joints[name]['kind'] != 'slide' else (0.,) for name in self.order]
            for first in list(product(*turns))[:64]:
                found = least_squares(off, first, x_scale=[10.] * len(first), max_nfev=60)
                worst = float(np.abs(found.fun).max())
                if worst < least - 1e-9:
                    least, best = worst, [float(v) for v in found.x]
                if least <= AWAY:
                    break
            best = [(value + 180.) % 360. - 180. if self.joints[name]['kind'] == 'turn' else value
                    for name, value in zip(self.order, best)]
        off(best)
        return dict(zip(self.order, best))


def filled_poses(poses, names):
    """Every pose with a value for every joint: a joint a pose does not name keeps the value it had (0 at the start)."""
    values, filled = {name: 0. for name in names}, []
    for pose in poses:
        unknown = sorted(set(pose) - set(names))
        if unknown:
            raise MotionError('UNKNOWN_JOINT', 'a pose names no joint of the program: ' + ', '.join(unknown),
                              joints=sorted(names))
        values = {**values, **{name: float(value) for name, value in pose.items()}}
        filled.append(dict(values))
    return filled


def _spread(counts, step):
    """The float positions of a path whose leg i takes counts[i] equal parts: 2.5 is half way from pose 2 to pose 3."""
    positions = [0.]
    for leg, count in enumerate(counts):
        positions += [leg + part / count for part in range(1, count + 1)]
    if len(positions) > MAX_POSITIONS:
        raise MotionError('PATH_TOO_LONG', f'the path needs {len(positions)} positions, at most {MAX_POSITIONS}: take a '
                          f'larger step than {step:g} or split the path', positions=len(positions))
    return positions


def joint_path(mechanism, poses, step=DEFAULT_STEP):
    """(positions, deltas at a position, facts at a position) of a list of poses {joint: value}."""
    filled = filled_poses(poses, list(mechanism.joints))
    counts = [max(1, max([math.ceil(abs(after[name] - before[name]) / step - 1e-9) for name in after] or [1]))
              for before, after in zip(filled, filled[1:])]

    def values_at(position):
        leg = min(int(position), len(filled) - 2) if len(filled) > 1 else 0
        if len(filled) == 1:
            return filled[0]
        share = position - leg
        return {name: filled[leg][name] + share * (filled[leg + 1][name] - filled[leg][name]) for name in filled[leg]}
    return (_spread(counts, step), lambda position: mechanism.deltas(values_at(position)),
            lambda position: {'pose': {name: round(value, 4) for name, value in values_at(position).items()}})


def between(first, second):
    """(unit axis, degrees) of the turn that takes the rotation first to second (column convention)."""
    turn = multiply(second, transpose(first))
    cosine = max(-1., min(1., (turn[0][0] + turn[1][1] + turn[2][2] - 1.) / 2.))
    angle = math.degrees(math.acos(cosine))
    if angle < 1e-9:
        return [0., 0., 1.], 0.
    if angle > 180. - 1e-6:
        # The axis of a half turn: the largest column of (R + I) / 2.
        squares = [[(turn[i][j] + (1. if i == j else 0.)) / 2. for j in range(3)] for i in range(3)]
        column = max(range(3), key=lambda j: squares[j][j])
        return unit([squares[i][column] for i in range(3)]), 180.
    return unit([turn[2][1] - turn[1][2], turn[0][2] - turn[2][0], turn[1][0] - turn[0][1]]), angle


def inverse(array):
    """ArrayData of the way back."""
    a = [float(v) for v in array]
    rows = [a[0:3], a[3:6], a[6:9]]                 # the images of the part axes: the columns of M
    turned = transpose(rows)
    offset = [-sum(rows[i][k] * a[9 + k] for k in range(3)) for i in range(3)]
    return [v for row in turned for v in row] + offset + [1., 0., 0., 0.]


def chained(standing):
    """Deltas from the start pose as deltas from where the components stand (standing: what took them there)."""
    away = {name: inverse(delta) for name, delta in standing.items()}
    return lambda deltas: {name: compose(delta, away[name]) if name in away else delta
                           for name, delta in deltas.items()}


def placement_path(moving, start, poses, step=DEFAULT_STEP):
    """(positions, deltas, facts) of a component taken through placements [{at, rotate}] in assembly mm. A pose without
    at or without rotate keeps that of the program (start, ArrayData); every component of moving goes with it."""
    from .motion_rules import turn_matrix
    own = placement(start)
    places = []
    for index, pose in enumerate(poses):
        if not isinstance(pose, dict) or set(pose) - {'at', 'rotate'}:
            raise MotionError('INVALID_CHECK', f"path: pose {index} of a component is {{'at': [x, y, z], 'rotate': "
                                               '[(axis, degrees), ...]}')
        try:
            at = vector(pose.get('at', own['at']))
            turned = rotation(pose['rotate']) if pose.get('rotate') is not None else rotation(
                {'axes': [list(start[0:3]), list(start[3:6]), list(start[6:9])]})
        except PlacementError as exc:
            raise MotionError('INVALID_CHECK', f'path: pose {index}: {exc}') from None
        places.append((at, turned))
    legs, counts = [], []
    for (at, turned), (next_at, next_turned) in zip(places, places[1:]):
        axis, angle = between(turned, next_turned)
        legs.append((axis, angle))
        counts.append(max(1, math.ceil(max(math.dist(at, next_at), angle) / step - 1e-9)))
    away = inverse(start)

    def array_at(position):
        leg = min(int(position), len(places) - 2) if len(places) > 1 else 0
        at, turned = places[leg]
        if len(places) > 1 and position > leg:
            share, (axis, angle) = position - leg, legs[leg]
            at = [a + share * (b - a) for a, b in zip(at, places[leg + 1][0])]
            turned = multiply(turn_matrix(axis, share * angle), turned)
        return [v for row in transpose(turned) for v in row] + [v / 1000. for v in at] + [1., 0., 0., 0.]

    def facts(position):
        found = placement(array_at(position))
        return {'at': [round(v, 4) for v in found['at']], 'rotate': [[axis, round(angle, 3)] for axis, angle in
                                                                    found['rotate']]}
    return (_spread(counts, step), lambda position: {name: compose(array_at(position), away) for name in moving}, facts)


def insertion_path(moving, direction, distance, step=DEFAULT_STEP):
    """(positions, deltas, facts) of components pushed along direction into their place: a position is how far they still
    have to go (mm), from distance down to 0."""
    count = max(1, math.ceil(distance / step - 1e-9))
    if count + 1 > MAX_POSITIONS:
        raise MotionError('PATH_TOO_LONG', f'{count + 1} positions, at most {MAX_POSITIONS}: take a larger step')
    way = unit(direction)
    positions = [distance * (count - index) / count for index in range(count + 1)]
    return (positions, lambda position: {name: motion_array('slide', [0., 0., 0.], way, -position) for name in moving},
            lambda position: {'still_to_go_mm': round(position, 4)})


def thickness(solid):
    """The mean thickness (mm) of an overlap: a sheet of volume V and surface A is 2 V / A thick."""
    area = float(solid.surface_area())
    return 0. if area <= 0. else 2. * float(solid.volume()) / area


def sweep_solids(items, positions, deltas_at, group_of, min_clearance=0., ignore=(), against=None, touch_ok=False,
                 thin_mm=THIN_MM, progress=None, stop=None, facts_at=None, confirm=None):
    """motion_rules.sweep over positions of several components at once, on DraftSolids {component: item}.

    deltas_at(position) -> {component: ArrayData}: how each moving component stands away from its place; group_of(name) ->
    a hashable: two components of one group never move against each other, so their pair is left out. against: the only
    components the moving ones are measured against (default every other). touch_ok: surfaces that touch are no contact (a
    part on its way in slides along its neighbours); an overlap thinner than thin_mm counts as touching. confirm(position,
    a, b) -> (overlap mm3, clearance mm) measures the pair again on the real bodies: the first contact and the closest
    pair are answered with its numbers, and a contact it does not confirm is none.

    Two parts that come near each other are measured between the positions as well (swept_gaps): a contact there is the
    first contact of the answer. unseen_mm: the way between two measures of such a pair where that took too long."""
    from .assembly_program import _solid_pair
    from .body_relations import box_distance
    from .pair_order import nearest_first
    ignored = {tuple(sorted(pair)) for pair in ignore or ()}
    limit = max(float(min_clearance), 0.) + 1e-3
    names = list(items)
    still = frozenset()
    pairs_of = [(a, b) for i, a in enumerate(names) for b in names[i + 1:]
                if group_of(a) != group_of(b) and tuple(sorted((a, b))) not in ignored and
                (against is None or a in against or b in against)]
    checked = {}

    def measure(position):
        deltas = deltas_at(position)
        placed = {name: item.moved(affine(deltas[name])) if name in deltas else item for name, item in items.items()}
        found, total = [], [0.]
        candidates = [(box_distance(placed[a].box, placed[b].box),
                       (a, b) if group_of(b) == still else (b, a)) for a, b in pairs_of]

        def pair_of(pair, within):
            a, b = pair
            volume, gap = _solid_pair(placed[a], placed[b], within=within)
            if volume > 0. and thickness(placed[a].solid ^ placed[b].solid) < thin_mm:
                volume, gap = 0., 0.
            if confirm is not None and (volume > 0. or gap <= limit):
                key = (round(position, 9), a, b)
                if key not in checked:
                    checked[key] = confirm(position, a, b)
                real = checked[key]
                if real is not None:
                    volume, gap = real
            if volume > 0.:
                total[0] += volume
                found.append({'a': a, 'b': b, 'overlap_mm3': round(volume, 4)})
                return 0.
            if gap is not None and gap <= limit and not (touch_ok and min_clearance <= 0.):
                found.append({'a': a, 'b': b, 'clearance_mm': round(gap, 4)})
            return gap
        clearance, nearest, *_ = nearest_first(candidates, pair_of, keep=limit, bounded=True)
        return {'overlap_mm3': total[0], 'clearance_mm': clearance,
                'nearest': None if nearest is None else {'a': nearest[0], 'b': nearest[1]}, 'pairs': found}
    seen = {}

    def measured(position):
        if position not in seen:
            seen[position] = measure(position)
        return seen[position]
    positions = [float(position) for position in positions]
    result = sweep(positions, measured, float(min_clearance), progress=progress, stop=stop, touch_ok=touch_ok)
    if not result.get('partial') and len(positions) > 1:
        between, coarse = _between(items, positions, pairs_of, deltas_at, result, min_clearance, touch_ok, thin_mm,
                                   confirm, stop)
        if between:
            order = []
            for position, after in zip(positions, [*positions[1:], None]):
                order.append(position)
                if after is not None:
                    order += sorted((at for at in between if min(position, after) < at < max(position, after)),
                                    reverse=after < position)
            result = sweep(order, measured, float(min_clearance), stop=stop, touch_ok=touch_ok)
        if coarse is not None:
            result['unseen_mm'] = coarse
    for entry in (result.get('first_contact'), result.get('closest')):
        if entry and facts_at is not None:
            entry.update(facts_at(entry['position']))
    return result


def _between(items, positions, pairs, deltas_at, result, min_clearance, touch_ok, thin_mm, confirm, stop):
    """swept_gaps.missed for the pairs of a sweep, up to its first contact."""
    import numpy as np
    from .assembly_program import _solid_pair
    from .motion_rules import contact
    from .swept_gaps import missed
    rubs = touch_ok and min_clearance <= 0.
    last = None
    if result.get('contacts'):
        first = result['contacts']['runs'][0][0]
        last = min(range(len(positions)), key=lambda index: abs(positions[index] - first))
        if last == 0:
            return {}, None

    def matrices_at(position):
        return {name: np.array([*affine(delta), [0., 0., 0., 1.]]) for name, delta in deltas_at(position).items()}

    def pair_at(position, a, b, within):
        deltas = deltas_at(position)
        moved = deltas.get(a)
        if deltas.get(b) is not None:
            moved = inverse(deltas[b]) if moved is None else compose(inverse(deltas[b]), moved)
        first = items[a] if moved is None else items[a].moved(affine(moved))
        volume, gap = _solid_pair(first, items[b], within=within)
        if volume > 0. and thickness(first.solid ^ items[b].solid) < thin_mm:
            volume, gap = 0., 0.
        if confirm is not None and (volume > 0. or (not rubs and gap <= min_clearance + 1e-3)):
            real = confirm(position, a, b)
            if real is not None:
                volume, gap = real[0], within if real[1] is None else real[1]
        return gap, contact({'overlap_mm3': volume, 'clearance_mm': gap}, min_clearance, touch_ok)
    return missed(positions, {name: item.box for name, item in items.items()}, pairs, matrices_at, pair_at,
                  min_clearance, last, stop)


def axis_frame(point, direction):
    """3 x 4 matrix (mm, column convention) that takes point to the origin and direction to +Z."""
    z = unit(direction)
    side = [1., 0., 0.] if abs(z[0]) < .9 else [0., 1., 0.]
    x = unit([side[i] - sum(side[k] * z[k] for k in range(3)) * z[i] for i in range(3)])
    y = [z[1] * x[2] - z[2] * x[1], z[2] * x[0] - z[0] * x[2], z[0] * x[1] - z[1] * x[0]]
    rows = [x, y, z]
    return [[*row, -sum(row[k] * float(point[k]) for k in range(3))] for row in rows]


def _outer_radius(solid, height):
    """The farthest point of a section from the Z axis, 0. where there is none."""
    farthest = 0.
    for polygon in solid.slice(height).to_polygons():
        farthest = max(farthest, max((math.hypot(float(x), float(y)) for x, y in polygon), default=0.))
    return farthest


def _inside_share(solid, height, radius):
    """The share of a ring of points around the Z axis that lies in material at a height."""
    import numpy as np
    from shapely import contains_xy
    from shapely.geometry import Polygon
    from shapely.ops import unary_union
    rings = [np.asarray(ring, float) for ring in solid.slice(height).to_polygons() if len(ring) > 2]
    if not rings:
        return 0.
    area = lambda ring: .5 * float(np.sum(ring[:, 0] * np.roll(ring[:, 1], -1) - np.roll(ring[:, 0], -1) * ring[:, 1]))
    outer = unary_union([Polygon(ring).buffer(0) for ring in rings if area(ring) > 0])
    holes = [Polygon(ring).buffer(0) for ring in rings if area(ring) < 0]
    section = outer.difference(unary_union(holes)) if holes else outer
    angles = [2. * math.pi * index / RING_POINTS for index in range(RING_POINTS)]
    x, y = [radius * math.cos(angle) for angle in angles], [radius * math.sin(angle) for angle in angles]
    return float(np.mean(contains_xy(section, x, y)))


def engagement(screw, others, thin_mm=THIN_MM):
    """[{component, mm}] of how long the shank of a screw bites into its neighbours, the longest first. Everything stands
    in the frame of the screw (axis_frame of its head: the axis is Z, the screw below 0)."""
    low, high = float(screw.bounding_box()[2]), float(screw.bounding_box()[5])
    height = (high - low) / STATIONS
    stations = [low + (index + .5) * height for index in range(STATIONS)]
    radii = [_outer_radius(screw, station) for station in stations]
    lower = sorted(radius for radius in radii[:STATIONS // 2] if radius > 0)
    if not lower:
        return [], 0.
    shank = lower[int(.9 * (len(lower) - 1))]        # the crests of a thread that is modelled, not its roots
    found = []
    from manifold3d import Manifold
    for name, solid in others.items():
        core = Manifold.cylinder(high - low, shank, shank, 48).translate((0., 0., low)) ^ solid
        if core.is_empty() or thickness(core) < thin_mm:
            continue
        bites = sum(height for station, radius in zip(stations, radii) if 0. < radius <= 1.15 * shank and
                    _inside_share(core, station, shank - max(.05, 2 * thin_mm)) >= BITE_SHARE)
        if bites > 0.:
            found.append({'component': name, 'mm': round(bites, 2)})
    return sorted(found, key=lambda item: -item['mm']), round(2. * shank, 3)


def tool_access(items, screw, diameter, length, direction=None, line=None, exclude=(), min_clearance=0.,
                thin_mm=THIN_MM):
    """The cylinder of a tool over a screw against every other component.

    items: DraftSolids; line (point, direction out of the head) of a port of the screw, else direction: the tool then
    stands on the middle of the farthest face of the screw along it. Answers {passed, clearance_mm, blocked_by
    [{component, overlap_mm3, after_mm (how far from the head the tool meets it)}], free_length_mm, engagement
    [{component, mm}], shank_mm}."""
    from manifold3d import Manifold
    from .assembly_program import DraftSolid, _solid_pair
    from .body_relations import box_distance
    from .pair_order import nearest_first
    own = items[screw].solid
    if line is not None:
        point, way = line
    else:
        box = own.bounding_box()
        point, way = [(box[i] + box[i + 3]) / 2. for i in range(3)], direction
    turned = own.transform(axis_frame(point, way))
    head = float(turned.bounding_box()[5])
    frame = axis_frame([point[i] + head * unit(way)[i] for i in range(3)], way)
    lift = max(.01, thin_mm)
    tool = Manifold.cylinder(length - lift, diameter / 2., diameter / 2., 48).translate((0., 0., lift))
    others = {name: DraftSolid(item.solid.transform(frame)) for name, item in items.items()
              if name != screw and name not in set(exclude)}
    tool_item, blocked = DraftSolid(tool), []

    def measure(name):
        volume, gap = _solid_pair(tool_item, others[name])
        if volume > 0.:
            shared = tool ^ others[name].solid
            if thickness(shared) < thin_mm:
                return 0.
            blocked.append({'component': name, 'overlap_mm3': round(volume, 3),
                            'after_mm': round(float(shared.bounding_box()[2]), 3)})
            return 0.
        return gap
    clearance, nearest, *_ = nearest_first([(box_distance(tool_item.box, item.box), name) for name, item in
                                            others.items()], measure, keep=max(min_clearance, 0.))
    blocked.sort(key=lambda item: item['after_mm'])
    bites, shank = engagement(own.transform(frame), {name: item.solid for name, item in others.items()
                                                     if box_distance(item.box, [-diameter, -diameter, -1e4, diameter,
                                                                                diameter, 0.]) <= 0.}, thin_mm)
    close = clearance is not None and clearance + 1e-3 < min_clearance
    return {'passed': not blocked and not close, 'clearance_mm': None if clearance is None else round(clearance, 4),
            **({'nearest': nearest} if nearest is not None else {}),
            **({'blocked_by': blocked[:12], 'free_length_mm': blocked[0]['after_mm']} if blocked else {}),
            'engagement': bites, 'shank_mm': shank}
