"""How far a curved surface stands off the flat facets of its mesh; COM-free.

The curves of a reference STL are drawn by facets whose corners lie on the surface: between them the surface rises
above the facet by up to w/2 * tan(angle/4) for a facet of width w that turns by the angle to the next one (0.04 mm in
the kit of the report). A model on the true surface was told to be uniformly off by it (SUBTOL_SYSTEMATIC).
"""

from __future__ import annotations

import numpy as np

FLAT_DEG = .15              # facets turning less than this are one flat face
CREASE_DEG = 25.            # facets turning more meet in an edge of the part, not in a curve
DOUBLE = 8. / 3.            # a triangle of a surface curved both ways stands off this much more than a strip does
MAX_TRIANGLES = 3_000_000


def _mixed(value):
    """Spread the bits of 64-bit numbers (the finisher of splitmix64)."""
    value = (value ^ (value >> np.uint64(30))) * np.uint64(0xBF58476D1CE4E5B9)
    value = (value ^ (value >> np.uint64(27))) * np.uint64(0x94D049BB133111EB)
    return value ^ (value >> np.uint64(31))


def _corners(triangles):
    """One number per vertex of a triangle soup, equal for vertices of one place (1e-4 mm); (N, 3)."""
    cells = np.round(triangles.reshape(-1, 3) * 1e4).astype(np.int64).astype(np.uint64)
    with np.errstate(over='ignore'):
        # One coordinate after the other: a plain sum or XOR of the three gives points mirrored in the origin one key.
        key = _mixed(cells[:, 0] + np.uint64(0x9E3779B97F4A7C15))
        key = _mixed(key + cells[:, 1])
        key = _mixed(key + cells[:, 2])
    return np.unique(key, return_inverse=True)[1].reshape(-1, 3)


def facet_errors(triangles, crease_deg=CREASE_DEG):
    """(rises, sinks): per triangle, how far (mm) the surface behind it may stand above it (convex) and below it
    (concave). 0 for flat faces, also for one with a single slight bend: a curve turns on two sides of a facet. Only a
    bound: a flat face between two rounds looks like a wide facet of a curve (mesh_compare._reference_facets)."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    triangles = np.asarray(triangles, float)
    count = len(triangles)
    rises, sinks = np.zeros(count), np.zeros(count)
    if not 3 <= count <= MAX_TRIANGLES:
        return rises, sinks
    cross = np.cross(triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0])
    double = np.linalg.norm(cross, axis=1)
    normals = cross / np.maximum(double, 1e-15)[:, None]
    faces = _corners(triangles)
    low, high = np.minimum(faces, np.roll(faces, -1, axis=1)), np.maximum(faces, np.roll(faces, -1, axis=1))
    key = (low.astype(np.int64) * (int(faces.max()) + 1) + high).reshape(-1)
    owner = np.repeat(np.arange(count), 3)
    order = np.argsort(key, kind='stable')
    key, owner = key[order], owner[order]
    _, first, uses = np.unique(key, return_index=True, return_counts=True)
    first = first[uses == 2]
    a, b, side = owner[first], owner[first + 1], order[first]
    solid = (double[a] > 1e-12) & (double[b] > 1e-12)
    a, b, side = a[solid], b[solid], side[solid]
    if not len(a):
        return rises, sinks
    turn = np.degrees(np.arccos(np.clip(np.einsum('ij,ij->i', normals[a], normals[b]), -1., 1.)))
    flat = turn <= FLAT_DEG
    patches = connected_components(coo_matrix((np.ones(int(flat.sum())), (a[flat], b[flat])), shape=(count, count)),
                                   directed=False)[1]
    bent = ~flat & (turn < crease_deg)
    a, b, side, turn = a[bent], b[bent], side[bent], turn[bent]
    if not len(a):
        return rises, sinks
    centres = triangles.mean(axis=1)
    convex = np.einsum('ij,ij->i', normals[a], centres[b] - centres[a]) < 0
    start, end = triangles.reshape(-1, 3)[side], triangles[side // 3, (side % 3 + 1) % 3]
    length = np.maximum(np.linalg.norm(end - start, axis=1), 1e-9)
    for sign, target in ((convex, rises), (~convex, sinks)):
        one, two, edge = a[sign], b[sign], length[sign]
        factor = np.tan(np.radians(turn[sign]) / 4.) / 2.
        # A facet of a curve turns to neighbours on two sides at least.
        pairs = np.unique(np.concatenate([np.column_stack([patches[one], patches[two]]),
                                          np.column_stack([patches[two], patches[one]])]), axis=0)
        sides = np.bincount(pairs[:, 0], minlength=int(patches.max()) + 1)
        curved = np.where(sides >= 3, DOUBLE, np.where(sides == 2, 1., 0.))
        per_patch = np.zeros(int(patches.max()) + 1)
        for triangle in (one, two):
            error = double[triangle] / edge * factor
            np.maximum.at(per_patch, patches[triangle], error * curved[patches[triangle]])
        target[:] = per_patch[patches]
    return rises, sinks


def summary(errors, areas):
    """{'max_mm', 'p95_mm'} over the curved facets, weighted by area; None without one."""
    chosen = errors > 1e-4
    if not chosen.any():
        return None
    order = np.argsort(errors[chosen])
    values, weights = errors[chosen][order], np.cumsum(areas[chosen][order])
    return {'max_mm': round(float(values[-1]), 4),
            'p95_mm': round(float(values[int(np.searchsorted(weights, .95 * weights[-1]))]), 4)}
