"""The groove recipe of shape programs; the other recipes (recess, inlay, raised_strip, facet)
are nodes of S1-S6 made by ShapeProgram. Pure and COM-free; mm.

Measured on SW2026 SP2.1 (6.41, outputs/mcp641/probe_s7.py):
- a sweep cut with a circular profile (IFeatureManager.CreateDefinition(swFmSweepCut = 18), CircularProfile=True,
  CircularProfileDiameter in m, FeatureScope=True, AutoSelect=False) along the spline of a 3D sketch (its segments
  selected with mark 4) with the target body selected with mark 8 cuts a groove exactly half the diameter deep
  under a projected curve: 0.15 mm at every point of a 0.3 mm groove on a cylinder and on a box; 0.06-0.11 s per cut;
- with the body given as ISweepFeatureData.FeatureScopeBodies instead of the mark SolidWorks made no feature;
- the groove ends flat at the ends of the path; the body takes the name of the cut (SweepCut).
"""

from __future__ import annotations

import bisect
import math

from .shape_freeform import FINE_ENDS, _curve_points, _error, dense_curve, dot, kept_indices, norm, sub, unit

KINK_DEG = 30.            # the line is split where its points turn more than this
MIN_PIECE_MM = 0.5        # pieces are not made shorter than this to keep them under max_piece_mm
MAX_JUMP_MM = 1.0
RUN_FLAT_MM = 1e-3        # the open end of a groove run lies in one plane within this


def turn_deg(a, b, c):
    """Angle in degrees between the chords a-b and b-c."""
    u, v = sub(b, a), sub(c, b)
    lu, lv = norm(u), norm(v)
    if lu < 1e-12 or lv < 1e-12:
        return 0.
    cosine = max(-1., min(1., sum(x * y for x, y in zip(u, v)) / (lu * lv)))
    return math.degrees(math.acos(cosine))


def runs_at_kinks(points, limit=KINK_DEG):
    """The point list split at the points where it turns more than limit degrees (each run keeps the kink point)."""
    runs, start = [], 0
    for i in range(1, len(points) - 1):
        if turn_deg(points[i - 1], points[i], points[i + 1]) > limit:
            runs.append(points[start:i + 1])
            start = i
    runs.append(points[start:])
    return runs


def run_end(name, index, points):
    """Where a flat face closes an end of a groove run (index 0 or -1; points: the end of every rail in order): the
    centre of the points, or None when the rails meet there in one point or, pair by pair, along one line."""
    ring = [p for p, q in zip(points, list(points[1:]) + [points[0]]) if math.dist(p, q) > 1e-6]
    if len(ring) < 3:
        return None
    import numpy as np
    center = tuple(sum(p[k] for p in ring) / len(ring) for k in range(3))
    _, size, axes = np.linalg.svd(np.asarray(ring, float) - np.asarray(center))
    end = 'first' if index == 0 else 'last'
    if size[1] < 1e-4:
        raise _error('INVALID_RECIPE', f"groove_run '{name}': the {end} points of the rails lie on one line, but not "
                     'pair by pair: where the depth runs out to nothing give the floor rail the last point of one of '
                     'the rails beside it (or end in a section with some depth, or in one common point)',
                     component=name, end=end)
    deviation = float(np.abs((np.asarray(ring, float) - np.asarray(center)) @ axes[2]).max())
    if deviation > RUN_FLAT_MM:
        raise _error('PLANAR_SURFACE_NOT_PLANAR', f"groove_run '{name}': the {end} points of the rails lie up to "
                     f'{deviation:.3g} mm off one plane (at most {RUN_FLAT_MM} mm): a flat face closes that end',
                     component=name, end=end, deviation_mm=round(deviation, 4))
    return center


def length(points):
    return sum(math.dist(a, b) for a, b in zip(points, points[1:]))


def piece_bounds(cumulative, max_piece_mm):
    """Indices of the dense samples where the pieces of a run meet, its ends included: about equal pieces, each at
    most max_piece_mm along the spline (as long as that keeps them MIN_PIECE_MM long)."""
    total, last = cumulative[-1], len(cumulative) - 1
    count = max(1, math.ceil(total / max_piece_mm - 1e-9))
    while True:
        bounds = [0]
        for k in range(1, count):
            goal = total * k / count
            i = bisect.bisect_left(cumulative, goal)
            if i > 0 and goal - cumulative[i - 1] <= cumulative[i] - goal:
                i -= 1
            if bounds[-1] < i < last:
                bounds.append(i)
        bounds.append(last)
        longest = max(cumulative[b] - cumulative[a] for a, b in zip(bounds, bounds[1:]))
        if longest <= max_piece_mm + 1e-9 or total / (count + 1) < MIN_PIECE_MM:
            return bounds
        count += 1


def run_pieces(run, max_piece_mm, offset):
    """The pieces of one run of a groove line: the samples to project (every projection step, and the fine steps
    at both ends of each piece, where the spline of the piece ends) and the span of the line each lies on."""
    dense, steps = dense_curve(run)
    spans = len(run) - 1
    cumulative = [0.]
    for a, b in zip(dense, dense[1:]):
        cumulative.append(cumulative[-1] + math.dist(a, b))
    bounds = piece_bounds(cumulative, max_piece_mm)
    pieces = []
    for first, last in zip(bounds, bounds[1:]):
        keep = kept_indices(first, last)
        pieces.append({'samples': [tuple(float(v) for v in dense[i]) for i in keep],
                       'source': [offset + min(i // (steps * FINE_ENDS), spans - 1) + 1 for i in keep],
                       'length_mm': round(cumulative[last] - cumulative[first], 4)})
    return pieces


def plan_groove(name, g, planned):
    """The native definition of a groove: its host, the pieces of the line (samples to project, before the
    projection), width, depth and the sideways move of the tube centre."""
    host = g['seeds'][0]
    points = _curve_points(g['points'], name, 'groove', False)
    width = float(g['width'])
    if not width > 0:
        raise _error('INVALID_RECIPE', f"groove '{name}': width must be positive (got {width:g})", component=name,
                     value=width)
    vee, square, angle = g.get('profile') == 'v', g.get('profile') == 'rect', None
    if vee:
        angle = float(g['angle']) if g.get('angle') is not None else (
            90. if g.get('depth') is None else 2 * math.degrees(math.atan2(width / 2, max(float(g['depth']), 1e-12))))
        if not 10 <= angle <= 170:
            raise _error('INVALID_RECIPE', f"groove '{name}': the walls of a V stand 10 to 170 degrees apart (got "
                         f'{angle:.4g})', component=name, value=angle)
    depth = width / 2 / math.tan(math.radians(angle / 2)) if vee else (
        width / 2 if g.get('depth') is None else float(g['depth']))
    if square and not depth > 0:
        raise _error('INVALID_RECIPE', f"groove '{name}': depth must be positive (got {depth:g})", component=name,
                     value=depth)
    if not vee and not square and not 0 < depth < width:
        raise _error('INVALID_RECIPE', f"groove '{name}': depth is above 0 and below the width ({width:g}): the tube "
                     'of the groove is width across', component=name, value=depth)
    direction = None
    if g.get('direction') is not None:
        direction = unit(g['direction'], 'INVALID_DIRECTION', f"groove '{name}': the direction is zero", component=name)
    if not vee and not square and abs(depth - width / 2) > 1e-9 and direction is None:
        raise _error('INVALID_RECIPE', f"groove '{name}': a depth other than half the width moves the tube along the "
                     'projection: give direction=(x, y, z) into the host', component=name)
    max_piece = float(g['max_piece_mm'])
    if not max_piece >= 1:
        raise _error('INVALID_RECIPE', f"groove '{name}': max_piece_mm is at least 1 (got {max_piece:g})",
                     component=name, value=max_piece)
    pieces, offset = [], 0
    for run in runs_at_kinks(points):
        pieces.extend(run_pieces(run, max_piece, offset))
        offset += len(run) - 1
    return {'host': host, 'points': points, 'width': width, 'depth': depth, 'direction': direction,
            'sink_mm': 0. if vee or square else depth - width / 2, 'max_piece_mm': max_piece, 'max_jump_mm': MAX_JUMP_MM,
            'pieces': pieces, 'runs': len(runs_at_kinks(points)),
            **({'profile': 'v', 'angle': angle} if vee else {'profile': 'rect'} if square else {})}


def start_direction(points):
    """The way a line sets off from its first point (unit): the parabola through its first three points."""
    a, b = points[0], points[1]
    if len(points) < 3:
        return unit(sub(b, a))
    c = points[2]
    h, k = math.dist(a, b), math.dist(b, c)
    first, second = (tuple((q - p) / size for p, q in zip(*pair)) for pair, size in (((a, b), h), ((b, c), k)))
    return unit(tuple(x - h * (y - x) / (h + k) for x, y in zip(first, second)))


def across(along, outward):
    """(way out, way to the side) of a section across a line that sets off along along on a surface facing outward."""
    lean = dot(outward, along)
    out = unit(tuple(o - lean * t for o, t in zip(outward, along)), 'GROOVE_NATIVE_FAILED',
               'The groove runs along the direction it is cut in')
    return out, (along[1] * out[2] - along[2] * out[1], along[2] * out[0] - along[0] * out[2],
                 along[0] * out[1] - along[1] * out[0])


def square_section(point, along, outward, width, depth):
    """The four corners of a slot with a flat floor across a line at a point; its walls go on above the surface."""
    out, side = across(along, outward)
    above, half = max(.25 * depth, .05 * width, .05), width / 2
    return [tuple(p + level * o + sign * half * s for p, o, s in zip(point, out, side))
            for sign, level in ((-1., -depth), (1., -depth), (1., above), (-1., above))]


def section_corners(plan, point, along, outward):
    """The corners of the section of a V or a square groove at the start of a piece."""
    section = square_section if plan['profile'] == 'rect' else vee_section
    return section(point, along, outward, plan['width'], plan['depth'])


def vee_section(point, along, outward, width, depth):
    """The three corners of the V across a line at a point: the walls go on above the surface, so a curved surface is
    cut to the full width."""
    out, side = across(along, outward)
    above = max(.25 * depth, .05)
    half = width / 2 * (1 + above / depth)
    return [tuple(p - depth * o for p, o in zip(point, out))] + [
        tuple(p + above * o + sign * half * s for p, o, s in zip(point, out, side)) for sign in (1., -1.)]


def groove_projection_plan(name, plan, piece):
    """What check_projection needs for one piece of a groove."""
    return {'samples': piece['samples'], 'source': piece['source'], 'max_jump_mm': plan['max_jump_mm'],
            'host': plan['host']}
