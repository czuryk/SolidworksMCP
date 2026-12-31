"""Edges of one component beside a face that a union merged with a face of the other one.

A union merges faces that touch in one plane, and the merged face keeps one owner (IFace2.GetFeature). In an L bracket with
flush sides the side face named the floor and met the top, the front and the back of the wall, so {'between': [floor, wall]}
gave a fillet eight edges instead of one (28.12.2026). An edge between two components lies on both of them: one that is off the
component its merged face names is an edge of the other component alone and is left out.
"""

from __future__ import annotations

import logging

import numpy as np

logger = logging.getLogger(__name__)
OFF_MM = .1                  # an edge this far from a component is not one of its edges
PLANE_MM, PLANE_TURN = 2e-3, 1e-5
LEAST_AREA_MM2 = .01


class Facets:
    """The triangles of a draft solid: what planes it has faces in, and how far a point lies from it."""

    def __init__(self, solid):
        from ..shape_solids import mesh_arrays
        vertices, triangles, _ = mesh_arrays(solid)
        self.corners = vertices[triangles]
        normal = np.cross(self.corners[:, 1] - self.corners[:, 0], self.corners[:, 2] - self.corners[:, 0])
        size = np.linalg.norm(normal, axis=1)
        self.area = size / 2
        self.normal = normal / np.maximum(size, 1e-30)[:, None]
        self.offset = (self.normal * self.corners[:, 0]).sum(axis=1)

    def has_plane(self, normal, offset):
        flat = (self.normal @ normal > 1 - PLANE_TURN) & (np.abs(self.offset - offset) < PLANE_MM)
        return float(self.area[flat].sum()) > LEAST_AREA_MM2

    def distance(self, point):
        from ..mesh_compare import _closest_on_triangles
        point = np.asarray(point, float)
        nearest = _closest_on_triangles(point[None], self.corners[:, 0], self.corners[:, 1], self.corners[:, 2])
        return float(np.linalg.norm(nearest - point, axis=1).min())


def lone_edges(rows, facets):
    """The numbers of the rows that are edges of one component alone.

    rows: {'middle': a point of the edge (mm), 'faces': [(owner, outward normal or None for a curved face), ...]} with the
    owner a key of facets: {name: Facets}."""
    found = []
    for number, row in enumerate(rows):
        middle = np.asarray(row['middle'], float)
        for owner, normal in row['faces']:
            if normal is None:
                continue
            normal = np.asarray(normal, float)
            offset = float(normal @ middle)
            if all(item.has_plane(normal, offset) for item in facets.values()) and \
                    facets[owner].distance(middle) > OFF_MM:
                found.append(number)
                break
    return found


def between_both(c, edges, names, owner_of):
    """The native edges without those of one component alone; all of them when the drafts cannot tell.

    owner_of(face): which of the two names a native face belongs to."""
    from .build_edges import _edge_points
    from .com_utils import com_get
    if len(edges) < 2:
        return edges
    try:
        solids = {name: c.draft_world_solid(name) for name in names}
        drafted = (getattr(c, '_draft_world', None) or {}).get('_drafted') or {}
        if any(solids[name] is None or (drafted.get(name) or {}).get('estimated') for name in names):
            return edges
        facets = {name: Facets(solid) for name, solid in solids.items()}
        rows = []
        for edge in edges:
            faces = []
            for face in com_get(edge, 'GetTwoAdjacentFaces2') or []:
                flat = bool(com_get(com_get(face, 'GetSurface'), 'IsPlane'))
                faces.append((owner_of(face), tuple(com_get(face, 'Normal')) if flat else None))
            rows.append({'middle': _edge_points(edge, (.5,))[0], 'faces': faces})
        lone = set(lone_edges(rows, facets))
    except Exception:
        logger.warning('Cannot tell the edges between %s apart', ' and '.join(names), exc_info=True)
        return edges
    left = [edge for number, edge in enumerate(edges) if number not in lone]
    return left or edges
