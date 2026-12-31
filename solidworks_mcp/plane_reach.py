"""Which bodies a half space of a program cuts and where its copies lie; COM-free.

model.half_space without size is sized to what it cuts, and it looked only at the
other inputs of the combine that takes it. A half space united with a box and then subtracted from a body was sized to
the box: a 30 mm square was cut where 413 mm were needed, without a word. The walk follows the half space through
unions, placements, mirrors and patterns to every body it takes material from.
"""

from __future__ import annotations

import math

import numpy as np


def _moved(node, planes):
    """The planes [(point, normal)] of a tool after a placement, a scale, a mirror or a pattern: one set per copy."""
    from .shape_draft import _rotation
    from .shape_motions import mirror_motion, pattern_motions, points, scaling
    g, kind = node['geometry'], node['kind']
    if kind == 'place':
        motions = [np.column_stack([_rotation(g['rotation']), np.asarray(g['origin'], float)])]
    elif kind == 'scale':
        # A stretch turns the normal of a slanted plane: it goes by the inverse of the factors.
        motion, inverse = scaling(g['factors'], g['about']), 1 / np.asarray(g['factors'], float)
        return [(points(motion, p), n * inverse / np.linalg.norm(n * inverse)) for p, n in planes]
    else:
        motions = [mirror_motion(g)] if kind == 'mirror' else pattern_motions(g)
    return [(points(motion, p), motion[:, :3] @ n) for motion in motions for p, n in planes]


def plane_reach(nodes, name, point, normal):
    """What a half space does in a compiled program: (cuts, keeps).

    cuts: [{'node', 'target', 'planes', 'whole'}], a difference that takes the half space, or something it is part of,
    away from the target; keeps: the same for an intersection, which keeps the side of the half space ('targets').
    planes: [(point, normal)], one per copy of the half space in that tool. whole: nothing was cut out of the tool on
    the way, so no material of the target may stay beyond the planes."""
    tools = {name: ([(np.asarray(point, float), np.asarray(normal, float))], True)}
    cuts, keeps = [], []
    for node in nodes:
        g, kind = node.get('geometry') or {}, node.get('kind')
        seeds = list(g.get('seeds') or [])
        inside = [seed for seed in seeds if seed in tools]
        if not inside or node['id'] in tools:
            continue
        planes = [plane for seed in inside for plane in tools[seed][0]]
        whole = all(tools[seed][1] for seed in inside)
        if kind in ('place', 'mirror', 'pattern', 'scale'):
            tools[node['id']] = (_moved(node, planes), whole)
        elif kind == 'combine' and g.get('operation') == 'union':
            tools[node['id']] = (planes, whole)
        elif kind == 'combine' and g.get('operation') == 'difference':
            if seeds[0] in tools:
                tools[node['id']] = (tools[seeds[0]][0], False)
            else:
                for target in seeds[:int(g.get('targets') or 1)]:
                    cuts.append({'node': node['id'], 'target': target, 'planes': planes, 'whole': whole})
        elif kind == 'combine' and g.get('operation') == 'intersection':
            others = [seed for seed in seeds if seed not in tools]
            if others:
                keeps.append({'node': node['id'], 'targets': others, 'planes': planes, 'whole': whole})
            else:
                tools[node['id']] = (planes, False)
        else:
            tools[node['id']] = (planes, False)
    return cuts, keeps


def farthest(points, box):
    """The largest distance from any of the points to a corner of a box ((low), (high))."""
    low, high = ([float(v) for v in side] for side in box)
    return max(math.dist([float(v) for v in point], (x, y, z)) for point in points
               for x in (low[0], high[0]) for y in (low[1], high[1]) for z in (low[2], high[2]))


def target_box(name, nodes, drafted):
    """The box of a drafted component: its convex pieces, else its exact solid (a thickened or knitted sheet has no
    pieces, R-01 left those with the 60 mm square of a provisional slab). None when neither exists.

    The exact draft runs over the program up to the component, so its parts are reused by the draft that follows."""
    from .shape_draft import _bounds, draft_components, item_bounds
    item = drafted.get(name)
    box = _bounds(item['pieces']) if item else None
    if box:
        return box
    position = next((index for index, node in enumerate(nodes) if node['id'] == name), None)
    if position is None:
        return None
    try:
        exact = draft_components({'nodes': nodes[:position + 1]})
        bounds = item_bounds(exact[name]) if exact[name].get('solid') is not None or exact[name]['pieces'] else None
    except Exception:
        return None
    return None if bounds is None else ([round(float(v), 2) for v in bounds[0]], [round(float(v), 2) for v in bounds[1]])
