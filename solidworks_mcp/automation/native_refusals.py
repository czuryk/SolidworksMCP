"""What made SolidWorks refuse a cap or a path, measured after the refusal.

SolidWorks gives no reason: InsertPlanarRefSurface and InsertCompositeCurve make nothing and answer nothing. The loop or
the pieces are still in the part, so their distance from a plane or from each other can be read there.
"""

from __future__ import annotations

import math

import numpy as np

FLAT_MM = 1e-3          # a loop this close to a plane counts as planar


def loop_plane(edges):
    """{'deviation_mm', 'at_mm'}: how far the points of a loop of edges lie off their best plane, and the farthest."""
    from .shape_sheets import edge_points
    points = np.asarray([p for edge in edges for p in edge_points(edge)], float)
    if len(points) < 3:
        return {}
    center = points.mean(axis=0)
    _, _, axes = np.linalg.svd(points - center, full_matrices=False)
    off = np.abs((points - center) @ axes[2])
    k = int(np.argmax(off))
    return {'deviation_mm': round(float(off[k]), 5), 'at_mm': [round(float(v), 3) for v in points[k]]}


def joint_gaps(features):
    """The widest gap between neighbouring pieces of a path: {'gap_mm', 'between': [names], 'at_mm'}, {} when they
    cannot be read."""
    from .com_utils import com_get
    from .sweep_checked import path_geometry
    lines = []
    for feature in features:
        try:
            points = path_geometry(feature)['points']
        except Exception:
            return {}
        lines.append((str(com_get(feature, 'Name')), points[0], points[-1]))
    widest = {}
    for (first, *ends), (second, *starts) in zip(lines, lines[1:]):
        gap, at = min(((math.dist(a, b), a) for a in ends for b in starts), key=lambda found: found[0])
        if not widest or gap > widest['gap_mm']:
            widest = {'gap_mm': round(gap, 6), 'between': [first, second], 'at_mm': [round(float(v), 3) for v in at]}
    return widest
