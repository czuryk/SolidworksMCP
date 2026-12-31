"""Facets of a mesh turned alike, and out of the solid they close; COM-free.

trimesh.repair walks from facet to facet in Python: 88 000 steps and 11 s for the four knitted solids of one hull
(29.12.2026), minutes for a scanned mesh. Here every facet is a node twice, as it is and turned over. Two facets that
run along their common edge in opposite directions agree as they are, two that run the same way agree when one of them
is turned; what hangs together in that graph is one way round of one piece.

trimesh also turns a whole mesh by the sum of its volumes, or every closed piece by its own: the first leaves one of two
islands inside out, the second makes a solid of a cavity. Here a closed piece that lies in no other one faces out, and
what lies inside of it is turned with it or not at all.
"""

from __future__ import annotations

import math

import numpy as np

PROBES = 5                  # places of a piece asked whether they lie inside another one


def _edges(faces):
    """(start, end, facet) of the directed edges of a mesh."""
    return faces.ravel(), np.roll(faces, -1, axis=1).ravel(), np.repeat(np.arange(len(faces)), 3)


def turned_alike(faces):
    """(faces, piece of every facet, how many were turned): neighbours over an edge of exactly two facets run along it
    in opposite directions. Every piece keeps the way most of its facets face; a one-sided one stays as it is."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    faces = np.asarray(faces, np.int64).reshape(-1, 3)
    count = len(faces)
    if not count:
        return faces, np.zeros(0, np.int64), 0
    start, end, owner = _edges(faces)
    low, high = np.minimum(start, end), np.maximum(start, end)
    order = np.lexsort((high, low))
    new = np.ones(len(order), bool)
    new[1:] = (low[order][1:] != low[order][:-1]) | (high[order][1:] != high[order][:-1])
    first = np.flatnonzero(new)
    two = first[np.diff(np.append(first, len(order))) == 2]
    one, other = order[two], order[two + 1]
    kept = (owner[one] != owner[other]) & (low[one] != high[one])
    one, other = one[kept], other[kept]
    a, b, across = owner[one], owner[other], np.where(start[one] == start[other], count, 0)
    # Turned over, both sides of a pair change: the second half of the nodes repeats the links of the first.
    rows, columns = np.concatenate([a, a + count]), np.concatenate([b + across, b + count - across])
    _, label = connected_components(coo_matrix((np.ones(len(rows), np.int8), (rows, columns)), shape=(2 * count,) * 2),
                                    directed=False)
    here, over = label[:count].astype(np.int64), label[count:].astype(np.int64)
    many = np.bincount(here, minlength=int(label.max()) + 1)
    turn = (many[over] > many[here]) | ((many[over] == many[here]) & (over < here))
    turned = int(turn.sum())
    if turned:
        faces = faces.copy()
        faces[turn] = faces[turn][:, ::-1]
    _, piece = np.unique(np.minimum(here, over), return_inverse=True)
    return faces, piece.reshape(-1), turned


def _closed(faces, piece, pieces):
    """Which pieces are closed: every edge is left by as many of its facets as it is entered by."""
    start, end, owner = _edges(faces)
    low, high, of = np.minimum(start, end), np.maximum(start, end), piece[owner]
    order = np.lexsort((high, low, of))
    new = np.arange(len(order)) == 0
    for key in (of[order], low[order], high[order]):
        new[1:] |= key[1:] != key[:-1]
    way = np.add.reduceat(np.sign(end - start)[order], np.flatnonzero(new))
    closed = np.ones(pieces, bool)
    closed[of[order][new][way != 0]] = False
    return closed


def _inside(points, triangles):
    """Whether most of points lie inside a closed mesh (the solid angle it fills around them)."""
    votes = 0
    for point in points:
        a, b, c = (triangles[:, k] - point for k in range(3))
        la, lb, lc = (np.linalg.norm(v, axis=1) for v in (a, b, c))
        up = np.einsum('ij,ij->i', a, np.cross(b, c))
        down = la * lb * lc + np.einsum('ij,ij->i', a, b) * lc + np.einsum('ij,ij->i', b, c) * la + \
            np.einsum('ij,ij->i', c, a) * lb
        votes += abs(float(np.arctan2(up, down).sum())) > math.pi
    return 2 * votes > len(points)


def outward(vertices, faces):
    """The facets turned alike, and every closed piece out of its solid. A piece inside another one keeps the way it has
    to it: a cavity stays a cavity. Open pieces are only turned alike."""
    vertices = np.asarray(vertices, float)
    faces, piece, _ = turned_alike(faces)
    if not len(faces):
        return faces
    pieces = int(piece.max()) + 1
    corners = vertices[faces]
    local = corners - corners.reshape(-1, 3).mean(axis=0)
    volume = np.bincount(piece, np.einsum('ij,ij->i', local[:, 0], np.cross(local[:, 1], local[:, 2])), pieces) / 6.
    closed = _closed(faces, piece, pieces)
    wrong = np.flatnonzero(closed & (volume < 0))
    if not len(wrong):
        return faces
    if pieces == 1:
        return faces[:, ::-1].copy()
    size = np.abs(volume)
    low, high = np.full((pieces, 3), np.inf), np.full((pieces, 3), -np.inf)
    np.minimum.at(low, piece, corners.min(axis=1))
    np.maximum.at(high, piece, corners.max(axis=1))
    order = np.argsort(piece, kind='stable')
    first = np.searchsorted(piece[order], np.arange(pieces + 1))
    facets = lambda k: corners[order[first[k]:first[k + 1]]]                                          # noqa: E731

    def within(inner, outer):
        some = facets(inner)
        chosen = np.linspace(0, len(some) - 1, min(PROBES, len(some))).astype(int)
        return _inside(some[chosen].mean(axis=1), facets(outer))
    turn = np.zeros(pieces, bool)
    for k in wrong[np.argsort(-size[wrong], kind='stable')]:
        if turn[k]:
            continue                        # inside a piece that was turned with all it holds
        around = (size > size[k]) & (low <= low[k]).all(axis=1) & (high >= high[k]).all(axis=1)
        if any(within(k, j) for j in np.flatnonzero(closed & around)):
            continue                        # a cavity
        turn[k] = True
        inner = (size < size[k]) & (low >= low[k]).all(axis=1) & (high <= high[k]).all(axis=1)
        for j in np.flatnonzero(closed & inner):
            turn[j] |= within(j, k)
    over = turn[piece]
    faces = faces.copy()
    faces[over] = faces[over][:, ::-1]
    return faces
