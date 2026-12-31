"""The body a surface leaves of a solid, in the draft; COM-free.

The draft of cut_with_surface swept the sheet along one direction and took that away. A sheet bent round more than half
a turn (the arch of a mask recess) is no height field: the sweep left the material outside its legs, and the part of
three programs of one project "fell apart" in the draft only. Here the sheet parts the solid and
every piece goes by the side of the sheet it lies on, as SolidWorks does it.
"""

from __future__ import annotations

import numpy as np

FILM_MM = 2e-5              # half the thickness of the film that parts the solid (mm, in double precision)
PIECE_MM3 = 1e-3            # smaller pieces are fins of the meshes
MAX_PARTS = 512


def _film(vertices, faces, normals, low, high):
    """The solid between the sheet moved low and high along its normals, in double precision, or None."""
    import trimesh
    from manifold3d import Manifold, Mesh64
    from .facet_winding import outward
    from .shape_sheets import boundary_loops
    count, walls = len(vertices), []
    for loop in boundary_loops(vertices, faces):
        for p, q in zip(loop, loop[1:] + loop[:1]):
            walls += [(p, q, q + count), (p, q + count, p + count)]
    if not walls:
        return None                     # a closed sheet parts nothing off through a rim: the sweep keeps its answer
    points = np.vstack([vertices + low * normals, vertices + high * normals])
    around = np.vstack([faces[:, ::-1], faces + count, np.asarray(walls, np.int64)])
    if not trimesh.Trimesh(points, around, process=False).is_watertight:
        return None
    solid = Manifold(Mesh64(vert_properties=np.asarray(points, np.float64),
                            tri_verts=np.asarray(outward(points, around), np.uint64)))
    return None if solid.is_empty() else solid.as_original()


def cut_by_sheet(target, vertices, faces, keep):
    """(the pieces of target on the side of the sheet keep lies on, as one solid; the mesh id of the faces the sheet
    leaves on it); None when the sheet does not part it (a piece reaches round the rim) or when it has no such side."""
    from manifold3d import Manifold, OpType
    from .shape_sheets import oriented_normals, side_sign
    from .shape_solids import mesh_arrays
    faces, normals = oriented_normals(vertices, faces)
    sign = side_sign(vertices, normals, keep)
    kept_film = _film(vertices, faces, normals, *((0., FILM_MM) if sign > 0 else (-FILM_MM, 0.)))
    gone_film = _film(vertices, faces, normals, *((-FILM_MM, 0.) if sign > 0 else (0., FILM_MM)))
    if kept_film is None or gone_film is None:
        return None
    kept, gone = int(kept_film.original_id()), int(gone_film.original_id())
    parted = target - Manifold.batch_boolean([kept_film, gone_film], OpType.Add)
    pieces = parted.decompose()
    if not 1 < len(pieces) <= MAX_PARTS:
        return None
    left, away, loose = 0, [], []
    for piece in pieces:
        if piece.volume() < 0:
            continue                    # a closed cavity of the piece around it
        if piece.volume() <= PIECE_MM3:
            away.append(piece)
            continue
        points, triangles, origin = mesh_arrays(piece)
        corners = points[triangles]
        area = np.linalg.norm(np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0]), axis=1) / 2
        ours, theirs = float(area[origin == kept].sum()), float(area[origin == gone].sum())
        # The rim of a film is as high as the film: it counts for nothing.
        if min(ours, theirs) > 1e-3 * max(ours, theirs):
            return None
        if ours > theirs:
            left += 1
        else:
            (away if theirs else loose).append(piece)
    if not left:
        return None
    # A piece the sheet does not touch (another lump of the body) lies on the side its middle lies on.
    for piece in loose:
        middle = np.asarray(piece.bounding_box(), float).reshape(2, 3).mean(axis=0)
        if side_sign(vertices, normals, middle) != sign:
            away.append(piece)
    # The pieces are taken off the parted body, not joined: joining them would fill its cavities.
    return (parted - Manifold.batch_boolean(away, OpType.Add) if away else parted), kept
