"""Native zones and trimmed sheets of shape programs; plans and the zone test are in
shape_regions (pure), with what was measured on SW2026 SP2.1 (outputs/mcp640/probe_s6.py).

- split_region: the faces of the host met by rays from the outline along the direction are selected (mark 1) with
  the outline sketch (mark 4), IModelDoc2.InsertSplitLineProject(False, False); the host body, which the split names
  after itself, gets its name back; the zone (faces the outline sees) must not be empty.
- trim_sheet: the same split line on the sheet (feature <name>_Split), then IModelDocExtension.InsertDeleteFace(0)
  of the pieces on the other side of keep (feature <name>).
The zone is found again from the geometry after every build (zone_faces), so colours follow rebuilt faces.
"""

from __future__ import annotations

import math
import uuid

from ..shape_program import ProgramError
from ..shape_regions import choose_direction, feet, outline_samples, zone_mask
from .com_utils import com_get, create_select_data, typed
from .shape_freeform import live_body
from .shape_parametric import persist
from .shape_sheets import area, consume, feature_count, live_sheets, name_bodies, record, sheet_bodies, sheet_names


def cast_rays(doc, bodies, origins, direction, faces=False):
    """The first hit per ray (or None) against the bodies; faces=True adds the face and its stable id."""
    from .script_helpers import ray_cast
    return ray_cast([list(p) for p in origins], list(direction), bodies=list(bodies), mode='first', faces=faces,
                    doc=doc)


def face_sample(face):
    """An interior point of a face (mm): the centroid of the largest triangle of its tessellation moved onto the
    face, or None. Measured: on a cylinder of radius 10 the centroid lay 0.019 mm inside the true surface, so the
    first hit of the zone test, 1e-3 mm, missed it; the closest point on the face meets the ray exactly."""
    face = typed(face, 'IFace2')
    values = list(face.GetTessTriangles(True) or [])
    best, size = None, -1.
    for k in range(0, len(values) - 8, 9):
        a, b, c = values[k:k + 3], values[k + 3:k + 6], values[k + 6:k + 9]
        ab = [b[i] - a[i] for i in range(3)]
        ac = [c[i] - a[i] for i in range(3)]
        cr = (ab[1] * ac[2] - ab[2] * ac[1], ab[2] * ac[0] - ab[0] * ac[2], ab[0] * ac[1] - ab[1] * ac[0])
        twice = math.sqrt(sum(v * v for v in cr))
        if twice > size:
            size, best = twice, [(a[i] + b[i] + c[i]) / 3. for i in range(3)]
    if best is None:
        return None
    q = face.GetClosestPointOn(*best)
    point = list(q)[:3] if q is not None else []
    return tuple(float(v) * 1000. for v in (point if len(point) == 3 else best))


def zone_faces(doc, plan, direction, bodies):
    """[(body position, face index, face)] of the faces of the bodies the outline sees along direction."""
    from .com_lists import body_faces
    entries = []
    for position, body in enumerate(bodies):
        for index, face in enumerate(body_faces(body, ('GetTessTriangles', 'GetClosestPointOn'), typed)):
            point = face_sample(face)
            if point is not None:
                entries.append((position, index, face, point))
    if not entries:
        return []
    samples = [entry[3] for entry in entries]
    foot, _ = feet(plan, samples, direction)
    hits = cast_rays(doc, bodies, foot, direction)
    mask = zone_mask(plan, direction, samples, [None if hit is None else float(hit['distance']) for hit in hits])
    return [entry[:3] for entry, member in zip(entries, mask) if member]


def faces_met(doc, plan, bodies, kind, name):
    """(direction, the faces the outline meets along it, outline points that missed)."""
    samples = outline_samples(plan)
    direction, count = choose_direction(kind, name, plan,
                                        lambda d: sum(hit is not None for hit in cast_rays(doc, bodies, samples, d)))
    seen, faces = set(), []
    for hit in cast_rays(doc, bodies, samples, direction, faces=True):
        if hit is None or hit.get('face') is None or hit.get('face_id') in seen:
            continue
        seen.add(hit.get('face_id'))
        faces.append(typed(hit['face'], 'IFace2'))
    return direction, faces, len(samples) - count


def project_outline(c, feature_name, plan, faces):
    """The split line of the outline on the faces (outline mark 4, faces mark 1), named feature_name."""
    doc = c.doc
    doc.ClearSelection2(True)
    outline = c.a._find_feature(doc, plan['outline'])
    c.require(outline is not None, f"The outline {plan['outline']} has no native sketch", 'SURFACE_INPUT_MISSING',
              input=plan['outline'])
    c.require(bool(outline.Select2(False, 4)), f"Cannot select the outline {plan['outline']}", 'SPLIT_SELECTION_FAILED')
    for face in faces:
        c.require(bool(typed(face, 'IEntity').Select4(True, create_select_data(doc, 1))), 'Cannot select a face to '
                  'split', 'SPLIT_SELECTION_FAILED')
    n0 = feature_count(doc)
    typed(doc, 'IModelDoc2').InsertSplitLineProject(False, False)
    doc.ClearSelection2(True)
    c.require(feature_count(doc) > n0, f"SolidWorks made no split line of {plan['outline']} on {len(faces)} faces: "
              'the outline does not project onto them', 'SPLIT_OUTSIDE_FACES', faces=len(faces))
    feature = c.last_feature()
    feature.Name = feature_name
    return feature


def restore_name(c, body, wanted):
    """Give a body its name back after a feature named it after itself; the temporary name used, or None.

    Measured: the default name of a body follows the last feature that changed it, SolidWorks refuses the old name
    directly and takes it after a temporary name of its own."""
    if str(com_get(body, 'Name')) == wanted:
        return None
    body.Name = wanted
    if str(com_get(body, 'Name')) == wanted:
        return None
    temporary = f'{wanted}__{uuid.uuid4().hex[:6]}'
    body.Name = temporary
    body.Name = wanted
    actual = str(com_get(body, 'Name'))
    c.require(actual == wanted, f'SolidWorks kept the body name {actual} instead of {wanted}', 'BODY_RENAME_REFUSED',
              requested=wanted, actual=actual)
    return temporary


def region_record(plan, direction):
    return {'host': plan['host'], 'direction': [round(float(v), 9) for v in direction],
            'frame': {key: [float(v) for v in plan['frame'][key]] for key in ('origin', 'x_axis', 'y_axis', 'normal')},
            'polygons': [{'points': [[float(u), float(v)] for u, v in polygon['points']], 'depth': polygon['depth']}
                         for polygon in plan['polygons']]}


def build_region(c, spec):
    doc, name, plan = c.doc, spec['id'], spec['freeform']
    c.stage = 'native_split_region'
    body = live_body(c, plan['host'], 'The host')
    host_body = str(com_get(body, 'Name'))
    direction, faces, missing = faces_met(doc, plan, [body], 'split_region', name)
    c.require(bool(faces), f"split_region {name}: the outline meets no face of {plan['host']}", 'SPLIT_OUTSIDE_FACES')
    project_outline(c, name, plan, faces)
    found = [b for b in c.bodies() if str(com_get(b, 'Name')) in (host_body, name)]
    c.require(len(found) == 1, f'The body of {plan["host"]} is missing after the split', 'NATIVE_BODY_MAPPING_STALE')
    via = restore_name(c, typed(found[0], 'IBody2'), host_body)
    body = typed(found[0], 'IBody2')
    members = zone_faces(doc, plan, direction, [body])
    c.require(bool(members), f"split_region {name}: no face of {plan['host']} lies inside the outline as seen along "
              'the direction', 'REGION_EMPTY')
    c.components[name] = {'feature': name, 'bodies': [], 'face_count': 0, 'output': 'region',
                          **region_record(plan, direction), 'split_faces': len(faces), 'zone_faces': len(members),
                          'zone_area_mm2': round(sum(float(face.GetArea()) for _, _, face in members) * 1e6, 4),
                          'rays_missing': missing, 'dependencies': list(spec.get('seeds') or []),
                          **({'renamed_via': via} if via else {})}
    c.components[plan['host']]['face_count'] = int(com_get(body, 'GetFaceCount'))
    consume(c, [plan['outline']], name)


def build_trim(c, spec):
    doc, name, plan = c.doc, spec['id'], spec['freeform']
    c.stage = 'native_trim_sheet'
    inputs = live_sheets(c, plan['sheet'], 'The sheet')
    input_names = {str(com_get(b, 'Name')) for b in inputs}
    others = sheet_names(doc) - input_names
    direction, faces, missing = faces_met(doc, plan, inputs, 'trim_sheet', name)
    c.require(bool(faces), f"trim_sheet {name}: the outline meets no face of {plan['sheet']}", 'SPLIT_OUTSIDE_FACES')
    split = project_outline(c, name + '_Split', plan, faces)
    c.feature_refs[str(split.Name)] = persist(doc, split)
    bodies = [b for b in sheet_bodies(doc) if str(com_get(b, 'Name')) not in others]
    members = {(position, index) for position, index, _ in zone_faces(doc, plan, direction, bodies)}
    every = [(position, index, typed(face, 'IFace2')) for position, body in enumerate(bodies)
             for index, face in enumerate(com_get(body, 'GetFaces') or [])]
    nearest, best = None, None
    for position, index, face in every:
        q = face.GetClosestPointOn(*[v / 1000. for v in plan['keep']])
        if q is None:
            continue
        distance = math.dist(plan['keep'], [float(v) * 1000. for v in list(q)[:3]])
        if best is None or distance < best:
            nearest, best = (position, index), distance
    c.require(nearest is not None, 'No face of the sheet to measure keep against', 'SURFACE_SIDE_UNRESOLVED')
    keep_zone = nearest in members
    delete = [face for position, index, face in every if ((position, index) in members) != keep_zone]
    c.require(bool(delete), f"trim_sheet {name}: the outline leaves all of {plan['sheet']} on the side of keep",
              'TRIM_REMOVES_NOTHING')
    c.require(len(delete) < len(every), f"trim_sheet {name}: nothing of {plan['sheet']} lies on the side of keep",
              'TRIM_REMOVES_ALL')
    doc.ClearSelection2(True)
    for number, face in enumerate(delete):
        c.require(bool(typed(face, 'IEntity').Select4(number > 0, create_select_data(doc, 0))),
                  'Cannot select a piece to delete', 'SPLIT_SELECTION_FAILED')
    n0 = feature_count(doc)
    doc.Extension.InsertDeleteFace(0)
    doc.ClearSelection2(True)
    c.require(feature_count(doc) > n0, f'SolidWorks deleted no piece of {plan["sheet"]}', 'SURFACE_NATIVE_FAILED')
    c.last_feature().Name = name
    made = [b for b in sheet_bodies(doc) if str(com_get(b, 'Name')) not in others]
    c.require(bool(made), f'trim_sheet {name} left no surface body', 'SURFACE_NATIVE_FAILED')
    names = name_bodies(c, name, made)
    record(c, name, spec, sheets=names, area_mm2=area(made),
           trim={'direction': [round(float(v), 9) for v in direction], 'kept': 'inside' if keep_zone else 'outside',
                 'split_faces': len(faces), 'deleted_faces': len(delete), 'rays_missing': missing,
                 'keep_distance_mm': round(best, 4)})
    consume(c, [plan['sheet'], plan['outline']], name)


def resolve_zone(automation, doc, record, region):
    """[(body name, face index)] of the faces a split region of the saved program sees now (for its colours):
    the bodies of the component that holds the host at the end (the host, or what consumed it)."""
    components = ((record or {}).get('native') or {}).get('components') or {}
    item = components.get(region) or {}
    if not item.get('frame') or not item.get('host'):
        return []
    owner, seen = item['host'], set()
    while (components.get(owner) or {}).get('consumed_by') and owner not in seen:
        seen.add(owner)
        owner = components[owner]['consumed_by']
    pairs = [(n, automation._find_body(doc, n)) for n in (components.get(owner) or {}).get('bodies') or []]
    pairs = [(n, b) for n, b in pairs if b is not None]
    if not pairs:
        return []
    plan = {'frame': item['frame'], 'polygons': item['polygons']}
    return [(pairs[position][0], index)
            for position, index, _ in zone_faces(doc, plan, item['direction'], [b for _, b in pairs])]
