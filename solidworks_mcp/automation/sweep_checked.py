"""sweep_checked: a boss or a cut along a path, its result checked against the path, and the native sweep it shares
with create_swept_member and model.tube.

Car body: a path set only through ISweepFeatureData.Path was ignored and the sweep ran along whatever sketch was
selected (a tube along the axis of its hole: 6.7 mm3 instead of about 114); SelectByID2(..., '3DSKETCH') selected
nothing; 34 min, 48 calls, 10 errors. Measured on SW2026 SP2.1 (13.12.2026, probes p1, p2 and p8 in
%TEMP%\\sw-mcp-f4f7\\probes):
- the path sketch (2D or 3D) selected as a feature object, IFeature.Select2 with mark 4, and
  CreateDefinition(swFmSweep = 17 | swFmSweepCut = 18) with CircularProfile and CircularProfileDiameter (m) build a
  round sweep without a profile sketch: 92.4083 mm along a 3D spline x 4 pi = 1161.2369 mm3, read 1161.2623; mark 0
  works for a round profile as well, but with a profile sketch (mark 1) only mark 4 builds;
- the path set only through ISweepFeatureData.Path makes no feature, and with another sketch selected the sweep runs
  along that one (125.6637 mm3 = 10 mm x 4 pi): the volume and the rays along the path catch it;
- a cut or a merged boss with FeatureScope, AutoSelect off and the bodies selected with mark 8 changes only those: a
  scoped cut took exactly 825.7106 mm3 (65.708 mm inside Block1 x 4 pi) and left Block2 alone; merged without a scope
  two named blocks became one body named after the feature (Sweep2);
- a bend tighter than the profile (radius about 1.5 mm under a 4 mm tube) makes no feature (0.96 s); the same path
  with a 1 mm tube builds (0.12 % under length x area); a sharp corner of a polyline path builds (mitred).
- a curve feature is a path as well (6.46.0rc31, probe c1 in %TEMP%\\sw-mcp-rest\\probes): a curve through XYZ points
  (CurveInFile) and a helix (Helix) selected as feature objects with mark 4 swept a round profile; their edges are
  IReferenceCurve.GetSegments() (GetNextSegment of the typed wrapper takes no argument), and a helix R5, pitch 6,
  three turns read 301.3656 mm3 under a 2 mm tube (3 x hypot(10 pi, 6) x pi = 301.4).
"""

from __future__ import annotations

import math
import time

from . import body_guard
from . import extrude_checked as ec
from . import script_helpers as helpers
from .com_utils import com_get, create_select_data
from .feature_health import error_name, native

KINDS = ('boss', 'cut')
SWEEP, SWEEP_CUT = 17, 18          # swFmSweep, swFmSweepCut (swconst.tlb of SW2026)
PATH_MARK, PROFILE_MARK, SCOPE_MARK = 4, 1, 8
SKETCH_TYPES = ('ProfileFeature', '3DProfileFeature')
FALLBACKS = ('report', 'use', 'none')
PIECE_MM = 15.                     # the car body agent swept long paths in pieces of 9-15 mm
VOLUME_TOLERANCE = 0.01            # share of length x area: a 1 mm tube round a 1.5 mm bend read 0.12 % under,
                                   # a profile sketch along a 3D spline 0.33 % under (SW2026)
RAY_DIRECTION = (0.267261, 0.534522, 0.801784)     # oblique, so that a ray from the path misses edges and seams
PATH_POINTS = (0.15, 0.3, 0.5, 0.7, 0.85)          # shares of the path length tested by rays
MAX_SAMPLES = 400
CHAIN_TOLERANCE_MM = 0.01


class SweepSelectionError(LookupError):
    """The profile, the path or a scope body could not be selected."""


# ---------------------------------------------------------------------------------------------
# Geometry of the path (pure parts first)
# ---------------------------------------------------------------------------------------------

def _sub(a, b):
    return [x - y for x, y in zip(a, b)]


def _cross(a, b):
    return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]


def _dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def _norm(a):
    return math.sqrt(_dot(a, a))


def arc_points(center, start, end, normal, step_mm=1.0):
    """Points of an arc from start to end turning about normal (right hand), the arc a full circle when start and
    end meet; [points], radius. ISketchArc.GetNormalVector already flips with the direction (read on SW2026: a
    clockwise arc of a Front sketch has normal (0, 0, -1))."""
    u = _sub(start, center)
    radius = _norm(u)
    n = [v / (_norm(normal) or 1.) for v in normal]
    w = _sub(end, center)
    angle = math.atan2(_dot(n, _cross(u, w)), _dot(u, w))
    if angle <= 1e-9:
        angle += 2 * math.pi
    v = _cross(n, u)
    count = max(2, min(MAX_SAMPLES, int(math.ceil(radius * angle / max(step_mm, 1e-6))) + 1))
    points = []
    for index in range(count):
        t = angle * index / (count - 1)
        points.append([c + math.cos(t) * a + math.sin(t) * b for c, a, b in zip(center, u, v)])
    return points, radius


def bend_radius(first, second):
    """Radius of curvature |r'|^3 / |r' x r''| from the first and second derivatives (inf on a straight piece)."""
    speed = _norm(first)
    turn = _norm(_cross(first, second))
    if speed < 1e-12 or turn < 1e-12 * speed ** 3:
        return math.inf
    return speed ** 3 / turn


def chain_polylines(pieces, tolerance=CHAIN_TOLERANCE_MM):
    """One path from segment polylines [(points, radii)] in any order and direction: (points, radii, gaps).

    It starts at an end no other piece touches (a closed path at the first piece) and takes the nearest end next;
    gaps counts the joins farther apart than tolerance (a path that is not one chain)."""
    pieces = [(list(points), list(radii)) for points, radii in pieces if points]
    if not pieces:
        return [], [], 0

    def touched(point, index):
        return any(math.dist(point, end) <= tolerance for other, (points, _) in enumerate(pieces) if other != index
                   for end in (points[0], points[-1]))

    first = None
    for index, (points, radii) in enumerate(pieces):
        if not touched(points[0], index):
            first = (index, False)
            break
        if not touched(points[-1], index):
            first = (index, True)
            break
    index, flip = first or (0, False)
    points, radii = pieces.pop(index)
    if flip:
        points, radii = points[::-1], radii[::-1]
    path, bends, gaps = list(points), list(radii), 0
    while pieces:
        tail = path[-1]
        best = min(((math.dist(tail, item[0][0]), position, False) for position, item in enumerate(pieces)),
                   default=None)
        best_reversed = min(((math.dist(tail, item[0][-1]), position, True)
                             for position, item in enumerate(pieces)), default=None)
        distance, position, reverse = min(best, best_reversed)
        points, radii = pieces.pop(position)
        if reverse:
            points, radii = points[::-1], radii[::-1]
        if distance > tolerance:
            gaps += 1
            path.extend(points)
            bends.extend(radii)
        else:
            path.extend(points[1:])
            bends.extend(radii[1:])
    return path, bends, gaps


def cumulative(points):
    lengths = [0.]
    for a, b in zip(points, points[1:]):
        lengths.append(lengths[-1] + math.dist(a, b))
    return lengths


def point_at(points, lengths, at):
    """The point at arc length at along the polyline."""
    if at <= 0:
        return list(points[0])
    for index in range(1, len(points)):
        if lengths[index] >= at:
            span = lengths[index] - lengths[index - 1]
            t = 0. if span <= 0 else (at - lengths[index - 1]) / span
            return [a + t * (b - a) for a, b in zip(points[index - 1], points[index])]
    return list(points[-1])


def split_pieces(points, piece_mm, overlap_mm=0.):
    """The path cut into pieces of equal length not over piece_mm: [{index, from_mm, to_mm, points}], each piece
    reaching overlap_mm into the next (so that pieces of a boss overlap and join)."""
    lengths = cumulative(points)
    total = lengths[-1]
    if total <= 0:
        return []
    count = max(1, int(math.ceil(total / float(piece_mm) - 1e-9)))
    size = total / count
    pieces = []
    for index in range(count):
        start = index * size
        stop = min(total, (index + 1) * size + (overlap_mm if index < count - 1 else 0.))
        inner = [list(p) for p, at in zip(points, lengths) if start < at < stop]
        samples = [point_at(points, lengths, start)] + inner + [point_at(points, lengths, stop)]
        pieces.append({'index': index + 1, 'from_mm': round(start, 3), 'to_mm': round(stop, 3),
                       'points': thin(samples, 24)})
    return pieces


def thin(points, limit):
    """At most limit points, the ends kept."""
    if len(points) <= limit:
        return points
    step = (len(points) - 1) / float(limit - 1)
    return [points[int(round(index * step))] for index in range(limit)]


def tightest(points, radii):
    """{radius_mm, at} of the smallest bend radius along the path, or None on a straight path."""
    finite = [(radius, index) for index, radius in enumerate(radii) if radius is not None and math.isfinite(radius)]
    if not finite:
        return None
    radius, index = min(finite)
    return {'radius_mm': round(radius, 4), 'at': [round(v, 3) for v in points[index]]}


def volume_problem(kind, merged, delta, expected, exact=True, tolerance=VOLUME_TOLERANCE):
    """The volume check of a sweep against length x area of its profile: a new body is length x area, a merged
    boss adds and a cut removes at most that (the part outside the bodies or already inside them adds nothing).
    exact=False (a profile of several regions) keeps only the upper bound."""
    if expected is None or expected <= 0:
        return None
    upper = expected * (1. + tolerance)
    if kind == 'boss' and not merged:
        if exact and abs(delta - expected) > expected * tolerance:
            return {'check': 'volume_path', 'expected_mm3': round(expected, 4), 'actual_mm3': round(delta, 4),
                    'note': 'a new swept body is path length x profile area: another length means another path'}
        if not exact and not 0 < delta <= upper:
            return {'check': 'volume_path', 'max_mm3': round(upper, 4), 'actual_mm3': round(delta, 4)}
        return None
    change = delta if kind == 'boss' else -delta
    if change > upper:
        return {'check': 'volume_path', 'max_mm3': round(upper, 4), 'actual_mm3': round(change, 4),
                'note': f"a {'merged boss adds' if kind == 'boss' else 'cut removes'} at most path length x "
                        'profile area'}
    return None


# ---------------------------------------------------------------------------------------------
# Reading the path and the profile
# ---------------------------------------------------------------------------------------------

def _reference_curve(feature):
    """(IReferenceCurve, its edges) of a curve feature (a helix, a curve through points, a composite or projected
    curve), else (None, []). Measured live: the ICurve of an edge is disconnected once the edge (or the reference
    curve) is released, so callers keep both while they read the curves. The specific feature is asked for
    IReferenceCurve by QueryInterface (helpers.cast): typed() would wrap any object with the DISPIDs of that interface
    and call other members of another kind of feature (review of 6.46.0rc31)."""
    try:
        curve = helpers.cast(com_get(native(feature, 'IFeature'), 'GetSpecificFeature2'), 'IReferenceCurve')
        if curve is None:
            return None, []
        return curve, [edge for edge in list(curve.GetSegments() or []) if edge is not None]
    except Exception:
        return None, []


def curve_edges(feature):
    """The edges of a curve feature, [] for any other feature."""
    return _reference_curve(feature)[1]


def path_feature(target, doc):
    """The feature of a path: a sketch (2D or 3D) or a curve feature with edges, else ValueError."""
    item = helpers.as_feature(target, doc)
    kind = str(com_get(item, 'GetTypeName2', default='') or '')
    if kind in SKETCH_TYPES or curve_edges(item):
        return item
    raise ValueError(f'a path is a sketch (2D or 3D) or a curve feature (helix, curve through points, composite '
                     f'curve), not a {kind or "feature"}')


def _edge_curve(edge):
    """(the edge, its ICurve, t0, t1, length mm): the edge stays referenced while its curve is read."""
    item = native(edge, 'IEdge')
    curve = native(item.GetCurve(), 'ICurve')
    params = native(item.GetCurveParams3(), 'ICurveParamData')
    t0, t1 = float(params.UMinValue), float(params.UMaxValue)
    return item, curve, t0, t1, float(curve.GetLength3(t0, t1)) * 1000.


def three_point_radii(points):
    """Bend radii (mm) at points of a polyline: the circle through each point and its neighbours (inf where they are in
    a line); the ends take the radius next to them."""
    radii = []
    for index in range(1, len(points) - 1):
        a, b, c = points[index - 1], points[index], points[index + 1]
        twice_area = _norm(_cross([b[i] - a[i] for i in range(3)], [c[i] - a[i] for i in range(3)]))
        sides = math.dist(a, b) * math.dist(b, c) * math.dist(a, c)
        radii.append(sides / (2. * twice_area) if twice_area > 1e-12 * max(sides, 1e-30) ** (2. / 3.) else math.inf)
    if not radii:
        return [math.inf] * len(points)
    return [radii[0]] + radii + [radii[-1]]


def edge_polyline(edge, t0, t1, length, step_mm):
    """Points (model mm) and bend radii along one edge between its parameters: IEdge.Evaluate2, the edge's own
    parameterisation (6.46.0rc47: ICurve.Evaluate2 of GetCurve() over the same range ran past the ends of lines and off
    the arcs of a composite curve, probe f4a, so sweeps along such curves were refused as OFF_PATH; surface_checks
    found the same, probe v4); the radii from circles through neighbouring points."""
    count = max(8, min(MAX_SAMPLES, int(math.ceil(length / max(step_mm, 1e-6))) + 1))
    points = []
    for index in range(count):
        values = [float(v) for v in list(edge.Evaluate2(t0 + (t1 - t0) * index / (count - 1), 0) or [])[:3]]
        points.append([v * 1000. for v in values])
    return points, three_point_radii(points)


def curve_geometry(feature, step_mm=None):
    """path_geometry of a curve feature: its edges in model mm."""
    reference, segments = _reference_curve(feature)
    edges = [_edge_curve(edge) for edge in segments]
    if not edges:
        raise ValueError('the path curve has no edge')
    length = sum(item[4] for item in edges)
    step = step_mm or max(0.2, min(2., length / 200.))
    pieces = [edge_polyline(item, t0, t1, piece, step) for item, _, t0, t1, piece in edges]
    del reference
    points, radii, gaps = chain_polylines(pieces)
    return {'length_mm': round(length, 6), 'points': points, 'radii': radii, 'gaps': gaps, 'segments': len(edges),
            'is_3d': True, 'curve': str(com_get(feature, 'GetTypeName2', default='') or '')}


COMPOSITE_MARK = 1          # probe f4a: sketches, segments and edges on mark 1 (mark 0 and whole sketches: no curve)


def composite_curve(name, items, hide=True, doc=None):
    """A composite curve (IModelDoc2.InsertCompositeCurve) from pieces that meet end to end: sketch names or objects
    (a sketch of one chain each), sketch segments, or edges and edges() items, all selected with mark 1 (6.46.0rc47,
    probe f4a: two sketches, the segments of one sketch and two edges of a box made a CompositeCurve; the segments with
    mark 0 or no mark and a whole sketch with mark 0 or 1 made none). A sweep_checked path. {ok, feature, pieces,
    length_mm, part_changed}; NO_FEATURE when SolidWorks makes none, PIECES_DROPPED (deleted again) when the curve is
    shorter than its pieces: a sketch apart from the others was left out without an error."""
    from .build_helpers import exists, last_feature, rename_feature
    automation, doc = helpers._context(doc)
    pieces = list(items) if isinstance(items, (list, tuple)) else [items]
    if not pieces:
        raise ValueError('composite_curve needs its pieces')
    if exists(name, doc):
        return {'ok': False, 'reason': 'NAME_TAKEN', 'feature': name, 'part_changed': False}
    count = int(com_get(doc, 'GetFeatureCount', default=0) or 0)
    total = 0.
    doc.ClearSelection2(True)
    for index, item in enumerate(pieces):
        if isinstance(item, dict):
            item = item.get('edge')
        feature = sketch_feature(item, doc, 'a piece') if isinstance(item, str) else (
            item if helpers.cast(item, 'IFeature') is not None else None)
        if feature is not None:
            total += sum(float(helpers.cast(segment, 'ISketchSegment').GetLength())
                         for segment in _segments(_sketch(feature))) * 1000.
            selected = bool(native(feature, 'IFeature').Select2(index > 0, COMPOSITE_MARK))
        else:
            from .com_utils import create_select_data
            segment = helpers.cast(item, 'ISketchSegment')
            entity = segment or helpers.cast(item, 'IEntity') or item
            total += (float(segment.GetLength()) * 1000. if segment is not None else _edge_curve(item)[4])
            selected = bool(entity.Select4(index > 0, create_select_data(doc, COMPOSITE_MARK)))
        if not selected:
            doc.ClearSelection2(True)
            return {'ok': False, 'reason': 'SELECTION_FAILED', 'piece': index, 'part_changed': False}
    made = native(doc, 'IModelDoc2').InsertCompositeCurve()
    doc.ClearSelection2(True)
    if not made or int(com_get(doc, 'GetFeatureCount', default=0) or 0) <= count:
        return {'ok': False, 'reason': 'NO_FEATURE', 'pieces': len(pieces), 'part_changed': False,
                'hint': 'SolidWorks made no composite curve: the pieces must meet end to end (one chain)'}
    created = last_feature(doc)
    label = rename_feature(created, name, doc)['name']
    geometry = curve_geometry(created)
    answer = {'ok': True, 'feature': label, 'pieces': len(pieces), 'segments': geometry['segments'],
              'length_mm': geometry['length_mm'], 'part_changed': True}
    if geometry['length_mm'] < total - max(1e-3, total * 1e-6):
        # Probe of the live test: a sketch apart from the others was left out without a word.
        from .build_edges import _delete
        deleted = _delete(doc, created)
        return {**answer, 'ok': False, 'reason': 'PIECES_DROPPED', 'pieces_length_mm': round(total, 6),
                'deleted': deleted, 'part_changed': not deleted,
                'hint': 'SolidWorks left pieces out of the curve: they must meet end to end (one chain)'}
    if geometry['gaps']:
        answer['gaps'] = geometry['gaps']
    if hide:
        from .build_surfaces import _hide_features
        answer['hidden'] = _hide_features(doc, [label])
    return answer


def sketch_feature(target, doc, what):
    """The feature of a sketch (2D or 3D), by name or object, else ValueError."""
    item = helpers.as_feature(target, doc)
    kind = str(com_get(item, 'GetTypeName2', default='') or '')
    if kind not in SKETCH_TYPES:
        raise ValueError(f'{what} is a sketch (2D or 3D), not a {kind or "feature"}')
    return item


def _sketch(feature):
    return native(com_get(native(feature, 'IFeature'), 'GetSpecificFeature2'), 'ISketch')


def _segments(sketch):
    return [item for item in list(com_get(sketch, 'GetSketchSegments', default=None) or [])
            if not bool(com_get(item, 'ConstructionGeometry', default=False))]


def _local(point):
    return helpers._xyz_mm(point)


def segment_polyline(segment, step_mm):
    """Points (sketch mm) and bend radii along one sketch segment: a line its ends, an arc by its angle, a spline by
    its curve (ICurve.Evaluate2 with two derivatives); another kind its ends."""
    # GetType is a property on the dynamic dispatch of SW2026: com_get reads both forms.
    kind = int(com_get(segment, 'GetType'))
    if kind == 0:
        line = helpers.cast(segment, 'ISketchLine')
        points = [_local(line.GetStartPoint2()), _local(line.GetEndPoint2())]
        return points, [math.inf, math.inf]
    if kind == 1:
        arc = helpers.cast(segment, 'ISketchArc')
        normal = [float(v) for v in list(arc.GetNormalVector() or [0., 0., 1.])[:3]]
        points, radius = arc_points(_local(arc.GetCenterPoint2()), _local(arc.GetStartPoint2()),
                                    _local(arc.GetEndPoint2()), normal, step_mm)
        return points, [radius] * len(points)
    if kind == 3:
        curve = native(helpers.cast(segment, 'ISketchSegment').GetCurve(), 'ICurve')
        ends = list(curve.GetEndParams() or [])
        if len(ends) >= 3 and ends[0]:
            t0, t1 = float(ends[1]), float(ends[2])
            length = float(helpers.cast(segment, 'ISketchSegment').GetLength()) * 1000.
            count = max(8, min(MAX_SAMPLES, int(math.ceil(length / max(step_mm, 1e-6))) + 1))
            points, radii = [], []
            for index in range(count):
                values = [float(v) for v in curve.Evaluate2(t0 + (t1 - t0) * index / (count - 1), 2)]
                points.append([v * 1000. for v in values[:3]])
                radii.append(bend_radius(values[3:6], values[6:9]) * 1000. if len(values) >= 9 else math.inf)
            return points, radii
    points = [_local(point) for point in helpers._segment_points(helpers.cast(segment, 'ISketchSegment'))[:2]]
    return points, [None] * len(points)


def path_geometry(feature, step_mm=None):
    """{length_mm, points (model mm, in path order), radii, gaps, segments} of a path sketch or curve feature."""
    if str(com_get(feature, 'GetTypeName2', default='') or '') not in SKETCH_TYPES:
        return curve_geometry(feature, step_mm)
    sketch = _sketch(feature)
    segments = _segments(sketch)
    if not segments:
        raise ValueError('the path sketch has no segment (construction geometry does not count)')
    length = sum(float(helpers.cast(item, 'ISketchSegment').GetLength()) for item in segments) * 1000.
    step = step_mm or max(0.2, min(2., length / 200.))
    pieces = []
    for item in segments:
        points, radii = segment_polyline(item, step)
        if points:
            pieces.append((helpers.sketch_to_model(sketch, points), radii))
    points, radii, gaps = chain_polylines(pieces)
    return {'length_mm': round(length, 6), 'points': points, 'radii': radii, 'gaps': gaps,
            'segments': len(segments), 'is_3d': bool(com_get(sketch, 'Is3D', default=False))}


def profile_facts(feature, diameter):
    """(area mm2, radius mm, exact): a round profile pi d^2 / 4; a profile sketch the area of its one region
    (ISketchRegion.GetFirstLoop().GetFace().GetArea(): a 2 mm circle read 12.566371 mm2), or with several regions
    their sum as an upper bound. The radius of a sketch profile is half the largest extent of its region faces (a
    circle has only its centre as a sketch point)."""
    if diameter is not None:
        return math.pi * diameter * diameter / 4., diameter / 2., True
    sketch = _sketch(feature)
    areas, radius = [], None
    for region in list(com_get(sketch, 'GetSketchRegions', default=None) or []):
        loop = native(region, 'ISketchRegion').GetFirstLoop()
        face = native(native(loop, 'ILoop2').GetFace(), 'IFace2') if loop is not None else None
        if face is None:
            continue
        areas.append(float(face.GetArea()) * 1e6)
        box = [float(v) * 1000. for v in list(com_get(face, 'GetBox', default=None) or [])[:6]]
        if len(box) == 6:
            radius = max(radius or 0., max(box[3 + i] - box[i] for i in range(3)) / 2.)
    if not areas:
        return None, radius, False
    return sum(areas), radius, len(areas) == 1


# ---------------------------------------------------------------------------------------------
# The native sweep (shared with create_sweep_feature: create_swept_member and model.tube)
# ---------------------------------------------------------------------------------------------

def select_profile(doc, profile):
    """A profile sketch with mark 1: the feature of a 2D sketch, the one closed contour of a 3D sketch."""
    sketch = com_get(profile, 'GetSpecificFeature2', default=None)
    if bool(com_get(sketch, 'Is3D', default=False)):
        contours = list(com_get(sketch, 'GetSketchContours', default=None) or [])
        return bool(len(contours) == 1 and com_get(contours[0], 'IsClosed') and
                    contours[0].Select2(False, create_select_data(doc, PROFILE_MARK)))
    return bool(native(profile, 'IFeature').Select2(False, PROFILE_MARK))


def select_path(doc, path, append):
    """The path sketch or curve feature as a feature object with mark 4 ('sketch_feature', 'curve_feature'), else
    the one contour of the sketch ('contour'), else None."""
    if bool(native(path, 'IFeature').Select2(bool(append), PATH_MARK)):
        kind = str(com_get(path, 'GetTypeName2', default='') or '')
        return 'sketch_feature' if kind in SKETCH_TYPES or not kind else 'curve_feature'
    sketch = com_get(path, 'GetSpecificFeature2', default=None)
    contours = list(com_get(sketch, 'GetSketchContours', default=None) or [])
    if len(contours) == 1 and contours[0].Select2(bool(append), create_select_data(doc, PATH_MARK)):
        return 'contour'
    return None


MINIMUM_TWIST = 10                 # swTangencyType_e, the path alignment of a path in space


def configure(data, kind, diameter_mm, scoped, merge, advanced_smoothing, path_alignment=0):
    """The definition fields: those of the boss as create_swept_member set them since 6.5.2, those of the cut as
    model.groove (6.41); a round profile by CircularProfile and its diameter in metres."""
    if kind == 'boss':
        data.TangentPropagation = False
        data.AlignWithEndFaces = False
        data.MaintainTangency = False
        data.AdvancedSmoothing = bool(advanced_smoothing)
        data.StartTangencyType = 0
        data.EndTangencyType = 0
        data.SetWallThickness(True, 0.0)
        data.SetWallThickness(False, 0.0)
        data.ThinWallType = 0
        data.Merge = bool(merge)
        data.SetTwistAngle(0.0)
        data.MergeSmoothFaces = True
        data.Direction = 0
    data.TwistControlType = 0
    # Of straight runs and arcs in several planes a sketched circle leaves cylinders and tori only with minimum twist
    # (measured 28.12.2026); without it every face is a spline 0.1 % too small.
    data.PathAlignmentType = path_alignment
    data.ThinFeature = False
    data.FeatureScope = True
    data.AutoSelect = not scoped
    data.CircularProfile = diameter_mm is not None
    data.CircularProfileDiameter = (float(diameter_mm) / 1000.) if diameter_mm is not None else 0.0


def build_sweep(doc, kind, path, profile=None, diameter_mm=None, scope=(), merge=False, advanced_smoothing=True,
                path_alignment=0):
    """One native sweep: (the feature or None, the selection contract). The profile sketch (mark 1) or a round
    profile of diameter_mm, the path sketch as a feature object (mark 4), the scope bodies (mark 8, AutoSelect off),
    then CreateDefinition and CreateFeature. SweepSelectionError when a selection fails."""
    doc.ClearSelection2(True)
    contract = {'path_mark': PATH_MARK, 'profile_mark': PROFILE_MARK if profile is not None else None,
                'path_selection': None, 'path_segments_selected': None,
                'profile_strategy': 'materialized_sketch' if profile is not None else 'circular_profile'}
    try:
        if profile is not None and not select_profile(doc, profile):
            raise SweepSelectionError('the profile sketch')
        contract['path_selection'] = select_path(doc, path, append=profile is not None)
        if contract['path_selection'] is None:
            raise SweepSelectionError('the path sketch')
        for body in scope:
            if not native(body, 'IBody2').Select2(True, create_select_data(doc, SCOPE_MARK)):
                raise SweepSelectionError(f"the body {com_get(body, 'Name')}")
        if scope:
            contract['scope_mark'] = SCOPE_MARK
        manager = native(doc.FeatureManager, 'IFeatureManager')
        data = manager.CreateDefinition(SWEEP_CUT if kind == 'cut' else SWEEP)
        if data is None:
            raise RuntimeError('CreateDefinition gave no sweep definition')
        configure(data, kind, diameter_mm, bool(scope), merge, advanced_smoothing, path_alignment)
        feature = manager.CreateFeature(data)
    finally:
        doc.ClearSelection2(True)
    return feature, contract


# ---------------------------------------------------------------------------------------------
# Checks of a built sweep
# ---------------------------------------------------------------------------------------------

def _path_samples(points):
    lengths = cumulative(points)
    return [point_at(points, lengths, share * lengths[-1]) for share in PATH_POINTS] if lengths[-1] > 0 else []


def inside(points, bodies, doc):
    """Per point True (inside one of the bodies: the first hit of a ray is an exit), False (outside: a ray that
    enters or misses) or None (it hit an edge or touched a face)."""
    if not points or not bodies:
        return [None] * len(points)
    hits = helpers.ray_cast(points, RAY_DIRECTION, bodies=bodies, mode='first', doc=doc)
    states = []
    for hit in hits:
        if hit is None:
            states.append(False)
        else:
            states.append(True if hit['kind'] == 'exit' else False if hit['kind'] == 'enter' else None)
    return states


def along_path(kind, samples, before, after):
    """The rays from points of the path: a boss contains them afterwards, a cut emptied those that were in material
    before. A problem names the points that disagree."""
    if kind == 'boss':
        wrong = [point for point, state in zip(samples, after) if state is False]
    else:
        wrong = [point for point, was, now in zip(samples, before, after) if was is True and now is True]
    if not wrong:
        return None
    return {'check': 'along_path', 'points': [[round(v, 3) for v in p] for p in wrong],
            'note': ('these points of the path are outside the swept body' if kind == 'boss' else
                     'these points of the path are still in material after the cut') +
                    ': the sweep did not follow the path (another selected sketch is taken instead)'}


# ---------------------------------------------------------------------------------------------
# The helper
# ---------------------------------------------------------------------------------------------

def _bodies(automation, doc, names):
    found = []
    for name in names:
        try:
            found.append(helpers.as_body(name, doc))
        except ValueError:
            continue
    return found


def _delete(automation, doc, feature):
    name = str(com_get(feature, 'Name'))
    return bool(automation._delete_feature_object(doc, feature, name))


def _sweep_once(automation, doc, kind, path, profile, diameter, scope_names, merge, smoothing):
    scope = [helpers.as_body(name, doc) for name in scope_names]
    return build_sweep(doc, kind, path, profile, diameter, scope, merge, smoothing)


def _pieces(automation, doc, kind, geometry, diameter, scope_names, merge, piece_mm, tag, keep):
    """Every piece of the path as a sweep of its own (a 3D spline through its points): [{index, from_mm, to_mm,
    built, min_bend_radius_mm}]. Trials are deleted again with their sketches. keep=True builds them for good: the
    pieces of a boss reach into each other and join the body of the first piece (which gets the name tag of its own
    at once: a body called after its feature would follow every piece), the features are named <tag>_Piece<k>."""
    from .build_surfaces import curve
    overlap = min(diameter / 2., piece_mm / 4.) if kind == 'boss' else 0.
    report, made = [], []
    lengths = cumulative(geometry['points'])
    target = list(scope_names)
    for piece in split_pieces(geometry['points'], piece_mm, overlap):
        sketch_name = f"{tag}_Path{piece['index']}"
        entry = {key: piece[key] for key in ('index', 'from_mm', 'to_mm')}
        radii = [radius for radius, at in zip(geometry['radii'], lengths)
                 if piece['from_mm'] <= at <= piece['to_mm'] and radius is not None and math.isfinite(radius)]
        if radii:
            entry['min_bend_radius_mm'] = round(min(radii), 4)
        made_curve = curve(sketch_name, piece['points'], doc=doc)
        if not made_curve.get('ok'):
            entry.update(built=False, error=made_curve.get('reason'))
            report.append(entry)
            continue
        sketch = helpers.as_feature(sketch_name, doc)
        piece_merge = merge or bool(keep and kind == 'boss' and made)
        before_names = helpers.body_names(doc)
        try:
            feature, _ = _sweep_once(automation, doc, kind, sketch, None, diameter, target, piece_merge, True)
        except SweepSelectionError as exc:
            feature = None
            entry['error'] = f'cannot select {exc}'
        entry['built'] = feature is not None
        if feature is not None and keep:
            automation._rename_feature_safe(doc, feature, f"{tag}_Piece{piece['index']}")
            made.append((feature, sketch_name))
            if kind == 'boss' and not merge and not target:
                added = sorted(set(helpers.body_names(doc)) - set(before_names))
                if len(added) == 1:
                    named = helpers.rename_body(added[0], tag, doc)
                    target = [named.get('name') or added[0]]
            elif target:
                ec.keep_scope_names(target, before_names, doc)
        elif feature is not None:
            _delete(automation, doc, feature)
        if not keep:
            _delete(automation, doc, sketch)
        report.append(entry)
    return report, made


def _drop_pieces(automation, doc, made):
    """Delete the features of kept pieces (the last first) and their sketches."""
    for feature, sketch_name in reversed(made):
        _delete(automation, doc, feature)
        try:
            _delete(automation, doc, helpers.as_feature(sketch_name, doc))
        except ValueError:
            pass


def _diagnose(automation, doc, kind, geometry, diameter, profile_radius, scope_names, merge, piece_mm, fallback,
              tag):
    """Why SolidWorks made no feature: the tightest bend against the profile radius, a path in several pieces, and
    (round profile) which pieces of piece_mm build on their own."""
    diagnosis = {'path_length_mm': geometry['length_mm'],
                 **({'profile_radius_mm': round(profile_radius, 4)} if profile_radius else {})}
    bend = tightest(geometry['points'], geometry['radii'])
    if bend:
        diagnosis['tightest_bend'] = bend
        if profile_radius and bend['radius_mm'] < profile_radius:
            diagnosis['cause'] = 'BEND_TIGHTER_THAN_PROFILE'
    if geometry['gaps']:
        diagnosis['cause'] = 'PATH_NOT_ONE_CHAIN'
        diagnosis['gaps'] = geometry['gaps']
    if diameter is None or fallback == 'none':
        return diagnosis, []
    pieces, made = _pieces(automation, doc, kind, geometry, diameter, scope_names, merge, piece_mm, tag,
                           keep=False)
    diagnosis['pieces'] = pieces
    failed = [item for item in pieces if not item.get('built')]
    diagnosis['failed_pieces'] = [item['index'] for item in failed]
    if failed and profile_radius:
        tight = [item for item in failed if item.get('min_bend_radius_mm', math.inf) < profile_radius]
        if tight:
            diagnosis['cause'] = 'BEND_TIGHTER_THAN_PROFILE'
    if not failed and len(pieces) > 1:
        diagnosis['pieces_build'] = True
        if fallback == 'use':
            kept, made = _pieces(automation, doc, kind, geometry, diameter, scope_names, merge, piece_mm, tag,
                                 keep=True)
            if not all(item.get('built') for item in kept):
                _drop_pieces(automation, doc, made)
                diagnosis['fallback_failed'] = [item['index'] for item in kept if not item.get('built')]
                made = []
    return diagnosis, made


def _refused(answer, **facts):
    answer.update(ok=False, **facts)
    return answer


def sweep_checked(kind, path, profile=None, diameter=None, scope=None, merge=False, expect=None, name=None,
                  guard=True, piece_mm=PIECE_MM, fallback='report', advanced_smoothing=True, doc=None):
    """A boss or cut along a path sketch (2D or 3D) or a curve feature (a helix, a curve through points, a
    composite curve), checked against the path (mm).

    profile: a closed profile sketch at the start of the path, or diameter: a round profile (no sketch needed).
    scope: the bodies a cut may change or a merged boss may join; merge True or a body name (that body only); default
    a new body. expect: as extrude_checked ({'volume_delta', 'bodies', 'probes'}); name: the feature, and the new
    body of an unmerged boss gets it as a name of its own. The path is selected as a feature object (IFeature.Select2
    mark 4): never ISweepFeatureData.Path. Checks: no feature error; the volume against path length x profile area (a
    new body equals it within 1 %, a cut removes and a merged boss adds at most that); rays from five points of the
    path (inside a boss, emptied by a cut); the guard (bodies outside the scope unchanged, no new bodies); expect.
    A sweep that fails a check is deleted again (part_changed false). When SolidWorks makes no feature (NO_FEATURE)
    the diagnosis names the tightest bend against the profile radius and, for a round profile, sweeps the path in
    pieces of piece_mm to name the pieces that do not build; fallback 'use' keeps the pieces when all of them build
    (features <name>_Piece<k>, sketches <name>_Path<k>), 'none' skips the pieces.
    Returns {ok, feature, path_length_mm, expected_volume_mm3, volume_delta_mm3, checks, bodies, ...} or
    {ok: false, reason, problems, diagnosis, part_changed}."""
    if kind not in KINDS:
        raise ValueError("kind is 'boss' or 'cut'")
    if (profile is None) == (diameter is None):
        raise ValueError('give profile (a profile sketch) or diameter (a round profile, mm), not both')
    if diameter is not None and not (ec._positive(diameter)):
        raise ValueError('diameter is a number > 0 (mm)')
    if fallback not in FALLBACKS:
        raise ValueError("fallback is 'report', 'use' or 'none'")
    if not ec._positive(piece_mm):
        raise ValueError('piece_mm is a number > 0 (mm)')
    merge, scope = ec.merge_spec(kind, merge, scope)
    checks = ec.expect_spec(expect)
    started = time.perf_counter()
    automation, doc = helpers._context(doc)
    path_item = path_feature(path, doc)
    path_name = str(com_get(path_item, 'Name'))
    profile_item = sketch_feature(profile, doc, 'profile') if profile is not None else None
    scope_names = [str(com_get(helpers.as_body(body, doc), 'Name')) for body in scope]
    answer = {'kind': kind, 'path': path_name,
              'profile': str(com_get(profile_item, 'Name')) if profile_item is not None else {'diameter': diameter},
              **({'merge_with': scope_names} if merge and scope_names else {})}
    if name:
        from .build_helpers import exists
        if exists(name, doc):
            return _refused(answer, reason='NAME_TAKEN', name=name, part_changed=False)
    geometry = path_geometry(path_item)
    area, profile_radius, exact = profile_facts(profile_item, diameter)
    expected = geometry['length_mm'] * area if area else None
    answer.update(path_length_mm=round(geometry['length_mm'], 4),
                  expected_volume_mm3=round(expected, 4) if expected else None)
    before = ec.solid_state(automation, doc)
    states_before = body_guard.read_states(automation, doc) if guard else None
    samples = _path_samples(geometry['points'])
    targets = _bodies(automation, doc, scope_names) if scope_names else None
    rays_before = inside(samples, targets or automation._get_solid_bodies(doc) or [], doc) if kind == 'cut' else None
    try:
        feature, contract = _sweep_once(automation, doc, kind, path_item, profile_item, diameter, scope_names, merge,
                                        advanced_smoothing)
    except SweepSelectionError as exc:
        return _refused(answer, reason='SELECTION_FAILED', error=f'cannot select {exc}', part_changed=False)
    answer['selection'] = contract['path_selection']
    if feature is None:
        tag = name or f'{path_name}_Sweep'
        diagnosis, made = _diagnose(automation, doc, kind, geometry, diameter, profile_radius, scope_names, merge,
                                    piece_mm, fallback, tag)
        answer.update(reason='NO_FEATURE', diagnosis=diagnosis, part_changed=False,
                      elapsed_sec=round(time.perf_counter() - started, 3))
        if made:
            state = ec.solid_state(automation, doc)
            delta = state['volume_mm3'] - before['volume_mm3']
            # The pieces of a boss overlap where they join: only the upper bound of the volume holds.
            found = [item for item in [volume_problem(kind, True, delta, expected, False)] if item]
            if states_before is not None:
                found += ec.guard_check(states_before, body_guard.read_states(automation, doc), kind, scope_names,
                                        merge, checks['bodies'])
            if found:
                _drop_pieces(automation, doc, made)
                answer.update(problems=found, hint='The pieces built but failed the checks and were deleted again')
                return _refused(answer)
            answer.update(ok=True, used_fallback='pieces', features=[str(com_get(f, 'Name')) for f, _ in made],
                          sketches=[sketch for _, sketch in made], bodies=state['names'], part_changed=True,
                          volume_delta_mm3=round(delta, 4))
            answer.pop('reason')
            return answer
        hint = ('SolidWorks made no sweep along the whole path' +
                (f" ({diagnosis['cause']})" if diagnosis.get('cause') else ''))
        if diagnosis.get('pieces_build'):
            hint += "; every piece builds on its own: fallback='use' keeps them"
        elif diagnosis.get('failed_pieces'):
            hint += f"; pieces {diagnosis['failed_pieces']} do not build on their own"
        answer['hint'] = hint
        return _refused(answer)
    code, warning = helpers.error_code(feature)
    renamed = ec.keep_scope_names(scope_names, before['names'], doc) if scope_names else []
    state = ec.solid_state(automation, doc)
    delta = state['volume_mm3'] - before['volume_mm3']
    measured = {'volume_delta_mm3': round(delta, 4), 'bodies': len(state['names'])}
    found = []
    if code and not warning:
        found.append({'check': 'feature_error', 'code': code, 'code_name': error_name(code)})
    elif abs(delta) < ec.NO_CHANGE_MM3:
        found.append({'check': 'no_change'})
    else:
        problem = volume_problem(kind, merge, delta, expected, exact)
        if problem:
            found.append(problem)
        added = [n for n in state['names'] if n not in before['names']]
        result_bodies = (_bodies(automation, doc, added) if kind == 'boss' and not merge else
                         _bodies(automation, doc, scope_names or state['names']))
        try:
            rays_after = inside(samples, result_bodies, doc)
            problem = along_path(kind, samples, rays_before, rays_after)
            measured['path_points_inside'] = [state_ for state_ in rays_after]
        except Exception as exc:
            problem = None
            measured['rays_error'] = str(exc)[:200]
        if problem:
            found.append(problem)
        if checks['probes'] or checks['volume_delta'] is not None or checks['bodies'] is not None:
            expected_measure, _ = ec.measure(automation, doc, checks, before)
            found += ec.problems(checks, expected_measure)
            measured['probes'] = expected_measure['probes']
        if states_before is not None:
            found += ec.guard_check(states_before, body_guard.read_states(automation, doc), kind, scope_names, merge,
                                    checks['bodies'])
    answer['measured'] = measured
    if found:
        restored = ec.drop(automation, doc, feature, before)
        reasons = {'volume_path': 'VOLUME_OFF_PATH', 'along_path': 'OFF_PATH', **ec.REASONS}
        answer.update(reason=reasons.get(found[0]['check'], 'CHECK_FAILED'), problems=found,
                      part_changed=not restored, elapsed_sec=round(time.perf_counter() - started, 3))
        if not restored:
            answer.update(reason='ROLLBACK_INCOMPLETE',
                          hint='The rejected sweep could not be removed cleanly: check the tree (feature_health)')
        elif any(item['check'] in ('other_bodies', 'new_bodies') for item in found):
            answer['hint'] = 'The sweep was deleted again; ' + ec.GUARD_HINT
        else:
            answer['hint'] = 'The sweep was deleted again: read problems'
        return _refused(answer)
    feature_name = str(com_get(feature, 'Name'))
    result_body = None
    if kind == 'boss' and not merge:
        added = [n for n in state['names'] if n not in before['names']]
        result_body = added[0] if len(added) == 1 else None
        if name and result_body:
            # A name of its own: a body called after its feature takes the name of the next feature that changes it.
            # A refusal is reported, the name read back after the feature took its own.
            body_rename = ec.refused_rename(helpers.rename_body(result_body, name, doc))
            if body_rename:
                answer['body_rename'] = body_rename
    if name:
        feature_name, rename_warning = automation._rename_feature_safe(doc, feature, name)
        if rename_warning:
            answer['rename_warning'] = rename_warning
        if scope_names:
            renamed += ec.keep_scope_names(scope_names, before['names'], doc)
        state = ec.solid_state(automation, doc)
        if result_body:
            result_body = ec.new_body(state['names'], before['names'], result_body)
    passed = ['feature_error'] + (['volume_path'] if expected else []) + (['along_path'] if samples else []) + \
        (['guard'] if states_before is not None else []) + \
        (['expect'] if checks['probes'] or checks['volume_delta'] is not None or checks['bodies'] is not None else [])
    answer.update(ok=True, feature=feature_name, volume_delta_mm3=round(delta, 4), bodies=state['names'],
                  **({'result_body': result_body} if result_body else {}),
                  **({'scope_names': renamed} if renamed else {}), checks=passed,
                  part_changed=True, elapsed_sec=round(time.perf_counter() - started, 3))
    if kind == 'boss' and merge and not scope_names:
        lost = [n for n in before['names'] if n not in state['names']]
        if lost:
            answer['names_lost'] = lost
    return answer


HELPERS = {'sweep_checked': sweep_checked, 'composite_curve': composite_curve}
