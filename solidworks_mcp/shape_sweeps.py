"""An outline turned about an axis or carried along a curve, and a body stretched by factors: the nodes revolve_outline,
sweep and scale. COM-free: what the program checks, the build reads and the draft
draws.

Measured on SW2026 SP2.1 (28.12.2026): a sweep along straight runs with bends or along a curve in one plane keeps the
section square to the path as it started, and the draft here is that body. Along a curve in space SolidWorks carries
the section without a twist except in one zone, where it follows the Frenet frame (which zone it is follows no rule we
found): the draft carries it without a twist all the way and says that it is an estimate.
"""

from __future__ import annotations

import math

import numpy as np

KINDS = frozenset({'revolve_outline', 'sweep', 'scale', 'loft_outlines'})
ON_PLANE_MM = 1e-3           # an axis or the start of a path this near the plane of the outline lies on it
AXIS_TILT = 1e-6             # cosine: a direction this square to the normal lies in the plane
LEAST_LEAVE_DEG = 30.        # a path leaves the plane of its outline at least this steeply
SEGMENTS = 64                # of a full turn, as the other round drafts: coaxial bodies share their facets
PATH_STEPS, MOST_STATIONS = 16, 512          # stations per span of a spline and of a path, for a body
CLOSE_STEPS, MOST_CLOSE = 128, 16384         # ... for places along a curve
ARC_STEP_DEG, CLOSE_ARC_DEG = 360. / SEGMENTS, .5
BETWEEN = 8                  # samples between two stations, for the tangents
HOLE_MARGIN_MM = .01         # a hole reaches this far past the ends of a sweep
TOUCHES_CENTRE = .999        # of the bend radius: an outline that reaches this far passes the centre of the bend
# What the build is not made from: found again from the rest, so no part of the topology key.
DERIVED = frozenset({'volume_mm3', 'out', 'tightest', 'spatial', 'interior', 'start_plane', 'starts', 'corners'})


def _refuse(code, message, **details):
    from .shape_program import ProgramError
    raise ProgramError(code, message, **details)


def _unit(vector):
    vector = np.asarray(vector, float)
    return vector / np.linalg.norm(vector)


def _tuple(vector):
    return tuple(float(v) for v in vector)


def _on_model(frame, points):
    """Model points of plane coordinates."""
    points = np.asarray(points, float)
    return (np.asarray(frame['origin'], float) + points[:, :1] * np.asarray(frame['x_axis'], float) +
            points[:, 1:2] * np.asarray(frame['y_axis'], float))


def _area(points):
    """(signed area, centroid) of a polygon in the plane."""
    x, y = np.asarray(points, float).T
    xn, yn = np.roll(x, -1), np.roll(y, -1)
    double = x * yn - xn * y
    area = double.sum() / 2
    return area, np.array([((x + xn) * double).sum(), ((y + yn) * double).sum()]) / (6 * area)


def _two_levels(outline, name, what):
    """The loops of an outline that turns or travels: outer ones and their holes."""
    if max(p['depth'] for p in outline['polygons']) > 1:
        _refuse('OUTLINE_NESTING', f"{what} '{name}': its outline has an island inside a hole; that is for model.extrude, "
                f'give the island an outline and a {what} of its own', component=name)
    return outline['polygons']


def region(polygons):
    """(area, centroid) of loops with their holes, in the coordinates of the points."""
    total, moment = 0., np.zeros(2)
    for polygon in polygons:
        area, centre = _area(polygon['points'])
        area = abs(area) * (-1. if polygon['depth'] % 2 else 1.)
        total, moment = total + area, moment + area * centre
    return total, moment / total


# ---------------------------------------------------------------------------------------------
# Plans
# ---------------------------------------------------------------------------------------------

def plan(kind, name, g, planned):
    """The native definition of a node from its resolved geometry."""
    if kind == 'scale':
        return plan_scale(g)
    if kind == 'loft_outlines':
        from .shape_lofts import plan_loft
        return plan_loft(name, g, planned)
    return (plan_revolve if kind == 'revolve_outline' else plan_sweep)(name, g, planned)


def plan_scale(g):
    factors, about = [float(v) for v in g['factors']], [float(v) for v in g['about']]
    return {'source': g['seeds'][0], 'factors': factors, 'about': about,
            'shift': [p - f * p for f, p in zip(factors, about)]}


def plan_revolve(name, g, planned):
    key = g['seeds'][g['roles']['profile']]
    outline = planned[key]
    frame = outline['frame']
    where, normal = f"revolve '{name}'", np.asarray(frame['normal'], float)
    direction, point = np.asarray(g['direction'], float), np.asarray(g['point'], float)
    if np.linalg.norm(direction) < 1e-9:
        _refuse('INVALID_AXIS', f'{where}: the direction of the axis has no length', component=name)
    direction = _unit(direction)
    tilt, beside = float(direction @ normal), float((point - np.asarray(frame['origin'], float)) @ normal)
    if abs(tilt) > AXIS_TILT or abs(beside) > ON_PLANE_MM:
        how = (f'its direction leaves it by {math.degrees(math.asin(min(1., abs(tilt)))):.3g} degrees'
               if abs(tilt) > AXIS_TILT else f'it passes {abs(beside):.4g} mm beside it')
        _refuse('INVALID_AXIS', f'{where}: the axis has to lie in the plane of {key}, and {how}', component=name,
                outline=key, normal=[round(float(v), 6) for v in normal], off_plane_mm=round(abs(beside), 4))
    point = point - beside * normal
    angle = float(g['angle'])
    if not 0 < abs(angle) <= 360:
        _refuse('INVALID_ANGLE', f'{where}: angle is above 0 and at most 360 degrees either way (got {angle:g})',
                component=name, value=angle)
    out = np.cross(direction, normal)
    polygons = _two_levels(outline, name, 'revolve')
    radii = np.concatenate([(_on_model(frame, p['points']) - point) @ out for p in polygons])
    low, high = float(radii.min()), float(radii.max())
    if low < -1e-6 and high > 1e-6:
        _refuse('REVOLVE_CROSSES_AXIS', f'{where}: {key} lies on both sides of the axis ({-low:.4g} mm on one, {high:.4g} mm '
                'on the other); a profile stays on one side and may touch the axis', component=name, outline=key,
                sides_mm=[round(low, 4), round(high, 4)])
    if high <= 1e-6:
        out = -out
    area, centre = region(polygons)
    distance = abs(float((_on_model(frame, [centre])[0] - point) @ out))
    from .shape_freeform import interior_point, to_model
    inside, _ = interior_point([{'polygon': p['points'], 'depth': p['depth'], 'area': p['area']} for p in polygons])
    return {'profile': key, 'point': _tuple(point), 'direction': _tuple(direction), 'angle': angle, 'out': _tuple(out),
            'interior': to_model(frame, *inside), 'outer_loops': sum(1 for p in polygons if p['depth'] == 0),
            'volume_mm3': float(area * distance * math.radians(abs(angle)))}


def path_track(curve, points=None, close=False):
    """The path of a curve plan as {'points', 'tangents', 'closed', 'spatial'}: stations a few degrees apart, or close
    together for places along it. points: the points a surface curve was projected to."""
    from .shape_freeform import spline_array
    if points is None and curve.get('runs'):
        from .shape_pipe import sample
        path, tangents = sample(curve['runs'], CLOSE_ARC_DEG if close else ARC_STEP_DEG)
        return {'points': np.asarray(path, float), 'tangents': np.asarray(tangents, float), 'closed': False,
                'spatial': False}
    base = [tuple(p) for p in (curve['points'] if points is None else _apart(points))]
    closed = bool(curve.get('closed')) and points is None
    if len(base) == 2:
        path = np.asarray(base, float)
        return {'points': path, 'tangents': np.tile(_unit(path[1] - path[0]), (2, 1)), 'closed': False, 'spatial': False}
    from .shape_motions import path_tangents
    spans = len(base) if closed else len(base) - 1
    steps = max(1, min(CLOSE_STEPS, MOST_CLOSE // spans) if close else min(PATH_STEPS, MOST_STATIONS // spans))
    dense = np.array(spline_array(base, closed, steps * BETWEEN))
    if closed:
        dense = np.vstack([dense, dense[:1]])
    tangents = path_tangents(dense, closed)
    centred = dense - dense.mean(axis=0)
    normal = np.linalg.svd(centred, full_matrices=False)[2][-1]
    flat = float(np.abs(centred @ normal).max())
    return {'points': dense[::BETWEEN], 'tangents': tangents[::BETWEEN], 'closed': closed,
            'spatial': flat > 1e-6 * float(np.abs(centred).max()) + 1e-6}


def _apart(points, least=1.5):
    """The points of a curve projected onto a draft at least this far apart, the ends kept: its facets make a spline
    through closer points wavy."""
    kept = [points[0]]
    for point in points[1:]:
        if math.dist(point, kept[-1]) >= least:
            kept.append(point)
    if math.dist(points[-1], kept[-1]) > 1e-9:
        if len(kept) > 1 and math.dist(points[-1], kept[-1]) < least / 2:
            kept.pop()
        kept.append(points[-1])
    return kept


def turns(track):
    """The turns (3x3) that carry a section from the start of a path to its stations, without a twist; along a closed
    path in space the angle the section comes back with is spread over the path."""
    from .shape_motions import turn, untwisted
    points, tangents = track['points'], track['tangents']
    first = np.cross(tangents[0], np.eye(3)[int(np.argmin(np.abs(tangents[0])))])
    sides = untwisted(points, tangents, _unit(first))
    if track['closed'] and track['spatial']:
        over = math.atan2(float(np.cross(sides[0], sides[-1]) @ tangents[0]), float(sides[0] @ sides[-1]))
        done = np.r_[0., np.cumsum(np.linalg.norm(np.diff(points, axis=0), axis=1))]
        sides = np.array([turn((0, 0, 0), t, -over * share)[:, :3] @ s
                          for t, s, share in zip(tangents, sides, done / done[-1])])
    frames = np.stack([tangents, sides, np.cross(tangents, sides)], axis=2)
    return frames @ frames[0].T


def plan_sweep(name, g, planned):
    seeds, roles = g['seeds'], g['roles']
    key, path = seeds[roles['profile']], seeds[roles['path']]
    outline, curve = planned[key], planned[path]
    polygons = _two_levels(outline, name, 'sweep')
    result = {'profile': key, 'path': path, 'outer_loops': sum(1 for p in polygons if p['depth'] == 0)}
    if 'samples' in curve:
        # A surface curve has its points from its host: the draft and the build find them, and check them there.
        return {**result, 'host': curve['host'], 'spatial': True,
                'start_plane': {part: outline['frame'][part] for part in ('origin', 'normal')}}
    return {**result, **section_on_path(name, key, path, outline, polygons, path_track(curve), bool(curve.get('runs')))}


def section_on_path(name, key, path, outline, polygons, track, runs=False):
    """Checks of an outline against the path it travels along, and what the build expects: {'spatial', 'volume_mm3',
    'tightest'}."""
    frame, where = outline['frame'], f"sweep '{name}'"
    origin, normal = np.asarray(frame['origin'], float), np.asarray(frame['normal'], float)
    points, tangents = track['points'], track['tangents']
    off = float((points[0] - origin) @ normal)
    if abs(off) > ON_PLANE_MM:
        end = float((points[-1] - origin) @ normal)
        _refuse('SWEEP_OFF_PLANE', f'{where}: {path} starts {abs(off):.4g} mm beside the plane of {key}; draw the outline on a '
                f"plane through its first point ({', '.join(f'{v:.4g}' for v in points[0])}), for example "
                f"model.plane('{name}_Start', curve={path})" +
                ('. Its last point lies on that plane: give the points the other way round' if abs(end) <= ON_PLANE_MM
                 else ''), component=name, outline=key, path=path, off_plane_mm=round(abs(off), 4),
                at=[round(float(v), 4) for v in points[0]])
    leaves = math.degrees(math.asin(min(1., abs(float(tangents[0] @ normal)))))
    if leaves < LEAST_LEAVE_DEG:
        _refuse('SWEEP_OBLIQUE', f'{where}: {path} leaves the plane of {key} at {leaves:.3g} degrees only; at least '
                f'{LEAST_LEAVE_DEG:g} are needed, square to it is best', component=name, outline=key, path=path,
                angle_deg=round(leaves, 3))
    moves = turns(track)
    normal = normal if float(tangents[0] @ normal) > 0 else -normal
    area, centre = region(polygons)
    arm = _on_model(frame, [centre])[0] - points[0]
    corners = np.vstack([_on_model(frame, p['points']) for p in polygons if p['depth'] == 0]) - points[0]
    volume, tightest = 0., None
    normals, arms = moves @ normal, moves @ arm
    for k in range(len(points) - 1):
        step, a, b = points[k + 1] - points[k], tangents[k], tangents[k + 1]
        size, square = float(np.linalg.norm(step)), np.cross(a, b)
        sine = float(np.linalg.norm(square))
        turned = math.atan2(sine, float(a @ b))
        facing = _unit(normals[k] + normals[k + 1])
        moved = step.copy()
        if sine > 1e-12:
            moved += np.cross(square / sine * turned, (arms[k] + arms[k + 1]) / 2)
            inward = _unit(b - a)
            reach = float((corners @ moves[k].T @ inward).max())
            share = reach * turned / size
            if tightest is None or share > tightest['share']:
                tightest = {'share': share, 'radius_mm': size / turned, 'reach_mm': reach, 'at_mm': _tuple(points[k])}
        volume += area * float(moved @ facing)
    if tightest is not None and tightest['share'] >= TOUCHES_CENTRE:
        at = ', '.join(f'{v:.4g}' for v in tightest['at_mm'])
        _refuse('SWEEP_BEND_TOO_TIGHT', f"{where}: {key} reaches {tightest['reach_mm']:.4g} mm toward the inside of a bend of "
                f"radius {tightest['radius_mm']:.4g} mm near ({at}): the body would pass through itself; " +
                ('raise bend_radius' if runs else f'spread the points of {path} there') + ', make the outline smaller or '
                'move it to the outside of the bend', component=name, outline=key, path=path,
                radius_mm=round(tightest['radius_mm'], 4), reach_mm=round(tightest['reach_mm'], 4),
                at=[round(v, 4) for v in tightest['at_mm']])
    return {'spatial': bool(track['spatial']), 'volume_mm3': float(volume),
            **({'tightest': {key: value for key, value in tightest.items()}} if tightest else {})}


def key(freeform):
    """The numbers a node is built from, for its topology key."""
    from .shape_freeform import rounded
    return rounded({name: value for name, value in freeform.items() if name not in DERIVED})


def consumes(kind, freeform):
    if kind == 'loft_outlines':
        return list(freeform['profiles'])
    return [freeform['source'] if kind == 'scale' else freeform['profile']]


def bodies(kind, freeform, body_counts):
    """How many bodies a node makes."""
    if kind == 'loft_outlines':
        return 1
    return body_counts[freeform['source']] if kind == 'scale' else freeform['outer_loops']


# ---------------------------------------------------------------------------------------------
# Draft
# ---------------------------------------------------------------------------------------------

def _affine(matrix, offset):
    return np.column_stack([np.asarray(matrix, float), np.asarray(offset, float)])


def solid(kind, name, plans, solids):
    """(manifold solid or None, whether it is an estimate) of a node; solids: the drafts before it."""
    made = plans[name]
    if kind == 'scale':
        source = solids.get(made['source'])
        return (None if source is None else source.transform(_affine(np.diag(made['factors']), made['shift']))), False
    if kind == 'loft_outlines':
        from .shape_lofts import lofted
        return lofted(made, plans), False
    outline = plans[made['profile']]
    if kind == 'revolve_outline':
        return revolved(made, outline), False
    if made.get('host') is None:
        return swept(outline, path_track(plans[made['path']])), bool(made['spatial'])
    host = solids.get(made['host'])
    if host is None:
        return None, True
    points = projected_points(made['path'], plans[made['path']], host)
    track = path_track({}, start_on_plane(points, outline['frame']))
    section_on_path(name, made['profile'], made['path'], outline, outline['polygons'], track)
    return swept(outline, track), True


def projected_points(name, curve, host):
    """The points of a surface curve on the draft of its host."""
    from .shape_freeform import check_projection, mesh_projection
    from .shape_solids import mesh_arrays
    vertices, faces, _ = mesh_arrays(host)
    return check_projection(name, curve, mesh_projection(curve['samples'], vertices, faces, curve['direction']))


def start_on_plane(points, frame, most=.2):
    """The points of a projected curve with the first one laid onto the plane of the outline: the projection onto the
    built body and onto its draft differ by a few hundredths."""
    points = [tuple(float(v) for v in p) for p in points]
    normal = np.asarray(frame['normal'], float)
    off = float((np.asarray(points[0]) - np.asarray(frame['origin'], float)) @ normal)
    if 0 < abs(off) <= most:
        points[0] = _tuple(np.asarray(points[0]) - off * normal)
    return points


def revolved(made, outline):
    from manifold3d import CrossSection
    frame, point = outline['frame'], np.asarray(made['point'], float)
    out, direction = np.asarray(made['out'], float), np.asarray(made['direction'], float)
    rings = []
    for polygon in outline['polygons']:
        at = _on_model(frame, polygon['points']) - point
        ring = np.column_stack([np.maximum(at @ out, 0.), at @ direction])
        rings.append(ring if (_area(ring)[0] > 0) != bool(polygon['depth'] % 2) else ring[::-1])
    angle = abs(made['angle'])
    body = CrossSection(rings).revolve(max(4, math.ceil(SEGMENTS * angle / 360. - 1e-9)), angle)
    if made['angle'] < 0:
        body = body.rotate((0., 0., -angle))
    return body.transform(_affine(np.column_stack([out, np.cross(direction, out), direction]), point))


def swept(outline, track):
    """The body of an outline carried along a path; None when a ring of it does not close into a mesh."""
    from manifold3d import Manifold, OpType
    frame, points = outline['frame'], track['points']
    normal = np.asarray(frame['normal'], float)
    moves, ahead = turns(track), float(track['tangents'][0] @ normal) > 0
    parts = {0: [], 1: []}
    for polygon in outline['polygons']:
        flat = np.asarray(polygon['points'], float)
        if (_area(flat)[0] > 0) != ahead:           # counter-clockwise seen against the way of the path
            flat = flat[::-1]
        section = _on_model(frame, flat) - points[0]
        rings = points[:, None, :] + np.einsum('kij,mj->kmi', moves, section)
        hole = polygon['depth'] % 2
        if hole and not track['closed']:
            rings[0] -= HOLE_MARGIN_MM * track['tangents'][0]
            rings[-1] += HOLE_MARGIN_MM * track['tangents'][-1]
        ring = _ring_mesh(rings, flat if ahead else flat * (1., -1.), track['closed'])
        if ring is None:
            return None
        parts[hole].append(ring)
    body = Manifold.batch_boolean(parts[0], OpType.Add) if len(parts[0]) > 1 else parts[0][0]
    if parts[1]:
        body = body - (Manifold.batch_boolean(parts[1], OpType.Add) if len(parts[1]) > 1 else parts[1][0])
    return body


def _ring_mesh(rings, flat, closed):
    return mesh_solid(*ring_faces(rings, flat, closed))


def mesh_solid(points, faces):
    """The manifold solid of a closed mesh wound outward, or None."""
    from manifold3d import Manifold, Mesh
    made = Manifold(Mesh(vert_properties=points.astype(np.float32), tri_verts=faces.astype(np.uint32)))
    return None if made.is_empty() or abs(made.volume()) < 1e-12 else made


def ring_faces(rings, flat, closed, last=None):
    """(points, faces) of the closed mesh of a ring of points at every station: ruled sides, and two caps unless the path
    is closed. The corners run counter-clockwise seen against the path; flat gives them in the plane for the caps (last:
    those of the last station, when it is another figure)."""
    from manifold3d import triangulate
    stations, size = rings.shape[:2]
    if closed:
        stations -= 1
    points = rings[:stations].reshape(-1, 3)
    here = np.arange(stations if closed else stations - 1)[:, None] * size
    there = (here + size) % (stations * size)
    j = np.arange(size)[None, :]
    k = (j + 1) % size
    faces = np.concatenate([np.stack([here + j, here + k, there + k], axis=2).reshape(-1, 3),
                            np.stack([here + j, there + k, there + j], axis=2).reshape(-1, 3)])
    if not closed:
        cap = np.asarray(triangulate([flat]), np.int64).reshape(-1, 3)
        end = cap if last is None else np.asarray(triangulate([last]), np.int64).reshape(-1, 3)
        faces = np.concatenate([faces, cap[:, ::-1], end + (stations - 1) * size])
    return points, faces


def pieces(kind, name, plans, drafted):
    """Point sets whose hulls hold a node, for a draft without solids; drafted: {component: its draft item}."""
    made = plans[name]
    if kind == 'scale':
        matrix, offset = np.diag(made['factors']), np.asarray(made['shift'], float)
        return [np.asarray(piece, float) @ matrix + offset for piece in drafted[made['source']]['pieces']]
    if kind == 'loft_outlines':
        from .shape_lofts import loft_pieces
        return loft_pieces(made, plans)
    outline = plans[made['profile']]
    rings = []
    for polygon in outline['polygons']:
        if polygon['depth'] % 2:
            continue
        section = _on_model(outline['frame'], _hull(polygon['points']))
        if kind == 'revolve_outline':
            from .shape_motions import points as moved, turn
            steps = max(4, math.ceil(SEGMENTS * abs(made['angle']) / 360.))
            rings.append([moved(turn(made['point'], made['direction'], math.radians(made['angle'] * k / steps)), section)
                          for k in range(steps + 1)])
        else:
            curve = plans[made['path']]
            track = path_track(curve, curve.get('samples'))
            rings.append(list(track['points'][:, None, :] + np.einsum('kij,mj->kmi', turns(track),
                                                                      section - track['points'][0])))
    return [np.vstack(two) for ring in rings for two in zip(ring, ring[1:])]


def _hull(points):
    points = np.asarray(points, float)
    if len(points) < 4:
        return points
    from scipy.spatial import ConvexHull
    return points[ConvexHull(points).vertices]
