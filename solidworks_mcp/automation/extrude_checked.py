"""extrude_checked: a cut or a boss tried with its flag variants until the result is right.

In the car body session almost every cut and boss took 2-4 tries: the direction, the side of the draft and the side
of an offset each have two values, and a variant SolidWorks builds is not yet the right one. niche_cut,
plate_boss, merged_boss and bore_cut of details3/fog_helpers.py each looped over them and judged the result by
rays and volume. extrude_checked is that loop for any execute_python script:

- The variant whose extrusion runs where the material should go (toward) is tried first. Measured on SW2026
  SP2.1 with a sketch on the Top plane (normal +Y): FeatureExtrusion3 with Dir=False builds along the sketch
  normal, FeatureCut4 with Dir=False cuts against it (a cut toward +Y needs Dir=True, the other way SolidWorks
  makes no feature at all); Dir=True reverses both. Ddir1=True ("draft outward") makes the profile grow away
  from the sketch for both: a 20 mm square, 10 mm deep, 10 degrees gave 4746.8 mm3 outward and 3336.1 inward.
- A variant SolidWorks refuses, builds with an error, that changes nothing or that misses the expectations
  (rays, change of the solid volume, body count) is deleted again with swDelete_Advanced; its sketch stays.
- The answer lists every attempt with its flags, what was measured and why it was rejected.

Live (tests/live_extrude_checked.py): a 25-degree pocket from a plane above a box in 1 attempt (volume and
the opening within 0.0001 mm of the calculation); a post "up to body" without a direction in 2 (SolidWorks
made no feature away from the box); a cut 3 mm past the top face ("offset from surface") in 2, with
offset_reverse=True for a cut toward the face from a sketch above it.

merge=<body name> joins the boss to that body only (FeatureScope with the
body, AutoSelect off; merged without a scope two named blocks became one body named after the feature), and a guard
on by default rejects a variant that changed a body outside the scope or made new bodies (measured on SW2026 SP2.1,
13.12.2026: "merge" with a body the boss does not touch made a new body, a scoped cut split its body in two, and
both answered ok before).
"""

from __future__ import annotations

import math
import time

from ..constants import SwEndConditions, SwFeatureMarks
from . import body_guard
from . import script_helpers as helpers
from .com_utils import com_get, create_select_data
from .feature_health import error_name, native, wrap

KINDS = ('cut', 'boss')
END_TYPES = {
    'blind': SwEndConditions.swEndCondBlind,
    'through_all': SwEndConditions.swEndCondThroughAll,
    'up_to_next': SwEndConditions.swEndCondThroughNext,
    'mid_plane': SwEndConditions.swEndCondMidPlane,
    'up_to_body': SwEndConditions.swEndCondUpToBody,
    'up_to_face': SwEndConditions.swEndCondUpToSurface,
    'offset_from_face': SwEndConditions.swEndCondOffsetFromSurface,
}
END_ALIASES = {'up_to_surface': 'up_to_face', 'offset_from_surface': 'offset_from_face'}
END_KEYS = {'type', 'depth', 'body', 'face', 'face_ray', 'offset', 'translate', 'sheet', 'feature', 'plane'}
STANDARD_PLANES = {'front': 'Front', 'top': 'Top', 'right': 'Right'}
FALLBACKS = ('report', 'use', 'none')
COVERAGE_SAMPLES = 64        # profile points cast at the target when no variant builds (F4)
FACE_ENDS = ('up_to_face', 'offset_from_face')
PROBE_KEYS = {'origin', 'direction', 'hit_mm', 'miss', 'tol', 'bodies'}
MAX_ATTEMPTS = 8
PROBE_TOLERANCE = 0.05       # mm
NO_CHANGE_MM3 = 1e-6         # a variant that changes the solid volume less than this changed nothing
ROLLBACK_MM3 = 1e-3          # the volume after a deleted variant equals the volume before within this
REASONS = {'bodies': 'BODY_COUNT', 'volume_delta': 'VOLUME_OUT_OF_RANGE', 'probe': 'PROBE_MISMATCH',
           'feature_error': 'FEATURE_ERROR', 'no_change': 'NO_CHANGE', 'other_bodies': 'OTHER_BODIES_CHANGED',
           'new_bodies': 'NEW_BODIES'}
GUARD_HINT = ("the guard rejected it: expect={'bodies': n} accepts new bodies (a cut that splits its body), "
              'scope= names the bodies it may change, guard=False turns the guard off')
# The body states the guard compares (patched in the tests).
body_states = body_guard.read_states


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _positive(value):
    return _number(value) and value > 0


# ---------------------------------------------------------------------------------------------
# Arguments
# ---------------------------------------------------------------------------------------------

def end_spec(end, depth=None):
    """{'type', 'depth', 'body', 'face', 'face_ray', 'offset', 'translate'} from a type name or a dict."""
    spec = {'type': end} if isinstance(end, str) else dict(end or {})
    unknown = set(spec) - END_KEYS
    if unknown:
        raise ValueError(f'Unknown end keys {sorted(unknown)}; allowed: {sorted(END_KEYS)}')
    kind = END_ALIASES.get(spec.get('type'), spec.get('type'))
    if kind not in END_TYPES:
        raise ValueError(f"end type is one of {sorted(END_TYPES)} (got {spec.get('type')!r})")
    spec['type'] = kind
    if depth is not None:
        spec.setdefault('depth', depth)
    if kind in ('blind', 'mid_plane') and not _positive(spec.get('depth')):
        raise ValueError(f'{kind} needs depth > 0 (mm)')
    if kind == 'up_to_body' and spec.get('body') is None:
        raise ValueError('up_to_body needs body (a name or a body)')
    if kind in FACE_ENDS:
        ray = spec.get('face_ray')
        if spec.get('face') is None and spec.get('sheet') is None and spec.get('feature') is None and \
                spec.get('plane') is None and not (isinstance(ray, dict) and 'origin' in ray and 'direction' in ray):
            raise ValueError(f"{kind} needs face, sheet, feature, plane or face_ray {{'origin', 'direction'}} (mm)")
    if kind == 'offset_from_face' and not _positive(spec.get('offset')):
        raise ValueError('offset_from_face needs offset > 0 (mm)')
    return spec


def merge_spec(kind, merge, scope):
    """(merge flag, scope list) of merge False | True | a body name: a name joins the boss to that body only."""
    scope = list(scope) if scope else []
    if isinstance(merge, str):
        if kind == 'cut':
            raise ValueError('merge is for a boss; a cut changes the bodies in scope')
        if scope and scope != [merge]:
            raise ValueError('merge=<body> joins that body only: leave scope out (or pass merge=True with scope)')
        return True, [merge]
    if not isinstance(merge, bool):
        raise ValueError('merge is False, True or the name of the body to join')
    if merge and kind == 'cut':
        raise ValueError('merge is for a boss; a cut changes the bodies in scope')
    if scope and kind == 'boss' and not merge:
        raise ValueError('scope is for a cut or a merged boss (merge=True); an unmerged boss makes a new body')
    return merge, scope


def guard_check(before, after, kind, scope_names, merge, expected_bodies):
    """The guard problems of one variant (F4): bodies outside the scope unchanged and no new bodies; an unmerged
    boss changes no existing body."""
    if before is None or after is None:
        return []
    new_body = kind == 'boss' and not merge
    return body_guard.guard_problems(before, after, scope=scope_names or None, new_body=new_body,
                                     expected_bodies=expected_bodies)


def draft_spec(draft):
    """(angle in degrees, the draft_outward values to try in order)."""
    if draft is None:
        return 0.0, [None]
    if isinstance(draft, dict):
        unknown = set(draft) - {'angle', 'outward'}
        if unknown:
            raise ValueError(f"Unknown draft keys {sorted(unknown)}; allowed: ['angle', 'outward']")
        angle, outward = draft.get('angle'), draft.get('outward')
    else:
        angle, outward = draft, None
    if not _number(angle) or not 0 < angle < 90:
        raise ValueError('draft is an angle in degrees between 0 and 90, or {angle, outward}')
    if outward is not None and not isinstance(outward, bool):
        raise ValueError('draft outward is true (the profile grows away from the sketch), false or None (both)')
    return float(angle), ([outward] if outward is not None else [False, True])


def expect_spec(expect):
    """{'probes', 'volume_delta', 'bodies'} checked: a probe has origin, direction and hit_mm or miss=true."""
    expect = dict(expect or {})
    unknown = set(expect) - {'probes', 'volume_delta', 'bodies'}
    if unknown:
        raise ValueError(f"Unknown expect keys {sorted(unknown)}; allowed: ['bodies', 'probes', 'volume_delta']")
    probes = []
    for item in expect.get('probes') or []:
        probe = dict(item)
        if set(probe) - PROBE_KEYS:
            raise ValueError(f'Unknown probe keys {sorted(set(probe) - PROBE_KEYS)}; allowed: {sorted(PROBE_KEYS)}')
        if not probe.get('miss') and not _number(probe.get('hit_mm')):
            raise ValueError('A probe has hit_mm (distance from origin to the first hit, mm) or miss=true')
        if 'origin' not in probe or 'direction' not in probe:
            raise ValueError('A probe has origin and direction (mm)')
        helpers._unit(probe['direction'])
        probe['tol'] = float(probe.get('tol', PROBE_TOLERANCE))
        probes.append(probe)
    volume = expect.get('volume_delta')
    if volume is not None:
        if not (isinstance(volume, (list, tuple)) and len(volume) == 2 and all(map(_number, volume))
                and volume[0] <= volume[1]):
            raise ValueError('volume_delta is [min, max] mm3 of all solid bodies after minus before (a cut is negative)')
        volume = [float(volume[0]), float(volume[1])]
    bodies = expect.get('bodies')
    if bodies is not None and (not isinstance(bodies, int) or isinstance(bodies, bool) or bodies < 0):
        raise ValueError('bodies is the number of solid bodies afterwards')
    return {'probes': probes, 'volume_delta': volume, 'bodies': bodies}


# ---------------------------------------------------------------------------------------------
# Variants
# ---------------------------------------------------------------------------------------------

def sketch_normal(sketch):
    """The normal of a sketch in model coordinates (its z axis), or None."""
    try:
        start, end = helpers.sketch_to_model(sketch, [[0, 0, 0], [0, 0, 1]])
    except Exception:
        return None
    normal = [b - a for a, b in zip(start, end)]
    length = math.sqrt(sum(v * v for v in normal))
    return [round(v / length, 9) for v in normal] if length > 1e-9 else None


def predict_reverse(kind, normal, toward):
    """(Dir flag that runs the extrusion along toward, cosine of toward and the normal) or (None, ...)."""
    if toward is None or normal is None:
        return None, None
    cosine = sum(a * b for a, b in zip(normal, helpers._unit(toward)))
    if abs(cosine) < 1e-3:
        return None, round(cosine, 6)           # toward lies in the sketch plane
    along = cosine > 0
    # A boss runs along the normal with Dir=False, a cut against it.
    return (along if kind == 'cut' else not along), round(cosine, 6)


def candidates(end_type, outward_options, predicted):
    """The flag variants in the order they are tried.

    A predicted direction is the surest flag: all its variants come first, the offset side changing
    before the draft side (what "offset reverse" means was the most frequent wrong guess; the draft side
    is measured). Without a prediction both directions are tried for each offset and draft side.
    """
    first = bool(predicted) if predicted is not None else False
    offsets = [False, True] if end_type == 'offset_from_face' else [None]
    variants = [{'reverse': reverse, 'draft_outward': outward, 'offset_reverse': offset}
                for reverse in (first, not first) for outward in outward_options for offset in offsets]

    def rank(flags):
        wrong_side = flags['reverse'] != first
        offset_side = bool(flags['offset_reverse'])
        draft_side = flags['draft_outward'] is not None and flags['draft_outward'] != outward_options[0]
        return (wrong_side, draft_side, offset_side) if predicted is not None else (draft_side, offset_side,
                                                                                    wrong_side)
    return sorted(variants, key=rank)


# ---------------------------------------------------------------------------------------------
# One variant
# ---------------------------------------------------------------------------------------------

def solid_state(automation, doc):
    names, volume = [], 0.0
    for body in automation._get_solid_bodies(doc) or []:
        names.append(str(com_get(body, 'Name')))
        volume += float(native(body, 'IBody2').GetMassProperties(1.0)[3]) * 1e9
    return {'names': names, 'volume_mm3': volume}


def end_face(spec, doc):
    """The end face: face itself; the face of a sheet body or of a feature (sheet=, feature=; face_ray chooses
    among several); or the face face_ray hits on any visible body, sheets included (the
    face of a sheet had to be found with raw COM)."""
    if spec.get('face') is not None:
        return wrap(spec['face'])
    ray = spec.get('face_ray')
    owner = None
    if spec.get('sheet') is not None:
        owner = helpers.as_body(spec['sheet'], doc)
        faces = list(com_get(native(owner, 'IBody2'), 'GetFaces', default=None) or [])
        label = f"the sheet {spec['sheet']}"
    elif spec.get('feature') is not None:
        faces = list(com_get(native(helpers.as_feature(spec['feature'], doc), 'IFeature'), 'GetFaces',
                             default=None) or [])
        label = f"the feature {spec['feature']}"
    else:
        faces = None
        label = None
    if faces is not None:
        if not faces:
            raise LookupError(f'{label} has no face')
        if len(faces) == 1:
            return wrap(faces[0])
        if not ray:
            raise LookupError(f'{label} has {len(faces)} faces: give face_ray to choose one')
    hit = helpers.ray_cast(ray['origin'], ray['direction'], bodies=[owner] if owner is not None else None,
                           faces=True, doc=doc, kind='any')[0]
    if hit is None or hit.get('face') is None:
        raise LookupError('face_ray hits no face of a visible body' + (f' of {label}' if label else ''))
    return hit['face']


def end_plane(plane, doc):
    """The reference plane feature an extrusion ends at: 'Front', 'Top', 'Right' (any language), a plane name or the
    feature (on SW2026 a boss and a cut end at a plane, hidden or not, selected with
    IFeature.Select2 and mark 1, as "up to surface")."""
    if not isinstance(plane, str):
        return helpers.as_feature(plane, doc)
    if plane.lower() in STANDARD_PLANES:
        from .shape_native import NativeCompiler
        automation, doc = helpers._context(doc)
        return NativeCompiler(automation, doc).standard_plane(STANDARD_PLANES[plane.lower()])
    from .build_helpers import feature
    item = feature(plane, doc)
    if item is None or str(com_get(item, 'GetTypeName2', default='') or '') != 'RefPlane':
        raise LookupError(f'{plane} is not a reference plane')
    return item


def plane_frame(plane, doc=None):
    """{origin (mm), x, y, normal} of a reference plane from IRefPlane.Transform: its rows are the x axis, the y axis
    and the normal, then a point of the plane in metres (read on SW2026: Top Plane x (1, 0, 0), y (0, 0, -1), normal
    (0, 1, 0))."""
    from .com_utils import typed
    item = end_plane(plane, doc)
    reference = typed(com_get(native(item, 'IFeature'), 'GetSpecificFeature2'), 'IRefPlane')
    data = [float(v) for v in list(com_get(com_get(reference, 'Transform'), 'ArrayData'))]
    return {'origin': [v * 1000. for v in data[9:12]], 'x': data[0:3], 'y': data[3:6], 'normal': data[6:9],
            'name': str(com_get(item, 'Name'))}


def _select(target, interface, append, mark, doc, what):
    """IFeature.Select2 takes the mark as a number, IBody2.Select2 and IEntity.Select4 a select data object."""
    item = helpers.cast(target, interface) or native(target, interface)
    if interface == 'IFeature':
        done = item.Select2(append, int(mark))
    elif interface == 'IBody2':
        done = item.Select2(append, create_select_data(doc, int(mark)))
    else:
        done = item.Select4(append, create_select_data(doc, int(mark)))
    if not done:
        raise LookupError(f'Cannot select {what}')


def _select_contours(profile, doc):
    """Every contour of a profile sketch (mark 4): loops nested more than two deep are extruded only this way."""
    sketch = native(com_get(native(profile, 'IFeature'), 'GetSpecificFeature2'), 'ISketch')
    contours = list(com_get(sketch, 'GetSketchContours') or [])
    if not contours:
        raise LookupError('the contours of the profile sketch')
    for index, contour in enumerate(contours):
        if not native(contour, 'ISketchContour').Select2(index > 0, create_select_data(doc, 4)):
            raise LookupError(f'contour {index + 1} of the profile sketch')


def _select_way(way, doc):
    """The line of a 3D sketch an extrude runs along (mark 16, measured on SW2026 SP2.1)."""
    sketch = native(com_get(native(way, 'IFeature'), 'GetSpecificFeature2'), 'ISketch')
    lines = list(com_get(sketch, 'GetSketchSegments') or [])
    if len(lines) != 1 or not native(lines[0], 'ISketchSegment').Select4(True, create_select_data(doc, 16)):
        raise LookupError('the line an extrude runs along')


def build(automation, doc, kind, sketch_name, spec, flags, angle, scope, merge):
    """One FeatureCut4 / FeatureExtrusion3 call with these flags: the feature, or None when SolidWorks refuses.
    spec['way']: a sketch of one line the extrude runs along; spec['all_contours']: every contour of the sketch."""
    doc.ClearSelection2(True)
    profile = helpers.as_feature(sketch_name, doc)
    if spec.get('all_contours'):
        _select_contours(profile, doc)
    else:
        _select(profile, 'IFeature', False, SwFeatureMarks.PROFILE, doc, f'the sketch {sketch_name}')
    if spec.get('way') is not None:
        _select_way(spec['way'], doc)
    end = spec['type']
    if end == 'up_to_body':
        _select(helpers.as_body(spec['body'], doc), 'IBody2', True, SwFeatureMarks.END_REFERENCE, doc, 'the end body')
    if end in FACE_ENDS and spec.get('plane') is not None:
        _select(end_plane(spec['plane'], doc), 'IFeature', True, SwFeatureMarks.END_REFERENCE, doc, 'the end plane')
    elif end in FACE_ENDS:
        _select(end_face(spec, doc), 'IEntity', True, SwFeatureMarks.END_REFERENCE, doc, 'the end face')
    for body in scope:
        _select(helpers.as_body(body, doc), 'IBody2', True, SwFeatureMarks.CUT_SCOPE_BODY, doc, f'the body {body}')
    t1 = int(END_TYPES[end])
    d1 = float(spec['offset'] if end == 'offset_from_face' else spec.get('depth') or 10.0) / 1000.
    drafted = angle > 0
    outward = bool(flags['draft_outward'])
    offset_reverse = bool(flags['offset_reverse'])
    translate = bool(spec.get('translate', False))
    scoped = bool(scope)
    manager = native(doc.FeatureManager, 'IFeatureManager')
    if kind == 'cut':
        return manager.FeatureCut4(True, False, bool(flags['reverse']), t1, 0, d1, 0.0, drafted, False, outward, False,
                                   math.radians(angle), 0.0, offset_reverse, False, translate, False, False, scoped,
                                   not scoped, False, False, False, 0, 0.0, False, False)
    return manager.FeatureExtrusion3(True, False, bool(flags['reverse']), t1, 0, d1, 0.0, drafted, False, outward,
                                     False, math.radians(angle), 0.0, offset_reverse, False, translate, False,
                                     bool(merge), True, not scoped, 0, 0.0, False)


def keep_scope_names(scope_names, before_names, doc):
    """Put back the names of scope bodies that took the name of the new feature.

    Measured on SW2026 SP2.1: a body still called after its feature (the default name) takes the name of
    a cut that changes it, and the new name again when the cut is renamed; a name of its own survives both.
    SolidWorks refuses to give such a body its earlier default name back directly (the history carries it
    for that body); rename_body gets it there through a temporary name of its own (via in the record), and
    from then on the body keeps its name.
    """
    after = helpers.body_names(doc)
    missing = [name for name in scope_names if name not in after]
    if not missing:
        return []
    new = [name for name in after if name not in before_names]
    if len(missing) == 1 and len(new) == 1:
        return [helpers.rename_body(new[0], missing[0], doc)]
    return [{'lost': missing, 'new': new, 'refused': True,
             'reason': 'More than one scope body changed its name; rename_body them by position'}]


def measure(automation, doc, checks, before):
    state = solid_state(automation, doc)
    probes = []
    for probe in checks['probes']:
        hit = helpers.ray_cast(probe['origin'], probe['direction'], bodies=probe.get('bodies'), doc=doc)[0]
        probes.append(None if hit is None else round(float(hit['distance']), 4))
    return {'volume_delta_mm3': round(state['volume_mm3'] - before['volume_mm3'], 4), 'bodies': len(state['names']),
            'probes': probes}, state


def problems(checks, measured):
    found = []
    if checks['bodies'] is not None and measured['bodies'] != checks['bodies']:
        found.append({'check': 'bodies', 'expected': checks['bodies'], 'actual': measured['bodies']})
    if checks['volume_delta'] is not None:
        low, high = checks['volume_delta']
        if not low <= measured['volume_delta_mm3'] <= high:
            found.append({'check': 'volume_delta', 'expected': [low, high], 'actual': measured['volume_delta_mm3']})
    for index, (probe, distance) in enumerate(zip(checks['probes'], measured['probes'])):
        if probe.get('miss'):
            if distance is not None:
                found.append({'check': 'probe', 'index': index, 'expected': 'miss', 'actual': distance})
        elif distance is None or abs(distance - float(probe['hit_mm'])) > probe['tol']:
            found.append({'check': 'probe', 'index': index, 'expected': float(probe['hit_mm']), 'tol': probe['tol'],
                          'actual': distance})
    return found


def refused_rename(answer):
    """The answer of rename_body when the body did not take the name (body_rename of a checked helper), else None."""
    return answer if isinstance(answer, dict) and answer.get('refused') else None


def new_body(names, before_names, previous):
    """The one body of names that is new against before_names, read after the renames: a body that refused a name of
    its own is still called after its feature and follows its new name (review of 6.46.0rc31). previous when there is
    not exactly one."""
    added = [item for item in names if item not in before_names]
    return added[0] if len(added) == 1 else previous


def drop(automation, doc, feature, before):
    """Delete a rejected variant (its sketch stays); True when the solids are as before."""
    deleted = automation._delete_feature_object(doc, feature, str(com_get(feature, 'Name')))
    after = solid_state(automation, doc)
    return bool(deleted) and sorted(after['names']) == sorted(before['names']) and \
        abs(after['volume_mm3'] - before['volume_mm3']) < ROLLBACK_MM3


# ---------------------------------------------------------------------------------------------
# The loop
# ---------------------------------------------------------------------------------------------

def _thin(points, limit):
    if len(points) <= limit:
        return points
    step = len(points) / float(limit)
    return [points[int(index * step)] for index in range(limit)]


def outline_points(sketch_name, step_mm=0.5):
    """Points (model mm) along the segments of a profile sketch: a line every step_mm, an arc by its angle, a spline
    by its curve; construction geometry and the centres of arcs left out (the review of 6.46.0rc29: the sketch points
    of a circle are its centre alone). [] when the segments cannot be read."""
    from .sweep_checked import _segments, _sketch, segment_polyline
    sketch = _sketch(helpers.as_feature(sketch_name))
    points = []
    for segment in _segments(sketch):
        local, _ = segment_polyline(segment, step_mm)
        dense = []
        for a, b in zip(local, local[1:]):
            count = max(1, int(math.ceil(math.dist(a, b) / step_mm)))
            dense += [[x + (y - x) * k / count for x, y in zip(a, b)] for k in range(count)]
        if local:
            dense.append(local[-1])
        points += helpers.sketch_to_model(sketch, dense) if dense else []
    return points


def _profile_samples(sketch_name, limit=COVERAGE_SAMPLES):
    """Points of the profile in model mm along its segments, thinned to at most limit; the sketch points when the
    segments give none."""
    try:
        points = outline_points(sketch_name)
    except Exception as exc:
        from .com_utils import is_rpc_disconnect
        if is_rpc_disconnect(exc):
            raise
        points = []
    return _thin(points or helpers.sketch_points_mm(sketch_name) or [], limit)


EDGE_TOLERANCE_MM = 0.01      # a profile point this close to an edge of the target lies on it
MAX_TARGET_EDGES = 2000
EDGE_SAMPLES = 12             # pieces of a curved edge in the diagnosis (a straight one is its chord)
EDGE_PROFILE_SAMPLES = 400    # profile points checked against the edges


def _edge_point(edge, t):
    values = [float(v) * 1000. for v in list(edge.Evaluate2(t, 0) or [])[:3]]
    return values if len(values) == 3 else None


def _off_chord(point, a, b):
    ab = [y - x for x, y in zip(a, b)]
    length = sum(v * v for v in ab)
    t = 0. if length < 1e-18 else max(0., min(1., sum((p - x) * v for p, x, v in zip(point, a, ab)) / length))
    return math.dist(point, [x + t * v for x, v in zip(a, ab)])


def edge_points(edge, count=EDGE_SAMPLES):
    """Points (model mm) along an edge from its start to its end: the two ends of a straight edge, count pieces of a
    curved one (IEdge.Evaluate2 over the range of GetCurveParams3: a circle is no longer a point, nor a half circle
    its diameter, the review of 6.46.0rc29). [] when the edge has no parameters."""
    item = native(edge, 'IEdge')
    params = com_get(item, 'GetCurveParams3', default=None)
    if params is None:
        return []
    a = [float(v) * 1000. for v in list(params.StartPoint)[:3]]
    b = [float(v) * 1000. for v in list(params.EndPoint)[:3]]
    try:
        t0, t1 = float(params.UMinValue), float(params.UMaxValue)
        middle = _edge_point(item, (t0 + t1) / 2.)
    except Exception as exc:
        from .com_utils import is_rpc_disconnect
        if is_rpc_disconnect(exc):
            raise
        return [a, b]
    if middle is None or _off_chord(middle, a, b) <= EDGE_TOLERANCE_MM / 10.:
        return [a, b]
    inner = [_edge_point(item, t0 + (t1 - t0) * k / count) for k in range(1, count)]
    return [a] + [point for point in inner if point is not None] + [b]


def edge_segments(bodies, doc=None, limit=MAX_TARGET_EDGES):
    """[(start, end)] (model mm) of the edges of bodies as polylines (edge_points), at most limit edges."""
    segments, read = [], 0
    for body in bodies:
        for edge in list(com_get(native(body, 'IBody2'), 'GetEdges', default=None) or []):
            if read >= limit:
                return segments
            read += 1
            points = edge_points(edge)
            segments.extend(zip(points, points[1:]))
    return segments


def profile_on_edges(points, segments, tolerance=EDGE_TOLERANCE_MM):
    """{share, at} of the profile points lying on one of the segments (pure, numpy), or None when none does."""
    import numpy as np
    if not points or not segments:
        return None
    p = np.asarray(points, float)
    a = np.asarray([segment[0] for segment in segments], float)
    b = np.asarray([segment[1] for segment in segments], float)
    # Only the segments near the profile.
    low, high = p.min(axis=0) - tolerance, p.max(axis=0) + tolerance
    keep = np.all(np.minimum(a, b) <= high, axis=1) & np.all(np.maximum(a, b) >= low, axis=1)
    a, b = a[keep], b[keep]
    if not len(a):
        return None
    ab = b - a
    length = np.einsum('ij,ij->i', ab, ab)
    on = np.zeros(len(p), dtype=bool)
    for start in range(0, len(p), 64):
        chunk = p[start:start + 64]
        t = np.einsum('pij,ij->pi', chunk[:, None, :] - a[None], ab) / np.where(length > 1e-18, length, 1.)[None]
        t = np.where(length[None] > 1e-18, np.clip(t, 0., 1.), 0.)
        nearest = a[None] + t[..., None] * ab[None]
        on[start:start + 64] = (np.linalg.norm(chunk[:, None, :] - nearest, axis=2) <= tolerance).any(axis=1)
    hits = [list(map(float, point)) for point, flag in zip(p, on) if flag]
    if not hits:
        return None
    return {'share': round(len(hits) / len(points), 4), 'at': [[round(v, 3) for v in p] for p in hits[:6]],
            'hint': 'the profile runs along edges of the target (a split line): inset it by 0.03 mm'}


def target_coverage(sketch_name, direction, bodies, doc):
    """F4: rays from the points of the profile along the extrusion to the target: the share that hits, where they
    miss and the spread of the gaps (car body: an outline reaching past its target, a target 0.02-0.08 mm below where it
    should be)."""
    samples = _profile_samples(sketch_name)
    if not samples:
        return None
    hits = helpers.ray_cast(samples, direction, bodies=bodies, mode='first', doc=doc, kind='any')
    distances = [hit['distance'] for hit in hits if hit is not None]
    misses = [point for point, hit in zip(samples, hits) if hit is None]
    report = {'samples': len(samples), 'hit_share': round(len(distances) / len(samples), 3),
              'miss_at': [[round(v, 3) for v in point] for point in misses[:8]]}
    if distances:
        report.update(min_gap_mm=round(min(distances), 4), max_gap_mm=round(max(distances), 4))
    return report


def _diagnose_no_feature(automation, doc, kind, sketch_name, spec, scope_names, merge, normal, predicted, before,
                         fallback, name):
    """F4: why no variant built, and whether a blind extrusion to the measured depth does."""
    diagnosis = {}
    direction = None
    # The Dir flag the variants started with: a boss runs along the sketch normal with Dir=False, a cut against it.
    reverse = bool(predicted) if predicted is not None else False
    if normal is not None:
        along = (not reverse) if kind == 'boss' else reverse
        direction = normal if along else [-v for v in normal]
    if spec['type'] in FACE_ENDS and spec.get('plane') is not None:
        # An end plane is no body to cast rays at: say where it lies along the extrusion instead.
        return _plane_diagnosis(sketch_name, spec, direction, doc)
    targets = None
    if spec['type'] == 'up_to_body':
        targets = [helpers.as_body(spec['body'], doc)]
    elif spec['type'] in FACE_ENDS and spec.get('sheet') is not None:
        targets = [helpers.as_body(spec['sheet'], doc)]
    elif scope_names:
        targets = [helpers.as_body(body, doc) for body in scope_names]
    if direction is not None:
        try:
            coverage = target_coverage(sketch_name, direction, targets, doc)
            if coverage is not None:
                diagnosis['target_coverage'] = coverage
                if coverage['hit_share'] < 1:
                    diagnosis['cause'] = 'PROFILE_PAST_TARGET'
        except Exception as exc:
            diagnosis['coverage_error'] = str(exc)[:200]
    faults = []
    for body in targets or []:
        try:
            count = int(com_get(native(com_get(native(body, 'IBody2'), 'Check3'), 'IFaultEntity'), 'Count'))
        except Exception:
            continue
        if count:
            faults.append({'body': str(com_get(body, 'Name')), 'faults': count})
    if faults:
        diagnosis['target_faults'] = faults
        diagnosis.setdefault('cause', 'TARGET_KERNEL_FAULTS')
    try:
        # A profile that runs along edges of the target (a split line of the host) failed every Boolean on the car body
        # (kernel error 1058); an inset of 0.03 mm fixed it. Without a target body (a blind or a through-all end) the
        # visible solid bodies are the targets (the review of 6.46.0rc29).
        from .native_mesh import visible
        edge_bodies = targets if targets else [body for body in automation._get_solid_bodies(doc) or []
                                               if visible(body)]
        on_edges = profile_on_edges(_profile_samples(sketch_name, EDGE_PROFILE_SAMPLES), edge_segments(edge_bodies, doc))
        if on_edges:
            diagnosis['profile_on_target_edges'] = on_edges
            diagnosis.setdefault('cause', 'PROFILE_ON_TARGET_EDGES')
    except Exception as exc:
        diagnosis['edges_error'] = str(exc)[:200]
    coverage = diagnosis.get('target_coverage') or {}
    depth = coverage.get('max_gap_mm')
    if fallback != 'none' and spec['type'] not in ('blind', 'mid_plane', 'through_all') and depth and depth > 0:
        trial = {'type': 'blind', 'depth': depth}
        flags = {'reverse': reverse, 'draft_outward': None, 'offset_reverse': False}
        try:
            feature = build(automation, doc, kind, sketch_name, trial, flags, 0., scope_names, merge)
        except LookupError:
            feature = None
        doc.ClearSelection2(True)
        if feature is not None:
            code, warning = helpers.error_code(feature)
            if not code or warning:
                diagnosis['fallback_worked'] = f'blind {round(depth, 4)} mm'
                if fallback == 'use':
                    feature_name = str(com_get(feature, 'Name'))
                    names = solid_state(automation, doc)['names']
                    added = [item for item in names if item not in before['names']]
                    result_body = added[0] if kind == 'boss' and not merge and len(added) == 1 else None
                    if name and result_body:
                        # As a variant that passed: the new body takes the name as its own before the feature.
                        diagnosis['fallback_body_rename'] = refused_rename(helpers.rename_body(result_body, name,
                                                                                               doc))
                    if name:
                        feature_name, _ = automation._rename_feature_safe(doc, feature, name)
                        if result_body:
                            result_body = new_body(solid_state(automation, doc)['names'], before['names'],
                                                   result_body)
                    if scope_names:
                        diagnosis['fallback_scope_names'] = keep_scope_names(scope_names, before['names'], doc)
                    diagnosis['fallback_feature'] = feature_name
                    if result_body:
                        diagnosis['fallback_body'] = result_body
                    return diagnosis
            drop(automation, doc, feature, before)
        else:
            diagnosis['fallback_worked'] = None
    return diagnosis


def _plane_diagnosis(sketch_name, spec, direction, doc):
    """Where the end plane lies along the extrusion from the profile points: behind them or parallel to the
    extrusion, SolidWorks makes no feature."""
    frame = plane_frame(spec['plane'], doc)
    diagnosis = {'end_plane': frame['name']}
    samples = _profile_samples(sketch_name)
    if direction is None or not samples:
        return diagnosis
    along = sum(a * b for a, b in zip(frame['normal'], direction))
    if abs(along) < 1e-6:
        diagnosis['cause'] = 'PLANE_PARALLEL'
        return diagnosis
    distances = [sum((o - p) * n for o, p, n in zip(frame['origin'], point, frame['normal'])) / along
                 for point in samples]
    diagnosis['plane_distance_mm'] = [round(min(distances), 4), round(max(distances), 4)]
    if min(distances) <= 0:
        diagnosis['cause'] = 'PLANE_BEHIND_PROFILE'
    return diagnosis


def extrude_checked(kind, sketch, end='blind', depth=None, toward=None, draft=None, scope=None, merge=False,
                    expect=None, name=None, max_attempts=MAX_ATTEMPTS, doc=None, fallback='report', guard=True):
    """A cut or boss from a sketch, tried with its flag variants until the result matches expect (mm).

    kind 'cut' | 'boss'; sketch: a name or the sketch. end: 'blind' (with depth), 'through_all', 'mid_plane'
    (depth is the total), or a dict {'type', 'depth', 'body' (up_to_body), 'face' or 'face_ray':
    {'origin', 'direction'} (up_to_face, offset_from_face), 'offset' (offset_from_face), 'translate'}.
    toward [dx, dy, dz]: where the material goes (boss) or is taken away (cut); that direction is tried
    first. draft: degrees, or {'angle', 'outward'}: outward=True grows the profile away from the sketch,
    False shrinks it, None tries both. scope: the bodies a cut may change or a merged boss may join (feature
    scope); their names are kept. merge: True joins the bodies the boss touches (or those in scope), a body name
    joins that body only; default False: a new body. guard (default True): a variant that changes a body outside
    the scope (any existing body for an unmerged boss) or adds bodies (a cut that splits its body, a merge that
    does not touch its body) is rejected: OTHER_BODIES_CHANGED, NEW_BODIES; expect={'bodies': n} allows new bodies.
    expect: {'probes': [{'origin', 'direction', 'hit_mm' (distance to the first hit) or 'miss': true, 'tol'
    (0.05), 'bodies'}], 'volume_delta': [min, max] (mm3, all solid bodies after minus before: a cut is
    negative), 'bodies': count}. Without expect the first variant SolidWorks builds without an error that
    changes the volume wins, which may still be the wrong one.
    Returns {ok, feature, flags, attempts: [{flags, ok, reason, problems, measured}], tried, ...}.
    end may also be {'type': 'up_to_face', 'sheet': name} or {'feature': name} (the face of a sheet body or of a
    feature; face_ray chooses among several), or {'type': 'up_to_face', 'plane': name} (a reference plane: 'Front',
    'Top', 'Right' or a plane name; a boss also ends at a sheet body of many faces with up_to_body, a cut does not on
    SW2026). When no variant builds a feature (NO_FEATURE in every attempt) the
    answer has diagnosis: target_coverage (rays from the profile to the target: hit_share, miss_at, gaps), the
    kernel faults of the target and, for an end at a body or face, whether a blind extrusion to the measured depth
    builds: fallback 'report' (default) deletes it again, 'use' keeps it (ok true, used_fallback), 'none' skips it.
    """
    if kind not in KINDS:
        raise ValueError("kind is 'cut' or 'boss'")
    if fallback not in FALLBACKS:
        raise ValueError("fallback is 'report', 'use' or 'none'")
    spec = end_spec(end, depth)
    angle, outward_options = draft_spec(draft)
    checks = expect_spec(expect)
    merge, scope = merge_spec(kind, merge, scope)
    if not isinstance(max_attempts, int) or isinstance(max_attempts, bool) or max_attempts < 1:
        raise ValueError('max_attempts is a whole number >= 1')
    automation, doc = helpers._context(doc)
    sketch_name = str(com_get(helpers.as_feature(sketch, doc), 'Name'))
    scope_names = [str(com_get(helpers.as_body(body, doc), 'Name')) for body in (scope or [])]
    normal = sketch_normal(sketch_name)
    predicted, cosine = predict_reverse(kind, normal, toward)
    variants = candidates(spec['type'], outward_options, predicted)[:max_attempts]
    prediction = {'sketch_normal': normal, 'toward': list(toward) if toward is not None else None,
                  'cosine': cosine, 'reverse': predicted}
    summary = {'kind': kind, 'sketch': sketch_name, 'end': spec['type'], 'draft_deg': angle or None,
               'prediction': prediction}
    if merge and scope_names:
        summary['merge_with'] = scope_names
    before = solid_state(automation, doc)
    guard_before = body_states(automation, doc) if guard else None
    attempts = []
    started = time.perf_counter()
    for flags in variants:
        mark = time.perf_counter()
        attempt = {'flags': {key: value for key, value in flags.items() if value is not None}}
        attempts.append(attempt)
        try:
            feature = build(automation, doc, kind, sketch_name, spec, flags, angle, scope_names, merge)
        except LookupError as exc:
            # A selection that fails fails for every variant.
            doc.ClearSelection2(True)
            attempt.update(ok=False, reason='SELECTION_FAILED', error=str(exc))
            return {'ok': False, 'reason': 'SELECTION_FAILED', **summary, 'attempts': attempts, 'tried': len(attempts),
                    'part_changed': False}
        doc.ClearSelection2(True)
        if feature is None:
            attempt.update(ok=False, reason='NO_FEATURE', elapsed_sec=round(time.perf_counter() - mark, 3))
            continue
        code, warning = helpers.error_code(feature)
        renamed = keep_scope_names(scope_names, before['names'], doc) if scope_names else []
        measured, state = measure(automation, doc, checks, before)
        attempt['measured'] = measured
        if code and not warning:
            found = [{'check': 'feature_error', 'code': code, 'code_name': error_name(code)}]
        elif abs(measured['volume_delta_mm3']) < NO_CHANGE_MM3:
            found = [{'check': 'no_change'}]
        else:
            found = problems(checks, measured)
            if guard_before is not None:
                found += guard_check(guard_before, body_states(automation, doc), kind, scope_names, merge,
                                     checks['bodies'])
        if not found:
            feature_name = str(com_get(feature, 'Name'))
            rename_warning = body_rename = None
            added = [item for item in state['names'] if item not in before['names']]
            result_body = added[0] if kind == 'boss' and not merge and len(added) == 1 else None
            if name and result_body:
                # 6.46.0rc30 MCP check: the new body was only called after the renamed feature, so the next cut
                # renamed it (Blk to Cut-Extrude1); a name of its own holds. A refusal is reported (body_rename).
                body_rename = refused_rename(helpers.rename_body(result_body, name, doc))
            if name:
                feature_name, rename_warning = automation._rename_feature_safe(doc, feature, name)
                if scope_names:
                    # A body named after the feature follows its new name: put the scope names back again.
                    renamed += keep_scope_names(scope_names, before['names'], doc)
                state = solid_state(automation, doc)
                if result_body:
                    result_body = new_body(state['names'], before['names'], result_body)
            attempt.update(ok=True, elapsed_sec=round(time.perf_counter() - mark, 3))
            return {'ok': True, 'feature': feature_name, **({'rename_warning': rename_warning} if rename_warning else {}),
                    'flags': attempt['flags'], **summary, 'attempts': attempts, 'tried': len(attempts),
                    'volume_delta_mm3': measured['volume_delta_mm3'], 'bodies': state['names'],
                    **({'result_body': result_body} if result_body else {}),
                    **({'body_rename': body_rename} if body_rename else {}),
                    **({'scope_names': renamed} if renamed else {}),
                    'elapsed_sec': round(time.perf_counter() - started, 3)}
        attempt.update(ok=False, reason=REASONS[found[0]['check']], problems=found)
        restored = drop(automation, doc, feature, before)
        attempt.update(rolled_back=restored, elapsed_sec=round(time.perf_counter() - mark, 3))
        if not restored:
            return {'ok': False, 'reason': 'ROLLBACK_INCOMPLETE', **summary, 'attempts': attempts,
                    'tried': len(attempts), 'part_changed': True,
                    'hint': 'The rejected variant could not be removed cleanly: check the tree (feature_health)'}
    answer = {'ok': False, 'reason': 'NO_VARIANT_MATCHED', **summary, 'attempts': attempts, 'tried': len(attempts),
              'part_changed': False, 'elapsed_sec': round(time.perf_counter() - started, 3),
              'hint': 'Every variant was rejected: read problems and measured of each attempt'}
    guarded = [item for item in attempts if item.get('reason') in ('OTHER_BODIES_CHANGED', 'NEW_BODIES')]
    if guarded:
        answer['hint'] += f"; {len(guarded)} built but {GUARD_HINT}"
    if attempts and all(item.get('reason') == 'NO_FEATURE' for item in attempts):
        try:
            diagnosis = _diagnose_no_feature(automation, doc, kind, sketch_name, spec, scope_names, merge, normal,
                                             predicted, before, fallback, name)
        except Exception as exc:
            diagnosis = {'error': str(exc)[:200]}
        answer['diagnosis'] = diagnosis
        if diagnosis.get('fallback_feature'):
            state = solid_state(automation, doc)
            body = diagnosis.pop('fallback_body', None)
            body_rename = diagnosis.pop('fallback_body_rename', None)
            scope_kept = diagnosis.pop('fallback_scope_names', None)
            answer.update(ok=True, reason=None, feature=diagnosis['fallback_feature'], used_fallback=True,
                          part_changed=True, bodies=state['names'],
                          **({'result_body': body} if body else {}),
                          **({'body_rename': body_rename} if body_rename else {}),
                          **({'scope_names': scope_kept} if scope_kept else {}),
                          volume_delta_mm3=round(state['volume_mm3'] - before['volume_mm3'], 4),
                          hint=f"No variant ended at the {spec['type'].replace('_', ' ')}; "
                               f"{diagnosis['fallback_worked']} was kept (fallback='use')")
            answer.pop('reason')
        elif diagnosis.get('fallback_worked'):
            answer['hint'] = (f"No variant ended at the {spec['type'].replace('_', ' ')}, but "
                              f"{diagnosis['fallback_worked']} builds (deleted again; fallback='use' keeps it)")
    return answer


HELPERS = {'extrude_checked': extrude_checked}
