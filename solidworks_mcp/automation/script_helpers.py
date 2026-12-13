"""execute_python helpers for the COM traps of the car body session, in mm.

C1 typing: points of sketches, segments and splines in model coordinates, transforms of inactive
sketches, the typed definition of a feature, one select() for every kind of entity, error codes.
C2 bodies: combine() with the main-body rules of SW2026 and a check on temporary copies before
the feature (NO_OVERLAP, NOT_JOINABLE), rename_body() that says when SolidWorks keeps the old
name, modify_definition() with the error code afterwards.
C4 rays: ray_cast() through IModelDocExtension.RayIntersections (1000 rays per call, normals,
bodies, faces on request) and height_map() over a grid, instead of one SelectByRay per ray.
"""

from __future__ import annotations

import hashlib
import math
import time
import uuid

import pythoncom

from .com_utils import array_r8, com_get, create_select_data, get_typed_module, resolve_solidworks_constant, typed
from .feature_health import end_condition_refs as _end_condition_refs
from .feature_health import error_name, native, wrap

RAY_BATCH = 1000
MAX_RAYS = 250000
E_NOINTERFACE = -2147467262      # winerror.E_NOINTERFACE (0x80004002)
# The interface select() uses for an entity, first match wins: a sketch or a plane is also a
# feature (IFeature.Select2 takes the mark), the others take a select data object.
SELECTORS = (('IFeature', 'Select2'), ('IBody2', 'Select2'), ('ISketchSegment', 'Select4'),
             ('ISketchPoint', 'Select4'), ('IEntity', 'Select4'))
HIT_FLAGS = (('enter', 16), ('exit', 32))
KIND_FLAGS = (('face', 1), ('silhouette', 2), ('edge', 4), ('vertex', 8))

# GetTypeName2 -> the typed interface of IFeature.GetDefinition.
DEFINITIONS = {
    'Extrusion': 'IExtrudeFeatureData2', 'ICE': 'IExtrudeFeatureData2', 'Cut': 'IExtrudeFeatureData2',
    'Boss': 'IExtrudeFeatureData2', 'BossThin': 'IExtrudeFeatureData2', 'CutThin': 'IExtrudeFeatureData2',
    'MirrorSolid': 'IMirrorSolidFeatureData', 'CombineBodies': 'ICombineBodiesFeatureData',
    'Fillet': 'ISimpleFilletFeatureData2', 'Chamfer': 'IChamferFeatureData2',
    'LPattern': 'ILinearPatternFeatureData', 'CirPattern': 'ICircularPatternFeatureData',
    'MirrorPattern': 'IMirrorPatternFeatureData', 'Shell': 'IShellFeatureData',
    'Revolution': 'IRevolveFeatureData2', 'RevCut': 'IRevolveFeatureData2', 'RevolutionThin': 'IRevolveFeatureData2',
    'Sweep': 'ISweepFeatureData', 'SweepCut': 'ISweepFeatureData', 'Blend': 'ILoftFeatureData',
    'BlendCut': 'ILoftFeatureData', 'RefPlane': 'IRefPlaneFeatureData', 'RefAxis': 'IRefAxisFeatureData',
    'MoveCopyBody': 'IMoveCopyBodyFeatureData', 'Thicken': 'IThickenFeatureData',
    'SurfaceKnit': 'ISurfaceKnitFeatureData', 'SurfaceOffset': 'ISurfaceOffsetFeatureData',
    'BodyDelete': 'IDeleteBodyFeatureData', 'VarFillet': 'IVariableFilletFeatureData',
    # F3b: type names read from the features SW2026 made (12.12.2026).
    'TrimRefSurface': 'ISurfaceTrimFeatureData', 'ExtendRefSurface': 'ISurfaceExtendFeatureData',
    'FillRefSurface': 'IFillSurfaceFeatureData', 'ReplaceFace': 'IReplaceFaceFeatureData',
    'MoveFace': 'IMoveFaceFeatureData'}
COMBINE = {'add': 'SWBODYADD', 'subtract': 'SWBODYCUT', 'intersect': 'SWBODYINTERSECT'}


# ---------------------------------------------------------------------------------------------
# Context and identity
# ---------------------------------------------------------------------------------------------

def _context(doc=None):
    from .. import server
    automation = server.sw_automation
    return automation, (doc if doc is not None else automation.app.ActiveDoc)


def cast(obj, interface):
    """The object as a typed SolidWorks interface through QueryInterface, or None when it has none.

    typed() wraps the dispatch the object came with, so for another interface of the same object
    its DISPIDs call other methods: on SW2026 a sketch (it is also a feature) wrapped as IFeature
    answered GetSpecificFeature2 with a tuple. pywin32 has no native wrapper for SolidWorks
    interfaces, so QueryInterface(iid) alone raises TypeError for every object: the interface is
    asked for as IDispatch, as makepy casts do. Only E_NOINTERFACE means "not this interface"; any
    other COM error (a lost SolidWorks) is raised instead of being read as a wrong type.
    """
    obj = wrap(obj)
    module = get_typed_module()
    cls = getattr(module, interface, None) if module is not None else None
    iid = getattr(cls, 'CLSID', None)
    oleobj = getattr(obj, '_oleobj_', None)
    if iid is None or oleobj is None:
        return None
    try:
        dispatch = oleobj.QueryInterface(iid, pythoncom.IID_IDispatch)
    except pythoncom.com_error as exc:
        if exc.hresult == E_NOINTERFACE:
            return None
        raise
    return cls(dispatch)


def supports(obj, interface):
    """Whether a COM object implements a SolidWorks interface (QueryInterface, no member call)."""
    return cast(obj, interface) is not None


def as_feature(feature, doc=None):
    """A feature from a feature, an object that is one too (a sketch, a plane) or a feature name."""
    if isinstance(feature, str):
        automation, doc = _context(doc)
        found = automation._find_feature(doc, feature)
        if found is None:
            raise ValueError(f'No feature named {feature!r}')
        return found
    typed_feature = cast(feature, 'IFeature')
    return typed_feature if typed_feature is not None else wrap(feature)


def as_body(body, doc=None):
    """A body object from a body or its name: a solid body, else a sheet body of that name (F1)."""
    if isinstance(body, str):
        automation, doc = _context(doc)
        for item in automation._get_solid_bodies(doc) or []:
            if str(com_get(item, 'Name')) == body:
                return item
        try:
            sheets = list(typed(doc, 'IPartDoc').GetBodies2(1, False) or [])
        except Exception:
            sheets = []
        for item in sheets:
            if str(com_get(item, 'Name')) == body:
                return wrap(item)
        raise ValueError(f'No body named {body!r}')
    return wrap(body)


def as_sketch(sketch, doc=None):
    """The typed ISketch of a sketch, a sketch feature or a sketch name."""
    item = as_feature(sketch, doc) if isinstance(sketch, str) else wrap(sketch)
    # A sketch is also its feature, so ISketch comes first; a feature that is not the same
    # object gives its sketch through GetSpecificFeature2.
    found = cast(item, 'ISketch')
    if found is None:
        feature = cast(item, 'IFeature')
        if feature is not None:
            found = cast(com_get(feature, 'GetSpecificFeature2'), 'ISketch')
    if found is None:
        raise TypeError('as_sketch takes a sketch, a sketch feature or its name')
    return found


def error_code(feature, doc=None):
    """(code, is_warning) of IFeature.GetErrorCode2; 0 is no error."""
    code, warning = native(as_feature(feature, doc), 'IFeature').GetErrorCode2()
    return int(code), bool(warning)


# ---------------------------------------------------------------------------------------------
# C1: sketch geometry in model mm
# ---------------------------------------------------------------------------------------------

def _apply(data, point_m):
    d = [float(v) for v in data]
    s = d[12] if len(d) > 12 else 1.0
    x, y, z = point_m
    return [s * (x * d[0] + y * d[3] + z * d[6]) + d[9],
            s * (x * d[1] + y * d[4] + z * d[7]) + d[10],
            s * (x * d[2] + y * d[5] + z * d[8]) + d[11]]


def _points(points):
    """A list of [x, y, z]: one point or a list of them; sketch points may be [x, y]."""
    items = [points] if points and isinstance(points[0], (int, float)) else list(points)
    result = []
    for item in items:
        values = [float(v) for v in item]
        if len(values) == 2:
            values.append(0.0)
        if len(values) != 3 or not all(math.isfinite(v) for v in values):
            raise ValueError('points are [x, y, z] or [x, y] in mm')
        result.append(values)
    return result, bool(points) and isinstance(points[0], (int, float))


def _transform(sketch, inverse=False):
    native = as_sketch(sketch)
    transform = typed(wrap(native.ModelToSketchTransform), 'IMathTransform')
    if inverse:
        transform = typed(wrap(transform.Inverse()), 'IMathTransform')
    return [float(v) for v in transform.ArrayData]


def model_to_sketch(sketch, points):
    """Model points (mm) in the coordinates of a sketch (mm), also for a sketch that is not active."""
    items, single = _points(points)
    data = _transform(sketch)
    result = [[round(v * 1000., 9) for v in _apply(data, [c / 1000. for c in p])] for p in items]
    return result[0] if single else result


def sketch_to_model(sketch, points):
    """Sketch points (mm, [x, y] or [x, y, z]) in model coordinates (mm)."""
    items, single = _points(points)
    data = _transform(sketch, inverse=True)
    result = [[round(v * 1000., 9) for v in _apply(data, [c / 1000. for c in p])] for p in items]
    return result[0] if single else result


def _xyz_mm(point):
    found = cast(point, 'ISketchPoint')
    if found is None:
        raise TypeError('expected a sketch point')
    return [float(found.X) * 1000., float(found.Y) * 1000., float(found.Z) * 1000.]


# swSketchSegments_e -> the typed interface of the segment.
SEGMENT_INTERFACES = {0: 'ISketchLine', 1: 'ISketchArc', 2: 'ISketchEllipse', 3: 'ISketchSpline'}


def _segment_points(segment):
    interface = SEGMENT_INTERFACES.get(int(segment.GetType()))
    found = cast(segment, interface) if interface else None
    if found is None:
        return []
    if interface == 'ISketchSpline':
        return list(found.GetPoints2() or [])
    points = [found.GetStartPoint2(), found.GetEndPoint2()]
    if interface != 'ISketchLine':
        points.append(found.GetCenterPoint2())
    return points


def sketch_points_mm(item):
    """Points of a sketch (all its sketch points) or of a segment (ends, centre, spline points) in model mm."""
    item = as_feature(item) if isinstance(item, str) else wrap(item)
    segment = cast(item, 'ISketchSegment')
    if segment is not None:
        sketch = wrap(segment.GetSketch())
        points = _segment_points(segment)
    else:
        sketch = as_sketch(item)
        points = list(sketch.GetSketchPoints2() or [])
    local = [_xyz_mm(point) for point in points]
    return sketch_to_model(sketch, local) if local else []


def spline_points_mm(segment):
    """The points a sketch spline runs through, in model mm (ISketchSpline.GetPoints2 gives ISketchPoint objects)."""
    spline = cast(segment, 'ISketchSpline')
    if spline is None:
        raise TypeError('spline_points_mm takes a sketch spline segment')
    local = [_xyz_mm(point) for point in spline.GetPoints2() or []]
    return sketch_to_model(wrap(cast(segment, 'ISketchSegment').GetSketch()), local) if local else []


def feature_data(feature, access=False, doc=None):
    """The typed I*FeatureData of a feature (by GetTypeName2).

    access=True also calls AccessSelections: the model rolls back to the feature and the part reads
    as changed afterwards; finish with modify_definition(feature, data) or data.ReleaseSelectionAccess().
    """
    automation, doc = _context(doc)
    feature = as_feature(feature, doc)
    kind = str(com_get(feature, 'GetTypeName2', default='') or '')
    interface = DEFINITIONS.get(kind)
    if interface is None:
        raise ValueError(f'No typed definition known for feature type {kind!r}; '
                         "typed(com_get(feature, 'GetDefinition'), 'I...FeatureData') reads it")
    data = cast(com_get(native(feature, 'IFeature'), 'GetDefinition'), interface)
    if data is None:
        raise ValueError(f'The feature has no {interface} definition')
    if access and not data.AccessSelections(doc, None):
        raise RuntimeError('AccessSelections refused the definition')
    return data


def end_condition_refs(feature, doc=None):
    """[{direction, end_condition, reference}] of an extrude up to a body, surface or vertex (rolls back once)."""
    automation, doc = _context(doc)
    return _end_condition_refs(doc, as_feature(feature, doc))


def select(entities, mark=0, append=False, doc=None):
    """Select features, bodies, faces, edges, vertices, sketch segments or points with a mark; the count selected.

    Feature.Select2 takes the mark as a number, IBody2.Select2 and IEntity.Select4 a select data
    object: this does the right one for each item. Strings are feature names.
    """
    automation, doc = _context(doc)
    items = list(entities) if isinstance(entities, (list, tuple)) else [entities]
    if not append:
        doc.ClearSelection2(True)
    data = create_select_data(doc, int(mark))
    count = 0
    for item in items:
        item = as_feature(item, doc) if isinstance(item, str) else wrap(item)
        for interface, method in SELECTORS:
            target = cast(item, interface)
            if target is not None:
                done = getattr(target, method)(True, int(mark) if interface == 'IFeature' else data)
                break
        else:
            raise TypeError('select takes features (or names), bodies, faces, edges, vertices, sketch segments or points')
        count += bool(done)
    return count


# ---------------------------------------------------------------------------------------------
# C2: bodies
# ---------------------------------------------------------------------------------------------

def body_names(doc=None):
    automation, doc = _context(doc)
    return [str(com_get(body, 'Name')) for body in automation._get_solid_bodies(doc) or []]


def _temporary(op, a, b):
    """Bodies of a Boolean of temporary copies (the part is not changed)."""
    first, second = typed(wrap(a), 'IBody2').Copy2(False), typed(wrap(b), 'IBody2').Copy2(False)
    if first is None or second is None:
        raise RuntimeError('IBody2.Copy2 gave no temporary body')
    answer = typed(first, 'IBody2').Operations2(resolve_solidworks_constant(op), second, 0)
    bodies, error = answer if isinstance(answer, tuple) and len(answer) == 2 else (None, -1)
    return list(bodies or []), int(error or 0)


def _kernel_count(body):
    """IBody2.Check3 fault count of a body; None when unreadable."""
    try:
        return int(com_get(typed(com_get(typed(wrap(body), 'IBody2'), 'Check3'), 'IFaultEntity'), 'Count'))
    except Exception:
        return None


def body_faults(body, limit=20, doc=None):
    """R7: the kernel faults of one body (IBody2.Check3): [{code, code_name, entity, point_mm, box_mm, features}],
    at most limit, [] for a sound body. A face with faults is repaired by Delete Face with a patch, one per pass."""
    from .model_inspection import fault_report
    automation, doc = _context(doc)
    item = as_body(body, doc)
    count, faults = fault_report(item, {}, limit=max(1, int(limit)))
    answer = []
    for fault in faults:
        entry = {'code': fault.get('error_code'), 'code_name': fault.get('error')}
        for key in ('entity', 'point_mm', 'box_mm', 'extent_mm', 'repeats'):
            if key in fault:
                entry[key] = fault[key]
        if fault.get('components'):
            entry['features'] = fault['components']
        answer.append(entry)
    return answer


# The names of model.combine work here too.
OP_ALIASES = {'union': 'add', 'difference': 'subtract', 'intersection': 'intersect'}


def combine_check(op, bodies, names=None, doc=None):
    """None when the Boolean can work, else {reason, ...}; on temporary copies only.

    From a script: combine_check('add', ['A', 'B']) (bodies by name or object). A body with kernel faults makes the
    check on copies meaningless (17 NOT_JOINABLE on the car body where the native Combine worked): that is reason
    PRECHECK_UNAVAILABLE with cause BODY_KERNEL_INVALID and the bodies, not NOT_JOINABLE.
    """
    op = OP_ALIASES.get(op, op)
    if names is None:
        automation, doc = _context(doc)
        bodies = [as_body(body, doc) for body in bodies]
        names = [str(com_get(body, 'Name')) for body in bodies]
    faulty = [name for name, body in zip(names, bodies) if (_kernel_count(body) or 0) > 0]
    if faulty:
        return {'reason': 'PRECHECK_UNAVAILABLE', 'cause': 'BODY_KERNEL_INVALID', 'bodies': faulty,
                'hint': 'the check on copies cannot judge a body with kernel faults (body_faults names them); '
                        'combine goes on natively and checks the result'}
    if op == 'add':
        from .boolean_order import plan_union
        automation, doc = _context()
        plan = plan_union(doc, dict(zip(names, bodies)))
        if plan.get('connectivity') == 'CONNECTED':
            return None
        relations = plan.get('unresolved_relations') or plan.get('relations') or []
        if plan.get('connectivity') != 'DISCONNECTED' and any(
                isinstance(item, dict) and item.get('code') == 'BODY_KERNEL_INVALID' for item in relations):
            # A temporary union came out with kernel faults: the copies cannot say whether the bodies join.
            return {'reason': 'PRECHECK_UNAVAILABLE', 'cause': 'BODY_KERNEL_INVALID',
                    'bodies': plan.get('unresolved_bodies') or [], 'relations': relations[:8]}
        reason = 'NO_OVERLAP' if plan.get('connectivity') == 'DISCONNECTED' else 'NOT_JOINABLE'
        return {'reason': reason, 'groups': plan.get('disconnected_groups'),
                'unresolved_bodies': plan.get('unresolved_bodies'),
                'relations': relations[:8]}
    main, tools = bodies[0], list(zip(names[1:], bodies[1:]))
    if op == 'subtract':
        apart = [name for name, tool in tools if not _temporary('SWBODYINTERSECT', main, tool)[0]]
        return {'reason': 'NO_OVERLAP', 'tools_not_touching': apart} if apart else None
    result = [main]
    for name, tool in tools:
        result = [piece for body in result for piece in _temporary('SWBODYINTERSECT', body, tool)[0]]
        if not result:
            return {'reason': 'NO_OVERLAP', 'empty_after': name}
    return None


def _body_state(body):
    """(faces, box mm rounded to 0.001) of a body, for "the other bodies did not change"."""
    box = com_get(body, 'GetBodyBox', default=None)
    return (int(com_get(body, 'GetFaceCount', default=0) or 0),
            tuple(round(float(v) * 1000., 3) for v in box) if box else None)


def _planar_faces(body, region, limit=400):
    """[(face index, unit normal, point mm, box mm)] of the planar faces of a body whose box meets region."""
    faces = []
    for index, face in enumerate(list(com_get(body, 'GetFaces', default=None) or [])[:limit]):
        try:
            face = typed(face, 'IFace2')
            box = [float(v) * 1000. for v in (com_get(face, 'GetBox', default=None) or [])[:6]]
            if len(box) < 6 or any(box[axis] > region[axis + 3] + 1e-3 or box[axis + 3] < region[axis] - 1e-3
                                   for axis in range(3)):
                continue
            surface = com_get(face, 'GetSurface')
            if not bool(com_get(surface, 'IsPlane', default=False)):
                continue
            params = [float(v) for v in (com_get(surface, 'PlaneParams') or [])]
            if len(params) < 6:
                continue
            length = sum(v * v for v in params[:3]) ** .5 or 1.
            faces.append((index, [v / length for v in params[:3]], [v * 1000. for v in params[3:6]], box))
        except Exception:
            continue
    return faces


def coincident_faces(a, b, tolerance_mm=1e-3, limit=8):
    """R8: planar faces of two bodies that lie in one plane (within tolerance_mm) and overlap: the usual reason a
    Combine fails (car body: a tool wall on the split line of the target, kernel error 1058, found after 39 minutes)."""
    box_a = [float(v) * 1000. for v in (com_get(a, 'GetBodyBox', default=None) or [])[:6]]
    box_b = [float(v) * 1000. for v in (com_get(b, 'GetBodyBox', default=None) or [])[:6]]
    if len(box_a) < 6 or len(box_b) < 6:
        return []
    region = [max(box_a[i], box_b[i]) for i in range(3)] + [min(box_a[i + 3], box_b[i + 3]) for i in range(3)]
    if any(region[i] > region[i + 3] + tolerance_mm for i in range(3)):
        return []
    found = []
    faces_b = _planar_faces(b, region)
    for index_a, normal_a, point_a, face_box_a in _planar_faces(a, region):
        for index_b, normal_b, point_b, face_box_b in faces_b:
            dot = sum(x * y for x, y in zip(normal_a, normal_b))
            if abs(dot) < 1 - 1e-6:
                continue
            offset = abs(sum((q - p) * n for p, q, n in zip(point_a, point_b, normal_a)))
            if offset > tolerance_mm:
                continue
            low = [max(face_box_a[i], face_box_b[i]) for i in range(3)]
            high = [min(face_box_a[i + 3], face_box_b[i + 3]) for i in range(3)]
            if any(low[i] > high[i] + tolerance_mm for i in range(3)):
                continue
            found.append({'face_a': index_a, 'face_b': index_b, 'normals': 'same' if dot > 0 else 'opposite',
                          'at_mm': [round((low[i] + high[i]) / 2, 3) for i in range(3)],
                          'overlap_mm': [round(max(0., high[i] - low[i]), 3) for i in range(3)]})
            if len(found) >= limit:
                return found
    return found


def _combine_diagnosis(op, items, names):
    """R8: why SolidWorks made no Combine: the kernel error of the same Boolean on copies and the faces of the bodies
    that lie in one plane. Best effort: copies only, the part is not changed."""
    constant = {'add': 'SWBODYADD', 'subtract': 'SWBODYCUT', 'intersect': 'SWBODYINTERSECT'}[op]
    diagnosis = {}
    errors, coincident = [], []
    for name, tool in zip(names[1:], items[1:]):
        try:
            _, error = _temporary(constant, items[0], tool)
            if error:
                errors.append({'bodies': [names[0], name], 'kernel_error': error})
        except Exception:
            pass
        try:
            for item in coincident_faces(items[0], tool):
                coincident.append({'bodies': [names[0], name], **item})
        except Exception:
            pass
    if errors:
        diagnosis['kernel_errors'] = errors[:8]
    if coincident:
        diagnosis['coincident'] = coincident[:8]
        diagnosis['coincident_hint'] = ('faces of the bodies lie in one plane: inset or shrink the tool by 0.03 mm, '
                                        'or move its outline off the edges and split lines of the target')
    return diagnosis


def combine(op, bodies, name=None, check=True, doc=None, keep_name=False):
    """A native Combine feature: op 'add', 'subtract' (the first body is the main body) or 'intersect'.

    Bodies are objects or names. add passes no main body and selects every body with mark 2 (with a
    main body SW2026 joined only the tools), subtract selects the main body with mark 1 and the tools
    with mark 2. check=True first tries the Boolean on temporary copies and refuses with NO_OVERLAP or
    NOT_JOINABLE before anything changes; with a body that has kernel faults that check cannot judge
    (precheck "skipped"): the native Combine runs and its result is checked instead (no new kernel faults,
    the other bodies unchanged). keep_name=True gives a single result the name of the first body. The
    answer names the feature and the resulting bodies; a failure says why (kernel error, faces in one plane).
    """
    op = OP_ALIASES.get(op, op)
    if op not in COMBINE:
        raise ValueError("combine op is 'add', 'subtract' or 'intersect' (or union, difference, intersection)")
    automation, doc = _context(doc)
    items = [as_body(body, doc) for body in bodies]
    if len(items) < 2:
        raise ValueError('combine needs at least two bodies')
    names = [str(com_get(body, 'Name')) for body in items]
    before = set(body_names(doc))
    precheck = 'not_requested'
    guard = None
    if check:
        refused = combine_check(op, items, names)
        if refused and refused.get('reason') == 'PRECHECK_UNAVAILABLE':
            precheck = 'skipped'
            faults_in = sum(_kernel_count(body) or 0 for body in items)
            others = {}
            for body in automation._get_solid_bodies(doc) or []:
                other = str(com_get(body, 'Name'))
                if other not in names:
                    others[other] = _body_state(body)
            guard = {'faults_in': faults_in, 'others': others, 'cause': refused.get('cause'),
                     'faulty_bodies': refused.get('bodies')}
        elif refused:
            return {'ok': False, 'op': op, 'bodies': names, **refused, 'part_changed': False}
        else:
            precheck = 'passed'
    freed = None
    if keep_name and not name:
        # F6: the first body takes a temporary name of its own first, so its name is not carried in the feature history
        # any more and the result can take it (the car body agent's way: BODY -> BODY_x0 before, result -> BODY).
        temporary = _temporary_name(names[0], doc)
        if _set_body_name(items[0], temporary)[0] == temporary:
            freed = (names[0], temporary)
    doc.ClearSelection2(True)
    for index, body in enumerate(items):
        mark = 1 if op == 'subtract' and index == 0 else 2
        if not native(body, 'IBody2').Select2(index > 0, create_select_data(doc, mark)):
            doc.ClearSelection2(True)
            if freed:
                _set_body_name(items[0], freed[0])
            return {'ok': False, 'op': op, 'bodies': names, 'reason': 'SELECTION_FAILED', 'body': names[index],
                    'part_changed': False}
    feature = native(doc.FeatureManager, 'IFeatureManager').InsertCombineFeature(
        resolve_solidworks_constant(COMBINE[op]), None, None)
    doc.ClearSelection2(True)
    if feature is None:
        if freed:
            _set_body_name(items[0], freed[0])
        answer = {'ok': False, 'op': op, 'bodies': names, 'reason': 'COMBINE_FAILED', 'part_changed': False,
                  'precheck': precheck,
                  'hint': 'SolidWorks created no feature. Seen causes: faces or the outline of a tool lying exactly '
                          'on faces, edges or split lines of the target (inset the tool by 0.03 mm), bodies that '
                          'only touch. IBody2.Operations2 on copies (IBody2.Copy2) gives the kernel error code'}
        answer.update(_combine_diagnosis(op, items, names))
        return answer
    code, warning = error_code(feature)
    after = body_names(doc)
    # The other bodies of the part are left as they were; whatever else is there came from the inputs.
    untouched = before - set(names)
    answer = {'ok': not code or warning, 'op': op, 'feature': str(com_get(feature, 'Name')),
              'bodies_in': names, 'bodies_out': sorted(set(after) - untouched),
              'consumed': sorted(set(names) - set(after)), 'error_code': code, 'part_changed': True,
              'precheck': precheck, **({'code_name': error_name(code)} if code else {})}
    if guard is not None:
        # R8: the native Combine ran without a check on copies; its result is checked instead.
        result_bodies = {str(com_get(body, 'Name')): body for body in automation._get_solid_bodies(doc) or []}
        faults_out = sum(_kernel_count(result_bodies[out]) or 0 for out in answer['bodies_out'] if out in result_bodies)
        changed = sorted(other for other, state in guard['others'].items()
                         if other not in result_bodies or _body_state(result_bodies[other]) != state)
        answer['guard'] = {'cause': guard['cause'], 'faulty_bodies': guard['faulty_bodies'],
                           'kernel_faults_in': guard['faults_in'], 'kernel_faults_out': faults_out,
                           'other_bodies_changed': changed}
        if faults_out > guard['faults_in'] or changed:
            answer['ok'] = False
            answer['reason'] = 'GUARD_FAILED'
    if not answer['ok']:
        answer['undo'] = ('the feature exists: delete_features(["' + answer['feature'] + '"]) or the checkpoint of '
                          'the script removes it')
    wanted = name or (names[0] if keep_name else None)
    if wanted and len(answer['bodies_out']) == 1 and answer['bodies_out'][0] != wanted:
        answer['rename'] = rename_body(answer['bodies_out'][0], wanted, doc)
        answer['bodies_out'] = [answer['rename']['name']]
    if keep_name and wanted and answer['bodies_out'] != [wanted]:
        # The name stayed reserved: say so and offer one that is free.
        answer['name_reserved'] = {'name': wanted, 'suggested': _temporary_name(wanted, doc).replace('__', '_'),
                                   'note': 'colour rules and scripts that use the old name need the new one'}
    return answer


def _set_body_name(body, name):
    """(the name read back, the COM error or None) after IBody2.Name = name."""
    error = None
    try:
        native(body, 'IBody2').Name = name
    except Exception as exc:
        error = str(exc)
    return str(com_get(body, 'Name')), error


def _temporary_name(base, doc):
    taken = set(body_names(doc))
    while True:
        name = f'{base}__{uuid.uuid4().hex[:6]}'
        if name not in taken:
            return name


def rename_body(body, new_name, doc=None):
    """Rename a solid body and read the name back: {name, previous, requested, refused, reason, via, pinned}.

    Measured on SW2026 SP2.1: a body without a name of its own is called after the last feature that
    changed it, and SolidWorks keeps the old name, without an error, when some body carries the new one
    elsewhere in the feature history: a body a combine consumed, or this very body under its default name
    at an earlier feature (a box made by BOX and cut by POCKET is called POCKET and refuses BOX). The name
    of a feature as such blocks nothing. A name of its own holds for the whole history of the body, so
    when SolidWorks refuses and no other body has the name, the body gets a temporary name of its own
    first (via) and then the requested one; when that is refused too the old name is put back.

    The name the body already has is pinned (pinned=true): a body called after its feature keeps that name only
    until the next feature that changes it, and writing the same name again does not make it its own (measured
    13.12.2026: extrude_checked(..., name='Blk'), rename_body('Blk', 'Blk') and a cut left the body Cut-Extrude1).
    A temporary name and back does: the name then holds through later cuts. When SolidWorks does not take the name
    back the body keeps the temporary one: the answer says so (refused, part_changed true, name: what it is called
    now; the review of 6.46.0rc30). A refusal that could not put the old name back says the same.
    """
    automation, doc = _context(doc)
    body = as_body(body, doc)
    previous = str(com_get(body, 'Name'))
    if previous == new_name:
        temporary = _temporary_name(new_name, doc)
        if _set_body_name(body, temporary)[0] != temporary:
            return {'name': previous, 'previous': previous, 'requested': new_name, 'refused': False,
                    'pinned': False}
        actual, error = _set_body_name(body, new_name)
        if actual == new_name:
            return {'name': actual, 'previous': previous, 'requested': new_name, 'refused': False,
                    'pinned': True, 'via': temporary}
        return {'name': actual, 'previous': previous, 'requested': new_name, 'refused': True, 'pinned': False,
                'via': temporary, 'part_changed': actual != previous,
                'reason': error or (f'SolidWorks did not take the name back after the temporary one: the body is '
                                    f'now called {actual} (a name of its own); rename_body({actual!r}, <name>) '
                                    'gives it another one')}
    taken = new_name in [name for name in body_names(doc) if name != previous]
    actual, error = _set_body_name(body, new_name)
    answer = {'name': actual, 'previous': previous, 'requested': new_name, 'refused': actual != new_name}
    if answer['refused'] and not taken and error is None:
        temporary = _temporary_name(new_name, doc)
        if _set_body_name(body, temporary)[0] == temporary:
            actual, error = _set_body_name(body, new_name)
            if actual == new_name:
                answer.update(name=actual, refused=False, via=temporary)
            else:
                # Refused by the history of another body: the old name goes back.
                answer['name'] = _set_body_name(body, previous)[0]
    if answer['refused']:
        answer['reason'] = (error or ('another body is named ' + new_name if taken else
                                      'a body in the feature history carries this name (one a combine consumed, '
                                      'or one a later feature renamed): SolidWorks keeps it reserved; use another '
                                      'name'))
        if answer['name'] != previous:
            # The old name did not come back either: the body is called otherwise now.
            answer['part_changed'] = True
    return answer


def modify_definition(feature, data, doc=None):
    """IFeature.ModifyDefinition with its result and the error code afterwards: {ok, modified, error_code}."""
    automation, doc = _context(doc)
    feature = as_feature(feature, doc)
    modified = bool(native(feature, 'IFeature').ModifyDefinition(data, doc, None))
    code, warning = error_code(feature)
    ok = modified and (not code or warning)
    answer = {'ok': ok, 'modified': modified, 'error_code': code, 'warning': warning, 'part_changed': modified,
              **({'code_name': error_name(code)} if code else {})}
    if not ok:
        # F9: every failure names its reason the same way.
        answer['reason'] = 'NOT_MODIFIED' if not modified else 'FEATURE_ERROR'
    return answer


# ---------------------------------------------------------------------------------------------
# C4: rays
# ---------------------------------------------------------------------------------------------

def _unit(vector):
    values = [float(v) for v in vector]
    length = math.sqrt(sum(v * v for v in values))
    if len(values) != 3 or not math.isfinite(length) or length < 1e-12:
        raise ValueError('a direction is three numbers, not all zero')
    return [v / length for v in values]


def face_id(face, doc=None):
    """A short stable id of a face (hash of its persistent reference), the same across rebuilds."""
    automation, doc = _context(doc)
    reference = native(doc.Extension, 'IModelDocExtension').GetPersistReference3(wrap(face))
    if reference is None:
        return None
    return hashlib.sha1(bytes(bytearray(int(v) & 0xff for v in reference))).hexdigest()[:12]


def _resolve_bodies(bodies, doc, kind='solid'):
    automation, doc = _context(doc)
    if bodies is None and kind in ('sheet', 'any'):
        # F1: rays reach sheet bodies too (a body not yet knitted is sheets).
        items = [] if kind == 'sheet' else list(automation._get_solid_bodies(doc, include_hidden=False) or [])
        items += [wrap(item) for item in (typed(doc, 'IPartDoc').GetBodies2(1, True) or [])]
    elif bodies is None:
        items = list(automation._get_solid_bodies(doc, include_hidden=False) or [])
    else:
        items = [as_body(body, doc) for body in (bodies if isinstance(bodies, (list, tuple)) else [bodies])]
    if not items:
        raise ValueError('No visible solid body to cast rays at')
    return items, [str(com_get(body, 'Name')) for body in items]


def ray_cast(origins, directions, bodies=None, mode='first', faces=False, doc=None, kind='solid'):
    """Rays against solid bodies in one native call per 1000 rays (IModelDocExtension.RayIntersections).

    origins: [x, y, z] mm or a list of them; directions: one [dx, dy, dz] for every ray or one per ray.
    bodies: objects or names (default every visible solid body). mode 'first' gives per ray the nearest
    hit ahead of its origin or None, 'all' every hit ahead, nearest first. A hit is {point, distance,
    normal (outward), body, kind: 'enter' | 'exit' | 'face' | 'edge' | 'vertex'}; faces=True adds face
    (IFace2) and face_id (one more call per hit). kind 'sheet' or 'any' casts at the visible sheet bodies too
    when bodies is not given.
    """
    if mode not in ('first', 'all'):
        raise ValueError("mode is 'first' or 'all'")
    automation, doc = _context(doc)
    points = [origins] if origins and isinstance(origins[0], (int, float)) else list(origins)
    if not points or len(points) > MAX_RAYS:
        raise ValueError(f'ray_cast takes 1 to {MAX_RAYS} rays')
    directions = [directions] if directions and isinstance(directions[0], (int, float)) else list(directions)
    if len(directions) not in (1, len(points)):
        raise ValueError('directions is one vector for all rays or one per ray')
    vectors = [_unit(d) for d in directions]
    items, names = _resolve_bodies(bodies, doc, kind)
    import pythoncom
    from win32com.client import VARIANT
    options = (resolve_solidworks_constant('swRayPtsOptsENTRY_EXIT') |
               resolve_solidworks_constant('swRayPtsOptsNORMALS') |
               (resolve_solidworks_constant('swRayPtsOptsTOPOLS') if faces else 0))
    extension = native(doc.Extension, 'IModelDocExtension')
    results = [[] for _ in points]
    started = time.perf_counter()
    batches = ray_batches(points, vectors, items)
    tested = set()
    for rays, chosen in batches:
        tested.update(chosen)
        native_bodies = VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_DISPATCH, [items[i] for i in chosen])
        base = [c / 1000. for index in rays for c in points[index]]
        dirs = [c for index in rays for c in vectors[0 if len(vectors) == 1 else index]]
        count = int(extension.RayIntersections(native_bodies, array_r8(base), array_r8(dirs), options,
                                               1e-8, 1e-7, True) or 0)
        if count <= 0:
            continue
        values = list(com_get(doc, 'GetRayIntersectionsPoints') or [])
        entities = list(com_get(doc, 'GetRayIntersectionsTopology') or []) if faces else []
        if len(values) != 9 * count:
            raise RuntimeError('Unexpected RayIntersections layout')
        for hit in range(count):
            row = values[9 * hit:9 * hit + 9]
            local_body, ray_index, flags = int(row[0]), int(row[1]), int(row[2])
            if not 0 <= ray_index < len(rays) or not 0 <= local_body < len(chosen):
                continue
            index, body_index = rays[ray_index], chosen[local_body]
            origin = points[index]
            direction = vectors[0 if len(vectors) == 1 else index]
            point = [row[3] * 1000., row[4] * 1000., row[5] * 1000.]
            distance = sum((p - o) * d for p, o, d in zip(point, origin, direction))
            if distance < -1e-6:
                continue
            kind = next((label for label, bit in HIT_FLAGS if flags & bit), None) or \
                next((label for label, bit in KIND_FLAGS if flags & bit), 'unknown')
            record = {'point': [round(v, 6) for v in point], 'distance': round(distance, 6),
                      'normal': [round(float(v), 6) for v in row[6:9]], 'body': names[body_index], 'kind': kind}
            if faces and hit < len(entities):
                face = wrap(entities[hit])
                if flags & (4 | 8) and face is not None:     # an edge or vertex hit (KIND_FLAGS), also when it enters
                    # A ray on an edge gave the edge as its face; the edge or
                    # vertex goes apart and face is a face next to it.
                    edge = cast(face, 'IEdge')
                    if edge is not None:
                        record['edge'] = edge
                        adjacent = [wrap(item) for item in (com_get(edge, 'GetTwoAdjacentFaces2', default=None) or [])
                                    if item is not None]
                        record['faces'] = adjacent
                        face = adjacent[0] if adjacent else None
                    else:
                        vertex = cast(face, 'IVertex')
                        if vertex is not None:
                            record['vertex'] = vertex
                            face = None
                record['face'] = face
                try:
                    record['face_id'] = face_id(face, doc) if face is not None else None
                except Exception:
                    record['face_id'] = None
            results[index].append(record)
    for hits in results:
        hits.sort(key=lambda item: item['distance'])
    elapsed = time.perf_counter() - started
    # P6: what the last call cost; ray_cast.last in a script.
    ray_cast.last = {'rays': len(points), 'bodies': len(items), 'bodies_tested': len(tested), 'batches': len(batches),
                     'sec': round(elapsed, 3), 'rays_per_sec': round(len(points) / elapsed) if elapsed > 0 else None}
    if mode == 'first':
        return [hits[0] if hits else None for hits in results]
    return results


ray_cast.last = None
TILE_RAYS = 64           # rays per tile when the bodies are sorted out per tile (64: 1929 rays/s against 401 bodies, 256: 950)


def _body_boxes_mm(items):
    boxes = []
    for body in items:
        box = com_get(body, 'GetBodyBox', default=None)
        boxes.append([float(v) * 1000. for v in list(box)[:6]] if box else None)
    return boxes


def ray_batches(points, vectors, items):
    """[(ray indices, body indices)] of the native calls of ray_cast.

    RayIntersections costs grow with every body passed (measured on SW2026: 1000 rays took
    35 s against the 401 bodies of a plate with pins and 0.14 s against the plate alone; options and parsing cost
    nothing). Rays of one direction are grouped in tiles of about TILE_RAYS across that direction, and each tile goes
    only to the bodies whose box, seen along the direction, covers the tile and lies ahead of it: a ray cannot hit a
    body whose projected box does not contain its origin, so the hits are the same. Rays of different directions,
    or a few bodies, go as before: batches of RAY_BATCH rays to every body."""
    everything = list(range(len(items)))
    if len(vectors) != 1 or len(items) <= 4 or len(points) < 2:
        return [(list(range(start, min(start + RAY_BATCH, len(points)))), everything)
                for start in range(0, len(points), RAY_BATCH)]
    d = vectors[0]
    helper = [1., 0., 0.] if abs(d[0]) < .9 else [0., 1., 0.]
    u = _unit(_cross(d, helper))
    v = _cross(d, u)

    def project(p):
        return (sum(a * b for a, b in zip(p, u)), sum(a * b for a, b in zip(p, v)), sum(a * b for a, b in zip(p, d)))
    boxes = _body_boxes_mm(items)
    shadows = []
    for box in boxes:
        if box is None:
            shadows.append(None)
            continue
        corners = [project((x, y, z)) for x in (box[0], box[3]) for y in (box[1], box[4]) for z in (box[2], box[5])]
        shadows.append((min(c[0] for c in corners), max(c[0] for c in corners),
                        min(c[1] for c in corners), max(c[1] for c in corners), max(c[2] for c in corners)))
    flat = [project(p) for p in points]
    u_values, v_values = [f[0] for f in flat], [f[1] for f in flat]
    u0, u1, v0, v1 = min(u_values), max(u_values), min(v_values), max(v_values)
    side = max(1, min(64, int(math.ceil(math.sqrt(len(points) / float(TILE_RAYS))))))
    width, height = max(u1 - u0, 1e-9) / side, max(v1 - v0, 1e-9) / side
    tiles = {}
    for index, (pu, pv, _) in enumerate(flat):
        key = (min(side - 1, int((pu - u0) / width)), min(side - 1, int((pv - v0) / height)))
        tiles.setdefault(key, []).append(index)
    batches = []
    eps = 1e-3
    for rays in tiles.values():
        tu0, tu1 = min(flat[i][0] for i in rays), max(flat[i][0] for i in rays)
        tv0, tv1 = min(flat[i][1] for i in rays), max(flat[i][1] for i in rays)
        nearest = min(flat[i][2] for i in rays)
        chosen = [b for b, s in enumerate(shadows) if s is None or (
            s[0] <= tu1 + eps and s[1] >= tu0 - eps and s[2] <= tv1 + eps and s[3] >= tv0 - eps and s[4] >= nearest - eps)]
        if not chosen:
            continue
        for start in range(0, len(rays), RAY_BATCH):
            batches.append((rays[start:start + RAY_BATCH], chosen))
    return batches


def _cross(a, b):
    return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]


def height_map(origin, u, v, box, step, w=None, bodies=None, out_path=None, doc=None, kind='solid'):
    """A grid of rays from the plane origin + a*u + b*v along w (default u x v): first hits per cell.

    box = [a0, a1, b0, b1] mm in the plane, step mm. Returns {shape, hits, misses, distance range, elapsed}
    and the arrays a, b, distance (NaN for a miss), body (-1 for a miss, index into bodies) and normal;
    out_path writes them to an .npz file instead of returning them.
    """
    import numpy
    u, v = _unit(u), _unit(v)
    w = _unit(w) if w is not None else _unit(_cross(u, v))
    a0, a1, b0, b1 = [float(x) for x in box]
    if not step or step <= 0 or a1 < a0 or b1 < b0:
        # a0 == a1 or b0 == b1 is one line of rays.
        raise ValueError('box is [a0, a1, b0, b1] with a1 >= a0 and b1 >= b0, step > 0')
    a_values = numpy.arange(a0, a1 + step * 0.5, step)
    b_values = numpy.arange(b0, b1 + step * 0.5, step)
    if a_values.size * b_values.size > MAX_RAYS:
        raise ValueError(f'height_map is limited to {MAX_RAYS} rays: use a larger step or a smaller box')
    grid_a, grid_b = numpy.meshgrid(a_values, b_values)
    o = numpy.asarray(origin, dtype=float)
    starts = o + grid_a.reshape(-1, 1) * numpy.asarray(u) + grid_b.reshape(-1, 1) * numpy.asarray(v)
    started = time.perf_counter()
    items, names = _resolve_bodies(bodies, doc, kind)
    hits = ray_cast(starts.tolist(), w, bodies=items, mode='first', doc=doc)
    elapsed = time.perf_counter() - started
    distance = numpy.full(len(hits), numpy.nan)
    body = numpy.full(len(hits), -1, dtype=numpy.int16)
    normal = numpy.full((len(hits), 3), numpy.nan)
    index = {name: i for i, name in enumerate(names)}
    for i, hit in enumerate(hits):
        if hit is not None:
            distance[i] = hit['distance']
            body[i] = index.get(hit['body'], -1)
            normal[i] = hit['normal']
    shape = grid_a.shape
    arrays = {'a': grid_a, 'b': grid_b, 'distance': distance.reshape(shape), 'body': body.reshape(shape),
              'normal': normal.reshape(shape + (3,))}
    found = ~numpy.isnan(distance)
    summary = {'shape': list(shape), 'rays': int(distance.size), 'hits': int(found.sum()),
               'misses': int((~found).sum()), 'bodies': names, 'step_mm': step,
               'distance_min_mm': round(float(distance[found].min()), 6) if found.any() else None,
               'distance_max_mm': round(float(distance[found].max()), 6) if found.any() else None,
               'elapsed_sec': round(elapsed, 3), 'rays_per_sec': round(distance.size / elapsed) if elapsed else None}
    if out_path:
        numpy.savez_compressed(out_path, **arrays, bodies=numpy.array(names), origin=o, u=u, v=v, w=w)
        summary['out_path'] = str(out_path)
        return summary
    return {**summary, **arrays}


from .feature_index import feature_index, insert_at  # noqa: E402  (B3: a fast tree list, work inserted in it)

HELPERS = {'sketch_points_mm': sketch_points_mm, 'spline_points_mm': spline_points_mm,
           'sketch_to_model': sketch_to_model, 'model_to_sketch': model_to_sketch, 'feature_data': feature_data,
           'select': select, 'end_condition_refs': end_condition_refs, 'error_code': error_code,
           'combine': combine, 'rename_body': rename_body, 'modify_definition': modify_definition,
           'ray_cast': ray_cast, 'height_map': height_map, 'face_id': face_id, 'supports': supports, 'cast': cast,
           'as_feature': as_feature, 'as_body': as_body, 'as_sketch': as_sketch,
           'feature_index': feature_index, 'insert_at': insert_at,
           'combine_check': combine_check, 'body_faults': body_faults, 'coincident_faces': coincident_faces}
