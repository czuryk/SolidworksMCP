"""Places where a drafted body holds together, or falls apart, by an edge only; COM-free.

Two cutters of one difference whose corners meet leave a body that touches itself
along an edge. With an exact contact SolidWorks refuses the Boolean (NATIVE_BOOLEAN_FAILED, no reason); with 0.0002 mm
between the corners it builds the part, answers success, and the mesh of the export is not closed: four faces share one
edge. The draft has the same edges, so it can say so before the build.

The check looks at the finished draft solid, not at pairs of cutters: a contact counts however the cutters came
together (one difference, chained differences, cut extrudes). Two sharp edges closer than NEAR_MM along a stretch are
only a candidate, since a step of 0.01 mm has them as well. What decides is a small circle around the place, across
the edge: the body fills one arc of it at a step or at any plain edge, and two separate arcs where it touches itself.

A draft shows a curved surface as facets, up to some hundredths of a millimetre off, so two curved edges may meet in
the draft and pass each other in the part. A contact between flat faces is taken as it is; one between curved faces
only when it goes on over several facets with a gap no facet error would leave (two rings on one circle).
"""

from __future__ import annotations

import math

import numpy as np

NEAR_MM = .02                # Edges closer than this are looked at (the threshold of the report).
EXACT_MM = 1e-5              # Closer than this is a contact, not a gap.
MIN_STRETCH_MM = .2          # Shorter common stretches are the corner of a feature, not a contact along an edge.
MIN_PIECE_MM = .05           # ... and shorter pieces of one are not looked at.
CURVED_PIECES, CURVED_STRETCH_MM, CURVED_GAP_MM = 4, 2., .002      # what a contact between curved faces needs
CIRCLE_MM = .05              # Radius of the circle around the place, and at least CIRCLE_GAPS gaps.
CIRCLE_GAPS = 6.
MIN_ARC_DEG = 15.            # A narrower arc is a slit or a film (thin_skins reports those), not a contact.
SHARP_COS = math.cos(math.radians(20))
MAX_CANDIDATES = 4000        # Candidate pairs looked at per body.
MAX_TRIANGLES = 1_500_000
MANY_EDGES = 40_000          # With more sharp edges only the ones beside a cutter are looked at (a woven sieve of
                             # 186 000 edges took 22 s, its draft 6 s); inputs of a union are checked apart.


def _sharp_edges(vertices, triangles):
    """(E, 2) vertex indices of the sharp edges of a closed mesh, (E, 2) the triangles beside each, and which triangles
    belong to a flat face: a group of coplanar triangles with sharp edges all around, not the facet of a curved
    surface."""
    corners = vertices[triangles]
    normals = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
    length = np.linalg.norm(normals, axis=1)
    normals /= np.where(length > 1e-12, length, 1.)[:, None]
    count = len(triangles)
    edges = np.concatenate([triangles[:, [0, 1]], triangles[:, [1, 2]], triangles[:, [2, 0]]])
    low, high = edges.min(axis=1), edges.max(axis=1)
    key = low * np.int64(len(vertices)) + high
    order = np.argsort(key, kind='stable')
    same = np.flatnonzero(key[order][1:] == key[order][:-1])
    first, second = order[same] % count, order[same + 1] % count
    dots = np.einsum('ij,ij->i', normals[first], normals[second])
    # A sliver triangle has no usable normal: its edges count as sharp, the circle decides.
    sliver = (length[first] <= 1e-12) | (length[second] <= 1e-12)
    sharp = (dots < SHARP_COS) | sliver
    chosen = order[same][sharp]
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    coplanar = ~sliver & (dots > 1 - 1e-9)
    groups, labels = connected_components(coo_matrix((np.ones(int(coplanar.sum()), np.int8),
                                                      (first[coplanar], second[coplanar])), shape=(count, count)),
                                          directed=False)
    curved = np.zeros(groups, bool)
    smooth = ~sharp & (labels[first] != labels[second])
    curved[labels[first[smooth]]] = True
    curved[labels[second[smooth]]] = True
    return (np.column_stack([low[chosen], high[chosen]]), np.column_stack([first[sharp], second[sharp]]),
            ~curved[labels])


def _near_pairs(vertices, edges):
    """Index pairs (i, j) of edges where an end of one lies within NEAR_MM of the other.

    Two edges that run beside each other along a stretch always have such an end: the one the stretch ends at."""
    import shapely
    ends = np.unique(edges)
    spread = np.ptp(vertices[ends], axis=0)
    plane = np.sort(np.argsort(spread)[1:])            # the two widest directions keep the hits of the index few
    flat = vertices[:, plane]
    lines = shapely.linestrings(flat[edges])
    tree = shapely.STRtree(lines)
    points, hits = tree.query(shapely.points(flat[ends]), predicate='dwithin', distance=NEAR_MM)
    points = ends[points]
    keep = (edges[hits, 0] != points) & (edges[hits, 1] != points)
    points, hits = points[keep], hits[keep]
    a, b = vertices[edges[hits, 0]], vertices[edges[hits, 1]]
    p, run = vertices[points], b - a
    size = np.einsum('ij,ij->i', run, run)
    along = np.clip(np.einsum('ij,ij->i', p - a, run) / np.maximum(size, 1e-30), 0., 1.)
    near = np.linalg.norm(a + along[:, None] * run - p, axis=1) <= NEAR_MM
    points, hits = points[near], hits[near]
    if not len(points):
        return np.zeros((0, 2), int)
    # Every edge that ends at the point against the edge it lies beside.
    order = np.argsort(edges.ravel(), kind='stable')
    sorted_ends = edges.ravel()[order]
    start = np.searchsorted(sorted_ends, points, 'left')
    stop = np.searchsorted(sorted_ends, points, 'right')
    repeat = stop - start
    owner = np.repeat(np.arange(len(points)), repeat)
    offset = np.arange(len(owner)) - np.repeat(np.cumsum(repeat) - repeat, repeat)
    incident = order[np.repeat(start, repeat) + offset] // 2
    pairs = np.sort(np.column_stack([incident, hits[owner]]), axis=1)
    return np.unique(pairs[pairs[:, 0] != pairs[:, 1]], axis=0)


def _stretches(vertices, edges, pairs):
    """Where the edges of every pair run within NEAR_MM of each other: (middle, direction, gap, length), pairs apart
    or crossing are left out."""
    a, b = vertices[edges[pairs[:, 0], 0]], vertices[edges[pairs[:, 0], 1]]
    c, d = vertices[edges[pairs[:, 1], 0]], vertices[edges[pairs[:, 1], 1]]
    run = b - a
    size = np.linalg.norm(run, axis=1)
    other = np.linalg.norm(d - c, axis=1)
    keep = (size > 1e-9) & (other > 1e-9)
    a, b, c, d, run, size = a[keep], b[keep], c[keep], d[keep], run[keep], size[keep]
    unit = run / size[:, None]
    first, second = np.einsum('ij,ij->i', c - a, unit), np.einsum('ij,ij->i', d - a, unit)
    low = np.maximum(0., np.minimum(first, second))
    high = np.minimum(size, np.maximum(first, second))
    span = high - low
    keep = span > 1e-6
    a, c, d, unit, first, second, low, high, span = (item[keep] for item in
                                                     (a, c, d, unit, first, second, low, high, span))
    lean = (second - first)[:, None]

    def apart(at):
        on = c + (d - c) * ((at - first)[:, None] / np.where(np.abs(lean) > 1e-12, lean, 1e-12))
        return on, a + unit * at[:, None]

    middle = (low + high) / 2.
    ends = [np.linalg.norm(np.subtract(*apart(at)), axis=1) for at in (low, high)]
    there, here = apart(middle)
    gap = np.linalg.norm(there - here, axis=1)
    keep = (np.maximum(*ends) <= 2 * NEAR_MM) & (gap <= NEAR_MM)
    return (there[keep] + here[keep]) / 2., unit[keep], gap[keep], span[keep]


def _crossings(corners, asked, hits, places, directions, radii):
    """Where the surface crosses a circle around every place, in the plane across its direction: per place [(angle,
    enters the body, triangle)] by angle. asked, hits: pairs of place and triangle that may meet (_around)."""
    seeds = np.eye(3)[np.argmin(np.abs(directions), axis=1)]
    u = np.cross(directions, seeds)
    u /= np.linalg.norm(u, axis=1)[:, None]
    v = np.cross(directions, u)
    local = corners[hits] - places[asked][:, None, :]
    height = np.einsum('ijk,ik->ij', local, directions[asked])
    # A vertex in the plane of the circle counts as above it: every triangle is cut in two points or in none.
    above = height >= 0
    cut = above.any(axis=1) & ~above.all(axis=1)
    local, height, above, asked, hits = local[cut], height[cut], above[cut], asked[cut], hits[cut]
    ends = np.array([1, 2, 0])
    crossed = above != above[:, ends]
    step = height - height[:, ends]
    share = np.where(crossed, height / np.where(crossed, step, 1.), 0.)
    points = local + share[:, :, None] * (local[:, ends] - local)
    chosen = np.argsort(~crossed, axis=1, kind='stable')[:, :2]
    points = np.take_along_axis(points, chosen[:, :, None], axis=1)
    x, y = np.einsum('ijk,ik->ij', points, u[asked]), np.einsum('ijk,ik->ij', points, v[asked])
    p, run = np.column_stack([x[:, 0], y[:, 0]]), np.column_stack([x[:, 1] - x[:, 0], y[:, 1] - y[:, 0]])
    a = np.einsum('ij,ij->i', run, run)
    b = 2 * np.einsum('ij,ij->i', p, run)
    c = np.einsum('ij,ij->i', p, p) - radii[asked] ** 2
    root = b * b - 4 * a * c
    normals = np.cross(local[:, 1] - local[:, 0], local[:, 2] - local[:, 0])
    across = np.column_stack([np.einsum('ij,ij->i', normals, u[asked]), np.einsum('ij,ij->i', normals, v[asked])])
    parts = []
    for sign in (-1., 1.):
        met = (a > 1e-24) & (root > 0)
        at = np.where(met, (-b + sign * np.sqrt(np.maximum(root, 0.))) / np.where(met, 2 * a, 1.), -1.)
        met &= (at >= 0) & (at < 1)
        point = p[met] + at[met][:, None] * run[met]
        enters = across[met, 1] * point[:, 0] - across[met, 0] * point[:, 1] < 0
        parts.append((asked[met], np.degrees(np.arctan2(point[:, 1], point[:, 0])), enters, hits[met]))
    asked, angles, enters, hits = (np.concatenate([part[i] for part in parts]) for i in range(4))
    order = np.lexsort((angles, asked))
    asked, angles, enters, hits = asked[order], angles[order], enters[order], hits[order]
    # The same crossing on the shared side of two triangles.
    keep = np.ones(len(asked), bool)
    keep[1:] = (asked[1:] != asked[:-1]) | (np.diff(angles) > 1e-3) | (enters[1:] != enters[:-1])
    asked, angles, enters, hits = asked[keep], angles[keep], enters[keep], hits[keep]
    result = []
    bounds = np.searchsorted(asked, np.arange(len(places) + 1))
    for low, high in zip(bounds, bounds[1:]):
        if high - low > 1 and angles[low] + 360 - angles[high - 1] < 1e-3 and enters[low] == enters[high - 1]:
            high -= 1
        # Only four crossings can be a contact: the rest is not worth a list.
        result.append(list(zip(angles[low:high].tolist(), enters[low:high].tolist(), hits[low:high].tolist()))
                      if high - low == 4 else [])
    return result


def _touches(crossings):
    """Whether the circle meets two separate arcs of the body with two real openings between them."""
    if len(crossings) != 4 or any(crossings[i][1] == crossings[i - 1][1] for i in range(4)):
        return False
    angles = [item[0] for item in crossings]
    return min((angles[(i + 1) % 4] - angles[i]) % 360 for i in range(4)) >= MIN_ARC_DEG


def self_contacts(solid, box=None, cutters=None):
    """Places where a closed draft solid touches itself, or nearly so, along an edge.

    box: ((low), (high)) to look inside only. cutters: original ids of what cuts the body; a body with very many edges
    is looked at beside those only. Returns [{'at_mm', 'direction', 'gap_mm', 'length_mm', 'origins':
    [original ids, the most frequent first]}], one entry per contact line (the pieces of a curved line are joined).
    """
    from .shape_solids import mesh_arrays
    vertices, triangles, origin = mesh_arrays(solid)
    if not len(triangles) or len(triangles) > MAX_TRIANGLES:
        return []
    edges, beside, flat = _sharp_edges(vertices, triangles)
    if cutters is not None and len(edges) > MANY_EDGES:
        edges = edges[np.isin(origin[beside], list(cutters)).any(axis=1)]
    if box is not None and len(edges):
        low, high = (np.asarray(value, float) for value in box)
        ends = vertices[edges]
        edges = edges[np.all(ends.min(axis=1) <= high + NEAR_MM, axis=1) &
                      np.all(ends.max(axis=1) >= low - NEAR_MM, axis=1)]
    # A stretch of MIN_PIECE_MM lies on two edges of at least that length: the short ones of a finely drafted curve are
    # most of the work and never the answer.
    edges = edges[np.linalg.norm(vertices[edges[:, 0]] - vertices[edges[:, 1]], axis=1) >= MIN_PIECE_MM]
    if len(edges) < 2:
        return []
    pairs = _near_pairs(vertices, edges)
    if not len(pairs):
        return []
    middles, directions, gaps, spans = (item[np.newaxis] if item.ndim == 0 else item
                                        for item in _stretches(vertices, edges, pairs))
    order = np.argsort(-spans, kind='stable')[:MAX_CANDIDATES]
    order = order[spans[order] >= MIN_PIECE_MM]
    if not len(order):
        return []
    corners = vertices[triangles]
    radii = np.maximum(CIRCLE_MM, CIRCLE_GAPS * gaps[order])
    found = []
    asked, hits = _around(corners, middles[order], radii)
    for k, crossings in zip(order, _crossings(corners, asked, hits, middles[order], directions[order], radii)):
        if _touches(crossings):
            hit = [item[2] for item in crossings]
            found.append({'at': middles[k], 'direction': directions[k], 'gap': float(gaps[k]),
                          'length': float(spans[k]), 'origins': [int(origin[index]) for index in hit],
                          'flat': bool(flat[hit].all())})
    return _lines(found)


def _around(corners, places, radii):
    """(place, triangle) index pairs where the box of the triangle comes within the radius of the place."""
    import shapely
    low, high = corners.min(axis=1), corners.max(axis=1)
    x, y, z = np.argsort(-np.ptp(corners.reshape(-1, 3), axis=0))
    tree = shapely.STRtree(shapely.box(low[:, x], low[:, y], high[:, x], high[:, y]))
    asked, hits = tree.query(shapely.box(places[:, x] - radii, places[:, y] - radii,
                                         places[:, x] + radii, places[:, y] + radii))
    keep = (low[hits, z] <= places[asked, z] + radii[asked]) & (high[hits, z] >= places[asked, z] - radii[asked])
    return asked[keep], hits[keep]


def _lines(found):
    """The pieces of one contact line as one entry: chained where the end of a piece is the start of the next."""
    if not found:
        return []
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    middles = np.array([item['at'] for item in found])
    half = np.array([item['direction'] * item['length'] / 2. for item in found])
    ends = np.stack([middles - half, middles + half], axis=1)
    count = len(found)
    if count > 1:
        from scipy.spatial import cKDTree
        joined = cKDTree(ends.reshape(-1, 3)).query_pairs(3 * NEAR_MM, output_type='ndarray') // 2
        same = [(i, j) for i, j in joined if set(found[i]['origins']) & set(found[j]['origins'])]
        rows = np.array(same, int).reshape(-1, 2)
        _, labels = connected_components(coo_matrix((np.ones(len(rows)), (rows[:, 0], rows[:, 1])),
                                                    shape=(count, count)), directed=False)
    else:
        labels = np.zeros(1, int)
    result = []
    for label in np.unique(labels):
        members = [found[i] for i in np.flatnonzero(labels == label)]
        # The same stretch is found from both of its edges, and in pieces on both sides: count the longest once.
        length = 0.
        used = []
        for item in sorted(members, key=lambda entry: -entry['length']):
            # Neighbouring chords of a curved line lie a little closer than half their lengths.
            if any(np.linalg.norm(item['at'] - other['at']) < .8 * (item['length'] + other['length']) / 2.
                   for other in used):
                continue
            used.append(item)
            length += item['length']
        gap = max(item['gap'] for item in members)
        if length < MIN_STRETCH_MM or not any(item['flat'] for item in members) and (
                len(used) < CURVED_PIECES or length < CURVED_STRETCH_MM or gap > CURVED_GAP_MM):
            continue
        longest = used[0]
        origins = [value for item in members for value in item['origins']]
        result.append({'at_mm': [round(float(v), 4) + 0. for v in longest['at']],
                       'direction': [round(float(v), 4) + 0. for v in longest['direction']],
                       'gap_mm': round(gap, 6), 'length_mm': round(length, 3),
                       'origins': sorted(set(origins), key=lambda value: -origins.count(value))})
    result.sort(key=lambda item: -item['length_mm'])
    return result


def cutter_names(nodes):
    """Names of the components that take material away: the tools of differences with everything they are made of, cut
    extrudes and grooves."""
    by_name = {node['id']: node for node in nodes or []}
    tools, queue = set(), []
    for node in nodes or []:
        g = node.get('geometry') or {}
        if node.get('kind') == 'combine' and g.get('operation') == 'difference':
            queue += list(g.get('seeds') or [])[int(g.get('targets') or 1):]
        elif node.get('kind') == 'groove' or (node.get('kind') == 'extrude' and g.get('operation') == 'cut'):
            tools.add(node['id'])
    while queue:
        name = queue.pop()
        if name in tools or name not in by_name:
            continue
        tools.add(name)
        node = by_name[name]
        if node.get('kind') in ('combine', 'place', 'fillet', 'chamfer', 'scale'):
            queue += list((node.get('geometry') or {}).get('seeds') or [])
    return tools


def touching_warnings(program, drafted):
    """CUTTERS_NEARLY_TOUCH and CUTTERS_TOUCH_ALONG_EDGE of the finished bodies of a draft."""
    meta = getattr(drafted, 'meta', None) or {}
    owners = meta.get('owners') or {}
    lines = program.get('component_lines') or {}
    cutters = cutter_names(program.get('nodes'))
    cutter_ids = [value for value, name in owners.items() if name in cutters]
    told = {tuple(sorted(item['components'])) for item in meta.get('contacts') or []
            if item.get('kind') == 'edge_only'}
    warnings = []
    for name, item in (drafted or {}).items():
        solid = item.get('solid')
        if solid is None or item.get('consumed_by') or item.get('sheet') is not None:
            continue
        grouped = {}
        for place in self_contacts(solid, cutters=cutter_ids):
            names = list(dict.fromkeys(owners.get(value) for value in place['origins'] if owners.get(value)))
            grouped.setdefault(tuple(sorted(names)), []).append((names, place))
        for key, places in grouped.items():
            if key in told:
                continue
            names, first = places[0]
            gap = max(place['gap_mm'] for _, place in places)
            exact = gap <= EXACT_MM
            tools = [value for value in names if value in cutters] or names
            who = ' and '.join(tools[:2]) if len(tools) > 1 else (
                f'{tools[0]} and the surface of {next((v for v in names if v not in tools), name)}' if tools and
                len(names) > 1 else f'the edges of {tools[0] if tools else name}')
            warnings.append({
                'code': 'CUTTERS_TOUCH_ALONG_EDGE' if exact else 'CUTTERS_NEARLY_TOUCH', 'component': name,
                'components': names or [name], 'at_mm': first['at_mm'], 'direction': first['direction'],
                'length_mm': first['length_mm'], **({} if exact else {'gap_mm': gap}),
                **({'places': len(places), 'at_mm_all': [place['at_mm'] for _, place in places[:6]]}
                   if len(places) > 1 else {}),
                **({'line': lines[tools[0]]} if tools and tools[0] in lines else {}),
                'action': (f'{who} meet along an edge, so {name} touches itself there: '
                           + ('the native Boolean fails (NATIVE_BOOLEAN_FAILED)' if exact else
                              f'the part builds, but {gap:g} mm between the edges is lost in the mesh and the STL is '
                              'not closed (MESH_NOT_MANIFOLD)' if gap <= CURVED_GAP_MM else
                              f'only {gap:g} mm of material or of air is left between the edges')
                           + '. Move one of them 0.05 mm away or let them overlap by 0.05 mm')})
    return warnings
