"""Mates of an assembly without SolidWorks: which native entities a mate of
two named entities takes, the geometry of planes, axes and ports placed by a component matrix, and how far a placement
is from what a mate asks (the draft of an assembly program and the check after every native mate use the same
measure).

Entities are named reference geometry of a part: a plane (the default planes are 'Front', 'Top', 'Right'), an axis,
or a port (shape program model.port, script add_port): the coordinate system <name>, its Z axis <name>_Axis and the
plane <name>_Plane through its origin normal to Z. Probed on SW2026 SP2.1 (12.12.2026, probes p18-p20):

- coincident of two coordinate systems puts the origins together and leaves every rotation free (a ball joint);
- concentric takes no two axes (CreateMate answers nothing): two axes are made collinear by a coincident mate;
- MateAlignment (0 aligned, 1 anti-aligned, 2 closest) holds for planes and axes, but a later mate that contradicts
  an alignment may turn the component over without an error: every mate is measured again after the next one;
- a distance mate of two planes puts the second plane on the side the normal of the first points to with
  FlipDimension False, on the other side with True, from either start; between two axes it keeps the shortest
  distance of the lines and leaves their angle (p29).
"""

from __future__ import annotations

import math

KINDS = ('coincident', 'concentric', 'parallel', 'perpendicular', 'distance', 'angle', 'lock', 'width', 'gear')
NATIVE_TYPES = {'coincident': 0, 'concentric': 0, 'perpendicular': 2, 'parallel': 3, 'distance': 5, 'angle': 6,
                'lock': 16, 'width': 11, 'gear': 10}          # swMateType_e; concentric of axes is coincident
INTERFACES = {0: 'ICoincidentMateFeatureData', 2: 'IPerpendicularMateFeatureData', 3: 'IParallelMateFeatureData',
              5: 'IDistanceMateFeatureData', 6: 'IAngleMateFeatureData', 16: 'ILockMateFeatureData',
              11: 'IWidthMateFeatureData', 10: 'IGearMateFeatureData'}
LIMITED = ('distance', 'angle')                               # kinds that take min and max (limit mates)
ALIGNMENTS = {'aligned': 0, 'anti_aligned': 1, None: 2}       # swMateAlign_e; None: SolidWorks' closest
ALIGNED_TYPES = (0, 3, 5, 6)                                  # the data that takes MateAlignment
TYPE_NAMES = {0: 'coincident', 1: 'concentric', 2: 'perpendicular', 3: 'parallel', 4: 'tangent', 5: 'distance',
              6: 'angle', 7: 'unknown', 8: 'symmetric', 9: 'cam_follower', 10: 'gear', 11: 'width',
              12: 'lock_to_sketch', 13: 'rack_pinion', 15: 'path', 16: 'lock', 17: 'screw', 18: 'linear_coupler',
              19: 'universal_joint', 20: 'coordinate', 21: 'slot', 22: 'hinge', 23: 'slider', 24: 'profile_center',
              25: 'magnetic'}                                 # swMateType_e
ENTITY_TYPES = {1: 'edge', 2: 'face', 3: 'vertex', 4: 'plane', 5: 'axis', 6: 'point', 9: 'sketch', 10: 'sketch_segment',
                11: 'sketch_point', 20: 'component', 61: 'coordinate_system'}   # swSelectType_e
ENTITIES = ('plane', 'axis', 'port', 'point')
DEFAULT_PLANES = {'Front': 'Front Plane', 'Top': 'Top Plane', 'Right': 'Right Plane'}   # exact names
# The default planes in part coordinates: (origin, normal); their native frames read back like this (probe p20).
DEFAULT_GEOMETRY = {'Front Plane': ((0., 0., 0.), (0., 0., 1.)), 'Top Plane': ((0., 0., 0.), (0., 1., 0.)),
                    'Right Plane': ((0., 0., 0.), (1., 0., 0.))}
NATIVE_MM, NATIVE_DEG = 1e-3, 1e-3        # a solved mate meets its intent to this
DRAFT_MM, DRAFT_DEG = 1e-2, 1e-2          # the draft calls a placement that far off a disagreement
MAX_MATES = 400


class MateError(ValueError):
    """A mate that cannot be made from the entities or values given; code names the reason."""

    def __init__(self, code, message, **details):
        super().__init__(message)
        self.code, self.details = code, details


# ---------------------------------------------------------------------------------------------
# Which native entities a mate takes
# ---------------------------------------------------------------------------------------------

def native_feature(entity, name, role):
    """The feature name of an entity in its part for a role: a default plane by its native name, a port by the
    feature of the role (coordinate_system: the port itself, axis: <name>_Axis, plane: <name>_Plane)."""
    if entity == 'plane':
        return DEFAULT_PLANES.get(name, name) if isinstance(name, str) else name
    if entity == 'port':
        return {'coordinate_system': name, 'axis': name + '_Axis', 'plane': name + '_Plane'}[role]
    return name


def roles(kind, a, b):
    """(role of a, role of b): the native entity each side gives a mate of kind, from the entity kinds a and b
    ('plane', 'axis', 'port', 'coordinate_system', 'component'). A port gives its coordinate system to a coincident
    mate with another port, its plane to a coincident mate with a plane and to a distance with a port or plane, and
    its axis otherwise. MateError INVALID_MATE for a pair SolidWorks does not mate."""
    if kind not in KINDS:
        raise MateError('INVALID_MATE', f'kind is one of {", ".join(KINDS)}')
    if kind == 'lock':
        return 'component', 'component'
    if 'component' in (a, b):
        raise MateError('INVALID_MATE', f'{kind} takes planes, axes or ports; lock takes components')

    if kind == 'width':
        raise MateError('INVALID_MATE', 'width takes two pairs of planes: width_roles')

    def port(other):
        if kind == 'coincident':
            return {'port': 'coordinate_system', 'coordinate_system': 'coordinate_system', 'plane': 'plane',
                    'axis': 'axis', 'point': 'plane'}[other]
        if kind == 'distance':
            return 'axis' if other == 'axis' else 'plane'
        return 'axis'
    first = port(b) if a == 'port' else a
    second = port(a) if b == 'port' else b
    if first == 'port':
        first = 'axis'
    if second == 'port':
        second = 'axis'
    pair = frozenset((first, second))
    allowed = {
        'coincident': ({'plane'}, {'axis'}, {'plane', 'axis'}, {'coordinate_system'}, {'point', 'plane'},
                       {'point', 'axis'}, {'point'}),
        'concentric': ({'axis'},),
        'parallel': ({'plane'}, {'axis'}, {'plane', 'axis'}),
        'perpendicular': ({'plane'}, {'axis'}, {'plane', 'axis'}),
        'distance': ({'plane'}, {'axis'}, {'plane', 'axis'}, {'point', 'plane'}),
        'angle': ({'plane'}, {'axis'}),
        'gear': ({'axis'},),
    }[kind]
    if set(pair) not in [set(item) for item in allowed]:
        raise MateError('INVALID_MATE', f'{kind} does not take a {first} and a {second}: '
                        f'{"; ".join(" and ".join(sorted(item)) for item in allowed)}', roles=[first, second])
    return first, second


def check_value(kind, value, roles_=None):
    """The value of a distance (mm; with a plane signed: positive puts b on the side the normal of a points to, of
    the plane for a plane and an axis) or an angle (degrees, 0 to 180 exclusive); None for the other kinds.
    MateError INVALID_MATE otherwise. A gear takes its ratio: the turns of b in one turn of a."""
    if kind == 'gear':
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or \
                not 1e-4 <= value <= 1e4:
            raise MateError('INVALID_MATE', 'gear takes ratio: the turns of b in one turn of a, a number above 0 (or the '
                            'teeth of a and of b)')
        return float(value)
    if kind not in ('distance', 'angle'):
        if value is not None:
            raise MateError('INVALID_MATE', f'{kind} takes no value')
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise MateError('INVALID_MATE', f'{kind} takes a value: ' + ('mm' if kind == 'distance' else 'degrees'))
    value = float(value)
    if kind == 'distance':
        if abs(value) < 1e-6:
            raise MateError('INVALID_MATE', 'a distance of 0 is a coincident mate')
        if value < 0 and roles_ is not None and 'plane' not in roles_:
            raise MateError('INVALID_MATE', 'a distance between axes is positive (only a plane has sides)')
        if abs(value) > 1e6:
            raise MateError('INVALID_MATE', 'a distance is at most 1 km')
    elif not 0 < value < 180:
        raise MateError('INVALID_MATE', 'an angle is between 0 and 180 degrees (0 is parallel)')
    return value


def width_roles(entities):
    """The roles of the four sides of a width mate (two of the component with the width, two of the tab): a plane each;
    a port gives its plane. MateError INVALID_MATE for another entity."""
    found = []
    for entity in entities:
        role = 'plane' if entity in ('plane', 'port') else entity
        if role != 'plane':
            raise MateError('INVALID_MATE', f'width takes planes (or ports, their planes), not a {entity}')
        found.append(role)
    return found


def check_limits(kind, value, low=None, high=None):
    """(min, max) of a limit mate (6.46.0rc47): a distance in mm or an angle in degrees the mate may take, the value
    between them; None without limits. MateError INVALID_MATE otherwise."""
    if low is None and high is None:
        return None
    if kind not in LIMITED:
        raise MateError('INVALID_MATE', f'{kind} takes no min or max: limits go with distance and angle')
    if low is None or high is None:
        raise MateError('INVALID_MATE', 'a limit mate takes both min and max')
    for item, label in ((low, 'min'), (high, 'max')):
        if isinstance(item, bool) or not isinstance(item, (int, float)) or not math.isfinite(item) or item < 0:
            raise MateError('INVALID_MATE', f'{label} is a number of at least 0')
    low, high = float(low), float(high)
    size = abs(float(value)) if value is not None else None
    if not low <= high or size is None or not low - 1e-9 <= size <= high + 1e-9:
        raise MateError('INVALID_MATE', f'{kind}: min <= value <= max (the value is where the mate starts)')
    if kind == 'angle' and high > 180:
        raise MateError('INVALID_MATE', 'an angle limit is at most 180 degrees')
    return low, high


def check_align(kind, align):
    if align not in ALIGNMENTS:
        raise MateError('INVALID_MATE', "align is None (SolidWorks' closest), 'aligned' or 'anti_aligned'")
    if align is not None and kind in ('perpendicular', 'lock', 'width', 'gear'):
        raise MateError('INVALID_MATE', f'{kind} takes no align')
    return align


# ---------------------------------------------------------------------------------------------
# Geometry: {'kind': 'plane', 'point', 'normal'}, {'kind': 'axis', 'point', 'direction'},
# {'kind': 'coordinate_system', 'origin', 'x_axis', 'z_axis'}; mm, unit vectors
# ---------------------------------------------------------------------------------------------

def _dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def _sub(a, b):
    return [x - y for x, y in zip(a, b)]


def _cross(a, b):
    return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]


def _unit(a):
    length = math.sqrt(_dot(a, a))
    return [x / length for x in a] if length > 1e-15 else [0., 0., 0.]


def _angle(a, b):
    """Degrees between two unit vectors, exact near 0 and 180 (atan2 of sine and cosine)."""
    return math.degrees(math.atan2(math.sqrt(_dot(_cross(a, b), _cross(a, b))), _dot(a, b)))


def _rows(array):
    values = [float(v) for v in list(array)]
    return [values[0:3], values[3:6], values[6:9]], [v * 1000. for v in values[9:12]]


def turn(array, direction):
    """A part direction in assembly coordinates (the rows of the block are the images of the part axes)."""
    rows, _ = _rows(array)
    return [sum(direction[i] * rows[i][j] for i in range(3)) for j in range(3)]


def move(array, point):
    """A part point (mm) in assembly mm."""
    rows, offset = _rows(array)
    return [sum(point[i] * rows[i][j] for i in range(3)) + offset[j] for j in range(3)]


def placed(geometry, array):
    """Part geometry in assembly coordinates of a component placed by array (16 numbers of ArrayData)."""
    kind = geometry['kind']
    if kind == 'point':
        return {'kind': kind, 'point': move(array, geometry['point'])}
    if kind == 'plane':
        return {'kind': kind, 'point': move(array, geometry['point']), 'normal': _unit(turn(array, geometry['normal']))}
    if kind == 'axis':
        return {'kind': kind, 'point': move(array, geometry['point']),
                'direction': _unit(turn(array, geometry['direction']))}
    return {'kind': kind, 'origin': move(array, geometry['origin']), 'x_axis': _unit(turn(array, geometry['x_axis'])),
            'z_axis': _unit(turn(array, geometry['z_axis']))}


def port_geometry(frame, role):
    """The geometry a port frame (origin, x_axis, y_axis, z_axis) gives a role."""
    if role == 'coordinate_system':
        return {'kind': role, 'origin': list(frame['origin']), 'x_axis': list(frame['x_axis']),
                'z_axis': list(frame['z_axis'])}
    if role == 'axis':
        return {'kind': role, 'point': list(frame['origin']), 'direction': list(frame['z_axis'])}
    return {'kind': 'plane', 'point': list(frame['origin']), 'normal': list(frame['z_axis'])}


def _line_distance(point, line):
    offset = _sub(point, line['point'])
    across = _cross(offset, line['direction'])
    return math.sqrt(_dot(across, across))


def measure(kind, a, b, value=None):
    """How a pair of placed entities stands toward a mate of kind: {'distance_mm', 'angle_deg', 'aligned',
    'signed_mm', 'measured'} where distance_mm and angle_deg are what is off (0 when the mate holds), aligned whether
    the directions point the same way (None when it does not apply) and measured the distance or angle itself."""
    ka, kb = a['kind'], b['kind']
    direction = lambda g: g.get('normal') or g.get('direction') or g.get('z_axis')
    da, db = direction(a), direction(b)
    result = {'distance_mm': 0., 'angle_deg': 0., 'aligned': None}
    if 'point' in (ka, kb):
        # 6.46.0rc48: a point on a plane, on an axis or on another point; a distance of a point from a plane, signed
        # along the plane's normal (probe as4a: the RefPoint of a pin coincident with a Front plane).
        point, other = (a, b) if ka == 'point' else (b, a)
        if other['kind'] == 'point':
            result['measured'] = result['distance_mm'] = math.dist(point['point'], other['point'])
        elif other['kind'] == 'axis':
            result['measured'] = result['distance_mm'] = _line_distance(point['point'], other)
        else:
            signed = _dot(_sub(point['point'], other['point']), other['normal'])
            result['signed_mm'] = result['measured'] = signed
            result['distance_mm'] = abs(signed - value) if kind == 'distance' else abs(signed)
        return result
    if ka == kb == 'coordinate_system':
        result['distance_mm'] = math.dist(a['origin'], b['origin'])
        result['measured'] = result['distance_mm']
        return result
    if kind in ('lock', 'gear'):
        return result                   # a gear couples two turns: any placement meets it
    same = ka == kb
    cosine = _dot(da, db)
    if same:
        result['aligned'] = cosine > 0
    between = _angle(da, db)                       # 0..180
    parallel_off = min(between, 180. - between)    # how far from parallel (either way)
    if kind in ('coincident', 'concentric'):
        if same:
            result['angle_deg'] = parallel_off
            if ka == 'plane':
                result['distance_mm'] = abs(_dot(_sub(b['point'], a['point']), da))
            else:
                result['distance_mm'] = max(_line_distance(b['point'], a), _line_distance(a['point'], b))
        else:
            plane, axis = (a, b) if ka == 'plane' else (b, a)
            result['angle_deg'] = abs(90. - _angle(plane['normal'], axis['direction']))
            result['distance_mm'] = abs(_dot(_sub(axis['point'], plane['point']), plane['normal']))
    elif kind == 'parallel':
        result['angle_deg'] = parallel_off if same else abs(90. - between)
        result['measured'] = between
    elif kind == 'perpendicular':
        result['angle_deg'] = abs(90. - between) if same else parallel_off
        result['measured'] = between
    elif kind == 'distance':
        if same and ka == 'axis':
            # SolidWorks keeps the shortest distance between the two lines; it does not make them parallel (probe
            # p29: two axes 30 degrees apart kept their angle at 4 mm).
            across = _cross(da, db)
            length = math.sqrt(_dot(across, across))
            gap = (_line_distance(b['point'], a) if length < 1e-9 else
                   abs(_dot(_sub(b['point'], a['point']), [v / length for v in across])))
            result['measured'] = gap
            result['distance_mm'] = abs(gap - abs(value))
        else:
            # The side comes from the normal of a for two planes, from the normal of the plane for a plane and an
            # axis (in either order).
            plane, other = (a, b) if ka == 'plane' else (b, a)
            result['angle_deg'] = parallel_off if same else abs(90. - _angle(plane['normal'], other['direction']))
            signed = _dot(_sub(other['point'], plane['point']), plane['normal'])
            result['signed_mm'] = signed
            result['measured'] = signed
            result['distance_mm'] = abs(signed - value)
    elif kind == 'angle':
        result['measured'] = between
        result['angle_deg'] = min(abs(between - value), abs(between - (180. - value)))
    return result


def measure_width(walls, tab):
    """How a tab stands toward a centred width mate (6.46.0rc48): walls and tab are pairs of placed planes; distance_mm
    is how far the middle plane of the tab is from the middle plane of the walls (along the first wall's normal),
    angle_deg how far any of the four planes is from parallel (probe as4a: a tab 6 mm wide centred between walls 12
    mm apart, x 2.5 -> 0)."""
    normal = walls[0]['normal']
    middles = [sum(_dot(item['point'], normal) for item in pair) / 2. for pair in (walls, tab)]
    off = max((min(_angle(normal, item['normal']), 180. - _angle(normal, item['normal']))
               for item in list(walls) + list(tab)), default=0.)
    return {'distance_mm': abs(middles[1] - middles[0]), 'angle_deg': off, 'aligned': None,
            'measured': middles[1] - middles[0]}


def meets(kind, measured, align=None, tolerance_mm=NATIVE_MM, tolerance_deg=NATIVE_DEG):
    """(holds, reason): reason DISTANCE, ANGLE or ALIGNMENT when the measure of a mate is off."""
    if measured['distance_mm'] > tolerance_mm:
        return False, 'DISTANCE'
    if measured['angle_deg'] > tolerance_deg:
        return False, 'ANGLE'
    if align is not None and measured.get('aligned') is not None and measured['aligned'] != (align == 'aligned'):
        return False, 'ALIGNMENT'
    return True, None


def rounded_measure(measured):
    return {key: (round(value, 6) if isinstance(value, float) else value) for key, value in measured.items()}
