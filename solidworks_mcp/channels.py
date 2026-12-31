"""A channel of one width along a path on a flat face; COM-free.

Two wire channels cut with a tube through 12 points left spline faces that took a part from 1.2 to 23.6 MB. Here the
outline of the channel is straight lines and arcs and the channel one extruded cut: planes and cylinders only.
"""

from __future__ import annotations

import math

import numpy as np

from .shape_program import ProgramError

FLAT_MM = .01               # points of the path may lie this far off one plane
ON_SURFACE_MM = .05
POINT_MM = 1e-6             # an inner corner of a smaller radius is a point


def _refuse(code, name, message, **details):
    raise ProgramError(code, f"channel '{name}': {message}", component=name, **details)


def fitting_bend(points, width):
    """The bend radius of the middle line: the width, less where a run between two corners is short for it."""
    points = [np.asarray(p, float) for p in points]
    ways = [b - a for a, b in zip(points, points[1:])]
    lengths = [float(np.linalg.norm(way)) for way in ways]
    if min(lengths) < 1e-9:
        return width                            # pipe_segments names the points that coincide
    halves = [0.]
    for one, two, a, b in zip(ways, ways[1:], lengths, lengths[1:]):
        halves.append(math.tan(math.acos(max(-1., min(1., float(one @ two) / (a * b)))) / 2.))
    halves.append(0.)
    fits = [length / (halves[k] + halves[k + 1]) for k, length in enumerate(lengths) if halves[k] + halves[k + 1] > 1e-9]
    return min([width] + fits)


def band(name, points, width, bend_radius, ends):
    """Segments of the closed outline of a band width wide along the corner points (plane coordinates)."""
    from .shape_pipe import pipe_segments
    half = width / 2.
    try:
        path = pipe_segments([(p[0], p[1], 0.) for p in points], bend_radius)
    except ValueError as exc:
        code, message, details = exc.args
        _refuse(code.replace('PIPE_', 'CHANNEL_'), name, message, **details)
    sides = {1.: [], -1.: []}                   # left and right of the path, both in its direction
    first = last = None
    for piece in path:
        if piece[0] == 'line':
            a, b = (np.asarray(p, float)[:2] for p in piece[1:])
            way = (b - a) / np.linalg.norm(b - a)
            out = np.array([-way[1], way[0]])
            for side, segments in sides.items():
                segments.append(('line', a + out * half * side, b + out * half * side))
            starts, stops = (a, way), (b, way)
        else:
            _, center, u, v, radius, angle = piece
            center, u, v = (np.asarray(item, float)[:2] for item in (center, u, v))
            left = -1. if v[0] * u[1] - v[1] * u[0] > 0 else 1.          # the centre stands to the left of the way
            for side, segments in sides.items():
                r = radius - half * side * left
                if r > POINT_MM:
                    segments.append(('arc', *(center + r * (math.cos(t) * u + math.sin(t) * v)
                                              for t in (0., angle / 2., angle))))
            turned = -math.sin(angle) * u + math.cos(angle) * v
            starts, stops = (center + radius * u, v), (center + radius * (math.cos(angle) * u + math.sin(angle) * v), turned)
        first, last = first or starts, stops

    def cap(at, way, side):
        """From one side of the band to the other around its end; way points out of the band."""
        out = np.array([-way[1], way[0]]) * half * side
        return ('line', at - out, at + out) if ends == 'flat' else ('arc', at - out, at + way * half, at + out)
    back = [(piece[0], *reversed(piece[1:])) for piece in reversed(sides[1.])]
    outline = sides[-1.] + [cap(last[0], last[1], 1.)] + back + [cap(first[0], -first[1], 1.)]
    # Neighbours share the same numbers.
    closed = []
    for k, piece in enumerate(outline):
        following = outline[(k + 1) % len(outline)]
        closed.append((piece[0], *(tuple(float(v) for v in p) for p in piece[1:-1]), tuple(float(v) for v in following[1])))
    return closed


def frame_of(model, name, host, points, direction):
    """(outward normal, way into the host) of the flat face the path lies on."""
    points = [np.asarray(p, float) for p in points]
    if direction is None:
        found = []
        for k, (a, b) in enumerate(zip(points, points[1:])):
            try:
                at = model.on_surface(host, tuple(float(v) for v in (a + b) / 2.))
            except ProgramError as exc:
                if exc.code != 'SURFACE_POINT_ON_EDGE':
                    raise
                continue
            found.append((float(np.linalg.norm(np.asarray(at.origin) - (a + b) / 2.)), k, np.asarray(at.normal, float)))
        if not found or min(found, key=lambda item: item[:2])[0] > ON_SURFACE_MM:
            off = f' (the nearest run lies {min(item[0] for item in found):.3g} mm off it)' if found else ''
            _refuse('CHANNEL_OFF_SURFACE', name, f'the points do not lie on a face of {host}{off}: put them on the face '
                    'the channel opens to, or give direction, the way from the points into the body', host=host)
        normal = min(found, key=lambda item: item[:2])[2]
    else:
        way = np.asarray(direction, float)
        if not np.linalg.norm(way) > 1e-9:
            _refuse('INVALID_RECIPE', name, 'direction is a vector of three numbers, not all zero')
        normal = -way / np.linalg.norm(way)
    offsets = [float((p - points[0]) @ normal) for p in points]
    spread = max(offsets) - min(offsets)
    if spread > FLAT_MM:
        far = int(np.argmax(np.abs(offsets)))
        _refuse('CHANNEL_NOT_FLAT', name, f'the points lie up to {spread:.3g} mm off one plane (point {far + 1}): a '
                'channel is cut into a flat face. Over a curved face take model.pipe, half sunk into the surface, as the '
                'cutter of a difference', point=far + 1, off_mm=round(spread, 4))
    normal = np.where(np.abs(normal) < 1e-12, 0., normal)
    return normal, -normal


def make(model, name, host, points, width, depth, direction, bend_radius, ends, min_wall):
    """The nodes of model.channel: a plane on the face, the outline of the band and the cut."""
    from .shape_program import scalar, vector
    numbers = [[float(scalar(v).evaluate(model.values)) for v in vector(p)] for p in points]
    wide = float(scalar(width).evaluate(model.values))
    if not wide > 0 or not float(scalar(depth).evaluate(model.values)) > 0:
        _refuse('INVALID_NUMBER', name, 'width and depth are above 0')
    if ends not in ('round', 'flat'):
        _refuse('INVALID_RECIPE', name, "ends is 'round' or 'flat'")
    if math.dist(numbers[0], numbers[-1]) < 1e-6 and len(numbers) > 2:
        _refuse('INVALID_RECIPE', name, 'the path ends where it starts: a ring is a model.outline of two loops, cut with '
                'model.extrude')
    wall = 0. if min_wall is None else float(scalar(min_wall).evaluate(model.values))
    if not 0 <= wall <= 50:
        _refuse('INVALID_NUMBER', name, 'min_wall is 0 (no check) to 50 mm')
    normal, into = frame_of(model, name, host, numbers, direction)
    x_dir = np.asarray(numbers[1]) - np.asarray(numbers[0])
    x_dir = x_dir - (x_dir @ normal) * normal
    if np.linalg.norm(x_dir) < 1e-9:
        _refuse('DEGENERATE_PATH', name, 'points 1 and 2 coincide', point=1)
    x_dir = x_dir / np.linalg.norm(x_dir)
    y_dir = np.cross(normal, x_dir)
    flat = [(float((np.asarray(p) - numbers[0]) @ x_dir), float((np.asarray(p) - numbers[0]) @ y_dir)) for p in numbers]
    if bend_radius is None:
        bend = fitting_bend(flat, wide)
        if bend < wide / 2. - 1e-9:
            _refuse('CHANNEL_BEND_TOO_TIGHT', name, f'its corners leave room for bends of {bend:.3g} mm, half the width is '
                    f'{wide / 2.:g} mm: move the corners apart or make the channel narrower', bend_radius=round(bend, 4))
    else:
        bend = float(scalar(bend_radius).evaluate(model.values))
        if bend < wide / 2. - 1e-9:
            _refuse('CHANNEL_BEND_TOO_TIGHT', name, f'bend_radius {bend:g} is less than half the width {wide / 2.:g}: the '
                    'inner side of a corner would fold', bend_radius=bend)
    plane = model.plane(name + '_Plane', origin=tuple(numbers[0]), normal=tuple(float(v) for v in normal),
                        x_dir=tuple(float(v) for v in x_dir))
    outline = model.outline(name + '_Outline', plane, band(name, flat, wide, bend, ends), coords='plane')
    result = model.extrude(name, outline, depth=depth, operation='cut', direction=tuple(float(v) for v in into),
                           scope=[host])
    return result, {'into': [float(v) for v in into], 'bend_radius_mm': round(bend, 6),
                    **({'min_wall_mm': wall} if wall else {})}


def walls(program, drafted):
    """WALL_TOO_THIN: less than min_wall of material beside or under a channel, on the body it ends up in."""
    from .print_measures import Rays, thin_walls
    from .shape_solids import mesh_arrays
    wanted = [item for item in program.get('recipes') or [] if item['kind'] == 'channel' and item.get('min_wall_mm')]
    owners, lines = (getattr(drafted, 'meta', None) or {}).get('owners') or {}, program.get('component_lines') or {}
    found, measured = [], {}
    for recipe in wanted:
        name = body = recipe['name']
        seen = set()
        while (drafted.get(body) or {}).get('consumed_by') and body not in seen:
            seen.add(body)
            body = drafted[body]['consumed_by']
        solid = (drafted.get(body) or {}).get('solid')
        if solid is None or solid.is_empty():
            continue
        if body not in measured:
            vertices, triangles, origins = mesh_arrays(solid)
            measured[body] = Rays(vertices[triangles]), origins
        rays, origins = measured[body]
        mine = [number for number, owner in owners.items() if owner == name]
        facets = np.flatnonzero(np.isin(origins[rays.kept], mine))
        if not len(facets):
            continue
        limit = recipe['min_wall_mm']
        spots = [spot for spot in thin_walls(rays, limit, body=body, facets=facets)['spots'] if 'wedge_deg' not in spot]
        for spot in spots[:2]:
            found.append({
                'code': 'WALL_TOO_THIN', 'component': name, 'body': body,
                **({'line': lines[name]} if lines.get(name) else {}),
                **{key: spot[key] for key in ('thickness_mm', 'area_mm2', 'at_mm', 'across')}, 'min_wall_mm': limit,
                **({'estimated': True} if drafted[body].get('estimated') else {}),
                'message': f"the channel {name} leaves a wall of {spot['thickness_mm']:g} mm at {tuple(spot['at_mm'])}" +
                           (f' of {body}' if body != name else '') + f', less than its min_wall of {limit:g} mm'})
    return found
