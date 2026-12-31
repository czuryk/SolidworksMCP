"""Native build of the constructors of 6.46.0rc68: copies placed by Move/Copy, an outline turned
about an axis or carried along a curve, a body stretched by factors. The plans are in shape_motions and shape_sweeps.

Measured on SW2026 SP2.1 (28.12.2026):
- IFeatureManager.InsertMoveCopyBody2 turns by its three angles in one feature about its rotation point and leaves out
  a shift given with them (shape_motions.rigid_steps);
- a revolve takes no line of another sketch as its axis: a reference axis is made through the line (InsertAxis2);
- a sweep with a sketched section and PathAlignmentType 10 (minimum twist) follows runs with bends and plane curves
  exactly and leaves planes, cylinders and tori;
- IFeatureManager.InsertScale(1, ...) scales the selected bodies (mark 0) about the model origin.
Every result is checked against its plan, so a feature that went the other way is taken back and made again.
"""

from __future__ import annotations

import math

import numpy as np

from ..shape_motions import copy_features, points as moved, turn
from ..shape_program import ProgramError
from .com_utils import com_get, create_select_data, typed
from .shape_freeform import _entities_off, _spline_sketch, mass
from .shape_parametric import persist

VOLUME_SHARE, VOLUME_MM3 = .01, .5       # of the planned volume: the plan counts arcs as polygons
SPATIAL_SHARE = .1                       # ... along a curve in space, where the section may stand turned
PLACE_MM = 2e-3                          # a copy stands within this of its place


def build(c, spec):
    {'revolve_outline': build_revolve, 'sweep': build_sweep, 'scale': build_scale, 'loft_outlines': build_loft}[
        spec['kind']](c, spec)


# ---------------------------------------------------------------------------------------------
# Shared steps
# ---------------------------------------------------------------------------------------------

def line_sketch(c, name, a, b):
    """A 3D sketch of one line between two model points (mm)."""
    doc, sm = c.doc, c.doc.SketchManager
    doc.ClearSelection2(True)
    sm.Insert3DSketch(True)
    restore = _entities_off(c)
    try:
        line = sm.CreateLine(*[v / 1000. for v in a], *[v / 1000. for v in b])
    finally:
        restore()
    c.require(line is not None, 'SolidWorks refused a line of the construction', 'NATIVE_RECIPE_FAILED')
    return c.finish_sketch(name, True)


def new_bodies(c, before):
    return [body for body in c.bodies() if str(com_get(body, 'Name')) not in before]


def name_bodies(c, name, bodies):
    """Name the bodies of a component: <name>, or <name>_1, <name>_2 ... in this order."""
    names = []
    for index, body in enumerate(bodies, start=1):
        wanted = name if len(bodies) == 1 else f'{name}_{index}'
        body.Name = wanted
        actual = str(com_get(body, 'Name'))
        c.require(actual == wanted, f'SolidWorks kept the body name {actual} instead of {wanted}', 'BODY_RENAME_REFUSED',
                  requested=wanted, actual=actual)
        names.append(actual)
    return names


def keep(c, spec, feature, bodies, consumed=(), **facts):
    """Record a built component."""
    name = spec['id']
    feature.Name = name
    names = name_bodies(c, name, bodies)
    for key in consumed:
        c.components[key].update(bodies=[], face_count=0, consumed_by=name)
    c.components[name] = {'feature': name, 'bodies': names, 'dependencies': list(spec.get('seeds') or []),
                          'face_count': sum(int(com_get(body, 'GetFaceCount')) for body in bodies), **facts}
    c.doc.ClearSelection2(True)


def drop(c, feature, before):
    """Take a feature back that did not come out as planned."""
    removed = bool(c.a._delete_feature_object(c.doc, feature, str(com_get(feature, 'Name'))))
    c.require(removed and c.body_names() == before, 'A rejected feature could not be removed cleanly',
              'NATIVE_ROLLBACK_FAILED')


def seed_bodies(c, spec):
    """The names of the live bodies of the seeds of a component."""
    names = []
    for key in spec['seeds']:
        owned = (c.components.get(key) or {}).get('bodies') or []
        if not owned:
            consumer = (c.components.get(key) or {}).get('consumed_by')
            raise ProgramError('COMPONENT_CONSUMED', f'{key} has no live body' + (f'; {consumer} consumed it' if consumer
                                                                                 else ''),
                               component=spec['id'], consumed_by=consumer, stage=c.stage)
        names += owned
    return names


def select_bodies(c, names, mark):
    c.doc.ClearSelection2(True)
    for index, name in enumerate(names):
        body = c.a._find_body(c.doc, name)
        c.require(body is not None and bool(typed(body, 'IBody2').Select2(index > 0, create_select_data(c.doc, mark))),
                  f'Cannot select the body {name}', 'NATIVE_SELECTION_FAILED')


def within(value, planned, share=VOLUME_SHARE):
    return abs(value - planned) <= share * abs(planned) + VOLUME_MM3


# ---------------------------------------------------------------------------------------------
# Copies
# ---------------------------------------------------------------------------------------------

def move_bodies(c, names, step, copy):
    """One Move/Copy feature of the named bodies by a step of shape_motions.rigid_steps, or None."""
    select_bodies(c, names, 1)
    shift = [v / 1000. for v in step.get('shift') or (0., 0., 0.)]
    about = [v / 1000. for v in step.get('about') or (0., 0., 0.)]
    manager = typed(c.doc.FeatureManager, 'IFeatureManager')
    feature = manager.InsertMoveCopyBody2(*shift, 0., *about, *(step.get('angles') or (0., 0., 0.)), bool(copy), 1)
    c.doc.ClearSelection2(True)
    return feature


def in_order(c, bodies, seeds, motion):
    """The copies in the order of their seeds: SolidWorks lists the new bodies in an order of its own. seeds:
    [(volume, centroid)]."""
    found = [(body, *mass([body])) for body in bodies]
    order = []
    for volume, centre in seeds:
        wanted = moved(motion, [centre])[0]
        best = min(found, key=lambda item: math.dist(item[2], wanted) + abs(item[1] - volume) / max(volume, 1e-9))
        away = math.dist(best[2], wanted)
        c.require(away <= PLACE_MM, f'A copy stands {away:.4g} mm off its place', 'COPY_OFF_PLACE', off_mm=round(away, 6),
                  at_mm=[round(float(v), 4) for v in best[2]], planned_mm=[round(float(v), 4) for v in wanted])
        found.remove(best)
        order.append(best[0])
    return order


def build_moved_copies(c, spec):
    """The copies of a pattern that are motions of their own (along a curve, beside the original): Move/Copy features."""
    c.stage = 'native_copies'
    name, moves = spec['id'], spec['pattern']['moves']
    seeds = seed_bodies(c, spec)
    facts = [mass([c.a._find_body(c.doc, seed)]) for seed in seeds]
    known, bodies, current, feature = c.body_names(), [], [], None
    rows = copy_features(name, moves)
    for index, row in enumerate(rows):
        feature = move_bodies(c, seeds if row['first'] else current, row['step'], row['first'])
        c.require(feature is not None, f"SolidWorks made no copy {row['copy']} of {', '.join(spec['seeds'])}",
                  'COPY_NATIVE_FAILED', copy=row['copy'])
        if row['feature'] != name:
            feature.Name = row['feature']
            c.feature_refs[row['feature']] = persist(c.doc, feature)
        made = new_bodies(c, known)
        c.require(len(made) == len(seeds), f"Copy {row['copy']} made {len(made)} bodies of {len(seeds)}", 'COPY_BODY_COUNT')
        current = [str(com_get(body, 'Name')) for body in made]
        if index + 1 == len(rows) or rows[index + 1]['copy'] != row['copy']:
            motion = np.asarray(moves[row['copy'] - 1], float).reshape(3, 4)
            made = in_order(c, made, facts, motion)
            # A name of their own at once: a body called after its feature would follow every rename.
            for body in made:
                body.Name = f'{name}_{len(bodies) + 1}'
                known.add(str(com_get(body, 'Name')))
                bodies.append(str(com_get(body, 'Name')))
    keep(c, spec, feature, [c.a._find_body(c.doc, body) for body in bodies])


def turned_right(seeds, bodies, angle, axis_point, axis, count):
    """Whether the copies of a pattern about an axis stand where the angle puts them: the middle of all of them."""
    centre = mass(seeds)[1]
    wanted = np.mean([moved(turn(axis_point, axis, math.radians(angle) * k), [centre])[0] for k in range(1, count)], axis=0)
    return math.dist(mass(bodies)[1], wanted) <= PLACE_MM


def angle_dimension(c, feature, angle_deg):
    """The name of the dimension of a feature that holds an angle."""
    from .shape_parametric import short_dimension
    display = com_get(feature, 'GetFirstDisplayDimension')
    while display is not None:
        dimension = com_get(display, 'GetDimension2', 0)
        if abs(float(com_get(dimension, 'SystemValue')) - math.radians(angle_deg)) < 1e-6:
            return short_dimension(dimension)
        display = com_get(feature, 'GetNextDisplayDimension', display)
    c.require(False, 'The pattern has no dimension for its angle', 'NATIVE_ANGLE_UNAVAILABLE')


# ---------------------------------------------------------------------------------------------
# Revolved outlines
# ---------------------------------------------------------------------------------------------

def profile_sketch(c, plan, what):
    sketch = c.a._find_feature(c.doc, plan['profile'])
    c.require(sketch is not None, f"The outline {plan['profile']} has no native sketch", f'{what}_PROFILE_MISSING')
    return sketch


def build_revolve(c, spec):
    """The outline turned about a reference axis through a line of its own (<name>_AxisLine, <name>_Axis)."""
    from . import revolve_checked
    from .sweep_checked import inside
    doc, name, plan = c.doc, spec['id'], spec['freeform']
    c.stage = 'native_revolve'
    sketch = profile_sketch(c, plan, 'REVOLVE')
    point, direction = np.asarray(plan['point']), np.asarray(plan['direction'])
    line = line_sketch(c, name + '_AxisLine', point, point + 10 * direction)
    axis = revolve_checked.axis_through_line(line, name + '_Axis', doc)
    c.support.append(name + '_Axis')
    before, angle, attempts = c.body_names(), plan['angle'], []
    # A point of the profile half way round lies in the body, the same point opposite in what the turn leaves out.
    half = [moved(turn(point, direction, math.radians(angle / 2 + over)), [plan['interior']])[0] for over in (0, 180)]
    whole = abs(angle) > 359.9
    feature = bodies = None
    for reverse in ((False,) if whole else (False, True)):
        try:
            feature = revolve_checked.build_revolve(doc, 'boss', sketch, axis, abs(angle), reverse=reverse)
        except LookupError as exc:
            raise ProgramError('REVOLVE_SELECTION_FAILED', f'Cannot select {exc}', component=name, stage=c.stage) from None
        record = {'reverse': reverse}
        attempts.append(record)
        if feature is None:
            record['reason'] = 'NO_FEATURE'
            continue
        bodies = new_bodies(c, before)
        volume = mass(bodies)[0]
        record.update(bodies=len(bodies), volume_mm3=round(volume, 4))
        if len(bodies) != plan['outer_loops']:
            record['reason'] = 'BODY_COUNT'
        elif not within(volume, plan['volume_mm3']):
            record['reason'] = 'VOLUME'
        elif not whole:
            states = inside([[float(v) for v in p] for p in half], bodies, doc)
            if states[0] is False or states[1] is True:
                record['reason'] = 'WRONG_WAY'
        if 'reason' not in record:
            break
        drop(c, feature, before)
        feature = None
    if feature is None:
        raise ProgramError('REVOLVE_FAILED', f"revolve {name}: SolidWorks made no revolve of {plan['profile']} as planned ("
                           + ', '.join(str(item.get('reason')) for item in attempts) + ')', component=name, stage=c.stage,
                           attempts=attempts, planned_volume_mm3=round(plan['volume_mm3'], 4))
    keep(c, spec, feature, bodies, [plan['profile']], revolve={'angle_deg': angle, 'attempts': attempts})


# ---------------------------------------------------------------------------------------------
# Sweeps
# ---------------------------------------------------------------------------------------------

def curve_points(c, component):
    """The points (mm) of the spline of a native 3D sketch."""
    feature = c.a._find_feature(c.doc, component)
    c.require(feature is not None, f'The curve {component} has no native sketch', 'SWEEP_PATH_MISSING')
    segments = list(com_get(typed(com_get(feature, 'GetSpecificFeature2'), 'ISketch'), 'GetSketchSegments') or [])
    c.require(len(segments) == 1, f'The curve {component} has {len(segments)} segments', 'SWEEP_PATH_MISSING')
    spline = typed(segments[0], 'ISketchSpline')
    points = [] if spline is None else list(com_get(spline, 'GetPoints2') or [])
    c.require(len(points) > 1, f'The curve {component} gives no points', 'SWEEP_PATH_MISSING')
    return [tuple(float(com_get(p, axis)) * 1000. for axis in 'XYZ') for p in points]


def build_sweep(c, spec):
    from . import sweep_checked
    doc, name, plan = c.doc, spec['id'], spec['freeform']
    c.stage = 'native_sweep'
    sketch = profile_sketch(c, plan, 'SWEEP')
    if plan.get('host'):
        # A curve on a surface ends a few hundredths beside the plane its section was drawn on by the draft.
        from ..shape_sweeps import start_on_plane
        points = start_on_plane(curve_points(c, plan['path']), plan['start_plane'])
        path = _spline_sketch(c, name + '_Path', points, False)
    else:
        path = c.a._find_feature(doc, plan['path'])
        c.require(path is not None, f"The curve {plan['path']} has no native sketch", 'SWEEP_PATH_MISSING')
    before = c.body_names()
    try:
        feature, _ = sweep_checked.build_sweep(doc, 'boss', path, profile=sketch, path_alignment=sweep_checked.MINIMUM_TWIST)
    except sweep_checked.SweepSelectionError as exc:
        raise ProgramError('SWEEP_SELECTION_FAILED', f'Cannot select {exc}', component=name, stage=c.stage) from None
    if feature is None:
        tight = plan.get('tightest') or {}
        near = (f"; its tightest bend has a radius of {tight['radius_mm']:.4g} mm and the outline reaches "
                f"{tight['reach_mm']:.4g} mm toward the inside there" if tight else '')
        raise ProgramError('SWEEP_FAILED', f"sweep {name}: SolidWorks carries {plan['profile']} not along {plan['path']}"
                           f"{near}", component=name, stage=c.stage, outline=plan['profile'], path=plan['path'])
    bodies = new_bodies(c, before)
    volume = mass(bodies)[0]
    planned = plan.get('volume_mm3')
    c.require(len(bodies) == plan['outer_loops'], f"The sweep made {len(bodies)} bodies, {plan['outer_loops']} planned",
              'SWEEP_BODY_COUNT', bodies=len(bodies), planned=plan['outer_loops'])
    c.require(planned is None or within(volume, planned, SPATIAL_SHARE if plan['spatial'] else VOLUME_SHARE),
              f"The sweep holds {volume:.4g} mm3, the outline along {plan['path']} makes {planned or 0:.4g}", 'SWEEP_OFF_PATH',
              volume_mm3=round(volume, 4), planned_mm3=None if planned is None else round(planned, 4))
    keep(c, spec, feature, bodies, [plan['profile']], sweep={'path': plan['path'], 'volume_mm3': round(volume, 4)})


# ---------------------------------------------------------------------------------------------
# Lofts through outlines
# ---------------------------------------------------------------------------------------------

LOFT_SHARE = .03             # ... of a smooth loft, whose surface between the sections SolidWorks chooses


def build_loft(c, spec):
    """A loft through the sketches of outlines, every section picked at the start of its first segment."""
    from ..shape_sheets import match_shifts
    from .shape_sheets import edge_polylines
    name, plan = spec['id'], spec['freeform']
    c.stage = 'native_loft'
    sections = [profile_sketch(c, {'profile': key}, 'LOFT') for key in plan['profiles']]
    metres = [[[v / 1000. for v in p] for p in corners] for corners in plan['corners']]
    before = c.body_names()
    c.loft_vertex0 = {key: corners[0] for key, corners in zip(plan['profiles'], metres)}
    c.loft_sections = dict(zip(plan['profiles'], metres))
    try:
        feature = c.loft(sections, tangency=False)
    finally:
        c.loft_vertex0 = c.loft_sections = None
    if feature is None:
        raise ProgramError('LOFT_FAILED', f"loft {name}: SolidWorks makes no body through {', '.join(plan['profiles'])}: "
                           'neighbouring sections may cross, or a side turns back on itself', component=name, stage=c.stage,
                           outlines=plan['profiles'])
    bodies = new_bodies(c, before)
    volume, planned = mass(bodies)[0], plan['volume_mm3']
    shifts = match_shifts(edge_polylines(bodies), plan['corners']) if len(plan['corners'][0]) > 2 else []
    if shifts:
        one = shifts[0]
        raise ProgramError('SECTION_MATCH_SHIFTED', f"loft {name}: SolidWorks joined corner {one['corners'][0]} of section "
                           f"{one['sections'][0]} with corner {one['corners'][1]} of section {one['sections'][1]}: the body "
                           'twists there, away from the draft. Put another section between them', component=name, stage=c.stage,
                           shifts=shifts[:8])
    c.require(len(bodies) == 1, f'The loft made {len(bodies)} bodies', 'LOFT_BODY_COUNT', bodies=len(bodies))
    c.require(within(volume, planned, LOFT_SHARE if len(sections) > 2 else VOLUME_SHARE),
              f'The loft holds {volume:.4g} mm3, the sections make {planned:.4g}', 'LOFT_OFF_SECTIONS',
              volume_mm3=round(volume, 4), planned_mm3=round(planned, 4))
    keep(c, spec, feature, bodies, plan['profiles'], loft={'sections': len(sections), 'volume_mm3': round(volume, 4)})


# ---------------------------------------------------------------------------------------------
# Scale
# ---------------------------------------------------------------------------------------------

def build_scale(c, spec):
    """A scale about the model origin, moved on when the point that stays lies elsewhere."""
    doc, name, plan = c.doc, spec['id'], spec['freeform']
    c.stage = 'native_scale'
    source = c.components.get(plan['source']) or {}
    names = seed_bodies(c, spec)
    untouched = c.body_names() - set(names)
    volume, centre = mass([c.a._find_body(doc, body) for body in names])
    order = [mass([c.a._find_body(doc, body)])[1] for body in names]
    factors, shift = plan['factors'], np.asarray(plan['shift'], float)
    away = float(np.abs(shift).max()) > 1e-7
    select_bodies(c, names, 0)
    manager = typed(doc.FeatureManager, 'IFeatureManager')
    uniform = max(factors) - min(factors) < 1e-12
    feature = manager.InsertScale(1, uniform, *factors)
    c.require(feature is not None, f"SolidWorks makes no scale of {plan['source']}", 'SCALE_NATIVE_FAILED', factors=factors)
    if away:
        feature.Name = name + '_Scaled'
        c.feature_refs[name + '_Scaled'] = persist(doc, feature)
        scaled = [str(com_get(body, 'Name')) for body in new_bodies(c, untouched)]
        feature = move_bodies(c, scaled, {'shift': [float(v) for v in shift]}, False)
        c.require(feature is not None, 'SolidWorks does not move the scaled body', 'SCALE_NATIVE_FAILED')
    bodies = new_bodies(c, untouched)
    c.require(len(bodies) == len(names), f'The scale made {len(bodies)} bodies of {len(names)}', 'SCALE_NATIVE_FAILED')
    wanted = volume * math.prod(factors)
    found, middle = mass(bodies)
    off = math.dist(middle, np.asarray(factors) * centre + shift)
    c.require(abs(found - wanted) <= 1e-3 * wanted + 1e-3 and off <= PLACE_MM + 1e-4 * math.dist(middle, (0, 0, 0)),
              f'The scaled body holds {found:.6g} mm3 for {wanted:.6g} and stands {off:.4g} mm off its place',
              'SCALE_OFF_PLAN', volume_mm3=round(found, 4), planned_mm3=round(wanted, 4), off_mm=round(off, 5))
    # In the order of the bodies before.
    middles = [mass([body])[1] for body in bodies]
    placed = []
    for at in order:
        goal = np.asarray(factors) * at + shift
        nearest = min(range(len(bodies)), key=lambda i: math.dist(middles[i], goal) if i not in placed else math.inf)
        placed.append(nearest)
    keep(c, spec, feature, [bodies[i] for i in placed], [plan['source']], scale=list(factors),
         **({'output': source['output']} if source.get('output') else {}))
