"""A pipe of straight runs with tangent bends of one radius.

17.12: the L-shaped pipes of a game model bend R 5.5 mm with a pipe radius of 3.44 mm. Chords of the bend in a tube path
failed ('Use 2-24 spatial path points'), fewer chords bent too tightly (TUBE_BEND_TOO_TIGHT: 2.4 mm locally); the
work-around of capsules (cylinders and spheres at the corners) grew the part to 210 components and the bends looked
like joints. model.pipe(name, points, radius, bend_radius) is a tube whose path is the polyline through points with
every corner rounded by an arc of bend_radius tangent to both runs: one sweep along lines and arcs (natively
equation curves, a composite path), the draft a sampled sweep of the same path.
"""

from __future__ import annotations

import math

MIN_TURN_DEG = .01          # a corner that turns less than this is straight: no arc


def _sub(a, b):
    return [x - y for x, y in zip(a, b)]


def _add(a, b):
    return [x + y for x, y in zip(a, b)]


def _scale(a, s):
    return [x * s for x in a]


def _dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def _unit(a):
    length = math.sqrt(_dot(a, a))
    return [x / length for x in a] if length > 1e-12 else None


def pipe_segments(points, bend_radius):
    """[('line', a, b)] and [('arc', center, u, v, radius, angle)] of the path in mm: an arc runs from center + r u
    (angle 0) toward v; its points are center + r (cos(a) u + sin(a) v). ValueError (code, message, details) when a
    bend does not fit."""
    points = [[float(v) for v in p] for p in points]
    count = len(points)
    corners = {}
    for i in range(1, count - 1):
        before, after = _unit(_sub(points[i], points[i - 1])), _unit(_sub(points[i + 1], points[i]))
        if before is None or after is None:
            raise ValueError('DEGENERATE_PATH', f'points {i} and {i + 1} coincide', {'point': i})
        cosine = max(-1., min(1., _dot(before, after)))
        turn = math.acos(cosine)
        if math.degrees(turn) < MIN_TURN_DEG:
            continue
        if math.degrees(turn) > 179.:
            raise ValueError('PIPE_TURNS_BACK', f'the path turns back on itself at point {i + 1}', {'point': i + 1})
        tangent = bend_radius * math.tan(turn / 2.)
        corners[i] = (before, after, turn, tangent)
    for i in range(count - 1):
        length = math.dist(points[i], points[i + 1])
        used = (corners[i][3] if i in corners else 0.) + (corners[i + 1][3] if i + 1 in corners else 0.)
        if used > length + 1e-9:
            raise ValueError('PIPE_BEND_TOO_LONG', f'the bends at the ends of run {i + 1} need {used:.3f} mm of its '
                             f'{length:.3f} mm: lower bend_radius or lengthen the run',
                             {'segment': i + 1, 'needed_mm': round(used, 4), 'length_mm': round(length, 4)})
    segments, start = [], points[0]
    for i in range(1, count):
        if i in corners:
            before, after, turn, tangent = corners[i]
            arc_start = _sub(points[i], _scale(before, tangent))
            arc_end = _add(points[i], _scale(after, tangent))
            if math.dist(start, arc_start) > 1e-9:
                segments.append(('line', start, arc_start))
            inward = _unit(_sub(after, _scale(before, _dot(before, after))))
            center = _add(arc_start, _scale(inward, bend_radius))
            u = _scale(inward, -1.)
            segments.append(('arc', center, u, before, bend_radius, turn))
            start = arc_end
        elif i == count - 1 and math.dist(start, points[i]) > 1e-9:       # a last bend may end the path
            segments.append(('line', start, points[i]))
    return segments


def arc_point(segment, angle):
    _, center, u, v, radius, _ = segment
    return [c + radius * (math.cos(angle) * a + math.sin(angle) * b) for c, a, b in zip(center, u, v)]


def sample(segments, step_deg=6.):
    """(points, unit directions) along the path: the ends of every line, every arc in steps of step_deg."""
    points, directions = [], []
    for segment in segments:
        if segment[0] == 'line':
            _, a, b = segment
            direction = _unit(_sub(b, a))
            for p in ([a] if not points else []) + [b]:
                points.append(p)
                directions.append(direction)
        else:
            _, center, u, v, radius, angle = segment
            steps = max(2, int(math.ceil(math.degrees(angle) / step_deg)))
            for k in range(0 if not points else 1, steps + 1):
                a = angle * k / steps
                points.append(arc_point(segment, a))
                directions.append([math.cos(a) * y - math.sin(a) * x for x, y in zip(u, v)])
    return points, directions


def length(segments):
    return sum(math.dist(s[1], s[2]) if s[0] == 'line' else s[4] * s[5] for s in segments)


def along(segments, fraction):
    """(point, unit tangent) at fraction (0..1) of the length of the path."""
    target = max(0., min(1., float(fraction))) * length(segments)
    for segment in segments:
        size = math.dist(segment[1], segment[2]) if segment[0] == 'line' else segment[4] * segment[5]
        if target <= size + 1e-12 or segment is segments[-1]:
            share = 0. if size < 1e-12 else min(1., target / size)
            if segment[0] == 'line':
                _, a, b = segment
                return _add(a, _scale(_sub(b, a), share)), _unit(_sub(b, a))
            _, center, u, v, radius, angle = segment
            a = angle * share
            return arc_point(segment, a), [math.cos(a) * y - math.sin(a) * x for x, y in zip(u, v)]
        target -= size
    raise ValueError('INVALID_PATH_ANCHOR', 'empty path', {})


# A helix (a coil of round wire) and a thread made of one. 15.12: a leg with a
# thread for its axle screw could not be built natively and came in as a mesh. The helix is one equation curve
# (exact), the wire a circle swept along it; a thread is that coil joined to a rod (external) or cut from a hole
# (internal): a round (knuckle) profile of depth = the wire radius.
HELIX_AXES = {'X': ((0., 1., 0.), (0., 0., 1.), (1., 0., 0.)), 'Y': ((0., 0., 1.), (1., 0., 0.), (0., 1., 0.)),
              'Z': ((1., 0., 0.), (0., 1., 0.), (0., 0., 1.))}


def helix_frame(axis):
    """(u, v, w): the helix turns from u toward v and climbs along w (a right-handed helix about w)."""
    return HELIX_AXES[axis]


def helix_point(geometry, t):
    """Point of the helix at t (0..1) in mm."""
    u, v, w = helix_frame(geometry['axis'])
    angle = 2 * math.pi * geometry['turns'] * t * (1 if geometry.get('handed', 'right') == 'right' else -1) + \
        math.radians(geometry.get('start_deg', 0.))
    r, rise = geometry['radius'], geometry['pitch'] * geometry['turns'] * t
    return [c + r * (math.cos(angle) * a + math.sin(angle) * b) + rise * e
            for c, a, b, e in zip(geometry['center'], u, v, w)]


def helix_sample(geometry, step_deg=6.):
    """(points, unit directions) along the helix."""
    steps = max(8, int(math.ceil(360. * geometry['turns'] / step_deg)))
    points = [helix_point(geometry, k / steps) for k in range(steps + 1)]
    directions = []
    for k in range(steps + 1):
        a, b = points[max(0, k - 1)], points[min(steps, k + 1)]
        directions.append(_unit(_sub(b, a)))
    return points, directions


def helix_section_frame(geometry, point, direction):
    """(radial, binormal) unit vectors at a point of the helix: radial away from its axis, binormal = direction x
    radial (close to the axis); the frame a section polygon of a thread is given in."""
    u, v, w = helix_frame(geometry['axis'])
    offset = _sub(point, geometry['center'])
    along = sum(a * b for a, b in zip(offset, w))
    radial = _unit([o - along * e for o, e in zip(offset, w)])
    d = direction
    binormal = _unit([d[1] * radial[2] - d[2] * radial[1], d[2] * radial[0] - d[0] * radial[2],
                      d[0] * radial[1] - d[1] * radial[0]])
    return radial, binormal


def turns_apart(geometry, section, room_mm=.001):
    """Whether the neighbouring turns of a section [(radial, along)] swept along a helix stay apart: at every radius of
    its corners it is narrower than the way from one turn to the next, measured across the turn there."""
    count = len(section)
    for level in {a for a, _ in section}:
        radius = geometry['radius'] + level
        if radius <= 0:
            return False
        across = []
        for k in range(count):
            (a, b), (c, d) = section[k], section[(k + 1) % count]
            if min(a, c) <= level <= max(a, c):
                across += [b, d] if a == c else [b + (d - b) * (level - a) / (c - a)]
        way = geometry['pitch'] / math.hypot(1., geometry['pitch'] / (2 * math.pi * radius))
        if max(across) - min(across) >= way - room_mm:
            return False
    return True


def helix_tangent(geometry, t):
    """Unit tangent of the helix at t (0..1)."""
    u, v, w = helix_frame(geometry['axis'])
    sign = 1 if geometry.get('handed', 'right') == 'right' else -1
    turn = 2 * math.pi * geometry['turns'] * sign
    angle = turn * t + math.radians(geometry.get('start_deg', 0.))
    r = geometry['radius']
    return _unit([r * turn * (-math.sin(angle) * a + math.cos(angle) * b) + geometry['pitch'] * geometry['turns'] * e
                  for a, b, e in zip(u, v, w)])


def helix_section_points(geometry, section, t=0.):
    """Model points (mm) of a section polygon [(radial, binormal), ...] at t of the helix (the start by default)."""
    point, direction = helix_point(geometry, t), helix_tangent(geometry, t)
    radial, binormal = helix_section_frame(geometry, point, direction)
    return [[p + a * r + b * n for p, r, n in zip(point, radial, binormal)] for a, b in section]


def helix_section_rings(geometry, section, points, directions):
    """The section polygon at every sampled point of the helix (numpy arrays for the hulls of a draft)."""
    import numpy as np
    rings = []
    for point, direction in zip(points, directions):
        radial, binormal = helix_section_frame(geometry, list(point), list(direction))
        rings.append(np.array([[p + a * r + b * n for p, r, n in zip(point, radial, binormal)] for a, b in section]))
    return rings
