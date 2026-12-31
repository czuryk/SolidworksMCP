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

from .shape_freeform import SHEET_KINDS, SWEPT_KINDS
from .shape_motions import mirror_plane, pattern_motions
from .shape_program import AXES, CROSS_AXES

try:
    from manifold3d import CrossSection, JoinType, Manifold, OpType
except ImportError:      # pragma: no cover - optional dependency
    Manifold = None

CUT_MARGIN = 1e-5        # mm: a straight cut tool is this much wider than its outline and starts this far behind it.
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
PANEL_SEGMENTS = 180     # Segments of a full turn for surface_panel sectors: 2 degrees each.
# Panel angle of the local x axis of AXIS_FRAMES: the local revolve angle is the panel angle minus it.
PANEL_ANGLE_OFFSET = {'Y': 90., 'X': 0., 'Z': 0.}


def available():
    return Manifold is not None


def _affine(matrix, offset=(0., 0., 0.)):
    """3x4 matrix of a linear map followed by a translation."""
    return np.column_stack([np.asarray(matrix, float), np.asarray(offset, float)])


def _area(points):
    """Twice the signed area of a polygon, positive counter-clockwise."""
    return np.sum(points[:, 0] * np.roll(points[:, 1], -1) - np.roll(points[:, 0], -1) * points[:, 1])


def _ccw(polygon):
    """The polygon in counter-clockwise order, as manifold3d expects a filled outline."""
    points = np.asarray(polygon, float)
    return points if _area(points) >= 0 else points[::-1]


def _profile_solid(polygon, frame, offset, extrude=None):
    """Revolve a (radius, height) outline about local z, or extrude an outline along it."""
    section = CrossSection([_ccw(polygon)])
    if extrude is None:
        solid = section.revolve(SEGMENTS)
    else:
        solid = section.extrude(extrude).translate((0., 0., -extrude / 2))
    return solid.transform(_affine(frame, offset))


def _hull_chain(rings, directions=None, overlap_mm=.01):
    """Union of the convex hulls of consecutive rings: a tube, a loft with ruled spans. directions (a densely sampled
    path: a helix, a pipe) moves the rings of each hull apart by overlap_mm along the path, so neighbouring hulls
    overlap instead of only sharing a ring (they stayed thousands of separate pieces)."""
    if directions is not None:
        shift = [np.asarray(d, float) * overlap_mm for d in directions]
        parts = [Manifold.hull_points(np.vstack([np.asarray(a) - shift[i], np.asarray(b) + shift[i + 1]]))
                 for i, (a, b) in enumerate(zip(rings, rings[1:]))]
    else:
        parts = [Manifold.hull_points(np.vstack(pair)) for pair in zip(rings, rings[1:])]
    parts = [part for part in parts if not part.is_empty()]
    if not parts:
        return None
    return Manifold.batch_boolean(parts, OpType.Add) if len(parts) > 1 else parts[0]


def _joined_rings(rings, section):
    """One closed mesh through equal sections, corner joined to corner. Between turned sections the four corners of a side
    do not lie in one plane: its diagonals alternate, since all of one kind gave a right and a left thread volumes 1.9 %
    apart (29.12.2026); so both are 0.18 % under the exact one, as the chords of 6 degrees are."""
    from manifold3d import Mesh64, triangulate
    points, (count, size) = np.vstack(rings).astype(float), (len(rings), len(section))
    ring, corner = np.meshgrid(np.arange(count - 1), np.arange(size), indexing='ij')
    a, b = ring * size + corner, ring * size + (corner + 1) % size
    odd = ((ring + corner) % 2).astype(bool)[..., None]
    sides = [np.where(odd, np.stack(one, axis=-1), np.stack(other, axis=-1)).reshape(-1, 3) for one, other in (
        ((a, b, b + size), (a, b, a + size)), ((a, b + size, a + size), (b, b + size, a + size)))]
    outline = np.asarray(section, float)
    order = np.arange(size) if _area(outline) >= 0 else np.arange(size)[::-1]
    cap = order[np.asarray(triangulate([outline[order]]), dtype=np.int64).reshape(-1, 3)]
    if _area(outline) >= 0:
        cap = cap[:, ::-1]
    faces = np.vstack([*sides, cap, cap[:, ::-1] + (count - 1) * size])
    corners = points[faces]
    if np.einsum('ij,ij->i', corners[:, 0], np.cross(corners[:, 1], corners[:, 2])).sum() < 0:
        faces = faces[:, ::-1]
    return Manifold(Mesh64(vert_properties=points, tri_verts=faces.astype(np.uint64)))


def _coil(geometry, path, directions):
    """A section swept along a helix, a circle or the polygon of a thread. Turns that stay apart make one mesh: the union
    of a hull per 6 degrees took 7 s for 19 turns and left seven times the triangles for every later cut and check."""
    from .shape_pipe import helix_section_rings, turns_apart
    helix, section = geometry['helix'], geometry.get('section')
    if not section:
        turn, r = 2. * math.pi / SEGMENTS, float(geometry['radius'])
        section = [(r * math.cos(k * turn), r * math.sin(k * turn)) for k in range(SEGMENTS)]
    rings = helix_section_rings(helix, section, path, directions)
    if turns_apart(helix, section):
        solid = _joined_rings(rings, section)
        if not solid.is_empty():
            return solid
    return _hull_chain(rings, directions)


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
        from .shape_draft import _axis_base, draft_sections
        start, ca, cb = _axis_base(g, axis)
        rows = draft_sections(g)
        rings = [_ellipse(axis, start + h, ca + oa, cb + ob, ra, rb, SEGMENTS) for h, ra, rb, oa, ob in rows]
        if len(rows) > len(g['sections']):
            # A smooth loft: one closed mesh through its rings (the hull chain of many rings is slower).
            angles = np.linspace(0, 2 * math.pi, SEGMENTS, endpoint=False)
            outlines = [np.column_stack([oa + ra * np.cos(angles), ob + rb * np.sin(angles)])
                        for _, ra, rb, oa, ob in rows]
            solid = ruled_loft(rings, outlines)
            if solid is not None:
                return solid
        return _hull_chain(rings)
    if kind in {'tube', 'variable_tube'}:
        radii = [g['radius']] if kind == 'tube' else list(g['radii'])
        if kind == 'tube' and g.get('helix'):
            # H-20: a coil along its helix.
            from .shape_pipe import helix_sample
            return _coil(g, *helix_sample(g['helix']))
        elif kind == 'tube' and g.get('bend_radius') is not None and len(g['points']) > 2:
            # R-08: a pipe: the sampled path of its runs and bends.
            from .shape_pipe import pipe_segments, sample
            path, directions = sample(pipe_segments(g['points'], float(g['bend_radius'])))
            path, directions = np.asarray(path, float), np.asarray(directions, float)
        else:
            path, directions = _hermite(g['points'])
        if len(radii) == 1:
            radius = [radii[0]] * len(path)
        else:
            stations = np.linspace(0, len(radii) - 1, len(path))
            radius = np.interp(stations, range(len(radii)), radii)
        rings = [_ring(p, d, r, SEGMENTS) for p, d, r in zip(path, directions, radius)]
        dense = kind == 'tube' and g.get('bend_radius') is not None
        return _hull_chain(rings, directions if dense else None)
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
        return _wound_loft(points, outlines, count, size)
    return solid


def _wound_loft(points, outlines, count, size):
    """The same loft with its faces wound by the order of the corners alone: which
    way a side of a concave section faces cannot be told from its centre, and the caps of sections given clockwise
    came out empty."""
    from manifold3d import Mesh, triangulate
    triangles = []
    for s in range(count - 1):
        for j in range(size):
            v0, v1 = s * size + j, s * size + (j + 1) % size
            triangles += [(v0, v1, v1 + size), (v0, v1 + size, v0 + size)]
    for ring, along in ((0, False), (count - 1, True)):
        flat = np.asarray(outlines[ring], float)
        area = np.sum(flat[:, 0] * np.roll(flat[:, 1], -1) - np.roll(flat[:, 0], -1) * flat[:, 1])
        order = np.arange(size) if area > 0 else np.arange(size)[::-1]
        cap = order[np.asarray(triangulate([flat[order]]), np.int64).reshape(-1, 3)]
        # A cap runs along the corners when its outline was counter-clockwise; the first ring needs it the other way.
        turn = (area > 0) != along
        triangles += [tuple(ring * size + int(v) for v in (tri[::-1] if turn else tri)) for tri in cap]
    faces = np.asarray(triangles, np.int64)
    corners = points[faces]
    if float(np.einsum('ij,ij->i', corners[:, 0], np.cross(corners[:, 1], corners[:, 2])).sum()) < 0:
        faces = faces[:, ::-1]
    solid = Manifold(Mesh(vert_properties=points.astype(np.float32), tri_verts=faces.astype(np.uint32)))
    return None if solid.is_empty() or abs(solid.volume()) < 1e-12 else solid


def _panel_sector(g, sector):
    """A sector of a surface_panel: its section revolved between its two angles about the axis."""
    from .shape_panel import section
    axis = g.get('axis', 'Y')
    a0, a1 = sector['angles']
    cross = CrossSection([_ccw(section(g['host'], sector))])
    # manifold3d turns the section from local +x toward +y about local z.
    solid = cross.revolve(PANEL_SEGMENTS, a1 - a0).rotate((0., 0., a0 - PANEL_ANGLE_OFFSET[axis]))
    return solid.transform(_affine(AXIS_FRAMES[axis], g.get('origin') or (0., 0., 0.)))


def mirrored_solid(solid, origin, normal):
    """The image of a solid in the plane through origin with normal (manifold mirrors about the model origin)."""
    if not any(origin):
        return solid.mirror(tuple(normal))
    return solid.translate(tuple(-v for v in origin)).mirror(tuple(normal)).translate(tuple(origin))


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
        mirrored = [mirrored_solid(item, *mirror_plane(g)) for item in inputs]
        return Manifold.batch_boolean(mirrored, OpType.Add) if len(mirrored) > 1 else mirrored[0]
    if kind == 'pattern':
        copies = [item.transform(motion) for motion in pattern_motions(g) for item in inputs]
        return Manifold.batch_boolean(copies, OpType.Add) if len(copies) > 1 else copies[0]
    if kind == 'combine':
        if g['operation'] == 'union':
            return Manifold.batch_boolean(inputs, OpType.Add)
        if g['operation'] == 'intersection':
            return Manifold.batch_boolean(inputs, OpType.Intersect)
        count = int(g.get('targets') or 1)
        tools = Manifold.batch_boolean(inputs[count:], OpType.Add) if len(inputs) > count + 1 else inputs[count]
        return (Manifold.batch_boolean(inputs[:count], OpType.Add) if count > 1 else inputs[0]) - tools
    if kind in {'fillet', 'chamfer'}:
        # Rounded or bevelled edges stay inside the sharp body; its extents are kept.
        return inputs[0]
    return None


def _trimesh(solid):
    import trimesh
    vertices, triangles, _ = mesh_arrays(solid)
    return trimesh.Trimesh(vertices, triangles, process=False)


def extrude_tool(plan, outline, start, length):
    """The solid an extrude adds or takes away: its outline swept length mm along the direction from start mm,
    drafted (holes shrink as the region grows), or None when the draft turns an edge over."""
    from .shape_freeform import contour_ring, contour_steps, draft_rate, extrude_contours, to_plane
    frame, sign = outline['frame'], plan['sign']
    contours = extrude_contours(outline)
    if not draft_rate(plan):
        # A right-handed local frame with z along the direction: (x, sign y, sign n); v becomes sign v. An extrude that
        # runs aslant has its own z: the shear of the same body, as long along that way.
        matrix = np.column_stack([frame['x_axis'], np.asarray(frame['y_axis']) * sign,
                                  np.asarray(plan['slant'] if plan.get('slant') else np.asarray(frame['normal']) * sign)])
        polygons = []
        for contour in contours:
            points = np.array([(u, sign * v) for u, v in contour['points']], float)
            area = np.sum(points[:, 0] * np.roll(points[:, 1], -1) - np.roll(points[:, 0], -1) * points[:, 1])
            polygons.append(points if (area > 0) != contour['hole'] else points[::-1])
        section = CrossSection(polygons)
        if plan['operation'] == 'cut':
            # A cut from a copy of the outline of the body it cuts (the inlay from its blank) has the walls and
            # the start face of that body: the mesh Boolean of coincident faces leaves fins of no volume that
            # spoil the extents. CUT_MARGIN is far below the draft resolution.
            section = section.offset(CUT_MARGIN, JoinType.Miter)
            start, length = start - CUT_MARGIN, length + CUT_MARGIN
        solid = section.extrude(length).translate((0., 0., start))
        return solid.transform(_affine(matrix, frame['origin']))
    parts = {}
    for contour in contours:
        # Holes reach a little past both caps, so that no face of the difference is coplanar. A tapered cut starts a
        # little before its plane: with the plane in the face it cuts (24.972 has no exact binary form) a film of no
        # thickness closed the slot, and the body fell into two.
        margin = .01 if contour['hole'] else 0.
        early = max(margin, CUT_MARGIN) if plan['operation'] == 'cut' else margin
        stations = (start - early, start + length + margin)
        rings = [contour_ring(outline, plan, contour, w) for w in stations]
        steps = [rings] if all(ring is not None for ring in rings) else contour_steps(outline, plan, contour, *stations)
        if not steps:
            return None
        for step in steps:
            flat = [[to_plane(frame, p)[:2] for p in ring] for ring in step]
            part = ruled_loft([np.asarray(ring, float) for ring in step], flat)
            if part is None:
                return None
            parts.setdefault(contour['depth'], []).append(part)
    # Outer loops less their holes, with the islands in those less their own: level by level.
    solid = None
    for depth in sorted(parts):
        level = Manifold.batch_boolean(parts[depth], OpType.Add) if len(parts[depth]) > 1 else parts[depth][0]
        solid = level if solid is None else solid - level if depth % 2 else solid + level
    return solid


def extrude_solid(node, plans, solids, register=lambda tool: tool):
    """(solid, estimated) of an extrude: exact for blind, mid_plane and through_all; an estimate from rays
    against the draft solids for the ends that stop at native geometry. register(tool) returns the tool as the
    mesh identity of this component (its faces name it).

    up_to_next as SolidWorks does it (SW2026 SP2.1): a boss runs up to the first face of any body it meets, a cut
    through the first body it meets (in scope or not), from where it enters to where it leaves."""
    from .shape_freeform import ESTIMATED_ENDS, extrude_reach, mesh_hits, profile_samples
    name = node['id']
    plan = plans[name]
    outline = plans[plan['profile']]
    end = plan['end']
    kind = end['type']
    scope = [solids.get(key) for key in plan['scope']]
    if any(item is None for item in scope):
        return None, True
    start, length, target = 0., None, None
    if kind == 'blind':
        length = plan['depth']
    elif kind == 'mid_plane':
        start, length = -plan['depth'] / 2, plan['depth']
    elif kind == 'through_all':
        boxes = [solid_bounds(item) for item in scope]
        length = extrude_reach(plan, outline, [box for box in boxes if box is not None]) + 1.
    else:
        if kind == 'up_to_body':
            target = solids.get(end['body'])
        elif kind in ('up_to_face', 'offset_from_face'):
            target = solids.get(end['face']['host'])
        else:
            from .shape_freeform import in_path
            others = [solids.get(key) for key in end.get('next') or []]
            if not others or any(item is None for item in others):
                return None, True
            # Only the bodies the swept outline can meet are united (every earlier body is an input).
            others = [item for item in others if not item.is_empty() and in_path(plan, outline, solid_bounds(item))]
            if not others:
                return None, True
            target = Manifold.batch_boolean(others, OpType.Add) if len(others) > 1 else others[0]
        if target is None or target.is_empty():
            return None, True
        samples = profile_samples(outline) + [plan['interior']]
        mesh = _trimesh(target)
        through = kind == 'up_to_next' and plan['operation'] == 'cut'
        hits = [t for t in mesh_hits(mesh, samples, plan['direction'], 'exit' if through else 'first')
                if t is not None]
        box = solid_bounds(target)
        length = max(hits) if hits else extrude_reach(plan, outline, [box] if box else [])
        if kind == 'offset_from_face':
            length -= end['distance']
        length = max(length, .01)
    tool = extrude_tool(plan, outline, start, length)
    if tool is None:
        return None, True
    tool = register(tool)
    if target is not None and (kind in ('up_to_body', 'up_to_face') or
                               (kind == 'up_to_next' and plan['operation'] != 'cut')):
        # The end follows the target: what lies inside it is not part of the extrude.
        tool = tool - target
    elif target is not None and kind == 'offset_from_face':
        # The end is the face moved along the extrude by the distance (translate; a true offset surface is close
        # to it on a smooth face): the target moved the same way is not part of the extrude.
        shift = -end['distance'] * np.asarray(plan['direction'], float)
        tool = tool - target.translate(tuple(float(v) for v in shift))
    if plan['operation'] == 'new':
        solid = tool
    else:
        base = Manifold.batch_boolean(scope, OpType.Add) if len(scope) > 1 else scope[0]
        solid = base - tool if plan['operation'] == 'cut' else base + tool
    return solid, kind in ESTIMATED_ENDS


def extrude_pieces(plan, outline, length=None):
    """Convex pieces of an extrude without manifold3d: its drafted rings at both ends (an upper bound)."""
    from .shape_freeform import contour_ring, extrude_contours
    start = -plan['depth'] / 2 if plan['end']['type'] == 'mid_plane' else 0.
    length = plan['depth'] if length is None else length
    pieces = []
    for contour in extrude_contours(outline):
        if contour['hole']:
            continue
        rings = [contour_ring(outline, plan, contour, w) for w in (start, start + length)]
        if all(ring is not None for ring in rings):
            pieces.append(np.vstack([np.asarray(ring, float) for ring in rings]))
    return pieces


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


def thin_skins(node, solids, result, owners, primitives, limit=GAP_LIMIT_MM, material=None):
    """Skins thinner than limit that a difference leaves between a cut face and a parallel face.

    A ray from every cut face goes into the material that remains. Where it leaves again
    through a face of the target within limit, and that face is parallel to the cut (within
    5 degrees), the cutter stops just short of the surface: the native body keeps a skin a
    few hundredths of a millimetre thick, or fails to build. material(point) tells whether the part has
    anything at a place of the draft (shape_corners: a fillet may have taken it). Returns warning records.
    """
    seeds, count = node['geometry']['seeds'], int(node['geometry'].get('targets') or 1)
    target = solids[seeds[0]] if count == 1 else Manifold.batch_boolean([solids[s] for s in seeds[:count]], OpType.Add)
    tool_ids = set()
    for seed in seeds[count:]:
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
        if material is not None and not material(begin):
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
        self.plans = {}           # freeform plans (planes, outlines, extrudes, surfaces) by component
        self.estimated = set()    # extrudes and surfaces whose draft is an estimate
        self.sheets = {}          # surface component -> (vertices, faces) of its open draft mesh
        self.meshes = {}          # knit -> its welded mesh when it does not close into a solid
        self.errors = {}          # component -> {code, details} of a domain error raised by its draft
        self.nodes = {}           # component -> its node, for what the draft leaves out (shape_corners)
        self._rounded = None

    def _register(self, name, solid):
        solid = solid.as_original()
        self.owners[int(solid.original_id())] = name
        self.primitives[name] = solid
        return solid

    def _material(self, targets):
        """material(point) of thin_skins for the bodies a cut goes through; None when no fillet or chamfer is in them."""
        from .shape_corners import Rounded
        if self._rounded is None:
            self._rounded = Rounded(self.nodes, self.solids, self.owners, self.primitives)
        if not any(self._rounded.under(name) for name in targets):
            return None
        return lambda point: any(self._rounded.has(name, point) for name in targets)

    def add(self, node):
        name = node['id']
        if not available() or self.timed_out:
            return None
        if time.monotonic() - self.started > self.budget:
            self.timed_out = True
            return None
        try:
            if node['kind'] == 'extrude':
                plan = self.plans[name]
                tools = []
                solid, estimated = extrude_solid(node, self.plans, self.solids,
                                                 lambda tool: tools.append(self._register(name, tool)) or tools[-1])
                if estimated or solid is None:
                    self.estimated.add(name)
                if solid is not None and tools and plan['operation'] == 'cut':
                    # A cut is a difference of its scope and its tool: the same thin-skin check.
                    scope = [self.solids[key] for key in plan['scope']]
                    base = Manifold.batch_boolean(scope, OpType.Add) if len(scope) > 1 else scope[0]
                    pseudo = {'id': name, 'geometry': {'seeds': [plan['scope'][0], name]}}
                    for skin in thin_skins(pseudo, {plan['scope'][0]: base, name: tools[0]}, solid, self.owners,
                                           self.primitives, material=self._material(plan['scope'])):
                        self.skins.append({**skin, 'cut': name})
            elif node['kind'] in SWEPT_KINDS:
                from .shape_sweeps import solid as swept_solid
                solid, estimated = swept_solid(node['kind'], name, self.plans, self.solids)
                if estimated:
                    self.estimated.add(name)
                if solid is not None and node['kind'] != 'scale':
                    solid = self._register(name, solid)
            elif node['kind'] == 'groove':
                # The tube of a groove is far below the draft resolution: the host solid stands for it (estimated).
                solid = self.solids.get(self.plans[name]['host'])
                self.estimated.add(name)
            elif node['kind'] in SHEET_KINDS or (node['kind'] == 'mirror' and (node['geometry'].get('seeds') or [None])[0]
                                                 in self.sheets):
                solid = self._sheet(node)
            else:
                solid = self._other(node)
        except Exception as exc:     # A draft defect must never fail a valid program.
            self.failed[name] = f'{type(exc).__name__}: {exc}'
            if getattr(exc, 'code', None):
                # A predicted native refusal (a cap on a loop that is not planar) becomes a warning.
                self.errors[name] = {'code': exc.code, **(getattr(exc, 'details', None) or {})}
            solid = None
        if solid is not None and solid.is_empty() and node['kind'] not in {'combine', 'extrude'}:
            solid = None
        if solid is not None:
            self.solids[name] = solid
        return solid

    def _sheet(self, node):
        """Draft of a surface component: its open mesh in self.sheets, or the solid of a knit, thicken or cut."""
        from .shape_sheets import draft_sheet, mirror_sheet
        name, kind, g = node['id'], node['kind'], node['geometry']
        seeds = g.get('seeds') or []
        if kind == 'mirror':
            parts = [mirror_sheet(self.sheets[key], g) for key in seeds if key in self.sheets]
            offsets = np.cumsum([0] + [len(part[0]) for part in parts[:-1]])
            self.sheets[name] = (np.vstack([part[0] for part in parts]),
                                 np.vstack([part[1] + offset for part, offset in zip(parts, offsets)]))
            if any(key in self.estimated for key in seeds):
                self.estimated.add(name)
            return None
        items = {key: {'sheet': self.sheets.get(key), 'solid': self.solids.get(key),
                       'estimated': key in self.estimated} for key in seeds}
        draft = draft_sheet(kind, name, self.plans[name], self.plans, items)
        if draft.get('estimated'):
            self.estimated.add(name)
        if draft.get('sheet') is not None:
            self.sheets[name] = draft['sheet']
        if draft.get('mesh') is not None and draft.get('solid') is None:
            self.meshes[name] = draft['mesh']
        for number in draft.get('face_ids') or []:
            self.owners[int(number)] = name     # the faces a sheet leaves on a body belong to the cut, as natively
        solid = draft.get('solid')
        if solid is not None and kind in ('knit', 'thicken'):
            solid = self._register(name, solid)
        return solid

    def _other(self, node):
        """Draft solid of a primitive or of a component built from other components."""
        name = node['id']
        solid = primitive_solid(node)
        if solid is not None:
            return self._register(name, solid)
        solid = derived_solid(node, self.solids)
        if solid is not None and node['kind'] == 'combine' and node['geometry']['operation'] == 'difference':
            targets = node['geometry']['seeds'][:int(node['geometry'].get('targets') or 1)]
            for skin in thin_skins(node, self.solids, solid, self.owners, self.primitives,
                                   material=self._material(targets)):
                self.skins.append({**skin, 'cut': name})
        elif solid is not None and node['kind'] == 'combine':
            self._contacts(node)
        return solid

    def _contacts(self, node):
        """Union/intersection inputs touching in one plane; a failed check never fails the draft."""
        try:
            from .shape_contacts import coplanar_contacts, edge_contacts
            if not hasattr(self, '_faces'):
                self._faces = {}
            self.contacts.extend(coplanar_contacts(node, self.solids, self.owners, self._faces))
            # H-16: union inputs that touch only along an edge (NON_MANIFOLD_EDGE_PREDICTED).
            self.contacts.extend(edge_contacts(node, self.solids, self.owners))
        except Exception as exc:
            self.contact_errors = getattr(self, 'contact_errors', {})
            self.contact_errors[node['id']] = f'{type(exc).__name__}: {exc}'
