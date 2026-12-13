"""Ports of a part: a named coordinate system an assembly mates the part by,
with its Z axis (the joint axis) as a reference axis and the plane through its origin normal to that axis.

    <name>          coordinate system (origin, X along x_axis, Z along axis)
    <name>_Axis     reference axis along Z through the origin
    <name>_Plane    plane through the origin normal to Z (its normal is Z)
    <name>_Points   the 3D sketch they are built from: the origin, the X and Y points 10 mm out, the X and Z lines

Probed on SolidWorks 2026 SP2.1 (12.12.2026, %TEMP%\\sw-mcp-asm\\probes p17, p18):

- IFeatureManager.CreateCoordinateSystem(origin sketch point, VARIANT(VT_ARRAY|VT_DISPATCH, [x line]), an empty
  array, [z line]) makes a coordinate system whose X and Z axes run from the start to the end of the lines (Y = Z x
  X, right-handed); IModelDocExtension.GetCoordinateSystemTransformByName reads it back with the layout of
  IComponent2.Transform2 (rows: the axes, then the origin in metres).
- IModelDoc2.InsertAxis2(True) with the z line selected (ISketchSegment.Select4) makes a reference axis from the
  start to the end of the line (IRefAxis.GetRefAxisParams: two points in metres).
- CreatePlaneThru3Points3 through the origin, the X and the Y point: the normal is X x Y = Z.
- Hidden (BlankRefGeom), all three still mate in an assembly through IComponent2.FeatureByName.
"""

from __future__ import annotations

import math

import pythoncom
from win32com.client import VARIANT

from ..shape_freeform import PORT_SUFFIXES, cross, dot, port_frame
from .com_utils import com_get, create_select_data, resolve_solidworks_constant, typed

LENGTH_MM = 10.                 # the X, Y and Z marks of the port sketch
TOLERANCE_MM = 1e-6             # the native origin lies within this of the asked one
TOLERANCE_COS = 1e-6            # the native axes deviate at most this from the asked ones (1 - cos)
PART_DOC = 1


def port_names(name):
    """{'coordinate_system', 'axis', 'plane', 'sketch'}: the feature names of a port."""
    axis, plane, points = (name + suffix for suffix in PORT_SUFFIXES)
    return {'coordinate_system': name, 'axis': axis, 'plane': plane, 'sketch': points}


def _last_feature(doc):
    extension = typed(com_get(doc, 'Extension'), 'IModelDocExtension') or com_get(doc, 'Extension')
    feature = com_get(extension, 'GetLastFeatureAdded', default=None)
    return typed(feature, 'IFeature') or feature


def _rename(feature, name):
    feature.Name = name
    return str(com_get(feature, 'Name', default='') or '') == name


def _feature(doc, name):
    # A port may live in an assembly too (AS5: the port of a subassembly): IPartDoc's FeatureByName on an assembly
    # answers 'Invalid number of parameters' (probe p31).
    kind = int(com_get(doc, 'GetType', default=PART_DOC) or PART_DOC)
    owner = typed(doc, 'IAssemblyDoc' if kind == 2 else 'IPartDoc') or doc
    found = owner.FeatureByName(name)
    return (typed(found, 'IFeature') or found) if found is not None else None


def measured_frame(doc, name):
    """The frame of the native coordinate system name in part mm: {'origin', 'x_axis', 'y_axis', 'z_axis'}, or None."""
    extension = typed(com_get(doc, 'Extension'), 'IModelDocExtension') or com_get(doc, 'Extension')
    transform = extension.GetCoordinateSystemTransformByName(name)
    if transform is None:
        return None
    data = [float(v) for v in (typed(transform, 'IMathTransform') or transform).ArrayData]
    return {'origin': [v * 1000. for v in data[9:12]], 'x_axis': data[0:3], 'y_axis': data[3:6],
            'z_axis': data[6:9]}


def deviation(frame, native):
    """(origin distance mm, largest 1 - cos of the axes) between an asked and a native frame."""
    moved = math.dist(frame['origin'], native['origin'])
    turned = max(1. - dot(frame[key], native[key]) for key in ('x_axis', 'y_axis', 'z_axis'))
    return moved, turned


def make_port(automation, doc, name, frame, hide=True):
    """Build the four features of a port in the active part doc from a frame (shape_freeform.port_frame) and check
    them: {ok, features, frame (native), deviation_mm, deviation_cos, axis_cos, plane_cos} or {ok: False, reason,
    message, ...}. The features stay when a check fails (the caller deletes or reports them)."""
    names = port_names(name)
    model = typed(doc, 'IModelDoc2') or doc
    sm = com_get(model, 'SketchManager')
    origin = [float(v) for v in frame['origin']]
    at = lambda direction, length=LENGTH_MM: [(origin[i] + length * direction[i]) / 1000. for i in range(3)]
    zero = [v / 1000. for v in origin]
    option = resolve_solidworks_constant('swSketchAutomaticRelations')
    relations = automation.app.GetUserPreferenceToggle(option)
    model.ClearSelection2(True)
    sm.Insert3DSketch(True)
    added = sm.AddToDB
    automation.app.SetUserPreferenceToggle(option, False)
    sm.AddToDB = True
    try:
        point = sm.CreatePoint(*zero)
        x_point = sm.CreatePoint(*at(frame['x_axis']))
        y_point = sm.CreatePoint(*at(frame['y_axis']))
        x_line = sm.CreateLine(*zero, *at(frame['x_axis']))
        z_line = sm.CreateLine(*zero, *at(frame['z_axis']))
    finally:
        sm.AddToDB = added
        automation.app.SetUserPreferenceToggle(option, relations)
    sm.Insert3DSketch(True)
    if any(item is None for item in (point, x_point, y_point, x_line, z_line)):
        return {'ok': False, 'reason': 'PORT_SKETCH_FAILED', 'message': 'SolidWorks refused a point or line of the '
                'port sketch', 'features': {}}
    made = {}
    sketch = _last_feature(doc)
    if sketch is None or not _rename(sketch, names['sketch']):
        return {'ok': False, 'reason': 'PORT_SKETCH_FAILED', 'message': 'The port sketch was not named',
                'features': made}
    made['sketch'] = names['sketch']
    array = pythoncom.VT_ARRAY | pythoncom.VT_DISPATCH
    model.ClearSelection2(True)
    manager = typed(com_get(model, 'FeatureManager'), 'IFeatureManager') or com_get(model, 'FeatureManager')
    system = manager.CreateCoordinateSystem(point, VARIANT(array, [x_line]), VARIANT(array, []),
                                            VARIANT(array, [z_line]))
    system = typed(system, 'IFeature') or system
    if system is None or not _rename(system, names['coordinate_system']):
        return {'ok': False, 'reason': 'PORT_NATIVE_FAILED', 'message': 'SolidWorks made no coordinate system',
                'features': made}
    made['coordinate_system'] = names['coordinate_system']
    data = create_select_data(model, 0)
    model.ClearSelection2(True)
    if not (typed(z_line, 'ISketchSegment') or z_line).Select4(False, data) or not model.InsertAxis2(True):
        model.ClearSelection2(True)
        return {'ok': False, 'reason': 'PORT_NATIVE_FAILED', 'message': 'SolidWorks made no axis', 'features': made}
    axis = _last_feature(doc)
    if axis is None or not _rename(axis, names['axis']):
        return {'ok': False, 'reason': 'PORT_NATIVE_FAILED', 'message': 'The port axis was not named', 'features': made}
    made['axis'] = names['axis']
    model.ClearSelection2(True)
    selected = all((typed(item, 'ISketchPoint') or item).Select4(index > 0, data)
                   for index, item in enumerate((point, x_point, y_point)))
    plane = model.CreatePlaneThru3Points3(True) if selected else None
    model.ClearSelection2(True)
    plane_feature = _last_feature(doc) if plane is not None else None
    if plane_feature is None or str(com_get(plane_feature, 'GetTypeName2', default='')) != 'RefPlane' or \
            not _rename(plane_feature, names['plane']):
        return {'ok': False, 'reason': 'PORT_NATIVE_FAILED', 'message': 'SolidWorks made no port plane',
                'features': made}
    made['plane'] = names['plane']
    answer = check_port(doc, name, frame)
    answer['features'] = made
    if hide:
        hide_port(doc, name)
    return answer


def check_port(doc, name, frame):
    """The native port against frame: {ok, frame, deviation_mm, deviation_cos, axis_cos, plane_cos} (ok: within
    TOLERANCE_MM and TOLERANCE_COS), reason PORT_FRAME_MISMATCH otherwise."""
    from .shape_freeform import refplane_normal
    native = measured_frame(doc, name)
    if native is None:
        return {'ok': False, 'reason': 'PORT_FRAME_MISMATCH', 'message': 'The coordinate system reads back no frame'}
    moved, turned = deviation(frame, native)
    names = port_names(name)
    axis = _feature(doc, names['axis'])
    specific = com_get(axis, 'GetSpecificFeature2')
    params = [float(v) for v in (typed(specific, 'IRefAxis') or specific).GetRefAxisParams()]
    direction = [b - a for a, b in zip(params[0:3], params[3:6])]
    length = math.sqrt(dot(direction, direction)) or 1.
    axis_cos = dot([v / length for v in direction], frame['z_axis'])
    on_axis = math.dist(cross([v * 1000. - o for v, o in zip(params[0:3], frame['origin'])], frame['z_axis']), [0.] * 3)
    plane_cos = dot(refplane_normal(_feature(doc, names['plane'])), frame['z_axis'])
    ok = (moved <= TOLERANCE_MM and turned <= TOLERANCE_COS and 1. - axis_cos <= TOLERANCE_COS and
          on_axis <= TOLERANCE_MM and 1. - plane_cos <= TOLERANCE_COS)
    answer = {'ok': ok, 'frame': {key: [round(v, 9) for v in native[key]] for key in native},
              'deviation_mm': moved, 'deviation_cos': turned, 'axis_cos': axis_cos, 'plane_cos': plane_cos}
    if not ok:
        answer.update(reason='PORT_FRAME_MISMATCH', message='The native port differs from the asked frame')
    return answer


def hide_port(doc, name):
    """Hide the sketch, coordinate system, axis and plane of a port."""
    model = typed(doc, 'IModelDoc2') or doc
    for key, feature_name in port_names(name).items():
        feature = _feature(doc, feature_name)
        if feature is None:
            continue
        model.ClearSelection2(True)
        if feature.Select2(False, 0):
            model.BlankSketch() if key == 'sketch' else model.BlankRefGeom()
    model.ClearSelection2(True)


def add_port(name, origin, axis, x_axis=None, hide=True, doc=None):
    """A port in the active part without a shape program (the script path; a program uses model.port): the
    coordinate system name, the axis name_Axis and the plane name_Plane (see the module text), hidden by default.
    origin mm, axis the Z direction, x_axis the X direction (projected normal to the axis; by default model X
    projected). {ok, port, features, frame, deviation_mm, part_changed}; NAME_TAKEN and INVALID_PORT refuse before
    any change, PORT_FRAME_MISMATCH and PORT_NATIVE_FAILED delete what was made."""
    from ..shape_program import ProgramError
    from .script_helpers import _context
    automation, doc = _context(doc)
    if doc is None or int(com_get(doc, 'GetType', default=0) or 0) != PART_DOC:
        raise ValueError('add_port works in a part: run the script with execute_python(document_path=<the .SLDPRT>)')
    if not isinstance(name, str) or not name.strip() or len(name) > 64 or any(c in name for c in '@/\\"'):
        return {'ok': False, 'reason': 'INVALID_PORT', 'message': 'name is 1-64 characters without @ / \\ "',
                'part_changed': False}
    try:
        frame = port_frame({'origin': _vector(origin, 'origin'), 'axis': _vector(axis, 'axis'),
                            'x_axis': None if x_axis is None else _vector(x_axis, 'x_axis')}, name)
    except (ProgramError, ValueError) as exc:
        return {'ok': False, 'reason': 'INVALID_PORT', 'message': str(exc), 'part_changed': False}
    taken = [item for item in port_names(name).values() if _feature(doc, item) is not None]
    if taken:
        return {'ok': False, 'reason': 'NAME_TAKEN', 'names': taken, 'part_changed': False}
    answer = make_port(automation, doc, name, frame, hide=hide)
    if not answer['ok']:
        _delete(doc, list(answer.get('features', {}).values()))
        answer['part_changed'] = False
        answer['deleted'] = True
        return answer
    made = {'ok': True, 'port': name, 'features': answer['features'], 'frame': answer['frame'],
            'deviation_mm': round(answer['deviation_mm'], 9), 'part_changed': True}
    if _has_program(doc):
        made['warning'] = {'code': 'PART_HAS_PROGRAM', 'message': 'The part has a shape program: give it the port '
                           'with model.port; an edit of its program refuses features made outside it '
                           '(EXTERNAL_FEATURE_CHANGE) until they are deleted'}
    return made


REF_POINT_FROM_SKETCH_POINT = 7         # swRefPointType_e.swRefPointSketchPoint


def add_point(name, at, hide=True, doc=None):
    """A reference point name at at (mm) in the active part, for point mates (c.point(name), mate(..., (component,
    name))): a 3D sketch name_Points with one point and InsertReferencePoint(swRefPointSketchPoint) on it (6.46.0rc48,
    probe as4a: the RefPoint read back at the point given); both hidden by default. {ok, point, features, at_mm,
    part_changed}; NAME_TAKEN refuses before any change, POINT_NATIVE_FAILED deletes what was made."""
    from .com_utils import create_select_data
    from .script_helpers import _context
    automation, doc = _context(doc)
    if doc is None or int(com_get(doc, 'GetType', default=0) or 0) != PART_DOC:
        raise ValueError('add_point works in a part: run the script with execute_python(document_path=<the .SLDPRT>)')
    if not isinstance(name, str) or not name.strip() or len(name) > 64 or any(c in name for c in '@/\\"'):
        raise ValueError('name is 1-64 characters without @ / \\ "')
    point = [float(v) for v in _vector(at, 'at')]
    sketch_name = name + '_Points'
    taken = [item for item in (name, sketch_name) if _feature(doc, item) is not None]
    if taken:
        return {'ok': False, 'reason': 'NAME_TAKEN', 'names': taken, 'part_changed': False}
    manager = doc.SketchManager
    doc.ClearSelection2(True)
    manager.Insert3DSketch(True)
    old = manager.AddToDB
    try:
        manager.AddToDB = True
        made = manager.CreatePoint(*[v / 1000. for v in point])
    finally:
        manager.AddToDB = old
        manager.Insert3DSketch(True)
    extension = typed(com_get(doc, 'Extension'), 'IModelDocExtension')
    sketch = extension.GetLastFeatureAdded()
    sketch.Name = sketch_name
    features = {'sketch': str(com_get(sketch, 'Name'))}
    doc.ClearSelection2(True)
    result = None
    if made is not None and made.Select4(False, create_select_data(doc, 0)):
        result = typed(doc.FeatureManager, 'IFeatureManager').InsertReferencePoint(REF_POINT_FROM_SKETCH_POINT, 0, 0.,
                                                                                   1)
    doc.ClearSelection2(True)
    created = list(result) if isinstance(result, (tuple, list)) else [result]
    if not created or created[0] is None:
        _delete(doc, [features['sketch']])
        return {'ok': False, 'reason': 'POINT_NATIVE_FAILED', 'message': 'SolidWorks made no reference point',
                'deleted': True, 'part_changed': False}
    feature = extension.GetLastFeatureAdded()
    feature.Name = name
    features['point'] = str(com_get(feature, 'Name'))
    specific = com_get(typed(feature, 'IFeature'), 'GetSpecificFeature2')
    read = [float(v) * 1000. for v in list(typed(typed(specific, 'IRefPoint').GetRefPoint(), 'IMathPoint').ArrayData)[:3]]
    deviation = max(abs(a - b) for a, b in zip(read, point))
    if deviation > 1e-6:
        _delete(doc, [features['point'], features['sketch']])
        return {'ok': False, 'reason': 'POINT_NATIVE_FAILED', 'message': f'the reference point lies at {read}',
                'deleted': True, 'part_changed': False}
    if hide:
        from .build_surfaces import _hide_features
        _hide_features(doc, [features['point'], features['sketch']])
    return {'ok': True, 'point': features['point'], 'features': features, 'at_mm': [round(v, 9) for v in read],
            'part_changed': True}


def _has_program(doc):
    try:
        from .shape_parametric import read_record
        return read_record(doc) is not None
    except Exception:
        return False


def _vector(value, what):
    if not isinstance(value, (list, tuple)) or len(value) != 3 or any(
            isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in value):
        raise ValueError(f'{what} is [x, y, z]')
    return [float(v) for v in value]


def _delete(doc, names):
    model = typed(doc, 'IModelDoc2') or doc
    extension = typed(com_get(model, 'Extension'), 'IModelDocExtension') or com_get(model, 'Extension')
    for feature_name in reversed(names):
        feature = _feature(doc, feature_name)
        if feature is None:
            continue
        model.ClearSelection2(True)
        if feature.Select2(False, 0):
            extension.DeleteSelection2(0)
    model.ClearSelection2(True)


HELPERS = {'add_port': add_port, 'add_point': add_point}
