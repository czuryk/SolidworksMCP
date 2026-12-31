"""Fillets and chamfers of shape programs beyond one size on one body: two distances, a
radius that grows along an axis, a full round, the inner loops of a flat face, a component of several pieces.
Pure and COM-free; mm. The native side is automation/shape_edges.py.
"""

from __future__ import annotations

from .shape_constructors import refuse

LOOPS = ('outer', 'inner', 'all')
SELECTORS = ("edges is 'all', {'planar_loop': {'axis', 'side'[, 'loops': 'outer' | 'inner' | 'all']}}, {'between': [A, B]} "
             "or (fillet) {'faces_between': [A, B]}")


def planar_loop(loop, axes=('X', 'Y', 'Z')):
    """The checked planar_loop of an edge selector; loops is kept only when it is not the outer one."""
    if not (isinstance(loop, dict) and {'axis', 'side'} <= set(loop) <= {'axis', 'side', 'loops'}
            and loop['axis'] in axes and loop['side'] in ('min', 'max') and loop.get('loops', 'outer') in LOOPS):
        refuse('INVALID_EDGES', "planar_loop is {'axis': 'X'|'Y'|'Z', 'side': 'min'|'max'[, 'loops': 'outer'|'inner'|"
               "'all']}")
    return {'axis': loop['axis'], 'side': loop['side'],
            **({'loops': loop['loops']} if loop.get('loops', 'outer') != 'outer' else {})}


def fillet_geometry(name, radius, selector, full_round, along):
    """What a fillet adds to its node: size, or size and size2 with an axis, or full_round."""
    flat = 'planar_loop' in selector
    if full_round:
        if radius is not None or along is not None:
            refuse('INVALID_RADIUS', f"fillet '{name}': a full round takes its radius from the faces it joins: "
                   'give no radius and no along', component=name)
        if not flat or selector['planar_loop'].get('loops'):
            refuse('INVALID_EDGES', f"fillet '{name}': full_round replaces the flat end face named by "
                   "edges={'planar_loop': {'axis', 'side'}}", component=name)
        return {'full_round': True}
    if radius is None:
        refuse('INVALID_RADIUS', f"fillet '{name}' needs a radius", component=name)
    if not isinstance(radius, (list, tuple)):
        if along is not None:
            refuse('INVALID_RADIUS', f"fillet '{name}': along is the axis a radius (r1, r2) grows along",
                   component=name)
        return {'size': radius}
    if len(radius) != 2 or along not in (None, 'X', 'Y', 'Z'):
        refuse('INVALID_RADIUS', f"fillet '{name}': a radius that changes is (r1, r2), r1 at the low end of the "
               "edges along the axis along='X'|'Y'|'Z' (default the longest way of the edges)", component=name)
    if 'faces_between' in selector:
        refuse('INVALID_EDGES', f"fillet '{name}': a radius that changes runs along edges: take 'between', "
               "'planar_loop' or 'all'", component=name)
    return {'size': radius[0], 'size2': radius[1], **({'along': along} if along else {})}


def chamfer_geometry(name, distance, selector):
    """What a chamfer adds to its node: size, or size and size2."""
    if not isinstance(distance, (list, tuple)):
        return {'size': distance}
    if len(distance) != 2:
        refuse('INVALID_RADIUS', f"chamfer '{name}': distance is one number or (a, b)", component=name)
    if 'all' in selector and repr(distance[0]) != repr(distance[1]) and not _equal(*distance):
        refuse('INVALID_EDGES', f"chamfer '{name}': with two different distances the edges say which side is which: "
               "'planar_loop' (the first on the flat face, the second down its walls) or 'between': [A, B] (the "
               "first on the faces of A, the second on those of B); 'all' takes (d, d)", component=name)
    return {'size': distance[0], 'size2': distance[1]}


def _equal(first, second):
    return all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (first, second)) and first == second


def check_sizes(kind, name, g):
    """The sizes of a resolved node are above zero."""
    for key in ('size', 'size2'):
        if key in g and not g[key] > 0:
            refuse('INVALID_RADIUS', f"{kind} '{name}': size {g[key]:g} must be positive", value=g[key])


def variant_of(kind, g, values):
    """The words of the topology key of an edge feature: a saved part keeps those it was built with."""
    words = [kind + ':' + repr(sorted(g['edges'].items()))]
    if g.get('full_round'):
        words.append('full_round')
    if 'size2' in g:
        # The radii of a variable fillet are no dimensions of the part: other numbers build it again. A chamfer has a
        # dimension for each side.
        words.append('two_sides' if kind == 'chamfer' else
                     f"radii:{float(values[0]):.9g}:{float(values[1]):.9g}:{g.get('along') or 'longest'}")
    if int(g.get('pieces') or 1) > 1:
        words.append(f"pieces:{g['pieces']}")
    return words


def piece_names(name, pieces):
    """The features of an edge feature on a component of several bodies: one per body, the last one named <name>."""
    return [f'{name}_Piece{number}' for number in range(1, int(pieces or 1))]


def radius_at(point, low, high, index, radii):
    """The radius of a fillet that changes along an axis at a point of its edges."""
    span = high - low
    share = 0. if span < 1e-9 else min(1., max(0., (point[index] - low) / span))
    return radii[0] + (radii[1] - radii[0]) * share


def longest_axis(points):
    """The axis (0-2) along which points spread most."""
    spread = [max(p[i] for p in points) - min(p[i] for p in points) for i in range(3)]
    return max(range(3), key=lambda i: (round(spread[i], 6), -i))


def end_triangles(vertices, triangles, axis, side):
    """Which triangles of a mesh lie on its flat faces farthest along an axis."""
    import numpy as np
    index = 'XYZ'.index(axis)
    corners = vertices[triangles]
    normals = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
    size = np.linalg.norm(normals, axis=1)
    level = corners[:, :, index].mean(axis=1)
    flat = (np.abs(normals[:, index]) >= (1 - 1e-9) * np.maximum(size, 1e-300)) & (size > 1e-12)
    if not flat.any():
        return flat
    extreme = level[flat].max() if side == 'max' else level[flat].min()
    return flat & (np.abs(level - extreme) < 1e-4)


def flat_loops(vertices, triangles, axis, side):
    """(regions, loops) of the flat face of a mesh farthest along an axis: a region of n loops has n - 1 holes."""
    import numpy as np
    chosen = triangles[end_triangles(vertices, triangles, axis, side)]
    if not len(chosen):
        return 0, 0
    # The outline: directed edges without their opposite.
    edges = np.concatenate([chosen[:, [0, 1]], chosen[:, [1, 2]], chosen[:, [2, 0]]])
    known = {(int(a), int(b)) for a, b in edges}
    outline = [(a, b) for a, b in known if (b, a) not in known]
    parent = {}

    def find(v):
        while parent.setdefault(v, v) != v:
            parent[v] = parent[parent[v]]
            v = parent[v]
        return v
    for a, b in known:
        parent[find(a)] = find(b)
    regions = len({find(int(v)) for v in np.unique(chosen)})
    parent = {}
    for a, b in outline:
        parent[find(a)] = find(b)
    return regions, len({find(v) for edge in outline for v in edge})


def outer_edges(vertices, triangles):
    """Whether a mesh has a sharp edge that points outwards. A body of inner edges alone (two spheres joined) has no size
    a fillet of every edge would run out of: SolidWorks rounds the neck of two balls of 10 mm with 14 mm."""
    import numpy as np
    from .build_refusals import _neighbours
    first, second, cosine, low, high = _neighbours(vertices, triangles)
    sharp = cosine < np.cos(np.radians(20.))
    first, second, low, high = first[sharp], second[sharp], low[sharp], high[sharp]
    corners = vertices[triangles[first]]
    normals = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
    opposite = triangles[second].sum(axis=1) - low - high
    return bool(np.any(np.einsum('ij,ij->i', normals, vertices[opposite] - vertices[low]) < 0))


def narrowest(points):
    """The least width of a flat set of points in any direction; a round outline drawn by chords counts as the arc."""
    import numpy as np
    from scipy.spatial import ConvexHull, QhullError
    try:
        outline = points[ConvexHull(points).vertices]
    except QhullError:
        return 0.
    along = np.roll(outline, -1, axis=0) - outline
    length = np.linalg.norm(along, axis=1)
    along /= length[:, None]
    width = float(np.ptp(outline @ np.column_stack([-along[:, 1], along[:, 0]]).T, axis=0).min())
    turn = np.arccos(np.clip(np.einsum('ij,ij->i', along, np.roll(along, -1, axis=0)), -1., 1.))
    bulge = (length / 2 * np.tan(turn / 4))[turn < np.radians(40.)]
    return width + 2 * float(bulge.max(initial=0.))


def _outline(flat, low, high):
    """Which rim edges of a flat face (vertex low to high of flat, 2D) lie on its outer loop, not around a hole."""
    import numpy as np
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    names, place = np.unique(np.concatenate([low, high]), return_inverse=True)
    count, label = connected_components(coo_matrix((np.ones(len(low)), (place[:len(low)], place[len(low):])),
                                                   shape=(len(names), len(names))), directed=False)
    sizes = [float(np.prod(np.ptp(flat[names[label == index]], axis=0))) for index in range(count)]
    return label[place[:len(low)]] == int(np.argmax(sizes))


def flat_ends(vertices, triangles, axis, side):
    """The separate flat faces of a mesh farthest along an axis, those a planar_loop selects: [{'width': mm between the two
    nearest parallel lines around it, 'turn': (least, greatest) degrees by which the body turns down at its outline,
    'flattest': the least of an edge (RIM_DEG), None without one}]."""
    import numpy as np
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    from .build_refusals import _neighbours
    index = 'XYZ'.index(axis)
    chosen = np.flatnonzero(end_triangles(vertices, triangles, axis, side))
    if not len(chosen):
        return []
    place = np.full(len(triangles), -1)
    place[chosen] = np.arange(len(chosen))
    first, second, cosine, low, high = _neighbours(vertices, triangles)
    a, b = place[first], place[second]
    inside, rim = (a >= 0) & (b >= 0), (a >= 0) != (b >= 0)
    count, label = connected_components(coo_matrix((np.ones(int(inside.sum())), (a[inside], b[inside])),
                                                   shape=(len(chosen), len(chosen))), directed=False)
    owner, turn = label[np.maximum(a, b)[rim]], np.degrees(np.arccos(np.clip(cosine[rim], -1., 1.)))
    flat, found = np.delete(vertices, index, axis=1), []
    low, high = low[rim], high[rim]
    for region in range(count):
        here = np.flatnonzero(owner == region)
        if len(here):
            turns = turn[here[_outline(flat, low[here], high[here])]]
            edges = turns[turns >= RIM_DEG]
            found.append({'width': narrowest(flat[np.unique(triangles[chosen[label == region]])]),
                          'turn': (float(turns.min()), float(turns.max())),
                          'flattest': float(edges.min()) if len(edges) else None})
    return found


FILLET_RIDGE = 1.04     # a fillet a little over half the width still closes in a ridge: 10.2 of 20 mm built, 10.5 not
CHAMFER_FLATTEST = 45.5  # degrees: at 45 the cut is parallel to the wall, just above it its other side is endless
RIM_DEG = 12.           # where a round face goes on from a flat one its first facet turns by up to a step of the draft
CREASE_DEG = 18.        # anywhere else on a draft: less may be the facets of a curved face


def flattest_edge(vertices, triangles):
    """(degrees, [x, y, z]) of the edge of a mesh whose two faces turn the least, or None. Edges that turn by less than
    CREASE_DEG are taken for facets of a curved face; slivers of a Boolean say nothing."""
    import numpy as np
    from .build_refusals import _neighbours
    first, second, cosine, low, high = _neighbours(vertices, triangles)
    turn = np.degrees(np.arccos(np.clip(cosine, -1., 1.)))
    corners = vertices[triangles]
    area = np.linalg.norm(np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0]), axis=1)
    length = np.linalg.norm(vertices[high] - vertices[low], axis=1)
    height = np.minimum(area[first], area[second]) / np.maximum(length, 1e-12)
    real = np.flatnonzero((turn >= CREASE_DEG) & (length > .05) & (height > .02))
    if not len(real):
        return None
    best = real[int(np.argmin(turn[real]))]
    return float(turn[best]), [round(float(v), 3) for v in (vertices[low[best]] + vertices[high[best]]) / 2.]


def too_flat(size, turn, at=None):
    """CHAMFER_EDGE_TOO_FLAT for a chamfer of one size, or None: one such edge among others is enough (29.12.2026)."""
    if turn is None or turn > CHAMFER_FLATTEST:
        return None
    return {'code': 'CHAMFER_EDGE_TOO_FLAT', 'size_mm': size, 'edge_turns_deg': round(turn, 2),
            **({'near_mm': at} if at is not None else {}),
            'action': f'the faces at an edge of it turn by {turn:.1f} degrees only and a chamfer of one size is cut at 45 '
                      f'degrees: the whole feature fails, with every size. Give two distances: ({size:g}, {size:g})'}


def loop_refusal(kind, sizes, ends):
    """What SolidWorks refuses of a fillet or chamfer around flat ends (flat_ends), or None: {'code', 'size_mm',
    'largest_mm', 'width_mm', 'action'}. Probes of 28.12.2026: half the narrow side of the face is the limit, whatever the
    thickness below it (10 mm around a face 20 mm wide of a plate of 8 mm builds) and the holes in it."""
    import math
    for end in sorted(ends, key=lambda item: item['width']):
        (least, greatest), half = end['turn'], end['width'] / 2
        flat = too_flat(sizes[0], end['flattest']) if kind == 'chamfer' and len(sizes) == 1 else None
        if flat:
            return flat
        if kind == 'fillet':
            # The least radius of two; the rolling ball touches the flat face at radius x tan(turn / 2) from the edge.
            size, reach, spare = min(sizes), math.tan(math.radians(min(least, 179.)) / 2), FILLET_RIDGE
        else:
            # One size: 45 degrees against the flat face or the wall, so on an undercut edge it may take less of the face.
            size, spare = sizes[0], 1 + 1e-6
            reach = 1. if len(sizes) > 1 or greatest <= 90. else \
                math.sin(math.radians(45.)) / math.sin(math.radians(min(greatest, 134.) - 45.))
        if size * reach > half * spare:
            return {'code': 'FILLET_EXCEEDS_GEOMETRY', 'size_mm': size, 'largest_mm': half / reach, 'width_mm': end['width'],
                    'action': f"reduce the size below {half / reach:.3g} mm: the flat face is {end['width']:.4g} mm wide and "
                              'the edge runs along both sides'}
    return None
