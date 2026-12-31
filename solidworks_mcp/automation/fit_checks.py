"""Local fit evidence of a body pair: coaxial pin/hole fits and near-contact places.

The global ClosestDistance of two bodies is one number: a sole resting on a plate reports
contact and hides the radial gap of the pin in its hole. These checks look at the pair locally:

* fit_check: the analytic cylindrical faces of both bodies (ISurface.CylinderParams), paired when
  coaxial; radial clearance (hole minus pin radius), coaxiality, axial overlap and the gaps
  between facing planar ends perpendicular to the axis.
* local_minima / zone: the tessellation of both bodies, every separate place where they come
  closer than a threshold with its smallest distance (negative inside the other body).
"""

from __future__ import annotations

import math

import numpy as np

from .com_utils import com_get, typed

AXIS_PARALLEL_COS = math.cos(math.radians(1.0))
COAXIAL_MM = .25           # Axis lines this close count as one axis (an off-centre pin is reported).
END_GAP_REACH_MM = 5.


def _unit(vector):
    vector = np.asarray(vector, float)
    length = np.linalg.norm(vector)
    return vector / length if length > 1e-12 else vector


def _outward(face):
    """(point mm, outward unit normal) of one tessellation vertex of a face, or (None, None).

    The face tessellation is oriented like the solid (normals point out of the body), whatever
    the surface parameterisation. FaceInSurfaceSense is not used for that: on SOLIDWORKS 2026 a
    face whose normal points out of the solid reports the opposite of what the API reference
    suggests for both planes and cylinders (measured on a pin, a hole and a slot).
    """
    try:
        normals = list(com_get(face, 'GetTessNorms') or [])
        points = list(com_get(face, 'GetTessTriangles', True) or [])
    except Exception:
        return None, None
    if len(normals) < 3 or len(points) < 3:
        return None, None
    normal = _unit(normals[:3])
    if not np.all(np.isfinite(normal)) or np.linalg.norm(normal) < .5:
        return None, None
    return np.asarray(points[:3], float) * 1000., normal


def analytic_faces(body):
    """Cylindrical and planar faces of a body: [{'kind', 'index', ...}] in mm, outward normals."""
    from .com_lists import body_faces
    result = []
    faces = body_faces(body, ('GetSurface', 'GetBox', 'GetTessNorms', 'GetTessTriangles', 'FaceInSurfaceSense'), typed)
    for index, face in enumerate(faces):
        try:
            surface = com_get(face, 'GetSurface')
            box = list(com_get(face, 'GetBox') or [])
            box = (np.asarray(box[:3], float) * 1000., np.asarray(box[3:6], float) * 1000.) if len(box) >= 6 else None
            point, outward = _outward(face)
            # Without a tessellation: the convention measured on SOLIDWORKS 2026 (see _outward).
            reversed_sense = not bool(com_get(face, 'FaceInSurfaceSense', default=True))
            if bool(com_get(surface, 'IsCylinder', default=False)):
                params = list(com_get(surface, 'CylinderParams') or [])
                if len(params) < 7:
                    continue
                origin, axis = np.asarray(params[:3], float) * 1000., _unit(params[3:6])
                if outward is not None:
                    radial = point - origin
                    radial = radial - axis * (radial @ axis)
                    convex, source = bool(outward @ radial > 0), 'tessellation'
                else:
                    convex, source = reversed_sense, 'surface_sense'
                # A convex cylinder is a pin wall; a concave one (normal towards the axis) a hole wall.
                result.append({'kind': 'cylinder', 'index': index, 'origin': origin, 'axis': axis,
                               'radius': float(params[6]) * 1000., 'convex': convex, 'normal_source': source,
                               'box': box})
            elif bool(com_get(surface, 'IsPlane', default=False)):
                params = list(com_get(surface, 'PlaneParams') or [])
                if len(params) < 6:
                    continue
                normal = _unit(params[:3])
                if outward is not None:
                    normal = normal if normal @ outward > 0 else -normal
                elif not reversed_sense:
                    normal = -normal
                result.append({'kind': 'plane', 'index': index, 'normal': normal,
                               'point': np.asarray(params[3:6], float) * 1000., 'box': box})
        except Exception:
            continue
    return result


def _axis_distance(origin_a, axis, origin_b):
    """Distance from origin_b to the line through origin_a along axis."""
    offset = origin_b - origin_a
    return float(np.linalg.norm(offset - axis * (offset @ axis)))


def _span(face, axis, origin):
    """Extent of a face box projected on the axis (approximate: the box corners)."""
    if face.get('box') is None:
        return None
    low, high = face['box']
    corners = np.array([[x, y, z] for x in (low[0], high[0]) for y in (low[1], high[1]) for z in (low[2], high[2])])
    along = (corners - origin) @ axis
    return float(along.min()), float(along.max())


def coaxial_fits(faces_a, faces_b, *, limit=8):
    """Pin/hole pairs between two bodies: a convex cylinder of one inside a concave one of the other."""
    fits = []
    for pin_side, pins, holes in (('a', faces_a, faces_b), ('b', faces_b, faces_a)):
        for pin in (f for f in pins if f['kind'] == 'cylinder' and f['convex']):
            for hole in (f for f in holes if f['kind'] == 'cylinder' and not f['convex']):
                if abs(pin['axis'] @ hole['axis']) < AXIS_PARALLEL_COS:
                    continue
                axis = pin['axis']
                coaxial = _axis_distance(pin['origin'], axis, hole['origin'])
                if coaxial > max(COAXIAL_MM, .5 * abs(hole['radius'] - pin['radius']) + .1):
                    continue
                if hole['radius'] < pin['radius'] - 1e-6 or hole['radius'] - pin['radius'] > 3.:
                    continue
                span_pin, span_hole = _span(pin, axis, pin['origin']), _span(hole, axis, pin['origin'])
                overlap = None
                if span_pin and span_hole:
                    overlap = min(span_pin[1], span_hole[1]) - max(span_pin[0], span_hole[0])
                    if overlap <= 0:
                        continue
                radial = hole['radius'] - pin['radius']
                record = {'pin_body_side': pin_side, 'pin_face': pin['index'], 'hole_face': hole['index'],
                          'pin_radius_mm': round(pin['radius'], 5), 'hole_radius_mm': round(hole['radius'], 5),
                          'radial_clearance_mm': round(radial, 5), 'diametral_clearance_mm': round(2 * radial, 5),
                          'coaxiality_mm': round(coaxial, 5),
                          'smallest_side_gap_mm': round(radial - coaxial, 5),
                          'axis': [round(float(v), 5) for v in axis],
                          **({'axial_overlap_mm': round(overlap, 4)} if overlap is not None else {})}
                record['end_gaps'] = _end_gaps(pins, holes, pin, axis, hole['radius'])
                fits.append(record)
    fits.sort(key=lambda item: item['radial_clearance_mm'])
    return fits[:limit]


def _end_gaps(pins, holes, pin, axis, hole_radius):
    """Gaps between planar faces of both bodies that face each other across the fit, along the axis."""
    gaps = []

    def near_axis(face):
        # The face box centre lies on the end face around the fit (the plane root point may not).
        if face.get('box') is None:
            return True
        centre = (face['box'][0] + face['box'][1]) / 2
        return _axis_distance(pin['origin'], axis, centre) <= hole_radius + END_GAP_REACH_MM

    for a in (f for f in pins if f['kind'] == 'plane'):
        if abs(a['normal'] @ axis) < AXIS_PARALLEL_COS or not near_axis(a):
            continue
        for b in (f for f in holes if f['kind'] == 'plane'):
            if a['normal'] @ b['normal'] > -AXIS_PARALLEL_COS or not near_axis(b):
                continue
            gap = float((b['point'] - a['point']) @ a['normal'])
            if -1e-6 <= gap <= END_GAP_REACH_MM:
                gaps.append({'gap_mm': round(gap, 5), 'faces': [a['index'], b['index']],
                             'normal': [round(float(v), 4) for v in a['normal']]})
    gaps.sort(key=lambda item: item['gap_mm'])
    unique = []
    for item in gaps:
        if not any(abs(item['gap_mm'] - other['gap_mm']) < 1e-4 and item['normal'] == other['normal']
                   for other in unique):
            unique.append(item)
    return unique[:4]


def sagitta(triangles, normals):
    """How far each facet may lie from the true surface (mm): longest edge x normal turn / 8.

    normals are the B-rep vertex normals of the tessellation (native_mesh.body_mesh); a flat
    facet gives 0, a facet across a 1 mm fillet several hundredths of a millimetre.
    """
    triangles = np.asarray(triangles, float)
    if normals is None or np.shape(normals) != triangles.shape:
        return np.full(len(triangles), .01)
    normals = np.asarray(normals, float)
    # Per edge: the chord of an arc of radius R turning by t has sagitta R t^2 / 8, and the edge
    # vector times the change of the normal along it is R t^2: the curvature in the direction of
    # the edge only (an edge along a cylinder or across a strip diagonal is measured right).
    sag = [np.abs(np.einsum('ij,ij->i', triangles[:, (i + 1) % 3] - triangles[:, i],
                            normals[:, (i + 1) % 3] - normals[:, i])) / 8. for i in range(3)]
    return np.max(sag, axis=0)


def _state(distance, tolerance):
    return 'contact' if abs(distance) <= tolerance else ('inside' if distance < 0 else 'gap')


def near_places(mesh_a, mesh_b, *, threshold_mm, zone=None, spacing_mm=.12, limit=8, normals_a=None,
                normals_b=None):
    """Places where body a comes closer to body b than threshold_mm (tessellation).

    Returns (places, minimum): places [{min_distance_mm, state, tolerance_mm, at_a_mm, at_b_mm,
    area_mm2}] sorted by distance (negative: inside b), and the smallest distance found in the
    zone (or overall). Both meshes are chords of the true surfaces: tolerance_mm (the sagitta of
    the two facets there, from the vertex normals) bounds that error, and a distance within it
    is reported as state contact rather than as an overlap or a gap.
    """
    from ..mesh_compare import Surface, sample_surface
    from ..mesh_features import group_points
    tri_a, tri_b = np.asarray(mesh_a, float), np.asarray(mesh_b, float)
    sag_a, sag_b = sagitta(tri_a, normals_a), sagitta(tri_b, normals_b)
    if zone is not None:
        low, high = np.asarray(zone[0], float), np.asarray(zone[1], float)
        keep = np.all((tri_a.max(axis=1) >= low) & (tri_a.min(axis=1) <= high), axis=1)
        tri_a, sag_a = tri_a[keep], sag_a[keep]
        reach = threshold_mm + 1.
        near_b = np.all((tri_b.max(axis=1) >= low - reach) & (tri_b.min(axis=1) <= high + reach), axis=1)
        tri_b, sag_b = tri_b[near_b], sag_b[near_b]
    if not len(tri_a) or not len(tri_b):
        return [], None
    # Only the part of a near b matters: crop a to b's box grown by the threshold.
    grow = threshold_mm + 1.
    low_b, high_b = tri_b.reshape(-1, 3).min(axis=0) - grow, tri_b.reshape(-1, 3).max(axis=0) + grow
    near_a = np.all((tri_a.max(axis=1) >= low_b) & (tri_a.min(axis=1) <= high_b), axis=1)
    tri_a, sag_a = tri_a[near_a], sag_a[near_a]
    if not len(tri_a):
        return [], None
    points, owner, area, spacing = sample_surface(tri_a, spacing_mm, cap=200000, seed=13)
    if zone is not None:
        inside = np.all((points >= low) & (points <= high), axis=1)
        points, owner = points[inside], owner[inside]
        if not len(points):
            return [], None
    # Candidate triangles come from points as dense as the samples: coarser ones miss the triangle
    # under a point on a long, thin facet of a flat face and report a contact as a 0.03 mm overlap.
    surface = Surface(tri_b, spacing, candidates=16)
    signed, nearest = surface.signed_distance(points)
    signed = np.where(np.abs(signed) < 1e-4, 0., signed)
    tolerance = sag_a[owner] + sag_b[nearest] + 1e-3
    minimum = int(np.argmin(signed))
    best = {'min_distance_mm': round(float(signed[minimum]), 4),
            'state': _state(signed[minimum], tolerance[minimum]),
            'tolerance_mm': round(float(tolerance[minimum]), 4),
            'at_a_mm': [round(float(v), 3) for v in points[minimum]],
            'at_b_mm': [round(float(v), 3) for v in points[minimum] - signed[minimum] * surface.normals[nearest[minimum]]]}
    close = signed < threshold_mm
    places = []
    if close.any():
        index = np.flatnonzero(close)
        labels = group_points(points[index], 3 * spacing)
        for label in np.unique(labels):
            members = index[labels == label]
            k = members[int(np.argmin(signed[members]))]
            places.append({'min_distance_mm': round(float(signed[k]), 4),
                           'state': _state(signed[k], tolerance[k]), 'tolerance_mm': round(float(tolerance[k]), 4),
                           'at_a_mm': [round(float(v), 3) for v in points[k]],
                           'at_b_mm': [round(float(v), 3) for v in points[k] - signed[k] * surface.normals[nearest[k]]],
                           'area_mm2': round(float(len(members) * area), 3)})
        places.sort(key=lambda item: item['min_distance_mm'])
    return places[:limit], best
