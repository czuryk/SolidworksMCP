"""Native groove of shape programs; the plan is in shape_recipes (pure), with what was measured
on SW2026 SP2.1 (outputs/mcp641/probe_s7.py).

Every piece of the line is projected onto the live host first (one 3D sketch each, as a surface curve, all before
the first cut so that no projection falls into a groove already cut); then each piece is a sweep cut with a circular
profile of the groove width, the current body selected with mark 8 (feature scope). A piece SolidWorks refuses is
tried once more along the reversed sketch.
"""

from __future__ import annotations

from ..shape_freeform import check_projection, norm, sub
from ..shape_program import ProgramError
from ..shape_recipes import groove_projection_plan, start_direction
from .com_utils import com_get, create_select_data, resolve_solidworks_constant, typed
from .shape_freeform import _entities_off, _spline_sketch, live_body, mass, project_on_body
from .shape_parametric import persist

SWEEP_CUT = 'swFmSweepCut'


def feature_count(doc):
    return int(com_get(doc, 'GetFeatureCount'))


def select_path(c, sketch_feature):
    """The segments of a 3D sketch selected as a sweep path (mark 4)."""
    sketch = com_get(sketch_feature, 'GetSpecificFeature2')
    segments = list(com_get(sketch, 'GetSketchSegments') or [])
    c.require(bool(segments), 'The groove path sketch has no segment', 'GROOVE_NATIVE_FAILED')
    for index, segment in enumerate(segments):
        c.require(bool(typed(segment, 'ISketchSegment').Select4(index > 0, create_select_data(c.doc, 4))),
                  'Cannot select the groove path', 'GROOVE_SELECTION_FAILED')


def sweep_cut(c, sketch_feature, body, diameter_mm):
    """One sweep cut with a circular profile along the sketch, scoped to body; the feature or None."""
    doc = c.doc
    doc.ClearSelection2(True)
    select_path(c, sketch_feature)
    c.require(bool(typed(body, 'IBody2').Select2(True, create_select_data(doc, 8))), 'Cannot select the body to '
              'groove', 'GROOVE_SELECTION_FAILED')
    manager = typed(doc.FeatureManager, 'IFeatureManager')
    data = manager.CreateDefinition(int(resolve_solidworks_constant(SWEEP_CUT)))
    c.require(data is not None, 'SolidWorks gave no sweep cut definition', 'GROOVE_NATIVE_FAILED')
    data.CircularProfile = True
    data.CircularProfileDiameter = diameter_mm / 1000.
    data.FeatureScope = True
    data.AutoSelect = False
    data.TwistControlType = 0
    data.PathAlignmentType = 0
    data.ThinFeature = False
    n0 = feature_count(doc)
    feature = manager.CreateFeature(data)
    doc.ClearSelection2(True)
    if feature is None or feature_count(doc) <= n0:
        return None
    return typed(feature, 'IFeature')


def outward_at(c, body, points, direction):
    """The outward direction of the body at every point: against the given direction, else the normal of the nearest
    face."""
    if direction is not None:
        return [tuple(-v for v in direction)] * len(points)
    from .surface_checks import curvature
    faces = [typed(face, 'IFace2') for face in com_get(body, 'GetFaces') or []]
    result = []
    for point in points:
        near = None
        for face in faces:
            q = face.GetClosestPointOn(*[v / 1000. for v in point])
            if q is not None:
                gap = norm(sub(tuple(v * 1000. for v in q[:3]), point))
                if near is None or gap < near[0]:
                    near = (gap, face)
        c.require(near is not None, 'No face of the host lies under the groove', 'GROOVE_NATIVE_FAILED')
        result.append(tuple(curvature(near[1], point)['normal']))
    return result


def section_cut(c, label, sketch_feature, body, points, outward, plan):
    """One sweep cut of a V or a square slot along the sketch, scoped to body; the feature or None. The section is
    sketched across the path at its start (6.46.0rc68)."""
    from . import sweep_checked
    from ..shape_recipes import section_corners
    along = start_direction(points)
    corners = section_corners(plan, points[0], along, outward)
    plane = c.frame_plane(f'{label}_Plane', points[0], along)
    sm = c.begin_profile(plane)
    restore = _entities_off(c)
    try:
        local = [c.local(p) for p in corners]
        for a, b in zip(local, local[1:] + local[:1]):
            c.require(sm.CreateLine(*a, *b) is not None, 'SolidWorks refused the section of the groove',
                      'GROOVE_NATIVE_FAILED')
    finally:
        restore()
    section = c.finish_sketch(label)
    n0 = feature_count(c.doc)
    try:
        feature, _ = sweep_checked.build_sweep(c.doc, 'cut', sketch_feature, profile=section, scope=[body])
    except sweep_checked.SweepSelectionError as exc:
        raise ProgramError('GROOVE_SELECTION_FAILED', f'Cannot select {exc}', component=c.component,
                           stage=c.stage) from None
    if feature is None or feature_count(c.doc) <= n0:
        return None
    return typed(feature, 'IFeature')


def build_groove(c, spec):
    doc, name, plan = c.doc, spec['id'], spec['freeform']
    drawn = plan.get('profile') in ('v', 'rect')
    what = {'v': 'V', 'rect': 'slot'}.get(plan.get('profile'), 'tube')
    c.stage = 'native_groove'
    body = live_body(c, plan['host'], 'The host')
    host_body = str(com_get(body, 'Name'))
    before_volume, _ = mass([body])
    # All pieces are projected onto the host as it is, before the first cut.
    paths, largest = [], 0.
    for number, piece in enumerate(plan['pieces'], start=1):
        projected = check_projection(name, groove_projection_plan(name, plan, piece),
                                     project_on_body(c, body, piece['samples'], plan['direction']))
        largest = max([largest] + [norm(sub(p, s)) for s, p in zip(piece['samples'], projected)])
        if plan['sink_mm']:
            projected = [tuple(p[i] + plan['sink_mm'] * plan['direction'][i] for i in range(3)) for p in projected]
        paths.append((projected, _spline_sketch(c, f'{name}_Path{number}', projected, False)))
    # The way out of the host at both ends of every piece, before the first cut takes the surface away there.
    ends = [outward_at(c, body, [projected[0], projected[-1]], plan['direction']) if drawn else None
            for projected, _ in paths]

    def cut(number, sketch, target, points, turned):
        if drawn:
            label = f'{name}_Section{number}' + ('R' if turned else '')
            return section_cut(c, label, sketch, target, points, ends[number - 1][1 if turned else 0], plan)
        return sweep_cut(c, sketch, target, plan['width'])
    attempts, current = [], host_body
    for number, (projected, sketch) in enumerate(paths, start=1):
        target = c.a._find_body(doc, current)
        c.require(target is not None, f'The body {current} to groove is missing', 'NATIVE_BODY_MAPPING_STALE')
        others = c.body_names() - {current}
        volume, _ = mass([target])
        entry = {'piece': number, 'points': len(projected)}
        feature = cut(number, sketch, target, projected, False)
        if feature is None:
            # The same tube along the reversed path (the car body sessions needed it for some pieces).
            entry['reversed'] = True
            sketch = _spline_sketch(c, f'{name}_Path{number}R', list(reversed(projected)), False)
            feature = cut(number, sketch, c.a._find_body(doc, current), list(reversed(projected)), True)
        attempts.append(entry)
        if feature is None:
            raise ProgramError('GROOVE_NATIVE_FAILED', f"groove {name}: SolidWorks made no sweep cut along piece "
                               f"{number} of {len(paths)}, in either direction: the line may turn too tightly for "
                               f"a {what} {plan['width']:g} mm wide, or leave the host",
                               component=name, stage=c.stage,
                               piece=number, attempts=attempts)
        made = [b for b in c.bodies() if str(com_get(b, 'Name')) not in others]
        c.require(len(made) == 1, f'groove {name}: piece {number} split the body into {len(made)}',
                  'GROOVE_BODY_SPLIT', piece=number)
        after, _ = mass(made)
        entry['removed_mm3'] = round(volume - after, 5)
        c.require(after < volume - 1e-9, f'groove {name}: piece {number} removed nothing of the body (the line lies '
                  'off its surface)', 'GROOVE_NATIVE_FAILED', piece=number)
        feature.Name = name if number == len(paths) else f'{name}_Cut{number}'
        if number < len(paths):
            c.feature_refs[str(feature.Name)] = persist(doc, feature)
        made[0].Name = name if number == len(paths) else f'{name}_Body{number}'
        current = str(com_get(made[0], 'Name'))
    c.require(current == name, f'SolidWorks kept the body name {current} instead of {name}', 'BODY_RENAME_REFUSED',
              requested=name, actual=current)
    final = c.a._find_body(doc, name)
    volume, _ = mass([final])
    c.components[name] = {'feature': name, 'bodies': [name], 'face_count': int(com_get(final, 'GetFaceCount')),
                          'dependencies': list(spec.get('seeds') or []),
                          'groove': {'pieces': len(paths), 'runs': plan['runs'], 'width': plan['width'],
                                     'depth': plan['depth'], 'attempts': attempts,
                                     'removed_mm3': round(before_volume - volume, 5),
                                     'max_projection_mm': round(largest, 4),
                                     **({'profile': plan['profile']} if drawn else {}),
                                     **({'angle': round(plan['angle'], 4)} if plan.get('angle') else {})}}
    host = c.components[plan['host']]
    host['bodies'], host['face_count'], host['consumed_by'] = [], 0, name
