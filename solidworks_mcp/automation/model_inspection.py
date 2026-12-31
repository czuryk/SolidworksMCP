"""Targeted native inspection without screenshots or construction geometry."""
import copy
import math

import numpy as np

from ..shape_program import ProgramError
from .com_utils import com_get, typed, command_scope, read_scope, is_rpc_disconnect
from .shape_observation import (require_target, geometry_state, ensure_unchanged,
                                collect_facts, body_signature, document_revision)
from .shape_parametric import global_values
from .shape_sections import validate_sections, measure_sections
from .body_relations import validate_pairs, measure_pairs

NATIVE_METHOD = 'IBody2.GetExtremePoint'
BBOX_METHOD = 'GetExtremePoint+tessellation'
EXTENT_AGREEMENT_MM = .005   # GetExtremePoint and the body's tessellation agree within this.
EXTENT_WARNING_MM = .02      # A larger disagreement is reported with create/edit (NATIVE_EXTENT_DISAGREES).
EXTENT_CACHE_STATES = 4      # Native states (path, configuration, update stamp) whose extents are kept.
FINGERPRINT_DOCUMENTS = 4    # Documents (path, configuration) whose body prints are kept (P1 p. 5).
AXIS_NAMES = 'XYZ'


def extreme_points(body):
    """Six IBody2.GetExtremePoint answers: ({'min', 'max'} bounds, the point of every side) in mm."""
    native = typed(body, 'IBody2')
    bounds = {'min': [], 'max': []}
    points = {'min': [], 'max': []}
    for label, sign in (('min', -1.), ('max', 1.)):
        for axis in range(3):
            direction = [0., 0., 0.]; direction[axis] = sign
            answer = native.GetExtremePoint(*direction)
            if not answer or len(answer) != 4 or not answer[0]:
                raise ProgramError('NATIVE_MEASUREMENT_FAILED', 'GetExtremePoint failed')
            coords = [float(v)*1000 for v in answer[1:]]
            if not all(math.isfinite(v) for v in coords):
                raise ProgramError('NATIVE_MEASUREMENT_FAILED', 'Nonfinite extreme point')
            bounds[label].append(coords[axis])
            points[label].append(coords)
    return bounds, points


def exact_bbox(body):
    """Extents from IBody2.GetExtremePoint alone. Kept for revision fingerprints; it can miss an
    extreme next to an edge (0.13-0.38 mm on lofted bodies): measurements use robust_bbox."""
    return extreme_points(body)[0]


def tessellation_vertices(body):
    """(vertices (N, 3) mm, face index per vertex, faces) of the display tessellation, or None.

    One GetTessTriangles call per face. Tessellation vertices lie on the faces, so they never
    reach beyond the true extent; a chord can stay short of it by the display deviation.
    """
    from .com_lists import body_faces
    faces = body_faces(body, ('GetTessTriangles',), typed)
    chunks, owners = [], []
    for index, face in enumerate(faces):
        try:
            data = face.GetTessTriangles(True)
        except Exception as exc:
            if is_rpc_disconnect(exc):
                raise
            continue
        points = np.asarray(data or (), dtype=float).reshape(-1, 3)
        if len(points):
            chunks.append(points)
            owners.append(np.full(len(points), index, dtype=np.int32))
    if not chunks:
        return None
    return np.vstack(chunks) * 1000., np.concatenate(owners), faces


def _closest_on_face(face, point_mm):
    """Point of a face nearest to a point (mm): IFace2.GetClosestPointOn honours the face boundary."""
    answer = face.GetClosestPointOn(*[float(v) / 1000. for v in point_mm])
    if not answer or len(answer) < 3:
        return None
    point = np.asarray(answer[:3], dtype=float) * 1000.
    return point if np.all(np.isfinite(point)) else None


def refine_extreme(face, start, axis, sign, reach_mm=(50., 5., .5), steps=8):
    """Farthest point of one face along +-axis, climbing from a tessellation vertex.

    Every step asks the face for its point nearest to a point pushed reach_mm along the axis:
    a proximal step that stops where the axis direction is normal to the face (a local
    extreme, on an edge too). Every answer lies on the face, so the result never exceeds the
    true extent. Returns (value, point, last_step_mm) or None when the face cannot answer.
    """
    native = typed(face, 'IFace2')
    if native is None:
        return None
    direction = np.zeros(3)
    direction[axis] = sign
    best = np.asarray(start, dtype=float)
    best_value = float(best[axis]) * sign
    last = 0.
    answered = False
    for reach in reach_mm:
        for _ in range(steps):
            try:
                point = _closest_on_face(native, best + direction * reach)
            except Exception as exc:
                if is_rpc_disconnect(exc):
                    raise
                point = None
            if point is None:
                break
            answered = True
            value = float(point[axis]) * sign
            if value <= best_value + 1e-7:
                break
            last = value - best_value
            best, best_value = point, value
    if not answered:
        return None
    return float(best[axis]), [float(v) for v in best], last


def _feature_name(face):
    try:
        feature = com_get(typed(face, 'IFace2'), 'GetFeature')
        return str(com_get(feature, 'Name')) if feature is not None else None
    except Exception:
        return None


def robust_bbox(body, tolerance_mm=EXTENT_AGREEMENT_MM, mesh=None, refine=True):
    """Extents of a body: GetExtremePoint checked against the body's own tessellation.

    GetExtremePoint alone missed real extremes next to trim and groove edges (Y 11.91 instead of
    12.30, X -9.81 instead of -9.93 on a mirrored body). Tessellation vertices lie on the faces,
    so per side the outer value of both is a lower bound of the true extent; where a vertex
    lies beyond the native point by more than tolerance_mm the extreme is climbed on that face
    (refine_extreme). Returns (bbox {'min', 'max'} mm, report): report has method, uncertainty_mm
    (how far the true extent may still exceed the value), native bounds, the final point of every
    side and the disagreements. Without a tessellation the native answer stays, marked unverified.
    """
    bounds, points = extreme_points(body)
    box = {'min': list(bounds['min']), 'max': list(bounds['max'])}
    report = {'method': NATIVE_METHOD, 'verified': False, 'native': copy.deepcopy(bounds),
              'points': copy.deepcopy(points), 'disagreements': []}
    if mesh is None:
        try:
            mesh = tessellation_vertices(body)
        except Exception as exc:
            if is_rpc_disconnect(exc):
                raise
            mesh = None
    if mesh is None:
        return box, report
    vertices, owners, faces = mesh
    if not len(vertices):
        return box, report
    residuals = []
    for axis in range(3):
        values = vertices[:, axis]
        for side, sign in (('min', -1.), ('max', 1.)):
            index = int(np.argmax(values * sign))
            tessellated = float(values[index])
            native = bounds[side][axis]
            if (tessellated - native) * sign <= tolerance_mm:
                residuals.append(tolerance_mm)
                continue
            face_index = int(owners[index])
            value, point = tessellated, [float(v) for v in vertices[index]]
            refined_by = None
            if refine and 0 <= face_index < len(faces):
                try:
                    climbed = refine_extreme(faces[face_index], vertices[index], axis, sign)
                except Exception as exc:
                    if is_rpc_disconnect(exc):
                        raise
                    climbed = None
                if climbed is not None:
                    span = vertices[owners == face_index]
                    size = float(np.linalg.norm(span.max(axis=0) - span.min(axis=0))) if len(span) else 0.
                    gain = (climbed[0] - tessellated) * sign
                    # A climb far past the tessellation of its own face is not trusted.
                    if -1e-9 <= gain <= max(.1, .01 * size):
                        value, point, refined_by = climbed[0], climbed[1], climbed[2]
            residuals.append(abs(refined_by) if refined_by is not None else max(tolerance_mm, .05))
            box[side][axis] = value
            report['points'][side][axis] = point
            report['disagreements'].append({
                'axis': AXIS_NAMES[axis], 'side': side, 'native': round(native, 5),
                'native_point': [round(v, 5) for v in points[side][axis]],
                'tessellation': round(tessellated, 5), 'value': round(value, 5),
                'point': [round(v, 5) for v in point], 'delta_mm': round(abs(value - native), 5),
                'refined': refined_by is not None, 'face_index': face_index,
                'feature': _feature_name(faces[face_index]) if 0 <= face_index < len(faces) else None})
    report.update(method=BBOX_METHOD, verified=True,
                  uncertainty_mm=round(max(residuals) if residuals else tolerance_mm, 6))
    return box, report


def _cached_mesh(automation, key, name):
    """The tessellation of a body from the mesh cache of the same native state, if one is there."""
    cache = getattr(automation, '_mesh_cache', None)
    if not isinstance(cache, dict) or key is None:
        return None
    for stored_key, meshes in reversed(list(cache.items())):
        try:
            same = (stored_key[0] == key[0] and stored_key[2] == key[1] and stored_key[3] == key[2])
        except (TypeError, IndexError):
            continue
        mesh = (meshes or {}).get(name) if same else None
        if isinstance(mesh, dict) and 'triangles' in mesh and 'faces' in mesh:
            return mesh
    return None


def body_fingerprint(body):
    """What a body is for its exact extents: face and edge counts, the
    approximate box (IBody2.GetBodyBox) and the mass properties (centre, volume, area). Equal prints mean equal
    geometry, so extents measured under an earlier update stamp of the document still hold. None when a read fails.

    Measured on a copy of the car body (13.12.2026, 1477 features, 63 bodies, 10325 faces): the prints of all bodies
    cost 3.1 s (GetMassProperties 48 ms a body, the counts and boxes 0.04 s together), while get_model_context after
    one small feature added at the end measured the extents of every body again: 49.2 s."""
    item = typed(body, 'IBody2') or body
    try:
        props = list(com_get(item, 'GetMassProperties', 1.0) or [])[:5]
        box = list(com_get(item, 'GetBodyBox') or [])[:6]
        counts = (int(com_get(item, 'GetFaceCount')), int(com_get(item, 'GetEdgeCount')))
    except Exception as exc:
        if is_rpc_disconnect(exc):
            raise
        return None
    if len(props) < 5 or len(box) < 6:
        return None
    return counts + tuple(round(float(v), 9) for v in box) + tuple(round(float(v), 12) for v in props)


def _fingerprints(automation, key):
    """{body name: (print, extents)} of the document of a native state key, the latest used kept last."""
    if key is None:
        return None
    table = getattr(automation, '_extent_prints', None)
    if not isinstance(table, dict):
        table = {}
        try:
            automation._extent_prints = table
        except Exception:
            return None
    document = key[:2]
    found = table.pop(document, None)
    table[document] = found if isinstance(found, dict) else {}
    while len(table) > FINGERPRINT_DOCUMENTS:
        del table[next(iter(table))]
    return table[document]


def _reused(value):
    """Extents kept from an earlier measure of an equal body: the geometry (box, points) holds, the face index and
    the feature of a disagreement may not (another face order, a renamed feature: the review of 6.46.0rc34)."""
    box, report = copy.deepcopy(value)
    for item in report.get('disagreements') or []:
        item.pop('face_index', None)
        item.pop('feature', None)
    report['reused'] = True
    return box, report


def _mesh_matches(mesh, faces, body):
    """Whether a cached tessellation can be the body's: one face index per face, and inside the native box (the
    update stamp repeats after a revert, so a mesh of another geometry can sit under the same stamp)."""
    try:
        owners, triangles = np.asarray(mesh['faces']), np.asarray(mesh['triangles'], dtype=float).reshape(-1, 3)
        if not len(owners) or int(owners.max()) + 1 != len(faces):
            return False
        values = [float(v) * 1000. for v in list(com_get(body, 'GetBodyBox', default=None) or [])[:6]]
        if len(values) < 6:
            return True
        low, high = triangles.min(axis=0), triangles.max(axis=0)
        return bool(np.all(low >= np.asarray(values[:3]) - 0.5) and np.all(high <= np.asarray(values[3:6]) + 0.5))
    except Exception as exc:
        if is_rpc_disconnect(exc):
            raise
        return False


def content_key(doc, state):
    """The state of a document for its cached extents: path, configuration and update stamp, and as content_state
    of the revision the feature count, the save flag and the hash of the saved file (the review of 6.46.0rc34: the
    update stamp repeats after a revert, so two geometries could share it; the file hash is kept per size and time)."""
    from .assembly_reading import file_fingerprint
    return (state['path'].lower(), state['configuration'], state['update_stamp'],
            int(com_get(doc, 'GetFeatureCount', default=0) or 0), bool(com_get(doc, 'GetSaveFlag', default=False)),
            file_fingerprint(state['path']))


def body_extents(automation, doc, bodies):
    """{body name: (bbox, report)} by robust_bbox; kept per native state of the document.

    bodies: {name: IBody2}. The state is the path, configuration and native update stamp with the feature count, the
    save flag and the hash of the saved file (content_key), so get_model_context, inspect_model, observe_model and
    export_model of one revision measure each body once. A body whose native extremes cannot be read is left out.
    Under a new state a body whose print (body_fingerprint) equals the one of its last measure keeps those extents
    (6.46.0rc34): after a small change only the changed bodies are measured again; such a report says reused and has
    no face index or feature of the earlier measure.
    """
    try:
        state = geometry_state(doc)
        key = content_key(doc, state)
    except Exception as exc:
        if is_rpc_disconnect(exc):
            raise
        key = None
    cache = getattr(automation, '_extent_cache', None)
    if not isinstance(cache, dict):
        cache = {}
        try:
            automation._extent_cache = cache
        except Exception:
            pass
    stored = dict(cache.get(key) or {}) if key is not None else {}
    prints = _fingerprints(automation, key)
    result = {}
    for name, body in bodies.items():
        if name in stored:
            result[name] = copy.deepcopy(stored[name])
            continue
        fingerprint = body_fingerprint(body) if prints is not None else None
        known = prints.get(name) if prints is not None else None
        if fingerprint is not None and known is not None and known[0] == fingerprint:
            result[name] = _reused(known[1])
            stored[name] = copy.deepcopy(result[name])
            continue
        mesh = None
        cached = _cached_mesh(automation, key, name)
        if cached is not None:
            try:
                from .com_lists import raw_array
                faces = list(raw_array(body, 'GetFaces') or [])
                if _mesh_matches(cached, faces, body):
                    triangles = np.asarray(cached['triangles'], dtype=float)
                    mesh = (triangles.reshape(-1, 3), np.repeat(np.asarray(cached['faces']), 3), faces)
            except Exception as exc:
                if is_rpc_disconnect(exc):
                    raise
                mesh = None
        try:
            value = robust_bbox(body, mesh=mesh)
        except ProgramError:
            continue
        result[name] = value
        stored[name] = copy.deepcopy(value)
        if fingerprint is not None:
            prints[name] = (fingerprint, copy.deepcopy(value))
    if key is not None:
        cache.pop(key, None)
        cache[key] = stored
        while len(cache) > EXTENT_CACHE_STATES:
            del cache[next(iter(cache))]
    return result


def extent_report(report):
    """The public part of a robust_bbox report: method, uncertainty and the disagreements."""
    result = {'bbox_method': report.get('method', NATIVE_METHOD)}
    if report.get('uncertainty_mm') is not None:
        result['bbox_uncertainty_mm'] = report['uncertainty_mm']
    if report.get('disagreements'):
        result['extent_disagreements'] = copy.deepcopy(report['disagreements'])
    return result


def overall_method(reports):
    methods = {report.get('method') for report in reports}
    return BBOX_METHOD if methods == {BBOX_METHOD} else NATIVE_METHOD


def kernel_health(body):
    faults = com_get(typed(body, 'IBody2'), 'Check3')
    if faults is None:
        raise ProgramError('NATIVE_CHECK_UNAVAILABLE', 'Check3 returned no fault report')
    count = int(com_get(typed(faults, 'IFaultEntity'), 'Count'))
    if count < 0:
        raise ProgramError('NATIVE_CHECK_UNAVAILABLE', 'Invalid native fault count')
    return {'method': 'IBody2.Check3', 'fault_count': count, 'passed': count == 0}


# swFaultEntityErrorCode_e of swconst.tlb (SOLIDWORKS 2026).
FAULT_CODES = {
    1: 'swBodyCorrupt', 2: 'swBodyInvalidIdentifiers', 3: 'swBodyInsideOut', 4: 'swBodyRegionsInconsistent',
    5: 'swEdgeNonPeriodicCurve', 6: 'swEdgeNonPeriodicNomGeom', 7: 'swEdgeVertexNotLie',
    8: 'swEdgeVertexNotLieNomGeom', 9: 'swEdgeWrongDir', 10: 'swEdgeWrongDirNomGeom',
    11: 'swEdgeSpcurveOutOfTol', 12: 'swEdgeSpcurveOutOfTolNomGeom', 13: 'swEdgeVerticesTouch',
    14: 'swEdgeBadFaceOrder', 15: 'swEdgeBadWire', 16: 'swFaceBadVertex', 17: 'swFaceBadEdge',
    18: 'swFaceBadEdgeOrder', 19: 'swFaceNoAccomVertex', 20: 'swFaceBadLoops', 21: 'swFaceSelfIntersecting',
    22: 'swFaceBadWireframe', 23: 'swFaceCheckerFailure', 24: 'swFaceFaceInconsistency',
    25: 'swGeomStateSelfIntersect', 26: 'swGeomDegenerate', 27: 'swRegionBadShells',
    28: 'swShellBadTopologyGeometry', 29: 'swShellIntersect', 30: 'swTopolNotG1Continuous',
    31: 'swTopolSizeBoxViolation', 32: 'swTopolStateCheckFail', 33: 'swTopolStateNoGeometry',
    34: 'swEntityStateInvalid', 35: 'swTopolMissingGeometry', 36: 'swEdgeTouchEdge'}
FAULT_DETAIL_LIMIT = 20      # Fault entities described per body.
ENTITY_KINDS = {1: 'edge', 2: 'face', 3: 'vertex'}   # swSelectType_e of IEntity.GetType.


def _round_point(values):
    return [round(float(v), 4) for v in values]


def _face_owner(face, owners):
    name = _feature_name(face)
    return owners.get(name, name) if name else None


def _plane_of(face):
    """'X = 9.955' style description of a planar face, or None."""
    try:
        surface = com_get(typed(face, 'IFace2'), 'GetSurface')
        if not bool(com_get(surface, 'IsPlane')):
            return None
        params = list(com_get(surface, 'PlaneParams') or [])
        if len(params) < 6:
            return None
        normal = np.asarray(params[:3], float)
        length = np.linalg.norm(normal)
        if length < 1e-12:
            return None
        normal = normal / length
        point = np.asarray(params[3:6], float) * 1000.
        axis = int(np.argmax(np.abs(normal)))
        if abs(abs(normal[axis]) - 1) < 1e-6:
            return {'axis': AXIS_NAMES[axis], 'at_mm': round(float(point[axis]), 4),
                    'text': f'{AXIS_NAMES[axis]} = {round(float(point[axis]), 4):g}'}
        return {'normal': _round_point(normal), 'offset_mm': round(float(np.dot(normal, point)), 4),
                'text': f'plane n={_round_point(normal)} d={round(float(np.dot(normal, point)), 4):g}'}
    except Exception:
        return None


def _entity_kind(entity):
    try:
        kind = ENTITY_KINDS.get(int(typed(entity, 'IEntity').GetType()))
        if kind:
            return kind
    except Exception:
        pass
    # Without IEntity.GetType the members tell the kinds apart.
    for kind, interface, member in (('face', 'IFace2', 'GetSurface'), ('face', 'IFace2', 'GetFeature'),
                                    ('edge', 'IEdge', 'GetTwoAdjacentFaces2'), ('edge', 'IEdge', 'GetCurve'),
                                    ('vertex', 'IVertex', 'GetPoint')):
        try:
            wrapped = typed(entity, interface)
            if wrapped is not None and com_get(wrapped, member, default=None) is not None:
                return kind
        except Exception:
            continue
    return 'unknown'


def _edge_point(edge):
    """Middle of an edge: Evaluate2 at the mid parameter, else the middle of its ends (mm)."""
    params = list(com_get(edge, 'GetCurveParams2') or [])
    start = end = None
    if len(params) >= 8:
        start, end = np.asarray(params[:3], float), np.asarray(params[3:6], float)
        middle = (float(params[6]) + float(params[7])) / 2
        for source in (edge, com_get(edge, 'GetCurve', default=None)):
            if source is None:
                continue
            try:
                answer = list(source.Evaluate2(middle, 0) or [])
                if len(answer) >= 3:
                    return _round_point(np.asarray(answer[:3], float) * 1000.)
            except Exception:
                continue
        return _round_point((start + end) / 2 * 1000.)
    return None


def describe_fault(entity, owners):
    """Kind, point, owner and neighbouring components of one IFaultEntity entity."""
    kind = _entity_kind(entity)
    item = {'entity': kind}
    owning, nearby, planes = [], [], []

    def add(target, name):
        if name and name not in target:
            target.append(name)
    errors = []

    def attempt(step):
        # Each read is best effort: a missing point must not hide the owning component.
        try:
            step()
        except Exception as exc:
            if is_rpc_disconnect(exc):
                raise
            errors.append(str(exc)[:120])

    if kind == 'face':
        face = typed(entity, 'IFace2')

        def face_point():
            box = list(com_get(face, 'GetBox', default=None) or [])
            if len(box) >= 6:
                low, high = np.asarray(box[:3], float) * 1000., np.asarray(box[3:6], float) * 1000.
                item['box_mm'] = [_round_point(low), _round_point(high)]
                center = (low + high) / 2
                on_face = _closest_on_face(face, center)
                item['point_mm'] = _round_point(on_face if on_face is not None else center)

        def face_extent():
            # The tessellation bounds the face tightly; GetBox can be loose.
            data = np.asarray(face.GetTessTriangles(True) or (), dtype=float).reshape(-1, 3) * 1000.
            if len(data):
                item['extent_mm'] = [_round_point(data.min(axis=0)), _round_point(data.max(axis=0))]

        def face_neighbours():
            middles = []
            for edge in list(com_get(face, 'GetEdges', default=None) or [])[:24]:
                edge = typed(edge, 'IEdge')
                for other in edge.GetTwoAdjacentFaces2() or []:
                    if other is None:
                        continue
                    add(nearby, _face_owner(other, owners))
                    plane = _plane_of(other)
                    if plane and plane['text'] not in [p['text'] for p in planes]:
                        planes.append(plane)
                if len(middles) < 8:
                    point = _edge_point(edge)
                    if point and point not in middles:
                        middles.append(point)
            if middles:
                item['edge_points_mm'] = middles
        attempt(lambda: add(owning, _face_owner(face, owners)))
        attempt(face_point)
        attempt(face_extent)
        plane = _plane_of(face)
        if plane:
            planes.append(plane)
        attempt(face_neighbours)
    elif kind == 'edge':
        edge = typed(entity, 'IEdge')

        def edge_faces():
            for face in edge.GetTwoAdjacentFaces2() or []:
                if face is None:
                    continue
                add(owning, _face_owner(face, owners))
                plane = _plane_of(face)
                if plane and plane not in planes:
                    planes.append(plane)

        def edge_middle():
            point = _edge_point(edge)
            if point:
                item['point_mm'] = point
        attempt(edge_faces)
        attempt(edge_middle)
    elif kind == 'vertex':
        vertex = typed(entity, 'IVertex')

        def vertex_point():
            point = list(com_get(vertex, 'GetPoint', default=None) or [])
            if len(point) >= 3:
                item['point_mm'] = _round_point(np.asarray(point[:3], float) * 1000.)

        def vertex_faces():
            for face in com_get(vertex, 'GetAdjacentFaces', default=None) or []:
                add(owning, _face_owner(face, owners))
        attempt(vertex_point)
        attempt(vertex_faces)
    if errors and 'point_mm' not in item:
        item['describe_error'] = errors[0]
    item['components'] = owning
    neighbours = [name for name in nearby if name not in owning]
    if neighbours:
        item['neighbour_components'] = neighbours
    if planes:
        item['planes'] = planes
    return item


def fault_report(body, owners, limit=FAULT_DETAIL_LIMIT):
    """(fault count, up to limit described faults) of IBody2.Check3."""
    faults = typed(com_get(typed(body, 'IBody2'), 'Check3'), 'IFaultEntity')
    count = int(com_get(faults, 'Count'))
    items = []
    for index in range(min(count, limit)):
        entity = faults.Entity(index)
        try:
            code = int(faults.ErrorCode(index))
        except Exception:
            code = None
        item = {'index': index, 'error': FAULT_CODES.get(code, f'code_{code}') if code is not None else 'unknown',
                **({'error_code': code} if code is not None else {})}
        if entity is not None:
            item.update(describe_fault(entity, owners))
        # The kernel reports one entity once per fault: the same face with the same code is one place.
        same = next((other for other in items if {k: v for k, v in other.items() if k not in {'index', 'repeats'}} ==
                     {k: v for k, v in item.items() if k != 'index'}), None)
        if same is not None:
            same['repeats'] = same.get('repeats', 1) + 1
            continue
        items.append(item)
    return count, items


def fault_components(body, owners):
    """Shape components whose features own the faulty entities of a body; best effort."""
    try:
        _, items = fault_report(body, owners)
    except Exception:
        return []
    names = []
    for item in items:
        for name in item.get('components') or []:
            if name not in names:
                names.append(name)
    return names


def fault_summary(items):
    """Components that meet at the faults, the planes there and one sentence for the action."""
    pairs, planes, points = [], [], []
    involved = []
    for item in items:
        owning = list(item.get('components') or [])
        names = owning + [n for n in item.get('neighbour_components') or [] if n not in owning]
        for name in names:
            if name not in involved:
                involved.append(name)
        # Every component that owns a faulty entity with every other component that meets it there.
        for first in owning or names[:1]:
            for second in names:
                pair = sorted([first, second])
                if first != second and pair not in pairs:
                    pairs.append(pair)
        for plane in item.get('planes') or []:
            if plane['text'] not in [p['text'] for p in planes]:
                planes.append(plane)
        for point in [item.get('point_mm')] + list(item.get('edge_points_mm') or []):
            if point and point not in points:
                points.append(point)
    return {'involved_components': involved, 'component_pairs': pairs, 'planes': planes,
            'points_mm': points[:FAULT_DETAIL_LIMIT]}


def kernel_fault_brief(automation, doc, names=None, codes_limit=8, unreadable=None):
    """[{body, count, codes}] of the solid bodies the kernel rejects (IBody2.Check3, about
    0.3 s for a whole car body part); names limits the check to those bodies. Two faults "bad loops" (code 20) lived in
    BODY from the early passes and broke every Boolean with it while feature_health answered healthy. unreadable (a
    list) collects the bodies whose Check3 could not be read: they are neither faulty nor checked (the review of
    6.46.0rc21 found them counted as checked and sound)."""
    from .com_lists import every_solid_body, raw_array
    found = []
    for body in every_solid_body(automation, doc):
        name = str(com_get(body, 'Name'))
        if names is not None and name not in names:
            continue
        try:
            # The answer is wrapped only for a body with faults: 5 of the 10 ms a sound body cost.
            faults = raw_array(typed(body, 'IBody2'), 'Check3')
            count = int(raw_array(faults, 'Count'))
            faults = typed(faults, 'IFaultEntity') if count > 0 else None
        except Exception as exc:
            if is_rpc_disconnect(exc):
                raise
            if unreadable is not None:
                unreadable.append(name)
            continue
        if count <= 0:
            continue
        codes = []
        for index in range(min(count, codes_limit)):
            try:
                code = int(faults.ErrorCode(index))
            except Exception:
                continue
            label = FAULT_CODES.get(code, f'code_{code}')
            if label not in codes:
                codes.append(label)
        found.append({'body': name, 'count': count, 'codes': codes})
    return found


def kernel_faults(automation, doc, ownership=None, names=None):
    """Bodies the kernel rejects: every fault (up to 20 a body) with its code, kind, point and components.

    A body with kernel faults cannot be exported and gives unknown fit checks. names limits the
    check to those bodies (the ones an edit changed).
    """
    from .shape_parametric import feature_owners
    owners = feature_owners(ownership)
    found = []
    for body in automation._get_solid_bodies(doc):
        if names is not None and str(com_get(body, 'Name')) not in names:
            continue
        try:
            health = kernel_health(body)
        except ProgramError:
            continue
        if health['passed']:
            continue
        try:
            count, items = fault_report(body, owners)
        except Exception as exc:
            if is_rpc_disconnect(exc):
                raise
            count, items = health['fault_count'], []
        components = []
        for item in items:
            for name in item.get('components') or []:
                if name not in components:
                    components.append(name)
        entry = {'body': str(com_get(body, 'Name')), 'fault_count': count, 'components': components}
        if items:
            entry['faults'] = items
            entry.update(fault_summary(items))
        found.append(entry)
    return found


def nearest_face(body, point_mm, owners=None):
    """The face of a body nearest to a point (mm): index, distance, point on it, feature and component."""
    from .com_lists import body_faces
    owners = owners or {}
    best = None
    for index, face in enumerate(body_faces(body, ('GetClosestPointOn',), typed)):
        try:
            on_face = _closest_on_face(face, point_mm)
        except Exception as exc:
            if is_rpc_disconnect(exc):
                raise
            continue
        if on_face is None:
            continue
        distance = float(np.linalg.norm(on_face - np.asarray(point_mm, float)))
        if best is None or distance < best[0]:
            best = (distance, index, face, on_face)
    if best is None:
        return None
    distance, index, face, on_face = best
    feature = _feature_name(face)
    return {'face_index': index, 'distance_mm': round(distance, 6), 'point_mm': _round_point(on_face),
            **({'feature': feature} if feature else {}),
            **({'component': owners.get(feature, feature)} if feature else {})}


def prefer_contact_pairs(item, contacts):
    """Put the component pairs the draft found touching (COPLANAR_UNION_CONTACT) first, and say so.

    The faces around a fault can belong to a Boolean result (Spokes) as well as to the primitive
    behind it (SpokeDisc); the draft names the primitives that touch.
    """
    involved = set(item.get('involved_components') or []) | set(item.get('components') or [])
    preferred = []
    for contact in contacts or []:
        pair = sorted(contact.get('components') or [])
        if len(pair) == 2 and set(pair) & involved and pair not in preferred:
            preferred.append(pair)
    if not preferred:
        return item
    pairs = item.get('component_pairs') or []
    item['component_pairs'] = preferred + [pair for pair in pairs if pair not in preferred]
    planes = {plane['text'] for plane in item.get('planes') or []}
    for contact in contacts or []:
        for text in contact.get('planes') or [contact.get('plane')]:
            if isinstance(text, str) and text not in planes:
                planes.add(text)
                item.setdefault('planes', []).append({'text': text, 'source': 'draft'})
    item['action'] = fault_action(item)
    return item


def fault_action(item):
    """A concrete sentence for NATIVE_BODY_INVALID: which components meet where, and what to change."""
    pairs = item.get('component_pairs') or []
    # The planes worth naming: those the draft found touching, then axis-aligned ones; at most three.
    ranked = sorted(item.get('planes') or [], key=lambda p: (p.get('source') != 'draft', 'axis' not in p
                                                             and not p['text'][:1] in 'XYZ'))
    preferred = [p for p in ranked if p.get('source') == 'draft' or p['text'][:1] in 'XYZ'] or ranked
    planes = list(dict.fromkeys(plane['text'] for plane in preferred))[:3]
    involved = item.get('involved_components') or item.get('components') or []
    if pairs:
        who = ', '.join(' and '.join(pair) for pair in pairs[:3])
        where = (' in plane ' + ', '.join(planes[:4])) if planes else ''
        return (f'faces of {who} meet at the faulty entities{where}: inputs of a union that touch in a plane '
                'leave an invalid body. Separate the faces by at least 0.01 mm or make the intersection '
                'transversal (let one input cross the other), or revert')
    if involved:
        return (f'the kernel reports faults on faces of {", ".join(involved[:4])}: export_model will refuse this '
                'body and fit checks answer UNKNOWN. Rebuild these components differently (a loft or a Boolean '
                'with nearly coincident faces is the usual cause) or revert')
    return ('the kernel reports faults in this body: export_model will refuse it and fit checks answer UNKNOWN. '
            'A loft or a Boolean with nearly coincident faces is the usual cause; revert or change the program')


PRINTABILITY_KEYS = {'min_wall_mm', 'up', 'up_direction', 'up_by_body', 'contact_tolerance_mm', 'accept', 'scale',
                     'overhang_deg', 'bridge_max_mm', 'min_slot_mm'}


def _scale(value, what):
    if value is None:
        return 1.
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 < value <= 100:
        raise ProgramError('INVALID_ARGUMENT', f'{what} scale is a number in (0, 100]: print mm per model mm')
    return float(value)


INSERTION_SAMPLES = 1500
CONTACT_HIT_MM = 1e-3
SHADED_DEVIATION = 'swImageQualityShadedDeviation'      # 32 in the SW2026 type library
CHORD_FALLBACK_MM = .05


def chord_tolerance(doc):
    """How far the display tessellation may lie from the true faces, in mm: the shaded image quality deviation of
    the document (SW2026: 0.043 mm on a 40 mm part, 0.17 mm on a 240 mm one; the samples of a curved insert floor
    lay up to 0.010 mm inside its host). CHORD_FALLBACK_MM when it cannot be read."""
    from .com_utils import resolve_solidworks_constant
    try:
        extension = typed(typed(doc, 'IModelDoc2').Extension, 'IModelDocExtension')
        value = float(extension.GetUserPreferenceDouble(resolve_solidworks_constant(SHADED_DEVIATION), 0)) * 1000.
    except Exception as exc:
        if is_rpc_disconnect(exc):
            raise
        return CHORD_FALLBACK_MM
    return value if math.isfinite(value) and value > 0 else CHORD_FALLBACK_MM


def insertion_options(value):
    """{body, host, direction, samples} of insertion, or None."""
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) - {'body', 'host', 'direction', 'samples'} or \
            not {'body', 'host', 'direction'} <= set(value):
        raise ProgramError('INVALID_INSERTION', 'insertion is {body, host, direction, samples}')
    if not all(isinstance(value[key], str) and value[key] for key in ('body', 'host')) or value['body'] == value['host']:
        raise ProgramError('INVALID_INSERTION', 'body and host are two different body names')
    direction = value['direction']
    if (not isinstance(direction, list) or len(direction) != 3 or
            any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in direction) or
            sum(float(v) ** 2 for v in direction) < 1e-12):
        raise ProgramError('INVALID_INSERTION', 'direction is [dx, dy, dz], not all zero')
    samples = value.get('samples', INSERTION_SAMPLES)
    if isinstance(samples, bool) or not isinstance(samples, int) or not 50 <= samples <= 20000:
        raise ProgramError('INVALID_INSERTION', 'samples is 50 to 20000')
    length = math.sqrt(sum(float(v) ** 2 for v in direction))
    return {'body': value['body'], 'host': value['host'], 'direction': [float(v) / length for v in direction],
            'samples': samples}


def surface_samples(triangles, count):
    """About count points spread over a tessellated surface: the vertices and, by area, points inside the
    triangles (a box has eight vertices only: 6.45.0rc8 through MCP sampled an insert at 8 points)."""
    triangles = np.asarray(triangles, float).reshape(-1, 3, 3)
    vertices = np.unique(np.round(triangles.reshape(-1, 3), 4), axis=0)
    if len(triangles) == 0:
        return vertices
    areas = .5 * np.linalg.norm(np.cross(triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0]),
                                axis=1)
    total = float(areas.sum())
    extra = []
    if total > 0 and len(vertices) < count:
        budget = count - len(vertices)
        for triangle, area in zip(triangles, areas):
            # A barycentric grid of k steps holds (k + 1)(k + 2) / 2 points; its share of the budget follows the area.
            share = budget * float(area) / total
            k = int(max(1, round(math.sqrt(2 * share))))
            for i in range(k + 1):
                for j in range(k + 1 - i):
                    a, b = i / k, j / k
                    extra.append(triangle[0] + a * (triangle[1] - triangle[0]) + b * (triangle[2] - triangle[0]))
    points = np.unique(np.round(np.vstack([vertices] + ([np.asarray(extra)] if extra else [])), 4), axis=0)
    if len(points) > count:
        points = points[np.linspace(0, len(points) - 1, count).astype(int)]
    return points


def insertion_check(automation, doc, options, revision):
    """V5: does body slide into host along direction? Rays from points of its surface go back along the path (minus
    direction) to the host only: a hit means host material lies in the way. On the car body the agent wrote
    hl_fit_check.py to learn whether a headlight goes into its pocket along the axis."""
    from .native_mesh import document_meshes, mesh_cache_key
    from .script_helpers import ray_cast
    names = {str(com_get(b, 'Name')): b for b in automation._get_solid_bodies(doc)}
    missing = [name for name in (options['body'], options['host']) if name not in names]
    if missing:
        raise ProgramError('BODY_NOT_FOUND', ', '.join(missing), bodies=missing)
    triangles = document_meshes(automation, doc, {options['body']}, cache_key=mesh_cache_key(doc, revision))[
        options['body']]
    points = surface_samples(triangles, options['samples'])
    back = [-v for v in options['direction']]
    tolerance = max(CONTACT_HIT_MM, chord_tolerance(doc))
    rows = ray_cast(points.tolist(), back, bodies=[names[options['host']]], mode='all', doc=doc)
    blocked, contact = [], 0
    for point, row in zip(points.tolist(), rows):
        hits = list(row or [])
        started_inside = False
        # F8: a sample of the tessellation lies inside the host by up to the chord error where a curved face of
        # the body rests on the host (an insert on a curved floor read 30 % blocked): the ray leaves the host at
        # once, and only what lies ahead after that blocks.
        while hits and hits[0].get('kind') == 'exit' and hits[0]['distance'] <= tolerance:
            hits.pop(0)
            started_inside = True
        if not hits:
            contact += started_inside
        elif hits[0]['distance'] <= CONTACT_HIT_MM:
            contact += 1
        else:
            blocked.append((point, hits[0]['distance']))
    blocked.sort(key=lambda item: item[1])
    return {'body': options['body'], 'host': options['host'], 'direction': options['direction'],
            'samples': len(points), 'blocked_share': round(len(blocked) / max(len(points), 1), 4),
            'contact_share': round(contact / max(len(points), 1), 4),
            'blocked_at': [{'point_mm': [round(v, 3) for v in point], 'host_after_mm': round(distance, 4)}
                           for point, distance in blocked[:8]],
            'passes': not blocked, 'contact_tolerance_mm': round(tolerance, 4),
            'method': 'rays from points spread over the tessellated surface of body (its vertices and points inside '
                      'its triangles, by area) back along the insertion path, host only; a ray that leaves the host '
                      'within contact_tolerance_mm (the chord error of the tessellation) is contact'}


def printability_options(value):
    """Normalised {min_wall_mm, up, contact_tolerance_mm, accept, scale} of the request, or None when it is off.

    scale: the model is printed this many times larger; min_wall_mm, contact_tolerance_mm and accept
    min_mm are then print millimetres.
    """
    if value in (None, False):
        return None
    options = {} if value is True else value
    if not isinstance(options, dict) or set(options) - PRINTABILITY_KEYS:
        raise ProgramError('INVALID_ARGUMENT',
                           'printability is true or {min_wall_mm, up, up_direction, up_by_body, contact_tolerance_mm, '
                           'accept, scale, overhang_deg, bridge_max_mm, min_slot_mm}')
    from ..mesh_checks import DEFAULT_MIN_WALL_MM, OVERHANG_DEG, validate_accept
    scale = _scale(options.get('scale'), 'printability')
    overhang = options.get('overhang_deg', OVERHANG_DEG)
    if isinstance(overhang, bool) or not isinstance(overhang, (int, float)) or not 0 < overhang < 90:
        raise ProgramError('INVALID_ARGUMENT', 'overhang_deg is the steepest overhang from the vertical, in (0, 90)')
    # Up with a sign, a direction or {body: up}; bridges. The tool
    # schema has no unions (MCP check of 6.46.0rc58), so a direction comes as up_direction and the per-body map as
    # up_by_body; Python callers may still pass either as up.
    from ..mesh_checks import BRIDGE_MAX_MM, up_vector
    up = options.get('up', 'Y')
    if options.get('up_direction') is not None:
        if 'up' in options:
            raise ProgramError('INVALID_ARGUMENT', 'give up (an axis) or up_direction ([x, y, z]), not both')
        up_vector(options['up_direction'])
        up = [float(v) for v in options['up_direction']]
    others = 'Y'
    if options.get('up_by_body') is not None:
        by_body = options['up_by_body']
        if not isinstance(by_body, dict) or not by_body or isinstance(up, dict):
            raise ProgramError('INVALID_ARGUMENT', 'up_by_body is {body: axis or [x, y, z]} for at least one body; '
                                                   'the bodies it does not list print with up or up_direction')
        others, up = up, dict(by_body)
    for value in list(up.values() if isinstance(up, dict) else [up]) + [others]:
        up_vector(value)
    bridge = options.get('bridge_max_mm', BRIDGE_MAX_MM)
    if isinstance(bridge, bool) or not isinstance(bridge, (int, float)) or not 0 <= bridge <= 100:
        raise ProgramError('INVALID_ARGUMENT', 'bridge_max_mm is 0 (no bridges) to 100')
    slot = options.get('min_slot_mm', 0.)
    if isinstance(slot, bool) or not isinstance(slot, (int, float)) or not 0 <= slot <= 10:
        raise ProgramError('INVALID_ARGUMENT', 'min_slot_mm is 0 (slots are not looked for) to 10')
    return {'min_wall_mm': options.get('min_wall_mm', DEFAULT_MIN_WALL_MM), 'up': up,
            'contact_tolerance_mm': options.get('contact_tolerance_mm', 0.),
            'accept': validate_accept(options.get('accept')), 'overhang_deg': float(overhang),
            'bridge_max_mm': float(bridge), **({'scale': scale} if scale != 1. else {}),
            **({'min_slot_mm': float(slot)} if 'min_slot_mm' in options else {}),
            **({'up_others': others} if isinstance(up, dict) else {})}


def model_print_options(options):
    """Printability thresholds in model millimetres: print millimetres divided by the print scale."""
    scale = options.get('scale', 1.)
    result = {k: v for k, v in options.items() if k != 'scale'}
    if scale != 1.:
        result['min_wall_mm'] = options['min_wall_mm'] / scale
        result['contact_tolerance_mm'] = options['contact_tolerance_mm'] / scale
        from ..print_measures import MIN_SLOT_MM
        result['min_slot_mm'] = options.get('min_slot_mm', MIN_SLOT_MM) / scale
        result['accept'] = [{**rule, 'min_mm': rule['min_mm'] / scale} for rule in options.get('accept') or []]
    return result


def with_print_scale(facts, scale):
    """Printability facts with the print-scale values beside the model ones (model mm x scale)."""
    if scale == 1.:
        return facts
    for wall in facts.get('walls') or []:
        for key in ('min_thickness_mm',):
            if isinstance(wall.get(key), (int, float)):
                wall[key.replace('_mm', '_print_mm')] = round(wall[key] * scale, 4)
        for spot in wall.get('thin_spots') or []:
            if isinstance(spot.get('thickness_mm'), (int, float)):
                spot['thickness_print_mm'] = round(spot['thickness_mm'] * scale, 4)
    for item in facts.get('narrow_slots') or []:
        for spot in item['spots']:
            spot['width_print_mm'] = round(spot['width_mm'] * scale, 4)
    support = facts.get('support') or {}
    for key in ('margin_mm',):
        if isinstance(support.get(key), (int, float)):
            support[key.replace('_mm', '_print_mm')] = round(support[key] * scale, 4)
    facts['print_scale'] = {'scale': scale, 'min_wall_print_mm': round(facts.get('min_wall_mm', 0) * scale, 4),
                            'note': 'thresholds were given in print mm; *_print_mm = model mm x scale'}
    return facts


def scaled_pairs(queries):
    """body_pairs with a print scale: clearance limits in print mm become model mm."""
    result = []
    for query in queries or []:
        scale = _scale(query.get('scale'), 'body_pairs')
        item = {k: v for k, v in query.items() if k != 'scale'}
        for key in ('min_clearance_mm', 'max_clearance_mm'):
            if key in item:
                item[key] = item[key] / scale
        result.append(item)
    return result


def pairs_with_print_scale(facts, queries):
    for fact, query in zip(facts, queries or []):
        scale = query.get('scale')
        if scale in (None, 1):
            continue
        fact['print_scale'] = scale
        for key in ('clearance_mm', 'boundary_distance_mm'):
            if isinstance(fact.get(key), (int, float)):
                fact[key.replace('_mm', '_print_mm')] = round(fact[key] * scale, 6)
        if isinstance(fact.get('intersection_volume_mm3'), (int, float)):
            fact['intersection_volume_print_mm3'] = round(fact['intersection_volume_mm3'] * scale ** 3, 6)
    return facts


def component_boxes(record, names):
    """{component: {'bbox', 'bodies'}} from the draft of the embedded program; COM-free.

    The box is the drafted extent of the component (consumed ones included), the bodies are
    those of the component that finally holds it.
    """
    if not names:
        return {}
    if not record:
        raise ProgramError('COMPONENT_MAPPING_REQUIRED', 'accept by component needs a part with a shape program')
    from ..shape_draft import draft_components
    drafted = draft_components(record['program'])
    mapping = record['native']['components']
    result = {}
    for name in names:
        item = drafted.get(name)
        if item is None or not item['pieces']:
            continue
        import numpy as np
        points = np.vstack(item['pieces'])
        owner, seen = name, set()
        while mapping.get(owner, {}).get('consumed_by') and owner not in seen:
            seen.add(owner)
            owner = mapping[owner]['consumed_by']
        # A drafted box is sampled from the recipe formulas; a little margin keeps its surface inside.
        result[name] = {'bbox': [[float(v) - .05 for v in points.min(axis=0)],
                                 [float(v) + .05 for v in points.max(axis=0)]],
                        'bodies': mapping.get(owner, {}).get('bodies')}
    return result


def tessellation_report(automation, doc, facts, by_name, deviation_mm=.02, record=None):
    """The STL mesh of every body as export_model writes it, checked like the export does.

    A failing body lists defect places (edge samples with their vertices) and whether one of the
    alternative tessellations export_model tries would pass.
    """
    settings = automation._resolve_stl_settings({'quality': 'custom', 'binary': True, 'preserve_origin': True,
                                                 'deviation_mm': deviation_mm, 'angle_tolerance_deg': 10,
                                                 'max_triangles': 1000000}, 'mm')
    # One native STL session for every body and retessellation: one 3MF of the bodies, options set
    # once and restored.
    bodies = {fact['name']: by_name[fact['name']] for fact in facts if fact['name'] in by_name}
    known = {fact['name']: {'bbox': fact['bbox'], 'volume': fact.get('volume')} for fact in facts
             if fact['name'] in bodies}
    with automation._stl_export_scope(doc, settings, bodies=bodies, facts=known) as session:
        report = _tessellation_report(automation, doc, facts, by_name, deviation_mm, settings, record)
        batch = getattr(session, 'batch_report', None)
        if batch:
            report['stl_batch'] = batch
        return report


def _tessellation_report(automation, doc, facts, by_name, deviation_mm, settings, record=None):
    from ..mesh_acceptance import inspect_mesh
    from ..mesh_cleanup import mesh_diagnostics
    from .mesh_health import named_places

    def mesh_of(body, chosen):
        return automation._body_stl_triangles(doc, body, chosen)

    report, failing = [], []
    for index, fact in enumerate(facts):
        body = by_name.get(fact['name'])
        if body is None:
            continue
        automation._runtime.record_progress('tessellation_check', body=fact['name'], index=index, total=len(facts))
        try:
            triangles = mesh_of(body, settings)
            checked = inspect_mesh(triangles, fact.get('volume') or 0., fact['bbox'], deviation_mm,
                                   fact.get('extreme_points_mm'))
        except Exception as exc:
            report.append({'body': fact['name'], 'passed': None, 'error': f'{type(exc).__name__}: {exc}'})
            continue
        item = {'body': fact['name'], 'passed': checked['passed'], 'triangles': checked['triangles']}
        if not checked['passed']:
            failing.append(fact['name'])
            item.update({key: checked[key] for key in ('boundary_edges', 'nonmanifold_edges', 'inconsistent_edges',
                                                       'degenerate_triangles', 'duplicate_triangles',
                                                       'relative_volume_error', 'bbox_max_delta_mm')})
            try:
                diagnostics = mesh_diagnostics(triangles, limit=5)
                # Places with the components beside them, not loose edges.
                item['defect_places'], places = named_places(triangles, record, fact['name'])
                if places > len(item['defect_places']):
                    item['defect_place_count'] = places
                if diagnostics['degenerate_facets']:
                    item['degenerate_at_mm'] = [[round(float(v), 3) for v in triangles[i].mean(axis=0)]
                                                for i in diagnostics['degenerate_facets'][:5]]
            except Exception:
                pass
            from .native_stl import retry_settings
            for trial in retry_settings(settings, deviation_mm):
                try:
                    retried = inspect_mesh(mesh_of(body, trial), fact.get('volume') or 0., fact['bbox'],
                                           deviation_mm, fact.get('extreme_points_mm'))
                except Exception:
                    continue
                if retried['passed']:
                    item['passes_with_retessellation'] = {
                        'deviation_mm': round(trial['deviation_mm'], 5),
                        'angle_tolerance_deg': trial['angle_tolerance_deg'],
                        **({'selection': trial['selection']} if trial.get('selection') else {}),
                        'note': 'export_model tries this tessellation itself'}
                    break
            else:
                item['action'] = ('export_model will refuse this body: move the tangent fillets or faces that meet at '
                                  'the defect places apart (about 0.05 mm), or try mesh_cleanup="bounded"')
        report.append(item)
    writer = 'SolidWorks mesh of each body (one 3MF of the part; STL of its faces when that fails)'
    return {'bodies': report, 'failing': failing, 'passed': not failing and all(r.get('passed') for r in report),
            'deviation_mm': deviation_mm, 'stl_backend': settings['backend'],
            'method': writer + ' with the export settings; the export validator (closed, manifold, oriented, '
                      'no duplicate or degenerate facets, volume within 1 %, bbox)'}


def inspect_model(automation, document_path, expected_revision, components=None,
                  sections=None, precision='summary', body_pairs=None, printability=None, interference=None,
                  insertion=None, motion=None, smoothness=None, full_facts=None, checks=None):
    if precision not in {'summary', 'delivery', 'tessellation'}:
        raise ProgramError('INVALID_ARGUMENT', 'precision must be summary, delivery or tessellation')
    from .assembly_inspection import motion_options
    motion = motion_options(motion)
    printability = printability_options(printability)
    sections = validate_sections(sections)
    body_pairs = validate_pairs(body_pairs)
    from .body_relations import validate_interference
    interference = validate_interference(interference)
    insertion = insertion_options(insertion)
    from .surface_checks import smoothness_options
    smoothness = smoothness_options(smoothness)
    doc, record, revision = require_target(automation, document_path, expected_revision, assembly=True)
    from .assembly_reading import is_assembly
    if is_assembly(doc) and smoothness is not None:
        raise ProgramError('ASSEMBLY_NOT_SUPPORTED', 'smoothness measures the faces of a part: open the part of a '
                           'component', document=str(document_path))
    if is_assembly(doc):
        if motion is not None and 'joints' in motion:
            raise ProgramError('INVALID_ARGUMENT', 'motion joints turn the bodies of a part; an assembly takes '
                               '{moving, axis, angles or travel}', document=str(document_path))
        # Interference and body_pairs of components; AS5: motion.
        from .assembly_inspection import inspect_assembly
        return inspect_assembly(automation, doc, document_path, revision, components, sections, precision,
                                body_pairs, printability, interference, insertion, motion, checks)
    if checks is not None:
        raise ProgramError('ASSEMBLY_REQUIRED', 'checks runs asm.check statements on an assembly: document_path names a '
                           'part (insertion, motion and body_pairs measure its bodies)', document=str(document_path))
    if motion is not None and 'joints' not in motion:
        raise ProgramError('ASSEMBLY_REQUIRED', 'motion {moving, axis} turns or slides components of an assembly: '
                           'document_path names a part, whose bodies move by motion {joints: [{name, bodies, axis, '
                           'angles or travel, parent}]}', document=str(document_path))
    # Every read below is batched in one command scope: outside it each COM call on a large part
    # costs 0.1-0.4 s (a 1151-feature walk took 684 s instead of 6 s).
    with read_scope(automation):
        data = _inspect_bound(automation, doc, record, revision, document_path, components, sections,
                              precision, body_pairs, printability, interference, insertion, smoothness, full_facts)
    if motion is not None:
        # The joints of the bodies of the part, on copies.
        from .part_motion import part_motion
        data['motion'] = part_motion(automation, doc, document_path, motion)
    return data


def exact_extents(automation, doc, facts):
    """Exact extents of every fact (robust_bbox); the approximate box stays as a marked fallback.

    Returns (exact, by_name, reports): reports {name: robust_bbox report} of the measured bodies.
    """
    by_name = {str(com_get(b, 'Name')): b for b in automation._get_solid_bodies(doc)}
    extents = body_extents(automation, doc, {fact['name']: by_name[fact['name']] for fact in facts
                                             if fact['name'] in by_name})
    exact = True
    reports = {}
    for fact in facts:
        measured = extents.get(fact['name'])
        if measured is None:
            fact['bbox_method'] = 'approximate_GetBodyBox'
            exact = False
        else:
            fact['bbox'], reports[fact['name']] = measured
            fact.update(extent_report(measured[1]))
        fact['dimensions_mm'] = [round(b - a, 4) for a, b in zip(fact['bbox']['min'], fact['bbox']['max'])]
    return exact, by_name, reports


MAX_INSPECTED_BODIES = 1000     # bodies a whole-part check (interference, printability) may take; facts in brief


def inspection_scope(automation, doc, components, sections, precision, body_pairs, printability, interference,
                     insertion):
    """The bodies inspect_model reads facts of on a part of more than 64 visible bodies (a
    part of 401 bodies refused every inspection with INVALID_BODY_SCOPE). Checks of named bodies read those only;
    checks of the whole part (interference without bodies, printability, sections, delivery) take every visible body,
    the first 64 with full facts and the others with name and extents. {} keeps the usual scope."""
    if components is not None:
        return {}
    visible = [b for b in automation._get_solid_bodies(doc) or [] if bool(com_get(b, 'Visible', default=True))]
    if len(visible) <= 64:
        return {}
    whole = bool(printability) or bool(sections) or precision != 'summary' or (
        bool(interference) and not interference.get('bodies'))
    if whole:
        return {'max_bodies': MAX_INSPECTED_BODIES, 'full_facts': 64}
    named = []
    for query in body_pairs or []:
        for side in ('a', 'b'):
            if isinstance(query.get(side), dict) and 'body' in query[side]:
                named.append(query[side]['body'])
    if insertion:
        named += [insertion['body'], insertion['host']]
    if interference and interference.get('bodies'):
        named += list(interference['bodies'])
    named = list(dict.fromkeys(named))
    if named and len(named) <= 64:
        return {'body_names': named}
    return {'max_bodies': MAX_INSPECTED_BODIES, 'full_facts': 64}


def _inspect_bound(automation, doc, record, revision, document_path, components, sections, precision,
                   body_pairs, printability, interference=None, insertion=None, smoothness=None, full_facts=None):
    state = geometry_state(doc)
    scope = inspection_scope(automation, doc, components, sections, precision, body_pairs, printability, interference,
                             insertion)
    if full_facts is not None and scope.get('full_facts') is not None:
        # export_model(max_bodies=...) of the finishing pass: every body of the delivery with its full facts (mass
        # properties, kernel), not the first 64 only.
        scope['full_facts'] = max(int(scope['full_facts']), int(full_facts))
    facts, bbox, signature = collect_facts(automation, doc, record, components, revision, **scope)
    facts = [dict(fact) for fact in facts]
    exact, by_name, reports = exact_extents(automation, doc, facts)
    section_facts = measure_sections(automation, doc, record, sections)
    pair_facts = []
    if body_pairs:
        dirty_before = bool(com_get(doc, 'GetSaveFlag'))
        from .native_mesh import mesh_cache_key
        pair_facts = pairs_with_print_scale(measure_pairs(automation, doc, record, scaled_pairs(body_pairs),
                                                          cache_key=mesh_cache_key(doc, revision)),
                                            body_pairs)
        if bool(com_get(doc, 'GetSaveFlag')) != dirty_before:
            raise ProgramError('INSPECTION_STATE_CHANGED', 'Body-pair inspection changed the document dirty state')
    interference_facts = None
    if interference:
        from .body_relations import interference_scan
        dirty_before = bool(com_get(doc, 'GetSaveFlag'))
        interference_facts = interference_scan(automation, doc, interference)
        if bool(com_get(doc, 'GetSaveFlag')) != dirty_before:
            raise ProgramError('INSPECTION_STATE_CHANGED', 'Interference inspection changed the document dirty state')
    insertion_facts = insertion_check(automation, doc, insertion, revision) if insertion else None
    check = None
    if precision == 'delivery':
        from .delivery_check import delivery_check, require_healthy
        progress = getattr(automation._runtime, 'record_progress', None)
        check = delivery_check(automation, doc, document_path, record, revision, state['configuration'],
                               {fact['name']: by_name[fact['name']] for fact in facts},
                               progress=(lambda phase, **details: progress(phase, **details)) if progress else None)
        for fact in facts:
            item = check['bodies'][fact['name']]
            fact['bbox'] = item['bbox']
            for key in ('extent_disagreements', 'bbox_uncertainty_mm'):
                fact.pop(key, None)
            fact.update(extent_report(item.get('extent') or {'method': NATIVE_METHOD}))
            if item.get('extreme_points_mm'):
                fact['extreme_points_mm'] = item['extreme_points_mm']
            fact['dimensions_mm'] = [b-a for a,b in zip(fact['bbox']['min'], fact['bbox']['max'])]
            fact['kernel_health'] = item['kernel_health']
        require_healthy(check)
        exact = True
    tessellation = None
    if precision == 'tessellation':
        if any(fact.get('volume') is None for fact in facts):
            raise ProgramError('INVALID_ARGUMENT', 'precision=tessellation needs the body volumes')
        tessellation = tessellation_report(automation, doc, facts, by_name, record=record)
    bbox = {'min': [min(f['bbox']['min'][i] for f in facts) for i in range(3)],
            'max': [max(f['bbox']['max'][i] for f in facts) for i in range(3)]}
    methods = {fact.get('bbox_method') for fact in facts}
    method = ('approximate_GetBodyBox' if not exact else
              BBOX_METHOD if methods == {BBOX_METHOD} else NATIVE_METHOD)
    print_facts = None
    if printability:
        from ..mesh_checks import printability as check_printability
        from .native_mesh import document_meshes, mesh_cache_key
        boxes = component_boxes(record, [item['component'] for item in printability['accept']
                                         if 'component' in item])
        meshes = document_meshes(automation, doc, {fact['name'] for fact in facts}, detail=True,
                                 cache_key=mesh_cache_key(doc, revision))
        places = component_boxes(record, list((record.get('native') or {}).get('components') or {})) if record and \
            printability.get('min_slot_mm', True) else None
        print_facts = with_print_scale(check_printability(meshes, components=boxes, places=places,
                                                          **model_print_options(printability)),
                                       printability.get('scale', 1.))
    smooth_facts = None
    if smoothness:
        # Curvature, ripples and edge continuity of the faces (surface_checks).
        from .surface_checks import smoothness as measure_smoothness
        wanted = smoothness['bodies'] or [fact['name'] for fact in facts]
        unknown = sorted(set(wanted) - {str(com_get(body, 'Name')) for body in automation._get_solid_bodies(doc)})
        if unknown:
            raise ProgramError('UNKNOWN_BODY', 'smoothness names bodies the part does not have: ' + ', '.join(unknown),
                               bodies=unknown)
        try:
            smooth_facts = measure_smoothness(wanted, grid=smoothness['grid'], edges=smoothness['edges'], doc=doc)
        except ValueError as exc:
            raise ProgramError('SMOOTHNESS_LIMIT', str(exc), bodies=wanted) from exc
    ensure_unchanged(automation, doc, state)
    if body_signature(automation._get_solid_bodies(doc)) != signature or document_revision(doc, record) != revision:
        raise ProgramError('INSPECTION_STATE_CHANGED', 'Native state changed during inspection')
    result = {'document_path': document_path, 'revision': revision, 'configuration': state['configuration'],
              'unit': 'mm', 'bodies': facts, 'bbox': bbox,
              'bbox_method': method,
              'parameters': global_values(doc, record) if record else {}, 'sections': section_facts,
              'body_pairs': pair_facts, **({'printability': print_facts} if print_facts else {}),
              **({'interference': interference_facts} if interference_facts is not None else {}),
              **({'insertion': insertion_facts} if insertion_facts is not None else {}),
              **({'smoothness': smooth_facts} if smooth_facts is not None else {}),
              'acceptance': 'MEASURED_NOT_DELIVERY_VALIDATED', 'cad_entities_created': 0}
    if tessellation is not None:
        result['tessellation'] = tessellation
    if check is not None:
        result['delivery_check'] = {'cache': check['cache'], 'elapsed_ms': check.get('elapsed_ms'),
                                    'kernel_checked': check.get('kernel_checked', []),
                                    'kernel_reused': check.get('kernel_reused', [])}
    return result
