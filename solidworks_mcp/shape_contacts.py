"""Union and intersection inputs that touch in one plane: COPLANAR_UNION_CONTACT, COM-free.

A union of two inputs that overlap and also have a face, or an edge, lying exactly in the plane
of a flat face of the other leaves the native body invalid (Check3 faults on the coincident
edges): a rim barrel step on the back face of a spoke disc (X 9.25) and the disc's front edge
in the plane of the barrel lip (X 9.955) gave NATIVE_BODY_INVALID four times. Inputs that only
touch (a cap stacked on a hub end) and flush faces of overlapping inputs build fine and are not
reported.

The check runs on the exact draft meshes (manifold3d). A flat face is a group of edge-connected
coplanar triangles whose every boundary edge is sharp: a real planar face, not a facet of a
sampled curved surface.
"""

from __future__ import annotations

import math

import numpy as np

PARALLEL = 1 - 1e-9          # |n1 . n2| above this: parallel planes.
PLANE_MM = 1e-4              # Planes closer than this coincide; an edge this close lies in a plane.
SHARP_COS = math.cos(math.radians(20))   # A mesh edge sharper than 20 degrees bounds a real face.
MIN_AREA_MM2 = 1e-6
MIN_OVERLAP_MM3 = 1e-6
MAX_PAIRS = 400              # Input pairs examined per Boolean.


def _mesh(solid):
    from .shape_solids import mesh_arrays
    return mesh_arrays(solid)


def mesh_faces(solid):
    """Flat faces and sharp edges of a closed draft mesh.

    Returns {'faces': [{'normal', 'offset', 'triangles' (K, 3, 3), 'origin' (most common original id),
    'area'}], 'edges': (E, 2, 3) sharp edge segments, 'edge_faces': (E, 2) flat face index or -1
    on each side, 'edge_origin': (E,) original id}.
    """
    vertices, triangles, origin = _mesh(solid)
    if not len(triangles):
        return {'faces': [], 'edges': np.zeros((0, 2, 3)), 'edge_faces': np.zeros((0, 2), int),
                'edge_origin': np.zeros(0, int)}
    corners = vertices[triangles]
    normals = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
    doubled = np.linalg.norm(normals, axis=1)
    keep = doubled > 1e-12
    normals[keep] /= doubled[keep][:, None]
    offsets = np.einsum('ij,ij->i', normals, corners[:, 0])
    count = len(triangles)
    edges = np.concatenate([triangles[:, [0, 1]], triangles[:, [1, 2]], triangles[:, [2, 0]]])
    owner = np.tile(np.arange(count), 3)
    key = np.sort(edges, axis=1)
    order = np.lexsort((key[:, 1], key[:, 0]))
    key, owner = key[order], owner[order]
    same = np.all(key[1:] == key[:-1], axis=1)
    index = np.flatnonzero(same)
    first, second, pairs = owner[index], owner[index + 1], key[index]
    dots = np.einsum('ij,ij->i', normals[first], normals[second])
    coplanar = (dots > PARALLEL) & (np.abs(offsets[first] - offsets[second]) < 1e-6) & keep[first] & keep[second]
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    graph = coo_matrix((np.ones(int(coplanar.sum())), (first[coplanar], second[coplanar])), shape=(count, count))
    groups, labels = connected_components(graph, directed=False)
    boundary = labels[first] != labels[second]
    smooth = boundary & (dots >= SHARP_COS)
    curved = np.zeros(groups, bool)
    curved[labels[first[smooth]]] = True
    curved[labels[second[smooth]]] = True
    area = np.bincount(labels, weights=doubled / 2, minlength=groups)
    flat_index = -np.ones(groups, int)
    faces = []
    for group in np.flatnonzero(~curved & (area > MIN_AREA_MM2)):
        members = np.flatnonzero(labels == group)
        seed = members[np.argmax(doubled[members])]
        ids, counts = np.unique(origin[members], return_counts=True)
        flat_index[group] = len(faces)
        faces.append({'normal': normals[seed], 'offset': float(offsets[seed]), 'triangles': corners[members],
                      'origin': int(ids[np.argmax(counts)]), 'area': float(area[group])})
    sharp = boundary & (dots < SHARP_COS)
    segment = vertices[pairs[sharp]]
    sides = np.column_stack([flat_index[labels[first[sharp]]], flat_index[labels[second[sharp]]]])
    # Plane (normal, offset) of the two triangles at every sharp edge.
    planes = np.stack([np.column_stack([normals[first[sharp]], offsets[first[sharp]]]),
                       np.column_stack([normals[second[sharp]], offsets[second[sharp]]])], axis=1)
    return {'faces': faces, 'edges': segment, 'edge_faces': sides, 'edge_origin': origin[first[sharp]],
            'edge_planes': planes}


def _basis(normal):
    """In-plane axes of a plane; the same for both senses of the normal, so opposite faces share them."""
    normal = np.asarray(normal, float)
    axis = int(np.argmax(np.abs(normal)))
    if normal[axis] < 0:
        normal = -normal
    seed = np.eye(3)[int(np.argmin(np.abs(normal)))]
    u = np.cross(normal, seed)
    u /= np.linalg.norm(u)
    return u, np.cross(normal, u)


def _region(face):
    """The face as one shapely geometry in its plane basis (cached on the face)."""
    if '_region' not in face:
        import shapely
        u, v = _basis(face['normal'])
        flat = np.stack([face['triangles'] @ u, face['triangles'] @ v], axis=-1)
        polygons = shapely.polygons(np.concatenate([flat, flat[:, :1]], axis=1))
        polygons = polygons[shapely.area(polygons) > 1e-12]
        face['_region'] = shapely.union_all(polygons).buffer(0) if len(polygons) else None
        face['_basis'] = (u, v)
    return face['_region']


def plane_text(normal, offset):
    axis = int(np.argmax(np.abs(normal)))
    if abs(abs(normal[axis]) - 1) < 1e-6:
        value = offset * np.sign(normal[axis])
        return {'axis': 'XYZ'[axis], 'at_mm': round(float(value), 4), 'text': f"{'XYZ'[axis]} = {round(float(value), 4):g}"}
    return {'normal': [round(float(v), 5) for v in normal], 'offset_mm': round(float(offset), 4),
            'text': f'plane n={[round(float(v), 4) for v in normal]} d={round(float(offset), 4):g}'}


def _coplanar(a, b):
    """Sign of the normals (+1 same, -1 opposite) when two flat faces lie in one plane, else 0."""
    dot = float(np.dot(a['normal'], b['normal']))
    if abs(dot) < PARALLEL:
        return 0
    sign = 1 if dot > 0 else -1
    return sign if abs(a['offset'] - sign * b['offset']) < PLANE_MM else 0


def _box(solid):
    low, high = solid.bounding_box()[:3], solid.bounding_box()[3:]
    return np.asarray(low, float), np.asarray(high, float)


def _overlap(a, b):
    try:
        return float((a ^ b).volume()) > MIN_OVERLAP_MM3
    except Exception:
        return False


RAY = np.array([.5773, .5774, .5772])    # A direction no axis-aligned face is parallel to.
MIN_EDGE_CONTACT_MM = .5                 # Shorter edge contacts built natively (a 0.22 mm fin edge).


def _inside(solid, point, reach=1e4):
    """Whether a point is inside a closed draft solid: parity of the hits of one ray."""
    start = np.asarray(point, float)
    try:
        hits = solid.ray_cast(tuple(start), tuple(start + RAY * reach))
    except Exception:
        return False
    return sum(1 for hit in hits if float(hit.distance) * reach > 1e-7) % 2 == 1


def pair_contacts(first, second, solids=None):
    """Face and edge contacts of two inputs: [{'kind', 'plane', 'at_mm', 'origins', 'size'}].

    solids: (solid of first, solid of second). An edge of one input in a face of the other counts
    only where that face stays on the outside of the union (just outside it is not inside the
    input the edge belongs to): an edge on a face the other input covers disappears in the union.
    """
    import shapely
    found = []
    planes = set()
    # Face against face: coplanar with opposite normals and overlapping regions.
    for a in first['faces']:
        for b in second['faces']:
            sign = _coplanar(a, b)
            if sign == 0:
                continue
            planes.add((id(a), id(b)))
            if sign > 0:
                continue                  # Flush faces of overlapping inputs merge without trouble.
            region_a, region_b = _region(a), _region(b)
            if region_a is None or region_b is None:
                continue
            common = region_a.intersection(region_b)
            if common.is_empty or common.area <= MIN_AREA_MM2:
                continue
            u, v = a['_basis']
            point = common.representative_point()
            at = a['normal'] * a['offset'] + u * point.x + v * point.y
            # The plane point plus in-plane coordinates: u and v are orthogonal to the normal.
            at = at - a['normal'] * (float(np.dot(at, a['normal'])) - a['offset'])
            found.append({'kind': 'area', 'plane': plane_text(a['normal'], a['offset']),
                          'at_mm': [round(float(x), 4) for x in at], 'origins': (a['origin'], b['origin']),
                          'area_mm2': round(float(common.area), 4)})
    # Edge of one input lying in a flat face of the other.
    for source, target, flip in ((first, second, False), (second, first, True)):
        source_solid = (solids[1] if flip else solids[0]) if solids else None
        edges = source['edges']
        if not len(edges):
            continue
        for b in target['faces']:
            distance = np.abs(edges @ b['normal'] - b['offset'])
            inside = np.flatnonzero(np.all(distance < PLANE_MM, axis=1))
            if not len(inside):
                continue
            # Edges of a face of the source in the same plane belong to a face contact or a flush face.
            planes = source['edge_planes'][inside]
            dots = planes[:, :, :3] @ b['normal']
            same = (np.abs(dots) > PARALLEL) & (np.abs(planes[:, :, 3] - np.sign(dots) * b['offset']) < PLANE_MM)
            keep = [k for k, flush in zip(inside, same.any(axis=1)) if not flush]
            if not keep:
                continue
            region = _region(b)
            if region is None:
                continue
            u, v = b['_basis']
            middle = edges[keep].mean(axis=1)
            points = shapely.points(np.column_stack([middle @ u, middle @ v]))
            hit = shapely.intersects(region.buffer(PLANE_MM), points)
            if source_solid is not None:
                for k in np.flatnonzero(hit):
                    # Covered by the input of the edge just outside the face: the face is inside the union.
                    if _inside(source_solid, middle[k] + b['normal'] * .01):
                        hit[k] = False
            if not hit.any():
                continue
            chosen = np.asarray(keep)[hit]
            length = float(np.linalg.norm(edges[chosen, 1] - edges[chosen, 0], axis=1).sum())
            if length < MIN_EDGE_CONTACT_MM:
                continue
            at = middle[np.flatnonzero(hit)[0]]
            origin = int(np.bincount(source['edge_origin'][chosen]).argmax()) if len(chosen) else -1
            origins = (b['origin'], origin) if flip else (origin, b['origin'])
            found.append({'kind': 'edge', 'plane': plane_text(b['normal'], b['offset']),
                          'at_mm': [round(float(x), 4) for x in at], 'origins': origins,
                          'edge_length_mm': round(length, 4)})
    return found


def face_contact(first, second, step=1e-3, smallest=.05):
    """Whether two solids that do not overlap lie face to face with a rounding between the faces (a knitted foot 1.3e-7
    mm under its stem was called an edge contact). Moved by step the faces overlap by their area times step; bodies that
    meet along an edge only by a hair of it."""
    box = _box(second)
    limit = max(smallest, 2 * step * float(np.linalg.norm(box[1] - box[0])))
    for axis in range(3):
        for sign in (1., -1.):
            move = [0., 0., 0.]
            move[axis] = sign * step
            if float((first ^ second.translate(move)).volume()) / step > limit:
                return True
    return False


def edge_contacts(node, solids, owners=None):
    """Inputs of a union that touch only along an edge or at a vertex.
    The native union keeps a non-manifold edge there and the STL of the body fails its check (a flipper whose two
    zones met on an edge, three attempts). Touching without overlap and without a shared face: their union keeps
    them as separate shells (a shared face would merge them)."""
    g = node['geometry']
    if node['kind'] != 'combine' or g.get('operation') != 'union':
        return []
    seeds = [seed for seed in g.get('seeds') or [] if solids.get(seed) is not None]
    boxes = {seed: _box(solids[seed]) for seed in seeds}
    found, pairs = [], 0
    for i, a in enumerate(seeds):
        for b in seeds[i + 1:]:
            (la, ha), (lb, hb) = boxes[a], boxes[b]
            if np.any(la > hb + PLANE_MM) or np.any(lb > ha + PLANE_MM):
                continue
            pairs += 1
            if pairs > MAX_PAIRS:
                return found
            first, second = solids[a], solids[b]
            if _overlap(first, second) or float(first.min_gap(second, .01)) > 1e-5:
                continue
            if len((first + second).decompose()) < len(first.decompose()) + len(second.decompose()):
                continue                    # a shared face merged them: a sound union
            if face_contact(first, second):
                continue
            low, high = np.maximum(la, lb), np.minimum(ha, hb)
            found.append({'combine': node['id'], 'operation': 'union', 'inputs': [a, b], 'components': [a, b],
                          'kind': 'edge_only', 'at_mm': [round(float(v), 4) for v in (low + high) / 2.]})
    return found


def coplanar_contacts(node, solids, owners, cache=None):
    """COPLANAR_UNION_CONTACT records of one union or intersection node of the draft.

    solids: draft solid of every component; owners: manifold original id -> primitive component.
    cache: {id(solid): mesh_faces(solid)} shared between nodes.
    """
    g = node['geometry']
    if node['kind'] != 'combine' or g.get('operation') not in {'union', 'intersection'}:
        return []
    cache = {} if cache is None else cache
    seeds = [seed for seed in g.get('seeds') or [] if solids.get(seed) is not None]
    boxes = {seed: _box(solids[seed]) for seed in seeds}
    results, seen, pairs = [], set(), 0
    for i, a in enumerate(seeds):
        for b in seeds[i + 1:]:
            (la, ha), (lb, hb) = boxes[a], boxes[b]
            if np.any(la > hb + PLANE_MM) or np.any(lb > ha + PLANE_MM):
                continue
            pairs += 1
            if pairs > MAX_PAIRS:
                break
            faces = []
            for seed in (a, b):
                key = id(solids[seed])
                if key not in cache:
                    cache[key] = mesh_faces(solids[seed])
                faces.append(cache[key])
            contacts = pair_contacts(*faces, solids=(solids[a], solids[b]))
            if not contacts or not _overlap(solids[a], solids[b]):
                continue
            for contact in contacts:
                names = [owners.get(origin, seed) for origin, seed in zip(contact['origins'], (a, b))]
                key = (tuple(sorted(names)), contact['plane']['text'])
                if key in seen:
                    continue
                seen.add(key)
                results.append({'combine': node['id'], 'operation': g['operation'], 'inputs': [a, b],
                                'components': names, 'kind': contact['kind'], 'plane': contact['plane'],
                                'at_mm': contact['at_mm'],
                                **{k: contact[k] for k in ('area_mm2', 'edge_length_mm') if k in contact}})
    return results
