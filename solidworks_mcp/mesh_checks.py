"""COM-free checks on the tessellation of native bodies.

The triangles come from SolidWorks (mm, wound counter-clockwise seen from
outside), so every number here describes the body that was actually built:
its exact silhouette, whether the assembled model stands on its base, and
how thin its walls are.
"""

from __future__ import annotations

import math

import numpy as np

from .shape_draft import VIEWS, project, to_pixels
from .shape_program import AXES, ProgramError

CONTACT_TOLERANCE_MM = .05      # A face this close to the lowest point rests on the plate.
DEFAULT_MIN_WALL_MM = 1.2       # Three perimeters of a 0.4 mm nozzle.
MAX_WALL_SAMPLES = 4000
RAY_CHUNK = 256
FEW_RAYS, FEW_PAIRS = 12, 500_000       # up to so many rays, or rays times facets, every facet is tried
MOST_PAIRS = 1_000_000          # rays times facets held at once then
OPPOSING_COS = .819             # Faces within 35 degrees of parallel bound a wall; blunter ones meet at an edge.
MAX_THIN_SPOTS = 3
MAX_ACCEPTED_SPOTS = 8
EDGE_MARGIN_MM = .1             # Samples this close to a face edge measure a wedge, not a wall.
EDGE_SPACING_MM = .05           # Spacing of the face-boundary points the margin is measured to.
MAX_EDGE_POINTS = 2000000
NEAR_RESTING_MM = 2.            # Bodies this close above the plate are reported as near_resting_bodies.
OVERHANG_DEG = 45.              # Steepest overhang printed without support, from the vertical (FDM rule of thumb).
LEAN_TOLERANCE_DEG = .1         # A chamfer made at that very angle counts as printable, whatever its facets round to.
MAX_OVERHANG_SPOTS = 5
MAX_OVERHANG_RAYS = 200        # spots whose support is traced with a ray straight down
SLOT_SAMPLES = (400, 60000)    # points of one body from which narrow slots are looked for


def mesh_triangles(mesh):
    """The triangle array of a plain array or of a native body mesh {triangles, normals, faces}."""
    return mesh['triangles'] if isinstance(mesh, dict) else mesh


def as_triangles(triangles):
    result = np.asarray(triangles, dtype=float).reshape(-1, 3, 3)
    if result.shape[0] == 0:
        raise ProgramError('MESH_EMPTY', 'The body has no tessellation triangles')
    return result


class MeshSilhouette:
    """Exact projected outline of tessellated bodies; the silhouette source of compare_reference."""

    method = ('native tessellation of the saved bodies against the filled image foreground; x is measured '
              'from the alignment axis, positive to the right of the image; through holes are filled '
              'like the reference')
    kind = 'native'

    def __init__(self, triangles):
        self.triangles = as_triangles(triangles)

    def bounds(self, view):
        flat = project(self.triangles.reshape(-1, 3), view)
        # Keep derived comparisons and counters JSON-native for the MCP writer.
        return tuple(float(value) for value in (*flat.min(axis=0), *flat.max(axis=0)))

    def mask(self, view, frame, size):
        from PIL import Image, ImageDraw
        from scipy.ndimage import binary_fill_holes
        image = Image.new('L', (int(size[0]), int(size[1])), 0)
        draw = ImageDraw.Draw(image)
        flat = project(self.triangles.reshape(-1, 3), view)
        pixels = np.asarray(to_pixels(flat, frame)).reshape(-1, 3, 2)
        for triangle in pixels:
            draw.polygon([tuple(p) for p in triangle], fill=255, outline=255)
        return binary_fill_holes(np.asarray(image) > 0)


def _normals(triangles):
    """Unnormalised outward normals; the length is twice the triangle area."""
    return np.cross(triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0])


def volume_and_centroid(triangles):
    """Volume (mm3) and centre of mass (mm) of a closed, outward-wound mesh of uniform density."""
    triangles = as_triangles(triangles)
    a, b, c = triangles[:, 0], triangles[:, 1], triangles[:, 2]
    signed = np.einsum('ij,ij->i', a, np.cross(b, c)) / 6
    volume = float(signed.sum())
    if abs(volume) < 1e-9:
        raise ProgramError('MESH_NOT_CLOSED', 'The tessellation encloses no volume')
    centroid = ((a + b + c) / 4 * signed[:, None]).sum(axis=0) / volume
    return volume, centroid


def support(bodies, up='Y', tolerance=CONTACT_TOLERANCE_MM, contact_tolerance_mm=0.):
    """Does the assembled model stand on its lowest flat faces?

    bodies: {name: triangles}. The plate is the plane through the lowest point,
    normal to `up`. The model is stable when the centre of mass projects inside
    the convex hull of the faces resting on the plate. contact_tolerance_mm > 0 also
    counts every vertex that close to the plate: a body that touches it with an edge or
    a vertex, or one a printed clearance keeps a little above it, joins the support.
    """
    from shapely.geometry import MultiPoint, Point
    if up not in AXES:
        raise ProgramError('INVALID_ARGUMENT', 'up is X, Y or Z')
    if (isinstance(contact_tolerance_mm, bool) or not isinstance(contact_tolerance_mm, (int, float)) or
            not 0 <= contact_tolerance_mm <= 10):
        raise ProgramError('INVALID_ARGUMENT', 'contact_tolerance_mm must be a number in [0, 10]')
    axis = AXES.index(up)
    plane = [i for i in range(3) if i != axis]
    meshes = {name: as_triangles(mesh_triangles(t)) for name, t in bodies.items()}
    ground = min(float(t[:, :, axis].min()) for t in meshes.values())
    total, moment, contact_points, contact_area, resting = 0., np.zeros(3), [], 0., []
    near, by_edge = [], []
    for name, triangles in meshes.items():
        volume, centroid = volume_and_centroid(triangles)
        total += volume
        moment += centroid * volume
        on_plate = np.all(triangles[:, :, axis] <= ground + tolerance, axis=1)
        flat = False
        if on_plate.any():
            area = float(np.linalg.norm(_normals(triangles[on_plate]), axis=1).sum() / 2)
            if area > 0:
                flat = True
                resting.append(name)
                contact_area += area
                contact_points.append(triangles[on_plate].reshape(-1, 3)[:, plane])
        lowest = float(triangles[:, :, axis].min()) - ground
        if contact_tolerance_mm > 0 and lowest <= contact_tolerance_mm:
            # Edge and vertex contact within the tolerance: the vertices span the footprint.
            vertices = triangles.reshape(-1, 3)
            close = vertices[vertices[:, axis] <= ground + contact_tolerance_mm]
            contact_points.append(close[:, plane])
            if not flat:
                resting.append(name)
                by_edge.append({'body': name, 'gap_mm': round(lowest, 3)})
        elif not flat and lowest <= NEAR_RESTING_MM:
            near.append({'body': name, 'gap_mm': round(lowest, 3)})
    center = moment / total
    result = {'up': up, 'plate_mm': round(ground, 3), 'center_of_mass_mm': [round(float(v), 2) for v in center],
              'center_height_mm': round(float(center[axis] - ground), 2),
              'contact_area_mm2': round(contact_area, 2), 'resting_bodies': resting,
              'contact_tolerance_mm': contact_tolerance_mm}
    if by_edge:
        result['resting_within_tolerance'] = by_edge
    if near:
        # Not counted as support; a print clearance or a tilted face keeps them this far above the plate.
        result['near_resting_bodies'] = near
    hull = MultiPoint(np.vstack(contact_points)).convex_hull if contact_points else None
    if hull is None or hull.geom_type != 'Polygon' or hull.area <= 0:
        return {**result, 'stable': False, 'reason': 'NO_FLAT_SUPPORT',
                'note': 'no flat face rests on the plate normal to ' + up}
    low_a, low_b, high_a, high_b = hull.bounds
    point = Point(float(center[plane[0]]), float(center[plane[1]]))
    margin = hull.exterior.distance(point) * (1 if hull.contains(point) else -1)
    height = max(float(center[axis] - ground), 1e-9)
    result.update(
        footprint_mm={AXES[plane[0]]: [round(low_a, 2), round(high_a, 2)],
                      AXES[plane[1]]: [round(low_b, 2), round(high_b, 2)]},
        footprint_area_mm2=round(float(hull.area), 2), margin_mm=round(float(margin), 2),
        # Tilt of the plate at which the centre of mass passes over the nearest footprint edge.
        tip_angle_deg=round(math.degrees(math.atan2(margin, height)), 1) if margin > 0 else 0.,
        stable=bool(margin > 0))
    if margin <= 0:
        result['reason'] = 'CENTER_OF_MASS_OUTSIDE_FOOTPRINT'
        if near:
            result['hint'] = ('near_resting_bodies stand just above the plate; contact_tolerance_mm of their gap '
                              'counts them when the assembled model settles onto them')
    return result


def _ray_hits(origins, directions, triangles):
    """Nearest hit of each ray (unit directions) with a triangle soup: (distance, triangle); inf when none."""
    if len(origins) <= FEW_RAYS or len(origins) * len(triangles) <= FEW_PAIRS:
        return _every_facet(origins, directions, triangles)
    # 4000 rays at each of the 510 962 facets of a hose took minutes and 22 GB (29.12.2026).
    from .print_measures import Rays
    rays, points = Rays(triangles), triangles.reshape(-1, 3)
    whole = 1. + float(np.linalg.norm(np.maximum(points.max(axis=0), origins.max(axis=0)) -
                                      np.minimum(points.min(axis=0), origins.min(axis=0))))
    best, which = rays.first(origins, directions, whole / 16.)
    left = np.flatnonzero(which < 0)
    if len(left):
        best[left], which[left] = rays.first(origins[left], directions[left], whole)
    return best, np.where(which < 0, 0, rays.kept[which])


def _every_facet(origins, directions, triangles):
    """_ray_hits with every facet tried (Moller-Trumbore)."""
    a = triangles[:, 0]
    e1, e2 = triangles[:, 1] - a, triangles[:, 2] - a
    best = np.full(len(origins), np.inf)
    which = np.zeros(len(origins), dtype=int)
    chunk = min(RAY_CHUNK, max(1, MOST_PAIRS // max(1, len(triangles))))
    for start in range(0, len(origins), chunk):
        o, d = origins[start:start + chunk, None, :], directions[start:start + chunk, None, :]
        p = np.cross(d, e2[None])
        det = np.einsum('rtk,tk->rt', p, e1)
        ok = np.abs(det) > 1e-12
        inv = np.where(ok, 1 / np.where(ok, det, 1), 0)
        s = o - a[None]
        u = np.einsum('rtk,rtk->rt', s, p) * inv
        q = np.cross(s, e1[None])
        v = np.einsum('rtk,rtk->rt', np.broadcast_to(d, q.shape), q) * inv
        t = np.einsum('rtk,tk->rt', q, e2) * inv
        hit = ok & (u >= -1e-9) & (v >= -1e-9) & (u + v <= 1 + 1e-9) & (t > 1e-6)
        distance = np.where(hit, t, np.inf)
        nearest = distance.argmin(axis=1)
        which[start:start + chunk] = nearest
        best[start:start + chunk] = distance[np.arange(len(nearest)), nearest]
    return best, which


def _edge_distance(mesh, points):
    """Distance of each point to the nearest boundary edge of a B-rep face; inf without face data.

    A face boundary is a triangle edge used once within its face. A sample that close to an
    edge measures the wedge where two faces meet, not a wall between parallel faces.
    """
    faces = mesh.get('faces') if isinstance(mesh, dict) else None
    if faces is None:
        return np.full(len(points), np.inf)
    from scipy.spatial import cKDTree
    triangles = mesh['triangles']
    corners = triangles.reshape(-1, 3)
    keys = np.round(corners / 1e-5).astype(np.int64)
    _, vertex = np.unique(keys, axis=0, return_inverse=True)
    vertex = vertex.reshape(-1, 3)
    edges = np.concatenate([vertex[:, [0, 1]], vertex[:, [1, 2]], vertex[:, [2, 0]]])
    owners = np.concatenate([faces, faces, faces])
    ends = np.concatenate([triangles[:, [0, 1]], triangles[:, [1, 2]], triangles[:, [2, 0]]])
    ordered = np.sort(edges, axis=1)
    records = np.column_stack([owners, ordered])
    _, inverse, counts = np.unique(records, axis=0, return_inverse=True, return_counts=True)
    boundary = ends[counts[inverse.ravel()] == 1]
    if not len(boundary):
        return np.full(len(points), np.inf)
    # Points along every boundary edge, at most EDGE_SPACING_MM apart.
    length = np.linalg.norm(boundary[:, 1] - boundary[:, 0], axis=1)
    steps = np.maximum(1, np.ceil(length / EDGE_SPACING_MM).astype(int))
    total = int(steps.sum()) + len(steps)
    if total > MAX_EDGE_POINTS:
        steps = np.maximum(1, (steps * (MAX_EDGE_POINTS / total)).astype(int))
    fractions = np.concatenate([np.linspace(0, 1, n + 1) for n in steps])
    owner = np.repeat(np.arange(len(boundary)), steps + 1)
    samples = boundary[owner, 0] + fractions[:, None] * (boundary[owner, 1] - boundary[owner, 0])
    distance, _ = cKDTree(samples).query(points)
    return distance


def _accept_rule(rule, spot):
    """Whether an accept rule covers a thin spot: inside its box and at least its min_mm thick."""
    if spot['thickness_mm'] < rule['min_mm']:
        return False
    box = rule.get('bbox')
    if box is None:
        return True
    return all(box[0][i] - 1e-9 <= spot['at_mm'][i] <= box[1][i] + 1e-9 for i in range(3))


def wall_thickness(mesh, min_wall_mm=DEFAULT_MIN_WALL_MM, max_samples=MAX_WALL_SAMPLES, accept=None):
    """Material thickness behind the surface, sampled at triangle centres.

    mesh is a triangle array or a native body mesh {triangles, normals, faces}. From each
    sample a ray goes straight into the material. Where the surface it leaves through faces
    back along the ray (within 35 degrees), the two faces bound a wall and the distance is
    its thickness. Where it stands across the ray the faces meet at an edge: thin there by
    geometry, reported separately and never a failure. With native normals both directions
    are the true surface normals at the sample and at the hit point, and samples closer than
    EDGE_MARGIN_MM to a face boundary are skipped: a facet next to a sharp edge would
    otherwise turn a 49 degree wedge into a wall a few hundredths of a millimetre thick.
    accept: [{'bbox': [[x, y, z], [x, y, z]] or None, 'min_mm', 'label'}] thin places that are
    meant to be thin (decorative relief); listed in accepted_spots, they never fail.
    """
    rich = isinstance(mesh, dict)
    triangles = as_triangles(mesh_triangles(mesh))
    normals = _normals(triangles)
    doubled = np.linalg.norm(normals, axis=1)
    keep = doubled > 1e-9
    vertex = mesh['normals'][keep] if rich and mesh.get('normals') is not None else None
    faces = mesh['faces'][keep] if rich and mesh.get('faces') is not None else None
    triangles, normals, doubled = triangles[keep], normals[keep], doubled[keep]
    unit = normals / doubled[:, None]
    count = len(triangles)
    step = max(1, math.ceil(count / max_samples))
    picked = np.arange(0, count, step)
    centers = triangles[picked].mean(axis=1)
    surface = unit[picked]
    if vertex is not None:
        # The surface normal at the sample, from the B-rep normals of its corners.
        smooth = vertex[picked].sum(axis=1)
        length = np.linalg.norm(smooth, axis=1)
        good = length > 1e-9
        surface = np.where(good[:, None], smooth / np.where(good, length, 1)[:, None], surface)
    inward = -surface
    depth, hit = _ray_hits(centers + inward * 1e-4, inward, triangles)
    finite = np.isfinite(depth)
    if not finite.any():
        raise ProgramError('MESH_NOT_CLOSED', 'No wall could be measured: the tessellation is not closed')
    total_area = float(doubled.sum() / 2)
    areas = doubled[picked] / 2 * (doubled.sum() / doubled[picked].sum())    # Scaled to the whole surface.
    far = unit[hit]
    if vertex is not None:
        # The surface normal at the hit point: barycentric blend of the B-rep normals of its triangle.
        origin = centers + inward * 1e-4
        corner = triangles[hit]
        point = origin + inward * np.where(finite, depth, 0)[:, None]
        v0, v1 = corner[:, 1] - corner[:, 0], corner[:, 2] - corner[:, 0]
        v2 = point - corner[:, 0]
        d00, d01, d11 = (np.einsum('ij,ij->i', v0, v0), np.einsum('ij,ij->i', v0, v1),
                         np.einsum('ij,ij->i', v1, v1))
        d20, d21 = np.einsum('ij,ij->i', v2, v0), np.einsum('ij,ij->i', v2, v1)
        denominator = np.where(np.abs(d00 * d11 - d01 * d01) > 1e-18, d00 * d11 - d01 * d01, 1)
        b1 = (d11 * d20 - d01 * d21) / denominator
        b2 = (d00 * d21 - d01 * d20) / denominator
        weights = np.clip(np.column_stack([1 - b1 - b2, b1, b2]), 0, 1)
        blended = np.einsum('ij,ijk->ik', weights, vertex[hit])
        length = np.linalg.norm(blended, axis=1)
        good = length > 1e-9
        far = np.where(good[:, None], blended / np.where(good, length, 1)[:, None], far)
    facing = np.einsum('ij,ij->i', far, inward)
    near_edge = (_edge_distance({'triangles': triangles, 'faces': faces}, centers) < EDGE_MARGIN_MM
                 if faces is not None else np.zeros(len(picked), bool))
    wall = finite & (facing >= OPPOSING_COS) & ~near_edge
    thin = wall & (depth < min_wall_mm)
    edge = finite & (depth < min_wall_mm) & ~thin
    thin_area = float(areas[thin].sum())
    result = {'min_thickness_mm': None, 'at_mm': None, 'thin_area_mm2': round(thin_area, 2),
              'thin_area_percent': round(100 * thin_area / total_area, 2), 'samples': int(len(picked))}
    if faces is not None:
        result['edge_margin_mm'] = EDGE_MARGIN_MM
    if wall.any():
        thinnest = int(np.argmin(np.where(wall, depth, np.inf)))
        result.update(min_thickness_mm=round(float(depth[thinnest]), 3),
                      at_mm=[round(float(v), 2) for v in centers[thinnest]])
    # The thin places one by one: a single location cannot be acted on when there are several.
    spots, left = [], np.flatnonzero(thin)
    while len(left) and len(spots) < 64:
        seed = left[np.argmin(depth[left])]
        near = np.linalg.norm(centers[left] - centers[seed], axis=1) <= 3 * min_wall_mm
        spots.append({'at_mm': [round(float(v), 2) for v in centers[seed]],
                      'thickness_mm': round(float(depth[seed]), 3),
                      'area_mm2': round(float(areas[left[near]].sum()), 2),
                      'facing_cos': round(float(facing[seed]), 3)})
        left = left[~near]
    accepted = []
    if accept:
        kept = []
        for spot in spots:
            rule = next((rule for rule in accept if _accept_rule(rule, spot)), None)
            if rule is None:
                kept.append(spot)
            else:
                accepted.append({**spot, 'accepted_by': rule.get('label') or 'accept', 'min_mm': rule['min_mm']})
        spots = kept
    if spots:
        result['thin_spots'] = spots[:MAX_THIN_SPOTS]
        if len(spots) > MAX_THIN_SPOTS:
            result['thin_spot_count'] = len(spots)
    if accepted:
        result['accepted_spots'] = accepted[:MAX_ACCEPTED_SPOTS]
        result['accepted_area_mm2'] = round(sum(spot['area_mm2'] for spot in accepted), 2)
        if len(accepted) > MAX_ACCEPTED_SPOTS:
            result['accepted_spot_count'] = len(accepted)
    if edge.any():
        result['sharp_edge_area_mm2'] = round(float(areas[edge].sum()), 2)
        thinnest = int(np.argmin(np.where(edge, depth, np.inf)))
        # Where the material is thinnest only because two faces meet at an edge.
        result['sharpest_edge'] = {'at_mm': [round(float(v), 2) for v in centers[thinnest]],
                                   'thickness_mm': round(float(depth[thinnest]), 3),
                                   'facing_cos': round(float(facing[thinnest]), 3),
                                   'near_face_edge': bool(near_edge[thinnest])}
    # A place fails as a patch two walls wide, or as a smaller one under half the wall: the feathered
    # rim of a hole in a sloping face stays a remark (null), a sliver does not.
    failed = any(spot['area_mm2'] >= 4 * min_wall_mm**2 or
                 (spot['thickness_mm'] < min_wall_mm / 2 and spot['area_mm2'] >= min_wall_mm**2) for spot in spots)
    result['passed'] = False if failed else (None if spots else True)
    return result


def _components(triangles):
    """Connected groups (lists of indices) of triangles that share a corner (within 1e-5 mm)."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    count = len(triangles)
    if count == 0:
        return []
    keys = np.round(triangles.reshape(-1, 3) / 1e-5).astype(np.int64)
    _, vertex = np.unique(keys, axis=0, return_inverse=True)
    vertex = vertex.reshape(-1)
    owner = np.repeat(np.arange(count), 3)
    vertices = int(vertex.max()) + 1
    # Bipartite graph triangle - corner; triangles that share a corner end in one component.
    rows = np.concatenate([owner, count + vertex])
    cols = np.concatenate([count + vertex, owner])
    graph = coo_matrix((np.ones(len(rows)), (rows, cols)), shape=(count + vertices, count + vertices))
    _, labels = connected_components(graph, directed=False)
    groups = {}
    for index in range(count):
        groups.setdefault(int(labels[index]), []).append(index)
    return list(groups.values())


RESTING_SPLIT = 3              # a facet is tested for resting on another body at the centroids of its 3 x 3 split
RESTING_LIFT_MM = 1e-3         # the test rays start this far above the facet, so a coincident face below is hit


def _split_weights(k):
    """Barycentric weights (k*k, 3) of the centroids of the k*k equal sub-triangles of a triangle."""
    rows = []
    for i in range(k):
        for j in range(k - i):
            rows.append(((3 * i + 1) / (3 * k), (3 * j + 1) / (3 * k)))
            if i + j <= k - 2:
                rows.append(((3 * i + 2) / (3 * k), (3 * j + 2) / (3 * k)))
    uv = np.asarray(rows, float)
    return np.column_stack([1 - uv[:, 0] - uv[:, 1], uv[:, 0], uv[:, 1]])


def resting_share(triangles, axis, others, tolerance_mm):
    """(share 0..1 of each facet that rests on the other bodies, a point of each facet that does not rest): the
    centroids of a 3 x 3 split of the facet find an up-facing face of another body at most tolerance_mm straight
    below (the review of 6.46.0rc23: a body standing on another body, or an insert on the floor of its pocket, was
    said to need support). others: (m, 3, 3) triangles of the other bodies."""
    weights = _split_weights(RESTING_SPLIT)
    samples = np.einsum('sk,tkd->tsd', weights, triangles)
    share = np.zeros(len(triangles))
    free = triangles.mean(axis=1)
    if others is None or len(others) == 0 or len(triangles) == 0:
        return share, free
    up = np.zeros(3)
    up[axis] = 1.
    facing_up = _normals(others)[:, axis] > 1e-12
    low = float(triangles[:, :, axis].min()) - tolerance_mm - RESTING_LIFT_MM
    high = float(triangles[:, :, axis].max()) + RESTING_LIFT_MM
    candidates = others[facing_up & (others[:, :, axis].max(axis=1) >= low) &
                        (others[:, :, axis].min(axis=1) <= high)]
    if not len(candidates):
        return share, free
    plane = [k for k in range(3) if k != axis]
    lo, hi = candidates[:, :, plane].min(axis=1), candidates[:, :, plane].max(axis=1)
    origins = samples.reshape(-1, 3) + up * RESTING_LIFT_MM
    directions = np.broadcast_to(-up, origins.shape).copy()
    distance = np.full(len(origins), np.inf)
    order = np.argsort(origins[:, plane[0]], kind='stable')
    for start in range(0, len(order), RAY_CHUNK):
        chunk = order[start:start + RAY_CHUNK]
        flat = origins[chunk][:, plane]
        near = np.all(hi >= flat.min(axis=0) - 1e-6, axis=1) & np.all(lo <= flat.max(axis=0) + 1e-6, axis=1)
        if near.any():
            distance[chunk], _ = _ray_hits(origins[chunk], directions[chunk], candidates[near])
    resting = (distance <= RESTING_LIFT_MM + tolerance_mm).reshape(len(triangles), -1)
    share = resting.mean(axis=1)
    for index in np.flatnonzero(resting.any(axis=1) & ~resting.all(axis=1)):
        free[index] = samples[index][int(np.argmin(resting[index]))]
    return share, free


BRIDGE_MAX_MM = 10.          # a horizontal span held on two opposite sides is bridged, not supported (H-13)
BRIDGE_FLAT_DEG = 5.


def _span(points):
    """(short side, unit direction of the short side) of the smallest rectangle around 2D points."""
    from .print_project.geometry import hull2d
    hull = hull2d(points)
    if len(hull) < 3:
        return 0., np.array([1., 0.])
    best = None
    for i in range(len(hull)):
        edge = hull[(i + 1) % len(hull)] - hull[i]
        length = float(np.linalg.norm(edge))
        if length < 1e-9:
            continue
        along = edge / length
        across = np.array([-along[1], along[0]])
        extent_a = float(np.ptp(hull @ along))
        extent_b = float(np.ptp(hull @ across))
        area = extent_a * extent_b
        if best is None or area < best[0] - 1e-9:
            best = (area, min(extent_a, extent_b), across if extent_b <= extent_a else along)
    return best[1], best[2]


def _bridge(triangles, group, axis, bridge_max_mm, inside):
    """{span_mm, at_mm} when the down-facing spot is flat and held on both sides of its short span by the body
    (the ceiling of a slot or of a counterbore is bridged), else None."""
    plane = [k for k in range(3) if k != axis]
    points = triangles[group].reshape(-1, 3)
    width, direction = _span(points[:, plane])
    if not 0 < width <= bridge_max_mm:
        return None
    centre = points.mean(axis=0)
    level = float(points[:, axis].min()) - .5
    probes = []
    for sign in (-1., 1.):
        probe = centre.copy()
        probe[plane] = centre[plane] + sign * direction * (width / 2. + .6)
        probe[axis] = level
        probes.append(probe)
    held = inside(np.array(probes))
    if not bool(np.all(held)):
        return None
    return {'span_mm': round(width, 2), 'at_mm': [round(float(v), 2) for v in centre]}


def overhangs(mesh, up='Y', ground=None, overhang_deg=OVERHANG_DEG, plate_tolerance_mm=CONTACT_TOLERANCE_MM,
              max_spots=MAX_OVERHANG_SPOTS, others=None, bridge_max_mm=BRIDGE_MAX_MM):
    """Down-facing surface of one body that needs support when it is printed with up pointing up.

    A facet needs support when its outward normal faces down by more than the steepest printable overhang: the
    surface leans more than overhang_deg from the vertical (sin of that angle below the downward share of the
    normal; a face at that very angle does not). Facets on the plate (every corner within plate_tolerance_mm of ground)
    rest on it. Connected facets make one spot: its area, the place of its largest facet, its height above the plate,
    how far it leans from the vertical, and where its support stands: a ray straight down from the spot hits the body
    itself ('part': support trapped under the part, an undercut) or nothing ('plate').

    others (printability passes them, 6.46.0rc37): {'triangles': (m, 3, 3), 'owner': (m,) indices into 'names'} of the
    other bodies of the model. The part of a facet that rests on one of them (an up-facing face within
    plate_tolerance_mm straight below) needs no support (resting_on_bodies_mm2), and a support ray that meets another
    body puts the support on the part too (support_body names it).
    """
    if up not in AXES:
        raise ProgramError('INVALID_ARGUMENT', 'up is X, Y or Z')
    if isinstance(overhang_deg, bool) or not isinstance(overhang_deg, (int, float)) or not 0 < overhang_deg < 90:
        raise ProgramError('INVALID_ARGUMENT', 'overhang_deg is the steepest overhang from the vertical, in (0, 90)')
    axis = AXES.index(up)
    triangles = as_triangles(mesh_triangles(mesh))
    normals = _normals(triangles)
    doubled = np.linalg.norm(normals, axis=1)
    keep = doubled > 1e-12
    triangles, normals, doubled = triangles[keep], normals[keep], doubled[keep]
    unit = normals / doubled[:, None]
    areas = doubled / 2
    total = float(areas.sum())
    ground = float(triangles[:, :, axis].min()) if ground is None else float(ground)
    down = -unit[:, axis]
    on_plate = np.all(triangles[:, :, axis] <= ground + plate_tolerance_mm, axis=1)
    needs = (down > math.sin(math.radians(min(90., overhang_deg + LEAN_TOLERANCE_DEG)))) & ~on_plate
    centers = triangles.mean(axis=1)
    other_triangles = None if others is None else np.asarray(others['triangles'], float).reshape(-1, 3, 3)
    resting = np.zeros(len(triangles))
    if other_triangles is not None and len(other_triangles) and needs.any():
        share, free = resting_share(triangles[needs], axis, other_triangles, plate_tolerance_mm)
        resting[needs] = share
        centers[needs] = free
    hanging = areas * (1. - resting)
    rested = float((areas * resting)[needs].sum())
    needs = needs & (resting < 1. - 1e-9)
    area = float(hanging[needs].sum())
    result = {'needs_support': bool(needs.any()), 'overhang_area_mm2': round(area, 2),
              'overhang_percent': round(100 * area / total, 2) if total > 0 else 0.}
    if rested > 0:
        result['resting_on_bodies_mm2'] = round(rested, 2)
    if not needs.any():
        return result
    chosen = np.flatnonzero(needs)
    groups = sorted((chosen[group] for group in _components(triangles[chosen])),
                    key=lambda group: -float(hanging[group].sum()))
    if bridge_max_mm:
        # H-13: a flat ceiling held on both sides of a short span is printed as a bridge, not on support.
        flat = math.cos(math.radians(BRIDGE_FLAT_DEG))
        solid = None
        bridges, kept = [], []
        for group in groups:
            found = None
            if float(down[group].min()) >= flat:
                if solid is None:
                    import trimesh
                    solid = trimesh.Trimesh(*_indexed(triangles), process=True)
                found = _bridge(triangles, group, axis, bridge_max_mm,
                                lambda points: solid.contains(points) if solid.is_watertight else
                                np.zeros(len(points), bool))
            if found:
                bridges.append({**found, 'area_mm2': round(float(hanging[group].sum()), 2)})
                needs[group] = False
            else:
                kept.append(group)
        if bridges:
            groups = kept
            area = float(hanging[needs].sum())
            result.update(needs_support=bool(needs.any()), overhang_area_mm2=round(area, 2),
                          overhang_percent=round(100 * area / total, 2) if total > 0 else 0.,
                          bridges=bridges[:max_spots], bridge_max_mm=float(bridge_max_mm))
            if not groups:
                return result
    downward = np.zeros(3)
    downward[axis] = -1.
    # The support rays meet the body itself or (6.46.0rc37) another body of the model: both are the part.
    targets = triangles if other_triangles is None or not len(other_triangles) else \
        np.concatenate([triangles, other_triangles])
    spots, trapped, traced = [], 0., groups[:MAX_OVERHANG_RAYS]
    points = centers[[group[int(np.argmax(hanging[group]))] for group in traced]]
    distance, which = _ray_hits(points + downward * 1e-4, np.tile(downward, (len(points), 1)), targets)
    for rank, group in enumerate(traced):
        point, hit = points[rank], bool(np.isfinite(distance[rank]))
        if hit:
            trapped += float(hanging[group].sum())
        if rank >= max_spots:
            continue
        heights = triangles[group][:, :, axis]
        spot = {'at_mm': [round(float(v), 2) for v in point],
                'area_mm2': round(float(hanging[group].sum()), 2),
                'height_mm': [round(float(heights.min() - ground), 2), round(float(heights.max() - ground), 2)],
                'from_vertical_deg': round(math.degrees(math.asin(min(1., float(down[group].max())))), 1),
                'support_on': 'part' if hit else 'plate',
                'support_height_mm': round(float(distance[rank]) if hit else float(point[axis] - ground), 2)}
        if hit and int(which[rank]) >= len(triangles):
            owner = int(np.asarray(others['owner'])[int(which[rank]) - len(triangles)])
            spot['support_body'] = others['names'][owner]
        spots.append(spot)
    result['spots'] = spots
    if len(groups) > max_spots:
        result['spot_count'] = len(groups)
    if trapped > 0:
        # Support that stands on the part itself: an undercut, hard to remove (rays from the first groups only).
        result['undercut_area_mm2'] = round(trapped, 2)
    return result


def _indexed(triangles):
    flat = np.asarray(triangles, float).reshape(-1, 3)
    vertices, inverse = np.unique(np.round(flat, 6), axis=0, return_inverse=True)
    return vertices, inverse.reshape(-1, 3)


UP_DIRECTIONS = {'X': (1., 0., 0.), 'Y': (0., 1., 0.), 'Z': (0., 0., 1.), '-X': (-1., 0., 0.), '-Y': (0., -1., 0.),
                 '-Z': (0., 0., -1.)}


def up_vector(up):
    """Unit direction of up: X, Y, Z, -X, -Y, -Z or [x, y, z]."""
    if isinstance(up, str) and up.strip().upper() in UP_DIRECTIONS:
        return np.array(UP_DIRECTIONS[up.strip().upper()])
    try:
        vector = np.array([float(v) for v in up], float)
        assert vector.shape == (3,) and np.all(np.isfinite(vector)) and np.linalg.norm(vector) > 1e-9
    except Exception:
        raise ProgramError('INVALID_ARGUMENT', 'up is X, Y, Z, -X, -Y, -Z, a direction [x, y, z] or {body: up}') \
            from None
    return vector / np.linalg.norm(vector)


def _rotation_to_y(vector):
    """3 x 3 rotation taking the unit vector onto +Y."""
    a, b = np.asarray(vector, float), np.array([0., 1., 0.])
    v, c = np.cross(a, b), float(np.dot(a, b))
    if c < -1 + 1e-9:
        return np.diag([1., -1., -1.])
    k = np.array([[0, -v[2], v[1]], [v[2], 0, -v[0]], [-v[1], v[0], 0]])
    return np.eye(3) + k + k @ k / (1 + c)


def _turn_mesh(mesh, rotation):
    if isinstance(mesh, dict):
        return {**mesh, 'triangles': as_triangles(mesh['triangles']) @ rotation.T,
                **({'normals': np.asarray(mesh['normals'], float) @ rotation.T} if mesh.get('normals') is not None
                   else {})}
    return as_triangles(mesh_triangles(mesh)) @ rotation.T


def _turn_box(box, rotation):
    low, high = (np.asarray(corner, float) for corner in box)
    corners = np.array([[x, y, z] for x in (low[0], high[0]) for y in (low[1], high[1]) for z in (low[2], high[2])])
    turned = corners @ rotation.T
    return [turned.min(axis=0).tolist(), turned.max(axis=0).tolist()]


def _turn_back(value, rotation):
    """The coordinates of an answer computed on the turned model, in model mm again."""
    back = rotation.T
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if key in ('at_mm', 'center_of_mass_mm') and isinstance(item, list) and len(item) == 3:
                out[key] = [round(float(v), 2) for v in back @ np.asarray(item, float)]
            elif key == 'footprint_mm':
                out['footprint_print_mm'] = item
            else:
                out[key] = _turn_back(item, rotation)
        return out
    if isinstance(value, list):
        return [_turn_back(item, rotation) for item in value]
    return value


def accept_rules(accept, body, components=None):
    """The accept rules of one body: {body}, {bbox} or {component} (resolved to its box) with min_mm."""
    rules = []
    for index, item in enumerate(accept or []):
        label = item.get('label') or item.get('body') or item.get('component') or f'accept[{index}]'
        if 'body' in item:
            if item['body'] == body:
                rules.append({'bbox': None, 'min_mm': item['min_mm'], 'label': label})
        elif 'component' in item:
            box = (components or {}).get(item['component'])
            if box is not None and (box.get('bodies') is None or body in box['bodies']):
                rules.append({'bbox': box['bbox'], 'min_mm': item['min_mm'], 'label': label})
        else:
            rules.append({'bbox': item['bbox'], 'min_mm': item['min_mm'], 'label': label})
    return rules


def printability(bodies, min_wall_mm=DEFAULT_MIN_WALL_MM, up='Y', contact_tolerance_mm=0., accept=None,
                 components=None, overhang_deg=OVERHANG_DEG, bridge_max_mm=BRIDGE_MAX_MM, up_others='Y',
                 min_slot_mm=None, places=None):
    """Support of the assembled model, wall thickness and overhangs of every body.

    accept: [{body | component | bbox, min_mm}] thin places meant to be thin; components maps
    a component name to {'bbox', 'bodies'} for component rules. overhang_deg: the steepest overhang from the
    vertical printed without support.
    up is X, Y, Z, -X, -Y, -Z or a direction (the model is turned so that
    up points up and the coordinates are given back in model mm), or {body: up} (each body printed on its own, its
    support in support_by_body; a body the map does not list prints with up_others); a flat ceiling held on both
    sides of a span up to bridge_max_mm is a bridge (bridges), not an overhang that needs support.
    narrow_slots lists the slots of less than min_slot_mm (0: not looked for), which
    a slicer closes; places maps components to boxes ({'bbox', 'bodies'}) to name the one a slot belongs to.
    """
    from .print_measures import MIN_SLOT_MM, Rays, narrow_slots
    limit = MIN_SLOT_MM if min_slot_mm is None else min_slot_mm
    if isinstance(limit, bool) or not isinstance(limit, (int, float)) or not 0 <= limit <= 10:
        raise ProgramError('INVALID_ARGUMENT', 'min_slot_mm is 0 (slots are not looked for) to 10')
    result = _printability(bodies, min_wall_mm, up, contact_tolerance_mm, accept, components, overhang_deg, bridge_max_mm,
                           up_others)
    if not limit:
        return result
    found = []
    for name, mesh in bodies.items():
        try:
            slots = narrow_slots(Rays(mesh), limit, body=name, components=places or components, limits=SLOT_SAMPLES)
        except ProgramError:
            continue
        if slots['spots']:
            found.append(slots)
    return {**result, 'min_slot_mm': limit, 'narrow_slots': found}


def _printability(bodies, min_wall_mm=DEFAULT_MIN_WALL_MM, up='Y', contact_tolerance_mm=0., accept=None,
                  components=None, overhang_deg=OVERHANG_DEG, bridge_max_mm=BRIDGE_MAX_MM, up_others='Y'):
    """printability without the narrow slots."""
    if isinstance(up, dict):
        unknown = sorted(set(up) - set(bodies))
        if unknown:
            raise ProgramError('UNKNOWN_BODY', 'up names no body: ' + ', '.join(unknown), bodies=unknown)
        merged = {'walls': [], 'overhangs': [], 'support_by_body': {}}
        for name, mesh in bodies.items():
            single = _printability({name: mesh}, min_wall_mm, up.get(name, up_others), contact_tolerance_mm, accept,
                                  components, overhang_deg, bridge_max_mm)
            merged['walls'] += single['walls']
            merged['overhangs'] += single['overhangs']
            merged['support_by_body'][name] = {**single['support'], 'up': up.get(name, up_others)}
            rest = single
        verdicts = [wall['passed'] for wall in merged['walls']]
        return {**{key: value for key, value in rest.items() if key not in ('walls', 'overhangs', 'support')},
                **merged, 'up': dict(up), **({'up_others': up_others} if set(bodies) - set(up) else {}),
                'walls_passed': False if False in verdicts else (None if None in verdicts else True)}
    if not (isinstance(up, str) and up in AXES):
        rotation = _rotation_to_y(up_vector(up))
        turned = {name: _turn_mesh(mesh, rotation) for name, mesh in bodies.items()}
        boxes = {name: {**box, 'bbox': _turn_box(box['bbox'], rotation)} for name, box in (components or {}).items()}
        rules = [({**rule, 'bbox': _turn_box(rule['bbox'], rotation)} if 'bbox' in rule else rule)
                 for rule in validate_accept(accept)]
        result = _printability(turned, min_wall_mm, 'Y', contact_tolerance_mm, rules, boxes, overhang_deg,
                              bridge_max_mm)
        result = _turn_back(result, rotation)
        result['support']['up'] = result['up'] = up if isinstance(up, str) else [float(v) for v in up]
        result['frame'] = 'model mm; the check turned the model so that up points up (footprint_print_mm: in that frame)'
        return result
    if isinstance(min_wall_mm, bool) or not isinstance(min_wall_mm, (int, float)) or not 0 < min_wall_mm <= 50:
        raise ProgramError('INVALID_ARGUMENT', 'min_wall_mm must be a number in (0, 50]')
    accept = validate_accept(accept)
    unknown = sorted({item['component'] for item in accept if 'component' in item} - set(components or {}))
    if unknown:
        raise ProgramError('UNKNOWN_COMPONENT', 'accept names components without a known extent: ' + ', '.join(unknown),
                           components=unknown)
    walls = []
    for name, mesh in bodies.items():
        try:
            walls.append({'body': name, **wall_thickness(mesh, min_wall_mm,
                                                         accept=accept_rules(accept, name, components))})
        except ProgramError as exc:
            walls.append({'body': name, 'passed': None, 'error': exc.code})
    verdicts = [wall['passed'] for wall in walls]
    # V5: the plate is the lowest point of the assembled model, as for the support.
    axis = AXES.index(up) if up in AXES else 1
    ground = min(float(as_triangles(mesh_triangles(mesh))[:, :, axis].min()) for mesh in bodies.values()) \
        if bodies else None
    hanging = []
    # 6.46.0rc37 (the review of 6.46.0rc23): the overhangs of a body see the other bodies of the model (a body on
    # another one rests on it), and contact_tolerance_mm reaches them as it reaches the support.
    names = list(bodies)
    arrays = []
    for name in names:
        try:
            arrays.append(as_triangles(mesh_triangles(bodies[name])))
        except ProgramError:
            arrays.append(np.zeros((0, 3, 3)))
    owner = np.concatenate([np.full(len(item), index, dtype=np.int32) for index, item in enumerate(arrays)]) \
        if arrays else np.zeros(0, dtype=np.int32)
    every = np.concatenate(arrays) if arrays else np.zeros((0, 3, 3))
    try:
        tolerance = max(CONTACT_TOLERANCE_MM, float(contact_tolerance_mm or 0.))
    except (TypeError, ValueError):
        tolerance = CONTACT_TOLERANCE_MM          # support() below refuses the argument
    for index, (name, mesh) in enumerate(bodies.items()):
        others = None
        if len(names) > 1:
            mask = owner != index
            others = {'triangles': every[mask], 'owner': owner[mask], 'names': names}
        try:
            hanging.append({'body': name, **overhangs(mesh, up, ground, overhang_deg, plate_tolerance_mm=tolerance,
                                                      others=others, bridge_max_mm=bridge_max_mm)})
        except ProgramError as exc:
            if exc.code == 'INVALID_ARGUMENT':
                raise
            hanging.append({'body': name, 'needs_support': None, 'error': exc.code})
    return {'support': support(bodies, up, contact_tolerance_mm=contact_tolerance_mm),
            'min_wall_mm': min_wall_mm, 'walls': walls,
            'walls_passed': False if False in verdicts else (None if None in verdicts else True),
            'overhang_deg': float(overhang_deg), 'overhangs': hanging,
            **({'accept': accept} if accept else {}),
            'method': ('tessellated native bodies, uniform density; support: centre of mass over the convex hull '
                       'of the faces on the plate (with contact_tolerance_mm also of every vertex that close to '
                       'it); wall: ray along the surface normal from each sampled triangle centre into the '
                       'material, counted where the far surface normal is within 35 degrees of parallel and the '
                       'sample is at least edge_margin_mm from a face edge; thin_spots lists the thin places, '
                       'accepted_spots those an accept rule allows, sharp_edge_area_mm2 the wedges at edges '
                       '(informational); a place fails as a patch two walls wide or as a smaller one under half '
                       'the wall, passed=null marks lesser thin places; overhangs: facets leaning more than '
                       'overhang_deg from the vertical and facing down, off the plate (within the contact tolerance) '
                       'and not resting on another body of the model, in connected spots; a ray straight down from a '
                       'spot that meets the body itself or another body puts its support on the part '
                       '(undercut_area_mm2, support_body), otherwise on the plate')}


def validate_accept(accept):
    """accept rules: a list of {body | component | bbox, min_mm[, label]}."""
    if accept is None:
        return []
    if not isinstance(accept, list) or len(accept) > 32:
        raise ProgramError('INVALID_ARGUMENT', 'accept is a list of up to 32 {body | component | bbox, min_mm}')
    rules = []
    for index, item in enumerate(accept):
        if not isinstance(item, dict) or set(item) - {'body', 'component', 'bbox', 'min_mm', 'label'}:
            raise ProgramError('INVALID_ARGUMENT', f'accept[{index}] is {{body | component | bbox, min_mm}}')
        scopes = [key for key in ('body', 'component', 'bbox') if key in item]
        if len(scopes) != 1:
            raise ProgramError('INVALID_ARGUMENT', f'accept[{index}] names exactly one of body, component, bbox')
        value = item.get('min_mm')
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 50:
            raise ProgramError('INVALID_ARGUMENT', f'accept[{index}].min_mm is the thinnest accepted wall in mm')
        if 'bbox' in item:
            box = item['bbox']
            if (not isinstance(box, list) or len(box) != 2 or any(not isinstance(p, list) or len(p) != 3 for p in box)
                    or any(isinstance(v, bool) or not isinstance(v, (int, float)) for p in box for v in p)
                    or any(box[0][i] > box[1][i] for i in range(3))):
                raise ProgramError('INVALID_ARGUMENT', f'accept[{index}].bbox is [[min x, y, z], [max x, y, z]]')
        elif not isinstance(item[scopes[0]], str) or not item[scopes[0]]:
            raise ProgramError('INVALID_ARGUMENT', f'accept[{index}].{scopes[0]} is a name')
        rules.append(dict(item))
    return rules
