"""Shape-program constructors that were missing or refused what they could do; COM-free.

The methods of ShapeProgram stay thin and call these functions with the program (model). Most are recipes: a few nodes
of existing kinds named after the component. New kinds are revolve_outline (an outline turned about an axis in its
plane), sweep (an outline carried along a curve) and scale.

Numbers that come from another component (the frame of a plane, the points of a curve) are taken at the values the
parameters have now, as model.on_surface does: an edit runs the program again and builds what they changed anew.
"""

from __future__ import annotations

import math

STANDARD = ('Front', 'Top', 'Right')
MAX_COPIES = 100
# The plane an axis lies in, where the profile of a revolve starts: radius along the first axis, height along the axis.
START_SIDES = {'Y': ('X', 'Front'), 'X': ('Y', 'Front'), 'Z': ('X', 'Top')}
UNITS = {'X': (1., 0., 0.), 'Y': (0., 1., 0.), 'Z': (0., 0., 1.)}


def refuse(code, message, **details):
    from .shape_program import ProgramError
    raise ProgramError(code, message, **details)


def numbers(model, value):
    """A value of the program (nested lists of expressions) as floats at the current parameter values."""
    from .shape_program import scalar
    if isinstance(value, (list, tuple)):
        return [numbers(model, item) for item in value]
    return float(scalar(value).evaluate(model.values))


def key_of(item):
    return getattr(item, 'name', item)


def node_of(model, key):
    return next((node for node in model.nodes if node['id'] == key), None)


def pair(value):
    """Whether value is ((x, y, z), (dx, dy, dz)): an axis by a point and a direction."""
    return isinstance(value, (list, tuple)) and len(value) == 2 and all(
        isinstance(item, (list, tuple)) and len(item) == 3 for item in value)


def plane_numbers(model, plane):
    """(origin, x axis, y axis, normal) of 'Front', 'Top', 'Right' or any model.plane, as numbers."""
    from .shape_freeform import STANDARD_PLANES, plane_frame
    from .shape_program import resolve
    key = key_of(plane)
    if key in STANDARD_PLANES:
        frame = STANDARD_PLANES[key]
    else:
        frame = plane_frame(resolve(node_of(model, key)['geometry'], model.values), key)
    return tuple(tuple(float(v) for v in frame[part]) for part in ('origin', 'x_axis', 'y_axis', 'normal'))


# ---------------------------------------------------------------------------------------------
# Images and copies
# ---------------------------------------------------------------------------------------------

def mirror_geometry(model, name, plane):
    """The plane of a mirror node: a default plane, or a model.plane by its name and its frame in numbers."""
    key = key_of(plane)
    if key in STANDARD:
        return {'plane': key}
    if not isinstance(key, str) or model._outputs.get(key) != 'plane':
        refuse('INVALID_PLANE', f"mirror '{name}': plane is 'Front', 'Top', 'Right' or a model.plane", component=name)
    origin, _, _, normal = plane_numbers(model, key)
    return {'plane': key, 'frame': [list(origin), list(normal)]}


def pattern_geometry(model, name, count, step, axis, center, angle, along, spacing, follow):
    """What a pattern node keeps besides its seeds."""
    from .shape_program import AXES, scalar, vector
    where = f"pattern '{name}'"
    if isinstance(count, bool) or not isinstance(count, int) or not 2 <= count <= MAX_COPIES:
        refuse('INVALID_PATTERN', f'{where}: count is a constant integer from 2 to {MAX_COPIES}, the seed included',
               component=name)
    if sum(item is not None for item in (step, axis, along)) != 1:
        refuse('INVALID_PATTERN', f'{where}: give one of step=(dx, dy, dz) for a row, axis= for a circle and along=<curve>',
               component=name)
    if angle is not None and axis is None:
        refuse('INVALID_PATTERN', f'{where}: angle is the angle between neighbours about axis=', component=name)
    if spacing is not None and along is None:
        refuse('INVALID_PATTERN', f'{where}: spacing is the distance between neighbours along a curve; the step of a row '
               'is step=(dx, dy, dz)', component=name)
    if step is not None:
        return {'count': count, 'step': vector(step)}
    if along is not None:
        return along_geometry(model, name, count, along, spacing, follow)
    geometry = {'count': count}
    centred = any(scalar(v).op != 'literal' or scalar(v).args[0] != 0 for v in center)
    if pair(axis):
        if centred:
            refuse('INVALID_PATTERN', f'{where}: axis=((x, y, z), (dx, dy, dz)) has its point; leave center out',
                   component=name)
        direction = vector(axis[1])
        if math.hypot(*numbers(model, direction)) < 1e-9:
            refuse('INVALID_PATTERN', f'{where}: the direction of the axis has no length', component=name)
        geometry.update(center=vector(axis[0]), direction=direction)
    elif isinstance(axis, str) and axis in AXES:
        geometry.update(axis=axis, center=vector(center))
    else:
        refuse('INVALID_PATTERN', f"{where}: axis is 'X', 'Y', 'Z' or ((x, y, z), (dx, dy, dz)): a point and a direction",
               component=name)
    if angle is not None:
        value = numbers(model, angle)
        if not 1e-6 < abs(value) < 360 or abs(value) * (count - 1) > 360 - 1e-6:
            refuse('INVALID_PATTERN', f'{where}: {count} places {value:g} degrees apart come round to the first one again; '
                   'angle is the angle between neighbours, leave it out for a full circle', component=name, angle_deg=value)
        geometry['angle'] = scalar(angle)
    return geometry


def curve_track(model, curve, argument):
    """The path of a curve component as the program stands now: shape_sweeps.path_track."""
    from .shape_freeform import check_projection, mesh_projection, plan_freeform
    from .shape_program import resolve
    from .shape_sweeps import path_track
    key = model._seeds([curve], output='curve', argument=argument)[0]
    node = node_of(model, key)
    plan = plan_freeform(node['kind'], key, resolve(node['geometry'], model.values), {})
    if node['kind'] != 'surface_curve':
        return path_track(plan, close=True)
    facets = model._drafted_surface(plan['host'])
    return path_track({}, check_projection(key, plan, mesh_projection(plan['samples'], facets.vertices, facets.faces,
                                                                      plan['direction'])), close=True)


def plane_on_curve(model, name, curve, at):
    """(origin, normal) of the plane square to a curve at a share of its length, as numbers."""
    import numpy as np
    from .shape_motions import frames_at
    share = numbers(model, at)
    if not 0 <= share <= 1:
        refuse('INVALID_PLANE', f"plane '{name}': at is a share of the length of the curve, 0 to 1 (got {share:g})",
               component=name, value=share)
    track = curve_track(model, curve, 'curve')
    points = track['points']
    if share in (0, 1):
        origin, normal = points[-int(share)], track['tangents'][-int(share)]
    else:
        length = float(np.linalg.norm(np.diff(points, axis=0), axis=1).sum())
        origin, axes = frames_at(points, [share * length], track['closed'], track['tangents'])[0]
        normal = axes[:, 0]
    return tuple(round(float(v), 9) for v in origin), tuple(round(float(v), 12) for v in normal)


def along_geometry(model, name, count, along, spacing, follow):
    """The copies of a pattern along a curve as motions in numbers: the seed stands at the start of the curve."""
    from .shape_motions import along_motions, stations_along
    if not isinstance(follow, bool):
        refuse('INVALID_PATTERN', f"pattern '{name}': follow is True (the copies turn with the curve) or False",
               component=name)
    track = curve_track(model, along, 'along')
    path, closed = track['points'], track['closed']
    gap = None if spacing is None else numbers(model, spacing)
    if gap is not None and not gap > 0:
        refuse('INVALID_PATTERN', f"pattern '{name}': spacing must be positive (got {gap:g})", component=name)
    places, length = stations_along(path, count, gap, closed)
    if places[-1] > length + 1e-6:
        refuse('INVALID_PATTERN', f"pattern '{name}': {count} places {gap:g} mm apart need {places[-1]:.4g} mm, "
               f'{key_of(along)} is {length:.4g} mm long', component=name, length_mm=round(length, 4))
    moves = along_motions(path, count, gap, closed, follow, track['tangents'])
    return {'count': count, 'along': key_of(along),
            'moves': [[round(float(v), 10) for v in move.reshape(-1)] for move in moves]}


def placed_copy(model, name, seeds, frame):
    """The geometry of place(keep=True): a pattern of one copy with the motion of the frame; the seeds stay."""
    import numpy as np
    from .shape_draft import _rotation
    turn, origin = _rotation(numbers(model, frame.rotation)), numbers(model, frame.origin)
    if max(abs(v) for v in origin) < 1e-9 and np.abs(turn - np.eye(3)).max() < 1e-12:
        refuse('IDENTITY_PLACEMENT', f"place '{name}': this frame does not move the bodies; the copy would lie in the "
               'original', component=name)
    move = np.column_stack([turn, origin])
    return {'seeds': seeds, 'count': 2, 'moves': [[round(float(v), 10) for v in move.reshape(-1)]]}


# ---------------------------------------------------------------------------------------------
# Revolved outlines
# ---------------------------------------------------------------------------------------------

def _angle(model, name, angle):
    value = numbers(model, angle)
    if not 0 < abs(value) <= 360:
        refuse('INVALID_ANGLE', f"revolve '{name}': angle is above 0 and at most 360 degrees either way (got {value:g})",
               component=name, value=value)
    return value


def revolve_outline(model, name, outline, axis, origin, angle):
    """An outline turned about an axis that lies in its plane: the node revolve_outline."""
    from .shape_program import AXES, identifier, scalar, vector
    identifier(name)
    if pair(axis):
        if origin is not None:
            refuse('INVALID_AXIS', f"revolve '{name}': axis=((x, y, z), (dx, dy, dz)) has its point; leave origin out",
                   component=name)
        point, direction = vector(axis[0]), vector(axis[1])
    elif isinstance(axis, str) and axis in AXES:
        point, direction = vector(origin if origin is not None else (0, 0, 0)), vector(UNITS[axis])
    else:
        refuse('INVALID_AXIS', f"revolve '{name}': axis is 'X', 'Y', 'Z' (through origin) or ((x, y, z), (dx, dy, dz)): a "
               'point and a direction', component=name)
    _angle(model, name, angle)
    key = model._own_outline(outline, name, 'profile')
    result = model._add(name, 'revolve_outline', seeds=[key], roles={'profile': 0}, point=point, direction=direction,
                        angle=scalar(angle))
    model._consumed[key] = name
    return result


def _axis_plane(model, name, axis, origin):
    """The plane through a model axis in which a revolve starts: a default plane, or <name>_Plane beside it."""
    side, standard = START_SIDES[axis]
    normal = {'Front': 'Z', 'Top': 'Y'}[standard]
    offset = numbers(model, origin)['XYZ'.index(normal)]
    if abs(offset) < 1e-12:
        return standard
    return model.plane(name + '_Plane', origin=origin, normal=UNITS[normal], x_dir=(1, 0, 0))


def _on_axis(axis, origin, height, radius):
    """The model point at a height along an axis through origin and a radius toward the start side."""
    from .shape_program import scalar
    point = [scalar(v) for v in origin]
    point['XYZ'.index(axis)] = point['XYZ'.index(axis)] + scalar(height)
    side = 'XYZ'.index(START_SIDES[axis][0])
    point[side] = point[side] + scalar(radius)
    return tuple(point)


def turned_stations(model, name, profile, axis, origin, center_xz, closed, angle):
    """revolve(stations, angle=): the stations as an outline in the half plane where the turn starts."""
    from .shape_program import AXES, identifier, scalar, vector
    identifier(name)
    if axis not in AXES:
        refuse('INVALID_AXIS', f"revolve '{name}': stations turn about 'X', 'Y' or 'Z' through origin; for another axis "
               'give an outline', component=name)
    if origin is None:
        origin = (center_xz[0], 0, center_xz[1])
    origin = vector(origin)
    points = [(scalar(h), scalar(r)) for h, r in profile]
    if not closed:
        points = [(points[0][0], scalar(0)), *points, (points[-1][0], scalar(0))]
    kept = []
    for point in points:
        if not kept or math.dist(numbers(model, point), numbers(model, kept[-1])) > 1e-6:
            kept.append(point)
    if len(kept) > 1 and math.dist(numbers(model, kept[0]), numbers(model, kept[-1])) <= 1e-6:
        kept.pop()
    if len(kept) < 3:
        refuse('INVALID_PROFILE', f"revolve '{name}': the stations enclose no area", component=name)
    corners = [_on_axis(axis, origin, h, r) for h, r in kept]
    plane = _axis_plane(model, name, axis, origin)
    outline = model.outline(name + '_Outline', plane, [('line', a, b) for a, b in zip(corners, corners[1:] + corners[:1])],
                            coords='model')
    return revolve_outline(model, name, outline, axis, origin, angle)


def torus(model, name, radius, tube_radius, center, axis, angle):
    """A ring of round section: a circle turned about an axis."""
    from .shape_program import AXES, identifier, vector
    identifier(name)
    if axis not in AXES:
        refuse('INVALID_AXIS', f"torus '{name}': axis is 'X', 'Y' or 'Z'", component=name)
    ring, tube = numbers(model, radius), numbers(model, tube_radius)
    if not 0 < tube < ring:
        refuse('INVALID_RADIUS', f"torus '{name}': 0 < tube_radius < radius (got {tube:g} and {ring:g}): the ring keeps an "
               'opening', component=name, radius=ring, tube_radius=tube)
    center = vector(center)
    plane = _axis_plane(model, name, axis, center)
    circle = model.outline(name + '_Circle', plane, [('circle', _on_axis(axis, center, 0, radius), tube_radius)],
                           coords='model')
    return revolve_outline(model, name, circle, axis, center, angle)


# ---------------------------------------------------------------------------------------------
# Sweeps
# ---------------------------------------------------------------------------------------------

def sweep(model, name, path, outline, bend_radius):
    """An outline carried along a curve: the node sweep; a list of points makes its curve <name>_Path."""
    from .shape_program import identifier
    identifier(name)
    if isinstance(path, (list, tuple)):
        path = model.curve(name + '_Path', path, bend_radius=bend_radius)
    elif bend_radius is not None:
        refuse('INVALID_CURVE', f"sweep '{name}': bend_radius goes with a list of points; a curve has its own "
               '(model.curve(..., bend_radius=))', component=name)
    track = model._seeds([path], output='curve', argument='path')[0]
    key = model._own_outline(outline, name, 'outline')
    result = model._add(name, 'sweep', seeds=[key, track], roles={'profile': 0, 'path': 1})
    model._consumed[key] = name
    return result


# ---------------------------------------------------------------------------------------------
# Scale
# ---------------------------------------------------------------------------------------------

def scale_node(model, name, component, factors, about):
    """A component stretched by three factors about a point: the node scale."""
    from .shape_program import identifier, scalar, vector
    identifier(name)
    if not isinstance(factors, (list, tuple)):
        factors = (factors,) * 3
    if len(factors) != 3:
        refuse('INVALID_NUMBER', f"scale '{name}': factors is one number or three, along X, Y and Z", component=name)
    values = numbers(model, factors)
    if any(not 1e-3 <= v <= 1e3 for v in values):
        refuse('INVALID_NUMBER', f"scale '{name}': every factor is between 0.001 and 1000 (got "
               f"{', '.join(f'{v:g}' for v in values)}); a mirror image is model.mirror", component=name)
    if max(abs(v - 1) for v in values) < 1e-9:
        refuse('INVALID_NUMBER', f"scale '{name}': the factors are all 1", component=name)
    seeds = model._seeds([component], argument='component')
    result = model._add(name, 'scale', seeds=seeds, factors=[scalar(v) for v in factors], about=vector(about))
    model._consumed[seeds[0]] = name
    return result


def oval_dome(model, name, radii, height, center, axis):
    """A dome over an ellipse: a round one stretched across its axis. radii: along the two other axes in the order of
    the alphabet."""
    from .shape_program import CROSS_AXES, scalar, vector
    if len(radii) != 2:
        refuse('INVALID_DOME', f"dome '{name}': radius is one number or the two half sizes of its oval base", component=name)
    letter = str(axis).lstrip('-')
    if letter not in CROSS_AXES:
        refuse('INVALID_AXIS', f"dome '{name}': axis is X, Y or Z, with a minus for a dome that points the other way",
               component=name)
    values = numbers(model, radii)
    if min(values) <= 0:
        refuse('INVALID_RADIUS', f"dome '{name}': both half sizes must be positive", component=name)
    big = 0 if values[0] >= values[1] else 1
    if not 0 < numbers(model, height) <= values[big]:
        refuse('INVALID_DOME', f"dome '{name}': 0 < height <= the larger half size of the base ({values[big]:g})",
               component=name)
    if abs(values[0] - values[1]) < 1e-9:
        return model.dome(name, radii[0], height, center=center, axis=axis)
    around = model.dome(name + '_Round', radii[big], height, center=center, axis=axis)
    factors = [1., 1., 1.]
    factors['XYZ'.index(sorted(CROSS_AXES[letter])[1 - big])] = scalar(radii[1 - big]) / scalar(radii[big])
    return scale_node(model, name, around, factors, vector(center))
