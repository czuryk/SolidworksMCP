"""A loft through outlines, and the drafted extrude that keeps the radius of its corners.
COM-free: the constructors, the plan of the node loft_outlines and its draft.

Segment k of one outline is joined with segment k of the next one, counted from the first point of each: the rule of
model.loft for polygons. SolidWorks left to itself chooses the corners it joins, so the build names the first point
of every section and compares the edges of the body with the corners afterwards. A circle has no corners: it is drawn as
arcs that end where the corners of its neighbour point to.
"""

from __future__ import annotations

import math

import numpy as np

from .shape_constructors import node_of, numbers, refuse

ACROSS_STEPS = 12            # draft steps between two sections, where the sides are not flat
SPLINE_SAMPLES = 512         # at most this many along one spline segment
LEAST_ARC_DEG = 1.           # a circle is cut into equal arcs when the corners of its neighbour point closer together
QUARTERS = tuple(math.radians(v) for v in (0, 90, 180, 270))
TANGENT_DEG = .5             # an arc rounds a corner when it meets both sides this smoothly


# ---------------------------------------------------------------------------------------------
# Constructor
# ---------------------------------------------------------------------------------------------

def loft(model, name, outlines, spans):
    """A body through outlines on their planes: the node loft_outlines, or one per span and their union."""
    from .shape_program import MAX_STATIONS, identifier
    identifier(name)
    if not 2 <= len(outlines) <= MAX_STATIONS:
        refuse('INVALID_SECTIONS', f"loft '{name}' takes 2 to {MAX_STATIONS} outlines", component=name)
    keys = _own_sections(model, name, outlines)
    _arcs_for_circles(model, name, keys)
    if spans == 'smooth' or len(keys) == 2:
        return _node(model, name, keys)
    made = []
    for number, (first, second) in enumerate(zip(keys, keys[1:]), start=1):
        if number > 1:
            first = model._copy_outline(first, f'{name}_Section{number}')
        made.append(_node(model, f'{name}_Span{number}', [first, second]))
    return model.combine(name, made, operation='union')


def _node(model, name, keys):
    result = model._add(name, 'loft_outlines', seeds=list(keys), roles={'profiles': list(range(len(keys)))})
    model._consumed.update(dict.fromkeys(keys, name))
    return result


def _own_sections(model, name, outlines):
    """The outlines of the sections, each of them this loft's own: one that another feature uses is copied."""
    keys = []
    for number, outline in enumerate(outlines, start=1):
        key = getattr(outline, 'name', outline)
        used = key in keys or any(key in (node['geometry'].get('seeds') or []) for node in model.nodes)
        if not used:
            key = model._seeds([outline], output='outline', argument='sections')[0]
        elif model._outputs.get(key) == 'outline':
            key = model._copy_outline(key, f'{name}_Outline{number}')
        else:
            model._seeds([outline], output='outline', argument='sections')
        keys.append(key)
    for number, key in enumerate(keys, start=1):
        loops = len(outline_plan(model, key)['polygons'])
        if loops != 1:
            refuse('INVALID_SECTIONS', f"loft '{name}', section {number}: {key} has {loops} loops; a section has one. Loft the "
                   'holes on their own and cut them out', component=name, station=number, outline=key)
    return keys


def outline_plan(model, key):
    """The plan of an outline at the values the parameters have now."""
    from .shape_freeform import STANDARD_PLANES, plan_freeform
    from .shape_program import resolve
    g, planned = resolve(node_of(model, key)['geometry'], model.values), {}
    if g.get('plane') not in STANDARD_PLANES:
        plane = g['seeds'][0]
        planned[plane] = plan_freeform('plane', plane, resolve(node_of(model, plane)['geometry'], model.values), {})
    return plan_freeform('outline', key, g, planned)


def _corners(plan):
    """Where the segments of a section start, in model mm; none for a circle."""
    return [item['points'][0] for item in plan['loops'][0]] if plan['loops'][0][0]['kind'] != 'circle' else []


def _arcs_for_circles(model, name, keys):
    """Draw the circles among the sections as arcs: as many as the neighbour has segments, their ends where its corners
    point to; circles alone become quarters."""
    plans = [outline_plan(model, key) for key in keys]
    round_ones = [not _corners(plan) for plan in plans]
    if not any(round_ones):
        return
    known = [k for k, is_round in enumerate(round_ones) if not is_round]
    if known and len(_corners(plans[known[0]])) < 2:
        refuse('SECTION_SEGMENTS', f"loft '{name}': a circle and a closed spline have no corners to join by; draw both as closed "
               'splines through the same number of points', component=name)
    if not known:
        _draw_arcs(model, keys[0], plans[0], QUARTERS)
        plans[0], known = outline_plan(model, keys[0]), [0]
    # From the sections with corners outward, so that every circle follows the one beside it.
    for k in list(range(known[0] - 1, -1, -1)) + list(range(known[0] + 1, len(keys))):
        if round_ones[k] and k not in known:
            beside = k + 1 if k < known[0] else k - 1
            _draw_arcs(model, keys[k], plans[k], _directions(plans[k], plans[beside]))
            plans[k] = outline_plan(model, keys[k])


def _directions(circle, beside):
    """The angles in the plane of a circle its arcs end at: where the corners of the section beside it lie from the
    middle of that section, or evenly from the first of them when they do not go round in order."""
    from .shape_freeform import to_plane
    from .shape_sweeps import _area
    corners = np.array([to_plane(circle['frame'], p)[:2] for p in _corners(beside)])
    ring = np.array([to_plane(circle['frame'], p)[:2] for p in section_rows([beside])[0]])
    area, middle = _area(ring)
    angles = np.arctan2(corners[:, 1] - middle[1], corners[:, 0] - middle[0])
    sense, count = (1. if area > 0 else -1.), len(angles)
    gaps = (np.roll(angles, -1) - angles) * sense % (2 * math.pi)
    if abs(gaps.sum() - 2 * math.pi) > 1e-6 or gaps.min() < math.radians(LEAST_ARC_DEG):
        return [float(angles[0] + sense * 2 * math.pi * k / count) for k in range(count)]
    return [float(angles[0] + sense * v) for v in np.r_[0., np.cumsum(gaps)[:-1]]]


def _draw_arcs(model, key, plan, angles):
    """The circle of an outline node as arcs between angles in its plane; the centre and the radius stay expressions."""
    node, frame = node_of(model, key), plan['frame']
    circle = node['geometry']['segments'][0]
    flat = node['geometry'].get('coords', 'plane') == 'plane'

    def at(angle):
        u, v = math.cos(angle), math.sin(angle)
        way = (u, v) if flat else tuple(u * x + v * y for x, y in zip(frame['x_axis'], frame['y_axis']))
        return tuple(c + circle['radius'] * w for c, w in zip(circle['center'], way))
    turn = 1. if len(angles) < 2 or (angles[1] - angles[0]) > 0 else -1.
    ends = [at(angle) for angle in angles]
    middles = [at(a + (b - a) / 2) for a, b in zip(angles, list(angles[1:]) + [angles[0] + turn * 2 * math.pi])]
    node['geometry']['segments'] = [{'kind': 'arc', 'points': [a, m, b]}
                                    for a, m, b in zip(ends, middles, ends[1:] + ends[:1])]


# ---------------------------------------------------------------------------------------------
# Plan and draft
# ---------------------------------------------------------------------------------------------

def plan_loft(name, g, planned):
    """The native definition of a loft through outlines: {'profiles', 'starts', 'corners', 'volume_mm3'}."""
    keys = [g['seeds'][i] for i in g['roles']['profiles']]
    outlines = [planned[key] for key in keys]
    counts = [len(outline['loops'][0]) for outline in outlines]
    if len(set(counts)) > 1:
        k = next(k for k, count in enumerate(counts) if count != counts[0])
        refuse('SECTION_SEGMENTS', f"loft '{name}': {keys[0]} has {counts[0]} segments and {keys[k]} {counts[k]}; segment k of one "
               'section is joined with segment k of the next, so all have the same number. Cut a line or an arc into '
               'two, or round both sections alike', component=name, segments=dict(zip(keys, counts)))
    rows = section_rows(outlines)
    ways = [_newell(row) for row in rows]
    for k, (first, second) in enumerate(zip(ways, ways[1:]), start=1):
        if float(first @ second) <= 0:
            refuse('SECTION_REVERSED', f"loft '{name}': {keys[k]} runs round the other way than {keys[k - 1]}: give its segments in "
                   'the other order (or put a section between them when its plane is turned by more than 90 degrees)',
                   component=name, station=k + 1, outline=keys[k])
        apart = rows[k] - rows[k - 1].mean(axis=0)
        if float(np.abs(apart @ (first / np.linalg.norm(first))).max()) < 1e-6:
            refuse('INVALID_SECTIONS', f"loft '{name}': {keys[k - 1]} and {keys[k]} lie in one plane", component=name,
                   station=k + 1, outline=keys[k])
    corners = [_corners(outline) for outline in outlines]
    points, faces = _loft_mesh(outlines, rows)
    triangles = points[faces]
    volume = float(np.einsum('ij,ij->', triangles[:, 0], np.cross(triangles[:, 1], triangles[:, 2]))) / 6.
    return {'profiles': keys, 'starts': [corner[0] for corner in corners], 'corners': corners, 'volume_mm3': abs(volume)}


def _newell(points):
    after = np.roll(points, -1, axis=0)
    return np.cross(points, after).sum(axis=0) / 2 if len(points) > 2 else np.zeros(3)


def section_rows(outlines):
    """The sections as rows of model points: segment k is cut into as many steps in every section as the section that
    needs the most, so column j of one row is joined with column j of the next."""
    rows = [[] for _ in outlines]
    for items in zip(*(outline['loops'][0] for outline in outlines)):
        steps = max(_steps(item) for item in items)
        if steps == 1 and len(items) > 1:
            runs = [np.subtract(*reversed(item['points'])) for item in items]
            if any(np.linalg.norm(np.cross(a, b)) > 1e-9 * np.linalg.norm(a) * np.linalg.norm(b)
                   for a, b in zip(runs, runs[1:])):
                steps = ACROSS_STEPS           # two lines that turn against each other span a twisted side
        shares = np.arange(steps) / steps
        for row, item in zip(rows, items):
            row.append(_along(item, shares))
    return [np.vstack(row) for row in rows]


def _steps(item):
    from .shape_freeform import ARC_SEGMENTS, spline_steps
    if item['kind'] == 'line':
        return 1
    if item['kind'] == 'arc':
        return max(4, math.ceil(_circle(*item['points'])[2] / (2 * math.pi) * ARC_SEGMENTS - 1e-9))
    if item['kind'] == 'circle':
        return ARC_SEGMENTS
    spans = len(item['points']) - (0 if item.get('closed') else 1)
    return min(SPLINE_SAMPLES, spans * spline_steps(len(item['points']), bool(item.get('closed'))))


def _circle(a, m, b):
    """(centre, unit axis, sweep in radians) of the arc from a through m to b, counter-clockwise about its axis."""
    a, m, b = (np.asarray(p, float) for p in (a, m, b))
    ab, ac = m - a, b - a
    axis = np.cross(ab, ac)
    square = float(axis @ axis)
    centre = a + (np.cross(axis, ab) * float(ac @ ac) + np.cross(ac, axis) * float(ab @ ab)) / (2 * square)
    axis = axis / math.sqrt(square)
    arm, last = a - centre, b - centre
    return centre, axis, math.atan2(float(np.cross(arm, last) @ axis), float(arm @ last)) % (2 * math.pi)


def _along(item, shares):
    """Model points of a segment at shares of it: of the length of a line, of the angle of an arc, of the chord-length
    parameter of a spline."""
    shares = np.asarray(shares, float)
    if item['kind'] == 'line':
        a, b = (np.asarray(p, float) for p in item['points'])
        return a + (b - a) * shares[:, None]
    if item['kind'] == 'arc':
        centre, axis, sweep = _circle(*item['points'])
        arm = np.asarray(item['points'][0], float) - centre
        return centre + np.cos(sweep * shares)[:, None] * arm + np.sin(sweep * shares)[:, None] * np.cross(axis, arm)
    from .shape_freeform import SPLINE_STEPS, spline_array
    points, closed = np.asarray(item['points'], float), bool(item.get('closed'))
    dense = np.array(spline_array(points, closed, SPLINE_STEPS))
    if closed:
        dense, points = np.vstack([dense, dense[:1]]), np.vstack([points, points[:1]])
    knots = np.r_[0., np.cumsum(np.linalg.norm(np.diff(points, axis=0), axis=1))]
    at = np.concatenate([np.linspace(a, b, SPLINE_STEPS, endpoint=False) for a, b in zip(knots, knots[1:])] + [knots[-1:]])
    return np.column_stack([np.interp(shares * knots[-1], at, dense[:, i]) for i in range(3)])


def _between(rows):
    """The rows of a loft with the rows between them: straight between two sections, a natural cubic through more."""
    from .shape_freeform import spline_array
    grid = np.stack(rows)
    if len(rows) > 2:
        return np.stack([spline_array([tuple(p) for p in grid[:, j]], False, ACROSS_STEPS, min_chord=1e-9)
                         for j in range(grid.shape[1])], axis=1)
    first, second = rows
    across, after = second - first, np.roll(second, -1, axis=0) - np.roll(first, -1, axis=0)
    along = np.roll(first, -1, axis=0) - first
    twist = np.abs(np.einsum('ij,ij->i', np.cross(across, along), after))
    size = np.linalg.norm(across, axis=1) * np.linalg.norm(along, axis=1) * np.linalg.norm(after, axis=1)
    if float((twist - 1e-9 * size).max()) <= 1e-12:
        return grid                            # flat sides need no rows between
    shares = np.linspace(0., 1., ACROSS_STEPS + 1)[:, None, None]
    return first + (second - first) * shares


def _loft_mesh(outlines, rows):
    """(points, faces) of the closed mesh of a loft, wound outward."""
    from .shape_sweeps import ring_faces
    grid = _between(rows)
    travel = [rows[1].mean(axis=0) - rows[0].mean(axis=0), rows[-1].mean(axis=0) - rows[-2].mean(axis=0)]
    if float(_newell(rows[0]) @ travel[0]) < 0:
        grid = grid[:, ::-1]
    flats = []
    for outline, ring, way in ((outlines[0], grid[0], travel[0]), (outlines[-1], grid[-1], travel[1])):
        frame = outline['frame']
        at = ring - np.asarray(frame['origin'], float)
        flat = np.column_stack([at @ np.asarray(frame['x_axis'], float), at @ np.asarray(frame['y_axis'], float)])
        flats.append(flat if float(np.asarray(frame['normal'], float) @ way) > 0 else flat * (1., -1.))
    return ring_faces(grid, flats[0], False, flats[1])


def lofted(made, plans):
    """The draft body of a loft through outlines, or None when its mesh does not close."""
    from .shape_sweeps import mesh_solid
    outlines = [plans[key] for key in made['profiles']]
    return mesh_solid(*_loft_mesh(outlines, section_rows(outlines)))


def loft_pieces(made, plans):
    rows = section_rows([plans[key] for key in made['profiles']])
    grid = _between(rows)
    return [np.vstack(two) for two in zip(grid, grid[1:])]


# ---------------------------------------------------------------------------------------------
# A drafted extrude that keeps its corner radii
# ---------------------------------------------------------------------------------------------

def tapered(model, name, outline, *, operation, direction, depth, draft, scope, expected_bodies):
    """extrude(draft=, keep_radius=True): a loft from the outline to the one its sides reach at the depth, with corners of
    the same radius, and a combine for a cut or a join."""
    from .shape_freeform import outline_segments, scale
    from .shape_program import identifier
    identifier(name)
    where = f"extrude '{name}'"
    items = [] if scope is None else [scope] if isinstance(scope, str) or not isinstance(scope, (list, tuple)) else list(scope)
    if (operation == 'new') == bool(items) or operation == 'join' and len(items) != 1:
        refuse('INVALID_SCOPE', f"{where}: a new extrude takes no scope, a cut the bodies it cuts, a join the one body it merges "
               'with', component=name)
    if depth is None or draft is None:
        refuse('INVALID_EXTRUDE', f'{where}: keep_radius goes with draft=(angle_deg, side) and a depth', component=name)
    key = model._own_outline(outline, name, 'profile')
    plan = outline_plan(model, key)
    frame = plan['frame']
    into = frame['normal'] if direction is None else model._recipe_side('extrude', name, key, direction)[2]
    if len(plan['polygons']) != 1:
        refuse('INVALID_DRAFT', f'{where}: keep_radius takes an outline of one loop; {key} has {len(plan["polygons"])}',
               component=name, outline=key)
    length, angle = numbers(model, depth), numbers(model, draft[0])
    if not length > 0 or not 0 < angle < 90:
        refuse('INVALID_DRAFT', f'{where}: a drafted extrude has a positive depth and an angle between 0 and 90 degrees (got '
               f'{length:g} mm and {angle:g})', component=name)
    from .shape_program import resolve
    segments = outline_segments(resolve(node_of(model, key)['geometry'], model.values), frame, key)
    grown = math.tan(math.radians(angle)) * length * (1. if draft[1] == 'outward' else -1.)
    moved = moved_sides(segments, grown, where, name)
    plane = model.plane(name + '_End', origin=tuple(o + v for o, v in zip(frame['origin'], scale(into, length))),
                        normal=frame['normal'], x_dir=frame['x_axis'])
    end = model.outline(name + '_EndOutline', plane, moved)
    if operation == 'new':
        return _node(model, name, [key, end.name])
    tool = _node(model, name + '_Tool', [key, end.name])
    if operation == 'join':
        return model.combine(name, [*items, tool], operation='union')
    return model.combine(name, [*items, tool], operation='difference', targets=len(items),
                         expected_bodies=expected_bodies or len(items))


def moved_sides(segments, by, where, name):
    """The segments of an outline of straight sides, sharp or rounded where they meet, every side moved by mm outward (inward
    when negative) and every radius as it was: ('line', a, b) and ('arc', a, middle, b) in the order given."""
    from .shape_freeform import _arc_circle, outline_loops
    loop = outline_loops(segments, name)[0]
    items = loop['segments']
    if any(item['kind'] not in ('line', 'arc') for item in items):
        refuse('INVALID_DRAFT', f'{where}: keep_radius takes an outline of straight sides and arcs that round their corners',
               component=name)
    polygon = np.asarray(loop['polygon'], float)
    after = np.roll(polygon, -1, axis=0)
    sense = 1. if float((polygon[:, 0] * after[:, 1] - after[:, 0] * polygon[:, 1]).sum()) > 0 else -1.
    count = len(items)
    runs, places = {}, {}
    for k, item in enumerate(items):
        if item['kind'] == 'line':
            a, b = (np.asarray(p, float) for p in item['points'])
            runs[k] = (b - a) / np.linalg.norm(b - a)
            places[k] = a + by * sense * np.array([runs[k][1], -runs[k][0]])
    # Where every side starts and ends after the move, and the arc between it and the next one.
    starts, ends, result = {}, {}, [None] * count
    for k in runs:
        arc = (k + 1) % count if items[(k + 1) % count]['kind'] == 'arc' else None
        following = (k + (1 if arc is None else 2)) % count
        if following not in runs:
            refuse('INVALID_DRAFT', f'{where}: segment {items[following]["index"]} is an arc beside another arc; keep_radius takes '
                   'straight sides with an arc between two of them at most', component=name)
        a, b = runs[k], runs[following]
        turn = float(a[0] * b[1] - a[1] * b[0])
        if abs(turn) < 1e-6:
            if arc is not None or float(a @ b) < 0:
                refuse('INVALID_DRAFT', f'{where}: the sides beside segment {items[k]["index"]} run beside each other; a round end '
                       'has no radius to keep', component=name)
            corner = places[following]
        else:
            to = places[following] - places[k]
            corner = places[k] + a * float(to[0] * b[1] - to[1] * b[0]) / turn
        ends[k] = starts[following] = corner
        if arc is None:
            continue
        points = [np.asarray(p, float) for p in items[arc]['points']]
        (cu, cv), radius = _arc_circle(*items[arc]['points'])
        way = 1. if turn > 0 else -1.
        for at, run in ((points[0], a), (points[2], b)):
            tangent = way * np.array([-(at[1] - cv), at[0] - cu]) / radius
            if float(tangent @ run) < math.cos(math.radians(TANGENT_DEG)):
                refuse('INVALID_DRAFT', f'{where}: segment {items[arc]["index"]} does not meet the sides beside it smoothly; '
                       'keep_radius takes corners rounded by a tangent arc', component=name)
        reach = radius * math.tan(math.atan2(abs(turn), float(a @ b)) / 2)
        first, last = corner - a * reach, corner + b * reach
        centre = first + radius * way * np.array([-a[1], a[0]])
        middle = centre + radius * (corner - centre) / np.linalg.norm(corner - centre)
        ends[k], starts[following] = first, last
        result[arc] = ('arc', first, middle, last)
    for k, run in runs.items():
        if float((ends[k] - starts[k]) @ run) < 1e-6:
            refuse('DRAFT_ANGLE_CLOSES_EDGES', f'{where}: side {items[k]["index"]} closes up before the end: a smaller angle or depth, '
                   'or smaller radii beside it', component=name, segment=items[k]['index'])
        result[k] = ('line', starts[k], ends[k])
    # Neighbours share their corner to the last bit.
    return [(kind, *(tuple(float(v) for v in p) for p in points)) for kind, *points in result]
