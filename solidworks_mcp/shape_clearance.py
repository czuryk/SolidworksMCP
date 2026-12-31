"""Bodies grown or shrunk by a clearance, and the removable piece a cutter takes out of a part (model.grow,
model.piece); COM-free.

A joint was written twice, once grown and once shrunk. grow makes the second body from the recipe of the first one: every face
moved out by the same distance, corners sharp, roundings with their radius changed. Numbers are taken at the current parameter
values; an edit runs the program again.
"""

from __future__ import annotations

import copy
import math

SUPPORTED = ('prism', 'rounded_prism', 'a straight tube', 'revolve', 'extrude of lines, arcs and circles to a depth', 'combine',
             'place', 'mirror', 'pattern')


def _refuse(code, message, **details):
    from .shape_program import ProgramError
    raise ProgramError(code, message, **details)


def _signed_area(points):
    return sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(points, points[1:] + points[:1])) / 2.


def _circle(a, mid, b):
    """(centre, radius, +1 for a counter-clockwise arc) of the arc through three points."""
    ax, ay, bx, by = mid[0] - a[0], mid[1] - a[1], b[0] - a[0], b[1] - a[1]
    d = 2. * (ax * by - ay * bx)
    if abs(d) < 1e-12:
        _refuse('INVALID_OUTLINE', 'the three points of an arc lie on a line')
    u = (by * (ax * ax + ay * ay) - ay * (bx * bx + by * by)) / d
    v = (ax * (bx * bx + by * by) - bx * (ax * ax + ay * ay)) / d
    return (a[0] + u, a[1] + v), math.hypot(u, v), 1 if d > 0 else -1


class _Piece:
    """One segment of a loop moved by its offset: a line or a circle that carries it, and its direction at both ends."""

    def __init__(self, segment, shift):
        self.kind, self.start, self.end = segment[0], segment[1], segment[-1]
        if self.kind == 'line':
            dx, dy = self.end[0] - self.start[0], self.end[1] - self.start[1]
            size = math.hypot(dx, dy)
            self.first = self.last = (dx / size, dy / size)
            self.normal = (dy / size, -dx / size)
            self.point = (self.start[0] + self.normal[0] * shift, self.start[1] + self.normal[1] * shift)
        else:
            self.centre, radius, self.turn = _circle(*segment[1:])
            self.radius = radius + shift * self.turn          # outward of a counter-clockwise loop: away from a left turn
            around = lambda p: (-(p[1] - self.centre[1]) / radius * self.turn, (p[0] - self.centre[0]) / radius * self.turn)
            self.first, self.last = around(self.start), around(self.end)

    def meets(self, other, near):
        """The point where the carriers of two moved segments cross, the one nearest to near; None without one."""
        if self.kind == other.kind == 'line':
            cross = self.first[0] * other.first[1] - self.first[1] * other.first[0]
            if abs(cross) < 1e-12:
                return None
            dx, dy = other.point[0] - self.point[0], other.point[1] - self.point[1]
            t = (dx * other.first[1] - dy * other.first[0]) / cross
            return (self.point[0] + t * self.first[0], self.point[1] + t * self.first[1])
        if self.kind == 'line' or other.kind == 'line':
            line, arc = (self, other) if self.kind == 'line' else (other, self)
            dx, dy = arc.centre[0] - line.point[0], arc.centre[1] - line.point[1]
            along = dx * line.first[0] + dy * line.first[1]
            away = dx * line.normal[0] + dy * line.normal[1]
            rest = arc.radius ** 2 - away ** 2
            if rest < -1e-9:
                return None
            half = math.sqrt(max(rest, 0.))
            found = [(line.point[0] + (along + s * half) * line.first[0], line.point[1] + (along + s * half) * line.first[1])
                     for s in (1, -1)]
        else:
            dx, dy = other.centre[0] - self.centre[0], other.centre[1] - self.centre[1]
            distance = math.hypot(dx, dy)
            if distance < 1e-9:
                return None
            along = (distance ** 2 + self.radius ** 2 - other.radius ** 2) / (2. * distance)
            rest = self.radius ** 2 - along ** 2
            if rest < -1e-9:
                return None
            half = math.sqrt(max(rest, 0.))
            ex, ey = dx / distance, dy / distance
            found = [(self.centre[0] + along * ex - s * half * ey, self.centre[1] + along * ey + s * half * ex) for s in (1, -1)]
        return min(found, key=lambda p: math.dist(p, near))


def offset_loop(segments, by, name=''):
    """The loop of ('line', a, b) and ('arc', a, mid, b) with every segment moved out by `by` (in when negative): corners stay
    corners, tangent arcs stay tangent; an arc smaller than an inward move becomes a corner."""
    ends = []
    for segment in segments:
        ends += [segment[1], segment[2]] if segment[0] == 'arc' else [segment[1]]
    if _signed_area(ends) < 0:
        segments = [(s[0], *reversed(s[1:])) for s in reversed(segments)]
    pieces = [_Piece(segment, by) for segment in segments]
    pieces = [piece for piece in pieces if piece.kind == 'line' or piece.radius > 1e-6]
    if len(pieces) < 2:
        _refuse('GROW_TOO_FAR', f'{name}: nothing is left of the outline {by:g} mm further in', component=name)
    joints = []
    for piece, following in zip(pieces, pieces[1:] + pieces[:1]):
        out = lambda d: (d[1] * by, -d[0] * by)
        joint, smooth = piece.end, math.dist(piece.end, following.start) < 1e-6 and \
            abs(piece.last[0] * following.first[1] - piece.last[1] * following.first[0]) < 1e-6 and \
            piece.last[0] * following.first[0] + piece.last[1] * following.first[1] > 0
        first, second = out(piece.last), out(following.first)
        near = (joint[0] + (first[0] + second[0]) / 2., joint[1] + (first[1] + second[1]) / 2.)
        point = near if smooth else piece.meets(following, near)
        if point is None:
            _refuse('GROW_TOO_FAR', f'{name}: two arcs of the outline do not meet any more {abs(by):g} mm further '
                    f"{'out' if by > 0 else 'in'}", component=name, at=[round(v, 4) for v in joint])
        joints.append(point)
    result = []
    for index, piece in enumerate(pieces):
        a, b = joints[index - 1], joints[index]
        if piece.kind == 'line':
            if (b[0] - a[0]) * piece.first[0] + (b[1] - a[1]) * piece.first[1] <= 1e-6:
                _refuse('GROW_TOO_FAR', f'{name}: a side of the outline is shorter than the move of {abs(by):g} mm needs',
                        component=name, at=[round(v, 4) for v in piece.start])
            result.append(('line', a, b))
            continue
        begin = math.atan2(a[1] - piece.centre[1], a[0] - piece.centre[0])
        sweep = (math.atan2(b[1] - piece.centre[1], b[0] - piece.centre[0]) - begin) * piece.turn % (2. * math.pi)
        if sweep < 1e-9:
            _refuse('GROW_TOO_FAR', f'{name}: an arc of the outline is shorter than the move of {abs(by):g} mm needs',
                    component=name, at=[round(v, 4) for v in piece.start])
        middle = begin + piece.turn * sweep / 2.
        result.append(('arc', a, (piece.centre[0] + piece.radius * math.cos(middle),
                                  piece.centre[1] + piece.radius * math.sin(middle)), b))
    return result


def offset_polygon(points, by, name=''):
    """A polygon with every side moved out by `by`; the corner order and the first corner stay."""
    points = [tuple(map(float, p)) for p in points]
    turned = _signed_area(points) < 0
    order = points[::-1] if turned else points
    moved = offset_loop([('line', a, b) for a, b in zip(order, order[1:] + order[:1])], by, name)
    corners = [segment[1] for segment in moved]
    return corners[::-1] if turned else corners


def _inside(point, corners):
    x, y = point
    odd = False
    for (ax, ay), (bx, by) in zip(corners, corners[1:] + corners[:1]):
        if (ay > y) != (by > y) and x < (bx - ax) * (y - ay) / (by - ay) + ax:
            odd = not odd
    return odd


def offset_outline(segments, by, name=''):
    """An outline of several loops (lines, arcs, circles in plane coordinates) with its material grown by `by`."""
    loops, run = [], []
    for segment in segments:
        if segment[0] == 'circle':
            loops.append([segment])
            continue
        run.append(segment)
        if math.dist(run[0][1], segment[-1]) < 1e-5:
            loops.append(run)
            run = []

    def corners(loop):
        if loop[0][0] == 'circle':
            (x, y), r = loop[0][1:]
            return [(x + r * math.cos(k * math.pi / 8), y + r * math.sin(k * math.pi / 8)) for k in range(16)]
        return [p for s in loop for p in (s[1:3] if s[0] == 'arc' else s[1:2])]
    shapes = [corners(loop) for loop in loops]
    result = []
    for index, loop in enumerate(loops):
        hole = sum(_inside(shapes[index][0], other) for k, other in enumerate(shapes) if k != index) % 2
        move = -by if hole else by
        if loop[0][0] == 'circle':
            if loop[0][2] + move <= 1e-6:
                if hole:
                    continue                       # a hole smaller than the growth closes
                _refuse('GROW_TOO_FAR', f'{name}: a circle of radius {loop[0][2]:g} mm is gone {-move:g} mm further in',
                        component=name)
            result.append(('circle', loop[0][1], loop[0][2] + move))
        else:
            result += offset_loop(loop, move, name)
    return result


def _numbers(model, value):
    from .shape_program import scalar
    if isinstance(value, (list, tuple)):
        return [_numbers(model, item) for item in value]
    return float(scalar(value).evaluate(model.values))


def grow(model, name, component, by):
    """The twin of a component with every face moved out by `by` mm (ShapeProgram.grow)."""
    from .shape_program import Component, identifier
    identifier(name)
    source = component.name if isinstance(component, Component) else component
    by = _numbers(model, by)
    if not abs(by) <= 100:
        _refuse('INVALID_GROW', f"grow '{name}': by is a distance of at most 100 mm", component=name)
    if source not in model._names:
        _refuse('UNKNOWN_COMPONENT', f"grow '{name}': no component {source}", components=[source])
    return _grown(model, name, source, by)


def _grown(model, name, source, by):
    made = {}
    result = _twin(model, name, source, by, made)
    # A mirror or a pattern leaves its seed a body of its own: it belongs to what is grown only when that takes both.
    alone = [seed for (seed, _), twin in made.items() if seed != source and twin.name not in model._consumed]
    if alone:
        _refuse('GROW_UNSUPPORTED', f"grow '{name}': {source} holds the copies of {alone[0]} only: grow {alone[0]} and mirror "
                'or repeat the result', component=source, kind=next(n['kind'] for n in model.nodes if n['id'] == source))
    return result


def _twin(model, name, source, by, made):
    """The twin of source, one for every component and distance (a body and its mirror image share it)."""
    if (source, by) not in made:
        made[(source, by)] = _twin_node(model, name, source, by, made)
    return made[(source, by)]


def _twin_node(model, name, source, by, made):
    node = next(node for node in model.nodes if node['id'] == source)
    kind, g = node['kind'], node['geometry']
    number = lambda key: _numbers(model, g[key])
    axis = {'axis': g['axis']} if g.get('axis') else {}
    if kind == 'prism':
        return model.prism(name, offset_polygon(number('points'), by, source), _positive(number('depth') + 2 * by, source, by),
                           center=number('center'), **axis)
    if kind == 'rounded_prism':
        corner = number('corner_radius')
        return model.rounded_prism(name, _positive(number('width') + 2 * by, source, by),
                                   _positive(number('height') + 2 * by, source, by),
                                   _positive(number('depth') + 2 * by, source, by),
                                   max(0., corner + by) if corner else 0., center=number('center'), **axis)
    if kind == 'tube' and 'helix' not in g and len(g['points']) == 2:
        (a, b), radius = number('points'), _positive(number('radius') + by, source, by)
        size = math.dist(a, b)
        way = [(q - p) / size for p, q in zip(a, b)]
        _positive(size + 2 * by, source, by)
        return model.tube(name, [tuple(p - by * d for p, d in zip(a, way)), tuple(p + by * d for p, d in zip(b, way))], radius)
    if kind == 'revolve':
        profile = [tuple(p) for p in number('profile')]
        if not g.get('closed'):
            # The profile and its mirror image across the axis are one closed outline.
            profile = [p for k, p in enumerate(profile) if k == 0 or math.dist(p, profile[k - 1]) > 1e-9]
            both = profile + [(h, -r) for h, r in reversed(profile) if r > 1e-9]
            moved = offset_polygon(both, by, source)[:len(profile)]
            moved = [(h, 0. if r < 1e-7 else r) for h, r in moved]
        else:
            moved = offset_polygon(profile, by, source)
        options = {'origin': number('origin')} if g.get('origin') is not None else {'center_xz': number('center_xz')}
        return model.revolve(name, moved, **axis, **options, **({'closed': True} if g.get('closed') else {}))
    if kind == 'extrude':
        return _twin_extrude(model, name, source, g, by)
    if kind == 'combine':
        cut = g['operation'] == 'difference'
        targets = g.get('targets', 1)
        parts = [_twin(model, _part_name(model, name, seed), seed, -by if cut and k >= targets else by, made)
                 for k, seed in enumerate(g['seeds'])]
        return model.combine(name, parts, operation=g['operation'], expected_bodies=g.get('expected_bodies', 1),
                             **({'targets': targets} if targets > 1 else {}))
    if kind in ('place', 'mirror', 'pattern'):
        parts = [_twin(model, _part_name(model, name, seed), seed, by, made).name for seed in g['seeds']]
        geometry = {**copy.deepcopy(g), 'seeds': parts}
        result = model._add(name, kind, **geometry)
        if kind == 'place':
            model._consumed.update(dict.fromkeys(parts, name))
        else:
            model._outputs[name] = model._outputs[source]
        return result
    _refuse('GROW_UNSUPPORTED', f"grow '{name}': {source} is a {kind}; grow moves the faces of " + ', '.join(SUPPORTED) +
            '. Build the larger or smaller body yourself, e.g. with a helper that takes the clearance', component=source,
            kind=kind)


def _part_name(model, name, seed):
    base = f'{name}_{seed}'[:48]
    new, index = base, 2
    while new in model._names:
        new, index = base[:45] + f'_{index}', index + 1
    return new


def _positive(value, source, by):
    if value <= 1e-6:
        _refuse('GROW_TOO_FAR', f'nothing is left of {source} {-by:g} mm further in on every side', component=source)
    return value


def _twin_extrude(model, name, source, g, by):
    end = g['until']['type']
    if end not in ('blind', 'mid_plane') or g.get('draft') is not None or g.get('along') is not None:
        what = 'with a draft angle' if g.get('draft') else 'that runs aslant (along=)' if g.get('along') else end
        _refuse('GROW_UNSUPPORTED', f"grow '{name}': {source} is an extrude {what}; grow takes extrudes to a depth, square to "
                'their outline', component=source, kind='extrude')
    outline = next(node for node in model.nodes if node['id'] == g['seeds'][g['roles']['profile']])['geometry']
    plane = outline['seeds'][0] if outline.get('seeds') else outline['plane']
    origin, x, y, normal = model._plane_frame(plane)
    flat = (lambda p: (sum((a - o) * e for a, o, e in zip(p, origin, x)), sum((a - o) * e for a, o, e in zip(p, origin, y)))) \
        if outline.get('coords') == 'model' else tuple
    segments = []
    for segment in outline['segments']:
        if segment['kind'] == 'circle':
            segments.append(('circle', flat(_numbers(model, segment['center'])), _numbers(model, segment['radius'])))
        elif segment['kind'] == 'spline':
            _refuse('GROW_UNSUPPORTED', f"grow '{name}': the outline of {source} has a spline; grow moves lines, arcs and "
                    'circles', component=source, kind='extrude')
        else:
            segments.append((segment['kind'], *(flat(p) for p in _numbers(model, segment['points']))))
    side = 1.
    if g.get('direction') is not None:
        side = 1. if sum(a * b for a, b in zip(_numbers(model, g['direction']), normal)) >= 0 else -1.
    depth = _positive(_numbers(model, g['depth']) + 2 * by, source, by)
    if end == 'blind':
        origin = tuple(o - side * by * n for o, n in zip(origin, normal))
    made = model.plane(name + '_Plane', origin=origin, normal=normal, x_dir=x)
    profile = model.outline(name + '_Outline', made, offset_outline(segments, by, source))
    return model.extrude(name, profile, depth=depth, direction=tuple(side * n for n in normal),
                         **({'until': 'mid_plane'} if end == 'mid_plane' else {}))


def piece(model, name, cutter, clearance=.2):
    """What a cutter takes out of a body, as a part of its own with a clearance at the joint (ShapeProgram.piece)."""
    from .program_include import keep_only
    from .shape_program import Component, identifier
    identifier(name)
    cut = cutter.name if isinstance(cutter, Component) else cutter
    if cut not in model._names:
        _refuse('UNKNOWN_COMPONENT', f"piece '{name}': no component {cut}", components=[cut])
    gap = _numbers(model, clearance)
    if not 0 <= gap <= 10:
        _refuse('INVALID_CLEARANCE', f"piece '{name}': clearance is 0 to 10 mm", component=name)
    nodes = {node['id']: node for node in model.nodes}
    if nodes[cut]['kind'] == 'extrude' and nodes[cut]['geometry']['operation'] == 'cut':
        g = nodes[cut]['geometry']
        bodies = [g['seeds'][k] for k in g['roles']['scope']]
    else:
        g = (nodes.get(model._consumed.get(cut)) or {'geometry': {}})['geometry']
        targets = g.get('targets', 1)
        if g.get('operation') != 'difference' or cut in g['seeds'][:targets]:
            _refuse('INVALID_PIECE', f"piece '{name}': {cut} cuts nothing: name the cutter of a combine(operation='difference') "
                    "or an extrude(operation='cut')", component=cut)
        bodies = g['seeds'][:targets]
    if len(bodies) != 1:
        _refuse('INVALID_PIECE', f"piece '{name}': {cut} cuts {len(bodies)} bodies ({', '.join(bodies[:6])}); it must cut one",
                component=cut, bodies=bodies)
    small = _grown(model, name + '_Fit', cut, -gap)
    keep_only(model, [bodies[0], small])
    return model.combine(name, [bodies[0], small], operation='intersection')
