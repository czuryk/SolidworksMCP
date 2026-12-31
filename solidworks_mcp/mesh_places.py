"""Where a triangle mesh is not closed, as places with the components beside them; COM-free.

The check of an export mesh gave counts and up to five loose edges. Three places on a
large part took 35 minutes to find: the edges of one place are now one entry with its middle, and the drafted
components whose surface passes there are named.
"""

from __future__ import annotations

import numpy as np

from .mesh_cleanup import edge_graph, indexed_mesh

JOIN_MM = .1                 # Defects closer than this are one place.
BESIDE_MM = .05              # A component whose surface passes this close to a place is named.
TOPOLOGY = ('boundary_edges', 'nonmanifold_edges', 'inconsistent_edges', 'nonmanifold_vertices',
            'degenerate_triangles', 'duplicate_triangles')


def topology_defects(checked):
    """The counts of inspect_mesh that make a mesh refused whatever its volume and extents are."""
    return {key: checked[key] for key in TOPOLOGY if checked.get(key)}


def pinched_vertices(faces, count):
    """Vertices whose facets fall into several fans: two shells that meet in one point."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    total = len(faces)
    if not total:
        return np.zeros(0, int)
    ordered = np.concatenate((faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [2, 0]]))
    corner = np.concatenate((np.column_stack([np.arange(total) * 3, np.arange(total) * 3 + 1]),
                             np.column_stack([np.arange(total) * 3 + 1, np.arange(total) * 3 + 2]),
                             np.column_stack([np.arange(total) * 3 + 2, np.arange(total) * 3])))
    turned = ordered[:, 0] > ordered[:, 1]
    ordered[turned] = ordered[turned][:, ::-1]
    corner[turned] = corner[turned][:, ::-1]
    order = np.lexsort((ordered[:, 1], ordered[:, 0]))
    ordered, corner = ordered[order], corner[order]
    same = np.flatnonzero(np.all(ordered[1:] == ordered[:-1], axis=1))
    rows = np.concatenate([corner[same, 0], corner[same, 1]])
    columns = np.concatenate([corner[same + 1, 0], corner[same + 1, 1]])
    _, labels = connected_components(coo_matrix((np.ones(len(rows), np.int8), (rows, columns)),
                                                shape=(3 * total, 3 * total)), directed=False)
    fans = np.unique(np.column_stack([faces.ravel(), labels]), axis=0)
    return np.flatnonzero(np.bincount(fans[:, 0], minlength=count) > 1)


def defect_places(triangles, limit=5):
    """The places of a mesh where it is open, shared by more than two facets, turned over, pinched or collapsed.

    Returns ([{'at_mm', 'vertices_mm' (the longest defect edge), 'incident_count', 'edges', 'length_mm'}], how many
    places there are). The first ones are those with the longest defects."""
    tri, vertices, faces, _ = indexed_mesh(triangles)
    collapsed = (faces[:, 0] == faces[:, 1]) | (faces[:, 1] == faces[:, 2]) | (faces[:, 2] == faces[:, 0])
    edges, _, counts, _, balance = edge_graph(faces)
    bad = np.flatnonzero((counts != 2) | (balance != 0))
    segments = [vertices[edges[bad]]]
    incident = [counts[bad]]
    if not len(bad):
        area2 = np.linalg.norm(np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]), axis=1)
        flat = np.flatnonzero(collapsed | (area2 <= 1e-14))
        centres = tri[flat].mean(axis=1)
        pinched = pinched_vertices(faces[~collapsed], len(vertices))
        points = np.concatenate([centres, vertices[pinched]])
        segments.append(np.stack([points, points], axis=1))
        incident.append(np.concatenate([np.ones(len(flat), int), np.full(len(pinched), 2)]))
    segments, incident = np.concatenate(segments), np.concatenate(incident)
    if not len(segments):
        return [], 0
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    from scipy.spatial import cKDTree
    # Ends within JOIN_MM of each other are one place; the two ends of an edge always are.
    count = len(segments)
    pairs = cKDTree(segments.reshape(-1, 3)).query_pairs(JOIN_MM, output_type='ndarray') // 2
    groups, labels = connected_components(coo_matrix((np.ones(len(pairs), np.int8), (pairs[:, 0], pairs[:, 1])),
                                                     shape=(count, count)), directed=False)
    length = np.linalg.norm(segments[:, 1] - segments[:, 0], axis=1)
    places = []
    for group in range(groups):
        members = np.flatnonzero(labels == group)
        longest = members[np.argmax(length[members])]
        places.append({'at_mm': [round(float(v), 4) + 0. for v in segments[longest].mean(axis=0)],
                       'vertices_mm': [[round(float(v), 3) + 0. for v in point] for point in segments[longest]],
                       'incident_count': int(incident[longest]), 'edges': int(len(members)),
                       'length_mm': round(float(length[members].sum()), 3)})
    places.sort(key=lambda item: -item['length_mm'])
    return places[:limit], groups


def surface_owners(solid, owners, at, within=BESIDE_MM):
    """Names of the primitive components whose surface passes within a distance of a point, the nearest first.

    solid: the exact draft solid of the body; owners: {original id: component} of the draft."""
    from .mesh_compare import _closest_on_triangles
    from .shape_solids import mesh_arrays
    vertices, triangles, origin = mesh_arrays(solid)
    corners = vertices[triangles]
    point = np.asarray(at, float)
    near = np.flatnonzero(np.all(corners.min(axis=1) <= point + within, axis=1) &
                          np.all(corners.max(axis=1) >= point - within, axis=1))
    if not len(near):
        return []
    chosen = corners[near]
    closest = _closest_on_triangles(np.broadcast_to(point, (len(near), 3)), chosen[:, 0], chosen[:, 1], chosen[:, 2])
    distance = np.linalg.norm(closest - point, axis=1)
    names = []
    for index in near[np.argsort(distance, kind='stable')][:int((distance <= within).sum())]:
        name = owners.get(int(origin[index]))
        if name and name not in names:
            names.append(name)
    return names


def name_places(places, item, owners, limit=6):
    """Add 'components' to the places of a body from its drafted item (its solid and who made its surface)."""
    solid = (item or {}).get('solid')
    if solid is None or not owners:
        return places
    for place in places:
        for within in (BESIDE_MM, 10 * BESIDE_MM):
            names = surface_owners(solid, owners, place['at_mm'], within)
            if names:
                place['components'] = names[:limit]
                break
    return places
