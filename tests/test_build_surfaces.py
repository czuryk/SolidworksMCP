"""Planes, curves, outlines and surfaces through the compiler;
trimmed, extended and filled sheets, replaced and moved faces."""
import math
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import pythoncom

from solidworks_mcp.automation import build_surfaces as surfaces
from solidworks_mcp.automation.shape_native import NativeCompiler
from solidworks_mcp.shape_program import ProgramError


class Doc:
    def __init__(self):
        self.count = 10
        self.features = {}

    def GetFeatureCount(self):
        return self.count

    def GetType(self):
        return 1

    def FeatureByName(self, name):
        return self.features.get(name)

    def ClearSelection2(self, flag):
        return True


class SurfaceCase(unittest.TestCase):
    def setUp(self):
        self.doc = Doc()
        self.automation = SimpleNamespace()
        stack = [patch.object(surfaces, '_context', side_effect=lambda doc=None: (self.automation, self.doc)),
                 patch('solidworks_mcp.automation.build_helpers._context',
                       side_effect=lambda doc=None: (self.automation, self.doc)),
                 patch('solidworks_mcp.automation.build_helpers.typed', side_effect=lambda obj, name: obj)]
        for item in stack:
            item.start()
            self.addCleanup(item.stop)


class PlaneTests(SurfaceCase):
    def test_three_points_give_origin_and_normal(self):
        made = {}

        def frame(compiler, name, origin, normal):
            made.update(name=name, origin=origin, normal=normal)
            self.doc.count += 2
        with patch.object(NativeCompiler, 'frame_plane', frame), \
                patch.object(surfaces, '_hide_features', return_value=['P', 'P_Points']) as hidden:
            answer = surfaces.plane('P', points=[(0, 0, 5), (10, 0, 5), (0, 10, 5)])
        self.assertTrue(answer['ok'], answer)
        self.assertEqual(made['origin'], [0., 0., 5.])
        self.assertEqual(made['normal'], [0., 0., 1.])
        self.assertEqual(hidden.call_args.args[1], ['P', 'P_Points'])

    def test_an_axis_and_a_value_give_a_plane_normal_to_it(self):
        made = {}
        with patch.object(NativeCompiler, 'frame_plane',
                          lambda compiler, name, origin, normal: made.update(origin=origin, normal=normal)):
            surfaces.plane('X12', axis='x', value=12, hide=False)
        self.assertEqual((made['origin'], made['normal']), ([12., 0., 0.], [1., 0., 0.]))

    def test_a_name_in_use_is_refused_before_anything_is_built(self):
        self.doc.features['P'] = SimpleNamespace(Name='P')
        with patch.object(NativeCompiler, 'frame_plane', side_effect=AssertionError('never built')):
            answer = surfaces.plane('P', origin=(0, 0, 0), normal=(0, 0, 1))
        self.assertEqual((answer['ok'], answer['reason']), (False, 'NAME_TAKEN'))


class OutlineTests(SurfaceCase):
    def test_a_polygon_becomes_closed_lines_on_a_standard_plane(self):
        seen = {}

        def build(compiler, spec):
            seen.update(spec)
            compiler.components[spec['id']] = {'regions': 1, 'entities': 4}
        with patch('solidworks_mcp.automation.shape_freeform.build_outline', side_effect=build):
            answer = surfaces.outline('Lid', 'front', [[(0, 0, 0), (10, 0, 0), (10, 5, 0), (0, 5, 0)]])
        self.assertTrue(answer['ok'], answer)
        self.assertEqual(seen['freeform']['plane'], {'standard': 'Front'})
        lines = seen['freeform']['loops'][0]
        self.assertEqual(len(lines), 4)
        self.assertEqual(lines[3]['points'], [[0., 5., 0.], [0., 0., 0.]])
        self.assertEqual(answer['regions'], 1)

    def test_segments_keep_their_kinds_and_numbers(self):
        items = surfaces._segments([{'line': [[0, 0, 0], [10, 0, 0]]}, {'arc': [[10, 0, 0], [12, 2, 0], [10, 4, 0]]},
                                    {'spline': [[10, 4, 0], [5, 6, 0], [0, 0, 0]]}], 3)
        self.assertEqual([(item['kind'], item['segment']) for item in items], [('line', 3), ('arc', 4), ('spline', 5)])


class SurfaceTests(SurfaceCase):
    def test_a_skin_answers_its_sheet_and_area(self):
        def build(compiler, spec):
            self.assertEqual(spec['freeform'], {'dir1': ['C1', 'C2'], 'dir2': []})
            compiler.components[spec['id']] = {'sheets': ['Roof'], 'bodies': [], 'area_mm2': 812.5}
            self.doc.count += 1
        with patch('solidworks_mcp.automation.shape_sheets.build_through_curves', side_effect=build):
            answer = surfaces.skin('Roof', ['C1', 'C2'])
        self.assertEqual((answer['ok'], answer['sheets'], answer['area_mm2']), (True, ['Roof'], 812.5))

    def test_a_refusal_keeps_the_compiler_code_and_says_whether_the_part_changed(self):
        def build(compiler, spec):
            raise ProgramError('KNIT_NOT_CLOSED', 'knit Shell: the sheets do not close up', open_edges=3)
        with patch('solidworks_mcp.automation.shape_sheets.build_knit', side_effect=build):
            answer = surfaces.knit('Shell', ['A', 'B'])
        self.assertEqual((answer['ok'], answer['reason'], answer['part_changed']), (False, 'KNIT_NOT_CLOSED', False))
        self.assertEqual(answer['details']['open_edges'], 3)

    def test_inputs_are_registered_for_the_builders(self):
        seen = {}

        def build(compiler, spec):
            seen.update(compiler.components)
            compiler.components[spec['id']] = {'bodies': ['BODY'], 'sheets': []}
        with patch('solidworks_mcp.automation.shape_sheets.build_cut', side_effect=build):
            surfaces.cut_with_surface('Trimmed', 'BODY', 'Blade', keep=(0, 10, 0))
        self.assertEqual(seen['Blade']['sheets'], ['Blade'])
        self.assertEqual(seen['BODY']['bodies'], ['BODY'])

    def test_offset_and_thicken_need_a_side(self):
        with self.assertRaises(ValueError):
            surfaces.offset_surface('Off', 'Skin', 0.3)
        with self.assertRaises(ValueError):
            surfaces.thicken('Solid', 'Skin', 1.0)

    def test_delete_face_takes_a_known_mode(self):
        with self.assertRaises(ValueError):
            surfaces.delete_face([object()], mode='erase')


class HideTests(SurfaceCase):
    def test_sketches_and_planes_are_hidden_by_their_kind(self):
        calls = []
        model = SimpleNamespace(BlankSketch=lambda: calls.append('sketch'), BlankRefGeom=lambda: calls.append('ref'))
        sketch = SimpleNamespace(Name='S', GetTypeName2=lambda: '3DProfileFeature', Select2=lambda a, m: True)
        plane = SimpleNamespace(Name='P', GetTypeName2=lambda: 'RefPlane', Select2=lambda a, m: True)
        self.doc.features.update(S=sketch, P=plane)
        with patch.object(surfaces, 'typed', side_effect=lambda obj, name: model if name == 'IModelDoc2' else obj), \
                patch.object(surfaces, 'native', side_effect=lambda obj, name: obj):
            hidden = surfaces._hide_features(self.doc, ['S', 'P', 'Missing'])
        self.assertEqual(hidden, ['S', 'P'])
        self.assertEqual(calls, ['sketch', 'ref'])


# ---------------------------------------------------------------------------------------------
# F2 leftovers (6.46.0rc43): planes offset from a plane or face, sketches as a context with offsets
# ---------------------------------------------------------------------------------------------

class RefPlane:
    """A reference plane feature with IRefPlane.Transform (rows x, y, z, then the origin in m)."""
    def __init__(self, name, origin_mm, normal):
        self.Name, self.origin, self.normal = name, list(origin_mm), list(normal)

    def GetTypeName2(self):
        return 'RefPlane'

    def GetSpecificFeature2(self):
        data = [1., 0., 0., 0., 1., 0.] + self.normal + [v / 1000. for v in self.origin] + [1., 0., 0., 0.]
        return SimpleNamespace(Transform=SimpleNamespace(ArrayData=data))

    def Select2(self, append, mark):
        return True


class OffsetPlaneTests(SurfaceCase):
    def setUp(self):
        super().setUp()
        self.top = RefPlane('Top Plane', (0, 0, 0), [0., 1., 0.])
        self.calls, self.deleted, self.planes = [], [], []
        # SolidWorks of probe f2b: along the base's normal without the flip, against it with the flip; inverted
        # is a base whose sides SolidWorks takes the other way round.
        self.inverted = False
        self.doc.FeatureManager = SimpleNamespace(InsertRefPlane=self.insert)
        stack = [patch.object(surfaces, 'native', side_effect=lambda obj, name: obj),
                 patch.object(surfaces, 'typed', side_effect=lambda obj, name: obj),
                 patch.object(NativeCompiler, 'standard_plane', lambda compiler, which: self.top),
                 patch('solidworks_mcp.automation.build_helpers.last_feature', side_effect=lambda doc=None: self.planes[-1]),
                 patch('solidworks_mcp.automation.build_helpers.rename_feature',
                       side_effect=lambda feature, name, doc=None: {'name': name}),
                 patch.object(surfaces, '_delete', side_effect=lambda doc, feature: self.deleted.append(feature.Name) or True),
                 patch.object(surfaces, '_hide_features', side_effect=lambda doc, names: list(names))]
        for item in stack:
            item.start()
            self.addCleanup(item.stop)

    def insert(self, first, distance, *rest):
        flipped = bool(first & surfaces.PLANE_FLIP)
        self.calls.append((first, round(distance * 1000., 6)))
        if self.inverted:
            flipped = not flipped
        sign = -1. if flipped else 1.
        base = self.base_origin, self.base_normal
        origin = [base[0][i] + sign * distance * 1000. * base[1][i] for i in range(3)]
        self.planes.append(RefPlane(f'Plane{len(self.planes) + 1}', origin, list(base[1])))
        self.doc.count += 1
        return object()

    base_origin, base_normal = (0., 0., 0.), (0., 1., 0.)

    def test_a_plane_above_top_is_built_unflipped_and_read_back(self):
        answer = surfaces.plane('P15', base='Top', offset=15)
        self.assertTrue(answer['ok'], answer)
        self.assertEqual(self.calls, [(surfaces.PLANE_DISTANCE, 15.)])
        self.assertEqual((answer['origin'], answer['normal'], answer['flipped']), ([0., 15., 0.], [0., 1., 0.], False))
        self.assertEqual(answer['hidden'], ['P15'])

    def test_a_negative_offset_is_its_size_flipped(self):
        # Probe f2b: a negative distance gave a plane at the base itself.
        answer = surfaces.plane('PM15', base='top', offset=-15, hide=False)
        self.assertEqual(self.calls, [(surfaces.PLANE_DISTANCE | surfaces.PLANE_FLIP, 15.)])
        self.assertEqual((answer['origin'], answer['flipped']), ([0., -15., 0.], True))

    def test_the_wrong_side_is_deleted_and_flipped(self):
        self.inverted = True
        answer = surfaces.plane('P15', base='Top', offset=15)
        self.assertTrue(answer['ok'])
        self.assertEqual(self.deleted, ['Plane1'])
        self.assertEqual([flags for flags, _ in self.calls],
                         [surfaces.PLANE_DISTANCE, surfaces.PLANE_DISTANCE | surfaces.PLANE_FLIP])

    def test_a_face_offsets_along_its_outward_normal(self):
        face = SimpleNamespace(GetSurface=lambda: SimpleNamespace(IsPlane=lambda: True),
                               GetBox=lambda: [-.02, .02, -.015, .02, .02, .015],
                               Select4=lambda append, data: self.calls.append(('face', data.Mark)) or True)
        self.base_origin, self.base_normal = (0., 20., 0.), (0., 1., 0.)
        with patch.object(surfaces, 'cast', side_effect=lambda obj, name: None if name == 'IFeature' else obj), \
                patch.object(surfaces, 'wrap', side_effect=lambda obj: obj), \
                patch.object(surfaces, 'create_select_data', side_effect=lambda doc, mark: SimpleNamespace(Mark=mark)), \
                patch('solidworks_mcp.automation.build_edges._outward_normal',
                      return_value=([0., 20., 0.], [0., 1., 0.])):
            answer = surfaces.plane('F5', base=face, offset=5)
        self.assertEqual((answer['ok'], answer['origin'], answer['base']), (True, [0., 25., 0.], 'face'))
        self.assertEqual(self.calls[0], ('face', 0))

    def test_offset_arguments(self):
        with self.assertRaisesRegex(ValueError, 'offset 0'):
            surfaces.plane('P0', base='Top', offset=0)
        with self.assertRaisesRegex(ValueError, 'base= and offset='):
            surfaces.plane('P1', base='Top', offset=5, axis='x')
        self.doc.features['Taken'] = SimpleNamespace(Name='Taken')
        self.assertEqual(surfaces.plane('Taken', base='Top', offset=5)['reason'], 'NAME_TAKEN')
        self.assertEqual(self.calls, [])


class Point:
    def __init__(self, x, y):
        self.X, self.Y, self.Z = x / 1000., y / 1000., 0.


class Segment:
    def __init__(self, kind, ends, construction=False):
        self.kind, self.ends, self.ConstructionGeometry, self.marks = kind, ends, construction, []

    def GetType(self):
        return self.kind

    def GetStartPoint2(self):
        return Point(*self.ends[0])

    def GetEndPoint2(self):
        return Point(*self.ends[1])

    def Select4(self, append, data):
        self.marks.append(data.Mark)
        return True


class Manager:
    """ISketchManager of a sketch on Top: sketch x = model x, sketch y = -model z."""
    def __init__(self):
        self.segments, self.calls, self.open = [], [], False
        self.regions, self.contours, self.offset_made = 1, [], True

    def InsertSketch(self, update):
        self.open = not self.open

    @property
    def ActiveSketch(self):
        if not self.open:
            return None
        return SimpleNamespace(GetSketchRegionCount=lambda: self.regions, GetSketchSegments=lambda: list(self.segments),
                               GetSketchContours=lambda: [SimpleNamespace(IsClosed=lambda c=c: c[0],
                                                                          GetSketchSegmentsCount=lambda c=c: c[1])
                                                          for c in self.contours])

    def _add(self, kind, a, b, construction=False):
        segment = Segment(kind, [(a[0] * 1000., a[1] * 1000.), (b[0] * 1000., b[1] * 1000.)], construction)
        self.segments.append(segment)
        return segment

    def CreateLine(self, x1, y1, z1, x2, y2, z2):
        self.calls.append('line')
        return self._add(0, (x1, y1), (x2, y2))

    def Create3PointArc(self, x1, y1, z1, x2, y2, z2, x3, y3, z3):
        self.calls.append(('arc', round(x3 * 1000., 6), round(y3 * 1000., 6)))
        return self._add(1, (x1, y1), (x2, y2))

    def CreateCenterLine(self, x1, y1, z1, x2, y2, z2):
        return self._add(0, (x1, y1), (x2, y2), construction=True)

    def SketchOffset2(self, offset, both, chain, cap, construction, dimensions):
        self.calls.append(('offset', round(offset * 1000., 6), both, chain, cap, construction, dimensions))
        if self.offset_made:
            self._add(0, (-.012, .007), (.012, .007))
        return self.offset_made


class SketchContextTests(SurfaceCase):
    def setUp(self):
        super().setUp()
        self.top = RefPlane('Top Plane', (0, 0, 0), [0., 1., 0.])
        self.manager = Manager()
        self.doc.SketchManager = self.manager
        self.restored, self.deleted, self.finished = [], [], []
        self.automation._sketch_to_model_point = lambda doc, point: [point[0], 0., -point[1]]

        def local(compiler, point):
            if abs(point[1]) > 1e-9:
                raise ProgramError('PROFILE_FRAME_MISMATCH', 'A profile point is outside its declared plane')
            return (point[0] / 1000., -point[2] / 1000., 0.)

        def finish(compiler, name, is3d=False):
            self.manager.InsertSketch(True)
            self.finished.append(name)
            return SimpleNamespace(Name=name)
        stack = [patch.object(surfaces, 'native', side_effect=lambda obj, name: obj),
                 patch.object(surfaces, 'typed', side_effect=lambda obj, name: obj),
                 patch.object(surfaces, 'create_select_data', side_effect=lambda doc, mark: SimpleNamespace(Mark=mark)),
                 patch.object(NativeCompiler, 'standard_plane', lambda compiler, which: self.top),
                 patch.object(NativeCompiler, 'local', local),
                 patch.object(NativeCompiler, 'finish_sketch', finish),
                 patch('solidworks_mcp.automation.shape_freeform._entities_off',
                       side_effect=lambda compiler: lambda: self.restored.append(True)),
                 patch.object(surfaces, '_delete', side_effect=lambda doc, feature: self.deleted.append(feature.Name) or True),
                 patch.object(surfaces, '_hide_features', side_effect=lambda doc, names: list(names))]
        for item in stack:
            item.start()
            self.addCleanup(item.stop)

    def test_a_closed_outline_with_an_arc_reads_its_regions_and_closes(self):
        self.manager.contours = [(True, 4)]
        with surfaces.sketch('Top', 'PROFILE') as s:
            s.polyline([(-10, 0, -5), (10, 0, -5), (10, 0, 5)])
            s.arc3((10, 0, 5), (0, 0, 15), (-10, 0, 5))
            s.line((-10, 0, 5), (-10, 0, -5))
        self.assertEqual(self.manager.calls, ['line', 'line', ('arc', 0., -15.), 'line'])
        self.assertEqual(s.result, {'ok': True, 'feature': 'PROFILE', 'regions': 1,
                                    'contours': [{'closed': True, 'segments': 4}], 'open_ends': [], 'entities': 4,
                                    'plane': 'Top', 'part_changed': True})
        self.assertEqual((self.restored, self.finished, self.manager.open), ([True], ['PROFILE'], False))

    def test_an_open_chain_names_its_open_ends_in_model_mm(self):
        self.manager.regions, self.manager.contours = 0, [(False, 2)]
        with surfaces.sketch('top', 'OPEN', hide=True) as s:
            s.polyline([(0, 0, 0), (10, 0, 0), (10, 0, 10)])
            s.centerline((20, 0, 0), (20, 0, 10))
        self.assertEqual(sorted(s.result['open_ends']), [[0., 0., 0.], [10., 0., 10.]])
        self.assertEqual(s.result['hidden'], ['OPEN'])

    def test_a_point_off_the_plane_deletes_the_sketch_and_raises(self):
        with self.assertRaises(ProgramError):
            with surfaces.sketch('Top', 'BAD') as s:
                s.line((0, 0, 0), (10, 0, 0))
                s.line((10, 0, 0), (10, 5, 0))
        self.assertEqual((self.deleted, self.restored, self.manager.open), (['BAD'], [True], False))
        self.assertIsNone(s.result)
        with self.assertRaisesRegex(RuntimeError, 'closed'):
            s.line((0, 0, 0), (1, 0, 0))

    def test_a_name_in_use_opens_no_sketch(self):
        self.doc.features['PROFILE'] = SimpleNamespace(Name='PROFILE')
        with self.assertRaisesRegex(ValueError, 'NAME_TAKEN'):
            with surfaces.sketch('Top', 'PROFILE'):
                pass
        self.assertFalse(self.manager.open)

    def test_offset_selects_the_drawn_segments_and_grows_outward(self):
        with surfaces.sketch('Top', 'RING') as s:
            square = s.polyline([(-10, 0, -5), (10, 0, -5), (10, 0, 5), (-10, 0, 5)], closed=True)
            s.centerline((0, 0, -20), (0, 0, 20))
            made = s.offset(2)
        self.assertEqual(self.manager.calls[-1], ('offset', 2., False, True, 1, 0, False))
        self.assertEqual([segment.marks for segment in square], [[0]] * 4)
        self.assertEqual(len(made), 1)
        self.assertEqual(s.result['entities'], 6)

    def test_an_offset_that_makes_nothing_raises(self):
        self.manager.offset_made = False
        with self.assertRaisesRegex(RuntimeError, 'no offset'):
            with surfaces.sketch('Top', 'RING') as s:
                s.polyline([(-10, 0, -5), (10, 0, -5), (10, 0, 5)], closed=True)
                s.offset(-20)
        self.assertEqual(self.deleted, ['RING'])


# ---------------------------------------------------------------------------------------------
# F3b: trim, extend, fill, replace and move on a fake part. The native calls, marks and enum values are the ones
# probed on SW2026 SP2.1 (12.12.2026); tests/live_surface_edits.py runs them on SolidWorks itself.
# ---------------------------------------------------------------------------------------------

SHEET, SOLID = 1, 0


class Body:
    """A body; a sheet lies in y = 0 inside rect (x0, x1, z0, z1)."""

    def __init__(self, name, kind=SHEET, rect=(-20., 20., -20., 20.), volume=0., faults=0, visible=True, box=None):
        self.Name, self.kind, self.rect, self.volume, self.faults, self.Visible = \
            name, kind, rect, volume, faults, visible
        self.box = box or {'min': [-20., 0., -20.], 'max': [20., 20., 20.]}
        self.selected = []

    @property
    def area(self):
        x0, x1, z0, z1 = self.rect
        return (x1 - x0) * (z1 - z0)

    def GetType(self):
        return self.kind

    def Select2(self, append, data):
        self.selected.append((append, data.Mark))
        return True

    def HideBody(self, hide):
        self.Visible = not hide

    def GetFaceCount(self):
        return getattr(self, 'faces', 6)


class Entity:
    """A face or an edge of a body; an edge also has its faces."""

    def __init__(self, body, adjacent=None):
        self.body, self.adjacent, self.selected = body, adjacent, []

    def GetBody(self):
        return self.body

    def GetTwoAdjacentFaces2(self):
        return self.adjacent

    def Select4(self, append, data):
        self.selected.append((append, data.Mark))
        return True


class Feature:
    def __init__(self, name, kind):
        self.Name, self.kind, self.selected = name, kind, []

    def GetTypeName2(self):
        return self.kind

    def Select2(self, append, mark):
        self.selected.append((append, mark))
        return True


class Part:
    """A fake part: bodies by name, features, a feature count and the native calls it received. self.next is what
    the next native call builds: (default feature name, change(part)) or None for no feature."""

    def __init__(self):
        self.bodies, self.features, self.count, self.calls, self.deleted = {}, {}, 10, [], []
        self.next, self.last = None, None
        self.FeatureManager = self

    def add(self, item):
        self.bodies[item.Name] = item
        return item

    def rename(self, old, new):
        item = self.bodies.pop(old)
        item.Name = new
        self.bodies[new] = item

    def GetFeatureCount(self):
        return self.count

    def ClearSelection2(self, flag):
        return True

    def _build(self):
        if self.next is None:
            return None
        default, change = self.next
        change(self)
        self.count += 1
        self.last = Feature(default, 'Made')
        self.features[default] = self.last
        return self.last

    def PreTrimSurface(self, *args):
        self.calls.append(('PreTrimSurface',) + args)
        return True

    def PostTrimSurface(self, sew):
        self.calls.append(('PostTrimSurface', sew))
        return self._build()

    def InsertExtendSurface(self, *args):
        self.calls.append(('InsertExtendSurface',) + args)
        self._build()

    def InsertFillSurface2(self, *args):
        self.calls.append(('InsertFillSurface2',) + args)
        return self._build()

    def InsertFeatureReplaceFace(self):
        self.calls.append(('InsertFeatureReplaceFace',))
        self._build()

    def InsertMoveFace3(self, *args):
        self.calls.append(('InsertMoveFace3',) + args)
        return self._build()

    def InsertSplitLineProject(self, *args):
        self.calls.append(('InsertSplitLineProject',) + args)
        return bool(self._build())


def nearest(item, point):
    """The point of a sheet rectangle (y = 0) nearest to point, and its distance."""
    x0, x1, z0, z1 = item.rect
    on = [min(max(point[0], x0), x1), 0., min(max(point[2], z0), z1)]
    return on, sum((a - b) ** 2 for a, b in zip(on, point)) ** .5


class EditCase(unittest.TestCase):
    def setUp(self):
        self.part = part = Part()
        self.picks = []

        def keep_names(before, doc=None):
            lost, new = sorted(set(before) - set(part.bodies)), sorted(set(part.bodies) - set(before))
            if len(lost) == 1 and len(new) == 1:
                part.rename(new[0], lost[0])
                return {'from': new[0], 'to': lost[0]}
            return None

        def rename_body(old, new, doc=None):
            part.rename(old, new)
            return {'name': new, 'refused': False}

        def rename_feature(item, name, doc=None):
            for key in [key for key, value in part.features.items() if value is item]:
                del part.features[key]
            item.Name = name
            part.features[name] = item
            return {'name': name}

        def body(name, kind='any', doc=None):
            found = part.bodies.get(name)
            return found if found is not None and (kind != 'sheet' or found.kind == SHEET) else None

        def delete(doc, feature):
            part.deleted.append(feature.Name)
            part.count -= 1
            return True

        def cast(obj, interface):
            wanted = {'IBody2': Body, 'IFeature': Feature}.get(interface)
            return obj if wanted is not None and isinstance(obj, wanted) else None

        module = 'solidworks_mcp.automation.build_helpers.'
        stack = [patch.object(surfaces, '_context', side_effect=lambda doc=None: (SimpleNamespace(), part)),
                 patch.object(surfaces, 'native', side_effect=lambda obj, name: obj),
                 patch.object(surfaces, 'typed', side_effect=lambda obj, name: obj),
                 patch.object(surfaces, 'cast', side_effect=cast),
                 patch.object(surfaces, 'create_select_data', side_effect=lambda doc, mark: SimpleNamespace(Mark=mark)),
                 patch.object(surfaces, 'select_by_id2', side_effect=lambda doc, *args, **kw: self.picks.append(
                     (args, kw)) and False),
                 patch.object(surfaces, 'error_code', return_value=(0, False)),
                 patch.object(surfaces, 'face_id', side_effect=lambda face, doc=None: id(face)),
                 patch.object(surfaces, '_delete', side_effect=delete),
                 patch.object(surfaces, '_nearest', side_effect=nearest),
                 patch(module + 'exists', side_effect=lambda name, doc=None: name in part.features),
                 patch(module + 'body', side_effect=body),
                 patch(module + 'feature', side_effect=lambda name, doc=None: part.features.get(name)),
                 patch(module + 'body_names_now', side_effect=lambda doc=None: set(part.bodies)),
                 patch(module + 'keep_body_names', side_effect=keep_names),
                 patch(module + 'rename_feature', side_effect=rename_feature),
                 patch(module + 'rename_body', side_effect=rename_body),
                 patch(module + 'last_feature', side_effect=lambda doc=None: part.last),
                 patch(module + 'area', side_effect=lambda item, doc=None: item.area),
                 patch(module + 'volume', side_effect=lambda item, doc=None: item.volume),
                 patch(module + 'faults', side_effect=lambda item, doc=None: item.faults),
                 patch(module + 'bbox', side_effect=lambda item, precise=False, doc=None: item.box)]
        for item in stack:
            item.start()
            self.addCleanup(item.stop)


class TrimTests(EditCase):
    def setUp(self):
        super().setUp()
        self.sheet = self.part.add(Body('SheetA'))
        self.tool = self.part.add(Body('SheetB', rect=(0., 0., -30., 30.)))

        def trim(part):
            # The half x >= 0 stays; SolidWorks names the body after the feature.
            part.bodies['SheetA'].rect = (0., 20., -20., 20.)
            part.rename('SheetA', 'Surface-Trim1')
        self.trim = trim

    def test_the_tool_has_mark_1_and_the_piece_is_picked_on_the_sheet(self):
        self.part.next = ('Surface-Trim1', self.trim)
        answer = surfaces.trim_surface('TRIM', 'SheetA', 'SheetB', keep=(10, 3, 0))
        self.assertTrue(answer['ok'], answer)
        self.assertEqual(self.tool.selected, [(False, 1)])
        self.assertEqual(self.part.calls, [('PreTrimSurface', False, False, False, False), ('PostTrimSurface', True)])
        # The point is moved onto the sheet (gap 3 mm) and picked in metres as a surface body.
        self.assertEqual(self.picks, [(('', 'SURFACEBODY', .01, 0., 0.), {'append': True, 'mark': 0})])
        self.assertEqual((answer['picked_mm'], answer['gap_mm']), ([10., 0., 0.], 3.))
        self.assertEqual((answer['feature'], answer['sheets']), ('TRIM', ['SheetA']))
        self.assertEqual(answer['name_kept'], {'from': 'Surface-Trim1', 'to': 'SheetA'})
        self.assertEqual(answer['measured']['before']['SheetA']['area_mm2'], 1600.)
        self.assertEqual(answer['measured']['after']['SheetA']['area_mm2'], 800.)

    def test_several_tools_trim_in_turn_and_a_failure_deletes_the_earlier_trims(self):
        # 6.46.0rc26: a mutual trim and a second tool in one trim made no feature on SW2026 (probes s1, s2).
        self.part.add(Body('SheetC', rect=(-30., 30., 5., 5.)))

        def second(part):
            part.bodies['SheetA'].rect = (0., 20., -20., 5.)
            part.rename('SheetA', 'Surface-Trim2')
        steps = [('Surface-Trim1', self.trim), ('Surface-Trim2', second)]

        def build():
            self.part.next = steps.pop(0) if steps else None
            return Part._build(self.part)
        self.part._build = build
        answer = surfaces.trim_surface('TRIM', 'SheetA', ['SheetB', 'SheetC'], keep=(10, 0, 0))
        self.assertTrue(answer['ok'], answer)
        self.assertEqual(answer['features'], ['TRIM', 'TRIM_2'])
        self.assertEqual(answer['measured']['after']['SheetA']['area_mm2'], 500.)
        self.assertEqual([call[0] for call in self.part.calls].count('PreTrimSurface'), 2)
        # The second tool fails: the first trim is deleted again.
        steps[:] = [('Surface-Trim3', lambda part: part.rename('SheetA', 'Surface-Trim3'))]
        self.part.bodies['SheetA'].rect = (-20., 20., -20., 20.)
        answer = surfaces.trim_surface('CUT', 'SheetA', ['SheetB', 'SheetC'], keep=(10, 0, 0))
        self.assertEqual((answer['ok'], answer['failed_tool'], answer['part_changed']), (False, 0, False))
        with self.assertRaises(ValueError):
            surfaces.trim_surface('CUT', 'SheetA', ['SheetB', 'SheetC'], remove=(10, 0, 0))

    def test_remove_drops_the_picked_piece(self):
        self.part.next = ('Surface-Trim1', self.trim)
        answer = surfaces.trim_surface('TRIM', 'SheetA', 'SheetB', remove=(-10, 0, 0))
        self.assertTrue(answer['ok'], answer)
        self.assertEqual(self.part.calls[0], ('PreTrimSurface', False, False, False, True))

    def test_a_result_without_the_kept_point_is_deleted_again(self):
        self.part.next = ('Surface-Trim1', self.trim)
        answer = surfaces.trim_surface('TRIM', 'SheetA', 'SheetB', keep=(-10, 0, 0))
        self.assertEqual((answer['ok'], answer['reason'], answer['part_changed']), (False, 'WRONG_PIECE', False))
        self.assertEqual(self.part.deleted, ['TRIM'])

    def test_no_trim_is_no_feature(self):
        answer = surfaces.trim_surface('TRIM', 'SheetA', 'SheetB', keep=(10, 0, 0))
        self.assertEqual((answer['ok'], answer['reason'], answer['part_changed']), (False, 'NO_FEATURE', False))

    def test_a_hidden_sheet_is_shown_for_the_trim_and_hidden_again(self):
        self.sheet.Visible = False
        shown = []
        self.part.next = ('Surface-Trim1', lambda part: shown.append(part.bodies['SheetA'].Visible) or self.trim(part))
        answer = surfaces.trim_surface('TRIM', 'SheetA', 'SheetB', keep=(10, 0, 0))
        self.assertTrue(answer['ok'], answer)
        self.assertEqual(shown, [True])
        self.assertFalse(self.sheet.Visible)
        self.assertTrue(answer['hidden_again'])

    def test_a_plane_or_a_sketch_is_a_tool_and_other_features_are_not(self):
        self.part.features['Front Plane'] = plane = Feature('Front Plane', 'RefPlane')
        self.part.features['Boss'] = Feature('Boss', 'Extrusion')
        self.part.next = ('Surface-Trim1', self.trim)
        self.assertTrue(surfaces.trim_surface('TRIM', 'SheetA', 'Front Plane', keep=(10, 0, 0))['ok'])
        self.assertEqual(plane.selected, [(False, 1)])
        with self.assertRaises(ValueError):
            surfaces.trim_surface('TRIM2', 'SheetA', 'Boss', keep=(10, 0, 0))

    def test_keep_or_remove_and_a_free_name(self):
        with self.assertRaises(ValueError):
            surfaces.trim_surface('TRIM', 'SheetA', 'SheetB')
        with self.assertRaises(ValueError):
            surfaces.trim_surface('TRIM', 'SheetA', 'SheetB', keep=(1, 0, 0), remove=(2, 0, 0))
        self.part.features['TRIM'] = Feature('TRIM', 'TrimRefSurface')
        answer = surfaces.trim_surface('TRIM', 'SheetA', 'SheetB', keep=(10, 0, 0))
        self.assertEqual(answer['reason'], 'NAME_TAKEN')
        self.assertEqual(self.part.calls, [])


class ExtendTests(EditCase):
    def setUp(self):
        super().setUp()
        self.sheet = self.part.add(Body('SheetA'))
        self.edge = Entity(self.sheet)

        def extend(part):
            part.bodies['SheetA'].rect = (-20., 25., -20., 20.)
            part.rename('SheetA', 'Surface-Extend1')
        self.extend = extend

    def test_an_edge_extends_by_distance_on_the_same_surface(self):
        self.part.next = ('Surface-Extend1', self.extend)
        answer = surfaces.extend_surface('EXT', [{'edge': self.edge}], 5)
        self.assertTrue(answer['ok'], answer)
        # swSurfaceExtendEndCondDistance = 0, metres; the edge selected with mark 0.
        self.assertEqual(self.part.calls, [('InsertExtendSurface', False, 0, .005)])
        self.assertEqual(self.edge.selected, [(False, 0)])
        self.assertEqual(answer['measured']['after']['SheetA']['area_mm2'], 1800.)
        self.assertEqual(answer['sheets'], ['SheetA'])

    def test_linear_and_the_checks(self):
        self.part.next = ('Surface-Extend1', self.extend)
        surfaces.extend_surface('EXT', [self.edge], 5, linear=True)
        self.assertEqual(self.part.calls[0][1], True)
        with self.assertRaises(ValueError):
            surfaces.extend_surface('EXT2', [self.edge], 0)
        other = Entity(self.part.add(Body('SheetC')))
        with self.assertRaises(ValueError):
            surfaces.extend_surface('EXT2', [self.edge, other], 5)
        with self.assertRaises(ValueError):
            surfaces.extend_surface('EXT2', ['an edge name'], 5)

    def test_a_sheet_that_did_not_grow_is_deleted_again(self):
        self.part.next = ('Surface-Extend1', lambda part: part.rename('SheetA', 'Surface-Extend1'))
        answer = surfaces.extend_surface('EXT', [self.edge], 5)
        self.assertEqual((answer['ok'], answer['reason'], answer['part_changed']), (False, 'NOTHING_EXTENDED', False))
        self.assertEqual(self.part.deleted, ['EXT'])

    def test_up_to_a_plane_or_a_point(self):
        # Probe s8 (6.46.0rc26): the end conditions 2 (up to surface) and 1 (up to point), the target on mark 1.
        plane = Feature('PX35', 'RefPlane')
        self.part.features['PX35'] = plane
        self.part.next = ('Surface-Extend1', self.extend)
        answer = surfaces.extend_surface('EXT', [self.edge], up_to='PX35')
        self.assertTrue(answer['ok'], answer)
        self.assertEqual(self.part.calls[-1], ('InsertExtendSurface', False, 2, 0.))
        self.assertEqual(plane.selected, [(True, 1)])
        picks = []
        self.part.Extension = SimpleNamespace(SelectByID2=lambda *args: picks.append(args) or True)
        self.part.next = ('Surface-Extend2', lambda part: None)
        surfaces.extend_surface('EXT2', [self.edge], up_to_point='Point1@PT28')
        self.assertEqual(self.part.calls[-1], ('InsertExtendSurface', False, 1, 0.))
        self.assertEqual(picks[0][:2] + picks[0][5:7], ('Point1@PT28', 'EXTSKETCHPOINT', True, 1))
        for arguments in ({}, {'distance': 5, 'up_to': 'PX35'}, {'up_to': 'PX35', 'up_to_point': 'P'}):
            with self.assertRaises(ValueError):
                surfaces.extend_surface('EXT3', [self.edge], **arguments)


class FillTests(EditCase):
    def setUp(self):
        super().setUp()
        self.sheet = self.part.add(Body('Holed', rect=(-20., 20., -20., 17.5)))
        face, self.other = Entity(self.sheet), Entity(self.part.add(Body('Other')))
        self.edges = [Entity(self.sheet, [face, None]) for _ in range(3)] + [Entity(self.sheet, [self.other, None])]

    def test_the_edges_and_contact_types_go_in_as_arrays(self):
        self.part.next = ('Surface-Fill1', lambda part: part.add(Body('Surface-Fill1', rect=(-5., 5., -5., 5.))))
        answer = surfaces.fill_surface('PATCH', self.edges, tangent_to=['Holed'])
        self.assertTrue(answer['ok'], answer)
        call = self.part.calls[0]
        self.assertEqual(call[:3], ('InsertFillSurface2', 1, 0))
        self.assertEqual(call[3].varianttype, pythoncom.VT_ARRAY | pythoncom.VT_DISPATCH)
        self.assertEqual(list(call[3].value), self.edges)
        # swContactType_e: tangent 1 next to a face of Holed, contact 0 elsewhere; no faces, no constraint curves.
        self.assertEqual(call[4].varianttype, pythoncom.VT_ARRAY | pythoncom.VT_I4)
        self.assertEqual(list(call[4].value), [1, 1, 1, 0])
        self.assertEqual(call[5:], (None, None))
        self.assertEqual(answer['contact'], {'tangent': 3, 'contact': 1})
        # A patch of its own is the sheet body of that name.
        self.assertEqual((answer['sheets'], answer['area_mm2']), (['PATCH'], 100.))
        self.assertEqual(self.edges[0].selected, [])

    def test_tangent_to_all_and_to_a_face(self):
        self.assertEqual(surfaces._contact(self.edges, 'all', self.part), [1, 1, 1, 1])
        self.assertEqual(surfaces._contact(self.edges, [self.other], self.part), [0, 0, 0, 1])
        with self.assertRaises(ValueError):
            surfaces._contact(self.edges, ['Missing'], self.part)

    def test_merge_and_solid_options(self):
        def merge(part):
            part.bodies['Holed'].rect = (-20., 20., -20., 20.)
            part.rename('Holed', 'Surface-Fill1')
        self.part.next = ('Surface-Fill1', merge)
        answer = surfaces.fill_surface('PATCH', self.edges, merge=True)
        self.assertEqual(self.part.calls[-1][2], 4)          # swMergeResult
        self.assertEqual((answer['sheets'], answer['bodies']), (['Holed'], []))

        def close(part):
            part.bodies['Holed'].kind, part.bodies['Holed'].volume = SOLID, 32000.
            part.rename('Holed', 'Surface-Fill2')
        self.part.next = ('Surface-Fill2', close)
        answer = surfaces.fill_surface('LID', self.edges, solid=True)
        self.assertEqual(self.part.calls[-1][2], 6)          # swMergeResult | swTryToFormSolid
        self.assertEqual((answer['ok'], answer['bodies']), (True, ['Holed']))
        self.assertEqual(answer['measured']['after']['Holed']['volume_mm3'], 32000.)

    def test_a_patch_that_does_not_close_the_sheet_is_not_a_solid(self):
        self.part.next = ('Surface-Fill1', lambda part: part.rename('Holed', 'Surface-Fill1'))
        answer = surfaces.fill_surface('LID', self.edges, solid=True)
        self.assertEqual((answer['ok'], answer['reason'], answer['part_changed']), (False, 'NOT_SOLID', False))
        self.assertEqual(self.part.deleted, ['LID'])


class ReplaceTests(EditCase):
    def setUp(self):
        super().setUp()
        self.box = self.part.add(Body('Box', kind=SOLID, volume=32000.))
        self.lid = self.part.add(Body('Lid', rect=(-30., 30., -30., 30.),
                                      box={'min': [-30., 25., -30.], 'max': [30., 25., 30.]}))
        self.top = Entity(self.box)

    def raise_top(self, reach_x=20.):
        def change(part):
            part.bodies['Box'].volume = 40000.
            part.bodies['Box'].box = {'min': [-20., 0., -20.], 'max': [reach_x, 25., 20.]}
            part.rename('Box', 'Replace Face1')
        return change

    def test_faces_mark_1_sheet_mark_2_and_the_sheet_hidden(self):
        self.part.next = ('Replace Face1', self.raise_top())
        answer = surfaces.replace_face('REP', [self.top], 'Lid')
        self.assertTrue(answer['ok'], answer)
        self.assertEqual((self.top.selected, self.lid.selected), ([(False, 1)], [(True, 2)]))
        self.assertEqual(self.part.calls, [('InsertFeatureReplaceFace',)])
        self.assertEqual(answer['measured']['after']['Box']['volume_mm3'], 40000.)
        self.assertEqual((answer['bodies'], answer['hidden'], self.lid.Visible), (['Box'], ['Lid'], False))

    def test_a_body_stretched_past_the_sheet_is_deleted_again(self):
        # SW2026: the top and a side replaced by one sheet stretched a 40 mm box to x = 130 without an error.
        self.part.next = ('Replace Face1', self.raise_top(reach_x=130.))
        answer = surfaces.replace_face('REP', [self.top], 'Lid')
        self.assertEqual((answer['ok'], answer['reason'], answer['part_changed']), (False, 'BODY_PAST_SHEET', False))
        self.assertEqual(answer['past_mm'], 100.)
        self.assertTrue(self.lid.Visible)

    def test_the_replacement_is_a_sheet(self):
        with self.assertRaises(ValueError):
            surfaces.replace_face('REP', [self.top], 'Box')


class MoveTests(EditCase):
    def setUp(self):
        super().setUp()
        self.box = self.part.add(Body('Box', kind=SOLID, volume=32000.))
        self.face = Entity(self.box)

        def grow(part):
            part.bodies['Box'].volume = 36000.
            part.rename('Box', 'Move Face1')
        self.part.next = ('Move Face1', grow)

    def test_an_offset_along_the_normals(self):
        answer = surfaces.move_face('MOVE', [self.face], distance=5)
        self.assertTrue(answer['ok'], answer)
        # swMoveFaceTypeOffset = 0, no reverse, no angle, metres, no triad, blind end.
        self.assertEqual(self.part.calls, [('InsertMoveFace3', 0, False, 0., .005, None, None, 0, 0.)])
        self.assertEqual(self.face.selected, [(False, 1)])
        self.assertEqual(answer['measured']['after']['Box']['volume_mm3'], 36000.)
        self.assertEqual(answer['name_kept'], {'from': 'Move Face1', 'to': 'Box'})

    def test_translate_and_rotate_go_in_as_triad_arrays(self):
        surfaces.move_face('UP', [self.face], translate=(0, 3, 0))
        call = self.part.calls[-1]
        self.assertEqual(call[:4] + call[6:], ('InsertMoveFace3', 1, False, 0., None, 0, 0.))
        self.assertAlmostEqual(call[4], .003)
        self.assertEqual(list(call[5].value), [0., .003, 0.])
        self.part.next = ('Move Face2', lambda part: None)
        surfaces.move_face('TURN', [self.face], rotate={'point': (60, 0, 0), 'angles': (0, 0, 10)})
        call = self.part.calls[-1]
        self.assertEqual(call[1], 2)
        self.assertIsNone(call[5])
        self.assertEqual([round(v, 6) for v in call[6].value], [.06, 0., 0., 0., 0., round(math.radians(10), 6)])

    def test_one_way_to_move(self):
        for arguments in ({}, {'distance': 1, 'translate': (1, 0, 0)}, {'distance': 0}, {'translate': (0, 0, 0)},
                          {'rotate': [0, 0, 10]}):
            with self.assertRaises(ValueError):
                surfaces.move_face('MOVE', [self.face], **arguments)

    def test_new_kernel_faults_are_deleted_again(self):
        def broken(part):
            part.bodies['Box'].faults = 2
        self.part.next = ('Move Face1', broken)
        answer = surfaces.move_face('MOVE', [self.face], distance=5)
        self.assertEqual((answer['ok'], answer['reason'], answer['part_changed']), (False, 'NEW_KERNEL_FAULTS', False))

    def test_no_feature(self):
        self.part.next = None
        answer = surfaces.move_face('MOVE', [self.face], distance=50)
        self.assertEqual((answer['ok'], answer['reason'], answer['part_changed']), (False, 'NO_FEATURE', False))

    def test_a_turn_about_an_edge_or_an_axis_selects_it_with_mark_4(self):
        # Probe s1/s9 (6.46.0rc26): marks 0, 2 and 16 made no feature; mark 4 turned the top of a 20 mm box by 10
        # degrees: +705.3079 mm3 = 20^3 tan(10) / 2.
        edge = Entity(self.box)
        answer = surfaces.move_face('TILT', [self.face], rotate={'about': {'edge': edge}, 'angle': 10})
        self.assertTrue(answer['ok'], answer)
        call = self.part.calls[-1]
        self.assertEqual(call[:3] + call[4:], ('InsertMoveFace3', 2, False, 0., None, None, 0, 0.))
        self.assertAlmostEqual(call[3], math.radians(10))
        self.assertEqual((self.face.selected, edge.selected), ([(False, 1)], [(True, 4)]))
        axis = Feature('Axis1', 'RefAxis')
        self.part.features['Axis1'] = axis
        self.part.next = ('Move Face2', lambda part: None)
        surfaces.move_face('TILT2', [self.face], rotate={'about': 'Axis1', 'angle': -5})
        self.assertEqual(axis.selected, [(True, 4)])
        for rotate in ({'about': 'Axis1'}, {'about': 'Axis1', 'angle': 0}, {'about': 'Axis1', 'angle': 5, 'x': 1}):
            with self.assertRaises(ValueError):
                surfaces.move_face('TILT3', [self.face], rotate=rotate)


class SplitLineTests(EditCase):
    """6.46.0rc46: split_line selects the sketch with mark 4 and the faces with mark 1 (the compiler's split_region,
    tests/live_colour_rules.py) and calls InsertSplitLineProject(False, False)."""

    def setUp(self):
        super().setUp()
        self.box = self.part.add(Body('Box', kind=SOLID, volume=24000.))
        self.top = Entity(self.box)
        self.sketch = self.part.features['LENS_SK'] = Feature('LENS_SK', 'ProfileFeature')

        def split(part):
            part.bodies['Box'].faces = 7
            part.rename('Box', 'Split Line1')
        self.part.next = ('Split Line1', split)

    def test_the_sketch_on_mark_4_and_the_faces_on_mark_1(self):
        answer = surfaces.split_line('LENS', 'LENS_SK', faces=[self.top])
        self.assertTrue(answer['ok'], answer)
        self.assertEqual(self.part.calls, [('InsertSplitLineProject', False, False)])
        self.assertEqual((self.sketch.selected, self.top.selected), ([(False, 4)], [(True, 1)]))
        self.assertEqual(answer['bodies'], {'Box': {'faces_before': 6, 'faces_after': 7}})
        self.assertEqual((answer['new_faces'], answer['faces_split'], answer['feature']), (1, 1, 'LENS'))
        self.assertEqual(answer['name_kept'], {'from': 'Split Line1', 'to': 'Box'})

    def test_a_split_without_new_faces_is_deleted_and_none_is_no_feature(self):
        self.part.next = ('Split Line1', lambda part: None)
        answer = surfaces.split_line('LENS', 'LENS_SK', faces=[self.top])
        self.assertEqual((answer['ok'], answer['reason'], self.part.deleted), (False, 'NOTHING_SPLIT', ['LENS']))
        self.part.next = None
        answer = surfaces.split_line('LENS2', 'LENS_SK', faces=[self.top])
        self.assertEqual((answer['ok'], answer['reason'], answer['part_changed']), (False, 'SPLIT_OUTSIDE_FACES', False))

    def test_a_body_gives_the_faces_rays_from_the_sketch_meet(self):
        casts = []

        def rays(origins, direction, bodies=None, faces=False, kind='solid', doc=None, mode='first'):
            casts.append((list(direction), faces, kind))
            return [{'face': self.top, 'face_id': 1}] * len(origins) if direction[1] < 0 else [None] * len(origins)
        with patch('solidworks_mcp.automation.script_helpers.ray_cast', side_effect=rays), \
                patch.object(surfaces, '_sketch_frame', return_value=([0., 25., 0.], [0., 1., 0.])), \
                patch.object(surfaces, '_sketch_samples', return_value=[[0., 25., 0.], [6., 25., 0.]]):
            answer = surfaces.split_line('LENS', 'LENS_SK', body='Box')
        self.assertTrue(answer['ok'], answer)
        self.assertEqual(casts, [([0., 1., 0.], True, 'any'), ([-0., -1., -0.], True, 'any')])
        self.assertEqual(self.top.selected, [(True, 1)])

    def test_faces_or_a_body_and_a_sketch(self):
        with self.assertRaisesRegex(ValueError, 'faces= .* or body='):
            surfaces.split_line('LENS', 'LENS_SK', faces=[self.top], body='Box')
        self.part.features['PLANE'] = Feature('PLANE', 'RefPlane')
        with self.assertRaisesRegex(ValueError, 'no sketch'):
            surfaces.split_line('LENS', 'PLANE', faces=[self.top])


class SkinFromRaysTests(EditCase):
    """6.46.0rc46: a skin over a cylinder R10 about Z seen from above (rays along -Y from y 50)."""

    def setUp(self):
        super().setUp()
        self.cylinder = self.part.add(Body('Cyl', kind=SOLID, volume=1.))
        self.made = {}

        def rays(origins, direction, bodies=None, faces=False, kind='solid', doc=None, mode='first'):
            hits = []
            for x, _, z in origins:
                if abs(x) >= 10 or getattr(self, 'hole', None) == (x, z):
                    hits.append(None)
                    continue
                y = math.sqrt(100 - x * x)
                hits.append({'point': [x, y, z], 'normal': [x / 10, y / 10, 0.], 'distance': 50 - y})
            return hits
        stack = [patch('solidworks_mcp.automation.script_helpers.ray_cast', side_effect=rays),
                 patch.object(surfaces, 'curves', side_effect=lambda items, hide=False, doc=None: self.made.update(
                     curves=dict(items), hide=hide) or {'ok': True, 'made': list(items), 'failed': {}}),
                 patch.object(surfaces, 'skin', side_effect=lambda name, curves, doc=None: self.made.update(
                     skin=(name, list(curves))) or {'ok': True, 'feature': name, 'sheets': [name], 'bodies': []}),
                 patch.object(surfaces, '_skin_fit', return_value={'grid_max_mm': 0.0, 'between_max_mm': 0.01})]
        for item in stack:
            item.start()
            self.addCleanup(item.stop)
        self.frame = {'origin': [0, 50, 0], 'u': [1, 0, 0], 'v': [0, 0, 1], 'direction': [0, -1, 0]}

    def test_rows_of_hits_moved_by_the_offset_make_the_curves_of_the_skin(self):
        answer = surfaces.skin_from_rays('Patch', 'Cyl', self.frame, [-6, 6, 0, 10], 3, offset=0.5)
        self.assertTrue(answer['ok'], answer)
        # v 0, 3, 6, 9 and the end of the box, 10.
        self.assertEqual((answer['rows'], answer['columns']), (5, 5))
        self.assertEqual(self.made['skin'], ('Patch', ['Patch_R00', 'Patch_R01', 'Patch_R02', 'Patch_R03', 'Patch_R04']))
        row = self.made['curves']['Patch_R01']
        self.assertEqual(len(row), 5)
        # x = 6: y = 8 on the cylinder, 0.5 further out along the normal (0.6, 0.8, 0).
        self.assertEqual([round(v, 6) for v in row[-1]], [6.3, 8.4, 3.0])
        self.assertTrue(self.made['hide'])
        self.assertEqual(answer['fit'], {'grid_max_mm': 0.0, 'between_max_mm': 0.01})

    def test_a_ray_that_misses_builds_nothing(self):
        self.hole = (3.0, 5.0)
        answer = surfaces.skin_from_rays('Patch', 'Cyl', self.frame, [-6, 6, 0, 10], [3, 5])
        self.assertEqual((answer['ok'], answer['reason'], answer['missed_uv']), (False, 'SKIN_RAYS_MISSED', [[3.0, 5.0]]))
        self.assertNotIn('curves', self.made)

    def test_the_grid_and_the_frame_are_checked(self):
        with self.assertRaisesRegex(ValueError, 'at most 2500'):
            surfaces.skin_from_rays('Patch', 'Cyl', self.frame, [-9, 9, 0, 100], 0.1)
        with self.assertRaisesRegex(ValueError, 'perpendicular'):
            surfaces.skin_from_rays('Patch', 'Cyl', {**self.frame, 'v': [1, 0, 1]}, [-6, 6, 0, 10], 3)
        with self.assertRaisesRegex(ValueError, 'three points along u'):
            surfaces.skin_from_rays('Patch', 'Cyl', self.frame, [0, 1, 0, 10], 3)


class MoveUpToTests(EditCase):
    """6.46.0rc46: a face moved up to a surface (probes f3a, f3c: a translation, end condition 4 or 5, target mark 8)."""

    def setUp(self):
        super().setUp()
        self.box = self.part.add(Body('Mover', kind=SOLID, volume=4000.))
        self.face = Entity(self.box)
        self.target = self.part.features['TARGET'] = Feature('TARGET', 'RefPlane')

        def lift(part):
            part.bodies['Mover'].volume = 6800.
            part.rename('Mover', 'Move Face1')
        self.part.next = ('Move Face1', lift)

    def test_a_plane_on_mark_8_and_end_condition_4(self):
        answer = surfaces.move_face('LIFT', [self.face], up_to='TARGET')
        self.assertTrue(answer['ok'], answer)
        call = self.part.calls[-1]
        self.assertEqual(call[:5] + call[6:], ('InsertMoveFace3', 1, False, 0., .001, None, 4, 0.))
        self.assertEqual(list(call[5].value), [0., .001, 0.])
        self.assertEqual((self.face.selected, self.target.selected), ([(False, 1)], [(True, 8)]))
        self.assertEqual((answer['up_to'], answer['measured']['after']['Mover']['volume_mm3']), ('TARGET', 6800.))
        self.assertEqual(answer['name_kept'], {'from': 'Move Face1', 'to': 'Mover'})

    def test_an_offset_is_end_condition_5_and_a_sheet_of_one_face_is_its_face(self):
        lid = self.part.add(Body('Lid'))
        lid_face = Entity(lid)
        lid.GetFaces = lambda: [lid_face]
        with patch.object(surfaces, 'wrap', side_effect=lambda obj: obj), \
                patch.object(surfaces, 'cast', side_effect=lambda obj, name: (
                    obj if (name == 'IBody2' and isinstance(obj, Body)) or (name == 'IFace2' and isinstance(obj, Entity))
                    else None)):
            answer = surfaces.move_face('LIFT', [self.face], up_to='Lid', offset=2)
        self.assertTrue(answer['ok'], answer)
        self.assertEqual(self.part.calls[-1][7:], (5, .002))
        self.assertEqual(lid_face.selected, [(True, 8)])

    def test_up_to_alone_and_offset_only_with_it(self):
        with self.assertRaises(ValueError):
            surfaces.move_face('LIFT', [self.face], up_to='TARGET', distance=2)
        with self.assertRaisesRegex(ValueError, 'offset goes with up_to'):
            surfaces.move_face('LIFT', [self.face], distance=2, offset=1)
        with self.assertRaisesRegex(ValueError, 'no reference plane and no sheet'):
            surfaces.move_face('LIFT', [self.face], up_to='NOPE')
        self.part.next = None
        answer = surfaces.move_face('LIFT', [self.face], up_to='TARGET')
        self.assertEqual((answer['ok'], answer['reason']), (False, 'NO_FEATURE'))


class DeleteFaceStateTests(EditCase):
    """6.45.0rc12: a box whose top face was deleted is a sheet; GetMassProperties of a sheet gave 4 800 000 mm3."""

    def setUp(self):
        super().setUp()
        self.box = self.part.add(Body('Box', kind=SOLID, volume=32000.))
        self.top = Entity(self.box)
        self.part.Extension = SimpleNamespace(InsertDeleteFace=lambda option: self.part.calls.append(
            ('InsertDeleteFace', option)) or self.part._build())
        listed = patch('solidworks_mcp.automation.build_helpers.bodies',
                       side_effect=lambda kind='solid', visible=None, doc=None: list(self.part.bodies.values()))
        listed.start()
        self.addCleanup(listed.stop)

    def test_a_solid_left_open_reports_its_area_not_a_volume(self):
        def delete(part):
            item = part.bodies['Box']
            item.kind, item.volume, item.rect = SHEET, 4.8e6, (0., 80., 0., 60.)
            part.rename('Box', 'DeleteFace1')
        self.part.next = ('DeleteFace1', delete)
        answer = surfaces.delete_face([self.top], mode='delete')
        self.assertTrue(answer['ok'], answer)
        self.assertEqual(self.part.calls, [('InsertDeleteFace', 0)])
        self.assertEqual(answer['bodies']['Box'], {'before': {'volume_mm3': 32000., 'faults': 0},
                                                   'after': {'area_mm2': 4800., 'faults': 0}})
        self.assertEqual((answer['became_sheet'], answer['name_kept']), (['Box'], {'from': 'DeleteFace1', 'to': 'Box'}))

    def test_a_patched_solid_stays_a_solid(self):
        def patch_top(part):
            part.bodies['Box'].volume = 31990.
        self.part.next = ('DeleteFace1', patch_top)
        answer = surfaces.delete_face([self.top], mode='patch')
        self.assertEqual(self.part.calls, [('InsertDeleteFace', 1)])
        self.assertEqual(answer['bodies']['Box']['after'], {'volume_mm3': 31990., 'faults': 0})
        self.assertNotIn('became_sheet', answer)


class SurfaceEditRegistryTests(unittest.TestCase):
    def test_the_helpers_and_their_feature_definitions_are_known(self):
        from solidworks_mcp.automation.script_helpers import DEFINITIONS
        for name in ('trim_surface', 'extend_surface', 'fill_surface', 'replace_face', 'move_face'):
            self.assertIn(name, surfaces.HELPERS)
        self.assertEqual({kind: DEFINITIONS[kind] for kind in ('TrimRefSurface', 'ExtendRefSurface', 'FillRefSurface',
                                                                'ReplaceFace', 'MoveFace')},
                         {'TrimRefSurface': 'ISurfaceTrimFeatureData', 'ExtendRefSurface': 'ISurfaceExtendFeatureData',
                          'FillRefSurface': 'IFillSurfaceFeatureData', 'ReplaceFace': 'IReplaceFaceFeatureData',
                          'MoveFace': 'IMoveFaceFeatureData'})

    def test_the_enum_values_match_the_type_library(self):
        from solidworks_mcp.automation.com_utils import get_constants_module, resolve_solidworks_constant
        if get_constants_module() is None:
            self.skipTest('swconst.tlb is not installed here')
        expected = {'swSurfaceExtendEndCondDistance': surfaces.EXTEND_BY_DISTANCE, 'swContact': surfaces.CONTACT,
                    'swTangent': surfaces.TANGENT, 'swTryToFormSolid': surfaces.FILL_TRY_SOLID,
                    'swMergeResult': surfaces.FILL_MERGE, 'swMoveFaceTypeOffset': surfaces.MOVE_OFFSET,
                    'swMoveFaceTypeTranslate': surfaces.MOVE_TRANSLATE, 'swMoveFaceTypeRotate': surfaces.MOVE_ROTATE,
                    'swEndCondBlind': surfaces.BLIND, 'swSurfaceExtendEndCondUpToPoint': surfaces.EXTEND_TO_POINT,
                    'swSurfaceExtendEndCondUpToSurface': surfaces.EXTEND_TO_SURFACE, 'swCurvature': surfaces.CURVATURE}
        self.assertEqual({name: resolve_solidworks_constant(name) for name in expected}, expected)


class FaceOnTests(unittest.TestCase):
    """6.46.0rc51: SelectByID2 finds a sheet at a point along the view direction only (probes t8, t9 of 13.12.2026: a
    sheet in the plane x = 0 trimmed in the Right view, not in the Front one), so the pick looks at it face-on."""

    def doc(self):
        view = SimpleNamespace(Orientation3='o', Translation3='t', Scale2=2.)
        calls = []
        doc = SimpleNamespace(ActiveView=view, ShowNamedView2=lambda name, view_id: calls.append(name),
                              ViewZoomtofit2=lambda: calls.append('fit'))
        return doc, view, calls

    def run_face_on(self, normal):
        doc, view, calls = self.doc()
        face = object()
        item = SimpleNamespace(GetFaces=lambda: [face])
        with patch.object(surfaces, 'native', side_effect=lambda obj, name: obj), \
                patch('solidworks_mcp.automation.com_helpers.closest_point', return_value=[0., 0., 10.]), \
                patch('solidworks_mcp.automation.surface_checks.curvature', return_value={'normal': normal}):
            restore = surfaces._face_on(doc, item, (0., 0., 10.))
            view.Orientation3, view.Translation3, view.Scale2 = 'turned', 'moved', 5.
            restore()
        return calls, view

    def test_the_view_nearest_to_the_normal_is_shown_and_put_back(self):
        calls, view = self.run_face_on([1., 0., 0.])
        self.assertEqual(calls, ['*Right', 'fit'])
        self.assertEqual((view.Orientation3, view.Translation3, view.Scale2), ('o', 't', 2.))
        self.assertEqual(self.run_face_on([0., -.9, .3])[0][0], '*Top')
        self.assertEqual(self.run_face_on([.2, .3, -.9])[0][0], '*Front')

    def test_without_a_view_nothing_turns(self):
        doc = SimpleNamespace(ActiveView=None)
        restore = surfaces._face_on(doc, SimpleNamespace(GetFaces=lambda: []), (0., 0., 0.))
        self.assertIsNone(restore())


class TrimFaceOnTests(EditCase):
    def test_the_piece_is_picked_in_the_turned_view_and_the_view_put_back_after_the_trim(self):
        self.part.add(Body('SheetA'))
        self.part.add(Body('SheetB', rect=(0., 0., -30., 30.)))

        def trim(part):
            part.bodies['SheetA'].rect = (0., 20., -20., 20.)
            part.rename('SheetA', 'Surface-Trim1')
        self.part.next = ('Surface-Trim1', trim)
        order = []

        def face_on(doc, item, point):
            order.append(('turn', item.Name, tuple(point)))
            return lambda: order.append(('back', len(self.picks), [call[0] for call in self.part.calls]))
        with patch.object(surfaces, '_face_on', side_effect=face_on):
            answer = surfaces.trim_surface('TRIM', 'SheetA', 'SheetB', keep=(10, 0, 0))
        self.assertTrue(answer['ok'], answer)
        self.assertEqual(order, [('turn', 'SheetA', (10., 0., 0.)),
                                 ('back', 1, ['PreTrimSurface', 'PostTrimSurface'])])


class TrimMutualTests(unittest.TestCase):
    """6.46.0rc51: a mutual trim made of standard trims (SolidWorks' own one keeps a fixed piece of every sheet through
    the API: probes t1-t4 of 13.12.2026)."""

    def setUp(self):
        self.sheets = {name: SimpleNamespace(Name=name, Visible=True, hidden=[]) for name in ('A', 'B')}
        for item in self.sheets.values():
            item.HideBody = (lambda flag, item=item: item.hidden.append(flag))
        self.copies = {}
        self.log = []
        self.features = []
        self.deleted = []
        self.names = set(self.sheets)
        # Distances: a point lies on its own sheet and on the result; areas follow the steps.
        self.on = {('A', (10., 0., 0.)): 0., ('B', (0., 0., 10.)): 0., ('MUT', (10., 0., 0.)): 0.,
                   ('MUT', (0., 0., 10.)): 0.}
        self.area = {'A': 1600., 'B': 1600.}
        self.counts = {'faces': {'A': 1, 'B': 1, 'MUT': 2}, 'edges': {'A': 4, 'B': 4, 'MUT': 7}}
        self.trim_answers = {}
        self.knit_answer = {'ok': True, 'feature': 'MUT'}

        def copy_body(label, name, doc=None):
            copy = SimpleNamespace(Name=name, Visible=False, hidden=[])
            copy.HideBody = lambda flag, copy=copy: copy.hidden.append(flag) or self.log.append(('hide', name, flag))
            self.copies[name] = copy
            self.names.add(name)
            feature = f'Body-Move/Copy{len(self.copies)}'
            self.features.append(feature)
            self.log.append(('copy', label, name))
            return {'ok': True, 'feature': feature, 'body': label}

        def trim_surface(name, sheet, tool, keep=None, doc=None):
            self.log.append(('trim', sheet, tool, tuple(keep)))
            answer = self.trim_answers.get(sheet, {'ok': True, 'feature': name})
            if answer.get('ok'):
                self.features.append(name)
                self.area[sheet] = 800.
            return answer

        def delete_bodies(names, doc=None):
            self.log.append(('delete', list(names)))
            self.names -= set(names)
            self.features.append('Body-Delete/Keep 1')
            return {'ok': True, 'feature': 'Body-Delete/Keep 1', 'deleted': list(names)}

        def knit(name, sheets, solid=True, doc=None):
            self.log.append(('knit', name, list(sheets), solid))
            if self.knit_answer.get('ok'):
                self.names -= set(sheets)
                self.names.add(name)
                self.features.append(name)
                self.area[name] = sum(self.area[sheet] for sheet in sheets)
            return dict(self.knit_answer)

        self.results_hidden = []

        def body(name, kind='any', doc=None):
            return self.sheets.get(name) or self.copies.get(name) or SimpleNamespace(
                Name=name, Visible=True, HideBody=lambda flag: self.results_hidden.append((name, flag)))

        def gap(item, point):
            return self.on.get((item.Name, tuple(point)), 30.)

        def state(item, doc):
            return {'area_mm2': self.area.get(item.Name, 0.), 'faults': 0}

        def delete(doc, feature):
            self.deleted.append(feature.Name)
            if feature.Name == 'MUT':
                self.names.discard('MUT')
                self.names.update(self.sheets)
            return True
        module = 'solidworks_mcp.automation.build_helpers.'
        stack = [patch.object(surfaces, '_context', side_effect=lambda doc=None: (SimpleNamespace(), SimpleNamespace())),
                 patch.object(surfaces, '_free', return_value=None),
                 patch.object(surfaces, '_sheet', side_effect=lambda sheet, doc: self.sheets[sheet]),
                 patch.object(surfaces, 'native', side_effect=lambda obj, name: obj),
                 patch.object(surfaces, 'trim_surface', side_effect=trim_surface),
                 patch.object(surfaces, 'knit', side_effect=knit),
                 patch.object(surfaces, '_gap', side_effect=gap),
                 patch.object(surfaces, '_state', side_effect=state),
                 patch.object(surfaces, '_count', side_effect=lambda item, member: self.counts[
                     'faces' if member == 'GetFaceCount' else 'edges'].get(item.Name, 4)),
                 patch.object(surfaces, '_delete', side_effect=delete),
                 patch(module + 'copy_body', side_effect=copy_body),
                 patch(module + 'delete_bodies', side_effect=delete_bodies),
                 patch(module + 'body', side_effect=body),
                 patch(module + 'body_names_now', side_effect=lambda doc=None: set(self.names)),
                 patch(module + 'feature', side_effect=lambda name, doc=None: SimpleNamespace(Name=name)
                       if name in self.features else None)]
        for item in stack:
            item.start()
            self.addCleanup(item.stop)

    def mutual(self, **kw):
        return surfaces.trim_mutual('MUT', ['A', 'B'], kw.pop('keep', [(10, 0, 0), (0, 0, 10)]), **kw)

    def test_each_sheet_is_trimmed_by_the_copies_of_the_others_with_its_own_copy_hidden(self):
        answer = self.mutual()
        self.assertTrue(answer['ok'], answer)
        steps = [entry for entry in self.log if entry[0] != 'hide']
        self.assertEqual(steps, [('copy', 'A', 'MUT_tool1'), ('copy', 'B', 'MUT_tool2'),
                                 ('trim', 'A', 'MUT_tool2', (10., 0., 0.)), ('trim', 'B', 'MUT_tool1', (0., 0., 10.)),
                                 ('delete', ['MUT_tool1', 'MUT_tool2']), ('knit', 'MUT', ['A', 'B'], False)])
        # A copy is shown after it is made, hidden while its own sheet is trimmed, shown again for the next trim.
        self.assertEqual(self.copies['MUT_tool1'].hidden, [False, True, False])
        self.assertEqual((answer['sheets'], answer['sewn'], answer['feature']), (['MUT'], True, 'MUT'))
        self.assertEqual(answer['measured']['edges'], {'MUT': 7})

    def test_without_sew_the_pieces_keep_their_names(self):
        self.on.update({('A', (10., 0., 0.)): 0., ('B', (0., 0., 10.)): 0.})
        answer = self.mutual(sew=False)
        self.assertTrue(answer['ok'], answer)
        self.assertEqual((answer['sheets'], answer['sewn']), (['A', 'B'], False))
        self.assertNotIn('knit', [entry[0] for entry in self.log])

    def test_a_failed_trim_deletes_what_was_made(self):
        self.trim_answers['B'] = {'ok': False, 'reason': 'NO_FEATURE'}
        answer = self.mutual()
        self.assertEqual((answer['ok'], answer['reason'], answer['failed_sheet']), (False, 'NO_FEATURE', 'B'))
        self.assertEqual(self.deleted, ['MUT_1', 'Body-Move/Copy2', 'Body-Move/Copy1'])
        self.assertFalse(answer['part_changed'])

    def test_a_result_without_a_kept_point_or_not_sewn_is_deleted_again(self):
        del self.on[('MUT', (0., 0., 10.))]
        answer = self.mutual()
        self.assertEqual((answer['ok'], answer['reason']), (False, 'WRONG_PIECE'))
        self.assertEqual(answer['points_on_result'], [True, False])
        self.deleted.clear()
        self.features.clear()
        self.copies.clear()
        self.area = {'A': 1600., 'B': 1600.}
        self.on[('MUT', (0., 0., 10.))] = 0.
        self.counts['edges']['MUT'] = 8
        answer = self.mutual()
        self.assertEqual((answer['ok'], answer['reason']), (False, 'NOT_SEWN'))
        self.assertEqual(self.deleted[0], 'MUT')

    def test_points_off_their_sheet_or_on_the_cut_are_refused_before_anything_is_made(self):
        answer = self.mutual(keep=[(10, 0, 0), (0, 0, 50)])
        self.assertEqual((answer['reason'], answer['sheet'], answer['part_changed']), ('POINT_OFF_SHEET', 'B', False))
        self.on[('A', (0., 0., 0.))] = 0.
        self.on[('B', (0., 0., 0.))] = 0.
        answer = self.mutual(keep=[(0, 0, 0), (0, 0, 10)])
        self.assertEqual((answer['reason'], answer['crossing']), ('POINT_ON_THE_CUT', ['B']))
        self.assertEqual(self.log, [])
        with self.assertRaises(ValueError):
            self.mutual(keep=[(10, 0, 0)])
        with self.assertRaises(ValueError):
            surfaces.trim_mutual('MUT', ['A'], [(10, 0, 0)])

    def test_a_name_in_use_is_refused(self):
        self.names.add('MUT_tool2')
        answer = self.mutual()
        self.assertEqual((answer['reason'], answer['names']), ('NAME_TAKEN', ['MUT_tool2']))
        self.assertEqual(self.log, [])

    def test_hidden_sheets_give_a_hidden_result(self):
        self.sheets['A'].Visible = False
        answer = self.mutual()
        self.assertTrue(answer['hidden_again'])
        self.assertEqual(self.results_hidden, [('MUT', True)])


if __name__ == '__main__':
    unittest.main()
