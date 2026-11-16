"""Numeric geometry of surface_panel sectors, shared by the draft pieces and the draft solids.

A panel is one or two sectors swept about its axis: the section of a sector is a rectangle in
(radius, height) on a cylinder, or the band between two spheres between two heights; the sector
spans its two angles about the axis. A frame is its first sector minus the second (the opening).
"""

import math

import numpy as np

AXIS_VECTORS = {'X': (1., 0., 0.), 'Y': (0., 1., 0.), 'Z': (0., 0., 1.)}
ARC_STEPS = 24          # Points of a spherical arc of a section.


def radial(axis, degrees):
    """Unit vector away from the axis at a panel angle.

    Y: 0 = +Z toward +X; X: 0 = +Y toward +Z; Z: 0 = +X toward +Y. Every angle turns right-handed
    about its axis, as the native sweep and the draft solid do.
    """
    t = math.radians(degrees)
    s, c = math.sin(t), math.cos(t)
    return np.array({'Y': (s, 0., c), 'X': (0., c, s), 'Z': (c, s, 0.)}[axis])


def section(host, sector, steps=ARC_STEPS):
    """(radius, height) outline of a sector: a rectangle, or the band between two spheres."""
    inner, outer = sector['inner'], sector['outer']
    h0, h1 = sector['heights']
    if host == 'cylinder':
        return [(inner, h0), (outer, h0), (outer, h1), (inner, h1)]
    heights = np.linspace(h0, h1, steps + 1)
    return ([(math.sqrt(max(outer * outer - h * h, 0.)), float(h)) for h in heights] +
            [(math.sqrt(max(inner * inner - h * h, 0.)), float(h)) for h in heights[::-1]])


def sector_points(geometry, sector, angles, steps=ARC_STEPS):
    """Model points of the section of a sector at each of the given angles."""
    axis = geometry.get('axis', 'Y')
    origin = np.asarray(geometry.get('origin') or (0., 0., 0.), float)
    along = np.asarray(AXIS_VECTORS[axis])
    outline = section(geometry['host'], sector, steps)
    return np.array([origin + r * radial(axis, a) + h * along for a in angles for r, h in outline])


def convex_pieces(geometry, step_degrees=10.):
    """Convex pieces that cover the panel: its first sector in slices of at most step_degrees.

    Each slice is the section at its two ends and its middle, so the hull follows the arc to a
    few hundredths of a millimetre. An opening only removes material: the pieces are a bound.
    """
    sector = geometry['sectors'][0]
    a0, a1 = sector['angles']
    count = max(1, math.ceil((a1 - a0) / step_degrees))
    angles = np.linspace(a0, a1, 2 * count + 1)
    return [sector_points(geometry, sector, angles[2 * k:2 * k + 3], steps=6) for k in range(count)]
