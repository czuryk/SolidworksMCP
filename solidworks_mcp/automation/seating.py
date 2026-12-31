"""What every component of an assembly sits on: its neighbours with the gap and the
area that touches, the components nothing holds, and the holes nothing is in. COM-free but for the holes.

A part 0.4 mm above its seat passes every interference check. The solids are the drafts of the part programs in analyze
and the tessellated bodies in create, edit and inspect_model.
"""

from __future__ import annotations

import math

import numpy as np

NEAR_MM = .5                    # a neighbour is a component this near
TOUCH_MM = .05                  # surfaces this near touch (a slip fit of a print is 0.1 to 0.3 mm)
SPACING_MM = .25                # between the points that measure the area
MAX_POINTS = 60_000
HOLE_RADIUS_MAX = 10.           # a larger bore is no seat of a screw or a pin
NEIGHBOURS = 12


def _near_box(triangles, box, reach):
    low, high = np.asarray(box[:3]) - reach, np.asarray(box[3:]) + reach
    return triangles[(triangles.max(axis=1) >= low).all(axis=1) & (triangles.min(axis=1) <= high).all(axis=1)]


def touching_area(first, first_box, second, second_box, touch=TOUCH_MM):
    """The area (mm2) in which two surfaces touch, measured on the side with less surface near the other: a small foot
    on a large plate is sampled finely, the plate is not."""
    size = lambda triangles: float(np.linalg.norm(np.cross(triangles[:, 1] - triangles[:, 0],
                                                           triangles[:, 2] - triangles[:, 0]), axis=1).sum())
    a, b = _near_box(first, second_box, touch), _near_box(second, first_box, touch)
    if not len(a) or not len(b):
        return 0.
    return contact_area(a, b, second_box, touch) if size(a) <= size(b) else contact_area(b, a, first_box, touch)


def contact_area(first, second, second_box, touch=TOUCH_MM):
    """The area (mm2) of the surface first that lies within touch of the surface second (triangles in mm)."""
    from ..mesh_compare import _closest_on_triangles, sample_surface
    from ..triangle_boxes import TriangleBoxes
    points, _, each, _ = sample_surface(first, SPACING_MM, cap=MAX_POINTS)
    low, high = np.asarray(second_box[:3]) - touch, np.asarray(second_box[3:]) + touch
    points = points[((points >= low) & (points <= high)).all(axis=1)]
    if not len(points):
        return 0.
    owner, triangle = TriangleBoxes(second).within(points, np.full(len(points), touch))
    if not len(owner):
        return 0.
    tri, place = second[triangle], points[owner]
    distance = np.linalg.norm(place - _closest_on_triangles(place, tri[:, 0], tri[:, 1], tri[:, 2]), axis=1)
    return float(len(np.unique(owner[distance <= touch])) * each)


def seating(items, near=NEAR_MM, touch=TOUCH_MM, progress=None, stop=None):
    """{'components': [{component, neighbours: [{component, gap_mm, contact_mm2, overlap_mm3?}]}], 'alone': [{component,
    nearest, gap_mm}], 'groups': [[...]]} of DraftSolids {component: item}. alone: nothing within near of it; groups: the
    sets of components that hold together by touching, when there are several."""
    from ..mesh_gap import solid_triangles
    from .assembly_program import _solid_pair
    from .body_relations import box_distance
    names = list(items)
    meshes, rows = {}, {name: [] for name in names}
    nearest = {name: (math.inf, None) for name in names}
    pairs = sorted((box_distance(items[a].box, items[b].box), i, j) for i, a in enumerate(names)
                   for j, b in enumerate(names) if i < j)
    stopped = None
    for index, (apart, i, j) in enumerate(pairs):
        a, b = names[i], names[j]
        if apart > near and apart >= max(nearest[a][0], nearest[b][0]):
            continue
        stopped = stop() if stop is not None else None
        if stopped:
            break
        overlap, gap = _solid_pair(items[a], items[b])
        for one, other in ((a, b), (b, a)):
            if gap < nearest[one][0]:
                nearest[one] = (gap, other)
        if gap > near:
            continue
        for name in (a, b):
            if name not in meshes:
                meshes[name] = solid_triangles(items[name].solid)
        area = 0.
        if gap <= touch:
            area = touching_area(meshes[a], items[a].box, meshes[b], items[b].box, touch)
        for one, other in ((a, b), (b, a)):
            rows[one].append({'component': other, 'gap_mm': round(gap, 4), 'contact_mm2': round(area, 2),
                              **({'overlap_mm3': round(overlap, 4)} if overlap > 0 else {})})
        if progress is not None:
            progress(index + 1, len(pairs))
    components = [{'component': name, 'neighbours': sorted(rows[name], key=lambda row: (row['gap_mm'], -row[
        'contact_mm2']))[:NEIGHBOURS], **({'more_neighbours': len(rows[name]) - NEIGHBOURS} if len(
            rows[name]) > NEIGHBOURS else {})} for name in names]
    alone = [{'component': name, **({'nearest': nearest[name][1], 'gap_mm': round(nearest[name][0], 4)}
                                    if nearest[name][1] else {})} for name in names if not rows[name]]
    groups = _groups({name: [row['component'] for row in rows[name] if row['gap_mm'] <= touch] for name in names})
    return {'components': components, 'alone': alone, **({'groups': groups} if len(groups) > 1 else {}),
            **({'stopped': stopped} if stopped else {})}


def _groups(touching):
    found, seen = [], set()
    for name in touching:
        if name in seen:
            continue
        group, pending = [], [name]
        while pending:
            item = pending.pop()
            if item in seen:
                continue
            seen.add(item)
            group.append(item)
            pending += touching[item]
        found.append(sorted(group))
    return sorted(found, key=lambda group: (-len(group), group))


def empty_holes(items, holes):
    """The holes nothing stands in: holes {component: [{at, axis, diameter_mm, depth_mm}]}, in assembly mm."""
    from manifold3d import Manifold
    from .body_relations import box_distance
    from .pose_checks import axis_frame
    found = []
    for name, own in holes.items():
        for hole in own:
            radius, depth = hole['diameter_mm'] / 2., hole['depth_mm']
            frame = np.asarray(axis_frame(hole['at'], hole['axis']), float)
            back = np.hstack([frame[:, :3].T, -(frame[:, :3].T @ frame[:, 3])[:, None]])
            plug = Manifold.cylinder(max(depth, .2), radius * .8, radius * .8, 24).transform(back.tolist())
            box = [float(v) for v in plug.bounding_box()]
            if not any(other != name and box_distance(item.box, box) <= 0. and (item.solid ^ plug).volume() > 1e-3
                       for other, item in items.items()):
                found.append({'component': name, **hole})
    return found


def native_holes(copies, radius_max=HOLE_RADIUS_MAX):
    """[{at, axis, diameter_mm, depth_mm}] of the round holes of body copies (whole cylinders whose wall faces their
    axis), in assembly mm; steps of one bore are one hole each."""
    from .fit_checks import analytic_faces
    found = {}
    for _, copy in copies:
        for face in analytic_faces(copy):
            if face['kind'] != 'cylinder' or face['convex'] or face['radius'] > radius_max or face['box'] is None:
                continue
            axis, origin = np.asarray(face['axis'], float), np.asarray(face['origin'], float)
            low, high = (np.asarray(v, float) for v in face['box'])
            corners = np.array([[x, y, z] for x in (low[0], high[0]) for y in (low[1], high[1])
                                for z in (low[2], high[2])])
            along = (corners - origin) @ axis
            # The box of a tilted cylinder reaches past its ends by its radius.
            lean = 2. * face['radius'] * math.sqrt(max(0., 1. - float(np.max(np.abs(axis))) ** 2))
            start, end = float(along.min()) + lean, float(along.max()) - lean
            if end - start < .2:
                continue
            key = tuple(np.round(origin + start * axis, 2)) + (round(face['radius'], 3),)
            found.setdefault(key, {'at': [round(float(v), 3) for v in origin + start * axis],
                                   'axis': [round(float(v), 5) for v in axis], 'diameter_mm': round(2 * face['radius'], 3),
                                   'depth_mm': round(end - start, 3)})
    return list(found.values())
