"""Components measured by their meshes in the checks of an assembly.

A bought part is often a mesh imported as graphics (an AMS module, a hinge, a holder): SolidWorks has no B-rep of it,
so the body copies the checks measure (build_assembly._placed_copies) leave it out, and since H-03 it fails the checks
as UNMEASURED. Here such a component is measured by a triangle mesh in part coordinates, placed by its Transform2:
the mesh kept beside the part when import_file made it (<part>.mesh.stl), or the file asm.part(..., mesh=...) names.
The other side of a pair is the display tessellation of its body copies (native_mesh.body_mesh). Two closed meshes
are compared exactly by manifold3d (overlap volume and box, the least gap); an open mesh gives the least distance of
its vertices to the other mesh (trimesh), and a distance near zero is an UNKNOWN overlap, never a pass. Every pair
measured this way says method: mesh.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np

from .motion_rules import affine

CONTACT_MM = 1e-3            # a gap below this between two meshes is contact (tessellation noise)
VOLUME_EPS_MM3 = 1e-6
WELD_DIGITS = 5              # vertices of a tessellation closer than 1e-5 mm are one vertex


def placed(triangles, array):
    """(N, 3, 3) triangles of part coordinates (mm) in assembly mm, by the 16 numbers of Transform2.ArrayData."""
    m = np.asarray(affine(array), dtype=float)
    return np.asarray(triangles, dtype=float) @ m[:, :3].T + m[:, 3]


def solid_of(triangles):
    """A closed manifold3d solid of a triangle soup (vertices welded), or None when the triangles do not close."""
    try:
        import trimesh
        from manifold3d import Manifold, Mesh
    except Exception:
        return None
    tri = np.asarray(triangles, dtype=float).reshape(-1, 3, 3)
    mesh = trimesh.Trimesh(vertices=tri.reshape(-1, 3), faces=np.arange(len(tri) * 3).reshape(-1, 3), process=False)
    mesh.merge_vertices(digits_vertex=WELD_DIGITS)
    try:
        solid = Manifold(Mesh(vert_properties=np.asarray(mesh.vertices, np.float32),
                              tri_verts=np.asarray(mesh.faces, np.uint32)))
    except Exception:
        return None
    if solid.is_empty() or abs(solid.volume()) < VOLUME_EPS_MM3:
        return None
    if solid.volume() < 0:
        return None
    return solid


class MeshItem:
    """A component (or a group of body copies) as triangles in assembly mm, with its closed solid when it closes."""

    def __init__(self, name, triangles, solid=None, source=None):
        """solid: the closed solid if known, False to skip building it (it is set after), None to build it."""
        self.name = name
        self.triangles = np.asarray(triangles, dtype=float).reshape(-1, 3, 3)
        self.solid = solid if solid is not None and solid is not False else (
            None if solid is False else solid_of(self.triangles))
        self.source = source
        points = self.triangles.reshape(-1, 3)
        self.box = [*points.min(axis=0).tolist(), *points.max(axis=0).tolist()]

    @property
    def closed(self):
        return self.solid is not None

    def moved(self, array):
        """The item moved by an ArrayData placement (a joint position relative to the start pose)."""
        m = np.asarray(affine(array), dtype=float)
        item = MeshItem.__new__(MeshItem)
        item.name, item.source = self.name, self.source
        item.triangles = self.triangles @ m[:, :3].T + m[:, 3]
        item.solid = self.solid.transform(m.tolist()) if self.solid is not None else None
        points = item.triangles.reshape(-1, 3)
        item.box = [*points.min(axis=0).tolist(), *points.max(axis=0).tolist()]
        return item


def box_gap(a, b):
    """The distance between two boxes [x0, y0, z0, x1, y1, z1] (0 when they overlap)."""
    gaps = [max(0., a[i] - b[i + 3], b[i] - a[i + 3]) for i in range(3)]
    return float(np.sqrt(sum(g * g for g in gaps)))


def _vertex_distance(a, b):
    """The least distance of the vertices of each mesh to the surface of the other (trimesh), with the points."""
    import trimesh
    best = None
    for one, other in ((a, b), (b, a)):
        target = trimesh.Trimesh(vertices=other.triangles.reshape(-1, 3),
                                 faces=np.arange(len(other.triangles) * 3).reshape(-1, 3), process=False)
        points = np.unique(np.round(one.triangles.reshape(-1, 3), 6), axis=0)
        if len(points) > 20000:
            points = points[np.linspace(0, len(points) - 1, 20000).astype(int)]
        closest, distance, _ = trimesh.proximity.closest_point(target, points)
        index = int(np.argmin(distance))
        if best is None or distance[index] < best[0]:
            best = (float(distance[index]), points[index].tolist(), closest[index].tolist())
    return best


def _trimesh_of(item):
    import trimesh
    return trimesh.Trimesh(vertices=item.triangles.reshape(-1, 3), faces=np.arange(len(item.triangles) * 3).reshape(-1, 3),
                           process=False)


def surfaces_cross(a, b):
    """Whether the surfaces of two meshes cross: an edge of one passes through a facet of the other (rays along the
    edges of each, trimesh). Two open meshes can cross where neither has a vertex near the other."""
    for one, other in ((a, b), (b, a)):
        target = _trimesh_of(other)
        tri = one.triangles
        starts = np.concatenate([tri[:, 0], tri[:, 1], tri[:, 2]])
        ends = np.concatenate([tri[:, 1], tri[:, 2], tri[:, 0]])
        vectors = ends - starts
        lengths = np.linalg.norm(vectors, axis=1)
        keep = lengths > 1e-9
        if not keep.any():
            continue
        starts, vectors, lengths = starts[keep], vectors[keep], lengths[keep]
        locations, rays, _ = target.ray.intersects_location(starts, vectors / lengths[:, None], multiple_hits=False)
        if len(rays):
            reach = np.linalg.norm(locations - starts[rays], axis=1)
            if np.any(reach <= lengths[rays] + 1e-9):
                return True
    return False


def pair_evidence(a, b, min_clearance_mm=0.):
    """measure_pair of two mesh items: {relation, intersection_volume_mm3, clearance_mm, closest_points_mm,
    intersection_box_mm, errors, method: 'mesh', closed}. OVERLAP, CONTACT_OR_NEAR, SEPARATED, or UNKNOWN when an
    open mesh touches the other (its overlap cannot be measured)."""
    evidence = {'relation': 'UNKNOWN', 'intersection_volume_mm3': None, 'clearance_mm': None, 'errors': [],
                'method': 'mesh', 'closed': [a.closed, b.closed]}
    if a.closed and b.closed:
        common = a.solid ^ b.solid
        volume = 0. if common.is_empty() else float(common.volume())
        evidence['intersection_volume_mm3'] = volume
        if volume > VOLUME_EPS_MM3:
            evidence.update(relation='OVERLAP', clearance_mm=0., interference=True,
                            intersection_box_mm=[round(float(v), 4) for v in common.bounding_box()])
            return evidence
        search = box_gap(a.box, b.box) + max(float(min_clearance_mm), 1.) * 2 + 10.
        gap = float(a.solid.min_gap(b.solid, search))
        evidence.update(clearance_mm=gap, interference=False,
                        relation='SEPARATED' if gap > CONTACT_MM else 'CONTACT_OR_NEAR')
        return evidence
    try:
        if box_gap(a.box, b.box) <= CONTACT_MM and surfaces_cross(a, b):
            evidence['errors'].append({'code': 'OPEN_MESH_OVERLAP_UNKNOWN',
                                       'message': 'the surfaces cross and an open mesh has no inside: the overlap '
                                                  'cannot be measured'})
            evidence['clearance_mm'] = 0.
            return evidence
        distance, p, q = _vertex_distance(a, b)
    except Exception as exc:
        evidence['errors'].append({'code': 'MESH_DISTANCE_FAILED', 'message': str(exc)[:200]})
        return evidence
    # Vertices against surfaces both ways: the least distance of two surfaces that do not cross, to the tessellation.
    evidence.update(clearance_mm=distance, closest_points_mm=[p, q], approximate=True)
    if distance > CONTACT_MM:
        evidence['relation'] = 'SEPARATED' if distance > min_clearance_mm or min_clearance_mm <= 0 else \
            'CONTACT_OR_NEAR'
        evidence['interference'] = False
    else:
        evidence['errors'].append({'code': 'OPEN_MESH_OVERLAP_UNKNOWN',
                                   'message': 'an open mesh touches the other: whether they overlap cannot be measured'})
    return evidence


def mesh_source(component_path, bound=None):
    """The mesh file of a graphics component: the one the program binds (asm.part(..., mesh=)), else the mesh kept
    beside its part by import_file (<part>.mesh.stl); None without one."""
    if bound:
        path = Path(bound)
        return path if path.is_file() else None
    from .mesh_import import mesh_sidecar
    path = mesh_sidecar(component_path) if component_path else None
    return path if path is not None and path.is_file() else None


_PART_MESHES = {}


def part_triangles(path):
    """(N, 3, 3) triangles of a mesh file in its own coordinates (cached by path, size and time)."""
    from .mesh_import import read_stl
    stat = Path(path).stat()
    key = (str(Path(path).resolve()).lower(), stat.st_size, stat.st_mtime_ns)
    if key not in _PART_MESHES:
        if len(_PART_MESHES) > 16:
            _PART_MESHES.clear()
        _PART_MESHES[key] = read_stl(path)
    return _PART_MESHES[key]


def component_item(item, name, bound=None):
    """MeshItem of a component in assembly coordinates: its part mesh (graphics) placed by Transform2, or the
    tessellation of its body copies. None when it has neither."""
    from .assembly_reading import transform_array
    from .build_assembly import _placed_copies
    from .com_utils import com_get
    from .native_mesh import body_mesh
    copies = _placed_copies(item)
    if copies:
        # One closed solid per body, then their union: two overlapping shells in one mesh are no valid solid.
        pieces = [body_mesh(copy)['triangles'] for _, copy in copies]
        solids = [solid_of(piece) for piece in pieces]
        solid = None
        if all(found is not None for found in solids):
            from manifold3d import Manifold, OpType
            solid = solids[0] if len(solids) == 1 else Manifold.batch_boolean(solids, OpType.Add)
        item = MeshItem(name, np.vstack(pieces), solid=solid or False, source='bodies')
        if solid is None:
            item.solid = None
        return item
    path = mesh_source(str(com_get(item, 'GetPathName', default='') or ''), bound)
    if path is None:
        return None
    triangles = part_triangles(path)
    if triangles is None or not len(triangles):
        return None
    return MeshItem(name, placed(triangles, transform_array(item)), source=str(path))
