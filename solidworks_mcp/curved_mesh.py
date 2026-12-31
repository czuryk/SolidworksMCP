"""The curved face behind the flat facets of a mesh; COM-free.

SolidWorks shows a curved face by facets whose corners lie on it, and tells the normal of the face at every corner. The
middle of such a facet lies beside the face: 0.1 mm on a hull of the report, so a part compared with its own STL
differed by that much. Between two corners the face rises over the chord by (n2 - n1).(p2 - p1) / 8. refine puts the
middle of an edge there until what is left is below a limit; bending tells the curvature of the face, and stand_off from
it how far the same face stands off the facets of another mesh.
"""

from __future__ import annotations

import math

import numpy as np

SMOOTH_DEG = 40.            # a corner normal that turns more from its facet does not describe the face there
SAME_FACE_DEG = 12.         # two sides of an edge that turn less from each other lie on one smooth surface
LEVELS = 4                  # every level leaves a quarter of the distance
MOST = 1_500_000            # triangles of a refined mesh
SPLITS = {3: ((0, 3, 5), (3, 1, 4), (5, 4, 2), (3, 4, 5)), 1: ((0, 3, 2), (3, 1, 2))}


def _unit(vectors):
    length = np.linalg.norm(vectors, axis=-1, keepdims=True)
    return np.divide(vectors, length, out=np.zeros_like(vectors), where=length > 1e-12)


def _smooth(triangles, normals):
    """Which triangles have three corner normals that describe the face behind them."""
    cross = np.cross(triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0])
    facet = _unit(cross)
    return (np.linalg.norm(cross, axis=1) > 1e-10) & \
        np.all(np.einsum('ij,ikj->ik', facet, normals) > math.cos(math.radians(SMOOTH_DEG)), axis=1)


def _middles(triangles, normals, group, limit):
    """((N, 3, 3) places the face has over the middles of the edges 01, 12, 20, (N, 3) which of them lie farther than
    limit from the edge). An edge between two faces, the rim of a cylinder, goes where both faces want it."""
    from .facet_error import _corners
    ahead = [1, 2, 0]
    count = len(triangles)
    first, second = normals, normals[:, ahead]
    sides = _unit(first + second)
    known = np.repeat(_smooth(triangles, normals)[:, None], 3, axis=1)
    rise = np.where(known, np.einsum('nki,nki->nk', second - first, triangles[:, ahead] - triangles) / 8., 0.)
    move = (rise[..., None] * sides).reshape(-1, 3)
    corner = _corners(triangles)
    corner = np.unique(corner.astype(np.int64) * (int(group.max()) + 1) + group[:, None], return_inverse=True)[1]
    corner = corner.reshape(-1, 3)
    low, high = np.minimum(corner, corner[:, ahead]), np.maximum(corner, corner[:, ahead])
    key = (low.astype(np.int64) * (int(corner.max()) + 1) + high).reshape(-1)
    order = np.argsort(key, kind='stable')
    _, start, uses = np.unique(key[order], return_index=True, return_counts=True)
    start = start[uses == 2]
    a, b = order[start], order[start + 1]
    flat, sides, known = rise.reshape(-1), sides.reshape(-1, 3), known.reshape(-1)
    both = known[a] & known[b]
    # One side without a face of its own (a sliver, the tip of a cone) follows the other one.
    for one, two in ((a, b), (b, a)):
        alone = known[one] & ~known[two]
        move[two[alone]] = move[one[alone]]
    a, b = a[both], b[both]
    turn = np.einsum('ij,ij->i', sides[a], sides[b])
    same = turn > math.cos(math.radians(SAME_FACE_DEG))
    mean = _unit(sides[a] + sides[b]) * ((flat[a] + flat[b]) / 2.)[:, None]
    rest = np.maximum(1. - turn * turn, 1e-9)
    edge = ((flat[a] - turn * flat[b]) / rest)[:, None] * sides[a] + ((flat[b] - turn * flat[a]) / rest)[:, None] * sides[b]
    # Two faces that meet almost edge on edge (a knife) would send the point far away.
    size, most = np.linalg.norm(edge, axis=1), 3. * np.maximum(np.abs(flat[a]), np.abs(flat[b]))
    edge *= np.minimum(1., most / np.maximum(size, 1e-15))[:, None]
    move[a] = move[b] = np.where(same[:, None], mean, edge)
    move = move.reshape(count, 3, 3)
    return (triangles + triangles[:, ahead]) / 2. + move, np.linalg.norm(move, axis=2) > limit


def _cut(triangles, normals, middle, split):
    """(triangles, normals, row each came from) of triangles cut at the middles of their split edges."""
    ahead = [1, 2, 0]
    between = _unit(normals + normals[:, ahead])
    pieces, faces, rows = [], [], []

    def add(chosen, places, sides, parts):
        for part in parts:
            pieces.append(places[:, list(part)])
            faces.append(sides[:, list(part)])
            rows.append(chosen)

    number = split.sum(axis=1)
    for cuts in (1, 2, 3):
        chosen = np.flatnonzero(number == cuts)
        if not len(chosen):
            continue
        # Turned so that the only cut edge, or the only whole one, comes first or last.
        shift = {1: np.argmax(split[chosen], axis=1), 2: (np.argmin(split[chosen], axis=1) + 1) % 3,
                 3: np.zeros(len(chosen), int)}[cuts]
        turned = (np.arange(3)[None] + shift[:, None]) % 3
        take = lambda values: values[chosen[:, None], turned]
        places = np.concatenate([take(triangles), take(middle)], axis=1)             # corners 0-2, middles 3-5
        sides = np.concatenate([take(normals), take(between)], axis=1)
        if cuts != 2:
            add(chosen, places, sides, SPLITS[cuts])
            continue
        add(chosen, places, sides, ((3, 1, 4),))
        # The rest has four corners: its shorter diagonal.
        near = np.linalg.norm(places[:, 0] - places[:, 4], axis=1) <= np.linalg.norm(places[:, 3] - places[:, 2], axis=1)
        for which, parts in ((near, ((0, 3, 4), (0, 4, 2))), (~near, ((0, 3, 2), (3, 4, 2)))):
            if which.any():
                add(chosen[which], places[which], sides[which], parts)
    pieces, faces, rows = np.concatenate(pieces), np.concatenate(faces), np.concatenate(rows)
    # Beside a hole the rim moves into its flat face: a sliver there may turn over; its side stays that of the face.
    cross = np.cross(pieces[:, 1] - pieces[:, 0], pieces[:, 2] - pieces[:, 0])
    over = np.einsum('ij,ij->i', cross, faces.sum(axis=1)) < 0
    pieces[over], faces[over] = pieces[over][:, ::-1], faces[over][:, ::-1]
    return pieces, faces, rows


def refine(triangles, normals, limit, body=None, most=MOST):
    """(triangles, parents): a mesh with its curved faces bent to within limit (mm) of the face its corner normals
    (N, 3, 3) describe; parents names the triangle every new one came from. Flat faces stay as they are, only their
    edges follow the curved faces beside them. body: a number per triangle, so that bodies that touch stay apart."""
    triangles, normals = np.asarray(triangles, float), np.asarray(normals, float)
    group = np.zeros(len(triangles), np.int64) if body is None else np.asarray(body, np.int64)
    parents = np.arange(len(triangles))
    done, owners = [], []
    for level in range(LEVELS):
        if not len(triangles):
            break
        middle, split = _middles(triangles, normals, group, limit)
        cut = split.any(axis=1)
        # A triangle with no edge to cut is ready: what is cut later has edges of its own.
        done.append(triangles[~cut])
        owners.append(parents[~cut])
        if sum(map(len, done)) + int(split[cut].sum()) + int(cut.sum()) > most:
            done.append(triangles[cut])
            owners.append(parents[cut])
            triangles = triangles[:0]
            break
        if not cut.any():
            triangles = triangles[:0]
            break
        triangles, normals, rows = _cut(triangles[cut], normals[cut], middle[cut], split[cut])
        parents, group = parents[cut][rows], group[cut][rows]
    done.append(triangles)
    owners.append(parents[:len(triangles)])
    return np.concatenate(done), np.concatenate(owners)


def bending(triangles, normals):
    """(N, 3, 3) matrices: how the normal of the face behind a triangle changes along a way in it, 0 where its corner
    normals do not tell. Over a chord e the face rises by e.B.e / 8."""
    triangles, normals = np.asarray(triangles, float), np.asarray(normals, float)
    ways = np.stack([triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0]], axis=2)       # (N, 3, 2)
    turns = np.stack([normals[:, 1] - normals[:, 0], normals[:, 2] - normals[:, 0]], axis=2)
    gram = np.einsum('nki,nkj->nij', ways, ways)
    det = gram[:, 0, 0] * gram[:, 1, 1] - gram[:, 0, 1] ** 2
    good = _smooth(triangles, normals) & (det > 1e-10 * gram[:, 0, 0] * gram[:, 1, 1])
    inverse = np.empty_like(gram)
    inverse[:, 0, 0], inverse[:, 1, 1] = gram[:, 1, 1], gram[:, 0, 0]
    inverse[:, 0, 1] = inverse[:, 1, 0] = -gram[:, 0, 1]
    inverse /= np.where(good, det, 1.)[:, None, None]
    found = np.einsum('nki,nij,nlj->nkl', turns, inverse, ways)
    return np.where(good[:, None, None], (found + found.transpose(0, 2, 1)) / 2., 0.)


def weights(corners, points):
    """(P, 3) shares of the corners (P, 3, 3) of a triangle in a point of it, row by row."""
    v0, v1, v2 = corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0], points - corners[:, 0]
    d00, d01, d11 = (v0 * v0).sum(1), (v0 * v1).sum(1), (v1 * v1).sum(1)
    d20, d21 = (v2 * v0).sum(1), (v2 * v1).sum(1)
    det = d00 * d11 - d01 * d01
    good = det > 1e-30
    safe = np.where(good, det, 1.)
    v = np.where(good, (d11 * d20 - d01 * d21) / safe, 1 / 3)
    w = np.where(good, (d00 * d21 - d01 * d20) / safe, 1 / 3)
    shares = np.clip(np.column_stack([1. - v - w, v, w]), 0., None)
    return shares / np.maximum(shares.sum(axis=1, keepdims=True), 1e-12)


def stand_off(corners, points, bends, most_deg):
    """(P,) how far (mm, along the normal of the face) a face with the bends (P, 3, 3) stands off the facet (P, 3, 3) of
    another mesh over points of it, when the corners of the facet lie on such a face. 0 where the face would turn by more
    than most_deg over the facet: that facet was not drawn on this face."""
    ways = corners[:, [1, 2, 0]] - corners
    turns = np.einsum('pij,pkj->pki', bends, ways)
    share = weights(corners, points)
    height = np.einsum('pk,pk,pki,pki->p', share, share[:, [1, 2, 0]], ways, turns) / 2.
    return np.where(np.linalg.norm(turns, axis=2).max(axis=1) <= 2. * math.sin(math.radians(most_deg) / 2.), height, 0.)
