"""Placement of assembly components: IMathTransform.ArrayData <-> mm and degrees. Pure, COM-free.

Measured on SolidWorks 2026 SP2.1 (06.12 and 12.12.2026): ArrayData of IComponent2.Transform2 holds 16 numbers, the
rotation block row by row, where row i is the image of axis i of the part in assembly coordinates (a part along +Y
with row Y = (-1, 0, 0) lay along -X; a lid with rows (0, 0, -1), (0, 1, 0), (1, 0, 0) is turned 90 degrees about
Y), then the translation in metres, the scale and three unused numbers. The same 16 numbers go into
IAssemblyDoc.AddComponents3 and IMathUtility.CreateTransform and read back unchanged.

A point p of the part lands at M p + t in the assembly, where M is the usual rotation matrix (column vectors) and
the rows of the block are the columns of M. rotate is given as rotations about the assembly axes through the
component origin, applied in the order given (extrinsic, the same convention as model.frame of a shape program,
here in degrees): ('y', 180) or [('x', 90), ('z', 45)], or as {'axes': [x row, y row, z row]} (the images of the
part axes). placement() answers the rotation as extrinsic X, then Y, then Z angles.
"""

from __future__ import annotations

import math

AXES = {'x': 0, 'y': 1, 'z': 2}
MM_DIGITS = 9            # 1e-9 mm: well below the 1e-6 mm a placement is checked to
DEGREE_DIGITS = 9
UNIT_TOLERANCE = 1e-6    # axes given as rows must be orthonormal to this


class PlacementError(ValueError):
    """An at or rotate the placement cannot use (the message says what is expected)."""


def _number(value, what):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise PlacementError(f'{what} must be a finite number')
    return float(value)


def _exact_trig(degrees):
    """(sin, cos) with exact zeros and ones at multiples of 90 degrees."""
    quarter = degrees / 90.
    if abs(quarter - round(quarter)) < 1e-12:
        return ((0., 1.), (1., 0.), (0., -1.), (-1., 0.))[int(round(quarter)) % 4]
    radians = math.radians(degrees)
    return math.sin(radians), math.cos(radians)


def axis_rotation(axis, degrees):
    """3 x 3 matrix (rows) of a right-handed rotation about an assembly axis, column-vector convention."""
    if not isinstance(axis, str) or axis.lower() not in AXES:
        raise PlacementError("a rotation axis is 'x', 'y' or 'z'")
    s, c = _exact_trig(_number(degrees, 'a rotation angle'))
    index = AXES[axis.lower()]
    if index == 0:
        return [[1., 0., 0.], [0., c, -s], [0., s, c]]
    if index == 1:
        return [[c, 0., s], [0., 1., 0.], [-s, 0., c]]
    return [[c, -s, 0.], [s, c, 0.], [0., 0., 1.]]


def multiply(a, b):
    return [[sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3)] for i in range(3)]


def transpose(m):
    return [[m[j][i] for j in range(3)] for i in range(3)]


IDENTITY = [[1., 0., 0.], [0., 1., 0.], [0., 0., 1.]]


def rotation(rotate):
    """M (rows) of a rotate value: None, (axis, degrees), [(axis, degrees), ...] in order, or {'axes': rows}."""
    if rotate is None:
        return [row[:] for row in IDENTITY]
    if isinstance(rotate, dict):
        if set(rotate) != {'axes'}:
            raise PlacementError("rotate as a dict is {'axes': [x row, y row, z row]}")
        rows = rotate['axes']
        if (not isinstance(rows, (list, tuple)) or len(rows) != 3 or
                any(not isinstance(row, (list, tuple)) or len(row) != 3 for row in rows)):
            raise PlacementError('axes are three rows of three numbers: the images of the part axes X, Y, Z')
        rows = [[_number(v, 'an axis component') for v in row] for row in rows]
        for i in range(3):
            for j in range(3):
                dot = sum(rows[i][k] * rows[j][k] for k in range(3))
                if abs(dot - (1. if i == j else 0.)) > UNIT_TOLERANCE:
                    raise PlacementError('axes must be orthonormal unit rows')
        if determinant(rows) < 0:
            raise PlacementError('axes must be right-handed (a mirror is no placement)')
        return transpose(rows)
    if (isinstance(rotate, (list, tuple)) and len(rotate) == 2 and isinstance(rotate[0], str)):
        rotate = [rotate]
    if not isinstance(rotate, (list, tuple)) or not rotate:
        raise PlacementError("rotate is ('y', 180), a list of such pairs, or {'axes': rows}")
    total = [row[:] for row in IDENTITY]
    for item in rotate:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            raise PlacementError("every rotation is a pair (axis, degrees), e.g. ('z', 90)")
        total = multiply(axis_rotation(item[0], item[1]), total)
    return total


def determinant(m):
    return (m[0][0] * (m[1][1] * m[2][2] - m[1][2] * m[2][1]) - m[0][1] * (m[1][0] * m[2][2] - m[1][2] * m[2][0]) +
            m[0][2] * (m[1][0] * m[2][1] - m[1][1] * m[2][0]))


def vector(value, what='at'):
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise PlacementError(f'{what} is [x, y, z] in mm')
    return [_number(v, what) for v in value]


def matrix16(at=(0., 0., 0.), rotate=None):
    """The 16 numbers of ArrayData for a component placed with its origin at at (mm) and turned by rotate."""
    m = rotation(rotate)
    offset = vector(at)
    rows = transpose(m)
    return [v for row in rows for v in row] + [v / 1000. for v in offset] + [1., 0., 0., 0.]


def _clean(value, digits):
    value = round(float(value), digits)
    return 0. if value == 0 else value


def euler_xyz(m):
    """(a, b, c) degrees with M = Rz(c) Ry(b) Rx(a): extrinsic X, then Y, then Z."""
    sine = max(-1., min(1., -m[2][0]))
    b = math.degrees(math.asin(sine))
    if math.sqrt(m[0][0] ** 2 + m[1][0] ** 2) > 1e-9:
        a = math.degrees(math.atan2(m[2][1], m[2][2]))
        c = math.degrees(math.atan2(m[1][0], m[0][0]))
    else:
        # Gimbal lock: Y at +-90 degrees; the X and Z turns are one rotation, all of it put on X.
        a = math.degrees(math.atan2(-m[1][2], m[1][1]))
        c = 0.
    return a, b, c


def placement(array):
    """{'at': [x, y, z] mm, 'rotate': [[axis, degrees], ...] (extrinsic X, Y, Z; zeros left out), 'axes': rows,
    'scale'} of ArrayData."""
    values = [float(v) for v in list(array)]
    if len(values) < 13:
        raise PlacementError('ArrayData has 16 numbers')
    rows = [values[0:3], values[3:6], values[6:9]]
    m = transpose(rows)
    angles = euler_xyz(m)
    rotate = [[axis, _clean(angle, DEGREE_DIGITS)] for axis, angle in zip('xyz', angles)
              if abs(angle) > 10 ** -DEGREE_DIGITS]
    answer = {'at': [_clean(v * 1000., MM_DIGITS) for v in values[9:12]], 'rotate': rotate,
              'axes': [[_clean(v, 12) for v in row] for row in rows]}
    if abs(values[12] - 1.) > 1e-12:
        answer['scale'] = values[12]
    return answer


def apply(array, point):
    """A point of the part (mm) in assembly mm."""
    values = [float(v) for v in list(array)]
    rows = [values[0:3], values[3:6], values[6:9]]
    p = vector(point, 'point')
    return [sum(p[i] * rows[i][j] for i in range(3)) + values[9 + j] * 1000. for j in range(3)]


def difference(before, after):
    """{'moved_mm': distance of the origins, 'turned_deg': angle of the relative rotation} between two placements."""
    a, b = [float(v) for v in list(before)], [float(v) for v in list(after)]
    moved = math.dist(a[9:12], b[9:12]) * 1000.
    ra = [a[0:3], a[3:6], a[6:9]]
    rb = [b[0:3], b[3:6], b[6:9]]
    # The relative rotation Q = Ra Rb^T: cos = (trace - 1) / 2, sin = |skew part| / 2. atan2 of both stays exact near
    # zero, where acos of the trace alone loses half the digits (1e-4 degrees from rows rounded to 1e-12).
    q = [[sum(ra[i][k] * rb[j][k] for k in range(3)) for j in range(3)] for i in range(3)]
    cosine = (q[0][0] + q[1][1] + q[2][2] - 1.) / 2.
    sine = math.sqrt((q[2][1] - q[1][2]) ** 2 + (q[0][2] - q[2][0]) ** 2 + (q[1][0] - q[0][1]) ** 2) / 2.
    turned = math.degrees(math.atan2(sine, cosine))
    return {'moved_mm': round(moved, 6), 'turned_deg': round(turned, 6)}


def same_placement(before, after, tolerance_mm=1e-6, tolerance_deg=1e-6):
    change = difference(before, after)
    return change['moved_mm'] <= tolerance_mm and change['turned_deg'] <= tolerance_deg
