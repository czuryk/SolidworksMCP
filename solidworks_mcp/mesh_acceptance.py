"""Structural checks on the actual exported triangles, without mesh repair."""
import numpy as np


AXES = 'XYZ'


def bbox_deltas(points, native_bbox, native_points=None):
    """Where the STL box and the native box differ: every axis and side, and the worst side.

    delta = STL value - native value, so on a max side a positive delta is STL beyond the native
    extent and on a min side a negative one is. 'outward' is that signed so positive is always
    beyond. The worst side carries the extreme STL vertex and, when known, the native point.
    """
    points = np.asarray(points, dtype=np.float64).reshape(-1, 3)
    lo, hi = points.min(axis=0), points.max(axis=0)
    deltas, worst = {}, None
    for i, axis in enumerate(AXES):
        deltas[axis] = {}
        for side, value, sign in (('min', lo[i], -1.), ('max', hi[i], 1.)):
            native = float(native_bbox[side][i])
            delta = float(value) - native
            deltas[axis][side] = round(delta, 6)
            if worst is None or abs(delta) > abs(worst['delta_mm']):
                index = int(np.argmax(points[:, i] * sign))
                worst = {'axis': axis, 'side': side, 'delta_mm': round(delta, 6),
                         'outward_mm': round(delta * sign, 6), 'stl_value': round(float(value), 6),
                         'native_value': round(native, 6),
                         'stl_point': [round(float(v), 5) for v in points[index]]}
                if native_points and native_points.get(side):
                    worst['native_point'] = [round(float(v), 5) for v in native_points[side][i]]
    return deltas, worst


def classify_bbox_failure(worst, tolerance, on_body_mm=None):
    """Likely cause of a bbox rejection.

    on_body_mm: distance of the worst STL vertex from the native body, when the caller measured it.
    """
    if worst is None:
        return None
    if worst['outward_mm'] > 0:
        if on_body_mm is not None and on_body_mm <= max(tolerance, .005):
            return {'cause': 'NATIVE_EXTENT_SUSPECT',
                    'explanation': 'the STL vertex beyond the native extent lies on the native body: the native '
                                   'extreme missed it (see NATIVE_EXTENT_DISAGREES); the geometry is fine'}
        return {'cause': 'STL_BEYOND_NATIVE_EXTENT',
                'explanation': 'the STL reaches beyond the native extent: a thin fragment or sliver of the body, '
                               'or a facet off the surface; look at the STL point and the component there'}
    return {'cause': 'STL_SHORT_OF_NATIVE_EXTENT',
            'explanation': 'the native extent reaches beyond every STL vertex: a thin fragment the tessellation '
                           'dropped, or a native extreme on a tiny face; look at the native point'}


def unique_rows(rows):
    """(the different rows in order, the row each one is, how often it occurs) of an array of whole numbers: what
    np.unique(rows, axis=0) answers, sorted column by column instead of row against row."""
    order = np.lexsort(rows.T[::-1])
    ordered = rows[order]
    first = np.ones(len(rows), bool)
    first[1:] = (ordered[1:] != ordered[:-1]).any(axis=1)
    inverse = np.empty(len(rows), np.int64)
    inverse[order] = np.cumsum(first) - 1
    return ordered[first], inverse, np.diff(np.append(np.flatnonzero(first), len(rows)))


def loose_vertices(faces, count):
    """One bool per vertex (count of them): its facets are not one closed fan around it.

    Every facet at a vertex joins its two other corners; these links must be one ring: a bow tie gives several, the rim of
    an open mesh a line, an edge of more than two facets a fork."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    faces = np.asarray(faces, np.int64)
    at = np.tile(faces.ravel(), 2)
    ends = np.concatenate((np.roll(faces, -1, axis=1).ravel(), np.roll(faces, -2, axis=1).ravel()))
    nodes, index = np.unique(at * count + ends, return_inverse=True)        # a corner as a vertex sees it
    vertex, half = nodes // count, len(index) // 2
    low, high = np.minimum(index[:half], index[half:]), np.maximum(index[:half], index[half:])
    links = np.unique(low * len(nodes) + high)
    low, high = links // len(nodes), links % len(nodes)
    met = np.bincount(low, minlength=len(nodes)) + np.bincount(high[low != high], minlength=len(nodes))
    rings, label = connected_components(coo_matrix((np.ones(len(low), np.int8), (low, high)), shape=(len(nodes),) * 2),
                                        directed=False)
    owner = np.zeros(rings, np.int64)
    owner[label] = vertex
    loose = np.bincount(owner, minlength=count) > 1
    loose[vertex[met != 2]] = True
    return loose


def inspect_mesh(triangles, expected_volume, native_bbox, deviation_mm, native_points=None, allow_split_edges=False):
    triangles = np.asarray(triangles, dtype=np.float64)
    if triangles.ndim != 3 or triangles.shape[1:] != (3,3) or not len(triangles) or not np.isfinite(triangles).all():
        raise ValueError('Invalid exported triangles')
    # Float32 STL coordinates have finite precision. Quantization is only an
    # adjacency test; coordinates/files are never welded or rewritten.
    tolerance = max(1e-6, float(np.max(np.abs(triangles)))*2e-7)
    vertices, inverse, _ = unique_rows(np.rint(triangles.reshape(-1,3)/tolerance).astype(np.int64))
    faces = inverse.reshape(-1,3)
    cross = np.cross(triangles[:,1]-triangles[:,0], triangles[:,2]-triangles[:,0])
    area2 = np.linalg.norm(cross, axis=1)
    degenerate = int(np.count_nonzero((faces[:,0]==faces[:,1]) | (faces[:,1]==faces[:,2]) |
                                    (faces[:,2]==faces[:,0]) | (area2<=1e-14)))
    ordered = np.concatenate((faces[:,[0,1]], faces[:,[1,2]], faces[:,[2,0]]))
    # One number per edge (and per facet below) sorts ten times quicker than rows.
    low, high = np.sort(ordered, axis=1).T
    edges, edge_map, counts = np.unique(low*len(vertices)+high, return_inverse=True, return_counts=True)
    balance = np.bincount(edge_map, weights=np.where(ordered[:,0]<ordered[:,1],1,-1))
    boundary = int(np.count_nonzero(counts==1)); nonmanifold = int(np.count_nonzero(counts>2))
    # Two shells touching along an edge give an edge of four facets, two
    # each way. Split (each shell its own copy of the edge, as a facet list already is) the mesh is sound; slicers
    # take it. allow_split_edges accepts such edges and their vertices.
    split = (counts==4)&(balance==0)
    split_count = int(np.count_nonzero(split))
    if allow_split_edges:
        nonmanifold -= split_count
    winding = int(np.count_nonzero((counts==2)&(balance!=0)))
    corners = np.sort(faces, axis=1)
    duplicate = len(faces)-len(unique_rows(np.column_stack((corners[:,0]*len(vertices)+corners[:,1], corners[:,2])))[0])
    # A closed edge graph can still contain a bow-tie vertex. Its link must be
    # one cycle; multiple cycles indicate disconnected local surface fans.
    loose = loose_vertices(faces, len(vertices))
    if allow_split_edges and split_count:
        loose[np.concatenate((edges[split]//len(vertices), edges[split]%len(vertices)))] = False
    bad_vertices = int(np.count_nonzero(loose))
    origin = triangles.reshape(-1,3).mean(axis=0)
    shifted = triangles-origin
    volume = float(np.einsum('ij,ij->i', shifted[:,0],np.cross(shifted[:,1],shifted[:,2])).sum()/6)
    volume_error = abs(volume-expected_volume)/expected_volume if expected_volume>0 else float('inf')
    lo=triangles.reshape(-1,3).min(axis=0);hi=triangles.reshape(-1,3).max(axis=0)
    bbox_delta = max(float(np.max(np.abs(lo-native_bbox['min']))),float(np.max(np.abs(hi-native_bbox['max']))))
    bbox_tolerance = max(2*deviation_mm, 4*tolerance)
    topology_ok = not (degenerate or boundary or nonmanifold or winding or duplicate or bad_vertices)
    passed = topology_ok and volume>0 and volume_error<=.01 and bbox_delta<=bbox_tolerance
    result = {'passed':bool(passed), 'triangles':len(faces), 'vertices':len(vertices),
            'adjacency_tolerance_mm':tolerance, 'boundary_edges':boundary,'nonmanifold_edges':nonmanifold,
            'inconsistent_edges':winding,'nonmanifold_vertices':bad_vertices,
            **({'split_edges':split_count,'split_edges_allowed':bool(allow_split_edges)} if split_count else {}),
            'degenerate_triangles':degenerate,'duplicate_triangles':int(duplicate),
            'signed_volume_mm3':volume,'native_volume_mm3':expected_volume,
            'relative_volume_error':volume_error,'relative_volume_tolerance':.01,
            'bbox_max_delta_mm':bbox_delta,'bbox_tolerance_mm':bbox_tolerance,
            'self_intersections':'NOT_CHECKED', 'repair_performed':False}
    if bbox_delta > bbox_tolerance:
        # Where, not only how much: every axis and side, the worst side and its likely cause.
        deltas, worst = bbox_deltas(triangles, native_bbox, native_points)
        result.update(bbox_deltas_mm=deltas, bbox_worst=worst,
                      bbox_failure=classify_bbox_failure(worst, bbox_tolerance))
    return result
