"""The order in which the bodies of one component get their names, <name>_1, <name>_2, ... (6.46.0rc68).

SolidWorks lists the bodies a feature made in an order of its own that changes from build to build: of twelve rows of
three copies four had their names mixed up, and five others in the next build of the same program (30.12.2026). A name
has to mean the same body in every build (body_pairs, the STL of a body, a report), so copies are named in the order of
their seeds, copy after copy along the row or round the axis, and the pieces of a cut by their place.
"""

from __future__ import annotations

import math

import numpy as np

from ..shape_motions import mirror_motion, points as moved, shift, turn
from .shape_freeform import mass

ONE_PLACE_MM = .01          # centres this close along an axis count as one place


def by_seeds(seeds, bodies, motions):
    """The bodies as the motions (3x4 matrices in mm) carry the seeds: all seeds by the first motion, then by the next.
    seeds: [(volume, centre)]. The order alone is decided here: a body no seed answers for comes at the end."""
    found = [(body, *mass([body])) for body in bodies]
    order = []
    for motion in motions:
        for volume, centre in seeds:
            if not found:
                break
            wanted = moved(motion, [centre])[0]
            best = min(range(len(found)), key=lambda index: math.dist(found[index][2], wanted) +
                       abs(found[index][1] - volume) / max(volume, 1e-9))
            order.append(found.pop(best)[0])
    return order + [body for body, _, _ in found]


def seed_facts(bodies):
    return [mass([body]) for body in bodies]


def pattern_motions(info):
    """The motions of a native row or circle ('pattern' of its recipe) to its copies."""
    if 'step' in info:
        return [shift([value * number for value in info['step']]) for number in range(1, info['count'])]
    angle = math.radians(info.get('angle') or 360. / info['count'])
    return [turn(info['center'], info['direction'], angle * number) for number in range(1, info['count'])]


def placement_motion(steps):
    """The one motion the steps of a placement (shape_equations.placement_steps) make together."""
    whole = np.eye(4)
    for step in steps:
        if step['kind'] == 'rotate':
            axis = [0.] * 3
            axis['XYZ'.index(step['axis'])] = float(step['direction'])
            one = turn((0., 0., 0.), axis, step['value'])
        else:
            one = shift([(step['axes'].get(name) or {}).get('value', 0.) for name in 'XYZ'])
        whole = np.vstack([one, [0., 0., 0., 1.]]) @ whole
    return whole[:3]


def _ranks(values):
    """The rank of each value; one that lies within ONE_PLACE_MM above another shares its rank. Rounding would part two
    equal values of which noise in the last digit puts one on either side of a half."""
    order = sorted(range(len(values)), key=values.__getitem__)
    ranks = [0] * len(values)
    for lower, at in zip(order, order[1:]):
        ranks[at] = ranks[lower] + (values[at] - values[lower] > ONE_PLACE_MM)
    return ranks


def by_place(bodies):
    """Pieces from left to right, those at one X from below, then from the back, round one centre (the core and the ring
    of a round cut) the smaller first."""
    if len(bodies) < 2:
        return list(bodies)
    volumes, centres = zip(*(mass([body]) for body in bodies))
    ranks = list(zip(*(_ranks(values) for values in zip(*(centre or (0., 0., 0.) for centre in centres))), volumes))
    return [bodies[index] for index in sorted(range(len(bodies)), key=ranks.__getitem__)]


__all__ = ['by_place', 'by_seeds', 'mirror_motion', 'pattern_motions', 'placement_motion', 'seed_facts']
