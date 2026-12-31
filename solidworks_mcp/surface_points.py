"""The point of a surface nearest to a place or under a ray, with its normal; COM-free.

Every screw on a hull bent both ways needed a point and a normal from a script of its own. The draft of the host is a
mesh of flat facets: 64 of them around a cylinder turn the normal by up to 2.8 degrees and lie up to 0.0012 of the
radius inside of it. The normal is therefore interpolated between the corners of the facet where the facets are parts of
a curved face, and the point is moved out to that face.
"""

from __future__ import annotations

import math
from typing import NamedTuple

import numpy as np

from .shape_program import ProgramError

CREASE = math.cos(math.radians(20.))        # facets that turn by more meet at an edge of the body
FLAT = math.cos(math.radians(.05))
EDGE_MM = .01
SAME_WIDTH = 2.5                            # facets of one curved face are about as wide as their neighbours


class SurfacePoint(NamedTuple):
    """model.on_surface: a point of the surface, the outward normal and a direction along the surface."""
    origin: tuple
    normal: tuple
    x_dir: tuple


class Facets:
    """The triangles of a surface with what a query needs of them."""

    def __init__(self, vertices, faces):
        vertices, faces = np.asarray(vertices, float), np.asarray(faces, np.int64)
        # Corners at one place are one corner, whatever the mesh calls them.
        _, first, shared = np.unique(np.round(vertices, 6), axis=0, return_index=True, return_inverse=True)
        self.vertices, self.faces = vertices[first], shared.reshape(-1)[faces]
        corners = self.vertices[self.faces]
        normals = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
        double = np.linalg.norm(normals, axis=1)
        kept = double > 1e-12
        self.faces, self.corners = self.faces[kept], corners[kept]
        self.normals = normals[kept] / double[kept][:, None]
        longest = np.linalg.norm(self.corners - np.roll(self.corners, 1, axis=1), axis=2).max(axis=1)
        self.width = double[kept] / longest                     # the height over the longest side
        self.low, self.high = self.corners.min(axis=1), self.corners.max(axis=1)
        self.known = {}

    def around(self, corner):
        """The facets that meet at a corner."""
        return np.flatnonzero((self.faces == corner).any(axis=1))

    def nearest(self, point):
        """(facet, point on it) nearest to point."""
        from .mesh_compare import _closest_on_triangles
        point = np.asarray(point, float)
        bound = np.linalg.norm(np.maximum(0., np.maximum(self.low - point, point - self.high)), axis=1)
        reach = np.linalg.norm(self.corners[:, 0] - point, axis=1).min()
        chosen = np.flatnonzero(bound <= reach)
        tri = self.corners[chosen]
        found = _closest_on_triangles(np.broadcast_to(point, (len(chosen), 3)), tri[:, 0], tri[:, 1], tri[:, 2])
        off = np.linalg.norm(found - point, axis=1)
        close = np.flatnonzero(off <= off.min() + 1e-9)
        # On an edge the facet that faces the point most squarely.
        facing = np.abs(((point - found[close]) * self.normals[chosen[close]]).sum(axis=1))
        best = close[int(np.argmax(facing))]
        return int(chosen[best]), found[best]

    def hit(self, origin, direction):
        """(facet, point) where the ray from origin along direction first meets the surface, or None."""
        origin, direction = np.asarray(origin, float), np.asarray(direction, float)
        a, b, c = self.corners[:, 0], self.corners[:, 1], self.corners[:, 2]
        ab, ac = b - a, c - a
        across = np.cross(direction, ac)
        level = (ab * across).sum(axis=1)
        usable = np.abs(level) > 1e-14
        with np.errstate(divide='ignore', invalid='ignore'):
            offset = origin - a
            u = (offset * across).sum(axis=1) / level
            turned = np.cross(offset, ab)
            v = (turned @ direction) / level
            distance = (ac * turned).sum(axis=1) / level
            inside = usable & (u >= -1e-9) & (v >= -1e-9) & (u + v <= 1. + 1e-9) & (distance > 1e-9)
        if not inside.any():
            return None
        found = np.flatnonzero(inside)
        best = found[int(np.argmin(distance[found]))]
        return int(best), origin + distance[best] * direction

    def _shares(self, facet, point):
        """Barycentric shares of the corners of a facet at a point on it."""
        a, b, c = self.corners[facet]
        ab, ac, ap = b - a, c - a, point - a
        d00, d01, d11, d20, d21 = ab @ ab, ab @ ac, ac @ ac, ap @ ab, ap @ ac
        size = d00 * d11 - d01 * d01
        v, w = (d11 * d20 - d01 * d21) / size, (d00 * d21 - d01 * d20) / size
        return np.clip([1. - v - w, v, w], 0., 1.)

    def _corner_angles(self, facets, corner):
        at = np.argmax(self.faces[facets] == corner, axis=1)
        rows = np.arange(len(facets))
        here = self.corners[facets][rows, at]
        one, two = (self.corners[facets][rows, (at + k) % 3] - here for k in (1, 2))
        cosine = (one * two).sum(axis=1) / np.maximum(np.linalg.norm(one, axis=1) * np.linalg.norm(two, axis=1), 1e-15)
        return np.arccos(np.clip(cosine, -1., 1.))

    def _turns(self, facet, around=None):
        """(facets beside this one on a curved face, the direction each of them turns to)."""
        near = np.unique(np.concatenate([self.around(corner) for corner in self.faces[facet]])) if around is None else around
        normal = self.normals[facet]
        cosine = self.normals[near] @ normal
        beside = near[(cosine > CREASE) & (cosine < FLAT)]
        turn = self.normals[beside] - (self.normals[beside] @ normal)[:, None] * normal
        return beside, turn / np.maximum(np.linalg.norm(turn, axis=1), 1e-15)[:, None]

    def bend(self, facet):
        """How the face goes on around a facet: None for a flat face, 'middle' or 'end' of a curved one."""
        if facet in self.known:
            return self.known[facet]
        normal, answer = self.normals[facet], None
        beside, turn = self._turns(facet)
        if len(beside):
            # A chamfer beside a flat face turns once; a curved face goes on turning beyond its next facet.
            further = [self.normals[self._turns(other)[0]] @ normal for other in beside]
            goes_on = np.array([bool(len(cosine) and (cosine < self.normals[other] @ normal - 1e-7).any())
                                for cosine, other in zip(further, beside)], bool)
            beside, turn = beside[goes_on], turn[goes_on]
            if len(beside) and bool((turn @ turn.T).min() < -.3):
                answer = 'middle'
            elif len(beside) and self.width[facet] <= SAME_WIDTH * float(np.median(self.width[beside])):
                answer = 'end'                  # otherwise a flat face that runs into a curved one
        self.known[facet] = answer
        return answer

    def smooth_normals(self, facet):
        """The normals of the curved face at the three corners of a facet; those of the facet where it is flat."""
        normal, bend = self.normals[facet], self.bend(facet)
        if bend is None:
            return np.repeat(normal[None], 3, axis=0)
        found = []
        for corner in self.faces[facet]:
            facets = self.around(corner)
            facets = facets[self.normals[facets] @ normal > CREASE]
            # Where a round runs into a flat face its normal is the one of that face.
            flat = [other for other in facets if self.width[other] > SAME_WIDTH * self.width[facet] and
                    self.bend(int(other)) is None]
            facets = np.asarray(flat, np.int64) if flat else facets
            mean = (self._corner_angles(facets, corner)[:, None] * self.normals[facets]).sum(axis=0)
            found.append(mean / np.linalg.norm(mean))
        found = np.asarray(found)
        if bend == 'end':
            # The last facet of a curved face: its far side turns away from the near one by as much.
            leaning = found @ normal
            most = found[int(np.argmin(leaning))]
            mirrored = 2. * (most @ normal) * normal - most
            found[leaning > FLAT] = mirrored / np.linalg.norm(mirrored)
        return found

    def on_curved_face(self, facet, point):
        """(point, unit normal) on the face the facet stands for."""
        shares, normals = self._shares(facet, point), self.smooth_normals(facet)
        normal = shares @ normals
        normal /= np.linalg.norm(normal)
        # The facet is a chord: half the distance to the tangent planes of its corners is the rise of an arc over it.
        rise = (shares[:, None] * ((point - self.corners[facet]) * normals).sum(axis=1)[:, None] * normals).sum(axis=0)
        return point - .5 * rise, normal

    def edge_near(self, facet, point):
        """The normals of the faces that meet at an edge of the body within EDGE_MM of point, or None."""
        near = np.flatnonzero((self.low <= point + EDGE_MM).all(axis=1) & (self.high >= point - EDGE_MM).all(axis=1))
        from .mesh_compare import _closest_on_triangles
        tri = self.corners[near]
        off = np.linalg.norm(_closest_on_triangles(np.broadcast_to(point, (len(near), 3)), tri[:, 0], tri[:, 1],
                                                   tri[:, 2]) - point, axis=1)
        near = near[off <= EDGE_MM]
        turned = near[self.normals[near] @ self.normals[facet] < CREASE]
        return None if not len(turned) else [self.normals[facet].tolist(), self.normals[turned[0]].tolist()]


def facets_of(item):
    """Facets of a drafted component (its solid or its sheet), or None."""
    if item is None:
        return None
    if item.get('solid') is not None and not item['solid'].is_empty():
        from .shape_solids import mesh_arrays
        vertices, faces, _ = mesh_arrays(item['solid'])
        return Facets(vertices, faces)
    if item.get('sheet') is not None:
        return Facets(item['sheet'][0], item['sheet'][1])
    return None


def tangent(normal):
    """The x axis model.plane takes by itself: model X laid into the plane, -Z for a plane that faces X."""
    wanted = np.array([1., 0., 0.]) if abs(normal[0]) < .999 else np.array([0., 0., -1.])
    found = wanted - (wanted @ normal) * normal
    return found / np.linalg.norm(found)


def surface_point(facets, near, direction, name):
    """The SurfacePoint of model.on_surface."""
    near = np.asarray(near, float)
    if direction is None:
        facet, found = facets.nearest(near)
    else:
        way = np.asarray(direction, float)
        size = float(np.linalg.norm(way))
        if size < 1e-12:
            raise ProgramError('INVALID_DIRECTION', f'on_surface({name}): direction is zero', component=name)
        met = facets.hit(near, way / size)
        if met is None:
            _, closest = facets.nearest(near)
            raise ProgramError('SURFACE_MISSED', f'on_surface({name}): the ray from {_text(near)} along {_text(way)} meets '
                               f'no surface of {name}; its nearest point is {_text(closest)}', component=name,
                               nearest=[round(float(v), 4) for v in closest])
        facet, found = met
    point, normal = facets.on_curved_face(facet, found)
    if direction is None:
        point, normal, beside = _foot(facets, near, point, normal, facet)
        # A place beyond an edge has its nearest point on it; one beside an edge of facets may have it off the edge.
        at = found if beside > 1e-3 * max(1., float(np.linalg.norm(near - found))) else point
    else:
        point, normal = _under_ray(facets, found, np.asarray(direction, float) / np.linalg.norm(direction), point, normal,
                                   facet)
        at = found
    meeting = facets.edge_near(facet, at)
    if meeting is not None:
        raise ProgramError('SURFACE_POINT_ON_EDGE', f'on_surface({name}): {_text(found)} lies on an edge of {name}, where '
                           'two faces meet: which normal is meant? ' +
                           ('Give direction, so that a ray picks the face' if direction is None else 'Move the ray off it'),
                           component=name, at=[round(float(v), 4) for v in found],
                           normals=[[round(v, 4) for v in normal] for normal in meeting])
    clean = lambda vector, digits: tuple(0. if round(float(v), digits) == 0 else round(float(v), digits) for v in vector)
    return SurfacePoint(clean(point, 6), clean(normal, 9), clean(tangent(normal), 9))


def _foot(facets, near, point, normal, facet, rounds=8):
    """(point, normal, how far near is beside that normal, mm): where the normal of the curved face goes through near.
    The nearest point of a flat facet is beside it by the height of near times the angle between facet and face."""
    across = lambda at, up: (near - at) - ((near - at) @ up) * up
    first, off, share = facets.normals[facet], across(point, normal), 1.
    best = (float(np.linalg.norm(off)), point, normal)
    for _ in range(rounds):
        if best[0] < 1e-7:
            break
        other, at = facets.nearest(point + share * off)
        if facets.normals[other] @ first < CREASE:
            break                               # over an edge of the body: another face
        moved, up = facets.on_curved_face(other, at)
        left = across(moved, up)
        if float(np.linalg.norm(left)) < best[0]:
            best = (float(np.linalg.norm(left)), moved, up)
        change = float(off @ (off - left))
        share = min(1.5, max(.1, share * float(off @ off) / change)) if change > 1e-15 else share
        point, off = moved, left
    return best[1], best[2], best[0]


def _under_ray(facets, start, way, point, normal, facet, rounds=4):
    """The point of the curved face under a ray through start, and the normal there."""
    first, found, up = facets.normals[facet], start, normal
    for _ in range(rounds):
        slant = float(up @ way)
        if abs(slant) < .05:
            break                               # the ray only grazes the face
        moved = start + way * float((point - start) @ up) / slant
        if np.linalg.norm(moved - found) < 1e-8:
            break
        found = moved
        other, at = facets.nearest(found)
        if facets.normals[other] @ first < CREASE:
            break
        point, up = facets.on_curved_face(other, at)
    return found, up


def _text(point):
    return '(' + ', '.join(f'{float(v):.4g}' for v in point) + ')'
