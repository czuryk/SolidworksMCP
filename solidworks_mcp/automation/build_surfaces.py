"""Planes, curves, outlines, surfaces and faces for execute_python.

The shape program compiler already builds these natively and was debugged on real parts: a plane through three exact
points (shape_native.frame_plane), outlines and one-spline 3D curves (shape_freeform), boundary and loft surfaces,
planar caps, offsets with a side check by ray, knit, thicken and a cut by a sheet (shape_sheets). The helpers below run
those same builders on the active part (one implementation, two entrances), so a part without a shape program gets them
without the 14 KB of swlib.py, d4lib.py and insert_lib.py the car body agent wrote itself.

Every helper answers {ok, feature, sheets, bodies, part_changed, ...}; a failure is {ok: False, reason, message,
part_changed} with the compiler's code (SURFACE_NATIVE_FAILED, KNIT_NOT_CLOSED, OUTLINE_NATIVE_REGIONS...). A name in
use is refused before anything is built (NAME_TAKEN). Units: mm.

F3b adds what the compiler never built: trimming, extending and filling sheets, replacing and moving faces. Each native
call was probed on SW2026 SP2.1 before it was written here (12.12.2026): the selection marks, the enum values and what
SolidWorks refuses are in the comments of that section.
"""

from __future__ import annotations

import math

import pythoncom
from win32com.client import VARIANT

from ..shape_program import ProgramError
from .com_utils import array_r8, com_get, create_select_data, is_rpc_disconnect, select_by_id2, typed
from .feature_health import SKETCH_TYPES, error_name, native, wrap
from .script_helpers import _context, cast, error_code, face_id

STANDARD = {'front': 'Front', 'top': 'Top', 'right': 'Right'}
AXES = {'x': (1., 0., 0.), 'y': (0., 1., 0.), 'z': (0., 0., 1.)}


def _compiler(doc=None):
    from .shape_native import NativeCompiler
    automation, doc = _context(doc)
    return automation, doc, NativeCompiler(automation, doc)


def _feature_count(doc):
    return int(com_get(doc, 'GetFeatureCount', default=0) or 0)


def _taken(doc, name):
    from .build_helpers import exists
    return exists(name, doc)


def _plain(details):
    """Details of a refusal that travel in a script answer (numbers, text, lists of them)."""
    return {key: value for key, value in (details or {}).items()
            if isinstance(value, (str, int, float, bool, list, tuple, dict)) or value is None}


def _run(build, c, spec, doc):
    name = spec['id']
    if _taken(doc, name):
        return {'ok': False, 'reason': 'NAME_TAKEN', 'feature': name, 'part_changed': False}
    count = _feature_count(doc)
    try:
        build(c, spec)
    except ProgramError as exc:
        return {'ok': False, 'reason': exc.code, 'message': str(exc), 'details': _plain(exc.details),
                'part_changed': _feature_count(doc) != count}
    item = dict(c.components.get(name) or {})
    answer = {'ok': True, 'feature': name, 'sheets': item.pop('sheets', []), 'bodies': item.pop('bodies', []),
              'part_changed': True}
    for key in ('area_mm2', 'volume_mm3', 'open_edges', 'regions', 'entities', 'offset', 'loop_edges',
                'loop_distance_mm', 'thickness', 'removed_volume_mm3'):
        if key in item:
            answer[key] = item[key]
    return answer


def _register(c, names, role):
    """Script inputs are bodies by name: the compiler builders find them through c.components."""
    for name in names:
        if role == 'sheets':
            c.components.setdefault(name, {'feature': name, 'sheets': [name], 'bodies': []})
        else:
            c.components.setdefault(name, {'feature': name, 'bodies': [name], 'sheets': []})


def _hide_features(doc, names):
    """Hide sketches and reference geometry by name; the names hidden."""
    from .build_helpers import feature
    hidden = []
    model = typed(doc, 'IModelDoc2')
    for name in names:
        item = feature(name, doc)
        if item is None:
            continue
        kind = str(com_get(item, 'GetTypeName2', default='') or '')
        doc.ClearSelection2(True)
        if not native(item, 'IFeature').Select2(False, 0):
            continue
        if kind in SKETCH_TYPES:
            model.BlankSketch()
        else:
            model.BlankRefGeom()
        doc.ClearSelection2(True)
        hidden.append(name)
    return hidden


# ---------------------------------------------------------------------------------------------
# F2: planes, curves, outlines, hiding
# ---------------------------------------------------------------------------------------------

def _unit(vector):
    values = [float(v) for v in vector]
    length = math.sqrt(sum(v * v for v in values))
    if len(values) != 3 or length < 1e-12:
        raise ValueError('a normal is three numbers, not all zero')
    return [v / length for v in values]


def plane(name, origin=None, normal=None, points=None, axis=None, value=0., base=None, offset=None, hide=True,
          doc=None):
    """A reference plane: through origin with normal, through three points, or normal to axis 'x'|'y'|'z' at value
    (mm). Built from three exact points of a 3D sketch (CreatePlaneThru3Points3), never guessed from names; the
    plane and its points sketch name_Points are hidden with hide=True. With base (Front, Top, Right, a plane name or
    object, or a planar face or ray hit) and offset (mm) it is a plane parallel to base at that distance along the
    base's normal (+X, +Y, +Z for the standard planes, a face's outward normal), linked to it (InsertRefPlane with a
    distance; the side is read back from the plane and flipped when SolidWorks chose the other, 6.46.0rc43)."""
    if base is not None or offset is not None:
        if base is None or offset is None or any(value is not None for value in (origin, normal, points, axis)):
            raise ValueError('an offset plane takes base= and offset= only')
        return _offset_plane(name, base, offset, hide, doc)
    if points is not None:
        p0, p1, p2 = [[float(v) for v in p] for p in points]
        a = [p1[i] - p0[i] for i in range(3)]
        b = [p2[i] - p0[i] for i in range(3)]
        normal = [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]
        origin = p0
    elif axis is not None:
        if axis not in AXES:
            raise ValueError("axis is 'x', 'y' or 'z'")
        normal = AXES[axis]
        origin = [float(value) * component for component in AXES[axis]]
    if origin is None or normal is None:
        raise ValueError('plane takes origin and normal, points (three), or axis and value')
    normal = _unit(normal)
    automation, doc, c = _compiler(doc)
    if _taken(doc, name):
        return {'ok': False, 'reason': 'NAME_TAKEN', 'feature': name, 'part_changed': False}
    count = _feature_count(doc)
    try:
        c.frame_plane(name, [float(v) for v in origin], normal)
    except ProgramError as exc:
        return {'ok': False, 'reason': exc.code, 'message': str(exc), 'part_changed': _feature_count(doc) != count}
    answer = {'ok': True, 'feature': name, 'support': [name + '_Points'], 'origin': [float(v) for v in origin],
              'normal': [round(v, 9) for v in normal], 'part_changed': True}
    if hide:
        answer['hidden'] = _hide_features(doc, [name, name + '_Points'])
    return answer


def curve(name, points, closed=False, hide=False, doc=None):
    """One 3D sketch with one spline through points mm (a line for two points): a curve for skin or a path. One
    spline per sketch on purpose: several splines in one 3D sketch crashed InsertNetBlend2."""
    from .shape_freeform import _spline_sketch
    automation, doc, c = _compiler(doc)
    if _taken(doc, name):
        return {'ok': False, 'reason': 'NAME_TAKEN', 'feature': name, 'part_changed': False}
    count = _feature_count(doc)
    try:
        _spline_sketch(c, name, [[float(v) for v in p] for p in points], bool(closed))
    except ProgramError as exc:
        return {'ok': False, 'reason': exc.code, 'message': str(exc), 'part_changed': _feature_count(doc) != count}
    answer = {'ok': True, 'feature': name, 'points': len(points), 'closed': bool(closed), 'part_changed': True}
    if hide:
        answer['hidden'] = _hide_features(doc, [name])
    return answer


def curves(items, closed=False, hide=False, doc=None):
    """Several curves {name: points, ...} in one call: {ok, made, failed: {name: answer}}."""
    made, failed = [], {}
    for name, points in dict(items).items():
        answer = curve(name, points, closed, hide, doc)
        if answer['ok']:
            made.append(name)
        else:
            failed[name] = answer
    return {'ok': not failed, 'made': made, 'failed': failed, 'part_changed': bool(made)}


def _segments(loop, start):
    """The compiler's loop items from a loop: points [[x, y, z], ...] (a closed polygon) or segments {'line': [a, b]},
    {'arc': [a, mid, b]}, {'circle': [center, radius]}, {'spline': [points], 'closed': bool}."""
    if loop and all(isinstance(item, (list, tuple)) for item in loop):
        points = [[float(v) for v in p] for p in loop]
        return [{'kind': 'line', 'points': [points[i], points[(i + 1) % len(points)]], 'segment': start + i}
                for i in range(len(points))]
    items = []
    for index, item in enumerate(loop):
        if 'line' in item:
            items.append({'kind': 'line', 'points': item['line']})
        elif 'arc' in item:
            items.append({'kind': 'arc', 'points': item['arc']})
        elif 'circle' in item:
            center, radius = item['circle']
            items.append({'kind': 'circle', 'center': center, 'radius': float(radius)})
        elif 'spline' in item:
            items.append({'kind': 'spline', 'points': item['spline'], 'closed': bool(item.get('closed'))})
        else:
            raise ValueError('a segment is {"line": [a, b]}, {"arc": [a, mid, b]}, {"circle": [center, r]} or '
                             '{"spline": [points]}')
        items[-1]['segment'] = start + index
    return items


def outline(name, on_plane, loops, doc=None):
    """A sketch on a plane (Front, Top, Right or a plane feature name) with closed loops in model mm; the answer
    names its regions (OUTLINE_NATIVE_REGIONS when a loop does not close natively). Points must lie in the plane
    (PROFILE_FRAME_MISMATCH)."""
    from .shape_freeform import build_outline
    automation, doc, c = _compiler(doc)
    if loops and loops[0] and isinstance(loops[0][0], (int, float)):
        raise ValueError('loops is a list of loops: [[p0, p1, p2, ...]] for one polygon')
    plane_spec = ({'standard': STANDARD[on_plane.lower()]} if isinstance(on_plane, str) and on_plane.lower() in
                  STANDARD else {'component': on_plane})
    converted, start = [], 0
    for loop in loops:
        items = _segments(loop, start)
        start += len(items)
        converted.append(items)
    spec = {'id': name, 'freeform': {'plane': plane_spec, 'loops': converted}}
    return _run(build_outline, c, spec, doc)


def hide(targets, doc=None):
    """Hide sketches and reference geometry (names), bodies (names or objects) or a group: 'sheets', 'sketches',
    'planes' or 'all_reference' (sketches and planes). {hidden, not_found}."""
    from .build_helpers import body, bodies
    automation, doc = _context(doc)
    names = targets if isinstance(targets, (list, tuple)) else [targets]
    hidden, missing = [], []
    for target in names:
        if target in ('sketches', 'planes', 'all_reference'):
            from .feature_index import tree_entries
            wanted = []
            for entry in tree_entries(automation, doc, include_sub=False):
                kind = entry.type or ''
                if (target in ('sketches', 'all_reference') and kind in SKETCH_TYPES) or \
                        (target in ('planes', 'all_reference') and kind == 'RefPlane'):
                    wanted.append(entry.name)
            hidden += _hide_features(doc, wanted)
        elif target == 'sheets':
            for item in bodies('sheet', True, doc):
                typed(item, 'IBody2').HideBody(True)
                hidden.append(str(com_get(item, 'Name')))
        elif not isinstance(target, str):
            typed(wrap(target), 'IBody2').HideBody(True)
            hidden.append(str(com_get(target, 'Name')))
        else:
            found = body(target, 'any', doc)
            if found is not None:
                typed(found, 'IBody2').HideBody(True)
                hidden.append(target)
            elif _hide_features(doc, [target]):
                hidden.append(target)
            else:
                missing.append(target)
    return {'hidden': hidden, 'not_found': missing}


# ---------------------------------------------------------------------------------------------
# F2 leftovers (6.46.0rc43): a plane offset from a plane or face, a sketch as a context with offsets
# ---------------------------------------------------------------------------------------------

PLANE_DISTANCE, PLANE_FLIP = 8, 256         # swRefPlaneReferenceConstraints_e: distance, its flip option
PLANE_TOLERANCE_MM = 1e-4
OFFSET_CAPS = {None: 0, 'arc': 1, 'line': 2}            # swSkOffsetCapEndType_e


def _plane_frame(feature):
    """(origin mm, unit normal) of a reference plane: IRefPlane.Transform holds the rows x, y, z and then the origin
    in metres (shape_freeform.refplane_normal). Probe f2b: Front, Top and Right have the normals +Z, +Y and +X; the
    origin is the foot of the perpendicular from the model origin (a plane through (0, 50, 0) with the normal
    (1, 1, 0) read (25, 25, 0))."""
    plane_item = typed(com_get(native(feature, 'IFeature'), 'GetSpecificFeature2'), 'IRefPlane')
    data = [float(v) for v in list(com_get(com_get(plane_item, 'Transform'), 'ArrayData'))]
    return [v * 1000. for v in data[9:12]], _unit(data[6:9])


def _base_of(base, doc, c):
    """(kind 'feature' | 'face', object, label) of a plane or planar face: Front, Top, Right (any language), a plane
    name or object, a face object or a ray hit with face."""
    from .build_helpers import feature
    if isinstance(base, str):
        if base.lower() in STANDARD:
            return 'feature', c.standard_plane(STANDARD[base.lower()]), STANDARD[base.lower()]
        item = feature(base, doc)
        if item is None or str(com_get(item, 'GetTypeName2', default='') or '') != 'RefPlane':
            raise ValueError(f'{base!r} names no reference plane')
        return 'feature', item, base
    if isinstance(base, dict):
        base = base.get('face')
        if base is None:
            raise ValueError('a ray hit used as a plane needs its face (ray_cast(..., faces=True))')
    item = cast(wrap(base), 'IFeature')
    if item is not None and str(com_get(item, 'GetTypeName2', default='') or '') == 'RefPlane':
        return 'feature', item, str(com_get(item, 'Name'))
    face = cast(wrap(base), 'IFace2')
    if face is None:
        raise ValueError('a base is a reference plane (name or object) or a planar face')
    surface = com_get(face, 'GetSurface', default=None)
    if surface is None or not bool(com_get(surface, 'IsPlane', default=False)):
        raise ValueError('the face is not planar')
    return 'face', face, 'face'


def _select_base(doc, kind, item, mark=0, append=False):
    if kind == 'feature':
        return bool(native(item, 'IFeature').Select2(append, mark))
    return bool(typed(item, 'IEntity').Select4(append, create_select_data(doc, mark)))


def _base_frame(kind, item):
    """(a point mm, unit normal) of the base: a plane's own frame (Front, Top, Right: +Z, +Y, +X), a face's outward
    normal at a point inside it."""
    if kind == 'feature':
        return _plane_frame(item)
    from .build_edges import _outward_normal
    box = [float(v) * 1000. for v in list(com_get(item, 'GetBox', default=None) or [])[:6]]
    return _outward_normal(item, [(box[i] + box[i + 3]) / 2. for i in range(3)])


def _offset_plane(name, base, offset, hide, doc):
    """plane(name, base=, offset=): InsertRefPlane(distance) from the base, the side checked on the new plane's
    frame; SolidWorks' other side is flipped (PLANE_FLIP), and a plane on neither is refused and deleted."""
    offset = float(offset)
    if offset == 0:
        raise ValueError('offset 0 is the base itself: sketch on the base')
    automation, doc, c = _compiler(doc)
    if _taken(doc, name):
        return {'ok': False, 'reason': 'NAME_TAKEN', 'feature': name, 'part_changed': False}
    kind, item, label = _base_of(base, doc, c)
    origin, normal = _base_frame(kind, item)
    if normal is None:
        raise ValueError('the base has no readable normal')
    count = _feature_count(doc)
    tried = []
    manager = native(doc.FeatureManager, 'IFeatureManager')
    # Probe f2b: without the flip SolidWorks puts the plane along the base's normal, with it against; a negative
    # distance gave a plane AT the base, so the distance goes in as its size and the side as the flip.
    order = (PLANE_DISTANCE, PLANE_DISTANCE | PLANE_FLIP)
    from .build_helpers import last_feature
    for flags in (order if offset > 0 else order[::-1]):
        doc.ClearSelection2(True)
        if not _select_base(doc, kind, item):
            doc.ClearSelection2(True)
            return {'ok': False, 'reason': 'SELECTION_FAILED', 'base': label, 'part_changed': False}
        made = manager.InsertRefPlane(flags, abs(offset) / 1000., 0, 0., 0, 0.)
        doc.ClearSelection2(True)
        # InsertRefPlane answers the IRefPlane object; the feature is the one added last.
        created = last_feature(doc) if made is not None else None
        if created is None or str(com_get(created, 'GetTypeName2', default='') or '') != 'RefPlane':
            tried.append({'flip': bool(flags & PLANE_FLIP), 'built': False})
            continue
        at, direction = _plane_frame(created)
        parallel = direction is not None and abs(sum(a * b for a, b in zip(direction, normal))) > 1. - 1e-9
        signed = sum((at[i] - origin[i]) * normal[i] for i in range(3))
        tried.append({'flip': bool(flags & PLANE_FLIP), 'offset_mm': round(signed, 6)})
        if parallel and abs(signed - offset) <= PLANE_TOLERANCE_MM:
            from .build_helpers import rename_feature
            renamed = rename_feature(created, name, doc)
            answer = {'ok': True, 'feature': renamed['name'], 'base': label, 'offset_mm': offset,
                      'origin': [round(v, 6) for v in at], 'normal': [round(v, 9) for v in direction],
                      'flipped': bool(flags & PLANE_FLIP), 'part_changed': True}
            if renamed.get('refused'):
                answer['rename'] = renamed
            if hide:
                answer['hidden'] = _hide_features(doc, [answer['feature']])
            return answer
        _delete(doc, created)
    return {'ok': False, 'reason': 'PLANE_OFFSET_WRONG', 'base': label, 'tried': tried,
            'part_changed': _feature_count(doc) != count,
            'hint': 'SolidWorks put the plane at none of the two sides: give the base another way (a plane)'}


class SketchContext:
    """with sketch(on, name) as s: a sketch on a plane or planar face drawn in model mm (6.46.0rc43). Inside: AddToDB
    on and automatic relations off (no snapping); every point must lie in the sketch plane (PROFILE_FRAME_MISMATCH).
    s.line(a, b), s.polyline(points, closed=False), s.arc3(start, middle, end) (through a point on the arc),
    s.circle(center, r), s.ellipse(center, major_end, minor_end), s.spline(points, closed=False),
    s.centerline(a, b), s.point(p), s.offset(distance, segments=None, both=False, cap='arc'): each returns what it
    made (segments). Leaving the block closes the sketch under name and sets s.result {ok, feature, regions,
    contours [{closed, segments}], open_ends [model mm], entities, plane}; an exception inside deletes the sketch
    again and goes on. hide=True hides it."""

    def __init__(self, on, name, hide=False, doc=None):
        if not isinstance(name, str) or not name.strip():
            raise ValueError('name is the name of the new sketch')
        self.on, self.name, self.hide, self._doc = on, name, bool(hide), doc
        self.result, self.feature, self._open, self._made = None, None, False, []

    def __enter__(self):
        self.automation, self.doc, self.c = _compiler(self._doc)
        if _taken(self.doc, self.name):
            raise ValueError(f'NAME_TAKEN: a feature named {self.name!r} exists')
        kind, item, self.label = _base_of(self.on, self.doc, self.c)
        self.doc.ClearSelection2(True)
        if not _select_base(self.doc, kind, item):
            self.doc.ClearSelection2(True)
            raise RuntimeError(f'the plane {self.label!r} could not be selected')
        self.sm = self.doc.SketchManager
        self.sm.InsertSketch(True)
        if com_get(self.sm, 'ActiveSketch', default=None) is None:
            raise RuntimeError(f'SolidWorks opened no sketch on {self.label!r}')
        from .shape_freeform import _entities_off
        self._restore = _entities_off(self.c)
        self._open = True
        return self

    # Drawing -------------------------------------------------------------------------------------

    def _check(self):
        if not self._open:
            raise RuntimeError('the sketch is closed: draw inside the with block')

    def _keep(self, entity, what):
        if entity is None:
            raise RuntimeError(f'SolidWorks refused the {what}')
        self._made.append(entity)
        return entity

    def _local(self, point):
        return self.c.local([float(v) for v in point])

    def line(self, a, b):
        self._check()
        return self._keep(self.sm.CreateLine(*self._local(a), *self._local(b)), 'line')

    def polyline(self, points, closed=False):
        self._check()
        points = [list(p) for p in points]
        if len(points) < 2:
            raise ValueError('a polyline needs two points or more')
        pairs = list(zip(points, points[1:])) + ([(points[-1], points[0])] if closed else [])
        return [self.line(a, b) for a, b in pairs]

    def arc3(self, start, middle, end):
        self._check()
        return self._keep(self.sm.Create3PointArc(*self._local(start), *self._local(end), *self._local(middle)),
                          'arc')

    def circle(self, center, radius):
        self._check()
        if not float(radius) > 0:
            raise ValueError('a circle needs a radius above 0')
        return self._keep(self.sm.CreateCircleByRadius(*self._local(center), float(radius) / 1000.), 'circle')

    def ellipse(self, center, major_end, minor_end):
        self._check()
        return self._keep(self.sm.CreateEllipse(*self._local(center), *self._local(major_end),
                                                *self._local(minor_end)), 'ellipse')

    def spline(self, points, closed=False):
        self._check()
        points = [list(p) for p in points] + ([list(points[0])] if closed else [])
        if len(points) < 3:
            raise ValueError('a spline needs three points or more')
        return self._keep(self.automation._create_spline(self.sm, [self._local(p) for p in points]), 'spline')

    def centerline(self, a, b):
        self._check()
        return self._keep(self.sm.CreateCenterLine(*self._local(a), *self._local(b)), 'centerline')

    def point(self, p):
        self._check()
        return self._keep(self.sm.CreatePoint(*self._local(p)), 'point')

    def _segments(self):
        sketch = typed(com_get(self.sm, 'ActiveSketch'), 'ISketch')
        return [typed(item, 'ISketchSegment') for item in list(sketch.GetSketchSegments() or [])]

    def offset(self, distance, segments=None, both=False, cap='arc'):
        """Offset segments of this sketch (default: every segment drawn so far that is not construction geometry)
        by distance mm (ISketchManager.SketchOffset2, the chain of each): outward from a closed contour with
        distance > 0, inward with distance < 0; an open chain goes to the side SolidWorks picks (the inside of an
        L), both=True to each side; cap 'arc', 'line' or None closes the ends of an open chain offset to both sides.
        Returns the new segments."""
        self._check()
        if cap not in OFFSET_CAPS:
            raise ValueError("cap is 'arc', 'line' or None")
        if not float(distance):
            raise ValueError('offset distance is not 0')
        chosen = [typed(item, 'ISketchSegment') for item in (segments if segments is not None else self._segments())]
        chosen = [item for item in chosen if not bool(com_get(item, 'ConstructionGeometry', default=False))]
        if not chosen:
            raise ValueError('offset: no segments to offset')
        before = len(self._segments())
        self.doc.ClearSelection2(True)
        for index, item in enumerate(chosen):
            if not item.Select4(index > 0, create_select_data(self.doc, 0)):
                self.doc.ClearSelection2(True)
                raise RuntimeError('a segment to offset could not be selected')
        done = bool(self.sm.SketchOffset2(OFFSET_SIGN * float(distance) / 1000., bool(both), True,
                                          OFFSET_CAPS[cap], 0, False))
        self.doc.ClearSelection2(True)
        made = self._segments()[before:]
        if not done or not made:
            raise RuntimeError('SolidWorks made no offset: an inward offset larger than the contour allows?')
        self._made.extend(made)
        return made

    # Closing -------------------------------------------------------------------------------------

    def _ends(self, segments):
        """Open ends (sketch m) of the drawn chains: segment end points that only one segment uses."""
        counts = {}
        for segment in segments:
            if bool(com_get(segment, 'ConstructionGeometry', default=False)):
                continue
            for point in _segment_ends(segment):
                key = tuple(round(v, 9) for v in point)
                counts[key] = counts.get(key, 0) + 1
        return [list(key) for key, number in counts.items() if number == 1]

    def __exit__(self, exc_type, exc, tb):
        if not self._open:
            return False
        self._open = False
        facts = {}
        try:
            self._restore()
            sketch = typed(com_get(self.sm, 'ActiveSketch'), 'ISketch')
            segments = self._segments()
            facts['regions'] = int(sketch.GetSketchRegionCount())
            facts['contours'] = [{'closed': bool(item.IsClosed()), 'segments': int(item.GetSketchSegmentsCount())}
                                 for item in [typed(each, 'ISketchContour') for each in
                                              list(sketch.GetSketchContours() or [])]]
            facts['open_ends'] = [[round(v * 1000., 4) for v in
                                   self.automation._sketch_to_model_point(self.doc, end)]
                                  for end in self._ends(segments)]
            facts['entities'] = len(segments)
        finally:
            self.feature = self.c.finish_sketch(self.name)
        if exc_type is not None:
            # A block that raised leaves no half-drawn sketch behind: the name can be used again.
            _delete(self.doc, self.feature)
            self.feature = None
            return False
        self.result = {'ok': True, 'feature': str(com_get(self.feature, 'Name')), **facts, 'plane': self.label,
                       'part_changed': True}
        if self.hide:
            self.result['hidden'] = _hide_features(self.doc, [self.result['feature']])
        return False


# Probe f2a: SketchOffset2 grows a closed contour with a positive offset (a square 10 -> 14 mm, a circle R5 -> R7);
# an open chain goes to the side SolidWorks picks (the inside of an L).
OFFSET_SIGN = 1.


def _segment_ends(segment):
    """The end points (sketch m) of a segment: lines, arcs and ellipses their start and end (a full circle or
    ellipse has them at one place, counted twice), splines their first and last points."""
    kind = int(com_get(segment, 'GetType', default=-1))
    interfaces = {0: 'ISketchLine', 1: 'ISketchArc', 2: 'ISketchEllipse'}
    if kind in interfaces:
        item = typed(segment, interfaces[kind])
        points = [item.GetStartPoint2(), item.GetEndPoint2()]
    elif kind == 3:
        found = list(typed(segment, 'ISketchSpline').GetPoints2() or [])
        points = [found[0], found[-1]] if found else []
    else:
        return []
    ends = []
    for point in points:
        item = typed(point, 'ISketchPoint')
        ends.append([float(item.X), float(item.Y), float(item.Z)])
    return ends


def sketch(on, name, hide=False, doc=None):
    """A sketch drawn in model mm as a context: with sketch('Top' | plane | face, name) as s: s.line(...), ...;
    s.result after the block (see SketchContext)."""
    return SketchContext(on, name, hide=hide, doc=doc)


# ---------------------------------------------------------------------------------------------
# F3: surfaces and faces
# ---------------------------------------------------------------------------------------------

def skin(name, curves, dir2=(), doc=None):
    """A boundary surface through curves side by side (dir1) and crossing curves (dir2), all curve or sketch names
    (InsertNetBlend2): a sheet body named name."""
    from .shape_sheets import build_through_curves
    automation, doc, c = _compiler(doc)
    spec = {'id': name, 'kind': 'boundary_surface', 'freeform': {'dir1': list(curves), 'dir2': list(dir2)}}
    return _run(build_through_curves, c, spec, doc)


def loft_surface(name, profiles, guides=(), doc=None):
    """A surface loft through profile curves pulled onto guide curves (InsertLoftRefSurface2)."""
    from .shape_sheets import build_through_curves
    automation, doc, c = _compiler(doc)
    spec = {'id': name, 'kind': 'loft_surface', 'freeform': {'profiles': list(profiles), 'guides': list(guides)}}
    return _run(build_through_curves, c, spec, doc)


def planar_surface(name, outline=None, sheet=None, at=None, doc=None):
    """A flat surface inside a closed sketch (outline, a sketch name), or a cap on the open edge loop of the sheet
    body sheet nearest to the point at (mm)."""
    from .shape_sheets import build_planar
    automation, doc, c = _compiler(doc)
    if (outline is None) == (sheet is None):
        raise ValueError('planar_surface takes outline (a sketch) or sheet with at')
    if sheet is not None:
        if at is None:
            raise ValueError('a cap on a sheet needs at=(x, y, z)')
        _register(c, [sheet], 'sheets')
        plan = {'sheet': sheet, 'at': [float(v) for v in at]}
    else:
        c.components.setdefault(outline, {'feature': outline, 'bodies': [], 'sheets': []})
        plan = {'outline': outline}
    return _run(build_planar, c, {'id': name, 'freeform': plan}, doc)


def offset_surface(name, sheet, distance, toward=None, doc=None):
    """A copy of the sheet body moved distance mm along its normals to the side of the point toward (needed above
    0); the side is checked by a ray and the other side tried when it is wrong."""
    from .shape_sheets import build_offset
    automation, doc, c = _compiler(doc)
    if float(distance) > 0 and toward is None:
        raise ValueError('offset_surface above 0 needs toward=(x, y, z)')
    _register(c, [sheet], 'sheets')
    plan = {'source': sheet, 'distance': float(distance),
            'toward': [float(v) for v in toward] if toward is not None else None}
    return _run(build_offset, c, {'id': name, 'freeform': plan}, doc)


def knit(name, sheets, solid=True, tolerance_mm=0.05, doc=None):
    """Knit sheet bodies into one sheet, or a solid with solid=True when they close up (KNIT_NOT_CLOSED names the
    open edges)."""
    from .shape_sheets import build_knit
    automation, doc, c = _compiler(doc)
    _register(c, list(sheets), 'sheets')
    plan = {'sheets': list(sheets), 'solid': bool(solid), 'tolerance_mm': float(tolerance_mm)}
    return _run(build_knit, c, {'id': name, 'freeform': plan}, doc)


def thicken(name, sheet, thickness, toward=None, both=False, doc=None):
    """A solid from one sheet body: thickness mm to the side of the point toward, or to each side with both=True."""
    from .shape_sheets import build_thicken
    automation, doc, c = _compiler(doc)
    if not both and toward is None:
        raise ValueError('thicken needs toward=(x, y, z) or both=True')
    _register(c, [sheet], 'sheets')
    plan = {'sheet': sheet, 'thickness': float(thickness), 'both': bool(both),
            'toward': [float(v) for v in toward] if toward is not None else None}
    return _run(build_thicken, c, {'id': name, 'freeform': plan}, doc)


def cut_with_surface(name, target, sheet, keep, doc=None):
    """Cut the solid body target with the sheet body sheet and keep the side with the point keep (mm)."""
    from .shape_sheets import build_cut
    automation, doc, c = _compiler(doc)
    _register(c, [sheet], 'sheets')
    _register(c, [target], 'bodies')
    plan = {'target': target, 'sheet': sheet, 'keep': [float(v) for v in keep]}
    return _run(build_cut, c, {'id': name, 'freeform': plan}, doc)


DELETE_FACE = {'delete': 0, 'patch': 1, 'fill': 2, 'fill_tangent': 3}     # swFaceDeleteOption_e


def delete_face(faces, mode='patch', doc=None):
    """Delete faces (IFace2 objects) with IModelDocExtension.InsertDeleteFace (verified on SW2026): mode 'delete',
    'patch' (repairs faces with kernel faults), 'fill' or 'fill_tangent'. {ok, feature, bodies: {name: {before,
    after}}} with the volume_mm3 of a solid or the area_mm2 of a sheet and the kernel faults; a solid left open by
    the deletion is a sheet afterwards (became_sheet: its mass properties are no volume, 6.45.0rc12)."""
    if mode not in DELETE_FACE:
        raise ValueError("mode is 'delete', 'patch', 'fill' or 'fill_tangent'")
    from .build_helpers import last_feature
    automation, doc = _context(doc)
    items = [wrap(face) for face in (faces if isinstance(faces, (list, tuple)) else [faces])]
    if not items:
        raise ValueError('delete_face needs at least one face')
    owners = {}
    for face in items:
        body = typed(com_get(typed(face, 'IFace2'), 'GetBody'), 'IBody2')
        owners[str(com_get(body, 'Name'))] = body
    before = {label: _state_or_empty(body, doc) for label, body in owners.items()}
    count = _feature_count(doc)
    from .build_helpers import body_names_now, keep_body_names
    names_before = body_names_now(doc)
    doc.ClearSelection2(True)
    for index, face in enumerate(items):
        if not typed(face, 'IEntity').Select4(index > 0, create_select_data(doc, 0)):
            doc.ClearSelection2(True)
            return {'ok': False, 'reason': 'SELECTION_FAILED', 'part_changed': False}
    typed(typed(doc, 'IModelDoc2').Extension, 'IModelDocExtension').InsertDeleteFace(DELETE_FACE[mode])
    doc.ClearSelection2(True)
    if _feature_count(doc) <= count:
        return {'ok': False, 'reason': 'NO_FEATURE', 'mode': mode, 'part_changed': False,
                'hint': 'SolidWorks made no Delete Face feature: patch needs faces whose neighbours can be extended'}
    created = last_feature(doc)
    # The body is called after the Delete Face feature unless it has a name of its own: it keeps its name.
    kept = keep_body_names(names_before, doc)
    from .build_helpers import bodies
    after = {str(com_get(body, 'Name')): body for body in bodies('any', None, doc)}
    report = {}
    for label, facts in before.items():
        body = after.get(label)
        report[label] = {'before': facts, 'after': _state_or_empty(body, doc) if body is not None else 'gone'}
    worse = any(isinstance(item['after'], dict) and item['after'].get('faults', 0) > item['before'].get('faults', 0)
                for item in report.values())
    # A solid that lost a face without a patch is open: SolidWorks makes it a sheet body.
    opened = sorted(label for label, item in report.items() if 'volume_mm3' in item['before'] and
                    isinstance(item['after'], dict) and 'area_mm2' in item['after'])
    return {'ok': not worse, 'feature': str(com_get(created, 'Name')) if created is not None else None, 'mode': mode,
            'bodies': report, 'part_changed': True, **({'name_kept': kept} if kept else {}),
            **({'became_sheet': opened} if opened else {}), **({'reason': 'NEW_KERNEL_FAULTS'} if worse else {})}


# ---------------------------------------------------------------------------------------------
# F3 leftovers (6.46.0rc46): split lines and a skin over the real surface of a body by a grid of rays
# ---------------------------------------------------------------------------------------------

SKIN_MAX_RAYS = 2500        # a grid of rays for skin_from_rays (50 x 50)


def _sketch_frame(sketch_item):
    """(origin mm, unit normal) of a 2D sketch: its sketch-to-model transform (ISketch.ModelToSketchTransform
    inverted): the sketch origin and the model direction of its z axis."""
    from .script_helpers import as_sketch, sketch_to_model
    sketch_obj = as_sketch(sketch_item)
    origin = sketch_to_model(sketch_obj, [0., 0., 0.])
    tip = sketch_to_model(sketch_obj, [0., 0., 1.])
    return origin, _unit([b - a for a, b in zip(origin, tip)])


def _sketch_samples(sketch_item):
    """Points (model mm) of the segments of a 2D sketch: their ends, centres and spline points (sketch_points_mm of
    each segment) and the middle of the first two of each (the middle of a line)."""
    from .script_helpers import as_sketch, sketch_points_mm
    samples = []
    for segment in list(as_sketch(sketch_item).GetSketchSegments() or []):
        points = sketch_points_mm(segment)
        samples.extend([list(p) for p in points])
        if len(points) >= 2:
            samples.append([(a + b) / 2. for a, b in zip(points[0], points[1])])
    return samples or [list(p) for p in sketch_points_mm(sketch_item)]


def split_line(name, sketch, faces=None, body=None, direction=None, doc=None):
    """Split faces by a 2D sketch projected onto them (IModelDoc2.InsertSplitLineProject(False, False): the sketch
    selected with mark 4, the faces with mark 1, as the compiler's split_region does; 6.46.0rc46). faces are face
    objects or ray hits; or give body (a name or object) and the faces are those rays from points of the sketch meet
    along direction (default the sketch normal, both ways). The projection runs through the faces both ways: a window
    sketched beside a cylinder splits its near and its far side (probe f3c; InsertSplitLineProject(True, False) did
    the same, (True, True) made no feature). The bodies keep their names. {ok, feature, faces_split, bodies {name:
    {faces_before, faces_after}}, new_faces}; a split that adds no face is deleted again (NOTHING_SPLIT);
    SPLIT_OUTSIDE_FACES when SolidWorks makes none."""
    from .build_helpers import body_names_now, feature
    from .script_helpers import ray_cast
    if (faces is None) == (body is None):
        raise ValueError('split_line takes faces= (objects or ray hits) or body= (the faces the sketch meets)')
    automation, doc = _context(doc)
    refusal = _free(doc, name)
    if refusal:
        return refusal
    sketch_item = feature(sketch, doc) if isinstance(sketch, str) else wrap(sketch)
    if sketch_item is None or str(com_get(sketch_item, 'GetTypeName2', default='') or '') not in SKETCH_TYPES:
        raise ValueError(f'{sketch!r} is no sketch')
    if faces is None:
        target = body if not isinstance(body, str) else None
        if target is None:
            from .build_helpers import body as find_body
            target = find_body(body, 'any', doc)
            if target is None:
                raise ValueError(f'No body named {body!r}')
        _, normal = _sketch_frame(sketch_item)
        ways = [_unit(direction)] if direction is not None else [normal, [-v for v in normal]]
        samples = _sketch_samples(sketch_item)
        found, seen = [], set()
        for way in ways:
            for hit in ray_cast(samples, way, bodies=[target], faces=True, kind='any', doc=doc):
                if hit is not None and hit.get('face') is not None and hit.get('face_id') not in seen:
                    seen.add(hit.get('face_id'))
                    found.append(hit['face'])
        if not found:
            return {'ok': False, 'reason': 'SPLIT_OUTSIDE_FACES', 'part_changed': False,
                    'hint': 'rays from the sketch along its normal meet no face of the body'}
        items = [wrap(face) for face in found]
    else:
        items = _objects(faces, 'faces')
    owners = _owners(items)
    before = {label: int(com_get(native(item, 'IBody2'), 'GetFaceCount', default=0) or 0)
              for label, item in owners.items()}
    names_before = body_names_now(doc)
    count = _feature_count(doc)
    try:
        doc.ClearSelection2(True)
        if not native(sketch_item, 'IFeature').Select2(False, 4) or not _select(doc, items, 1, append=True):
            doc.ClearSelection2(True)
            return _refused(doc, 'SELECTION_FAILED', count)
        typed(doc, 'IModelDoc2').InsertSplitLineProject(False, False)
    except Exception as exc:
        return _native_error(doc, exc, count)
    finally:
        doc.ClearSelection2(True)
    if _feature_count(doc) <= count:
        return _refused(doc, 'SPLIT_OUTSIDE_FACES', count, hint='SolidWorks made no split line: the sketch must '
                        'project onto the faces given')
    from .build_helpers import last_feature
    created = last_feature(doc)
    answer = {'faces_split': len(items), **_made(doc, created, name, names_before)}
    if not answer['ok']:
        return answer
    results = _results(doc, owners, names_before)
    report = {label: {'faces_before': before.get(label),
                      'faces_after': int(com_get(native(item, 'IBody2'), 'GetFaceCount', default=0) or 0)}
              for label, item in results.items() if item is not None}
    answer['bodies'] = report
    answer['new_faces'] = sum(item['faces_after'] - (item['faces_before'] or 0) for item in report.values())
    if answer['new_faces'] <= 0:
        return _undo(doc, created, answer, 'NOTHING_SPLIT', hint='the split line made no new face')
    return answer


def _frame_axes(frame):
    """(origin, u, v, direction) unit vectors of a ray frame {origin, u, v, direction=u x v} (mm)."""
    if not isinstance(frame, dict) or not {'origin', 'u', 'v'} <= set(frame) or set(frame) - {'origin', 'u', 'v',
                                                                                              'direction'}:
        raise ValueError("frame is {'origin': [x, y, z], 'u': [..], 'v': [..], 'direction': [..] (default u x v)}")
    u, v = _unit(frame['u']), _unit(frame['v'])
    if abs(sum(a * b for a, b in zip(u, v))) > 1e-6:
        raise ValueError('frame u and v must be perpendicular')
    direction = _unit(frame['direction']) if frame.get('direction') is not None else _unit(
        [u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]])
    return [float(x) for x in frame['origin']], u, v, direction


def skin_from_rays(name, body, frame, box, step, offset=0., doc=None):
    """A sheet over the real surface of a body (the car body inlay recipe): rays from a grid in the frame's u-v plane
    (box [u0, u1, v0, v1] mm, step mm or [step_u, step_v]) along its direction hit the body; the hit points, moved
    offset mm along the outward normal there, make one 3D curve per row (curves name_R00, name_R01, ..., hidden)
    and a boundary surface through them (skin). Every ray must hit (SKIN_RAYS_MISSED names the grid points that do
    not); at most 2500 rays. The answer measures the fit: grid_max_mm (the hit points against the sheet) and
    between_max_mm (rays through the middles of the grid cells: the sheet against the body there, less offset).
    {ok, feature, sheets, rows, columns, fit, part_changed}."""
    from .build_helpers import body as find_body
    from .script_helpers import ray_cast
    automation, doc = _context(doc)
    refusal = _free(doc, name)
    if refusal:
        return refusal
    origin, u, v, direction = _frame_axes(frame)
    if not isinstance(box, (list, tuple)) or len(box) != 4 or not box[1] > box[0] or not box[3] > box[2]:
        raise ValueError('box is [u0, u1, v0, v1] mm with u1 > u0 and v1 > v0')
    steps = [float(step), float(step)] if not isinstance(step, (list, tuple)) else [float(s) for s in step]
    if len(steps) != 2 or min(steps) <= 0:
        raise ValueError('step is a distance above 0 mm or [step_u, step_v]')
    us = [box[0] + i * steps[0] for i in range(int(math.floor((box[1] - box[0]) / steps[0] + 1e-9)) + 1)]
    vs = [box[2] + j * steps[1] for j in range(int(math.floor((box[3] - box[2]) / steps[1] + 1e-9)) + 1)]
    if us[-1] < box[1] - 1e-9:
        us.append(float(box[1]))
    if vs[-1] < box[3] - 1e-9:
        vs.append(float(box[3]))
    if len(us) < 3 or len(vs) < 2:
        raise ValueError('the grid needs three points along u and two rows along v: a smaller step')
    if len(us) * len(vs) > SKIN_MAX_RAYS:
        raise ValueError(f'{len(us) * len(vs)} rays: at most {SKIN_MAX_RAYS} (a larger step or a smaller box)')
    target = find_body(body, 'any', doc) if isinstance(body, str) else wrap(body)
    if target is None:
        raise ValueError(f'No body named {body!r}')

    def start(a, b):
        return [origin[i] + a * u[i] + b * v[i] for i in range(3)]
    grid = [[start(a, b) for a in us] for b in vs]
    hits = ray_cast([point for row in grid for point in row], direction, bodies=[target], kind='any', doc=doc)
    missed = [[round(a, 4), round(b, 4)] for index, hit in enumerate(hits) if hit is None
              for b, a in [(vs[index // len(us)], us[index % len(us)])]]
    if missed:
        return {'ok': False, 'reason': 'SKIN_RAYS_MISSED', 'missed_uv': missed[:24], 'missed': len(missed),
                'part_changed': False, 'hint': 'every ray must hit the body: shrink the box or move the frame'}
    rows = []
    for j in range(len(vs)):
        row = []
        for i in range(len(us)):
            hit = hits[j * len(us) + i]
            normal = hit.get('normal') or [0., 0., 0.]
            row.append([hit['point'][k] + float(offset) * normal[k] for k in range(3)])
        rows.append(row)
    names = [f'{name}_R{j:02d}' for j in range(len(rows))]
    taken = [label for label in names if _taken(doc, label)]
    if taken:
        return {'ok': False, 'reason': 'NAME_TAKEN', 'feature': taken[0], 'part_changed': False}
    count = _feature_count(doc)
    made = curves(dict(zip(names, rows)), hide=True, doc=doc)
    if not made['ok']:
        return {'ok': False, 'reason': 'CURVE_FAILED', 'failed': sorted(made['failed']), 'curves': made['made'],
                'part_changed': _feature_count(doc) != count}
    answer = skin(name, names, doc=doc)
    answer.update(rows=len(vs), columns=len(us), curves=names)
    if not answer.get('ok'):
        answer['part_changed'] = _feature_count(doc) != count
        return answer
    answer['fit'] = _skin_fit(doc, answer, rows, us, vs, start, direction, target, float(offset))
    return answer


def _skin_fit(doc, answer, rows, us, vs, start, direction, target, offset):
    """How the skin follows the grid and the body: the largest distance of the hit points from the sheet, and along
    rays through the middles of the grid cells the largest difference between the sheet and the body (less offset)."""
    from .build_helpers import body as find_body
    from .script_helpers import ray_cast
    sheet = find_body(answer['sheets'][0], 'any', doc) if answer.get('sheets') else None
    if sheet is None:
        return None
    faces = [typed(face, 'IFace2') for face in list(com_get(native(sheet, 'IBody2'), 'GetFaces', default=None) or [])]

    def gap(point):
        best = None
        for face in faces:
            on = list(face.GetClosestPointOn(*[c / 1000. for c in point]) or [])[:3]
            if len(on) == 3:
                distance = math.dist([c * 1000. for c in on], point)
                best = distance if best is None else min(best, distance)
        return best
    grid_gaps = [gap(point) for row in rows for point in row]
    middles = [start((us[i] + us[i + 1]) / 2., (vs[j] + vs[j + 1]) / 2.) for j in range(len(vs) - 1)
               for i in range(len(us) - 1)]
    on_body = ray_cast(middles, direction, bodies=[target], kind='any', doc=doc)
    on_sheet = ray_cast(middles, direction, bodies=[sheet], kind='any', doc=doc)
    between = [abs(abs(a['distance'] - b['distance']) - abs(offset)) for a, b in zip(on_body, on_sheet)
               if a is not None and b is not None]
    return {'grid_max_mm': round(max([g for g in grid_gaps if g is not None], default=0.), 6),
            'between_max_mm': round(max(between, default=0.), 6), 'cells': len(middles),
            'cells_measured': len(between)}


# ---------------------------------------------------------------------------------------------
# F3b: trim, extend and fill sheets, replace and move faces. Probed on SW2026 SP2.1 (12.12.2026) before writing:
# - trim: the tool selected with mark 1 (a sheet body, a plane or a sketch; mark 0 worked too), PreTrimSurface,
#   then the piece picked with SelectByID2("", "SURFACEBODY", point): it answers False and still records the piece
#   (a face selected by a ray made no feature); PostTrimSurface makes TrimRefSurface. A second tool was ignored, a
#   second pick (also a mutual trim with two picks) made no feature, a hidden sheet could not be picked.
# - extend: edges (or a whole face) with mark 0 or 1, IModelDoc2.InsertExtendSurface (void): ExtendRefSurface.
# - fill: no selection, the edges and contact types go in as arrays (faces and constraint curves None):
#   FillRefSurface; tangent changes the patch (a dome window: contact 146.41 mm2, tangent 147.44, cut out 147.75).
# - replace: the faces with mark 1 and the sheet with mark 2 (marks 0 made no feature, marks 2 and 1 made SolidWorks
#   throw); IModelDoc2.InsertFeatureReplaceFace (void): ReplaceFace.
# - move: the faces with mark 1 (mark 0 made no feature); InsertMoveFace3: MoveFace. Translate and rotate take the
#   triad arrays [dx, dy, dz] m and [x, y, z m, ax, ay, az rad]; a rotation about an edge (mark 2) made no feature.
# Probed again in the finishing pass (13.12.2026, %TEMP%\sw-mcp-finish\probes s1-s8):
# - extend up to a surface (swSurfaceExtendEndCondUpToSurface = 2: a plane with mark 0 or 1) and up to a point
#   (swSurfaceExtendEndCondUpToPoint = 1: a sketch point with mark 0 or 1), the edges with mark 0 as before: a
#   40 mm square reached x = 35 at a plane (2200 mm2) and x = 28 at a point (1920 mm2), distance 0;
# - a face turns about an edge or a reference axis selected with mark 4 (InsertMoveFace3(2, False, angle, ...)); marks
#   0, 2 and 16 made no feature;
# - a mutual trim (PreTrimSurface(True, ...) with both sheets selected with mark 1 or 0, every flag combination, pieces
#   picked as SURFACEBODY or FACE) made no feature, and the parts where it was tried refused later extensions too:
#   several tools are trimmed one after the other instead.
# ---------------------------------------------------------------------------------------------

EXTEND_BY_DISTANCE, EXTEND_TO_POINT, EXTEND_TO_SURFACE = 0, 1, 2   # swSurfaceExtendEndCond_e
CONTACT, TANGENT, CURVATURE = 0, 1, 2                   # swContactType_e
ROTATE_AXIS_MARK = 4                                    # the edge or axis a face turns about (probe s1)
G2_JUMP_PER_MM = 2e-3       # a curvature-continuous fill differs from its neighbour by less mean curvature than this
FILL_TRY_SOLID, FILL_MERGE = 2, 4                       # swFeatureFillSurfaceOptions_e
MOVE_OFFSET, MOVE_TRANSLATE, MOVE_ROTATE = 0, 1, 2      # swMoveFaceType_e
BLIND = 0                                               # swEndConditions_e: swEndCondBlind
SHEET_BODY = 1                                          # swBodyType_e
TOOL_FEATURES = SKETCH_TYPES | {'RefPlane'}
ON_SHEET_MM = 1e-3          # a picked point counts as on the kept piece within this distance
PAST_SHEET_MM = 0.5         # a replaced body may reach this far past its old box and the sheet


def _free(doc, name):
    """None when name can be the new feature's name, else the NAME_TAKEN refusal."""
    if not isinstance(name, str) or not name.strip():
        raise ValueError('name is the name of the new feature')
    if _taken(doc, name):
        return {'ok': False, 'reason': 'NAME_TAKEN', 'feature': name, 'part_changed': False}
    return None


def _objects(items, what):
    """Face or edge objects from objects or edges() items ({'edge': ...}); names are refused."""
    found = []
    for item in items if isinstance(items, (list, tuple)) else [items]:
        if isinstance(item, dict):
            item = item.get('edge', item.get('face'))
        if item is None or isinstance(item, str):
            raise ValueError(f'{what} are objects (faces, edges or edges() items), not names')
        found.append(wrap(item))
    if not found:
        raise ValueError(f'{what}: give at least one')
    return found


def _owners(items):
    """{name: body} of the bodies the faces or edges lie on (IFace2.GetBody, IEdge.GetBody)."""
    found = {}
    for item in items:
        owner = com_get(item, 'GetBody', default=None)
        if owner is not None:
            found.setdefault(str(com_get(owner, 'Name')), owner)
    return found


def _is_sheet(item):
    return int(com_get(native(item, 'IBody2'), 'GetType', default=-1)) == SHEET_BODY


def _sheet(target, doc):
    """A sheet body from its name or the object; a solid or a missing name raises."""
    from .build_helpers import body
    item = body(target, 'any', doc) if isinstance(target, str) else wrap(target)
    if item is None:
        raise ValueError(f'No sheet body named {target!r}')
    if not _is_sheet(item):
        raise ValueError(f'{com_get(item, "Name")!r} is not a sheet body')
    return item


def _state(item, doc):
    """{area_mm2 | volume_mm3, faults} of a sheet or a solid body."""
    from .build_helpers import area, faults, volume
    state = ({'area_mm2': round(area(item, doc), 4)} if _is_sheet(item) else
             {'volume_mm3': round(volume(item, doc), 4)})
    try:
        state['faults'] = faults(item, doc)
    except Exception as exc:
        if is_rpc_disconnect(exc):
            raise
    return state


def _state_or_empty(item, doc):
    """_state, or {} when SolidWorks gives the body no measure (delete_face answered so before 6.45.0rc12)."""
    try:
        return _state(item, doc)
    except Exception as exc:
        if is_rpc_disconnect(exc):
            raise
        return {}


def _results(doc, labels, names_before):
    """{name: body} a feature left: the bodies of labels still there and the bodies that are new (a body that did not
    get its name back, or a piece of its own)."""
    from .build_helpers import body, body_names_now
    now = set(body_names_now(doc))
    names = [label for label in labels if label in now] + sorted(now - set(names_before))
    return {label: body(label, 'any', doc) for label in names}


def _measured(before, results, doc):
    return {'before': before, 'after': {label: _state(item, doc) for label, item in results.items()
                                        if item is not None}}


def _total(states, key):
    return sum(state.get(key, 0.) for state in states.values())


def _select(doc, items, mark, append=False):
    """Select faces or edges with a mark (IEntity.Select4); False, with the selection cleared, when one fails."""
    for index, item in enumerate(items):
        if not typed(item, 'IEntity').Select4(append or index > 0, create_select_data(doc, mark)):
            doc.ClearSelection2(True)
            return False
    return True


def _delete(doc, feature):
    from .build_edges import _delete as delete
    return delete(doc, feature)


def _refused(doc, reason, count, **facts):
    return {'ok': False, 'reason': reason, **facts, 'part_changed': _feature_count(doc) != count}


def _native_error(doc, exc, count):
    if is_rpc_disconnect(exc):
        raise exc
    return _refused(doc, 'NATIVE_ERROR', count, message=str(exc)[:300])


def _made(doc, created, name, names_before, keep_names=True):
    """A feature was made: refused (FEATURE_ERROR, deleted again) when it has an error, else renamed to name and the
    bodies called after it given their names back."""
    from .build_helpers import keep_body_names, rename_feature
    code, warning = error_code(created, doc)
    if code and not warning:
        deleted = _delete(doc, created)
        return {'ok': False, 'reason': 'FEATURE_ERROR', 'error_code': code, 'code_name': error_name(code),
                'deleted': deleted, 'part_changed': not deleted}
    renamed = rename_feature(created, name, doc)
    answer = {'ok': True, 'feature': renamed['name'], 'part_changed': True}
    if renamed.get('refused'):
        answer['rename'] = renamed
    if keep_names:
        # A body without a name of its own is called after the feature that changed it: it keeps its name.
        kept = keep_body_names(names_before, doc)
        if kept:
            answer['name_kept'] = kept
    return answer


def _undo(doc, created, answer, reason, **facts):
    """A result that fails its check is deleted again: the call changes the part fully or not at all."""
    deleted = _delete(doc, created)
    return {**answer, 'ok': False, 'reason': reason, **facts, 'deleted': deleted, 'part_changed': not deleted}


def _nearest(item, point):
    """(the point of the body's faces nearest to point, its distance), mm; (None, None) without faces."""
    from .com_helpers import closest_point
    best = (None, None)
    for face in list(com_get(native(item, 'IBody2'), 'GetFaces', default=None) or []):
        on = closest_point(face, point)
        if on is not None and (best[1] is None or math.dist(on, point) < best[1]):
            best = (on, math.dist(on, point))
    return best


def _tool(tool, doc):
    """('body' | 'feature', object) of a trim tool: a sheet body, or a plane or a sketch (names or objects)."""
    from .build_helpers import body, feature
    if isinstance(tool, str):
        item = body(tool, 'sheet', doc)
        if item is not None:
            return 'body', item
        item = feature(tool, doc)
    else:
        item = wrap(tool)
        if cast(item, 'IBody2') is not None:
            if not _is_sheet(item):
                raise ValueError('The trim tool is a sheet body, a plane or a sketch, not a solid body')
            return 'body', item
        item = cast(item, 'IFeature')
    if item is None or str(com_get(item, 'GetTypeName2', default='') or '') not in TOOL_FEATURES:
        raise ValueError(f'The trim tool {tool!r} is not a sheet body, a plane or a sketch')
    return 'feature', item


def trim_surface(name, sheet, tool, keep=None, remove=None, doc=None):
    """Trim the sheet body sheet with one tool, a sheet body, a plane or a sketch (names or objects), and keep the
    piece with the point keep (mm) or drop the piece with the point remove. The piece is picked at the point of the
    sheet nearest to it, so keep it inside the piece, away from the tool. One piece per call; a list of tools
    (6.46.0rc26) trims with them one after the other, keeping the piece with keep each time (on SW2026 a second tool
    in one trim was ignored, a second piece and a mutual trim made no feature): features <name>, <name>_2, ...; one
    that fails deletes those made before. A hidden sheet is shown for the trim and hidden again. The sheet keeps its
    name; a result without the kept point (or with the removed one) is deleted again."""
    from .build_helpers import body_names_now
    if (keep is None) == (remove is None):
        raise ValueError('trim_surface takes keep=(x, y, z) or remove=(x, y, z): a point of the piece')
    if isinstance(tool, (list, tuple)):
        return _trim_in_turn(name, sheet, list(tool), keep, remove, doc)
    automation, doc = _context(doc)
    refusal = _free(doc, name)
    if refusal:
        return refusal
    target = _sheet(sheet, doc)
    kind, tool_item = _tool(tool, doc)
    label = str(com_get(target, 'Name'))
    given = [float(v) for v in (keep if keep is not None else remove)]
    pick, gap = _nearest(target, given)
    if pick is None:
        raise ValueError(f'The sheet {label!r} has no face to pick a piece on')
    facts = {'sheets': [label], 'bodies': [], 'picked_mm': [round(v, 4) for v in pick], 'gap_mm': round(gap, 4)}
    before = {label: _state(target, doc)}
    hidden = not bool(com_get(target, 'Visible', default=True))
    names_before = body_names_now(doc)
    count = _feature_count(doc)
    manager = native(doc.FeatureManager, 'IFeatureManager')
    created, failure = None, None
    try:
        if hidden:
            native(target, 'IBody2').HideBody(False)
        doc.ClearSelection2(True)
        selected = (native(tool_item, 'IBody2').Select2(False, create_select_data(doc, 1)) if kind == 'body' else
                    native(tool_item, 'IFeature').Select2(False, 1))
        if not selected:
            failure = _refused(doc, 'SELECTION_FAILED', count, **facts)
        elif not manager.PreTrimSurface(False, False, False, remove is not None):
            failure = _refused(doc, 'NO_FEATURE', count, **facts, hint='PreTrimSurface refused the tool')
        else:
            restore = _face_on(doc, target, pick)
            try:
                # This pick answers False and still records the piece (probed): its answer is no test.
                select_by_id2(doc, '', 'SURFACEBODY', *[v / 1000. for v in pick], append=True, mark=0)
                created = manager.PostTrimSurface(True)
            finally:
                restore()
    except Exception as exc:
        failure = _native_error(doc, exc, count)
    finally:
        doc.ClearSelection2(True)
    if failure is None and (created is None or _feature_count(doc) <= count):
        failure = _refused(doc, 'NO_FEATURE', count, **facts,
                           hint='SolidWorks made no trim: the tool must cross the sheet, the point lie on one piece')
    if failure is None:
        answer = {**facts, **_made(doc, created, name, names_before)}
        if answer['ok']:
            answer = _check_trim(doc, created, answer, label, before, pick, keep is not None, names_before)
    else:
        answer = failure
    if hidden:
        # Also after a result deleted again: the sheet goes back to hidden whatever happened.
        for item in _results(doc, [label], names_before).values():
            if item is not None:
                native(item, 'IBody2').HideBody(True)
        answer['hidden_again'] = True
    return answer


STANDARD_VIEWS = (((1., 0., 0.), '*Right'), ((0., 1., 0.), '*Top'), ((0., 0., 1.), '*Front'))


def _face_on(doc, item, point):
    """Show the standard view that looks most squarely at the sheet item at point (mm) and return a callable that
    puts the view back. SelectByID2 finds a body at a point along the view direction only: a sheet seen edge-on was
    never picked, and its trim made no feature (13.12.2026, probes t8 and t9: a sheet in the plane x = 0 was trimmed
    in the Right view and not in the Front one, the view of a new part)."""
    from .com_helpers import closest_point
    from .surface_checks import curvature
    view = com_get(doc, 'ActiveView', default=None)
    best, normal = None, None
    for face in list(com_get(native(item, 'IBody2'), 'GetFaces', default=None) or []):
        on = closest_point(face, point)
        if on is not None and (best is None or math.dist(on, point) < best[0]):
            best = (math.dist(on, point), face)
    if view is None or best is None:
        return lambda: None
    try:
        normal = curvature(best[1], point, doc)['normal']
    except Exception as exc:
        if is_rpc_disconnect(exc):
            raise
        return lambda: None
    axis, name = max(STANDARD_VIEWS, key=lambda pair: abs(sum(a * b for a, b in zip(pair[0], normal))))
    try:
        saved = (view.Orientation3, view.Translation3, float(view.Scale2))
        doc.ShowNamedView2(name, -1)
        doc.ViewZoomtofit2()
    except Exception as exc:
        if is_rpc_disconnect(exc):
            raise
        return lambda: None

    def restore():
        try:
            view.Orientation3, view.Translation3, view.Scale2 = saved
        except Exception as exc:
            if is_rpc_disconnect(exc):
                raise
    return restore


def _trim_in_turn(name, sheet, tools, keep, remove, doc):
    """trim_surface with several tools, one trim each, keeping the piece with keep (6.46.0rc26)."""
    from .build_helpers import feature
    if not tools:
        raise ValueError('trim_surface needs a tool')
    if len(tools) > 1 and keep is None:
        raise ValueError('several tools keep a piece: give keep=(x, y, z), the point stays in it after every trim')
    if len(tools) == 1:
        return trim_surface(name, sheet, tools[0], keep=keep, remove=remove, doc=doc)
    automation, doc = _context(doc)
    label = str(com_get(_sheet(sheet, doc), 'Name'))
    made, steps = [], []

    def undo():
        """Delete the trims made, newest first: (deleted, kept), so a failed deletion says the part changed (the
        review of 6.46.0rc26: part_changed was always false)."""
        deleted, kept = [], []
        for done in reversed(made):
            item = feature(done, doc)
            if item is None:
                continue
            (deleted if _delete(doc, item) else kept).append(done)
        return deleted, kept
    for index, tool in enumerate(tools):
        step_name = name if index == 0 else f'{name}_{index + 1}'
        try:
            answer = trim_surface(step_name, label, tool, keep=keep, doc=doc)
        except Exception as exc:
            # An exception in the middle of the chain leaves no trim of it behind.
            if not is_rpc_disconnect(exc):
                undo()
            raise
        steps.append({key: answer.get(key) for key in ('ok', 'reason', 'feature', 'measured', 'hint')
                      if answer.get(key) is not None})
        if not answer.get('ok'):
            deleted, kept = undo()
            return {'ok': False, 'reason': answer.get('reason') or 'NO_FEATURE', 'failed_tool': index,
                    'steps': steps, 'deleted': deleted, **({'not_deleted': kept} if kept else {}),
                    'part_changed': bool(kept) or bool(answer.get('part_changed'))}
        made.append(answer.get('feature') or step_name)
    last = steps[-1]
    return {'ok': True, 'features': made, 'feature': made[-1], 'sheets': [label], 'bodies': [], 'steps': steps,
            'measured': {'before': steps[0].get('measured', {}).get('before'), 'after': last.get('measured', {}).get('after')},
            'part_changed': True}


PICK_MM = .05               # trim_mutual: a kept point lies on the result within this distance


def trim_mutual(name, sheets, keep, sew=True, doc=None):
    """Trim sheet bodies with each other, as a mutual trim does (6.46.0rc51): each sheet is trimmed by all the others
    and keeps the piece with its point in keep (one point per sheet, in the order of sheets); sew=True knits the
    pieces into one sheet called name. SolidWorks' own mutual trim is out of reach through the API (probes t1-t4 of
    13.12.2026: after PreTrimSurface(True, ...) a piece from GetPreTrimmedBodies selects only its sheet, so the first
    or the second piece of every sheet stays whatever piece is picked; a point picks nothing, as in 6.46.0rc26), so
    standard trims make it: copies of the sheets as tools (<name>_tool1, ...), each sheet trimmed by the copies of the
    others (features <name>_1, <name>_2, ...: trim_surface, several tools in turn), the copies deleted (one
    Delete/Keep Body feature) and, with sew, the pieces knitted (<name>). Checked as a mutual trim: less area than
    before, the sum of the pieces after knitting, every kept point on the result and, with sew, one sheet whose
    pieces share edges. A step that fails deletes the steps made: the part changes fully or not at all."""
    from .build_helpers import body, body_names_now, copy_body, delete_bodies, feature
    if not isinstance(sheets, (list, tuple)) or len(sheets) < 2:
        raise ValueError('trim_mutual takes two sheets or more: each trims the others')
    points = [[float(v) for v in point] for point in (keep or [])]
    if len(points) != len(sheets) or any(len(point) != 3 for point in points):
        raise ValueError('keep takes one point (x, y, z) mm on the piece to keep of each sheet, in the order of sheets')
    automation, doc = _context(doc)
    refusal = _free(doc, name)
    if refusal:
        return refusal
    targets = [_sheet(sheet, doc) for sheet in sheets]
    labels = [str(com_get(target, 'Name')) for target in targets]
    if len(set(labels)) != len(labels):
        raise ValueError('trim_mutual takes different sheets')
    tools = [f'{name}_tool{index + 1}' for index in range(len(labels))]
    taken = [item for item in tools + ([name] if sew else []) if item in body_names_now(doc)]
    if taken:
        return {'ok': False, 'reason': 'NAME_TAKEN', 'names': taken, 'part_changed': False}
    for index, (label, point) in enumerate(zip(labels, points)):
        gap = _gap(targets[index], point)
        if gap > PICK_MM:
            return {'ok': False, 'reason': 'POINT_OFF_SHEET', 'sheet': label, 'point': point, 'gap_mm': round(gap, 4),
                    'hint': 'each point lies on the piece to keep of its sheet', 'part_changed': False}
        crossing = [other for other, target in zip(labels, targets) if other != label and _gap(target, point) <= PICK_MM]
        if crossing:
            return {'ok': False, 'reason': 'POINT_ON_THE_CUT', 'sheet': label, 'point': point, 'crossing': crossing,
                    'hint': 'the point lies where the sheets cross: move it inside the piece', 'part_changed': False}
    hidden = any(not bool(com_get(target, 'Visible', default=True)) for target in targets)
    before = {label: _state(target, doc) for label, target in zip(labels, targets)}
    made, steps = [], []

    def undo(reason, **facts):
        deleted, kept = [], []
        for done in reversed(made):
            item = feature(done, doc)
            if item is not None:
                (deleted if _delete(doc, item) else kept).append(done)
        return {'ok': False, 'reason': reason, 'sheets': labels, 'steps': steps, **facts, 'deleted': deleted,
                **({'not_deleted': kept} if kept else {}), 'part_changed': bool(kept)}

    def step(kind, label, answer):
        steps.append({kind: label, **{key: answer.get(key) for key in ('ok', 'reason', 'feature', 'hint')
                                      if answer.get(key) is not None}})
    try:
        for label, tool in zip(labels, tools):
            copied = copy_body(label, tool, doc=doc)
            step('copy', tool, copied)
            if copied.get('feature'):
                made.append(copied['feature'])
            if not copied.get('ok'):
                return undo(copied.get('reason') or 'COPY_FAILED')
            # A copy of a hidden sheet is hidden too; a trim tool is picked visible.
            native(body(tool, 'any', doc), 'IBody2').HideBody(False)
        pieces = {}
        for index, (label, point) in enumerate(zip(labels, points)):
            others = [tool for other, tool in enumerate(tools) if other != index]
            # The sheet's own copy lies on it: the piece picked at the point would be the copy's (probe t2 of
            # 13.12.2026: NOTHING_TRIMMED). A hidden body is no pick; the copies of the others stay the tools.
            own = native(body(tools[index], 'any', doc), 'IBody2')
            own.HideBody(True)
            try:
                answer = trim_surface(f'{name}_{index + 1}', label, others if len(others) > 1 else others[0],
                                      keep=point, doc=doc)
            finally:
                own.HideBody(False)
            step('trim', label, answer)
            if not answer.get('ok'):
                return undo(answer.get('reason') or 'NO_FEATURE', failed_sheet=label)
            made.extend(answer.get('features') or [answer['feature']])
            pieces[label] = _state(body(label, 'any', doc), doc)
        removed = delete_bodies(tools, doc=doc)
        step('delete', ', '.join(tools), removed)
        if removed.get('feature'):
            made.append(removed['feature'])
        if not removed.get('ok'):
            return undo('TOOLS_NOT_DELETED')
        faces = {label: _count(body(label, 'any', doc), 'GetFaceCount') for label in labels}
        edges = {label: _count(body(label, 'any', doc), 'GetEdgeCount') for label in labels}
        results = list(labels)
        if sew:
            knitted = knit(name, labels, solid=False, doc=doc)
            step('knit', name, knitted)
            if knitted.get('feature'):
                made.append(knitted['feature'])
            if not knitted.get('ok'):
                return undo(knitted.get('reason') or 'NOT_SEWN')
            results = [label for label in [name] + labels if label in body_names_now(doc)]
    except Exception as exc:
        if is_rpc_disconnect(exc):
            raise
        return undo('NATIVE_ERROR', message=str(exc)[:300])
    items = {label: body(label, 'any', doc) for label in results}
    measured = {'before': before, 'pieces': pieces, 'after': {label: _state(item, doc) for label, item in items.items()},
                'faces': {label: _count(item, 'GetFaceCount') for label, item in items.items()},
                'edges': {label: _count(item, 'GetEdgeCount') for label, item in items.items()}}
    answer = {'ok': True, 'feature': made[-1], 'features': made, 'sheets': results, 'bodies': [], 'steps': steps,
              'sewn': bool(sew) and len(results) == 1, 'measured': measured, 'part_changed': True}
    after, kept = _total(measured['after'], 'area_mm2'), _total(pieces, 'area_mm2')
    if after >= _total(before, 'area_mm2') - 1e-6:
        return undo('NOTHING_TRIMMED', measured=measured)
    on = [any(_gap(item, point) <= PICK_MM for item in items.values()) for point in points]
    if not all(on):
        return undo('WRONG_PIECE', measured=measured, points_on_result=on,
                    hint='a kept point is not on the result: put it inside the piece, away from the other sheets')
    if sew and (len(results) != 1 or abs(after - kept) > 1e-3 or
                sum(measured['edges'].values()) >= sum(edges.values()) or
                sum(measured['faces'].values()) != sum(faces.values())):
        return undo('NOT_SEWN', measured=measured, piece_edges=edges,
                    hint='the pieces do not meet where the sheets cross: sew=False keeps them apart')
    if hidden:
        for item in items.values():
            native(item, 'IBody2').HideBody(True)
        answer['hidden_again'] = True
    return answer


def _count(item, member):
    return int(com_get(native(item, 'IBody2'), member, default=0) or 0)


def _gap(item, point):
    """The distance from point to the body, mm; infinite without faces (a distance of 0 is a distance: probe t2 of
    13.12.2026 read `gap or 1e9` and took the kept pieces for missing)."""
    value = _nearest(item, point)[1]
    return float('inf') if value is None else value


def _check_trim(doc, created, answer, label, before, pick, keep, names_before):
    """The trimmed sheet is smaller and has the picked point on it (keep) or not (remove); else deleted again."""
    results = _results(doc, [label], names_before)
    answer['sheets'] = sorted(results)
    answer['measured'] = _measured(before, results, doc)
    if _total(answer['measured']['after'], 'area_mm2') >= _total(before, 'area_mm2') - 1e-6:
        return _undo(doc, created, answer, 'NOTHING_TRIMMED')
    gaps = [_nearest(item, pick)[1] for item in results.values() if item is not None]
    on_piece = any(value is not None and value <= ON_SHEET_MM for value in gaps)
    if on_piece != keep:
        return _undo(doc, created, answer, 'WRONG_PIECE', hint='the point lies on the cut or the pieces were mixed '
                     'up: move it inside the piece, away from the tool')
    return answer


def extend_surface(name, edges, distance=None, linear=False, up_to=None, up_to_point=None, doc=None):
    """Extend a sheet body past edges (objects or edges() items of one sheet; a face extends at all its open edges)
    by distance mm, or up_to a surface (a reference plane or a sheet body name, or a face) or up_to_point (a sketch
    point 'Point1@Sketch' or a vertex) (6.46.0rc26), on the same surface or with linear=True along its tangent
    (IModelDoc2.InsertExtendSurface; the target selected with mark 1). The sheet keeps its name; a sheet that did not
    grow is refused and the feature deleted again."""
    from .build_helpers import body_names_now, last_feature
    if sum(value is not None for value in (distance, up_to, up_to_point)) != 1:
        raise ValueError('extend_surface takes one of distance= (mm), up_to= (a plane, sheet or face) or up_to_point= '
                         "(a sketch point 'Point1@Sketch' or a vertex)")
    if distance is not None and float(distance) <= 0:
        raise ValueError('extend_surface needs distance above 0 mm')
    automation, doc = _context(doc)
    items = _objects(edges, 'edges')
    refusal = _free(doc, name)
    if refusal:
        return refusal
    owners = _owners(items)
    if len(owners) != 1 or not _is_sheet(next(iter(owners.values()))):
        raise ValueError(f'extend_surface extends one sheet body per call; the edges lie on {sorted(owners)}')
    before = {label: _state(item, doc) for label, item in owners.items()}
    names_before = body_names_now(doc)
    count = _feature_count(doc)
    try:
        doc.ClearSelection2(True)
        if not _select(doc, items, 0):
            return _refused(doc, 'SELECTION_FAILED', count)
        condition = EXTEND_BY_DISTANCE
        if up_to is not None or up_to_point is not None:
            condition = EXTEND_TO_SURFACE if up_to is not None else EXTEND_TO_POINT
            if not _select_target(doc, up_to if up_to is not None else up_to_point, up_to_point is not None):
                return _refused(doc, 'SELECTION_FAILED', count, hint='the target of the extension could not be selected')
        native(doc, 'IModelDoc2').InsertExtendSurface(bool(linear), condition,
                                                      float(distance or 0.) / 1000.)
    except Exception as exc:
        return _native_error(doc, exc, count)
    finally:
        doc.ClearSelection2(True)
    if _feature_count(doc) <= count:
        return _refused(doc, 'NO_FEATURE', count, hint='SolidWorks made no extension: give open edges of a sheet body')
    created = last_feature(doc)
    answer = {'sheets': sorted(owners), 'bodies': [], **_made(doc, created, name, names_before)}
    if not answer['ok']:
        return answer
    results = _results(doc, owners, names_before)
    answer['sheets'] = sorted(results)
    answer['measured'] = _measured(before, results, doc)
    if _total(answer['measured']['after'], 'area_mm2') <= _total(before, 'area_mm2') + 1e-6:
        return _undo(doc, created, answer, 'NOTHING_EXTENDED')
    return answer


def _select_target(doc, target, point):
    """Append the target of an extension with mark 1: a plane or sheet body by name, a face, a vertex, or a sketch
    point 'Point1@Sketch' (probe s8: marks 0 and 1 both work)."""
    from .build_helpers import body, feature
    if isinstance(target, str):
        if point:
            return bool(native(doc.Extension, 'IModelDocExtension').SelectByID2(target, 'EXTSKETCHPOINT', 0, 0, 0,
                                                                             True, 1, None, 0))
        item = feature(target, doc)
        if item is not None:
            return bool(native(item, 'IFeature').Select2(True, 1))
        sheet = body(target, 'sheet', doc)
        if sheet is None:
            raise ValueError(f'up_to names no plane and no sheet body: {target!r}')
        return bool(native(sheet, 'IBody2').Select2(True, create_select_data(doc, 1)))
    return bool(typed(wrap(target), 'IEntity').Select4(True, create_select_data(doc, 1)))


def _contact(items, tangent_to, doc):
    """swContactType_e per edge: tangent where a face next to the edge is in tangent_to (body names, faces, or
    'all'), contact elsewhere."""
    from .build_helpers import body_names_now
    if tangent_to is True or tangent_to == 'all':
        return [TANGENT] * len(items)
    targets = list(tangent_to) if isinstance(tangent_to, (list, tuple, set)) else [tangent_to]
    names = {target for target in targets if isinstance(target, str)}
    missing = sorted(names - set(body_names_now(doc)))
    if missing:
        raise ValueError(f'tangent_to names no body {missing}')
    ids = {face_id(target, doc) for target in targets if not isinstance(target, str)}
    flags = []
    for edge in items:
        touching = False
        for face in [face for face in (com_get(edge, 'GetTwoAdjacentFaces2', default=None) or []) if face is not None]:
            owner = com_get(face, 'GetBody', default=None)
            if (owner is not None and str(com_get(owner, 'Name')) in names) or (ids and face_id(face, doc) in ids):
                touching = True
        flags.append(TANGENT if touching else CONTACT)
    return flags


def fill_surface(name, edges, tangent_to=(), merge=False, solid=False, curvature_to=(), doc=None):
    """A patch inside a closed loop of edges (objects or edges() items): IFeatureManager.InsertFillSurface2 with the
    edges as an array, no selection. Where a face next to an edge is in tangent_to (body names, faces, or 'all') the
    patch is tangent to it, in curvature_to (6.46.0rc26) curvature-continuous (contact type 2: the feature reads back
    -1, so the answer measures it: continuity per edge, g1_max_deg and g2_max_jump_per_mm, and CURVATURE_NOT_MET,
    deleted again, when a curvature edge is not tangent or cannot be measured; with merge or solid on the edges of the
    merged patch, 6.46.0rc40), elsewhere it only touches. A patch of its own is the sheet
    body name; merge=True knits it into the sheet of the edges and solid=True also makes that a solid (NOT_SOLID,
    deleted again, when it stays open)."""
    from .build_helpers import body, body_names_now, rename_body
    automation, doc = _context(doc)
    items = _objects(edges, 'edges')
    refusal = _free(doc, name)
    if refusal:
        return refusal
    flags = _contact(items, tangent_to, doc)
    if curvature_to not in ((), None, [], False):
        flags = [CURVATURE if wanted == TANGENT else flag
                 for flag, wanted in zip(flags, _contact(items, curvature_to, doc))]
    owners = _owners(items)
    before = {label: _state(item, doc) for label, item in owners.items()}
    options = (FILL_MERGE if merge or solid else 0) | (FILL_TRY_SOLID if solid else 0)
    # A merged patch replaces the edges: the curvature edges are found again by their middles (the review of
    # 6.46.0rc26: merge or solid with curvature_to had no continuity check at all).
    middles = [(index, _edge_middle(edge)) for index, (edge, flag) in enumerate(zip(items, flags))
               if flag == CURVATURE] if options and CURVATURE in flags else None
    names_before = body_names_now(doc)
    count = _feature_count(doc)
    try:
        doc.ClearSelection2(True)
        created = native(doc.FeatureManager, 'IFeatureManager').InsertFillSurface2(
            1, options, VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_DISPATCH, items),
            VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_I4, flags), None, None)
    except Exception as exc:
        return _native_error(doc, exc, count)
    finally:
        doc.ClearSelection2(True)
    facts = {'contact': {'tangent': flags.count(TANGENT), 'contact': flags.count(CONTACT),
                         **({'curvature': flags.count(CURVATURE)} if CURVATURE in flags else {})}}
    if created is None or _feature_count(doc) <= count:
        return _refused(doc, 'NO_FEATURE', count, **facts,
                        hint='SolidWorks made no patch: the edges must close one loop around an opening')
    answer = {**facts, **_made(doc, created, name, names_before, keep_names=bool(options))}
    if not answer['ok']:
        return answer
    if not options:
        new = sorted(set(body_names_now(doc)) - set(names_before))
        if len(new) == 1 and new[0] != name:
            renamed = rename_body(new[0], name, doc)
            new = [renamed['name']]
            if renamed.get('refused'):
                answer['body_rename'] = renamed
        results = {label: body(label, 'any', doc) for label in new}
        answer.update(sheets=sorted(results), bodies=[])
        answer['area_mm2'] = round(_total(_measured({}, results, doc)['after'], 'area_mm2'), 4)
        if CURVATURE in flags:
            return _check_curvature(doc, created, answer, items, flags, results)
        return answer
    results = _results(doc, owners, names_before)
    answer['measured'] = _measured(before, results, doc)
    after = answer['measured']['after']
    answer['sheets'] = sorted(label for label, state in after.items() if 'area_mm2' in state)
    answer['bodies'] = sorted(label for label, state in after.items() if 'volume_mm3' in state)
    if solid and not answer['bodies']:
        return _undo(doc, created, answer, 'NOT_SOLID', hint='the patch does not close the sheet: edges stay open')
    if middles is not None:
        return _check_curvature(doc, created, answer, items, flags, None, middles=middles)
    return answer


MATCH_MM = 0.01             # an edge of a merged patch is a curvature edge given when it passes this close to its middle


def _edge_middle(edge):
    """The middle (model mm) of an edge: IEdge.Evaluate2 at the middle of its parameter range; None when unreadable."""
    try:
        item = typed(wrap(edge), 'IEdge')
        params = com_get(item, 'GetCurveParams3')
        values = list(item.Evaluate2((float(params.UMinValue) + float(params.UMaxValue)) / 2, 0) or [])[:3]
    except Exception as exc:
        if is_rpc_disconnect(exc):
            raise
        return None
    return [float(v) * 1000. for v in values] if len(values) == 3 else None


def _edge_gap(edge, point):
    """Distance (mm) from a point to an edge (IEdge.GetClosestPointOn); None when unreadable."""
    try:
        values = list(typed(wrap(edge), 'IEdge').GetClosestPointOn(*[v / 1000. for v in point]) or [])[:3]
    except Exception as exc:
        if is_rpc_disconnect(exc):
            raise
        return None
    return math.dist([float(v) * 1000. for v in values], point) if len(values) == 3 else None


def _merged_pairs(created, middles):
    """[(index, edge, [face across, patch face], problem)] of a fill merged into its sheet: the edge of a face of the
    fill feature that passes within MATCH_MM of the middle of each curvature edge given (probe p6 of the review
    fixes: the merged patch is one face of the feature, each of its edges between two faces; the middle of a merged
    curved edge by its parameter is another point, so the edge itself is measured)."""
    from .surface_checks import _face_key
    candidates = []
    for face in [typed(face, 'IFace2') for face in
                 list(com_get(native(created, 'IFeature'), 'GetFaces', default=None) or [])]:
        key = _face_key(face)
        for edge in list(com_get(face, 'GetEdges', default=None) or []):
            pair = [typed(other, 'IFace2') for other in (com_get(edge, 'GetTwoAdjacentFaces2', default=None) or [])
                    if other is not None]
            if len(pair) == 2:
                across = pair[1] if _face_key(pair[0]) == key else pair[0]
                candidates.append((edge, [across, face]))
    found = []
    for index, middle in middles:
        gaps = [(gap, edge, faces) for edge, faces in candidates if middle is not None
                for gap in [_edge_gap(edge, middle)] if gap is not None]
        best = min(gaps, key=lambda item: item[0], default=None)
        if best is None or best[0] > MATCH_MM:
            found.append((index, None, None, 'the edge is not found on the merged patch'))
        else:
            found.append((index, best[1], best[2], None))
    return found


def _check_curvature(doc, created, answer, items, flags, results, middles=None):
    """The continuity of a fill patch along its curvature edges (surface_checks.edge_continuity between the patch face
    and the face across each edge): answer['continuity']; CURVATURE_NOT_MET (deleted again) when an edge is not
    tangent, its mean curvature jumps by more than G2_JUMP_PER_MM, or it could not be measured (6.46.0rc40: an empty
    reading counted as passed). A merged patch (middles) is read on the edges of the fill feature."""
    from .surface_checks import edge_continuity
    if middles is not None:
        pairs = _merged_pairs(created, middles)
    else:
        patch_faces = [typed(face, 'IFace2') for item in results.values() if item is not None
                       for face in list(com_get(native(item, 'IBody2'), 'GetFaces', default=None) or [])]
        pairs = []
        for index, (edge, flag) in enumerate(zip(items, flags)):
            if flag != CURVATURE:
                continue
            neighbours = [typed(face, 'IFace2') for face in
                          (com_get(edge, 'GetTwoAdjacentFaces2', default=None) or []) if face is not None]
            if not neighbours or not patch_faces:
                pairs.append((index, None, None, 'no faces to compare'))
                continue
            pairs.append((index, edge, [neighbours[0], _nearest_face(patch_faces, edge)], None))
    readings = []
    for index, edge, faces, problem in pairs:
        if problem:
            readings.append({'edge': index, 'error': problem})
            continue
        try:
            reading = edge_continuity(edge, faces)
        except Exception as exc:
            if is_rpc_disconnect(exc):
                raise
            reading = {'error': str(exc)[:160]}
        readings.append({'edge': index, **(reading or {'error': 'not measured'})})
    answer['continuity'] = readings
    bad = [item for item in readings if item.get('error') or item.get('g1_max_deg') is None or
           item['g1_max_deg'] > 0.5 or item.get('g2_max_jump_per_mm', 0) > G2_JUMP_PER_MM]
    if bad:
        return _undo(doc, created, answer, 'CURVATURE_NOT_MET', hint='the patch is not curvature-continuous along '
                     'edges ' + str([item['edge'] for item in bad]))
    return answer


def _nearest_face(faces, edge):
    """The face of faces whose box is nearest to the middle of edge."""
    params = com_get(typed(wrap(edge), 'IEdge'), 'GetCurveParams3')
    middle = [float(v) * 1000. for v in list(typed(wrap(edge), 'IEdge').Evaluate2(
        (float(params.UMinValue) + float(params.UMaxValue)) / 2, 0) or [])[:3]]
    best, distance = None, None
    for face in faces:
        try:
            on = list(face.GetClosestPointOn(*[v / 1000. for v in middle]) or [])[:3]
            gap = math.dist([v * 1000. for v in on], middle)
        except Exception:
            continue
        if distance is None or gap < distance:
            best, distance = face, gap
    return best


def _box_past(box, limits):
    """How far (mm) a box reaches past limits on any side (negative: inside)."""
    return max(max(limits['min'][i] - box['min'][i], box['max'][i] - limits['max'][i]) for i in range(3))


def _faults_grew(before, after):
    return _total(after, 'faults') > _total(before, 'faults')


def replace_face(name, faces, with_sheet, hide_sheet=True, doc=None):
    """Replace faces of a body by a sheet body (IModelDoc2.InsertFeatureReplaceFace: the faces selected with mark 1,
    the sheet with mark 2). SolidWorks extends a sheet smaller than the faces. A body that ends up past both its old
    box and the sheet (on SW2026 two neighbouring faces replaced by one sheet stretched a 40 mm box to 150 mm without
    an error) or with new kernel faults is refused and the feature deleted again. The body keeps its name; the sheet
    is hidden with hide_sheet=True."""
    from .build_helpers import bbox, body, body_names_now, last_feature
    automation, doc = _context(doc)
    items = _objects(faces, 'faces')
    refusal = _free(doc, name)
    if refusal:
        return refusal
    sheet = _sheet(with_sheet, doc)
    sheet_label = str(com_get(sheet, 'Name'))
    owners = _owners(items)
    before = {label: _state(item, doc) for label, item in owners.items()}
    boxes = [bbox(item, doc=doc) for item in owners.values()] + [bbox(sheet, doc=doc)]
    limits = {'min': [min(box['min'][i] for box in boxes) for i in range(3)],
              'max': [max(box['max'][i] for box in boxes) for i in range(3)]}
    names_before = body_names_now(doc)
    count = _feature_count(doc)
    try:
        doc.ClearSelection2(True)
        if not _select(doc, items, 1) or not native(sheet, 'IBody2').Select2(True, create_select_data(doc, 2)):
            return _refused(doc, 'SELECTION_FAILED', count)
        native(doc, 'IModelDoc2').InsertFeatureReplaceFace()
    except Exception as exc:
        return _native_error(doc, exc, count)
    finally:
        doc.ClearSelection2(True)
    if _feature_count(doc) <= count:
        return _refused(doc, 'NO_FEATURE', count, hint='SolidWorks made no Replace Face: the sheet must meet the faces '
                        'next to the replaced ones')
    created = last_feature(doc)
    answer = {'sheets': [], 'bodies': sorted(owners), 'with_sheet': sheet_label,
              **_made(doc, created, name, names_before)}
    if not answer['ok']:
        return answer
    results = _results(doc, owners, names_before)
    answer['bodies'] = sorted(results)
    answer['measured'] = _measured(before, results, doc)
    for label, item in results.items():
        # GetBodyBox can be loose on curved faces: a box past the limits is measured again on the tessellation.
        past = _box_past(bbox(item, doc=doc), limits)
        if past > PAST_SHEET_MM:
            past = _box_past(bbox(item, precise=True, doc=doc), limits)
        if past > PAST_SHEET_MM:
            return _undo(doc, created, answer, 'BODY_PAST_SHEET', body=label, past_mm=round(past, 4),
                         hint='the body now reaches past its old box and the sheet: replace fewer faces or use a '
                              'sheet that meets their neighbours')
    if _faults_grew(before, answer['measured']['after']):
        return _undo(doc, created, answer, 'NEW_KERNEL_FAULTS')
    if hide_sheet:
        item = body(sheet_label, 'any', doc)
        if item is not None:
            native(item, 'IBody2').HideBody(True)
            answer['hidden'] = [sheet_label]
    return answer


def move_face(name, faces, distance=None, translate=None, rotate=None, up_to=None, offset=0., doc=None):
    """Move faces of a body (IFeatureManager.InsertMoveFace3, the faces selected with mark 1): distance mm offsets
    them along their normals (negative: inward), translate [dx, dy, dz] mm moves them, rotate {'point': [x, y, z] mm,
    'angles': [ax, ay, az] degrees} turns them about the axes through point, or rotate {'about': an edge (object or
    edges() item) or a reference axis name, 'angle': degrees} turns them about that edge or axis (6.46.0rc26: the
    axis selected with mark 4; marks 0, 2 and 16 made no feature), or up_to a surface (6.46.0rc46: a plane name or
    object, a face or ray hit, or a sheet body of one face; the faces take its shape, offset mm short of it); one of
    these. The body keeps its name; new kernel faults refuse the result (deleted again)."""
    from .build_helpers import body_names_now
    if sum(value is not None for value in (distance, translate, rotate, up_to)) != 1:
        raise ValueError('move_face takes one of distance= (mm), translate=[dx, dy, dz], rotate={point, angles} or '
                         'up_to= (a plane, a face or a sheet of one face)')
    if up_to is not None:
        return _move_up_to(name, faces, up_to, offset, doc)
    if offset:
        raise ValueError('offset goes with up_to: the distance short of the target')
    if isinstance(rotate, dict) and 'about' in rotate:
        return _rotate_about(name, faces, rotate, doc)
    if distance is not None:
        if float(distance) == 0:
            raise ValueError('move_face distance is not 0')
        call = (MOVE_OFFSET, False, 0., float(distance) / 1000., None, None, BLIND, 0.)
    elif translate is not None:
        vector = [float(v) / 1000. for v in translate]
        if len(vector) != 3 or not any(vector):
            raise ValueError('translate is [dx, dy, dz] mm, not all 0')
        call = (MOVE_TRANSLATE, False, 0., math.sqrt(sum(v * v for v in vector)), array_r8(vector), None, BLIND, 0.)
    else:
        if not isinstance(rotate, dict):
            raise ValueError("rotate is {'point': [x, y, z] mm, 'angles': [ax, ay, az] degrees}")
        point = [float(v) / 1000. for v in rotate.get('point', (0, 0, 0))]
        angles = [math.radians(float(v)) for v in rotate.get('angles', (0, 0, 0))]
        if len(point) != 3 or len(angles) != 3 or not any(angles):
            raise ValueError("rotate is {'point': [x, y, z] mm, 'angles': [ax, ay, az] degrees}, angles not all 0")
        call = (MOVE_ROTATE, False, 0., 0., None, array_r8(point + angles), BLIND, 0.)
    automation, doc = _context(doc)
    items = _objects(faces, 'faces')
    refusal = _free(doc, name)
    if refusal:
        return refusal
    owners = _owners(items)
    before = {label: _state(item, doc) for label, item in owners.items()}
    names_before = body_names_now(doc)
    count = _feature_count(doc)
    try:
        doc.ClearSelection2(True)
        if not _select(doc, items, 1):
            return _refused(doc, 'SELECTION_FAILED', count)
        created = native(doc.FeatureManager, 'IFeatureManager').InsertMoveFace3(*call)
    except Exception as exc:
        return _native_error(doc, exc, count)
    finally:
        doc.ClearSelection2(True)
    if created is None or _feature_count(doc) <= count:
        return _refused(doc, 'NO_FEATURE', count, hint='SolidWorks made no Move Face: the neighbouring faces cannot '
                        'follow (too far, or the body would cut itself)')
    answer = {'sheets': [], 'bodies': sorted(owners), **_made(doc, created, name, names_before)}
    if not answer['ok']:
        return answer
    results = _results(doc, owners, names_before)
    answer['bodies'] = sorted(results)
    answer['measured'] = _measured(before, results, doc)
    if _faults_grew(before, answer['measured']['after']):
        return _undo(doc, created, answer, 'NEW_KERNEL_FAULTS')
    return answer


MOVE_UP_TO_MARK = 8         # the target of a Move Face up to a surface (probe f3a: marks 0, 1, 2 and 4 made no feature)
UP_TO_SURFACE, OFFSET_FROM_SURFACE = 4, 5               # swEndConditions_e


def _move_target(target, doc):
    """('feature' | 'face', object, label) of the surface a face moves up to: a reference plane (name or object), a
    face or ray hit, or a sheet body (name or object) of one face."""
    from .build_helpers import body, feature
    if isinstance(target, dict):
        target = target.get('face')
        if target is None:
            raise ValueError('a ray hit used as up_to needs its face (ray_cast(..., faces=True))')
    if isinstance(target, str):
        item = feature(target, doc)
        if item is not None and str(com_get(item, 'GetTypeName2', default='') or '') == 'RefPlane':
            return 'feature', item, target
        sheet = body(target, 'sheet', doc)
        if sheet is None:
            raise ValueError(f'up_to names no reference plane and no sheet body: {target!r}')
        target = sheet
    item = wrap(target)
    if cast(item, 'IFeature') is not None and str(com_get(item, 'GetTypeName2', default='') or '') == 'RefPlane':
        return 'feature', cast(item, 'IFeature'), str(com_get(item, 'Name'))
    if cast(item, 'IBody2') is not None:
        faces = list(com_get(native(item, 'IBody2'), 'GetFaces', default=None) or [])
        if len(faces) != 1:
            raise ValueError(f'the sheet {com_get(item, "Name")!r} has {len(faces)} faces: give the face to move up to')
        return 'face', wrap(faces[0]), str(com_get(item, 'Name'))
    if cast(item, 'IFace2') is None:
        raise ValueError('up_to is a reference plane, a face or a sheet body of one face')
    return 'face', item, 'face'


def _move_up_to(name, faces, up_to, offset, doc):
    """move_face(up_to=, offset=): InsertMoveFace3 as a translation (type 1) with the end condition up to the surface
    (4) or offset from it (5), the faces on mark 1 and the target on mark 8. Probes f3a and f3c on SW2026: the top of
    a block (y 10) reached a plane at y 17 (+2800 mm3) whatever way the triad pointed (up, down, sideways), took the
    slope of a tilted plane (+3600 mm3, the mean height), reached the face of a sheet at y 19, and with offset 2 mm
    stopped at y 15; the offset type ignored the end condition, and IMoveFaceFeatureData.SetEndConditionEntity on a
    blind move changed nothing."""
    from .build_helpers import body_names_now
    automation, doc = _context(doc)
    items = _objects(faces, 'faces')
    refusal = _free(doc, name)
    if refusal:
        return refusal
    kind, target, label = _move_target(up_to, doc)
    owners = _owners(items)
    before = {owner: _state(item, doc) for owner, item in owners.items()}
    names_before = body_names_now(doc)
    count = _feature_count(doc)
    try:
        doc.ClearSelection2(True)
        if not _select(doc, items, 1):
            return _refused(doc, 'SELECTION_FAILED', count)
        selected = (bool(native(target, 'IFeature').Select2(True, MOVE_UP_TO_MARK)) if kind == 'feature' else
                    _select(doc, [target], MOVE_UP_TO_MARK, append=True))
        if not selected:
            return _refused(doc, 'SELECTION_FAILED', count, hint='the target could not be selected')
        created = native(doc.FeatureManager, 'IFeatureManager').InsertMoveFace3(
            MOVE_TRANSLATE, False, 0., .001, array_r8([0., .001, 0.]), None,
            OFFSET_FROM_SURFACE if offset else UP_TO_SURFACE, float(offset) / 1000.)
    except Exception as exc:
        return _native_error(doc, exc, count)
    finally:
        doc.ClearSelection2(True)
    if created is None or _feature_count(doc) <= count:
        return _refused(doc, 'NO_FEATURE', count, hint='SolidWorks made no Move Face up to ' + label + ': the faces '
                        'must be able to reach it with their neighbours following')
    answer = {'sheets': [], 'bodies': sorted(owners), 'up_to': label, **_made(doc, created, name, names_before)}
    if not answer['ok']:
        return answer
    results = _results(doc, owners, names_before)
    answer['bodies'] = sorted(results)
    answer['measured'] = _measured(before, results, doc)
    if _faults_grew(before, answer['measured']['after']):
        return _undo(doc, created, answer, 'NEW_KERNEL_FAULTS')
    return answer


def _rotate_about(name, faces, rotate, doc):
    """move_face(rotate={'about': edge or axis, 'angle': degrees}): InsertMoveFace3(rotate) with the faces on mark 1
    and the axis on mark 4."""
    from .build_helpers import body_names_now, feature
    if set(rotate) - {'about', 'angle'} or not isinstance(rotate.get('angle'), (int, float)) or \
            isinstance(rotate.get('angle'), bool) or not float(rotate['angle']):
        raise ValueError("rotate about an axis is {'about': an edge or a reference axis name, 'angle': degrees, not 0}")
    automation, doc = _context(doc)
    items = _objects(faces, 'faces')
    refusal = _free(doc, name)
    if refusal:
        return refusal
    about = rotate['about']
    owners = _owners(items)
    before = {label: _state(item, doc) for label, item in owners.items()}
    names_before = body_names_now(doc)
    count = _feature_count(doc)
    try:
        doc.ClearSelection2(True)
        if not _select(doc, items, 1):
            return _refused(doc, 'SELECTION_FAILED', count)
        if isinstance(about, str):
            axis = feature(about, doc)
            if axis is None:
                raise ValueError(f'rotate about names no feature: {about!r}')
            selected = bool(native(axis, 'IFeature').Select2(True, ROTATE_AXIS_MARK))
        else:
            selected = _select(doc, _objects([about], 'edges'), ROTATE_AXIS_MARK, append=True)
        if not selected:
            return _refused(doc, 'SELECTION_FAILED', count, hint='the axis could not be selected')
        created = native(doc.FeatureManager, 'IFeatureManager').InsertMoveFace3(
            MOVE_ROTATE, False, math.radians(float(rotate['angle'])), 0., None, None, BLIND, 0.)
    except Exception as exc:
        return _native_error(doc, exc, count)
    finally:
        doc.ClearSelection2(True)
    if created is None or _feature_count(doc) <= count:
        return _refused(doc, 'NO_FEATURE', count, hint='SolidWorks made no Move Face about the axis: the neighbouring '
                        'faces cannot follow')
    answer = {'sheets': [], 'bodies': sorted(owners), **_made(doc, created, name, names_before)}
    if not answer['ok']:
        return answer
    results = _results(doc, owners, names_before)
    answer['bodies'] = sorted(results)
    answer['measured'] = _measured(before, results, doc)
    if _faults_grew(before, answer['measured']['after']):
        return _undo(doc, created, answer, 'NEW_KERNEL_FAULTS')
    return answer


HELPERS = {'plane': plane, 'curve': curve, 'curves': curves, 'outline': outline, 'hide': hide, 'sketch': sketch,
           'skin': skin,
           'loft_surface': loft_surface, 'planar_surface': planar_surface, 'offset_surface': offset_surface,
           'knit': knit, 'thicken': thicken, 'cut_with_surface': cut_with_surface, 'delete_face': delete_face,
           'trim_surface': trim_surface, 'trim_mutual': trim_mutual, 'extend_surface': extend_surface,
           'fill_surface': fill_surface,
           'replace_face': replace_face, 'move_face': move_face, 'split_line': split_line,
           'skin_from_rays': skin_from_rays}
