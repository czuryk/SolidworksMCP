"""A right mesh refused for a wrong native extent; COM-free.

IBody2.GetExtremePoint misses an extreme now and then: on the spline ring of a hose by 0.0426 mm, and export_model
refused the STL (tolerance 0.04 mm) although its vertices out there lie on the body. A mesh that fails only by its box
passes when every vertex beyond the native extent lies on the native body; a spike of a broken tessellation does not.
"""

from __future__ import annotations

import numpy as np

from .mesh_acceptance import AXES

ON_BODY_MM = .005       # a vertex of a tessellation lies on the faces, up to the rounding of the file
FARTHEST = 5            # vertices looked at per side, the farthest ones
FAULTS = ('boundary_edges', 'nonmanifold_edges', 'inconsistent_edges', 'nonmanifold_vertices', 'degenerate_triangles',
          'duplicate_triangles')


def only_the_box(inspection):
    """Whether a refused mesh has no other fault than its box."""
    return (not inspection.get('passed') and not any(inspection.get(key) for key in FAULTS)
            and inspection.get('signed_volume_mm3', 0.) > 0
            and inspection.get('relative_volume_error', 1.) <= inspection.get('relative_volume_tolerance', .01)
            and inspection.get('bbox_max_delta_mm', 0.) > inspection.get('bbox_tolerance_mm', 0.))


def sides_beyond(points, native_bbox, tolerance):
    """[(axis, side, delta mm, the farthest points)] of the sides where the mesh reaches beyond the native box; None
    when the native box reaches beyond the mesh anywhere (a piece the tessellation dropped is no matter of extents)."""
    found = []
    for i, axis in enumerate(AXES):
        for side, sign in (('min', -1.), ('max', 1.)):
            outward = (points[:, i] - float(native_bbox[side][i])) * sign
            most = float(outward.max())
            if most < -tolerance:
                return None
            if most > tolerance:
                order = np.argsort(-outward)[:FARTHEST]
                found.append((axis, side, round(most * sign, 6),
                              points[[k for k in order if outward[k] > tolerance]]))
    return found


def excuse(inspection, triangles, native_bbox, distance):
    """The sides of a refused mesh that are right although the native extent is shorter, or None when it stays refused.
    distance(point mm) -> mm from the native body, or None when it cannot be measured."""
    if not only_the_box(inspection):
        return None
    points = np.unique(np.asarray(triangles, dtype=float).reshape(-1, 3), axis=0)
    sides = sides_beyond(points, native_bbox, float(inspection['bbox_tolerance_mm']))
    if not sides:
        return None
    result = []
    for axis, side, delta, farthest in sides:
        off = 0.
        for point in farthest:
            measured = distance([float(v) for v in point])
            if measured is None or measured > ON_BODY_MM:
                return None
            off = max(off, float(measured))
        result.append({'axis': axis, 'side': side, 'delta_mm': delta, 'point': [round(float(v), 5) for v in farthest[0]],
                       'off_body_mm': round(off, 6)})
    return result


def accept(inspection, sides, name):
    """Mark the inspection passed, with the warning to give."""
    worst = max(sides, key=lambda item: abs(item['delta_mm']))
    inspection.update(passed=True, native_extent_suspect=sides)
    return {'code': 'NATIVE_EXTENT_SUSPECT', 'body': name, 'axis': worst['axis'], 'side': worst['side'],
            'delta_mm': worst['delta_mm'], 'point_mm': worst['point'],
            'message': f"the STL of {name} reaches {abs(worst['delta_mm']):.4f} mm beyond the extent SolidWorks gives "
                       f"for the body ({worst['side']} {worst['axis']}); its vertices there lie on the body, so the "
                       'mesh is right and the native extreme is short'}
