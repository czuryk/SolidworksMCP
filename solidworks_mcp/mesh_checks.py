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
OPPOSING_COS = .819             # Faces within 35 degrees of parallel bound a wall; blunter ones meet at an edge.
MAX_THIN_SPOTS = 3
MAX_ACCEPTED_SPOTS = 8
EDGE_MARGIN_MM = .1             # Samples this close to a face edge measure a wedge, not a wall.
EDGE_SPACING_MM = .05           # Spacing of the face-boundary points the margin is measured to.
MAX_EDGE_POINTS = 2000000
NEAR_RESTING_MM = 2.            # Bodies this close above the plate are reported as near_resting_bodies.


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
    """Nearest hit of each ray with a triangle soup (Moller-Trumbore): (distance, triangle); inf when none."""
    a = triangles[:, 0]
    e1, e2 = triangles[:, 1] - a, triangles[:, 2] - a
    best = np.full(len(origins), np.inf)
    which = np.zeros(len(origins), dtype=int)
    for start in range(0, len(origins), RAY_CHUNK):
        o, d = origins[start:start + RAY_CHUNK, None, :], directions[start:start + RAY_CHUNK, None, :]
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
        which[start:start + RAY_CHUNK] = nearest
        best[start:start + RAY_CHUNK] = distance[np.arange(len(nearest)), nearest]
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
                 components=None):
    """Support of the assembled model and wall thickness of every body.

    accept: [{body | component | bbox, min_mm}] thin places meant to be thin; components maps
    a component name to {'bbox', 'bodies'} for component rules.
    """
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
    return {'support': support(bodies, up, contact_tolerance_mm=contact_tolerance_mm),
            'min_wall_mm': min_wall_mm, 'walls': walls,
            'walls_passed': False if False in verdicts else (None if None in verdicts else True),
            **({'accept': accept} if accept else {}),
            'method': ('tessellated native bodies, uniform density; support: centre of mass over the convex hull '
                       'of the faces on the plate (with contact_tolerance_mm also of every vertex that close to '
                       'it); wall: ray along the surface normal from each sampled triangle centre into the '
                       'material, counted where the far surface normal is within 35 degrees of parallel and the '
                       'sample is at least edge_margin_mm from a face edge; thin_spots lists the thin places, '
                       'accepted_spots those an accept rule allows, sharp_edge_area_mm2 the wedges at edges '
                       '(informational); a place fails as a patch two walls wide or as a smaller one under half '
                       'the wall, passed=null marks lesser thin places')}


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
