"""Mates through SolidWorks: every mate is created, checked and rolled back
when it fails, the way the best of the reviewed projects does it.

    create   IAssemblyDoc.CreateMateData(type) -> typed I*MateFeatureData: EntitiesToMate (features of the components
             from IComponent2.FeatureByName, or the components of a lock), MateAlignment, Distance / Angle with
             FlipDimension -> IAssemblyDoc.CreateMate, EditRebuild3
    check    the type of the new mate (IMate2.Type) and its error code (47 swFeatureErrorMateIlldefined for one that
             contradicts another), the solve state of its components (4 over defined, 5 no solution), the
             geometric intent measured on the
             part features carried by the component transforms (mate_rules.measure), and the mates made before it
             (a later mate may turn a component over without an error: probe p20)
    roll back the failing mate is selected and deleted (DeleteSelection2), the rebuild clears the errors it caused

A distance that solved to the other side of a plane is flipped once through ModifyDefinition (FlipDimension).
Probed on SW2026 SP2.1, 12.12.2026, %TEMP%\\sw-mcp-asm\\probes p18-p20 (mate_rules has the findings). Inside
command_scope with the FeatureManager tree and the graphics of the window switched off (com_utils.build_scope) a
mate took 200-360 ms instead of 0.6-1.1 s (CreateMate 30 ms instead of 0.2-0.4 s, the rebuild 5 ms instead of
0.1 s, the rename 1 ms instead of 0.1 s; probe p25); the geometry of part features is read once per batch (cache).
"""

from __future__ import annotations

import math
import time

from ..shape_program import ProgramError
from .assembly_reading import CONSTRAINED, transform_array, tree_order
from .assembly_transforms import placement, same_placement
from .com_utils import array_r8, build_scope, com_get, read_scope, typed
from .mate_rules import (ALIGNED_TYPES, ALIGNMENTS, DEFAULT_PLANES, ENTITY_TYPES, INTERFACES, NATIVE_TYPES,
                         TYPE_NAMES, MateError, check_align, check_limits, check_value, meets, measure, measure_width,
                         native_feature, placed, roles, rounded_measure, width_roles)

ALIGNMENT_NAMES = {0: 'aligned', 1: 'anti_aligned', 2: 'closest'}
FEATURE_ENTITIES = {'RefPlane': 'plane', 'RefAxis': 'axis', 'CoordSys': 'coordinate_system', 'RefPoint': 'point'}
EXPECTED_FEATURES = {'plane': 'RefPlane', 'axis': 'RefAxis', 'coordinate_system': 'CoordSys', 'point': 'RefPoint'}
WIDTH_CENTRED = 0           # swMateWidthOptions_e.swMateWidth_Centered (probe as4a)
MOTIONS = ('move_x', 'move_y', 'move_z', 'turn_x', 'turn_y', 'turn_z')


def _error_name(code):
    from .feature_health import error_name
    return error_name(code) if code else None


def _model(doc):
    return typed(doc, 'IModelDoc2') or doc


def _as(obj, interface):
    """The typed wrapper of a COM object, or the object itself (late bound, or a test double)."""
    return typed(obj, interface) or obj


def _assembly(doc=None):
    from .build_assembly import _assembly as assembly
    return assembly(doc)


def _component(doc, target):
    if target is None:
        return None
    if isinstance(target, str):
        found = (typed(doc, 'IAssemblyDoc') or doc).GetComponentByName(target)
        return (typed(found, 'IComponent2') or found) if found is not None else None
    return typed(target, 'IComponent2') or target


def _name(item):
    return str(com_get(item, 'Name2', default='') or '')


def _feature_in(component, feature_name, automation=None):
    """The feature of a component in the assembly context, or None; a default plane falls back to the first three
    planes of the part when SolidWorks names them in another language."""
    found = component.FeatureByName(feature_name)
    if found is not None:
        return typed(found, 'IFeature') or found
    local = {value: key for key, value in DEFAULT_PLANES.items()}.get(feature_name)
    if local is None or automation is None:
        return None
    from .com_utils import standard_plane_features
    part = com_get(component, 'GetModelDoc2', default=None)
    planes = standard_plane_features(automation, part) if part is not None else {}
    native = planes.get(local)
    if native is None:
        return None
    found = component.FeatureByName(str(com_get(native, 'Name')))
    return (typed(found, 'IFeature') or found) if found is not None else None


def _part_feature(component, feature_name):
    model = com_get(component, 'GetModelDoc2', default=None)
    if model is None:
        return None, None
    owner = typed(model, 'IPartDoc') if int(com_get(model, 'GetType', default=1) or 1) == 1 else \
        typed(model, 'IAssemblyDoc')
    found = (owner or model).FeatureByName(feature_name)
    return model, (typed(found, 'IFeature') or found) if found is not None else None


def part_geometry(component, role, feature_name):
    """The geometry of a named feature of the part of a component, in part mm (mate_rules geometry), or None."""
    model, feature = _part_feature(component, feature_name)
    if model is None:
        return None
    if role == 'coordinate_system':
        extension = typed(com_get(model, 'Extension'), 'IModelDocExtension') or com_get(model, 'Extension')
        transform = extension.GetCoordinateSystemTransformByName(feature_name)
        if transform is None:
            return None
        data = [float(v) for v in (typed(transform, 'IMathTransform') or transform).ArrayData]
        return {'kind': role, 'origin': [v * 1000. for v in data[9:12]], 'x_axis': data[0:3], 'z_axis': data[6:9]}
    if feature is None:
        return None
    specific = com_get(feature, 'GetSpecificFeature2', default=None)
    if role == 'point':
        # 6.46.0rc48: IRefPoint.GetRefPoint gives an IMathPoint in part metres (probe as4a).
        data = [float(v) for v in _as(_as(specific, 'IRefPoint').GetRefPoint(), 'IMathPoint').ArrayData]
        return {'kind': role, 'point': [v * 1000. for v in data[:3]]}
    if role == 'plane':
        data = [float(v) for v in _as(com_get(_as(specific, 'IRefPlane'), 'Transform'), 'IMathTransform').ArrayData]
        return {'kind': role, 'point': [v * 1000. for v in data[9:12]], 'normal': data[6:9]}
    params = [float(v) for v in _as(specific, 'IRefAxis').GetRefAxisParams()]
    direction = [b - a for a, b in zip(params[0:3], params[3:6])]
    length = math.sqrt(sum(v * v for v in direction)) or 1.
    return {'kind': 'axis', 'point': [v * 1000. for v in params[0:3]], 'direction': [v / length for v in direction]}


def entity_geometry(component, role, feature_name, cache=None):
    """The geometry of a named feature of a component in assembly coordinates, or None. cache ({}) keeps the part
    geometry by part file, role and feature for a batch of mates (a part does not change while they are made)."""
    if cache is None:
        geometry = part_geometry(component, role, feature_name)
    else:
        key = (str(com_get(component, 'GetPathName', default='') or '').lower(), role, feature_name)
        if key not in cache:
            cache[key] = part_geometry(component, role, feature_name)
        geometry = cache[key]
    return None if geometry is None else placed(geometry, transform_array(component))


def _entity_kind(component, name, automation=None):
    """'plane', 'axis', 'port' or 'coordinate_system' of a named feature of a component (None when missing)."""
    feature = _feature_in(component, native_feature('plane', name, 'plane'), automation)
    if feature is None:
        return None
    kind = FEATURE_ENTITIES.get(str(com_get(feature, 'GetTypeName2', default='') or ''))
    if kind == 'coordinate_system' and _feature_in(component, name + '_Axis') is not None and \
            _feature_in(component, name + '_Plane') is not None:
        return 'port'
    return kind


def _resolve(automation, doc, kind, side, label):
    """{component (IComponent2), name, entity, role-free feature name, feature} of one side of a mate spec."""
    component = _component(doc, side.get('component'))
    if component is None:
        raise MateError('COMPONENT_NOT_FOUND', f"{label}: no component named {side.get('component')!r}",
                        side=label)
    entity = side.get('entity')
    if kind == 'lock':
        return {'component': component, 'name': _name(component), 'entity': 'component'}
    name = side.get('name')
    if not isinstance(name, str) or not name:
        raise MateError('INVALID_MATE', f'{label}: a mate addresses a named plane, axis, port or point of a component')
    if entity is None:
        entity = _entity_kind(component, name, automation)
        if entity is None:
            raise MateError('ENTITY_NOT_FOUND', f"{label}: {_name(component)} has no plane, axis, port or point "
                            f'named {name!r}', component=_name(component), entity=name)
    return {'component': component, 'name': name, 'entity': entity}


def _resolved_sides(automation, doc, kind, spec):
    """[(resolved side, role)] of a mate spec: a and b, or for a width (6.46.0rc48) a = [plane, plane] of the
    component with the width and b = [plane, plane] of the tab, each pair of one component."""
    if kind == 'width':
        groups = []
        for label in ('a', 'b'):
            pair = spec.get(label)
            if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                raise MateError('INVALID_MATE', f'width: {label} is two planes of one component')
            groups.append([_resolve(automation, doc, kind, side or {}, f'{label}{index + 1}')
                           for index, side in enumerate(pair)])
            if _name(groups[-1][0]['component']) != _name(groups[-1][1]['component']):
                raise MateError('INVALID_MATE', f'width: the two planes of {label} belong to one component')
        if _name(groups[0][0]['component']) == _name(groups[1][0]['component']):
            raise MateError('INVALID_MATE', 'a mate ties two different components')
        sides = groups[0] + groups[1]
        return list(zip(sides, width_roles([side['entity'] for side in sides])))
    a = _resolve(automation, doc, kind, spec.get('a') or {}, 'a')
    b = _resolve(automation, doc, kind, spec.get('b') or {}, 'b')
    if _name(a['component']) == _name(b['component']):
        raise MateError('INVALID_MATE', 'a mate ties two different components')
    return list(zip((a, b), roles(kind, a['entity'], b['entity'])))


def _errors(automation, doc):
    """{mate name: (code, warning)} of every mate of the assembly (one tree walk)."""
    return {name: (int((error or (0,))[0] or 0), bool((error or (0, 0))[1]))
            for name, _, error in tree_order(automation, doc)[1]}


def _delete(doc, feature):
    model = _model(doc)
    model.ClearSelection2(True)
    selected = bool(feature.Select2(False, 0))
    extension = typed(com_get(model, 'Extension'), 'IModelDocExtension') or com_get(model, 'Extension')
    deleted = bool(extension.DeleteSelection2(0)) if selected else False
    model.ClearSelection2(True)
    model.EditRebuild3()
    return deleted


def delete_mate(doc, name):
    """Delete the mate named name: True when it is gone."""
    found = (typed(doc, 'IAssemblyDoc') or doc).FeatureByName(name)
    if found is None:
        return True
    _delete(doc, typed(found, 'IFeature') or found)
    return (typed(doc, 'IAssemblyDoc') or doc).FeatureByName(name) is None


def _measure_spec(doc, made, cache=None):
    """The measure of a made mate (its resolved sides, kind, value) on the current placement."""
    if made['kind'] == 'lock':
        return {'distance_mm': 0., 'angle_deg': 0., 'aligned': None}
    if made['kind'] == 'width':
        geometry = [entity_geometry(_component(doc, side['component']), side['role'], side['feature'], cache)
                    for side in (made['a'], made['a2'], made['b'], made['b2'])]
        return None if None in geometry else measure_width(geometry[:2], geometry[2:])
    ga = entity_geometry(_component(doc, made['a']['component']), made['a']['role'], made['a']['feature'], cache)
    gb = entity_geometry(_component(doc, made['b']['component']), made['b']['role'], made['b']['feature'], cache)
    if ga is None or gb is None:
        return None
    return measure(made['kind'], ga, gb, made.get('value'))


def check_made(automation, doc, made, errors=None, cache=None):
    """(holds, reason, measure, error) of a mate made earlier: its error code and its intent now."""
    errors = errors if errors is not None else _errors(automation, doc)
    code, warning = errors.get(made['native'], (None, False))
    if code is None:
        return False, 'MISSING', None, None
    if code and not warning:
        return False, 'ERROR', None, (code, warning)
    measured = _measure_spec(doc, made, cache)
    if measured is None:
        return False, 'ENTITY_NOT_FOUND', None, (code, warning)
    holds, reason = meets(made['kind'], measured, made.get('align'))
    return holds, reason, measured, (code, warning)


def prepared(automation, doc, spec, stage=lambda label: None):
    """The checked parts of a mate spec: {kind, name, native, value, limits, align, reverse, features, sides}; a
    MateError before any change."""
    kind, name = spec.get('kind'), spec.get('name')
    if kind not in NATIVE_TYPES:
        raise MateError('INVALID_MATE', f'kind is one of {", ".join(NATIVE_TYPES)}')
    resolved = _resolved_sides(automation, doc, kind, spec)
    found_roles = [role for _, role in resolved]
    value = check_value(kind, spec.get('value'), tuple(found_roles)) if kind != 'width' else None
    limits = check_limits(kind, value, spec.get('min'), spec.get('max'))
    align = check_align(kind, spec.get('align'))
    if name is not None and (not isinstance(name, str) or not name.strip() or len(name) > 80 or
                             any(c in name for c in '@/\\"')):
        raise MateError('INVALID_MATE', 'name is 1-80 characters without @ / \\ "')
    if name and (typed(doc, 'IAssemblyDoc') or doc).FeatureByName(name) is not None:
        raise MateError('NAME_TAKEN', f'a feature named {name!r} exists', name=name)
    stage('name')
    features = []
    sides = []
    for side, role in resolved:
        if role == 'component':
            features.append(side['component'])
            sides.append({'component': _name(side['component']), 'role': role})
            continue
        feature_name = native_feature(side['entity'], side['name'], role) if side['entity'] in (
            'plane', 'port') else side['name']
        feature = _feature_in(side['component'], feature_name, automation)
        if feature is None or (side['entity'] == 'port' and role != 'coordinate_system' and
                               _feature_in(side['component'], side['name']) is None):
            raise MateError('ENTITY_NOT_FOUND', f"{_name(side['component'])} has no {side['entity']} "
                            f"{side['name']!r} (feature {feature_name!r})", component=_name(side['component']),
                            entity=side['name'])
        native_type = str(com_get(feature, 'GetTypeName2', default='') or '')
        expected = EXPECTED_FEATURES[role]
        if native_type != expected:
            raise MateError('ENTITY_KIND_MISMATCH', f"{feature_name!r} of {_name(side['component'])} is a "
                            f'{native_type}, not a {role}', component=_name(side['component']),
                            entity=side['name'], feature_type=native_type)
        features.append(feature)
        sides.append({'component': _name(side['component']), 'entity': side['entity'], 'name': side['name'],
                      'role': role, 'feature': str(com_get(feature, 'Name', default=feature_name) or
                                                   feature_name)})
    return {'kind': kind, 'name': name, 'native': NATIVE_TYPES[kind], 'value': value, 'limits': limits,
            'align': align, 'reverse': bool(spec.get('reverse')), 'features': features, 'sides': sides}


def mate_data(doc, item):
    """The mate feature data of SolidWorks for a prepared mate."""
    import pythoncom
    from win32com.client import VARIANT
    assembly = typed(doc, 'IAssemblyDoc') or doc
    native, value, limits, features = item['native'], item['value'], item['limits'], item['features']
    data = _as(assembly.CreateMateData(native), INTERFACES[native])
    if native == NATIVE_TYPES['width']:
        # 6.46.0rc48, probe as4a: the planes of the width on WidthSelection, those of the tab on TabSelection, centred.
        data.WidthSelection = VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_DISPATCH, features[:2])
        data.TabSelection = VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_DISPATCH, features[2:])
        data.ConstraintType = WIDTH_CENTRED
    else:
        data.EntitiesToMate = VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_DISPATCH, features)
    if native in ALIGNED_TYPES:
        data.MateAlignment = ALIGNMENTS[item['align']]
    if native == 5:
        data.Distance = abs(value) / 1000.
        data.FlipDimension = False
        if limits:
            # A limit mate (probe as4a: LimitDistance1, solved at its distance; the range bounds dragging).
            data.MinimumDistance, data.MaximumDistance = limits[0] / 1000., limits[1] / 1000.
    elif native == 6:
        data.Angle = math.radians(value)
        data.FlipDimension = False
        if limits:
            data.MinimumAngle, data.MaximumAngle = math.radians(limits[0]), math.radians(limits[1])
    elif native == NATIVE_TYPES['gear']:
        set_gear(data, value, item['reverse'])
    return data


def made_entry(item):
    """What the record of the assembly keeps of a mate (its native name is added once it is made)."""
    sides, kind = item['sides'], item['kind']
    made = {'kind': kind, 'a': sides[0], 'b': sides[2] if kind == 'width' else sides[1], 'value': item['value'],
            'align': item['align']}
    if kind == 'width':
        made.update(a2=sides[1], b2=sides[3])
    if item['limits']:
        made['limits'] = list(item['limits'])
    return made


def other_side(made, measured):
    """Whether a distance solved to the other side of its plane."""
    value = made.get('value')
    return made['kind'] == 'distance' and bool(measured) and measured.get('signed_mm') is not None and \
        abs(measured['signed_mm'] + value) <= max(1e-3, abs(value) * 1e-6)


def flip(doc, feature):
    """Turn a distance to the other side (FlipDimension decides the side from either start: probe p19)."""
    definition = _as(com_get(feature, 'GetDefinition'), 'IDistanceMateFeatureData')
    definition.FlipDimension = not definition.FlipDimension
    feature.ModifyDefinition(definition, doc, None)


def rename(feature, made, name):
    """Give a mate that holds the name of the program."""
    if name and made['native'] != name:
        feature.Name = name
        made['native'] = str(com_get(feature, 'Name', default='') or '')
    made['name'] = name or made['native']


def create_mate(automation, doc, spec, guard=(), cache=None):
    """Make one mate and keep it only when it holds. spec: {kind, a, b, value=None, align=None, name=None} where a and
    b are {component (SolidWorks name or IComponent2), name (feature: plane, axis or port), entity=None ('plane',
    'axis', 'port'; read from the part when None)}; a lock takes {component} sides. guard: mates made before (the
    'made' entries of earlier answers) that must still hold afterwards; cache: entity_geometry's, for a batch.

    {ok, mate, kind, native, entities, error_code, solved, measured, constrained, made} or {ok: False, reason:
    MATE_FAILED, cause, error_code, error_name, measured, removed} (the mate is deleted again), or a refusal before
    any change (INVALID_MATE, COMPONENT_NOT_FOUND, ENTITY_NOT_FOUND, NAME_TAKEN)."""
    clock = [time.perf_counter()]
    timing = {}

    def stage(label):
        now = time.perf_counter()
        timing[label] = round((now - clock[0]) * 1000)
        clock[0] = now
    try:
        item = prepared(automation, doc, spec, stage)
    except MateError as exc:
        return {'ok': False, 'reason': exc.code, 'message': str(exc), **exc.details, 'part_changed': False}
    stage('resolve')
    kind, name, native, sides = item['kind'], item['name'], item['native'], item['sides']
    limits = item['limits']
    assembly = typed(doc, 'IAssemblyDoc') or doc
    model = _model(doc)
    data = mate_data(doc, item)
    started = time.perf_counter()
    raw = assembly.CreateMate(data)
    stage('create')
    model.EditRebuild3()
    stage('rebuild')
    made = made_entry(item)
    base = {'mate': name, 'kind': kind, 'native_type': TYPE_NAMES.get(native), 'entities': sides,
            **({'limits': list(limits)} if limits else {})}
    if raw is None:
        return {'ok': False, 'reason': 'MATE_FAILED', 'cause': 'NOT_CREATED', **base, 'removed': False,
                'message': 'SolidWorks made no mate of these entities', 'part_changed': False}
    feature = typed(raw, 'IFeature') or raw
    made['native'] = str(com_get(feature, 'Name', default='') or '')
    code, warning = _code(feature)
    holds, cause, measured, flipped = _check_new(automation, doc, made, code, warning, cache)
    solved_type = _mate_type(feature)
    if solved_type is not None and solved_type != native:
        holds, cause = False, 'TYPE'
    stage('check')
    if not holds and cause == 'DISTANCE' and other_side(made, measured):
        flip(doc, feature)
        model.EditRebuild3()
        code, warning = _code(feature)
        holds, cause, measured, flipped = _check_new(automation, doc, made, code, warning, cache)
        flipped = True
    broken = []
    if holds:
        errors = _errors(automation, doc)
        for earlier in guard or ():
            ok, reason, _, _ = check_made(automation, doc, earlier, errors, cache)
            if not ok:
                broken.append({'mate': earlier.get('name') or earlier['native'], 'cause': reason})
        if broken:
            holds, cause = False, 'BREAKS_MATE'
        stage('guard')
    states = {item['component']: _constrained(_component(doc, item['component'])) for item in sides}
    answer = {**base, 'error_code': code, 'error_name': _error_name(code), 'warning': warning,
              'measured': rounded_measure(measured) if measured else None, 'constrained': states,
              'elapsed_ms': round((time.perf_counter() - started) * 1000)}
    if not holds:
        removed = _delete(doc, feature)
        gone = removed and (typed(doc, 'IAssemblyDoc') or doc).FeatureByName(made['native']) is None
        return {'ok': False, 'reason': 'MATE_FAILED', 'cause': cause, **answer,
                **({'broken': broken} if broken else {}),
                'removed': gone, 'part_changed': not gone,
                'message': {'ERROR': f"SolidWorks solved the mate with error {code} ({_error_name(code)})",
                            'OVER_DEFINED': 'a component became over defined or has no solution',
                            'DISTANCE': 'the solved placement is off the asked distance',
                            'ANGLE': 'the solved placement is off the asked angle',
                            'ALIGNMENT': 'the solved directions do not point the asked way',
                            'BREAKS_MATE': 'it turned an earlier mate off its intent',
                            'TYPE': f'SolidWorks made a mate of another type ({TYPE_NAMES.get(solved_type)})',
                            'ENTITY_NOT_FOUND': 'its entities could not be measured'}.get(cause, cause)}
    rename(feature, made, name)
    stage('rename')
    return {'ok': True, **answer, 'mate': made['native'], 'solved': True, **({'flipped': True} if flipped else {}),
            'made': made, 'timing_ms': timing, 'part_changed': True}


def set_gear(data, ratio, same_way):
    """The ratio and the sense of a gear mate. Probed on SW2026 SP2.1 (27.12.2026):
    numerator 1 and denominator 2 turn b half as far as a, although the pair reads back as 2 and 1; Reverse False turns b
    against a whichever way their axes point. The mate shows only when a mate drives one of the sides: a component moved
    by its transform or dragged leaves the other where it is."""
    from fractions import Fraction
    share = Fraction(ratio).limit_denominator(1000)
    data.GearRatioNumerator, data.GearRatioDenominator = float(share.numerator), float(share.denominator)
    data.Reverse = bool(same_way)


def _mate_type(feature):
    """swMateType_e of a mate feature (IMate2.Type), None when unreadable."""
    from .script_helpers import cast
    try:
        specific = com_get(feature, 'GetSpecificFeature2', default=None)
        mate = (cast(specific, 'IMate2') or specific) if specific is not None else None
        value = com_get(mate, 'Type', default=None) if mate is not None else None
        return int(value) if value is not None else None
    except Exception:
        return None


def _code(feature):
    got = typed(feature, 'IFeature').GetErrorCode2() if typed(feature, 'IFeature') is not None else \
        feature.GetErrorCode2()
    code, warning = (got if isinstance(got, (tuple, list)) else (got, False))[:2]
    return int(code or 0), bool(warning)


def _constrained(component):
    try:
        return CONSTRAINED.get(int(com_get(component, 'GetConstrainedStatus')), 'unknown')
    except Exception:
        return 'unknown'


def _check_new(automation, doc, made, code, warning, cache=None):
    """(holds, cause, measure, flipped=False) of a mate just made."""
    if code and not warning:
        return False, 'ERROR', None, False
    for side in (made['a'], made['b']):
        if _constrained(_component(doc, side['component'])) in ('over_defined', 'no_solution'):
            return False, 'OVER_DEFINED', None, False
    measured = _measure_spec(doc, made, cache)
    if measured is None:
        return False, 'ENTITY_NOT_FOUND', None, False
    holds, reason = meets(made['kind'], measured, made.get('align'))
    return holds, reason, measured, False


# ---------------------------------------------------------------------------------------------
# Reading mates
# ---------------------------------------------------------------------------------------------

def mate_record(doc, name, error=None):
    """{name, kind, native_type, alignment, components, entities [{component, type, point_mm, direction}], value,
    error, warning} of the mate named name."""
    from .script_helpers import cast
    found = (typed(doc, 'IAssemblyDoc') or doc).FeatureByName(name)
    feature = cast(found, 'IFeature') or found
    record = {'name': name, 'native_type': str(com_get(feature, 'GetTypeName2', default='') or '')}
    if error is not None and error[0]:
        record.update(error=error[0], error_name=_error_name(error[0]), warning=bool(error[1]))
    try:
        specific = com_get(feature, 'GetSpecificFeature2')
        mate = cast(specific, 'IMate2') or specific
        kind = int(com_get(mate, 'Type'))
        record['kind'] = TYPE_NAMES.get(kind, str(kind))
        record['alignment'] = ALIGNMENT_NAMES.get(int(com_get(mate, 'Alignment', default=2)), 'closest')
        entities = []
        for index in range(int(com_get(mate, 'GetMateEntityCount'))):
            entity = _as(mate.MateEntity(index), 'IMateEntity2')
            reference = com_get(entity, 'ReferenceComponent', default=None)
            entry = {'component': _name(typed(reference, 'IComponent2') or reference) if reference is not None
                     else None,
                     'type': ENTITY_TYPES.get(int(com_get(entity, 'ReferenceType2', default=0)), 'other')}
            params = [float(v) for v in list(com_get(entity, 'EntityParams', default=None) or [])]
            if len(params) >= 6 and entry['type'] in ('plane', 'axis', 'coordinate_system'):
                entry['point_mm'] = [round(v * 1000., 6) for v in params[0:3]]
                entry['direction'] = [round(v, 9) for v in params[3:6]]
            entities.append(entry)
        record['components'] = [item['component'] for item in entities]
        record['entities'] = entities
        if kind == 5:
            definition = _as(com_get(feature, 'GetDefinition'), 'IDistanceMateFeatureData')
            record['value_mm'] = round(float(definition.Distance) * 1000., 9)
            record['flipped'] = bool(definition.FlipDimension)
            if bool(com_get(definition, 'IsAdvancedMate', default=False)):
                record['limits_mm'] = [round(float(definition.MinimumDistance) * 1000., 9),
                                       round(float(definition.MaximumDistance) * 1000., 9)]
        elif kind == 6:
            definition = _as(com_get(feature, 'GetDefinition'), 'IAngleMateFeatureData')
            record['value_deg'] = round(math.degrees(float(definition.Angle)), 9)
            record['flipped'] = bool(definition.FlipDimension)
            if bool(com_get(definition, 'IsAdvancedMate', default=False)):
                record['limits_deg'] = [round(math.degrees(float(definition.MinimumAngle)), 9),
                                        round(math.degrees(float(definition.MaximumAngle)), 9)]
        elif kind == NATIVE_TYPES['gear']:
            definition = _as(com_get(feature, 'GetDefinition'), 'IGearMateFeatureData')
            # The pair reads back turned over (set_gear): the turns of the second side in one turn of the first.
            record['ratio'] = round(float(definition.GearRatioDenominator) / float(definition.GearRatioNumerator), 9)
            record['reverse'] = bool(definition.Reverse)
    except Exception as exc:
        record['unreadable'] = str(exc)[:160]
    return record


def read_mates(automation, doc, component=None):
    """mate_record of every mate in tree order, or of those that tie the component named component."""
    with read_scope(automation):
        found = [mate_record(doc, name, error) for name, _, error in tree_order(automation, doc)[1]]
    if component is not None:
        found = [item for item in found if component in (item.get('components') or [])]
    return found


def free_components(records):
    """Components neither fixed nor fully defined (from component records with constrained)."""
    return [record['name'] for record in records
            if record.get('fixed') is False and record.get('constrained') == 'under_defined']


# ---------------------------------------------------------------------------------------------
# Script helpers
# ---------------------------------------------------------------------------------------------

def _side(item, label):
    if isinstance(item, dict):
        return item
    if isinstance(item, (tuple, list)) and len(item) == 2:
        return {'component': item[0] if isinstance(item[0], str) else _name(typed(item[0], 'IComponent2') or item[0]),
                'name': item[1]}
    if isinstance(item, str) and '/' not in item:
        return {'component': item}
    if item is not None and not isinstance(item, str):
        return {'component': _name(typed(item, 'IComponent2') or item)}
    raise ValueError(f'{label} is (component, feature name) or, for a lock, a component')


def mate(kind, a, b, value=None, align=None, name=None, doc=None, min=None, max=None):
    """Make one mate and keep it only when SolidWorks solves it as asked (create, check the error code, the solve
    state and the geometric intent, roll back on failure). kind: coincident, concentric, parallel, perpendicular,
    distance (value mm), angle (value degrees), lock, width; a and b: (component, feature name) with a plane (default
    planes 'Front', 'Top', 'Right'), an axis, a port or a point (a reference point, add_point; 6.46.0rc48), or a
    component for a lock; for a width (6.46.0rc48) a = (component, [plane, plane]) the walls and b = (component,
    [plane, plane]) the tab centred between them; min and max (mm or degrees) make a distance or angle a limit mate
    (solved at value). align None (closest), 'aligned' or 'anti_aligned'. {ok, mate, kind, error_code, error_name,
    solved, measured, constrained} or {ok: False, reason, cause, error_code, error_name, removed}."""
    automation, doc = _assembly(doc)
    if kind == 'width':
        pairs = []
        for item, label in ((a, 'a'), (b, 'b')):
            if not isinstance(item, (list, tuple)) or len(item) != 2 or not isinstance(item[1], (list, tuple)) or \
                    len(item[1]) != 2:
                raise ValueError(f'width: {label} is (component, [plane, plane])')
            pairs.append([_side((item[0], plane), label) for plane in item[1]])
        spec = {'kind': kind, 'a': pairs[0], 'b': pairs[1], 'name': name}
    else:
        spec = {'kind': kind, 'a': _side(a, 'a'), 'b': _side(b, 'b'), 'value': value, 'align': align, 'name': name,
                'min': min, 'max': max}
        if kind != 'lock':
            for key in ('a', 'b'):
                if 'name' not in spec[key]:
                    raise ValueError(f'{key} is (component, feature name) for {kind}')
    before = _errors(automation, doc)
    with build_scope(doc):
        answer = create_mate(automation, doc, spec)
    if answer.get('ok'):
        after = _errors(automation, doc)
        worse = [item for item, (code, warning) in after.items()
                 if item != answer['mate'] and code and not warning and before.get(item, (0, False))[0] != code]
        if worse:
            found = (typed(doc, 'IAssemblyDoc') or doc).FeatureByName(answer['mate'])
            removed = _delete(doc, typed(found, 'IFeature') or found) if found is not None else True
            answer = {**answer, 'ok': False, 'reason': 'MATE_FAILED', 'cause': 'BREAKS_MATE', 'broken': worse,
                      'removed': removed, 'solved': False, 'part_changed': not removed}
    answer.pop('made', None)
    return answer


def ref(target, feature_name, doc=None):
    """The feature feature_name (plane, axis, coordinate system; 'Front', 'Top', 'Right' for the default planes) of
    a component in the assembly context (IFeature, a raw CreateMate entity), or None."""
    automation, doc = _assembly(doc)
    component = _component(doc, target)
    if component is None:
        raise ValueError(f'No component named {target!r}')
    return _feature_in(component, native_feature('plane', feature_name, 'plane'), automation)


def mates(component=None, doc=None):
    """The mates of the active assembly in tree order ({name, kind, native_type, alignment, components, entities
    [{component, type, point_mm, direction}], value_mm | value_deg, error (0: none), error_name, warning}), or those
    that tie the component named component."""
    automation, doc = _assembly(doc)
    if component is not None and not isinstance(component, str):
        component = _name(typed(component, 'IComponent2') or component)
    # Error is 0 for a mate without one, as for every other status.
    return [{**item, 'error': item.get('error', 0)} for item in read_mates(automation, doc, component)]


def free_motion(target, step_mm=1.0, step_deg=10.0, doc=None):
    """Which motions the mates leave a component: each of move_x, move_y, move_z (step_mm along an assembly axis)
    and turn_x, turn_y, turn_z (step_deg about an assembly axis through the component origin) is written to
    Transform2 and rebuilt; a motion the solver keeps is free, one it puts back is held, one it turns into another
    placement is coupled. The solver moves the components mated to it as well, so every component that is not fixed
    is put back afterwards and compared (a hub locked to the arm stayed turned by
    10 degrees while restored said true): FREE_MOTION_NOT_RESTORED names what did not go back. {component, fixed,
    constrained, free, held, coupled, moved_together [{component, motions}], restored}."""
    automation, doc = _assembly(doc)
    component = _component(doc, target)
    if component is None:
        raise ValueError(f'No component named {target!r}')
    for value, what in ((step_mm, 'step_mm'), (step_deg, 'step_deg')):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 < value <= 90:
            raise ValueError(f'{what} is above 0 and at most 90')
    start = transform_array(component)
    name = _name(component)
    answer = {'component': name, 'fixed': bool(com_get(component, 'IsFixed', default=False)),
              'constrained': _constrained(component), 'free': [], 'held': [], 'coupled': []}
    others = _loose_components(automation, doc, name)
    home = {label: transform_array(item) for label, item in others.items()}
    carried = {}
    raw = com_get(automation.app, 'GetMathUtility')
    utility = typed(raw, 'IMathUtility') or raw
    model = _model(doc)
    rows = [start[0:3], start[3:6], start[6:9]]
    place = placement(start)

    def write(array):
        component.Transform2 = utility.CreateTransform(array_r8(array))
        model.EditRebuild3()
        return transform_array(component)
    from .assembly_transforms import axis_rotation, multiply, transpose
    with build_scope(doc):
        for motion in MOTIONS:
            if motion.startswith('move'):
                trial = list(start)
                trial[9 + 'xyz'.index(motion[-1])] += step_mm / 1000.
            else:
                turned = multiply(axis_rotation(motion[-1], step_deg), transpose(rows))
                trial = [v for row in transpose(turned) for v in row] + list(start[9:])
            after = write(trial)
            if same_placement(trial, after, 1e-4, 1e-4):
                answer['free'].append(motion)
            elif same_placement(start, after, 1e-4, 1e-4):
                answer['held'].append(motion)
            else:
                answer['coupled'].append(motion)
            for label, item in others.items():
                if not same_placement(home[label], transform_array(item), 1e-4, 1e-4):
                    carried.setdefault(label, []).append(motion)
        left = _put_back(utility, model, {name: (component, start),
                                          **{label: (item, home[label]) for label, item in others.items()}})
    answer['moved_together'] = [{'component': label, 'motions': motions} for label, motions in carried.items()]
    answer['restored'] = not left
    answer['at'], answer['rotate'] = place['at'], place['rotate']
    if left:
        raise ProgramError('FREE_MOTION_NOT_RESTORED', 'These components did not go back to where they were before the '
                           'trial: ' + ', '.join(left[:8]) + '. The assembly is marked changed: close it without '
                           'saving (close_document with save=false) and open it again', components=left[:32],
                           motions=answer, stage='free_motion')
    return answer


def _loose_components(automation, doc, name):
    """{name: component} of the resolved top-level components that are not fixed, apart from name: what the solver may
    move along."""
    from .assembly_reading import components
    found = {}
    for item in components(automation, doc, order={}):       # the order does not matter: no walk of the tree
        item = typed(item, 'IComponent2') or item
        label = _name(item)
        if label == name or bool(com_get(item, 'IsFixed', default=False)) or \
                bool(com_get(item, 'IsSuppressed', default=False)):
            continue
        found[label] = item
    return found


def _put_back(utility, model, homes, passes=3):
    """Write the placements before a trial back, those that are off only, and rebuild once per pass: a component mated
    to another one goes home once both have been written. The names still off after the last pass."""
    def off():
        return [label for label, (component, array) in homes.items()
                if not same_placement(array, transform_array(component), 1e-6, 1e-6)]
    left = off()
    for _ in range(passes):
        if not left:
            break
        for label in left:
            component, array = homes[label]
            component.Transform2 = utility.CreateTransform(array_r8(array))
        model.EditRebuild3()
        left = off()
    return left


HELPERS = {'mate': mate, 'ref': ref, 'mates': mates, 'free_motion': free_motion}
