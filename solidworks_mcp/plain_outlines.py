"""Constant outlines drawn as plain sketch lines: which ones, their record and what an edit moves; COM-free
(6.46.0rc68).

The compiler drew every side of an outline as a curve by formula, so that a side bound to a parameter follows it inside
SolidWorks. SolidWorks solves all formula curves of a sketch again after each new one: 26 sides take 4.7 s, and of the
40 564 curves in 216 real programs 30 863 are straight and follow no parameter. As plain lines the same outline takes
0.3 s, a rebuild a quarter of the time (12 prisms of 26 sides: 2.6 s to 0.6 s) and the file is a third smaller.

An outline of three or more sides is drawn with plain lines when every side is straight and none follows a parameter;
one side that is bent or bound to a parameter keeps the whole sketch on formula curves. Sketches of one curve (a path, a
radius, a direction) stay as they were: nothing is gained there.

The corners are fixed, so the sketch is fully defined and no corner is dragged by accident. The record names such a side
with 'entity': 'line' and holds the same expressions as for a curve, without a persistent id: an edit finds the corners by
their coordinates and moves them in the open sketch, so the lines and the faces made from them keep their identity.
A recorded side without 'entity' is a formula curve, as in every part made before.

SOLIDWORKS_MCP_PLAIN_LINES=off draws formula curves everywhere again; parts with plain lines are edited all the same.
"""

from __future__ import annotations

import ast
import math
import os
from collections import namedtuple
from functools import lru_cache

from .shape_program import ProgramError

ENTITY = 'line'
LEAST_SIDES = 3
SAME_MM = 1e-6              # ends of two sides this close are one corner
SHORTEST_MM = 1e-4          # an outline with a shorter side stays on formula curves
OTHER_WAYS = ('chord', 'circle_through_tip', 'circle', 'slot', 'segments_model', 'polygon_model')

Outline = namedtuple('Outline', 'corners sides')        # corners in mm, sides as pairs of corner numbers

_FUNCTIONS = {'sqr': math.sqrt, 'sqrt': math.sqrt, 'sin': math.sin, 'cos': math.cos}


def _linear(node):
    """(value at t = 0, slope) of an expression that is linear in t, None for any other."""
    if isinstance(node, ast.Constant):
        return float(node.value), 0.
    if isinstance(node, ast.Name):
        return (0., 1.) if node.id == 't' else None
    if isinstance(node, ast.UnaryOp):
        inner = _linear(node.operand)
        if inner is None or isinstance(node.op, ast.UAdd):
            return inner
        return -inner[0], -inner[1]
    if isinstance(node, ast.Call):
        inner = _linear(node.args[0]) if len(node.args) == 1 else None
        function = _FUNCTIONS.get(getattr(node.func, 'id', ''))
        return None if inner is None or inner[1] or function is None else (function(inner[0]), 0.)
    if not isinstance(node, ast.BinOp):
        return None
    left, right = _linear(node.left), _linear(node.right)
    if left is None or right is None:
        return None
    if isinstance(node.op, ast.Add):
        return left[0] + right[0], left[1] + right[1]
    if isinstance(node.op, ast.Sub):
        return left[0] - right[0], left[1] - right[1]
    if isinstance(node.op, ast.Mult) and not (left[1] and right[1]):
        return left[0] * right[0], left[0] * right[1] + left[1] * right[0]
    if isinstance(node.op, ast.Div) and not right[1] and right[0]:
        return left[0] / right[0], left[1] / right[0]
    if isinstance(node.op, ast.Pow) and not left[1] and not right[1]:
        return left[0] ** right[0], 0.
    return None


@lru_cache(maxsize=65536)
def linear(text):
    """(value at t = 0, slope) of a native expression without a parameter that is linear in t, None for any other."""
    if '"' in text:
        return None
    try:
        return _linear(ast.parse(text.strip().replace('^', '**'), mode='eval').body)
    except (SyntaxError, ValueError, ArithmeticError, TypeError):
        return None


def side(curve, mode):
    """The two ends (x, y, z) in mm of a planned or recorded curve that is straight and follows no parameter; None for
    any other. A flat sketch has z = 0."""
    parts = [linear(text) for text in curve['xyz'][:3 if mode == '3d' else 2]]
    if None in parts:
        return None
    parts += [(0., 0.)] * (3 - len(parts))
    return tuple(tuple(start + slope * t for start, slope in parts) for t in curve['range'])


def outline(curves, mode):
    """The Outline of these curves when all of them are plain sides that meet two by two, else None."""
    if mode not in ('2d', '3d') or len(curves) < LEAST_SIDES:
        return None
    corners, sides, met = [], [], []

    def corner(point):
        for index in range(len(corners) - 1, -1, -1):
            if math.dist(corners[index], point) <= SAME_MM:
                break
        else:
            index = len(corners)
            corners.append(point)
            met.append(0)
        met[index] += 1
        return index
    for curve in curves:
        ends = side(curve, mode)
        if ends is None or math.dist(*ends) < SHORTEST_MM:
            return None
        sides.append((corner(ends[0]), corner(ends[1])))
    return Outline(corners, sides) if max(met) <= 2 else None


def enabled():
    return str(os.environ.get('SOLIDWORKS_MCP_PLAIN_LINES', '')).strip().lower() not in ('0', 'off', 'false', 'no')


def planned(sketch):
    """The Outline of a planned sketch the compiler draws with plain lines; None: formula curves."""
    if not enabled() or sketch.get('role') or any(sketch.get(key) for key in OTHER_WAYS):
        return None
    return outline(sketch['curves'], sketch['mode'])


def is_line(curve):
    """Whether a recorded curve is a plain line in the part."""
    return curve.get('entity') == ENTITY


def by_sketch(curves):
    """{sketch: its recorded plain lines in their order}."""
    found = {}
    for curve in curves or []:
        if is_line(curve):
            found.setdefault(curve['sketch'], []).append(curve)
    for members in found.values():
        members.sort(key=lambda curve: curve['index'])
    return found


def whole(curves, touched):
    """The recorded plain lines of every outline one of whose sides is among `touched`: an edit that builds something else
    names the sides that change only, and a corner is found on the whole outline."""
    names = {curve['sketch'] for curve in touched if is_line(curve)}
    return [curve for curve in curves if is_line(curve) and curve['sketch'] in names]


def moves(old, new, mode):
    """[(corner now, corner planned)] that turn a recorded outline into the planned one, None when moving corners does not
    do it: a side is bent or follows a parameter now, or other sides meet than before."""
    before, after = outline(old, mode), outline(new, mode)
    if before is None or after is None or before.sides != after.sides:
        return None
    return list(zip(before.corners, after.corners))


def _same(old, new):
    return old['xyz'] == new['xyz'] and old['range'] == new['range']


def redrawn(native, specs):
    """Components of a part whose outline of plain lines the new plan cannot get by moving corners: they are built
    again, like a component of another topology."""
    lines, found = by_sketch(native.get('curves')), set()
    if not lines:
        return found
    for spec in specs:
        for sketch in spec.get('sketches') or []:
            old, new = lines.get(sketch['name']), sketch['curves']
            if old is None or len(old) != len(new) or all(map(_same, old, new)):
                continue
            if moves(old, new, sketch['mode']) is None:
                found.add(spec['id'])
    return found


def planned_moves(lines, curves):
    """{sketch: (mode, [(corner now, corner planned)], recorded lines, planned curves)} of the outlines an edit changes.
    curves: {(sketch, index): planned curve}."""
    found = {}
    for name, members in by_sketch(lines).items():
        new = [curves[(name, old['index'])] for old in members]
        if all(map(_same, members, new)):
            continue
        moved = moves(members, new, members[0]['mode'])
        if moved is None:
            raise ProgramError('TOPOLOGY_CHANGE_REQUIRED', f'The outline {name} is drawn with plain lines and one of its '
                               'sides is bent or follows a parameter now: its component has to be built again', sketch=name)
        found[name] = members[0]['mode'], moved, members, new
    return found


def axis_reach(shape):
    """(start, end) in m of the centre line of a revolve along its axis: -1 mm to 100 mm as ever, further where a corner
    stands there. SolidWorks makes one point of the two, and a later edit would take the axis along with the corner."""
    ends = [-1., 100.]
    for place, step in enumerate((-1.37, 1.37)):
        while shape and any(abs(math.hypot(*corner) - abs(ends[place])) < .01 for corner in shape.corners):
            ends[place] += step
    return ends[0] * .001, ends[1] * .001


def recorded(spec):
    """The record of the lines of a sketch."""
    return [{'sketch': spec['name'], 'index': index, 'mode': spec['mode'], 'entity': ENTITY, **curve}
            for index, curve in enumerate(spec['curves'])]
