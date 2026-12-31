"""The outline of projected triangles from the edges that do not cancel; COM-free.

probe_reference(mode='outline') united every projected triangle on its own: 48 s for the 510 962 facets of a hose, 5 s this
way. Two neighbours that lie side by side in the projection share an edge that cancels; what is left are the edges where
the surface turns over and its open borders, a few thousand. As closed loops their winding number at a point is the
number of triangles over it, so the region covered at least once is their positive fill.
"""

from __future__ import annotations

import numpy as np

STEP_MM = 1e-6              # corners this near in the projection are one


def _corners(flat):
    """(points, index of the corners of every triangle), equal corners once."""
    cells = np.round(flat.reshape(-1, 2) / STEP_MM).astype(np.int64)
    order = np.lexsort((cells[:, 1], cells[:, 0]))
    new = np.append(True, np.any(np.diff(cells[order], axis=0) != 0, axis=1))
    index = np.empty(len(cells), np.int64)
    index[order] = np.cumsum(new) - 1
    return cells[order][new] * STEP_MM, index.reshape(-1, 3)


def _left(index, count):
    """(start, end) of the directed edges that no neighbour takes back, as often as they are left, in the order of the
    starts."""
    start, end = index.ravel(), np.roll(index, -1, axis=1).ravel()
    real = start != end
    start, end = start[real], end[real]
    edges, where = np.unique(np.minimum(start, end) * count + np.maximum(start, end), return_inverse=True)
    net = np.bincount(where.ravel(), np.where(start < end, 1, -1), len(edges)).astype(np.int64)
    left = np.flatnonzero(net)
    low, high, times = edges[left] // count, edges[left] % count, net[left]
    start, end = np.where(times > 0, low, high), np.where(times > 0, high, low)
    start, end = np.repeat(start, np.abs(times)), np.repeat(end, np.abs(times))
    order = np.argsort(start, kind='stable')
    return start[order], end[order]


def loops(flat):
    """Closed loops (n, 2) whose winding number at a point is the number of the triangles (N, 3, 2) over it."""
    flat = np.asarray(flat, float).reshape(-1, 3, 2)
    if not len(flat):
        return []
    points, index = _corners(flat)
    a, b, c = points[index[:, 0]], points[index[:, 1]], points[index[:, 2]]
    turned = (b[:, 0] - a[:, 0]) * (c[:, 1] - a[:, 1]) - (b[:, 1] - a[:, 1]) * (c[:, 0] - a[:, 0]) < 0
    index = np.where(turned[:, None], index[:, ::-1], index)
    start, end = _left(index, len(points))
    if not len(start):
        return []
    vertices, first, counts = np.unique(start, return_index=True, return_counts=True)
    going = dict(zip(vertices.tolist(), first.tolist()))
    stop = dict(zip(vertices.tolist(), (first + counts).tolist()))
    ends, found = end.tolist(), []
    # As many edges come to a corner as leave it (every triangle is closed), so each walk ends where it began.
    for vertex in vertices.tolist():
        while going[vertex] < stop[vertex]:
            ring, at = [], vertex
            while going[at] < stop[at]:
                ring.append(at)
                step = going[at]
                going[at] = step + 1
                at = ends[step]
            if len(ring) > 2:
                found.append(points[ring])
    return found


def covered(flat):
    """Shapely polygons of the region that the triangles (N, 3, 2) cover."""
    from manifold3d import CrossSection, FillRule
    from shapely import make_valid
    from shapely.geometry import Polygon
    rings = loops(flat)
    if not rings:
        return []
    found = []
    for piece in CrossSection(rings, FillRule.Positive).decompose():
        contours = sorted((Polygon(ring) for ring in piece.to_polygons() if len(ring) > 2), key=lambda item: -item.area)
        if not contours:
            continue
        shape = Polygon(contours[0].exterior.coords, [item.exterior.coords for item in contours[1:]])
        shape = shape if shape.is_valid else make_valid(shape)
        found += [part for part in getattr(shape, 'geoms', [shape]) if part.geom_type == 'Polygon']
    return found
