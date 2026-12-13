"""Edges of a body, fillets and chamfers for execute_python.

On the car body a chamfer on the roof edges did not build in four variants and was replaced by a fillet through raw
CreateDefinition(1) and ISimpleFilletFeatureData2; scripts had no way to find an edge but rays. The native
calls are those of the shape compiler (shape_parametric.edge_size_attempt: FeatureFillet3(195, r, ...) on edges with
mark 1, InsertFeatureChamfer(1, type, d, angle, d2, ...)).

6.46.0rc42 (the leftovers of F5) adds the filters loop_of, convex and tangent_chain to edges(), variable-radius and
full-round fillets. Probed on SW2026 SP2.1 before writing (13.12.2026, %TEMP%\\sw-mcp-leftovers\\probes f5a-f5c):
- IFace2.GetLoops gives ILoop2 with IsOuter and GetEdges: the top of a box with a post on it and filleted corners has
  an outer loop of 8 edges and an inner loop of 4;
- convexity: at the middle of an edge the outward normals of its two faces (surface_checks.evaluate) and the direction
  from the edge into the first face (a point 0.01 mm off on the face's side is on it: 0 um against 10 um on the
  other side) tell it: that direction against the second face's normal (-1) is a convex edge, along it (+1) concave;
  the edges between a corner fillet and its side faces have parallel normals (tangent, neither);
- IVertex.GetEdges gives the edges meeting at a vertex (the seed, the arc of a corner fillet and the tangent line down
  the fillet): a tangent chain continues where an edge leaves the vertex the way the other arrived. IEdge.Evaluate2
  over UMinValue..UMaxValue of GetCurveParams3 does not always run from the start vertex to the end (probe f5d: the
  corner arcs of a filleted box ran from end to start, the lines from start to end), so points that need a direction
  are oriented by the vertices first;
- a variable radius: FeatureFillet3(195, r, 0, 0, swFeatureFilletType_VariableRadius = 1, 0, 0, Radii, ...) with the
  edges on mark 1 makes a VarFillet; Radii go to the distinct vertices in the order the edges were selected, start
  then end, a vertex met again skipped (one edge [1, 3]; two edges sharing a vertex [1, 2, 3] in either selection
  order; three edges of a loop [1, 2, 3, 4]). IVariableFilletFeatureData2 reads them back per vertex after
  AccessSelections (which rolls the model back to the feature) and SetRadius + ModifyDefinition changes them; the
  radius varies smoothly (a 20 mm edge from 1 to 3 mm removed 19.2547 mm3, a cubic blend 19.2528, linear 18.5988;
  the fillet face read 1.0024, 1.9962 and 2.9976 mm near the start, middle and end). There are no control points
  between vertices through the API (GetControlPointsCount 0; SetControlPointRadiusAtIndex changed nothing). A
  radius of 12 mm at a corner of a 10 mm block still built without an error;
- a full round: FeatureFillet3(195, 0, 0, 0, swFeatureFilletType_FullRound = 3, ...) with the side faces on marks 2
  and 4 and the middle face on 512 (marks 2/4/8, 2/8/4, 1/2/4 made no feature); a rib 4 mm wide and 20 long lost
  exactly (8 - 2 pi) x 20 = 34.3363 mm3. CreateDefinition(1) + Initialize(3) + SetFaces(3, 4, 5) did the same.
"""

from __future__ import annotations

import hashlib
import math

import pythoncom
from win32com.client import VARIANT

from .com_utils import com_get, create_select_data, is_rpc_disconnect, typed
from .feature_health import error_name, native, wrap
from .script_helpers import _context, as_body, error_code

CHAMFER_ANGLE_DISTANCE, CHAMFER_DISTANCE_DISTANCE = 1, 2     # swChamferType_e
FILLET_OPTIONS = 195            # propagate, uniform radius, attach edges, keep features (the compiler's value)
VARIABLE_RADIUS, FULL_ROUND = 1, 3                           # swFeatureFilletType_e
FULL_ROUND_MARKS = (2, 512, 4)  # side faces 1, middle faces, side faces 2 (probe f5a)
TANGENT_CHAIN_DEG = 1.          # an edge continues a tangent chain where the tangents differ by less than this
SMOOTH_DEG = .5                 # faces whose normals differ by less than this at an edge meet tangentially
SIDE_STEP_MM = .01              # the step off an edge that tells on which side of it a face lies
VERTEX_MM = .01                 # a point given for a variable radius is at a vertex within this distance
END_SAMPLE = .02                # the fillet radius is measured this share of an edge away from its vertex
ON_EDGE_MM = .01                # split_edges: a radius point lies on an edge within this distance
SPLIT_OFFSET_MM = 2.            # split_edges: the sketch of the split line lies this far off the face
EDGE_SAMPLES = 41               # split_edges: points an edge is sampled at to find the point on it
NEAR_SAMPLES = 33               # edges(near=): a curved edge is measured at this many points along it


def _feature_of(face):
    try:
        return str(com_get(com_get(face, 'GetFeature'), 'Name'))
    except Exception:
        return None


def _vertex_mm(vertex):
    point = list(com_get(vertex, 'GetPoint', default=None) or [])
    return [round(float(v) * 1000., 4) for v in point[:3]] if len(point) >= 3 else None


def _length_mm(edge):
    try:
        curve = com_get(edge, 'GetCurve')
        params = com_get(edge, 'GetCurveParams3')
        return round(float(curve.GetLength3(float(params.UMinValue), float(params.UMaxValue))) * 1000., 4)
    except Exception:
        return None


def describe_edge(edge):
    """{edge, edge_id, length_mm, start_mm, end_mm, features} of one edge; edge_id is stable while the geometry is
    (a hash of the ends, the length and the features of the two faces)."""
    edge = wrap(edge)
    # A closed edge (a circle) has no vertices.
    start_vertex = com_get(edge, 'GetStartVertex', default=None)
    end_vertex = com_get(edge, 'GetEndVertex', default=None)
    start = _vertex_mm(start_vertex) if start_vertex is not None else None
    end = _vertex_mm(end_vertex) if end_vertex is not None else None
    faces = [face for face in (com_get(edge, 'GetTwoAdjacentFaces2', default=None) or []) if face is not None]
    features = [_feature_of(face) for face in faces]
    length = _length_mm(edge)
    key = repr((sorted([start or [], end or []]), round(length or 0., 3), sorted(str(f) for f in features)))
    return {'edge': edge, 'edge_id': hashlib.sha1(key.encode()).hexdigest()[:12], 'length_mm': length,
            'start_mm': start, 'end_mm': end, 'features': features, 'faces': faces}


def _distance(point, start, end):
    if start is None and end is None:
        return float('inf')
    if start is None or end is None or start == end:
        anchor = start or end
        return math.dist(point, anchor)
    a, b, p = [float(v) for v in start], [float(v) for v in end], [float(v) for v in point]
    ab = [b[i] - a[i] for i in range(3)]
    t = max(0., min(1., sum((p[i] - a[i]) * ab[i] for i in range(3)) / max(sum(v * v for v in ab), 1e-12)))
    return math.dist(p, [a[i] + t * ab[i] for i in range(3)])


# ---------------------------------------------------------------------------------------------
# Geometry of edges: points, keys, convexity, tangent chains, loops of a face (6.46.0rc42)
# ---------------------------------------------------------------------------------------------

def _unit(vector):
    length = math.sqrt(sum(v * v for v in vector))
    return [v / length for v in vector] if length > 1e-12 else None


def _evaluate_mm(item, t):
    values = list(item.Evaluate2(t, 0) or [])[:3]
    if len(values) < 3:
        raise RuntimeError('IEdge.Evaluate2 gave no point')
    return [float(v) * 1000. for v in values]


def _runs_backward(item, t0):
    """Whether IEdge.Evaluate2 at UMinValue is the END of the edge: probe f5d, a corner arc of a filleted box ran from
    its end vertex to its start over UMinValue..UMaxValue while a line ran from start to end."""
    start = com_get(item, 'GetStartVertex', default=None)
    end = com_get(item, 'GetEndVertex', default=None)
    if start is None or end is None:
        return False
    a, b = _vertex_mm(typed(start, 'IVertex')), _vertex_mm(typed(end, 'IVertex'))
    if a is None or b is None:
        return False
    first = _evaluate_mm(item, t0)
    return math.dist(first, b) < math.dist(first, a)


def _edge_points(edge, fractions, oriented=True):
    """Points (mm) of an edge at shares of its parameter range, from its start vertex to its end vertex (oriented;
    IEdge.Evaluate2 over GetCurveParams3 may run the other way); oriented=False takes the parameter's own way."""
    item = typed(wrap(edge), 'IEdge')
    params = com_get(item, 'GetCurveParams3')
    t0, t1 = float(params.UMinValue), float(params.UMaxValue)
    if oriented and _runs_backward(item, t0):
        t0, t1 = t1, t0
    return [_evaluate_mm(item, t0 + (t1 - t0) * share) for share in fractions]


def _edge_key(edge):
    """An identity of an edge between two COM wrappers of it: its points at a quarter, the middle and three
    quarters (rounded to 0.1 um), in either direction."""
    points = [tuple(round(v, 4) for v in point) for point in _edge_points(edge, (.25, .5, .75), oriented=False)]
    return tuple(min(points, points[::-1]))


def _outward_normal(face, point_mm):
    """(the point of the face nearest to point_mm in mm, the outward unit normal there)."""
    from .surface_checks import _closest, _reversed, _surface, evaluate
    on = _closest(face, point_mm)
    normal = evaluate(face, _surface(face), _reversed(face), on)[0]
    return [v * 1000. for v in on], normal


def _gap(face, point_mm):
    """Distance (mm) from a point to a face (IFace2.GetClosestPointOn)."""
    from .surface_checks import _closest
    return math.dist([v * 1000. for v in _closest(face, point_mm)], point_mm)


def edge_convexity(edge):
    """How the two faces of an edge meet at its middle: {'convexity': 'convex' | 'concave' | 'smooth',
    'dihedral_deg'} with the angle through the material (90 at an edge of a box, 270 inside an L, 180 where the faces
    are tangent), or None for an edge with one face (the boundary of a sheet) or when it cannot be read. Probe f5a:
    the direction from the edge into its first face points against the second face's outward normal at a convex
    edge and along it at a concave one."""
    item = typed(wrap(edge), 'IEdge')
    faces = [typed(face, 'IFace2') for face in (com_get(item, 'GetTwoAdjacentFaces2', default=None) or [])
             if face is not None]
    if len(faces) != 2:
        return None
    try:
        before, middle, after = _edge_points(item, (.499, .5, .501), oriented=False)
        tangent = _unit([b - a for a, b in zip(before, after)])
        if tangent is None:
            return None
        normals = [_outward_normal(face, middle)[1] for face in faces]
        cosine = max(-1., min(1., sum(a * b for a, b in zip(*normals))))
        between = math.degrees(math.acos(cosine))
        if between < SMOOTH_DEG:
            return {'convexity': 'smooth', 'dihedral_deg': 180.}
        n1, n2 = normals
        side = _unit([n1[1] * tangent[2] - n1[2] * tangent[1], n1[2] * tangent[0] - n1[0] * tangent[2],
                      n1[0] * tangent[1] - n1[1] * tangent[0]])
        if side is None:
            return None
        gaps = [_gap(faces[0], [middle[i] + sign * SIDE_STEP_MM * side[i] for i in range(3)]) for sign in (1., -1.)]
        into = side if gaps[0] <= gaps[1] else [-v for v in side]
        convex = sum(a * b for a, b in zip(into, n2)) < 0.
    except Exception as exc:
        if is_rpc_disconnect(exc):
            raise
        return None
    return {'convexity': 'convex' if convex else 'concave',
            'dihedral_deg': round(180. - between if convex else 180. + between, 4)}


def _ends(edge):
    """[(point mm, unit direction leaving that end along the edge)] of the vertices of an edge (none for a circle)."""
    item = typed(wrap(edge), 'IEdge')
    start, end = com_get(item, 'GetStartVertex', default=None), com_get(item, 'GetEndVertex', default=None)
    if start is None and end is None:
        return []
    first, after_first, before_last, last = _edge_points(item, (0., 1e-3, 1. - 1e-3, 1.))
    found = []
    for vertex, (here, ahead) in ((start, (first, after_first)), (end, (last, before_last))):
        if vertex is None:
            continue
        direction = _unit([b - a for a, b in zip(here, ahead)])
        point = _vertex_mm(typed(vertex, 'IVertex'))
        if direction is not None and point is not None:
            found.append((typed(vertex, 'IVertex'), point, direction))
    return found


def _tangent_chain(seed, limit=200):
    """The edges that continue the edge seed with the same tangent where they meet (SolidWorks' tangent
    propagation): seed first, then outward from it; IVertex.GetEdges gives the edges at each vertex, and an edge
    continues the chain where it leaves the vertex the way the other arrived (within TANGENT_CHAIN_DEG)."""
    start = wrap(seed)
    chain, seen, queue = [start], {_edge_key(start)}, [start]
    limit_cos = math.cos(math.radians(TANGENT_CHAIN_DEG))
    while queue and len(chain) < limit:
        edge = queue.pop(0)
        for vertex, point, away in _ends(edge):
            for other in list(com_get(vertex, 'GetEdges', default=None) or []):
                other = wrap(other)
                key = _edge_key(other)
                if key in seen:
                    continue
                leaving = [direction for _, at, direction in _ends(other) if math.dist(at, point) <= VERTEX_MM]
                # A smooth continuation leaves the vertex opposite to the way this edge leaves it.
                if any(-sum(a * b for a, b in zip(away, direction)) >= limit_cos for direction in leaving):
                    seen.add(key)
                    chain.append(other)
                    queue.append(other)
    return chain[:limit]


def _face_of(target, body):
    """A face from a face object, a ray hit or edges() item with 'face', or a point [x, y, z] mm: the face of body
    nearest to it."""
    if isinstance(target, dict):
        target = target.get('face')
    if target is None:
        raise ValueError('loop_of is a face, a ray hit with face, or a point [x, y, z] mm on the body')
    if isinstance(target, (list, tuple)) and len(target) == 3 and all(isinstance(v, (int, float)) for v in target):
        point = [float(v) for v in target]
        faces = [typed(face, 'IFace2') for face in list(com_get(native(body, 'IBody2'), 'GetFaces', default=None) or [])]
        if not faces:
            raise ValueError('the body has no faces')
        return min(faces, key=lambda face: _gap(face, point))
    return typed(wrap(target), 'IFace2')


def face_loops(face):
    """[(outer, [edges])] of a face: IFace2.GetLoops, ILoop2.IsOuter and ILoop2.GetEdges (probe f5a)."""
    found = []
    for loop in list(com_get(typed(wrap(face), 'IFace2'), 'GetLoops', default=None) or []):
        loop = typed(loop, 'ILoop2')
        found.append((bool(loop.IsOuter()), [wrap(edge) for edge in list(loop.GetEdges() or [])]))
    return found


def _near_mm(point, info):
    """Distance from point to an edge (a describe_edge item): to its segment when it is straight, else to points
    along it (6.46.0rc52: the chord stood for a curved edge, so the straight side of a D boss came before its arc at
    the middle of the arc, and a circle, without vertices, was never near)."""
    start, end, length = info.get('start_mm'), info.get('end_mm'), info.get('length_mm')
    if start is not None and end is not None and length is not None and abs(length - math.dist(start, end)) <= 1e-6:
        return _distance(point, start, end)
    try:
        polyline = _edge_points(info['edge'], [i / (NEAR_SAMPLES - 1.) for i in range(NEAR_SAMPLES)])
    except Exception as exc:
        if is_rpc_disconnect(exc):
            raise
        return _distance(point, start, end)
    return _along(point, polyline)[0]


def _edge_of(target, body):
    """An edge from an edge object or edges() item, or a point [x, y, z] mm: the edge of body nearest to it."""
    if isinstance(target, dict):
        target = target.get('edge')
    if isinstance(target, (list, tuple)) and len(target) == 3 and all(isinstance(v, (int, float)) for v in target):
        point = [float(v) for v in target]
        candidates = [describe_edge(edge) for edge in list(com_get(native(body, 'IBody2'), 'GetEdges', default=None)
                                                            or [])]
        if not candidates:
            raise ValueError('the body has no edges')
        return min(candidates, key=lambda info: _near_mm(point, info))['edge']
    if target is None:
        raise ValueError('tangent_chain is an edge, an edges() item or a point [x, y, z] mm')
    return wrap(target)


def edges(body, between=None, of_feature=None, near=None, longer_than=None, loop_of=None, convex=None,
          tangent_chain=None, limit=200, doc=None):
    """Edges of a body: between=(feature A, feature B) where a face of A meets a face of B; of_feature=name where a
    face of that feature is on one side; near=[x, y, z] mm sorts by distance (nearest first); longer_than=mm;
    loop_of=face (or a ray hit, or a point mm: the nearest face) the edges of that face's loops, each with outer
    True/False; convex=True the convex edges, False the concave ones (each with convexity and dihedral_deg; smooth
    edges are neither); tangent_chain=edge (or an edges() item, or a point mm: the nearest edge) that edge and those
    continuing it tangentially. Each is {edge, edge_id, length_mm, start_mm, end_mm, features}."""
    automation, doc = _context(doc)
    item = as_body(body, doc)
    candidates = list(com_get(native(item, 'IBody2'), 'GetEdges', default=None) or [])
    outer = None
    if loop_of is not None:
        outer = {}
        candidates = []
        for is_outer, members in face_loops(_face_of(loop_of, item)):
            for edge in members:
                outer[_edge_key(edge)] = is_outer
                candidates.append(edge)
    if tangent_chain is not None:
        chain = _tangent_chain(_edge_of(tangent_chain, item))
        if outer is not None:
            keys = {_edge_key(edge) for edge in chain}
            candidates = [edge for edge in candidates if _edge_key(edge) in keys]
        else:
            candidates = chain
    found = []
    for edge in candidates:
        info = describe_edge(edge)
        if between is not None and not (set(between) <= set(info['features']) and len(set(info['features'])) == 2):
            continue
        if of_feature is not None and of_feature not in info['features']:
            continue
        if longer_than is not None and (info['length_mm'] or 0.) <= float(longer_than):
            continue
        if outer is not None:
            info['outer'] = outer.get(_edge_key(info['edge']))
        if convex is not None:
            shape = edge_convexity(info['edge'])
            if shape is None or shape['convexity'] != ('convex' if convex else 'concave'):
                continue
            info.update(shape)
        found.append(info)
    if near is not None:
        point = [float(v) for v in near]
        for info in found:
            info['distance_mm'] = round(_near_mm(point, info), 4)
        found.sort(key=lambda info: info['distance_mm'])
    for info in found:
        info.pop('faces', None)
    return found[:max(1, int(limit))]


def _edge_objects(items):
    result = []
    for item in items if isinstance(items, (list, tuple)) else [items]:
        result.append(item['edge'] if isinstance(item, dict) else wrap(item))
    return result


def _delete(doc, feature):
    doc.ClearSelection2(True)
    done = bool(native(feature, 'IFeature').Select2(False, 0)) and bool(
        typed(typed(doc, 'IModelDoc2').Extension, 'IModelDocExtension').DeleteSelection2(0))
    doc.ClearSelection2(True)
    return done


def _attempt(doc, kind, edge_list, size, d2=None, angle=None):
    doc.ClearSelection2(True)
    for index, edge in enumerate(edge_list):
        if not typed(edge, 'IEntity').Select4(index > 0, create_select_data(doc, 1)):
            doc.ClearSelection2(True)
            return None, 'SELECTION_FAILED'
    manager = native(doc.FeatureManager, 'IFeatureManager')
    if kind == 'fillet':
        feature = manager.FeatureFillet3(FILLET_OPTIONS, size / 1000., 0., 0., 0, 0, 0, 0, 0, 0, 0, 0, 0, 0)
    elif d2 is not None:
        feature = manager.InsertFeatureChamfer(1, CHAMFER_DISTANCE_DISTANCE, size / 1000., 0., d2 / 1000., 0., 0., 0.)
    else:
        feature = manager.InsertFeatureChamfer(1, CHAMFER_ANGLE_DISTANCE, size / 1000., math.radians(angle or 45.),
                                               0., 0., 0., 0.)
    doc.ClearSelection2(True)
    if feature is None:
        return None, 'NO_FEATURE'
    expected = 'Fillet' if kind == 'fillet' else 'Chamfer'
    if str(com_get(feature, 'GetTypeName2', default='')) != expected:
        _delete(doc, feature)
        return None, 'NO_FEATURE'
    return feature, None


def _narrowest_face_mm(edge_list):
    """The smallest extent of the faces next to the edges (a face box, mm): a fillet or chamfer wider than it
    cannot build (car body: a chamfer of 0.25 mm on a wall of 0.27 mm)."""
    widths = []
    for edge in edge_list:
        for face in com_get(edge, 'GetTwoAdjacentFaces2', default=None) or []:
            if face is None:
                continue
            box = [float(v) * 1000. for v in (com_get(face, 'GetBox', default=None) or [])[:6]]
            if len(box) == 6:
                spans = sorted(abs(box[i + 3] - box[i]) for i in range(3))
                usable = [span for span in spans if span > 1e-4]
                if usable:
                    widths.append(usable[0])
    return round(min(widths), 4) if widths else None


def _round_edges(kind, name, items, size, d2=None, angle=None, doc=None):
    automation, doc = _context(doc)
    edge_list = _edge_objects(items)
    if not edge_list:
        raise ValueError(f'{kind} needs at least one edge')
    from .build_helpers import body_names_now, keep_body_names
    if name:
        from .build_helpers import exists
        if exists(name, doc):
            return {'ok': False, 'reason': 'NAME_TAKEN', 'feature': name, 'part_changed': False}
    names_before = body_names_now(doc)
    feature, reason = _attempt(doc, kind, edge_list, float(size), d2, angle)
    if feature is not None:
        code, warning = error_code(feature, doc)
        if code and not warning:
            _delete(doc, feature)
            feature, reason = None, 'FEATURE_ERROR'
    if feature is not None:
        label = str(com_get(feature, 'Name'))
        if name:
            from .build_helpers import rename_feature
            label = rename_feature(feature, name, doc)['name']
        answer = {'ok': True, 'feature': label, 'edges': len(edge_list), 'size_mm': float(size), 'part_changed': True}
        # The body is called after the new feature unless it has a name of its own: it keeps its name.
        kept = keep_body_names(names_before, doc)
        if kept:
            answer['name_kept'] = kept
        return answer
    answer = {'ok': False, 'reason': reason, 'edges': len(edge_list), 'size_mm': float(size), 'part_changed': False}
    if reason == 'SELECTION_FAILED':
        return answer
    narrowest = _narrowest_face_mm(edge_list)
    if narrowest is not None:
        answer['narrowest_face_mm'] = narrowest
    # The largest size that builds, by halving (each trial deleted again).
    tried, buildable, value = [], None, float(size) / 2.
    for _ in range(3):
        tried.append(round(value, 4))
        trial, _reason = _attempt(doc, kind, edge_list, value, d2 * value / float(size) if d2 else None, angle)
        if trial is not None:
            _delete(doc, trial)
            buildable = round(value, 4)
            break
        value /= 2.
    answer['tried_mm'] = tried
    if buildable is not None:
        answer['buildable_size_mm'] = buildable
        answer['hint'] = f'{kind} {size} mm does not build here; {buildable} mm does'
    elif narrowest is not None and narrowest <= float(size):
        answer['hint'] = f'the narrowest face next to the edges is {narrowest} mm, not wider than {size} mm'
    return answer


def fillet(name, edge_items, radius, doc=None, split_edges=False):
    """A fillet on edges (objects or edges() items): radius a number for a constant radius, or [(point, r), ...] a
    radius at every vertex of the edges (a variable-radius fillet, VarFillet: the points within 0.01 mm of the
    vertices; edges() items name them start_mm and end_mm; the radius blends smoothly between them). SolidWorks takes
    no radius between vertices through the API (the control points of FeatureFillet3 and IVariableFilletFeatureData2
    did nothing: probes f5b, f5e of 13.12.2026), so such a point is refused unless split_edges=True: then a split line
    across a flat face next to the edge makes it a vertex first (6.46.0rc52; a plane, a sketch and the split
    <name>_split<k>, which stays on the face; split, as the answer says). {ok, feature, ...}; a refusal names the
    narrowest neighbouring face and the largest radius (or share of the radii) that builds (halving, deleted again)
    and deletes the splits it made."""
    if isinstance(radius, (list, tuple)):
        return _variable_fillet(name, edge_items, radius, doc, split_edges=split_edges)
    return _round_edges('fillet', name, edge_items, radius, doc=doc)


def chamfer(name, edge_items, d1, d2=None, angle=45., doc=None):
    """A chamfer on edges: distance d1 and angle (degrees), or two distances d1, d2 (mm); refusal as fillet."""
    return _round_edges('chamfer', name, edge_items, d1, d2=d2, angle=angle, doc=doc)


# ---------------------------------------------------------------------------------------------
# Variable-radius and full-round fillets (6.46.0rc42)
# ---------------------------------------------------------------------------------------------

def _array(values):
    return VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, [float(v) for v in values])


def _radius_pairs(pairs):
    found = []
    for pair in pairs:
        try:
            point, radius = pair
            point = [float(v) for v in point]
            radius = float(radius)
        except (TypeError, ValueError):
            raise ValueError('a variable radius is [(point [x, y, z] mm, radius mm), ...]') from None
        if len(point) != 3 or not radius > 0:
            raise ValueError('a variable radius is [(point [x, y, z] mm, radius mm > 0), ...]')
        found.append((point, radius))
    if not found:
        raise ValueError('a variable radius needs (point, radius) pairs')
    return found


def _vertex_order(edge_list):
    """The distinct vertices of the edges in the order FeatureFillet3 gives them Radii: the edges in selection order,
    start then end, a vertex met again skipped (probes f5b, f5c). [(point mm, sample point mm near it on its edge)]."""
    order = []
    for edge in edge_list:
        item = typed(wrap(edge), 'IEdge')
        start, end = com_get(item, 'GetStartVertex', default=None), com_get(item, 'GetEndVertex', default=None)
        if start is None or end is None:
            raise ValueError('a closed edge (a circle) has no vertex for a variable radius: give one radius')
        near_start, near_end = _edge_points(item, (END_SAMPLE, 1. - END_SAMPLE))
        for vertex, sample in ((start, near_start), (end, near_end)):
            point = _vertex_mm(typed(vertex, 'IVertex'))
            if point is not None and not any(math.dist(point, known) <= VERTEX_MM for known, _ in order):
                order.append((point, sample))
    return order


def _match_radii(order, wanted):
    """The radius of each vertex in order from the (point, radius) pairs; every vertex needs one and every point
    must be a vertex (no radius between vertices through the API)."""
    radii, used, missing = [], set(), []
    for point, _ in order:
        matches = [index for index, (given, _) in enumerate(wanted) if math.dist(given, point) <= VERTEX_MM]
        if not matches:
            missing.append(point)
            continue
        radii.append(wanted[matches[0]][1])
        used.update(matches)
    if missing:
        raise ValueError(f'a variable radius needs a radius at every vertex of the edges; none given at {missing}')
    stray = [wanted[index][0] for index in range(len(wanted)) if index not in used]
    if stray:
        raise ValueError(f'the radius points {stray} are not vertices of the edges: SolidWorks takes a variable radius '
                         'at vertices only through the API; split_edges=True makes them vertices with a split line '
                         'across a flat face next to the edge (the line stays on the face)')
    return radii


def _cross(a, b):
    return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]


def _split_geometry(point, tangent, normal, box):
    """(plane origin, line start, line end) mm that split a flat face with this normal across an edge at point: a line
    in a plane SPLIT_OFFSET_MM off the face, square to the edge, longer than the face (box: its [x1, y1, z1, x2, y2,
    z2] mm). The split line projects it onto the face along the normal."""
    n, t = _unit(normal), _unit(tangent)
    across = _unit(_cross(n, t)) if n is not None and t is not None else None
    if across is None:
        raise ValueError('the edge runs along the normal of its face: no split line crosses it')
    reach = math.dist(box[:3], box[3:]) + 1.
    origin = [float(point[i]) + n[i] * SPLIT_OFFSET_MM for i in range(3)]
    return (origin, [origin[i] - across[i] * reach for i in range(3)], [origin[i] + across[i] * reach for i in range(3)])


def _along(point, polyline):
    """(distance from point to the polyline, length along it to the nearest place) mm."""
    best, walked = (float('inf'), 0.), 0.
    for a, b in zip(polyline, polyline[1:]):
        gap = _distance(point, a, b)
        if gap < best[0]:
            ab = [b[i] - a[i] for i in range(3)]
            share = max(0., min(1., sum((point[i] - a[i]) * ab[i] for i in range(3)) / max(sum(v * v for v in ab), 1e-12)))
            best = (gap, walked + share * math.dist(a, b))
        walked += math.dist(a, b)
    return best


def _tangent_at(point, polyline):
    """The direction of the polyline's segment nearest to point (an arc's tangent there, not that of a segment found
    by the chord: 6.46.0rc52 first split an arc at 45 degrees with a line that crossed it again at 139.5)."""
    a, b = min(zip(polyline, polyline[1:]), key=lambda pair: _distance(point, pair[0], pair[1]))
    return [b[i] - a[i] for i in range(3)]


def _flat_face(edge):
    """(face, outward normal) of a flat face next to the edge, or (None, None)."""
    for face in list(com_get(typed(wrap(edge), 'IEdge'), 'GetTwoAdjacentFaces2', default=None) or []):
        if face is None:
            continue
        surface = com_get(typed(face, 'IFace2'), 'GetSurface', default=None)
        if surface is not None and bool(com_get(typed(surface, 'ISurface'), 'IsPlane', default=False)):
            normal = list(com_get(typed(face, 'IFace2'), 'Normal', default=None) or [])
            if len(normal) == 3:
                return face, [float(v) for v in normal]
    return None, None


def _split_at(doc, name, edge_list, points):
    """Make each point a vertex of the edge it lies on: a split line across a flat face next to the edge (6.46.0rc52;
    probe f5f: the top face of a block split at 30 % of its front edge, a variable fillet 1 / 2.5 / 1 mm over both
    pieces measured 1.0017 / 2.498 / 1.0018 mm). (the pieces of the edges in their order, [{at, feature}], features
    made in order, refusal or None)."""
    from .build_helpers import feature
    from .build_surfaces import plane, sketch, split_line
    samples = [_edge_points(edge, [i / (EDGE_SAMPLES - 1.) for i in range(EDGE_SAMPLES)]) for edge in edge_list]
    first = list(com_get(typed(wrap(edge_list[0]), 'IEdge'), 'GetTwoAdjacentFaces2', default=None) or [])
    owner = com_get(typed(next(face for face in first if face is not None), 'IFace2'), 'GetBody', default=None)

    def pieces():
        found = []
        for edge in list(com_get(typed(owner, 'IBody2'), 'GetEdges', default=None) or []):
            middle = _edge_points(edge, (.5,))[0]
            for index, polyline in enumerate(samples):
                gap, along = _along(middle, polyline)
                if gap <= ON_EDGE_MM:
                    found.append((index, along, edge))
                    break
        return [edge for _, _, edge in sorted(found, key=lambda entry: entry[:2])]
    made, splits = [], []
    for number, point in enumerate(points, 1):
        near = []
        for edge in pieces():
            polyline = _edge_points(edge, [i / (EDGE_SAMPLES - 1.) for i in range(EDGE_SAMPLES)])
            gap, along = _along(point, polyline)
            near.append((gap, along, polyline, edge))
        if not near or min(near, key=lambda entry: entry[0])[0] > ON_EDGE_MM:
            return None, splits, made, {'ok': False, 'reason': 'POINT_OFF_EDGES', 'point': point,
                                        'hint': 'a radius point lies on one of the edges', 'part_changed': False}
        gap, along, polyline, edge = min(near, key=lambda entry: entry[0])
        face, normal = _flat_face(edge)
        if face is None:
            return None, splits, made, {'ok': False, 'reason': 'NO_FLAT_FACE', 'point': point,
                                        'hint': 'split_edges needs a flat face next to the edge', 'part_changed': False}
        tangent = _tangent_at(point, polyline)
        box = [float(v) * 1000. for v in list(com_get(typed(face, 'IFace2'), 'GetBox', default=None) or [])[:6]]
        origin, start, end = _split_geometry(point, tangent, normal, box)
        base = f'{name}_split{number}'
        answer = plane(base + '_plane', origin=origin, normal=normal)
        if not answer.get('ok'):
            return None, splits, made, {'ok': False, 'reason': 'SPLIT_FAILED', 'point': point, 'step': 'plane',
                                        'part_changed': False}
        made.append(answer.get('feature') or base + '_plane')
        with sketch(base + '_plane', base + '_sketch', hide=True) as drawing:
            drawing.line(start, end)
        made.append(base + '_sketch')
        answer = split_line(base, base + '_sketch', faces=[face])
        if not answer.get('ok'):
            return None, splits, made, {'ok': False, 'reason': 'SPLIT_FAILED', 'point': point,
                                        'split': {key: answer.get(key) for key in ('reason', 'hint')},
                                        'part_changed': False}
        made.append(answer['feature'])
        splits.append({'at': [round(float(v), 4) for v in point], 'feature': answer['feature']})
    return pieces(), splits, made, None


def _undo_made(doc, made):
    """Delete the features made, newest first; the names that stayed."""
    from .build_helpers import feature
    kept = []
    for done in reversed(made):
        item = feature(done, doc)
        if item is not None and not _delete(doc, item):
            kept.append(done)
    return kept


def _attempt_variable(doc, edge_list, radii):
    doc.ClearSelection2(True)
    for index, edge in enumerate(edge_list):
        if not typed(edge, 'IEntity').Select4(index > 0, create_select_data(doc, 1)):
            doc.ClearSelection2(True)
            return None, 'SELECTION_FAILED'
    zeros = [0.] * len(radii)
    feature = native(doc.FeatureManager, 'IFeatureManager').FeatureFillet3(
        FILLET_OPTIONS, radii[0] / 1000., 0., 0., VARIABLE_RADIUS, 0, 0, _array([r / 1000. for r in radii]),
        _array(zeros), _array(zeros), _array(zeros), None, None, None)
    doc.ClearSelection2(True)
    if feature is None:
        return None, 'NO_FEATURE'
    if str(com_get(feature, 'GetTypeName2', default='')) != 'VarFillet':
        _delete(doc, feature)
        return None, 'NO_FEATURE'
    return feature, None


def _definition(feature):
    return typed(com_get(native(feature, 'IFeature'), 'GetDefinition'), 'IVariableFilletFeatureData2')


def _fillet_vertices(data):
    """[(IVertex, point mm)] of the edges of a variable fillet definition (after AccessSelections), each once."""
    found = []
    for index in range(int(com_get(data, 'FilletEdgeCount'))):
        edge = typed(data.GetFilletEdgeAtIndex(index), 'IEdge')
        for vertex in (com_get(edge, 'GetStartVertex', default=None), com_get(edge, 'GetEndVertex', default=None)):
            if vertex is None:
                continue
            point = _vertex_mm(typed(vertex, 'IVertex'))
            if point is not None and not any(math.dist(point, known) <= VERTEX_MM for _, known in found):
                found.append((vertex, point))
    return found


def _read_radii(doc, feature):
    """[(point mm, radius mm)] the variable fillet keeps at its vertices (IVariableFilletFeatureData2.GetRadius;
    AccessSelections rolls the model back to the feature until ReleaseSelectionAccess)."""
    data = _definition(feature)
    data.AccessSelections(doc, None)
    try:
        return [(point, round(float(data.GetRadius(vertex)) * 1000., 6)) for vertex, point in _fillet_vertices(data)]
    finally:
        data.ReleaseSelectionAccess()


def _write_radii(doc, feature, order, radii):
    """Set the radius of each vertex (SetRadius) and rebuild the feature (ModifyDefinition)."""
    data = _definition(feature)
    data.AccessSelections(doc, None)
    try:
        for vertex, point in _fillet_vertices(data):
            for (known, _), radius in zip(order, radii):
                if math.dist(known, point) <= VERTEX_MM:
                    data.SetRadius(vertex, radius / 1000.)
    except Exception:
        data.ReleaseSelectionAccess()
        raise
    return bool(native(feature, 'IFeature').ModifyDefinition(data, doc, None))


def _off(read, order, radii):
    """The vertices whose kept radius differs from the one asked for: [{at, radius_mm, kept_mm}]."""
    wrong = []
    for (point, _), radius in zip(order, radii):
        kept = [value for at, value in read if math.dist(at, point) <= VERTEX_MM]
        if not kept or abs(kept[0] - radius) > 1e-6:
            wrong.append({'at': point, 'radius_mm': radius, 'kept_mm': kept[0] if kept else None})
    return wrong


def _round_radius(faces, point):
    """The cross-section radius (the smaller principal radius, mm) of the face of faces nearest to point, or None."""
    from .surface_checks import curvature
    best = None
    for face in faces:
        try:
            gap = _gap(face, point)
        except Exception as exc:
            if is_rpc_disconnect(exc):
                raise
            continue
        if best is None or gap < best[0]:
            best = (gap, face)
    if best is None:
        return None
    try:
        reading = curvature(best[1], point)
    except Exception as exc:
        if is_rpc_disconnect(exc):
            raise
        return None
    radii = [value for value in (reading.get('r1_mm'), reading.get('r2_mm')) if value is not None]
    return round(min(radii), 4) if radii else None


def _feature_faces(feature):
    return [typed(face, 'IFace2') for face in list(com_get(native(feature, 'IFeature'), 'GetFaces', default=None)
                                                   or [])]


def _variable_fillet(name, items, pairs, doc=None, split_edges=False):
    """fillet(name, edges, [(point, r), ...]): a VarFillet with a radius at every vertex, read back from its
    definition (set again once when SolidWorks kept another; RADII_NOT_APPLIED deletes it), the radius measured on
    the fillet face next to each vertex (measured_mm). split_edges=True makes points between the vertices vertices
    first (_split_at); any refusal deletes those splits again."""
    automation, doc = _context(doc)
    edge_list = _edge_objects(items)
    if not edge_list:
        raise ValueError('fillet needs at least one edge')
    wanted = _radius_pairs(pairs)
    order = _vertex_order(edge_list)
    from .build_helpers import body_names_now, exists, keep_body_names, rename_feature
    if name and exists(name, doc):
        return {'ok': False, 'reason': 'NAME_TAKEN', 'feature': name, 'part_changed': False}
    stray = [point for point, _ in wanted if not any(math.dist(point, known) <= VERTEX_MM for known, _ in order)]
    splits, made = [], []
    if stray and split_edges:
        edge_list, splits, made, refusal = _split_at(doc, name or 'VARFILLET', edge_list, stray)
        if refusal is not None:
            kept = _undo_made(doc, made)
            return {**refusal, **({'not_deleted': kept, 'part_changed': True} if kept else {})}
        order = _vertex_order(edge_list)
    try:
        radii = _match_radii(order, wanted)
    except ValueError:
        _undo_made(doc, made)
        raise
    names_before = body_names_now(doc)
    feature, reason = _attempt_variable(doc, edge_list, radii)
    if feature is not None:
        code, warning = error_code(feature, doc)
        if code and not warning:
            _delete(doc, feature)
            feature, reason = None, 'FEATURE_ERROR'
    base = {'edges': len(edge_list), 'radii': [{'at': point, 'radius_mm': radius}
                                               for (point, _), radius in zip(order, radii)]}
    if feature is None:
        answer = {'ok': False, 'reason': reason, **base, 'part_changed': False}
        if reason == 'SELECTION_FAILED':
            if made:
                kept = _undo_made(doc, made)
                answer.update(splits_deleted=not kept, part_changed=bool(kept))
            return answer
        narrowest = _narrowest_face_mm(edge_list)
        if narrowest is not None:
            answer['narrowest_face_mm'] = narrowest
        # The largest share of the radii that builds, by halving (each trial deleted again).
        tried, share = [], .5
        for _ in range(3):
            tried.append(share)
            trial, _reason = _attempt_variable(doc, edge_list, [radius * share for radius in radii])
            if trial is not None:
                _delete(doc, trial)
                answer['buildable_share'] = share
                answer['hint'] = f'these radii do not build here; {share} of each does'
                break
            share /= 2.
        answer['tried_shares'] = tried
        if made:
            kept = _undo_made(doc, made)
            answer.update(splits_deleted=not kept, part_changed=bool(kept))
        return answer
    wrong = _off(_read_radii(doc, feature), order, radii)
    if wrong:
        _write_radii(doc, feature, order, radii)
        wrong = _off(_read_radii(doc, feature), order, radii)
        if wrong:
            deleted = _delete(doc, feature)
            kept = _undo_made(doc, made) if made else []
            return {'ok': False, 'reason': 'RADII_NOT_APPLIED', **base, 'kept': wrong, 'deleted': deleted,
                    'part_changed': not deleted or bool(kept)}
    label = str(com_get(feature, 'Name'))
    if name:
        label = rename_feature(feature, name, doc)['name']
    faces = _feature_faces(feature)
    for item, (point, sample) in zip(base['radii'], order):
        item['measured_mm'] = _round_radius(faces, sample)
    answer = {'ok': True, 'feature': label, **base, 'part_changed': True}
    if splits:
        answer['split'] = splits
        answer['split_note'] = 'the split lines stay on the faces next to the edges'
    kept = keep_body_names(names_before, doc)
    if kept:
        answer['name_kept'] = kept
    return answer


def _faces(items, what):
    found = []
    for item in items if isinstance(items, (list, tuple)) else [items]:
        if isinstance(item, dict):
            item = item.get('face')
        if item is None or isinstance(item, str):
            raise ValueError(f'{what} are faces (objects or ray hits with face), not names')
        found.append(typed(wrap(item), 'IFace2'))
    if not found:
        raise ValueError(f'{what}: give at least one face')
    return found


def _middle_mm(face):
    box = [float(v) * 1000. for v in list(com_get(face, 'GetBox', default=None) or [])[:6]]
    return [(box[i] + box[i + 3]) / 2. for i in range(3)] if len(box) == 6 else None


def full_round(name, side1, middle, side2, doc=None):
    """A full-round fillet: the middle faces replaced by a round tangent to the side faces on both sides (a rib's
    top, the end of a slot wall). Faces are objects or ray hits, one or a list each (FeatureFillet3 type 3 with the
    sides on marks 2 and 4 and the middle on 512: a rib 4 mm wide lost exactly (8 - 2 pi) mm2 x its length).
    {ok, feature, radius_mm (measured on the round), measured {before, after} volumes, part_changed}; NO_FEATURE
    when SolidWorks makes none, FEATURE_ERROR (deleted again) when it has an error."""
    from .build_helpers import body_names_now, exists, keep_body_names, rename_feature, volume
    automation, doc = _context(doc)
    groups = [_faces(side1, 'side1'), _faces(middle, 'middle'), _faces(side2, 'side2')]
    if name and exists(name, doc):
        return {'ok': False, 'reason': 'NAME_TAKEN', 'feature': name, 'part_changed': False}
    owners = {}
    for face in [face for group in groups for face in group]:
        owner = com_get(face, 'GetBody', default=None)
        if owner is not None:
            owners.setdefault(str(com_get(owner, 'Name')), owner)
    before = {label: round(volume(label, doc), 4) for label in owners}
    centre = _middle_mm(groups[1][0])
    names_before = body_names_now(doc)
    doc.ClearSelection2(True)
    for mark, group in zip(FULL_ROUND_MARKS, groups):
        for face in group:
            if not typed(face, 'IEntity').Select4(True, create_select_data(doc, mark)):
                doc.ClearSelection2(True)
                return {'ok': False, 'reason': 'SELECTION_FAILED', 'part_changed': False}
    feature = native(doc.FeatureManager, 'IFeatureManager').FeatureFillet3(
        FILLET_OPTIONS, 0., 0., 0., FULL_ROUND, 0, 0, None, None, None, None, None, None, None)
    doc.ClearSelection2(True)
    if feature is None or str(com_get(feature, 'GetTypeName2', default='')) != 'Fillet':
        if feature is not None:
            _delete(doc, feature)
        return {'ok': False, 'reason': 'NO_FEATURE', 'part_changed': False,
                'hint': 'SolidWorks made no full round: side1 and side2 are the faces on either side of middle, each '
                        'meeting it along an edge'}
    code, warning = error_code(feature, doc)
    if code and not warning:
        deleted = _delete(doc, feature)
        return {'ok': False, 'reason': 'FEATURE_ERROR', 'error_code': code, 'code_name': error_name(code),
                'deleted': deleted, 'part_changed': not deleted}
    label = str(com_get(feature, 'Name'))
    if name:
        label = rename_feature(feature, name, doc)['name']
    answer = {'ok': True, 'feature': label, 'part_changed': True}
    kept = keep_body_names(names_before, doc)
    if kept:
        answer['name_kept'] = kept
    after = {}
    for label_before in before:
        try:
            after[label_before] = round(volume(label_before, doc), 4)
        except ValueError:
            after[label_before] = None
    answer['measured'] = {'before': before, 'after': after}
    if centre is not None:
        answer['radius_mm'] = _round_radius(_feature_faces(feature), centre)
    return answer


HELPERS = {'edges': edges, 'describe_edge': describe_edge, 'fillet': fillet, 'chamfer': chamfer,
           'full_round': full_round, 'edge_convexity': edge_convexity}
