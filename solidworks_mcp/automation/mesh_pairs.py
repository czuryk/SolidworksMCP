"""Components measured by their meshes in the checks of an assembly.

A bought part is often a mesh imported as graphics (an AMS module, a hinge, a holder): SolidWorks has no B-rep of it,
so the body copies the checks measure (build_assembly._placed_copies) leave it out, and since H-03 it fails the checks
as UNMEASURED. Here such a component is measured by a triangle mesh in part coordinates, placed by its Transform2:
the mesh kept beside the part when import_file made it (<part>.mesh.stl), or the file asm.part(..., mesh=...) names.
The other side of a pair is the display tessellation of its body copies (native_mesh.body_mesh). The overlap of two
closed meshes is their Boolean (manifold3d: volume and box), the distance of any two is the least one of their triangles
(mesh_gap). An open mesh has no volume: where it crosses the other, touches it or lies wholly inside a closed one the
overlap is UNKNOWN, never a pass. Every pair measured this way says method: mesh.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np

from ..cache_budget import WeighedCache
from ..mesh_gap import Surface, least_gap, piece_points, winding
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

    _surface = _moved_from = None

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

    @property
    def surface(self):
        """Its triangles in their tree of boxes, sorted once: a moved item takes the order over."""
        if self._surface is None:
            source = self._moved_from
            self._surface = Surface(self.triangles) if source is None else source[0].surface.moved(source[1])
        return self._surface

    def moved(self, array):
        """The item moved by an ArrayData placement (a joint position relative to the start pose)."""
        m = np.asarray(affine(array), dtype=float)
        item = MeshItem.__new__(MeshItem)
        item.name, item.source = self.name, self.source
        item.triangles = self.triangles @ m[:, :3].T + m[:, 3]
        item.solid = self.solid.transform(m.tolist()) if self.solid is not None else None
        item._moved_from = self, m
        points = item.triangles.reshape(-1, 3)
        item.box = [*points.min(axis=0).tolist(), *points.max(axis=0).tolist()]
        return item


def box_gap(a, b):
    """The distance between two boxes [x0, y0, z0, x1, y1, z1] (0 when they overlap)."""
    gaps = [max(0., a[i] - b[i + 3], b[i] - a[i + 3]) for i in range(3)]
    return float(np.sqrt(sum(g * g for g in gaps)))


def _lies_inside(a, b):
    """Whether one of two meshes that do not cross, an open one, lies inside the other, a closed one."""
    from .pair_order import BOX_SLACK_MM
    for mesh, body in ((a, b), (b, a)):
        if mesh.closed or not body.closed or not all(mesh.box[i] >= body.box[i] - BOX_SLACK_MM and
                                                     mesh.box[i + 3] <= body.box[i + 3] + BOX_SLACK_MM
                                                     for i in range(3)):
            continue
        if np.any(np.abs(winding(piece_points(mesh.triangles), body.triangles)) > .5):
            return True
    return False


def pair_evidence(a, b, min_clearance_mm=0., within=None):
    """measure_pair of two mesh items: {relation, intersection_volume_mm3, clearance_mm, closest_points_mm,
    intersection_box_mm, errors, method: 'mesh', closed}. OVERLAP, CONTACT_OR_NEAR, SEPARATED, or UNKNOWN when an
    open mesh crosses or touches the other or lies inside it (its overlap cannot be measured). within: a pair farther
    apart than this is SEPARATED without a clearance (None): the search for the nearest pair knows a nearer one."""
    evidence = {'relation': 'UNKNOWN', 'intersection_volume_mm3': None, 'clearance_mm': None, 'errors': [],
                'method': 'mesh', 'closed': [a.closed, b.closed]}
    exact = a.closed and b.closed
    if exact:
        common = a.solid ^ b.solid if box_gap(a.box, b.box) <= 0. else None
        volume = 0. if common is None or common.is_empty() else float(common.volume())
        evidence['intersection_volume_mm3'] = volume
        if volume > VOLUME_EPS_MM3:
            evidence.update(relation='OVERLAP', clearance_mm=0., interference=True,
                            intersection_box_mm=[round(float(v), 4) for v in common.bounding_box()])
            return evidence
    try:
        distance, p, q = least_gap(a.surface, b.surface, np.inf if within is None else float(within),
                                   (a.solid, b.solid) if exact else None)
        unknown = None if exact else 'the open mesh crosses or touches the other' if distance <= CONTACT_MM else \
            'the open mesh lies inside the other' if _lies_inside(a, b) else None
    except Exception as exc:
        evidence['errors'].append({'code': 'MESH_DISTANCE_FAILED', 'message': str(exc)[:200]})
        return evidence
    if unknown:
        evidence['clearance_mm'] = distance if distance <= CONTACT_MM else 0.
        evidence['errors'].append({'code': 'OPEN_MESH_OVERLAP_UNKNOWN',
                                   'message': f'{unknown}: an open mesh has no volume, how far they overlap cannot be '
                                              'measured'})
        return evidence
    evidence.update(interference=False, relation='SEPARATED')
    if p is not None:
        near = CONTACT_MM if exact else max(CONTACT_MM, min_clearance_mm)
        evidence.update(clearance_mm=distance, closest_points_mm=[p, q],
                        relation='SEPARATED' if distance > near else 'CONTACT_OR_NEAR')
    return evidence


def mesh_source(component_path, bound=None):
    """The mesh file of a graphics component: the one the program binds (asm.part(..., mesh=)), else the mesh kept
    beside its part by import_file or bind_mesh (<part>.mesh.stl), else the one read from SolidWorks before
    (graphics_mesh); None without one."""
    if bound:
        path = Path(bound)
        return path if path.is_file() else None
    if not component_path:
        return None
    from .mesh_import import mesh_sidecar
    path = mesh_sidecar(component_path)
    if path.is_file():
        return path
    from .assembly_program import cached_part_mesh
    return cached_part_mesh(component_path)


_PART_MESHES = WeighedCache('meshes of parts', .05, 16)


def part_triangles(path):
    """(N, 3, 3) triangles of a mesh file in its own coordinates (cached by path, size and time)."""
    from .mesh_import import read_stl
    stat = Path(path).stat()
    key = (str(Path(path).resolve()).lower(), stat.st_size, stat.st_mtime_ns)
    found = _PART_MESHES.get(key)
    if found is None:
        found = read_stl(path)
        _PART_MESHES.put(key, found)
    else:
        _PART_MESHES.touch(key)
    return found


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
