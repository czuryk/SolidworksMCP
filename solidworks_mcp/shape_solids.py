"""Exact draft solids of a shape program: primitives and Booleans on meshes, COM-free.

The convex pieces of the draft are upper bounds: a cut never shortens them. Here every
primitive becomes a closed mesh built from the same formulas as its native recipe and every
combine is evaluated with manifold3d, so extents and silhouettes of bodies with cuts are
those of the built part to within the sampling of curved faces. Each primitive keeps its own
mesh identity through transforms and Booleans; a triangle of any result names the component
it came from, which is how a thin skin left by a cut names its cutter and its body.

Components whose shape depends on native faces (surface_patch, anchored_extrude) have no
draft solid; they and everything built from them stay estimated.
"""

from __future__ import annotations

import math
import time

import numpy as np

from .shape_program import AXES, CROSS_AXES

try:
    from manifold3d import CrossSection, Manifold, OpType
except ImportError:      # pragma: no cover - optional dependency
    Manifold = None

SEGMENTS = 64            # Segments of a full circle; a multiple of 4 keeps the axis extremes as vertices.
ARC_STEPS = 16           # Segments of a quarter arc of a rounded rectangle.
SOLID_TIME_BUDGET = 60.  # Seconds for all draft solids of one program; later nodes fall back to estimates.
GAP_LIMIT_MM = .3        # A cut face nearer than this to a parallel face of its body leaves a skin.
PARALLEL_COS = math.cos(math.radians(5))
MAX_GAP_RAYS = 40000     # Rays per difference for the skin check.

# Columns: images of the local x, y, z axes; local z is the build axis of a revolve or extrusion.
AXIS_FRAMES = {
    'Z': np.eye(3),
    'Y': np.array([[1., 0, 0], [0, 0, 1], [0, -1, 0]]),
    'X': np.array([[0., 0, 1], [1, 0, 0], [0, 1, 0]]),
}
# Prism outline (a, b) and extrusion axes per build axis, as documented for prism/rounded_prism.
PRISM_FRAMES = {
    'Z': np.array([[1., 0, 0], [0, 1, 0], [0, 0, 1]]),
    'Y': np.array([[1., 0, 0], [0, 0, 1], [0, 1, 0]]),
    'X': np.array([[0., 0, 1], [0, 1, 0], [1, 0, 0]]),
}
MIRROR_NORMALS = {'Right': (1., 0, 0), 'Top': (0, 1., 0), 'Front': (0, 0, 1.)}
PANEL_SEGMENTS = 180     # Segments of a full turn for surface_panel sectors: 2 degrees each.
# Panel angle of the local x axis of AXIS_FRAMES: the local revolve angle is the panel angle minus it.
PANEL_ANGLE_OFFSET = {'Y': 90., 'X': 0., 'Z': 0.}


def available():
    return Manifold is not None


def _affine(matrix, offset=(0., 0., 0.)):
    """3x4 matrix of a linear map followed by a translation."""
    return np.column_stack([np.asarray(matrix, float), np.asarray(offset, float)])


def _ccw(polygon):
    """The polygon in counter-clockwise order, as manifold3d expects a filled outline."""
    points = np.asarray(polygon, float)
    area = np.sum(points[:, 0] * np.roll(points[:, 1], -1) - np.roll(points[:, 0], -1) * points[:, 1])
    return points if area >= 0 else points[::-1]


def _profile_solid(polygon, frame, offset, extrude=None):
    """Revolve a (radius, height) outline about local z, or extrude an outline along it."""
    section = CrossSection([_ccw(polygon)])
    if extrude is None:
        solid = section.revolve(SEGMENTS)
    else:
        solid = section.extrude(extrude).translate((0., 0., -extrude / 2))
    return solid.transform(_affine(frame, offset))


def _hull_chain(rings):
    """Union of the convex hulls of consecutive rings: a tube, a loft with ruled spans."""
    parts = [Manifold.hull_points(np.vstack(pair)) for pair in zip(rings, rings[1:])]
    parts = [part for part in parts if not part.is_empty()]
    if not parts:
        return None
    return Manifold.batch_boolean(parts, OpType.Add) if len(parts) > 1 else parts[0]


def _axis_offset(geometry, axis):
    """Model point of the local origin of a revolve: start along the axis, centre across it."""
    from .shape_draft import _axis_base
    start, ca, cb = _axis_base(geometry, axis)
    values = {axis: start, CROSS_AXES[axis][0]: ca, CROSS_AXES[axis][1]: cb}
    return [values[k] for k in AXES]


def _rounded_outline(width, height, radius):
    w, h = width / 2, height / 2
    r = min(radius, w, h)
    if r <= 1e-12:
        return [(w, h), (-w, h), (-w, -h), (w, -h)]
    outline = []
    for sx, sy, start in ((1, 1, 0), (-1, 1, 90), (-1, -1, 180), (1, -1, 270)):
        for degrees in np.linspace(start, start + 90, ARC_STEPS + 1):
            outline.append((sx * (w - r) + r * math.cos(math.radians(degrees)),
                            sy * (h - r) + r * math.sin(math.radians(degrees))))
    # Corners of a slot meet: drop the duplicated points where two arcs touch.
    unique = [outline[0]]
    for point in outline[1:]:
        if math.dist(point, unique[-1]) > 1e-9:
            unique.append(point)
    if math.dist(unique[0], unique[-1]) <= 1e-9:
        unique.pop()
    return unique


def primitive_solid(node):
    """Closed mesh of one primitive node, or None for a kind without a draft solid."""
    from .shape_draft import _hermite, _ring, _ellipse
    kind, g = node['kind'], node['geometry']
    if kind == 'revolve':
        axis = g.get('axis', 'Y')
        profile = [(max(r, 0.), h) for h, r in g['profile']]
        polygon = profile if g.get('closed') else [(0., profile[0][1])] + profile + [(0., profile[-1][1])]
        return _profile_solid(polygon, AXIS_FRAMES[axis], _axis_offset(g, axis))
    if kind == 'dome':
        signed = g.get('axis', 'Y')
        axis, sign = signed[-1], (-1. if signed.startswith('-') else 1.)
        radius, height = g['radius'], g['height']
        sphere = (radius * radius + height * height) / (2 * height)
        # The cap is the sphere above its base: from the base rim (z = 0) up to the apex (z = height).
        base = math.asin(max(-1., min(1., (sphere - height) / sphere)))
        arc = [(sphere * math.cos(a), height - sphere + sphere * math.sin(a))
               for a in np.linspace(base, math.pi / 2, SEGMENTS // 4 + 1)]
        polygon = [(0., 0.)] + [(max(r, 0.), z) for r, z in arc]
        frame = AXIS_FRAMES[axis] @ np.diag([1., 1., sign])
        return _profile_solid(polygon, frame, g['center'])
    if kind == 'ellipsoid':
        return Manifold.sphere(1., SEGMENTS).scale(tuple(g['radii'])).translate(tuple(g['center']))
    if kind == 'rounded_prism':
        axis = g.get('axis', 'Z')
        outline = _rounded_outline(g['width'], g['height'], g['corner_radius'])
        return _profile_solid(outline, PRISM_FRAMES[axis], g['center'], extrude=g['depth'])
    if kind == 'prism':
        axis = g.get('axis', 'Z')
        return _profile_solid(g['points'], PRISM_FRAMES[axis], g['center'], extrude=g['depth'])
    if kind == 'sectioned_solid':
        axis = g.get('axis', 'Y')
        from .shape_draft import _axis_base
        start, ca, cb = _axis_base(g, axis)
        from .shape_draft import _offset
        rings = [_ellipse(axis, start + s[0], ca + _offset(s, 3), cb + _offset(s, 4), s[1], s[2], SEGMENTS)
                 for s in g['sections']]
        return _hull_chain(rings)
    if kind in {'tube', 'variable_tube'}:
        radii = [g['radius']] if kind == 'tube' else list(g['radii'])
        path, directions = _hermite(g['points'])
        if len(radii) == 1:
            radius = [radii[0]] * len(path)
        else:
            stations = np.linspace(0, len(radii) - 1, len(path))
            radius = np.interp(stations, range(len(radii)), radii)
        rings = [_ring(p, d, r, SEGMENTS) for p, d, r in zip(path, directions, radius)]
        return _hull_chain(rings)
    if kind == 'loft':
        from .shape_draft import loft_rings
        return ruled_loft(loft_rings(g), [points for _, points in g['sections']])
    if kind == 'surface_panel':
        # The first sector is the panel or the outline of a frame; a second one is its opening.
        parts = [_panel_sector(g, sector) for sector in g['sectors']]
        solid = parts[0]
        for opening in parts[1:]:
            solid = solid - opening
        return solid
    return None


def ruled_loft(rings, outlines):
    """Closed mesh of polygon sections joined vertex to vertex: ruled sides and two flat caps.

    rings: (k, 3) model points per section; outlines: the (a, b) outline of each section, used to
    triangulate the end caps. None when the mesh is not a valid closed solid.
    """
    from manifold3d import Mesh, triangulate
    count, size = len(rings), len(rings[0])
    points = np.vstack(rings).astype(float)
    centers = [np.asarray(ring, float).mean(axis=0) for ring in rings]

    def normal(tri):
        a, b, c = points[list(tri)]
        return np.cross(b - a, c - a)
    sides = []
    for s in range(count - 1):
        for j in range(size):
            v0, v1 = s * size + j, s * size + (j + 1) % size
            sides += [(v0, v1, v1 + size), (v0, v1 + size, v0 + size)]
    # Sides face away from the axis line of their span.
    probe = sides[0]
    middle = points[list(probe)].mean(axis=0)
    if np.dot(normal(probe), middle - (centers[0] + centers[1]) / 2) < 0:
        sides = [tri[::-1] for tri in sides]
    triangles = list(sides)
    for ring, outward in ((0, centers[0] - centers[1]), (count - 1, centers[-1] - centers[-2])):
        cap = np.asarray(triangulate([np.asarray(outlines[ring], float)]), dtype=np.int64).reshape(-1, 3)
        caps = [(ring * size + int(a), ring * size + int(b), ring * size + int(c)) for a, b, c in cap]
        if caps and np.dot(normal(caps[0]), outward) < 0:
            caps = [tri[::-1] for tri in caps]
        triangles += caps
    faces = np.asarray(triangles, dtype=np.int64)
    corners = points[faces]
    volume = float(np.einsum('ij,ij->i', corners[:, 0], np.cross(corners[:, 1], corners[:, 2])).sum()) / 6
    if volume < 0:
        faces = faces[:, ::-1]
    solid = Manifold(Mesh(vert_properties=points.astype(np.float32), tri_verts=faces.astype(np.uint32)))
    if solid.is_empty() or abs(solid.volume()) < 1e-12:
        return None
    return solid


def _panel_sector(g, sector):
    """A sector of a surface_panel: its section revolved between its two angles about the axis."""
    from .shape_panel import section
    axis = g.get('axis', 'Y')
    a0, a1 = sector['angles']
    cross = CrossSection([_ccw(section(g['host'], sector))])
    # manifold3d turns the section from local +x toward +y about local z.
    solid = cross.revolve(PANEL_SEGMENTS, a1 - a0).rotate((0., 0., a0 - PANEL_ANGLE_OFFSET[axis]))
    return solid.transform(_affine(AXIS_FRAMES[axis], g.get('origin') or (0., 0., 0.)))


def _rotation(angles):
    from .shape_draft import _rotation as rotation
    return rotation(angles)


def derived_solid(node, solids):
    """Solid of a node built from other components, or None when an input has none."""
    kind, g = node['kind'], node['geometry']
    seeds = g.get('seeds') or []
    inputs = [solids.get(seed) for seed in seeds]
    if any(item is None for item in inputs):
        return None
    if kind == 'place':
        transform = _affine(_rotation(g['rotation']), g['origin'])
        return Manifold.batch_boolean([item.transform(transform) for item in inputs], OpType.Add) \
            if len(inputs) > 1 else inputs[0].transform(transform)
    if kind == 'mirror':
        normal = MIRROR_NORMALS[g['plane']]
        mirrored = [item.mirror(normal) for item in inputs]
        return Manifold.batch_boolean(mirrored, OpType.Add) if len(mirrored) > 1 else mirrored[0]
    if kind == 'pattern':
        copies = []
        for index in range(1, g['count']):
            if 'step' in g:
                shift = tuple(index * np.asarray(g['step'], float))
                copies += [item.translate(shift) for item in inputs]
            else:
                e = np.eye(3)[AXES.index(g['axis'])]
                angle = 2 * math.pi * index / g['count']
                cross = np.array([[0, -e[2], e[1]], [e[2], 0, -e[0]], [-e[1], e[0], 0]])
                turn = math.cos(angle) * np.eye(3) + math.sin(angle) * cross + (1 - math.cos(angle)) * np.outer(e, e)
                center = np.asarray(g['center'], float)
                transform = _affine(turn, center - turn @ center)
                copies += [item.transform(transform) for item in inputs]
        return Manifold.batch_boolean(copies, OpType.Add) if len(copies) > 1 else copies[0]
    if kind == 'combine':
        if g['operation'] == 'union':
            return Manifold.batch_boolean(inputs, OpType.Add)
        if g['operation'] == 'intersection':
            return Manifold.batch_boolean(inputs, OpType.Intersect)
        tools = Manifold.batch_boolean(inputs[1:], OpType.Add) if len(inputs) > 2 else inputs[1]
        return inputs[0] - tools
    if kind in {'fillet', 'chamfer'}:
        # Rounded or bevelled edges stay inside the sharp body; its extents are kept.
        return inputs[0]
    return None


def mesh_arrays(solid):
    """(vertices (N, 3), triangle indices (M, 3), original id per triangle) of a solid."""
    mesh = solid.to_mesh()
    vertices = np.asarray(mesh.vert_properties, float)[:, :3]
    triangles = np.asarray(mesh.tri_verts, dtype=np.int64)
    runs = np.asarray(mesh.run_original_id, dtype=np.int64)
    bounds = np.asarray(mesh.run_index, dtype=np.int64) // 3
    origin = np.repeat(runs, np.diff(bounds)) if len(runs) else np.zeros(len(triangles), np.int64)
    if len(origin) != len(triangles):
        origin = np.resize(origin, len(triangles))
    return vertices, triangles, origin


def solid_bounds(solid):
    if solid is None or solid.is_empty():
        return None
    box = solid.bounding_box()
    return np.array(box[:3], float), np.array(box[3:], float)


def _first_exit(solid, start, direction, limit):
    """Distance and outward normal of the first surface a short ray from start meets, or None."""
    end = start + direction * limit
    for hit in solid.ray_cast(tuple(start), tuple(end)):
        distance = float(hit.distance) * limit
        if distance > 1e-6:
            normal = np.asarray(hit.normal, float)
            length = np.linalg.norm(normal)
            return distance, (normal / length if length > 1e-12 else normal)
    return None


def thin_skins(node, solids, result, owners, primitives, limit=GAP_LIMIT_MM):
    """Skins thinner than limit that a difference leaves between a cut face and a parallel face.

    A ray from every cut face goes into the material that remains. Where it leaves again
    through a face of the target within limit, and that face is parallel to the cut (within
    5 degrees), the cutter stops just short of the surface: the native body keeps a skin a
    few hundredths of a millimetre thick, or fails to build. Returns warning records.
    """
    seeds = node['geometry']['seeds']
    target = solids[seeds[0]]
    tool_ids = set()
    for seed in seeds[1:]:
        tool_ids |= set(int(i) for i in solids[seed].to_mesh().run_original_id)
    if result is None or result.is_empty():
        return []
    vertices, triangles, origin = mesh_arrays(result)
    cut = np.flatnonzero(np.isin(origin, list(tool_ids)))
    if not len(cut):
        return []
    corners = vertices[triangles[cut]]
    normals = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
    doubled = np.linalg.norm(normals, axis=1)
    keep = doubled > 1e-10
    cut, corners, normals = cut[keep], corners[keep], normals[keep] / doubled[keep][:, None]
    center = corners.mean(axis=1)
    # The centre and three points towards the corners: a skin under part of a face is found too.
    starts = np.concatenate([center] + [center + .75 * (corners[:, k] - center) for k in range(3)])
    directions = np.concatenate([-normals] * 4)
    sources = np.concatenate([cut] * 4)
    if len(starts) > MAX_GAP_RAYS:
        picked = np.linspace(0, len(starts) - 1, MAX_GAP_RAYS).astype(int)
        starts, directions, sources = starts[picked], directions[picked], sources[picked]
    reach = limit + 1e-3
    found = {}
    for start, direction, source in zip(starts, directions, sources):
        begin = start + direction * 1e-5
        exit_ = _first_exit(result, begin, direction, reach)
        if exit_ is None or exit_[0] >= limit or float(np.dot(exit_[1], direction)) < PARALLEL_COS:
            continue
        # The far face belongs to the target when the uncut target ends at the same place.
        before = _first_exit(target, begin, direction, reach)
        if before is None or abs(before[0] - exit_[0]) > 1e-4:
            continue
        cutter = owners.get(int(origin[source]))
        gap = exit_[0] + 1e-5
        best = found.get(cutter)
        if best is None or gap < best['gap_mm']:
            found[cutter] = {'gap_mm': gap, 'at': begin + direction * exit_[0] / 2, 'rays': 0,
                             'direction': direction}
        found[cutter]['rays'] += 1
    result_items = []
    for cutter, item in sorted(found.items(), key=lambda pair: pair[1]['gap_mm']):
        # The primitive whose face bounds the skin: its own surface ends where the skin ends.
        far = item['at'] + item['direction'] * item['gap_mm'] / 2
        owner = None
        for name, solid in primitives.items():
            box = solid_bounds(solid)
            if box is None or np.any(far < box[0] - 1e-3) or np.any(far > box[1] + 1e-3):
                continue
            exit_ = _first_exit(solid, item['at'], item['direction'], reach)
            if exit_ is not None and abs(exit_[0] - item['gap_mm'] / 2) < 2e-4:
                owner = name
                break
        normal = -np.asarray(item['direction'], float)
        axis = int(np.argmax(np.abs(normal)))
        result_items.append({'cutter': cutter, 'target_component': owner or seeds[0],
                             'gap_mm': round(item['gap_mm'], 3),
                             'at_mm': [round(float(v), 3) for v in item['at']], 'rays': item['rays'],
                             # Plane of the skin for a stable warning id: the dominant axis of the cut face.
                             'normal_axis': ('+' if normal[axis] >= 0 else '-') + 'XYZ'[axis]})
    return result_items


class DraftSolids:
    """Draft solids of every component, built in program order within a time budget."""

    def __init__(self, time_budget=None):
        self.solids = {}
        self.owners = {}          # manifold original id -> primitive component
        self.skins = []           # thin skins left by differences
        self.contacts = []        # union/intersection inputs whose flat faces touch in one plane
        self.primitives = {}      # primitive component -> its solid as built
        self.failed = {}          # component -> reason the solid is missing
        self.started = time.monotonic()
        self.timed_out = False
        self.budget = SOLID_TIME_BUDGET if time_budget is None else float(time_budget)

    def add(self, node):
        name = node['id']
        if not available() or self.timed_out:
            return None
        if time.monotonic() - self.started > self.budget:
            self.timed_out = True
            return None
        try:
            solid = primitive_solid(node)
            if solid is not None:
                solid = solid.as_original()
                self.owners[int(solid.original_id())] = name
                self.primitives[name] = solid
            else:
                solid = derived_solid(node, self.solids)
                if solid is not None and node['kind'] == 'combine' and node['geometry']['operation'] == 'difference':
                    for skin in thin_skins(node, self.solids, solid, self.owners, self.primitives):
                        self.skins.append({**skin, 'cut': name})
                elif solid is not None and node['kind'] == 'combine':
                    self._contacts(node)
        except Exception as exc:     # A draft defect must never fail a valid program.
            self.failed[name] = f'{type(exc).__name__}: {exc}'
            solid = None
        if solid is not None and solid.is_empty() and node['kind'] not in {'combine'}:
            solid = None
        if solid is not None:
            self.solids[name] = solid
        return solid

    def _contacts(self, node):
        """Union/intersection inputs touching in one plane; a failed check never fails the draft."""
        try:
            from .shape_contacts import coplanar_contacts
            if not hasattr(self, '_faces'):
                self._faces = {}
            self.contacts.extend(coplanar_contacts(node, self.solids, self.owners, self._faces))
        except Exception as exc:
            self.contact_errors = getattr(self, 'contact_errors', {})
            self.contact_errors[node['id']] = f'{type(exc).__name__}: {exc}'
