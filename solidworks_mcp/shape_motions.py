"""Motions of whole bodies in shape programs: the copies of a pattern, the image in a plane, a scale.

COM-free. A motion is a 3x4 matrix in mm (rows): model point p goes to M[:, :3] p + M[:, 3]. The draft moves its
solids by these matrices and the native build makes the same motion, so both have the copies at the same places.

Measured on SW2026 SP2.1 (28.12.2026, outputs of the probes): IFeatureManager.InsertMoveCopyBody2 turns by all three
of its angles in one feature about its rotation point, R = Rx(third) Ry(second) Rz(first), and leaves out a shift
given with them; FeatureCircularPattern5 takes the angle between neighbours (EqualSpacing False); InsertScale(1, ...)
scales about the model origin.
"""

from __future__ import annotations

import math

import numpy as np

AXES = 'XYZ'
MIRROR_NORMALS = {'Right': (1., 0., 0.), 'Top': (0., 1., 0.), 'Front': (0., 0., 1.)}
SMALL_TURN = 1e-9            # rad: below this a motion only shifts
FAR_POINT_MM = 1e6           # a rotation point farther away than this is no point to give SolidWorks
SAME = 1e-9


def _unit(vector):
    vector = np.asarray(vector, float)
    size = float(np.linalg.norm(vector))
    if size < 1e-12:
        raise ValueError('a direction has no length')
    return vector / size


def turn(point, direction, angle):
    """The turn by angle (rad, right-hand) about the line through point along direction."""
    e = _unit(direction)
    point = np.asarray(point, float)
    cross = np.array([[0, -e[2], e[1]], [e[2], 0, -e[0]], [-e[1], e[0], 0]])
    matrix = math.cos(angle) * np.eye(3) + math.sin(angle) * cross + (1 - math.cos(angle)) * np.outer(e, e)
    return np.column_stack([matrix, point - matrix @ point])


def shift(vector):
    return np.column_stack([np.eye(3), np.asarray(vector, float)])


def reflection(origin, normal):
    """The image in the plane through origin with normal."""
    n = _unit(normal)
    matrix = np.eye(3) - 2 * np.outer(n, n)
    return np.column_stack([matrix, 2 * float(np.dot(np.asarray(origin, float), n)) * n])


def scaling(factors, about):
    """The scale by three factors along X, Y and Z that leaves the point about where it is."""
    matrix = np.diag([float(v) for v in factors])
    about = np.asarray(about, float)
    return np.column_stack([matrix, about - matrix @ about])


def points(matrix, vertices):
    """Model points moved by a motion."""
    matrix = np.asarray(matrix, float)
    return np.asarray(vertices, float) @ matrix[:, :3].T + matrix[:, 3]


# ---------------------------------------------------------------------------------------------
# The geometry of program nodes
# ---------------------------------------------------------------------------------------------

def pattern_turn(g):
    """The angle (rad) between neighbours of a pattern about an axis: angle= or the full circle over count."""
    return math.radians(float(g['angle'])) if g.get('angle') is not None else 2 * math.pi / int(g['count'])


def pattern_axis(g):
    """The unit direction of the axis of a pattern about an axis."""
    return _unit(g['direction']) if g.get('direction') is not None else np.eye(3)[AXES.index(g['axis'])]


def pattern_motions(g):
    """The motions of the copies of a pattern node, one per copy (the seed is none of them)."""
    if g.get('moves') is not None:
        return [np.asarray(move, float).reshape(3, 4) for move in g['moves']]
    if 'step' in g:
        return [shift(index * np.asarray(g['step'], float)) for index in range(1, int(g['count']))]
    axis, angle = pattern_axis(g), pattern_turn(g)
    return [turn(g['center'], axis, index * angle) for index in range(1, int(g['count']))]


def mirror_plane(g):
    """(origin, normal) of the plane of a mirror node: a default plane or the frame of a model.plane."""
    if g.get('frame') is not None:
        origin, normal = g['frame']
        return tuple(float(v) for v in origin), tuple(float(v) for v in _unit(normal))
    return (0., 0., 0.), MIRROR_NORMALS[g['plane']]


def mirror_motion(g):
    return reflection(*mirror_plane(g))


# ---------------------------------------------------------------------------------------------
# Along a curve
# ---------------------------------------------------------------------------------------------

def untwisted(path, tangents, first):
    """A direction square to the path carried along it without a twist (Wang et al. 2008, double reflection)."""
    path, tangents = np.asarray(path, float), np.asarray(tangents, float)
    carried = [np.asarray(first, float)]
    for index in range(len(path) - 1):
        side = carried[-1]
        chord = path[index + 1] - path[index]
        size = float(chord @ chord)
        if size > 1e-24:
            side = side - 2 / size * float(chord @ side) * chord
            along = tangents[index] - 2 / size * float(chord @ tangents[index]) * chord
        else:
            along = tangents[index]
        change = tangents[index + 1] - along
        size = float(change @ change)
        if size > 1e-24:
            side = side - 2 / size * float(change @ side) * change
        side = side - float(side @ tangents[index + 1]) * tangents[index + 1]
        carried.append(side / np.linalg.norm(side))
    return np.array(carried)


def path_tangents(path, closed=False):
    """Unit tangents of a densely sampled path: the parabola through neighbouring points."""
    path = np.asarray(path, float)
    if closed:
        path = np.vstack([path[-2], path, path[1]]) if np.allclose(path[0], path[-1]) else \
            np.vstack([path[-1], path, path[0]])
    steps = np.linalg.norm(np.diff(path, axis=0), axis=1)
    station = np.r_[0., np.cumsum(steps)]
    tangents = np.gradient(path, station, axis=0, edge_order=2 if len(path) > 2 else 1)
    if closed:
        tangents = tangents[1:-1]
    return tangents / np.linalg.norm(tangents, axis=1)[:, None]


def stations_along(path, count, spacing=None, closed=False):
    """The distances from the start of count places along a sampled path: evenly over all of it (a closed path has
    its start once), or spacing mm apart. (distances, length of the path)."""
    length = float(np.linalg.norm(np.diff(np.asarray(path, float), axis=0), axis=1).sum())
    if spacing is None:
        step = length / (count if closed else count - 1)
    else:
        step = float(spacing)
    return [index * step for index in range(count)], length


def frames_at(path, distances, closed=False, tangents=None):
    """[(point, 3x3 axes as columns)] at distances (mm) from the start of a sampled path; the first axis runs along
    the path, the others follow it without a twist. tangents: the unit tangents of the samples when they are known."""
    path = np.asarray(path, float)
    tangents = path_tangents(path, closed) if tangents is None else np.asarray(tangents, float)
    reference = np.eye(3)[int(np.argmin(np.abs(tangents[0])))]
    first = np.cross(tangents[0], reference)
    sides = untwisted(path, tangents, first / np.linalg.norm(first))
    station = np.r_[0., np.cumsum(np.linalg.norm(np.diff(path, axis=0), axis=1))]
    frames = []
    for distance in distances:
        value = min(max(float(distance), 0.), float(station[-1]))
        index = min(int(np.searchsorted(station, value, side='right')) - 1, len(path) - 2)
        size = station[index + 1] - station[index]
        share = (value - station[index]) / size if size > 1e-12 else 0.
        along = _unit((1 - share) * tangents[index] + share * tangents[index + 1])
        side = (1 - share) * sides[index] + share * sides[index + 1]
        side = _unit(side - float(side @ along) * along)
        frames.append(((1 - share) * path[index] + share * path[index + 1],
                       np.column_stack([along, side, np.cross(along, side)])))
    return frames


def along_motions(path, count, spacing=None, closed=False, follow=True, tangents=None):
    """The motions that take a body at the start of a sampled path to count - 1 more places along it, turned with the
    path (follow) or only shifted."""
    distances, _ = stations_along(path, count, spacing, closed)
    frames = frames_at(path, distances, closed, tangents)
    start, axes = frames[0]
    moves = []
    for point, here in frames[1:]:
        if follow:
            matrix = here @ axes.T
            moves.append(np.column_stack([matrix, point - matrix @ start]))
        else:
            moves.append(shift(point - start))
    return moves


# ---------------------------------------------------------------------------------------------
# What SolidWorks is asked to do
# ---------------------------------------------------------------------------------------------

def euler(matrix):
    """The angles (rad) R = Rx(third) Ry(second) Rz(first) in the order InsertMoveCopyBody2 takes them."""
    r = np.asarray(matrix, float)[:, :3]
    second = math.asin(max(-1., min(1., float(r[0, 2]))))
    if abs(math.cos(second)) > 1e-9:
        return math.atan2(-r[0, 1], r[0, 0]), second, math.atan2(-r[1, 2], r[2, 2])
    # Looking along the middle axis: the first and the third turn are one.
    return math.atan2(r[1, 0], r[1, 1]), second, 0.


def rigid_steps(matrix):
    """The Move/Copy features of a rigid motion: {'angles', 'about'} for a turn, {'shift'} for what is left."""
    matrix = np.asarray(matrix, float)
    r, t = matrix[:, :3], matrix[:, 3]
    angle = math.acos(max(-1., min(1., (float(np.trace(r)) - 1) / 2)))
    if angle < SMALL_TURN:
        return [{'shift': [float(v) for v in t]}]
    # The axis: the direction the turn leaves alone.
    values, vectors = np.linalg.eigh(r + r.T)
    axis = vectors[:, int(np.argmax(values))]
    along = float(t @ axis) * axis
    # A point of the axis: (I - R) p = the part of the shift across it.
    about, *_ = np.linalg.lstsq(np.eye(3) - r, t - along, rcond=None)
    if float(np.linalg.norm(about)) > FAR_POINT_MM:
        about, along = np.zeros(3), t
    steps = [{'angles': [float(v) for v in euler(r)], 'about': [float(v) for v in about]}]
    left = t - (np.asarray(about) - r @ about)
    if float(np.linalg.norm(left)) > 1e-7:
        steps.append({'shift': [float(v) for v in left]})
    return steps


def copy_features(name, moves):
    """The Move/Copy features of the copies of a pattern in tree order: {'copy' (from 1), 'first', 'step', 'feature'}.
    The first step of a copy makes it, a second one moves it on; the last feature of all has the name of the pattern."""
    rows = [{'copy': number, 'first': index == 0, 'step': step,
             'feature': f"{name}_{'Copy' if index == 0 else 'Shift'}{number}"}
            for number, move in enumerate(moves, start=1)
            for index, step in enumerate(rigid_steps(np.asarray(move, float).reshape(3, 4)))]
    rows[-1]['feature'] = name
    return rows


def step_motion(step):
    """The motion of one Move/Copy step (the inverse of rigid_steps, for its check)."""
    if 'shift' in step:
        return shift(step['shift'])
    first, second, third = step['angles']
    r = (turn((0, 0, 0), (1, 0, 0), third)[:, :3] @ turn((0, 0, 0), (0, 1, 0), second)[:, :3] @
         turn((0, 0, 0), (0, 0, 1), first)[:, :3])
    about = np.asarray(step['about'], float)
    return np.column_stack([r, about - r @ about])


def compose(outer, inner):
    outer, inner = np.asarray(outer, float), np.asarray(inner, float)
    return np.column_stack([outer[:, :3] @ inner[:, :3], outer[:, :3] @ inner[:, 3] + outer[:, 3]])
