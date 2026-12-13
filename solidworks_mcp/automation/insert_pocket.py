"""insert_and_pocket: an insert cut out of a copy of a host along an outline down to a floor, and the pocket it sits in
with a clearance, for 3D-print preparation; insert_fit checks the pair.

The car body agent made its first print insert, the upper grille, in 38.9 minutes with 10 errors and its own
insert_lib.py: a tool prism from an outline up to a floor skin, the insert as a copy of the body intersected with the
tool, the pocket as the outline offset by the clearance down to the same skin (the insert rests on the floor, the walls
get the clearance), the outline inset by 0.03 mm once every Boolean failed because the tool walls ran along a split line
of the body (kernel error 1058). This is that recipe built from the helpers that exist: outline, extrude_checked,
copy_body, combine (keep_name, the R8 diagnosis) and the insertion check of inspect_model; the outline offsets come from
the GEOS worker create_multibody_insert uses (outline_offset).

Probed on SW2026 SP2.1 (13.12.2026) before it was written:
- a boss ends at a depth, at a sheet body of one or many faces (up to body), at a face of a sheet and at a plane, hidden
  or not (up to surface, the plane selected with mark 1); a cut ends at a depth, a face or a plane, never at a sheet body
  (up to body made no feature in every variant): both tools are bosses and the pocket is a subtraction;
- tools whose top lies on the host face (coplanar) intersect and subtract cleanly;
- a ray that starts inside a body meets an exit first;
- combine(keep_name=True) names the first body temporarily before its operation, so a host whose subtraction is deleted
  again carries the temporary name: a rollback gives the names back (keep_body_names).
"""

from __future__ import annotations

import math
import time

import numpy as np

from .com_utils import com_get, is_rpc_disconnect, typed
from .script_helpers import _context

MITRE_LIMIT = 3.0          # mitred corners, bevelled below about 39 degrees (the car body pocket: no tiny arcs)
OFF_PLANE_MM = 1e-3        # outline points farther from the plane are refused
CONTACT_MM = 1e-3          # a hit this close to its ray origin is contact, not a gap
GAP_TOLERANCE_MM = 0.002   # a wall gap this much under the clearance fails the check
OVERLAP_MM3 = 1e-3         # an intersection volume above this is an overlap
GRID_POINTS = 48           # points inside the outline whose rays choose the insertion direction
THICKNESS_RAYS = 300
WALL_RAYS = 400
WALL_COS = 0.05            # a triangle whose normal is this close to normal to the direction is a wall
TOP_COS = 0.2              # a triangle facing against the direction by more than this is the insert top
WALL_INSET_MM = 0.01       # rays measuring the insert height start this far inside its wall
OTHER_BODIES = 16          # other bodies near the insert measured for an overlap
INSERTION_SAMPLES = 1500
FLOOR_KINDS = ('depth', 'sheet', 'plane', 'offset')
CHORD_MM = 0.005           # an arc or a spline of the outline becomes points at most this far from it
SPLINE_STEPS = 24         # points per span of a spline outline (centripetal Catmull-Rom through its points)
FLOOR_RAYS = 96           # points inside and on the pocket outline whose rays pick the host faces of an offset floor


def _dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def _unit(vector):
    values = [float(v) for v in vector]
    length = math.sqrt(_dot(values, values))
    if len(values) != 3 or not math.isfinite(length) or length < 1e-12:
        raise ValueError('a direction is three numbers, not all zero')
    return [v / length for v in values]


def _is_point(value):
    return (isinstance(value, (list, tuple)) and len(value) == 3 and
            all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in value))


# ---------------------------------------------------------------------------------------------
# Arguments
# ---------------------------------------------------------------------------------------------

def _sub3(a, b):
    return [x - y for x, y in zip(a, b)]


def _cross3(a, b):
    return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]


def arc_through(a, mid, b, chord_mm=CHORD_MM):
    """Points from a through mid to b on the circle through the three (model mm), at most chord_mm off the arc."""
    a, mid, b = ([float(v) for v in p] for p in (a, mid, b))
    u, v = _sub3(mid, a), _sub3(b, a)
    w = _cross3(u, v)
    ww = _dot(w, w)
    if ww < 1e-18:
        raise ValueError('an arc needs three points that are not on one line')
    uu, vv = _dot(u, u), _dot(v, v)
    offset = [(uu * x - vv * y) / (2 * ww) for x, y in zip(_cross3(v, w), _cross3(u, w))]
    center = [a[i] + offset[i] for i in range(3)]
    radius = math.dist(center, a)
    e1 = [c / radius for c in _sub3(a, center)]
    normal = _unit(w)
    e2 = _cross3(normal, e1)

    def angle(point):
        rel = _sub3(point, center)
        return math.atan2(_dot(rel, e2), _dot(rel, e1)) % (2 * math.pi)
    turn_mid, turn_end = angle(mid), angle(b)
    sweep = turn_end if turn_mid <= turn_end else turn_end - 2 * math.pi
    step = 2 * math.acos(max(-1., 1 - chord_mm / radius)) if chord_mm < radius else math.pi / 8
    count = max(4, int(math.ceil(abs(sweep) / max(step, 1e-9))))
    return [[center[i] + radius * (math.cos(sweep * k / count) * e1[i] + math.sin(sweep * k / count) * e2[i])
             for i in range(3)] for k in range(count + 1)]


def spline_through(points, steps=SPLINE_STEPS):
    """Points along a centripetal Catmull-Rom curve through points (model mm): close to the spline SolidWorks draws
    through them, not equal to it."""
    points = [[float(v) for v in p] for p in points]
    if len(points) < 2:
        raise ValueError('a spline needs two points or more')
    if len(points) == 2:
        return points
    padded = [_sub3([2 * v for v in points[0]], points[1])] + points + [_sub3([2 * v for v in points[-1]], points[-2])]
    result = [points[0]]
    for i in range(1, len(padded) - 2):
        p0, p1, p2, p3 = padded[i - 1], padded[i], padded[i + 1], padded[i + 2]
        t0 = 0.
        t1 = t0 + max(math.dist(p0, p1), 1e-9) ** .5
        t2 = t1 + max(math.dist(p1, p2), 1e-9) ** .5
        t3 = t2 + max(math.dist(p2, p3), 1e-9) ** .5
        for k in range(1, steps + 1):
            t = t1 + (t2 - t1) * k / steps
            a1 = [((t1 - t) * x + (t - t0) * y) / (t1 - t0) for x, y in zip(p0, p1)]
            a2 = [((t2 - t) * x + (t - t1) * y) / (t2 - t1) for x, y in zip(p1, p2)]
            a3 = [((t3 - t) * x + (t - t2) * y) / (t3 - t2) for x, y in zip(p2, p3)]
            b1 = [((t2 - t) * x + (t - t0) * y) / (t2 - t0) for x, y in zip(a1, a2)]
            b2 = [((t3 - t) * x + (t - t1) * y) / (t3 - t1) for x, y in zip(a2, a3)]
            result.append([((t2 - t) * x + (t - t1) * y) / (t2 - t1) for x, y in zip(b1, b2)])
    return result


SEGMENT_KEYS = ('line', 'arc', 'spline')


def sample_segments(loop):
    """One closed polygon (model mm) of a loop of segments as outline() takes them: {'line': [a, b]},
    {'arc': [a, mid, b]}, {'spline': [points]}, each starting where the one before ends (F8 gap of 6.46.0rc17: an
    outline of arcs and splines). (points, facts)."""
    points, kinds = [], {}
    for index, segment in enumerate(loop):
        if not isinstance(segment, dict) or len(segment) != 1 or next(iter(segment)) not in SEGMENT_KEYS:
            raise ValueError(f"outline segment {index} is {{'line': [a, b]}}, {{'arc': [a, mid, b]}} or "
                             "{'spline': [points]}")
        kind, value = next(iter(segment.items()))
        if not isinstance(value, (list, tuple)) or not all(_is_point(p) for p in value):
            raise ValueError(f'outline segment {index} ({kind}) has points [x, y, z] in model mm')
        if kind == 'line':
            if len(value) != 2:
                raise ValueError(f'outline segment {index}: a line has two points')
            run = [[float(v) for v in p] for p in value]
        elif kind == 'arc':
            if len(value) != 3:
                raise ValueError(f'outline segment {index}: an arc has three points (start, a middle point, end)')
            run = arc_through(*value)
        else:
            run = spline_through(value)
        if points and math.dist(points[-1], run[0]) > 1e-3:
            raise ValueError(f'outline segment {index} does not start where segment {index - 1} ends')
        points.extend(run[1:] if points else run)
        kinds[kind] = kinds.get(kind, 0) + 1
    if len(points) < 4 or math.dist(points[0], points[-1]) > 1e-3:
        raise ValueError('the outline segments do not close: the last one ends where the first begins')
    return points[:-1], {'segments': kinds, 'points': len(points) - 1, 'chord_mm': CHORD_MM,
                         **({'spline_note': 'splines as a centripetal Catmull-Rom curve through their points'}
                            if 'spline' in kinds else {})}


def is_segment_loop(item):
    return (isinstance(item, (list, tuple)) and bool(item) and all(isinstance(segment, dict) for segment in item)
            and any(next(iter(segment), None) in SEGMENT_KEYS for segment in item))


def outline_loop(outline):
    """('polygon', points) or ('circle', (center, radius)) of the outline argument (model mm): one closed polygon
    [[x, y, z], ...] (also as [[...]], the loops of outline()), {'circle': [center, radius]}, or one loop of segments
    [{'line': [a, b]} | {'arc': [a, mid, b]} | {'spline': [points]}, ...] sampled into a polygon (6.46.0rc25)."""
    item = outline
    if isinstance(item, (list, tuple)) and len(item) == 1 and is_segment_loop(item[0]):
        item = item[0]
    if is_segment_loop(item):
        points, _ = sample_segments(item)
        return 'polygon', points
    if isinstance(item, (list, tuple)) and len(item) == 1 and not _is_point(item[0]):
        item = item[0]
    if isinstance(item, (list, tuple)) and len(item) == 1 and isinstance(item[0], dict):
        item = item[0]
    if isinstance(item, dict):
        if set(item) != {'circle'} or len(item['circle']) != 2 or not _is_point(item['circle'][0]):
            raise ValueError("a round outline is {'circle': [[x, y, z], radius]}")
        center, radius = item['circle']
        if not float(radius) > 0:
            raise ValueError('the circle radius is above 0 mm')
        return 'circle', ([float(v) for v in center], float(radius))
    if isinstance(item, (list, tuple)) and len(item) >= 3 and all(_is_point(p) for p in item):
        points = [[float(v) for v in p] for p in item]
        if math.dist(points[0], points[-1]) < 1e-9:
            points = points[:-1]
        if len(points) >= 3:
            return 'polygon', points
    raise ValueError("outline is one closed polygon [[x, y, z], ...] in model mm on the plane, {'circle': [center, "
                     "radius]}, or one loop of segments [{'line': [a, b]}, {'arc': [a, mid, b]}, {'spline': [...]}]")


def floor_end(floor, doc=None):
    """(kind, value, the extrude_checked end of both tools) of floor: a depth in mm under the outline plane (a flat
    floor), a sheet body (the floor follows it) or a reference plane, by value or as {'depth' | 'sheet' | 'plane':
    value}; {'offset': d}: d mm under the host surface (the end is the offset sheet made later, None here)."""
    from .build_helpers import body
    from .extrude_checked import end_plane
    if isinstance(floor, dict):
        if len(floor) != 1 or next(iter(floor)) not in FLOOR_KINDS:
            raise ValueError("floor is a depth (mm), a sheet body name, a plane name, or {'depth' | 'sheet' | 'plane': "
                             'value}')
        kind, value = next(iter(floor.items()))
    elif isinstance(floor, (int, float)) and not isinstance(floor, bool):
        kind, value = 'depth', floor
    elif isinstance(floor, str):
        kind, value = ('sheet' if body(floor, 'sheet', doc) is not None else 'plane'), floor
    else:
        raise ValueError("floor is a depth (mm), a sheet body name, a plane name, or {'depth' | 'sheet' | 'plane': "
                         'value}')
    if kind == 'offset':
        value = float(value)
        if not (math.isfinite(value) and value > 0):
            raise ValueError('an offset floor lies above 0 mm under the host surface')
        return kind, value, None
    if kind == 'depth':
        value = float(value)
        if not (math.isfinite(value) and value > 0):
            raise ValueError('a floor depth is above 0 mm (under the outline plane, along the insertion direction)')
        return kind, value, {'type': 'blind', 'depth': value}
    if kind == 'sheet':
        if body(value, 'sheet', doc) is None:
            raise ValueError(f'No sheet body named {value!r} for the floor')
        return kind, value, {'type': 'up_to_body', 'body': value}
    try:
        end_plane(value, doc)
    except (LookupError, ValueError) as exc:
        raise ValueError(f'The floor {value!r} is no sheet body and no reference plane') from exc
    return kind, value, {'type': 'up_to_face', 'plane': value}


def feature_names(insert, pocket, extras, hosts=1):
    """The features the recipe makes, by role; with several hosts (6.46.0rc32) also the copies of both tools, the
    copy and common of every further host (the pieces of the insert) and one pocket per host (<pocket>_<k>: a plain
    <pocket><k> took the name Seat2 a second call wanted, found live)."""
    names = {'insert_outline': f'{insert}_Outline', 'pocket_outline': f'{pocket}_Outline',
             'insert_tool': f'{insert}_Tool', 'pocket_tool': f'{pocket}_Tool', 'copy': f'{insert}_Copy',
             'common': f'{insert}_Common', 'pocket': pocket}
    for k in range(2, hosts + 1):
        names.update({f'insert_tool_copy_{k}': f'{insert}_ToolCopy{k}', f'pocket_tool_copy_{k}': f'{pocket}_ToolCopy{k}',
                      f'copy_{k}': f'{insert}_Copy{k}', f'common_{k}': f'{insert}_Common{k}',
                      f'pocket_{k}': f'{pocket}_{k}'})
    if extras or hosts > 1:
        names['join'] = f'{insert}_Join'
    return names


def _solid(target, doc):
    from .build_helpers import _as_any_body, SOLID
    item = _as_any_body(target, doc)
    if int(com_get(typed(item, 'IBody2'), 'GetType', default=-1)) != SOLID:
        raise ValueError(f'{com_get(item, "Name")!r} is not a solid body')
    return item


# ---------------------------------------------------------------------------------------------
# The outline in its plane
# ---------------------------------------------------------------------------------------------

def to_plane(frame, points):
    """Model points (mm) as [a, b] along the plane's x and y axes; points off the plane are refused."""
    origin, x, y, normal = frame['origin'], frame['x'], frame['y'], frame['normal']
    flat, worst = [], 0.
    for point in points:
        r = [point[i] - origin[i] for i in range(3)]
        worst = max(worst, abs(_dot(r, normal)))
        flat.append([_dot(r, x), _dot(r, y)])
    if worst > OFF_PLANE_MM:
        raise ValueError(f"the outline lies up to {round(worst, 4)} mm off the plane {frame['name']}: give points on it")
    return flat


def to_model(frame, flat):
    origin, x, y = frame['origin'], frame['x'], frame['y']
    return [[round(origin[i] + a * x[i] + b * y[i], 9) for i in range(3)] for a, b in flat]


def ring_area(ring):
    """Signed area of a closed 2D ring (counter-clockwise positive)."""
    return .5 * sum(ring[i][0] * ring[(i + 1) % len(ring)][1] - ring[(i + 1) % len(ring)][0] * ring[i][1]
                    for i in range(len(ring)))


def inside(point, ring):
    """Whether a 2D point lies inside a ring (crossing count)."""
    x, y = point
    found = False
    for i in range(len(ring)):
        (x1, y1), (x2, y2) = ring[i], ring[(i + 1) % len(ring)]
        if (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
            found = not found
    return found


def inner_points(ring, count=GRID_POINTS):
    """About count 2D points spread inside a ring: a grid, and the middle of each edge moved a little inward."""
    area = ring_area(ring)
    if abs(area) < 1e-12:
        return []
    step = math.sqrt(abs(area) / count)
    xs, ys = [p[0] for p in ring], [p[1] for p in ring]
    points = []
    a = min(xs) + step / 2
    while a < max(xs):
        b = min(ys) + step / 2
        while b < max(ys):
            if inside((a, b), ring):
                points.append([a, b])
            b += step
        a += step
    sense = 1. if area > 0 else -1.
    margin = min(.02, step / 4)
    for i in range(len(ring)):
        (x1, y1), (x2, y2) = ring[i], ring[(i + 1) % len(ring)]
        length = math.hypot(x2 - x1, y2 - y1)
        if length < 4 * margin:
            continue
        # The left normal of an edge points inside a counter-clockwise ring.
        point = [(x1 + x2) / 2 - sense * (y2 - y1) / length * margin, (y1 + y2) / 2 + sense * (x2 - x1) / length * margin]
        if inside(point, ring):
            points.append(point)
    return points


def circle_ring(radius, count=64):
    return [[radius * math.cos(2 * math.pi * i / count), radius * math.sin(2 * math.pi * i / count)]
            for i in range(count)]


def outline_offsets(kind, shape, frame, inset, clearance):
    """{insert, pocket: one loop each for outline() (model points, or one circle segment), insert_ring: the insert
    outline in plane coordinates, areas}: the insert outline inset by inset, the pocket outline that one offset outward
    by clearance (mitred)."""
    from .outline_offset import offset_rings
    if kind == 'circle':
        center, radius = shape
        (a, b), = to_plane(frame, [center])
        inner = radius - inset
        if inner <= 0:
            raise ValueError('inset leaves no circle')
        return {'insert': [{'circle': [center, inner]}], 'pocket': [{'circle': [center, inner + clearance]}],
                'insert_ring': [[a + u, b + v] for u, v in circle_ring(inner)],
                'insert_area_mm2': round(math.pi * inner ** 2, 4),
                'pocket_area_mm2': round(math.pi * (inner + clearance) ** 2, 4)}
    flat = to_plane(frame, shape)
    rings = offset_rings(flat, [-inset, clearance], mitre_limit=MITRE_LIMIT)
    insert_ring = [list(p) for p in rings[0]['coordinates'][:-1]]
    pocket_ring = [list(p) for p in rings[1]['coordinates'][:-1]]
    return {'insert': to_model(frame, insert_ring), 'pocket': to_model(frame, pocket_ring), 'insert_ring': insert_ring, 'insert_area_mm2': round(rings[0]['area'], 4),
            'pocket_area_mm2': round(rings[1]['area'], 4)}


def choose_direction(frame, host, points, given, doc=None):
    """(direction from the outline plane into the host, share of the points whose rays reach it, refusal or None).
    Rays from points inside the outline along the plane normal both ways: the side where they enter the host. A ray
    that leaves the host first started inside it: the plane runs through the host there (PLANE_IN_HOST)."""
    from .script_helpers import ray_cast
    normal = frame['normal']
    if given is not None:
        wanted = _unit(given)
        cosine = _dot(wanted, normal)
        if abs(cosine) < .999:
            raise ValueError('direction runs along the normal of the outline plane: the tools are extruded from it')
        sides = [normal if cosine > 0 else [-v for v in normal]]
    else:
        sides = [normal, [-v for v in normal]]
    votes, started_inside = [], []
    for side in sides:
        hits = ray_cast(points, side, bodies=list(host) if isinstance(host, (list, tuple)) else [host], mode='first',
                        doc=doc)
        votes.append(sum(1 for hit in hits if hit is not None and hit['kind'] == 'enter'))
        started_inside += [point for point, hit in zip(points, hits)
                           if hit is not None and hit['kind'] == 'exit' and hit['distance'] > CONTACT_MM]
    if started_inside:
        return None, None, {'ok': False, 'reason': 'PLANE_IN_HOST', 'part_changed': False,
                            'at_mm': [[round(v, 3) for v in p] for p in started_inside[:4]],
                            'hint': 'the outline plane runs through the host inside the outline, so the insert top '
                                    'would be cut flat by it: put the plane on or outside the host surface'}
    chosen = [index for index, count in enumerate(votes) if count]
    if not chosen:
        return None, None, {'ok': False, 'reason': 'OUTLINE_MISSES_HOST', 'part_changed': False,
                            'hint': 'no ray from inside the outline along the plane normal reaches the host'}
    if len(chosen) > 1:
        return None, None, {'ok': False, 'reason': 'AMBIGUOUS_DIRECTION', 'part_changed': False,
                            'hint': 'the host lies on both sides of the outline plane: give direction= (from the '
                                    'plane into the host)'}
    side = sides[chosen[0]]
    return [round(v, 12) for v in side], round(votes[chosen[0]] / max(len(points), 1), 4), None


# ---------------------------------------------------------------------------------------------
# The recipe
# ---------------------------------------------------------------------------------------------

def _centroid(item):
    props = list(com_get(typed(item, 'IBody2'), 'GetMassProperties', 1.0) or [])
    return [float(v) * 1000. for v in props[:3]]


def rollback(doc, made, names_before):
    """Delete the features made, newest first, and give bodies their names back: (deleted cleanly, names kept)."""
    from .build_edges import _delete
    from .build_helpers import body_names_now, feature, keep_body_names
    deleted = True
    for name in reversed(made):
        item = feature(name, doc)
        if item is not None and not _delete(doc, item):
            deleted = False
    kept = keep_body_names(names_before, doc)
    return deleted and set(body_names_now(doc)) == set(names_before), kept


def insert_and_pocket(host, outline, plane, floor, clearance=0.10, inset=0.03, extra_bodies=(), names=None,
                      direction=None, min_wall_mm=None, keep_failed=False, hide=True, doc=None):
    """An insert cut out of a copy of host inside outline down to floor, and the pocket for it in host with clearance
    mm at the walls (the insert rests on the floor), for 3D printing (F8). mm.

    outline: one closed polygon [[x, y, z], ...] on plane (model mm) or {'circle': [center, r]}; plane: 'Front', 'Top',
    'Right' or a plane name, on or outside the host surface inside the outline (the insert top is the host surface).
    floor: a depth in mm under the plane (a flat floor), a sheet body (the floor follows it: one or many faces) or a
    plane, also as {'depth' | 'sheet' | 'plane': value}. inset (0.03) moves the insert outline inward so the tools do
    not run along edges or split lines of the host (kernel error 1058 on the car body); the pocket outline is the insert
    outline offset by clearance (mitred). extra_bodies join the insert whole (an emblem standing on a grille). host may
    also be a list of solid bodies the pocket runs through (6.46.0rc32: a panel split in two bodies): the insert is
    joined from one piece per host, every host gets its pocket (<pocket>, <pocket>_2, ...), and the checks run against
    all hosts; floor {'offset': d} takes one host. names {'insert': body, 'pocket': feature}: default <host>_Insert,
    <host>_Pocket. direction: from the plane into the host (default: the side of the plane where rays from the outline
    meet the host). 6.46.0rc25: outline may be one loop of segments [{'line': [a, b]}, {'arc': [a, mid, b]}, {'spline':
    [points]}] (sampled to 0.005 mm), and floor {'offset': d} lies d mm under the host surface (an offset sheet
    <insert>_Floor of the host faces under the outline, kept hidden: the tools end at it), so a curved insert has one
    thickness.

    Natively: two outline sketches, two bosses from the plane to the floor (the tools), a Move/Copy of host, the copy
    intersected with the insert tool, the extra bodies added, host minus the pocket tool; every combine keeps its
    body name. Then insert_fit: no new kernel faults, no overlap of insert and host, the insert slides out along
    direction (rays), the wall gaps against clearance, thickness of the insert, of the host under the floor and at
    the walls (against min_wall_mm when given). A step SolidWorks refuses rolls everything back (part_changed
    false); a failed check rolls back too unless keep_failed=True. Answer {ok, insert, pocket, host, direction,
    floor, volumes, features, checks, part_changed} or {ok: false, reason, step, ...}.
    """
    from .build_helpers import body, body_names_now, exists, faults, volume
    from .extrude_checked import plane_frame
    started = time.perf_counter()
    clearance, inset = float(clearance), float(inset)
    if not (math.isfinite(clearance) and clearance > 0):
        raise ValueError('clearance is the wall gap, above 0 mm')
    if not (math.isfinite(inset) and inset >= 0):
        raise ValueError('inset is 0 mm or more')
    if min_wall_mm is not None and not (isinstance(min_wall_mm, (int, float)) and min_wall_mm > 0):
        raise ValueError('min_wall_mm is above 0 mm, or None')
    automation, doc = _context(doc)
    host_list = list(host) if isinstance(host, (list, tuple)) else [host]
    if not host_list:
        raise ValueError('host is a solid body, or a list of the solid bodies the pocket runs through')
    host_items = [_solid(item, doc) for item in host_list]
    host_names = [str(com_get(item, 'Name')) for item in host_items]
    if len(set(host_names)) != len(host_names):
        raise ValueError('host names every body once')
    host_item, host_name = host_items[0], host_names[0]
    extras = [str(com_get(_solid(item, doc), 'Name')) for item in
              ([extra_bodies] if isinstance(extra_bodies, str) else list(extra_bodies or ()))]
    if set(host_names) & set(extras) or len(set(extras)) != len(extras):
        raise ValueError('extra_bodies are other bodies than the hosts, each once')
    kind, shape = outline_loop(outline)
    try:
        frame = plane_frame(plane, doc)
    except (LookupError, ValueError) as exc:
        raise ValueError(f'{plane!r} is not a reference plane') from exc
    floor_kind, floor_value, end = floor_end(floor, doc)
    if floor_kind == 'offset' and len(host_names) > 1:
        raise ValueError("floor {'offset': d} follows the faces of one host: give a depth, a sheet or a plane")
    given = dict(names or {})
    if set(given) - {'insert', 'pocket'}:
        raise ValueError("names is {'insert': body name, 'pocket': feature name}")
    insert_name = given.get('insert') or f'{host_name}_Insert'
    pocket_name = given.get('pocket') or f'{host_name}_Pocket'
    roles = feature_names(insert_name, pocket_name, extras, len(host_names))
    taken = [name for name in roles.values() if exists(name, doc)]
    if body(insert_name, 'any', doc) is not None:
        taken.append(insert_name)
    if taken:
        return {'ok': False, 'reason': 'NAME_TAKEN', 'taken': taken, 'part_changed': False}
    if floor_kind == 'offset':
        roles['floor'] = f'{insert_name}_Floor'
        if exists(roles['floor'], doc):
            return {'ok': False, 'reason': 'NAME_TAKEN', 'taken': [roles['floor']], 'part_changed': False}
    loops = outline_offsets(kind, shape, frame, inset, clearance)
    samples = to_model(frame, inner_points(loops['insert_ring']))
    if not samples:
        raise ValueError('the outline has no area')
    into, share, refusal = choose_direction(frame, host_items if len(host_items) > 1 else host_item, samples,
                                            direction, doc)
    if refusal:
        return refusal
    if len(host_items) > 1:
        # Every host must lie under the outline: a host no ray from it reaches would make an empty piece (found live:
        # NO_OVERLAP at common_2 after both tools were built).
        from .script_helpers import ray_cast
        missed = []
        for name, item in zip(host_names, host_items):
            hits = ray_cast(samples, into, bodies=[item], mode='first', doc=doc)
            if not any(hit is not None and hit['kind'] == 'enter' for hit in hits):
                missed.append(name)
        if missed:
            return {'ok': False, 'reason': 'HOST_NOT_UNDER_OUTLINE', 'hosts_missed': missed, 'part_changed': False,
                    'hint': 'no ray from inside the outline along the direction reaches these hosts: list only the '
                            'bodies the pocket runs through'}
    facts = {'insert': insert_name, 'pocket': pocket_name, 'host': host_name, 'direction': into,
             'floor': {floor_kind: floor_value}, 'clearance_mm': clearance, 'inset_mm': inset,
             'outline': {'kind': kind, 'points': len(shape) if kind == 'polygon' else None,
                         'insert_area_mm2': loops['insert_area_mm2'], 'pocket_area_mm2': loops['pocket_area_mm2'],
                         'on_host_share': share}}
    if len(host_names) > 1:
        facts['hosts'] = host_names
    made = []
    names_before = body_names_now(doc)
    host_faults = sum(faults(item, doc) for item in host_items)
    host_volumes = {name: volume(item, doc) for name, item in zip(host_names, host_items)}
    try:
        on_plane = plane if isinstance(plane, str) else frame['name']
        if floor_kind == 'offset':
            pocket = loops['pocket']
            if pocket and isinstance(pocket[0], dict):
                # A round pocket: points on its circle.
                center, radius = pocket[0]['circle']
                (a, b), = to_plane(frame, [center])
                pocket = to_model(frame, [[a + u, b + v] for u, v in circle_ring(radius, 32)])
            points = list(samples) + list(pocket)
            step = max(1, len(points) // FLOOR_RAYS)
            end, floor_facts = offset_floor(doc, host_name, points[::step], into, floor_value, roles['floor'], made)
            if end is None:
                deleted, kept = rollback(doc, made, names_before)
                return {**facts, **floor_facts, 'deleted': deleted, 'part_changed': not deleted,
                        **({'name_kept': kept} if kept else {}), 'elapsed_sec': round(time.perf_counter() - started, 3)}
            facts['floor'] = floor_facts
        built = _build(doc, facts, roles, loops, on_plane, frame, end, into, extras, made)
    except Exception as exc:
        if not is_rpc_disconnect(exc):
            rollback(doc, made, names_before)
        raise
    if not built['ok']:
        deleted, kept = rollback(doc, made, names_before)
        return {**facts, **built, 'deleted': deleted, 'part_changed': not deleted,
                **({'name_kept': kept} if kept else {}), 'elapsed_sec': round(time.perf_counter() - started, 3)}
    if hide:
        from .build_surfaces import _hide_features
        facts['hidden'] = _hide_features(doc, [roles['insert_outline'], roles['pocket_outline']])
    if floor_kind == 'offset':
        from .build_surfaces import hide as hide_items
        facts['floor']['hidden'] = hide_items([facts['floor']['sheet']], doc=doc).get('hidden')
    facts['volumes'] = {'insert_mm3': round(volume(insert_name, doc), 4),
                        'host_removed_mm3': round(sum(before - volume(name, doc) for name, before in
                                                      host_volumes.items()), 4),
                        'insert_tool_mm3': built['tools'][0], 'pocket_tool_mm3': built['tools'][1]}
    checks = insert_fit(insert_name, host_names if len(host_names) > 1 else host_name, into, clearance=clearance,
                        min_wall_mm=min_wall_mm, host_faults_before=host_faults, doc=doc)
    answer = {'ok': checks['passed'], **facts, 'features': list(made), 'checks': checks, 'part_changed': True}
    if not checks['passed']:
        answer.update(reason='CHECK_FAILED', failed=checks['failed'])
        if keep_failed:
            answer['undo'] = 'delete_features(' + repr(list(reversed(made))) + ') removes the result'
        else:
            deleted, kept = rollback(doc, made, names_before)
            answer.update(deleted=deleted, part_changed=not deleted, **({'name_kept': kept} if kept else {}),
                          hint='keep_failed=True keeps the result to look at')
    answer['elapsed_sec'] = round(time.perf_counter() - started, 3)
    return answer


def offset_floor(doc, host_name, points, into, depth, name, made):
    """The floor depth mm under the host surface (F8 gap of 6.46.0rc17: the floor follows a face of the host): the host
    faces that rays from points along into meet, offset by depth into the host (IModelDoc2.InsertOffsetSurface on the
    faces of the solid, as the surface patch of a shape program does), the side checked by a ray and the other side
    tried. The extrude end 'offset from surface' gave a flat end on a cylinder (probe of 6.46.0rc17), so the floor is
    a sheet and both tools end at it. (end, facts) or (None, failure)."""
    from .build_helpers import feature, rename_feature
    from .com_utils import create_select_data
    from .script_helpers import ray_cast
    automation, doc = _context(doc)

    def sheet_names():
        return {str(com_get(item, 'Name')) for item in automation._get_sheet_bodies(doc) or []}
    hits = ray_cast(points, into, bodies=[host_name], faces=True, doc=doc)
    faces, seen, reach = [], set(), []
    for hit in hits:
        if hit is None or hit.get('face') is None:
            continue
        reach.append(float(hit['distance']))
        key = hit.get('face_id') or id(hit['face'])
        if key not in seen:
            seen.add(key)
            faces.append(hit['face'])
    if not faces:
        return None, _failed('floor', 'FLOOR_NO_HOST_FACE', hint='no ray from the outline along the direction meets '
                             'the host: the outline must lie over the host')
    probe = next(i for i, hit in enumerate(hits) if hit is not None)
    sheets_before = sheet_names()
    model = typed(doc, 'IModelDoc2')
    from .build_edges import _delete
    for reverse in (True, False):
        doc.ClearSelection2(True)
        for index, face in enumerate(faces):
            if not typed(face, 'IEntity').Select4(index > 0, create_select_data(doc, 0)):
                doc.ClearSelection2(True)
                return None, _failed('floor', 'SELECTION_FAILED', hint='a host face under the outline could not be '
                                     'selected')
        count = int(com_get(doc, 'GetFeatureCount', default=0) or 0)
        model.InsertOffsetSurface(depth / 1000., reverse)
        doc.ClearSelection2(True)
        # Only a feature this call added is the offset (the review of 6.46.0rc25): when SolidWorks made none, the last
        # feature added is an older one, which must not be renamed or deleted.
        if int(com_get(doc, 'GetFeatureCount', default=0) or 0) <= count:
            continue
        made_feature = typed(doc.Extension, 'IModelDocExtension').GetLastFeatureAdded()
        if made_feature is None or str(com_get(made_feature, 'GetTypeName2', default='')) != 'OffsetRefSurface':
            continue
        renamed = rename_feature(str(com_get(made_feature, 'Name')), name, doc)
        made.append(renamed['name'])
        new = sorted(sheet_names() - sheets_before)
        hit = ray_cast(points[probe], into, bodies=new, kind='sheet', doc=doc)[0] if new else None
        if hit is not None and float(hit['distance']) > reach[0] + depth * 0.5:
            return {'type': 'up_to_body', 'body': new[0]}, {'offset': depth, 'sheet': new[0], 'host_faces': len(faces),
                                                            'reversed': reverse}
        if not _delete(doc, feature(made[-1], doc)):
            # Not deleted: it stays in made, so the rollback of the caller tries again and reports it.
            return None, _failed('floor', 'FLOOR_OFFSET_FAILED', not_deleted=made[-1],
                                 hint='the offset of the host faces went the wrong way and could not be deleted again')
        made.pop()
    return None, _failed('floor', 'FLOOR_OFFSET_FAILED', hint='SolidWorks made no offset of the host faces under the '
                         'outline into the host (a face may not offset by that much: try a smaller depth)')


def _failed(step, reason, answer=None, **facts):
    """A refused step, with what its helper answered (no objects, at most the useful keys)."""
    keep = ('reason', 'message', 'hint', 'diagnosis', 'kernel_errors', 'coincident', 'coincident_hint', 'precheck',
            'error_code', 'code_name', 'bodies_out', 'guard', 'tried', 'attempts', 'regions')
    details = {key: (answer or {}).get(key) for key in keep if (answer or {}).get(key) is not None}
    if 'attempts' in details:
        details['attempts'] = [{key: value for key, value in item.items() if key in ('flags', 'reason')}
                               for item in details['attempts']][:8]
    return {'ok': False, 'reason': reason, 'step': step, **facts, **({'details': details} if details else {})}


def _build(doc, facts, roles, loops, on_plane, frame, end, into, extras, made):
    """The native steps; every feature made goes into made at once, so a refusal can roll it back."""
    from .build_helpers import body, body_names_now, copy_body, rename_feature
    from .build_surfaces import outline
    from .extrude_checked import extrude_checked
    from .script_helpers import combine
    for role, loop in (('insert_outline', loops['insert']), ('pocket_outline', loops['pocket'])):
        answer = outline(roles[role], on_plane, [loop], doc=doc)
        if answer.get('part_changed'):
            made.append(roles[role])
        if not answer.get('ok') or answer.get('regions') != 1:
            return _failed(role, answer.get('reason') or 'OUTLINE_REGIONS', answer)
    tools, volumes = [], []
    for role, sketch in (('insert_tool', 'insert_outline'), ('pocket_tool', 'pocket_outline')):
        before = set(body_names_now(doc))
        answer = extrude_checked('boss', roles[sketch], end=end, toward=into, name=roles[role], fallback='none',
                                 doc=doc)
        if answer.get('ok'):
            made.append(answer['feature'])
        else:
            return _failed(role, 'TOOL_FAILED', answer,
                           hint='the tool from the outline plane does not reach the floor: a floor sheet must cover '
                                'the whole pocket outline and lie ahead of the plane along the direction')
        new = sorted(set(body_names_now(doc)) - before)
        if len(new) != 1:
            return _failed(role, 'TOOL_FAILED', answer, bodies_added=new)
        tool = new[0]
        along = _dot([c - o for c, o in zip(_centroid(body(tool, 'solid', doc)), frame['origin'])], into)
        if along <= 0:
            return _failed(role, 'TOOL_WRONG_SIDE', answer, hint='the tool runs away from the host')
        tools.append(tool)
        volumes.append(answer.get('volume_delta_mm3'))
    insert = facts['insert']
    hosts = facts.get('hosts') or [facts['host']]
    # A combine consumes its tool: with several hosts every further host gets copies of both tools.
    insert_tools, pocket_tools = [tools[0]], [tools[1]]
    for k in range(2, len(hosts) + 1):
        for role, source, bucket in (('insert_tool_copy', tools[0], insert_tools),
                                     ('pocket_tool_copy', tools[1], pocket_tools)):
            copy_name = f'{source}{k}'
            copied = copy_body(source, copy_name, doc=doc)
            if copied.get('feature'):
                made.append(rename_feature(copied['feature'], roles[f'{role}_{k}'], doc)['name'])
            if not copied.get('ok') or copied.get('result_body') != copy_name:
                return _failed('tool_copy', copied.get('reason') or 'COPY_NOT_NAMED', copied)
            bucket.append(copy_name)
    pieces = []
    for k, host_k in enumerate(hosts, start=1):
        piece = insert if k == 1 else f'{insert}_Piece{k}'
        copied = copy_body(host_k, piece, doc=doc)
        if copied.get('feature'):
            renamed = rename_feature(copied['feature'], roles['copy' if k == 1 else f'copy_{k}'], doc)
            made.append(renamed['name'])
        if not copied.get('ok') or copied.get('result_body') != piece:
            return _failed('copy', copied.get('reason') or 'COPY_NOT_NAMED', copied)
        pieces.append(piece)
    steps = [('common' if k == 1 else f'common_{k}', 'intersect', [piece, insert_tools[k - 1]], piece)
             for k, piece in enumerate(pieces, start=1)]
    if extras or len(pieces) > 1:
        steps.append(('join', 'add', pieces + list(extras), insert))
    steps += [('pocket' if k == 1 else f'pocket_{k}', 'subtract', [host_k, pocket_tools[k - 1]], host_k)
              for k, host_k in enumerate(hosts, start=1)]
    for role, op, inputs, result in steps:
        answer = combine(op, inputs, keep_name=True, doc=doc)
        if answer.get('feature'):
            renamed = rename_feature(answer['feature'], roles[role], doc)
            made.append(renamed['name'])
        if not answer.get('ok'):
            hint = {'common': 'the insert tool and the host copy made no insert: with coincident faces or kernel '
                              'error 1058 raise inset; with kernel faults on the host repair them first '
                              "(body_faults, delete_face(mode='patch'))",
                    'join': 'extra bodies and the pieces of the hosts must touch the insert',
                    'pocket': 'SolidWorks made no pocket in the host'}[role.split('_')[0]]
            return _failed(role, 'COMBINE_FAILED' if answer.get('reason') in (None, 'COMBINE_FAILED')
                           else answer['reason'], answer, hint=hint)
        if answer.get('bodies_out') != [result]:
            # pocket, pocket_2, ... cut a host; common, common_k and join make the insert (the review of 6.46.0rc32).
            host_side = role.split('_')[0] == 'pocket'
            return _failed(role, 'HOST_IN_PIECES' if host_side else 'INSERT_IN_PIECES', answer,
                           hint=(f'the pocket cut the host {result} in pieces: the outline or the floor reaches across '
                                 'it' if host_side else
                                 'the insert came out in pieces: the outline and the floor must cut one connected '
                                 'insert (with several hosts their pieces must touch)'))
    return {'ok': True, 'tools': [round(v, 4) if isinstance(v, (int, float)) else v for v in volumes]}


# ---------------------------------------------------------------------------------------------
# The checks
# ---------------------------------------------------------------------------------------------

def _overlap(a, b):
    """(volume mm3 of the intersection of two bodies on temporary copies, kernel error)."""
    from .script_helpers import _temporary
    pieces, error = _temporary('SWBODYINTERSECT', a, b)
    total = 0.
    for piece in pieces:
        props = list(com_get(typed(piece, 'IBody2'), 'GetMassProperties', 1.0) or [])
        total += float(props[3]) * 1e9 if len(props) > 3 else 0.
    return round(total, 6), error


def _thin(items, count):
    """At most count items, evenly spread over the list."""
    if len(items) <= count:
        return list(items)
    return [items[int(i * len(items) / count)] for i in range(count)]


def _mean_normals(mesh):
    normals = np.asarray(mesh['normals'], float).mean(axis=1)
    length = np.linalg.norm(normals, axis=1, keepdims=True)
    return np.divide(normals, length, out=np.zeros_like(normals), where=length > 1e-12)


def surface_points(mesh, keep, count):
    """(points, unit normals) spread inside the triangles keep selects (a mask over body_mesh triangles, mm), about
    count by area: the centroids of the upward sub-triangles of a k-step split of each triangle, never on an edge
    (a ray from an edge grazes the neighbouring face); the normal interpolated from the vertex normals."""
    triangles = np.asarray(mesh['triangles'], float)[keep]
    vertex_normals = np.asarray(mesh['normals'], float)[keep]
    if not len(triangles):
        return [], []
    areas = .5 * np.linalg.norm(np.cross(triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0]), axis=1)
    total = float(areas.sum())
    points, normals = [], []
    for triangle, normal, area in zip(triangles, vertex_normals, areas):
        share = count * float(area) / total if total > 0 else 1.
        k = max(1, int(round(math.sqrt(2 * share))))
        for i in range(k):
            for j in range(k - i):
                a, b = (i + 1 / 3) / k, (j + 1 / 3) / k
                points.append(triangle[0] + a * (triangle[1] - triangle[0]) + b * (triangle[2] - triangle[0]))
                value = (1 - a - b) * normal[0] + a * normal[1] + b * normal[2]
                normals.append(value / max(float(np.linalg.norm(value)), 1e-12))
    chosen = _thin(list(range(len(points))), count)
    return [points[i].tolist() for i in chosen], [normals[i].tolist() for i in chosen]


def near_corners(mesh, keep, count, share=.05):
    """Points of the triangles keep selects close to their corners (each corner moved share of the way to the
    centroid): the edge of the insert top, where a curved top is thinnest."""
    triangles = np.asarray(mesh['triangles'], float)[keep]
    if not len(triangles):
        return []
    centroids = triangles.mean(axis=1, keepdims=True)
    points = (triangles + share * (centroids - triangles)).reshape(-1, 3)
    return [point.tolist() for point in _thin(list(points), count)]


def wall_gaps(mesh, direction, insert, host, doc=None):
    """Rays from points of the insert walls (triangles normal to direction) out along the wall normal to the host:
    the gap to the pocket wall and the host material behind it. That wall is measured from the lower half of the
    insert wall only: where a curved host surface slopes over the pocket rim the host ends in a wedge as thin as the
    slope makes it (0.06 mm on a cylinder), which is no wall."""
    from .script_helpers import ray_cast
    d = np.asarray(direction, float)
    origins, normals = surface_points(mesh, np.abs(_mean_normals(mesh) @ d) < WALL_COS, WALL_RAYS)
    if not origins:
        return {'rays': 0}
    normals = np.asarray(normals)
    outward = normals - np.outer(normals @ d, d)
    outward /= np.maximum(np.linalg.norm(outward, axis=1, keepdims=True), 1e-12)
    hits = ray_cast(origins, outward.tolist(), bodies=_hosts(host), mode='all', doc=doc)
    # How far the insert reaches below and above each point (rays inside it, just off the wall).
    inner = (np.asarray(origins) - WALL_INSET_MM * outward).tolist()
    down = ray_cast(inner, d.tolist(), bodies=[insert], mode='first', doc=doc)
    up = ray_cast(inner, (-d).tolist(), bodies=[insert], mode='first', doc=doc)
    lower = [a is not None and b is not None and a['distance'] <= b['distance'] for a, b in zip(down, up)]
    return summarize_walls(origins, hits, lower)


def summarize_walls(origins, hits, lower=None):
    """{rays, misses, inside_host, gap_min_mm, gap_max_mm, host_wall_min_mm (from the points lower marks), ...}."""
    gaps, behind, misses, overlapping = [], [], 0, []
    for index, (origin, row) in enumerate(zip(origins, hits)):
        if not row:
            misses += 1
            continue
        first = row[0]
        if first['kind'] == 'exit' and first['distance'] > CONTACT_MM:
            overlapping.append(origin)
            continue
        gaps.append((first['distance'], origin))
        out = next((hit for hit in row[1:] if hit['kind'] == 'exit'), None)
        if out is not None and (lower is None or lower[index]):
            behind.append((out['distance'] - first['distance'], origin))
    report = {'rays': len(origins), 'misses': misses, 'inside_host': len(overlapping)}
    if gaps:
        gaps.sort(key=lambda item: item[0])
        report.update(gap_min_mm=round(gaps[0][0], 5), gap_max_mm=round(gaps[-1][0], 5),
                      gap_min_at=[round(v, 3) for v in gaps[0][1]])
    if behind:
        behind.sort(key=lambda item: item[0])
        report.update(host_wall_min_mm=round(behind[0][0], 4), host_wall_min_at=[round(v, 3) for v in behind[0][1]])
    if overlapping:
        report['inside_host_at'] = [[round(v, 3) for v in p] for p in overlapping[:4]]
    return report


def thickness(mesh, direction, insert, host, doc=None):
    """Rays along direction through the insert from points of its top (triangles facing against direction, inside
    and near their corners), started outside it: the thickness of the insert and of the host under the pocket floor."""
    from .script_helpers import ray_cast
    d = np.asarray(direction, float)
    tops = _mean_normals(mesh) @ d < -TOP_COS
    points = surface_points(mesh, tops, THICKNESS_RAYS * 2 // 3)[0] + near_corners(mesh, tops, THICKNESS_RAYS // 3)
    if not points:
        return {'rays': 0}
    along = np.asarray(mesh['triangles'], float).reshape(-1, 3) @ d
    points = np.asarray(points)
    rays = (points - np.outer(points @ d - along.min() + 1., d)).tolist()
    return summarize_thickness(rays, ray_cast(rays, d.tolist(), bodies=[insert], mode='all', doc=doc),
                               ray_cast(rays, d.tolist(), bodies=_hosts(host), mode='all', doc=doc))


def summarize_thickness(origins, insert_hits, host_hits):
    pieces, floors, through = [], [], 0
    for origin, inner, outer in zip(origins, insert_hits, host_hits):
        entry = next((hit for hit in inner or [] if hit['kind'] == 'enter'), None)
        leave = next((hit for hit in inner or [] if hit['kind'] == 'exit' and entry is not None and
                      hit['distance'] > entry['distance']), None)
        if entry is None or leave is None:
            continue
        pieces.append((leave['distance'] - entry['distance'], entry['point']))
        floor = next((hit for hit in outer or [] if hit['kind'] == 'enter' and
                      hit['distance'] >= leave['distance'] - CONTACT_MM), None)
        if floor is None:
            through += 1
            continue
        below = next((hit for hit in outer or [] if hit['kind'] == 'exit' and hit['distance'] > floor['distance']), None)
        if below is not None:
            floors.append((below['distance'] - floor['distance'], floor['point']))
    report = {'rays': len(origins), 'measured': len(pieces)}
    if pieces:
        pieces.sort(key=lambda item: item[0])
        report.update(insert_min_mm=round(pieces[0][0], 4), insert_max_mm=round(pieces[-1][0], 4),
                      insert_min_at=[round(v, 3) for v in pieces[0][1]])
    if floors:
        floors.sort(key=lambda item: item[0])
        report.update(host_floor_min_mm=round(floors[0][0], 4), host_floor_min_at=[round(v, 3) for v in floors[0][1]])
    if through:
        report['through'] = through
    return report


def _hosts(host):
    return list(host) if isinstance(host, (list, tuple)) else [host]


def _others(insert_item, skip, doc):
    """Other solid bodies whose box meets the insert's and that overlap it: [{body, overlap_mm3}]."""
    from .build_helpers import bbox, bodies
    box = bbox(insert_item, doc=doc)
    found = []
    for item in bodies('solid', None, doc):
        name = str(com_get(item, 'Name'))
        if name in skip:
            continue
        other = bbox(item, doc=doc)
        if any(other['min'][i] > box['max'][i] + .01 or other['max'][i] < box['min'][i] - .01 for i in range(3)):
            continue
        volume, _ = _overlap(insert_item, item)
        if volume > OVERLAP_MM3:
            found.append({'body': name, 'overlap_mm3': volume})
        if len(found) >= OTHER_BODIES:
            break
    return found


def insert_fit(insert, host, direction, clearance=None, min_wall_mm=None, host_faults_before=None, doc=None):
    """The checks of an insert in its pocket, also for a pair made by hand (the part is not changed): kernel faults
    (Check3), the overlap of insert and host (on temporary copies), insertion (rays from the insert surface back along
    direction meet no host material: inspect_model insertion), the gaps at the walls (rays from the insert walls,
    against clearance when given), the thickness of the insert, of the host under the floor and behind the walls
    (against min_wall_mm when given), other bodies overlapping the insert. direction runs into the host.
    host may be a list of bodies: every check runs against all of them (faults and overlap summed, the insertion
    passes only when it passes for each). {passed, failed: [faults, overlap, insertion, clearance, thickness], ...}."""
    from .build_helpers import faults
    from .model_inspection import insertion_check
    from .native_mesh import body_mesh
    automation, doc = _context(doc)
    insert_item = _solid(insert, doc)
    host_items = [_solid(item, doc) for item in _hosts(host)]
    insert_name = str(com_get(insert_item, 'Name'))
    host_names = [str(com_get(item, 'Name')) for item in host_items]
    d = _unit(direction)
    report = {'faults': {'insert': faults(insert_item, doc), 'host': sum(faults(item, doc) for item in host_items)}}
    if host_faults_before is not None:
        report['faults']['host_before'] = int(host_faults_before)
    volume, errors = 0., []
    for item in host_items:
        overlap, error = _overlap(insert_item, item)
        volume += overlap
        if error:
            errors.append(error)
    report['overlap_mm3'] = volume
    if errors:
        report['overlap_kernel_error'] = errors[0] if len(errors) == 1 else errors
    moves = [insertion_check(automation, doc, {'body': insert_name, 'host': name, 'direction': d,
                                               'samples': INSERTION_SAMPLES}, None) for name in host_names]
    moved = moves[0] if len(moves) == 1 else {
        'passes': all(item['passes'] for item in moves),
        'blocked_share': max(item['blocked_share'] for item in moves),
        'contact_share': round(sum(item['contact_share'] for item in moves), 4),
        'samples': moves[0]['samples'],
        'blocked_at': [point for item in moves for point in item.get('blocked_at') or []][:8]}
    report['insertion'] = {key: moved[key] for key in ('passes', 'blocked_share', 'contact_share', 'samples',
                                                        'blocked_at')}
    if len(host_items) > 1:
        report['hosts'] = host_names
    mesh = body_mesh(insert_item)
    hosts_arg = host_items if len(host_items) > 1 else host_items[0]
    report['walls'] = wall_gaps(mesh, d, insert_item, hosts_arg, doc)
    report['thickness'] = thickness(mesh, d, insert_item, hosts_arg, doc)
    report['others'] = _others(insert_item, {insert_name, *host_names}, doc)
    failed = []
    if report['faults']['insert'] or (host_faults_before is not None and
                                      report['faults']['host'] > int(host_faults_before)):
        failed.append('faults')
    if volume > OVERLAP_MM3:
        failed.append('overlap')
    if not report['insertion']['passes']:
        failed.append('insertion')
    walls = report['walls']
    if clearance is not None and (walls.get('inside_host') or walls.get('gap_min_mm') is None or
                                  walls['gap_min_mm'] < float(clearance) - GAP_TOLERANCE_MM):
        failed.append('clearance')
    if min_wall_mm is not None:
        measured = [report['thickness'].get('insert_min_mm'), report['thickness'].get('host_floor_min_mm'),
                    walls.get('host_wall_min_mm')]
        if any(value is not None and value < float(min_wall_mm) for value in measured):
            failed.append('thickness')
        report['min_wall_mm'] = float(min_wall_mm)
    if report['others']:
        report['warnings'] = ['OTHER_BODIES_OVERLAP_INSERT: pass them in extra_bodies or move them']
    report.update(passed=not failed, failed=failed)
    return report


HELPERS = {'insert_and_pocket': insert_and_pocket, 'insert_fit': insert_fit}
