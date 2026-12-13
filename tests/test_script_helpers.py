"""execute_python helpers of C1, C2 and C4 on fake COM objects, plus the changes block of a script."""
import math
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import pythoncom

from solidworks_mcp import server
from solidworks_mcp.automation import SolidWorksAutomation
from solidworks_mcp.automation import script_helpers as helpers


class SlabDoc:
    """A slab between z = -5 and z = 0 for x < 0 (body 0): rays along -Z enter at z = 0 and exit at z = -5."""

    def __init__(self):
        self.calls = []
        self._points = []
        self.Extension = SimpleNamespace(RayIntersections=self.ray_intersections)

    def ray_intersections(self, bodies, base, directions, options, radius, offset, precision):
        base, directions = list(base.value), list(directions.value)
        self.calls.append(len(base) // 3)
        values = []
        for ray in range(len(base) // 3):
            ox, oy, oz = base[3 * ray:3 * ray + 3]
            dx, dy, dz = directions[3 * ray:3 * ray + 3]
            if ox >= 0 or abs(dz) < 1e-9:
                continue
            for z, flags, nz in ((0.0, 16 | 1, 1.0), (-0.005, 32 | 1, -1.0)):
                t = (z - oz) / dz
                values += [0, ray, flags, ox + t * dx, oy + t * dy, z, 0.0, 0.0, nz]
        self._points = values
        return len(values) // 9

    @property
    def GetRayIntersectionsPoints(self):
        return self._points


class RayCase(unittest.TestCase):
    def setUp(self):
        self.doc = SlabDoc()
        body = SimpleNamespace(Name='Slab')
        automation = SimpleNamespace(_get_solid_bodies=lambda doc, include_hidden=True: [body],
                                     app=SimpleNamespace(ActiveDoc=self.doc))
        patcher = patch.object(helpers, '_context', side_effect=lambda doc=None: (automation, self.doc))
        patcher.start()
        self.addCleanup(patcher.stop)


class RayCastTests(RayCase):
    def test_the_first_hit_ahead_with_normal_and_body(self):
        hits = helpers.ray_cast([[-2, 3, 10], [4, 0, 10]], [0, 0, -1])
        first, miss = hits
        self.assertIsNone(miss)
        self.assertEqual((first['point'], first['distance'], first['kind']), ([-2.0, 3.0, 0.0], 10.0, 'enter'))
        self.assertEqual((first['normal'], first['body']), ([0.0, 0.0, 1.0], 'Slab'))

    def test_all_hits_nearest_first(self):
        hits = helpers.ray_cast([-1, 0, 10], [0, 0, -2], mode='all')[0]
        self.assertEqual([(hit['kind'], hit['distance']) for hit in hits], [('enter', 10.0), ('exit', 15.0)])

    def test_hits_behind_the_origin_do_not_count(self):
        self.assertEqual(helpers.ray_cast([-1, 0, -10], [0, 0, -1]), [None])

    def test_rays_go_in_batches_of_1000(self):
        origins = [[-1 - i * 1e-3, 0, 10] for i in range(2500)]
        hits = helpers.ray_cast(origins, [0, 0, -1])
        self.assertEqual(self.doc.calls, [1000, 1000, 500])
        self.assertTrue(all(hit is not None for hit in hits))
        self.assertAlmostEqual(hits[2499]['point'][0], -1 - 2.499, places=6)

    def test_bad_input_is_refused(self):
        for origins, directions in (([], [0, 0, 1]), ([[0, 0, 0]], [0, 0, 0]), ([[0, 0, 0]] * 2, [[0, 0, 1]] * 3)):
            with self.assertRaises(ValueError):
                helpers.ray_cast(origins, directions)


class HeightMapTests(RayCase):
    def test_a_grid_of_first_hits_with_misses(self):
        data = helpers.height_map([0, 0, 10], [1, 0, 0], [0, 1, 0], [-2, 2, 0, 1], 1, w=[0, 0, -1])
        self.assertEqual(data['shape'], [2, 5])
        self.assertEqual((data['hits'], data['misses']), (4, 6))
        self.assertEqual(data['distance_min_mm'], 10.0)
        row = data['distance'][0]
        self.assertTrue(math.isnan(row[2]) and row[0] == 10.0)
        self.assertEqual(int(data['body'][0][0]), 0)
        self.assertEqual(int(data['body'][0][4]), -1)

    def test_an_npz_file(self):
        import tempfile
        from pathlib import Path
        import numpy
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / 'relief.npz'
            summary = helpers.height_map([0, 0, 10], [1, 0, 0], [0, 1, 0], [-2, 0, 0, 0], 1, w=[0, 0, -1],
                                         out_path=str(target))
            self.assertNotIn('distance', summary)
            with numpy.load(target) as stored:
                self.assertEqual(stored['distance'].shape, (1, 3))
                self.assertEqual(list(stored['bodies']), ['Slab'])

    def test_the_grid_size_is_limited(self):
        with self.assertRaises(ValueError):
            helpers.height_map([0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 1000, 0, 1000], 1)


class TransformTests(unittest.TestCase):
    def test_points_through_the_sketch_transform(self):
        # Model to sketch: identity rotation, translation 10 mm along X.
        model_to_sketch = [1, 0, 0, 0, 1, 0, 0, 0, 1, 0.01, 0, 0, 1, 0, 0, 0]
        sketch_to_model = [1, 0, 0, 0, 1, 0, 0, 0, 1, -0.01, 0, 0, 1, 0, 0, 0]
        with patch.object(helpers, '_transform',
                          side_effect=lambda sketch, inverse=False: sketch_to_model if inverse else model_to_sketch):
            self.assertEqual(helpers.model_to_sketch('S', [5, 0, 0]), [15.0, 0.0, 0.0])
            self.assertEqual(helpers.sketch_to_model('S', [[15, 2], [0, 0, 0]]), [[5.0, 2.0, 0.0], [-10.0, 0.0, 0.0]])
        with self.assertRaises(ValueError):
            helpers._points([[1, 2, 3, 4]])


class BodyTests(unittest.TestCase):
    def setUp(self):
        self.bodies = {}
        self.features = {}
        self.doc = SimpleNamespace(ClearSelection2=lambda flag: True)
        automation = SimpleNamespace(_get_solid_bodies=lambda doc, include_hidden=True: list(self.bodies.values()),
                                     _find_feature=lambda doc, name: self.features.get(name),
                                     app=SimpleNamespace(ActiveDoc=self.doc))
        patcher = patch.object(helpers, '_context', side_effect=lambda doc=None: (automation, self.doc))
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = patch.object(helpers, 'create_select_data', side_effect=lambda doc, mark=0: SimpleNamespace(Mark=mark))
        patcher.start()
        self.addCleanup(patcher.stop)

    def body(self, name, reserved=(), own=()):
        """A body renamed as on SW2026: reserved names (carried by another body somewhere in the history) are
        always refused, own names (this body's earlier default names) until it has a name of its own."""
        type_ = type('Body', (), {'Select2': lambda self, append, data: self.selected.append(data.Mark) or True})
        real = type_()
        real.selected, real._name, real.named, real.tried = [], name, False, []
        self.bodies[name] = real

        def rename(value):
            real.tried.append(value)
            blocked = set(reserved) | (set() if real.named else set(own))
            if value not in blocked and value not in self.bodies:
                self.bodies.pop(real._name, None)
                real._name, real.named = value, True
                self.bodies[value] = real
        type(real).Name = property(lambda self: self._name, lambda self, v: rename(v))
        return real

    def test_a_name_reserved_by_another_body_is_refused_and_the_old_name_kept(self):
        glass = self.body('Glass', reserved=('GLASS_WS',))
        answer = helpers.rename_body('Glass', 'GLASS_WS')
        self.assertEqual((answer['refused'], answer['name']), (True, 'Glass'))
        self.assertIn('reserved', answer['reason'])
        self.assertNotIn('via', answer)
        self.assertEqual(sorted(self.bodies), ['Glass'])
        self.assertTrue(glass.tried[1].startswith('GLASS_WS__'), glass.tried)
        answer = helpers.rename_body('Glass', 'Windshield')
        self.assertEqual((answer['name'], answer['refused']), ('Windshield', False))

    def test_a_name_another_body_has_is_named_as_the_reason(self):
        a = self.body('A')
        self.body('B')
        self.assertIn('another body', helpers.rename_body('A', 'B')['reason'])
        self.assertEqual(a.tried, ['B'], 'no temporary name for a name another body has')

    def test_an_earlier_default_name_of_the_body_goes_through_a_name_of_its_own(self):
        # Measured on SW2026: NEWB made by the boss NEWB, cut by NEWCUT, is called NEWCUT and refuses NEWB;
        # after a name of its own (NEWB_2) NEWB is accepted. A feature name as such blocked nothing.
        body = self.body('NEWCUT', own=('NEWB',))
        answer = helpers.rename_body('NEWCUT', 'NEWB')
        self.assertEqual((answer['name'], answer['refused']), ('NEWB', False))
        self.assertTrue(answer['via'].startswith('NEWB__'), answer)
        self.assertEqual(body.tried, ['NEWB', answer['via'], 'NEWB'])
        self.assertEqual(sorted(self.bodies), ['NEWB'])

    def test_combine_refuses_before_anything_changes(self):
        self.body('A')
        self.body('B')
        manager = SimpleNamespace(InsertCombineFeature=lambda *args: self.fail('no native combine'))
        self.doc.FeatureManager = manager
        with patch.object(helpers, 'combine_check', return_value={'reason': 'NO_OVERLAP', 'groups': [['A'], ['B']]}):
            answer = helpers.combine('add', ['A', 'B'])
        self.assertEqual((answer['ok'], answer['reason'], answer['part_changed']), (False, 'NO_OVERLAP', False))

    def test_combine_failed_names_the_causes_seen_on_the_car_body(self):
        # The old hint ("the bodies may only touch") hid a tool outline on a split line (error 1058).
        self.body('A')
        self.body('B')
        self.doc.FeatureManager = SimpleNamespace(InsertCombineFeature=lambda *args: None)
        answer = helpers.combine('intersect', ['A', 'B'], check=False)
        self.assertEqual((answer['ok'], answer['reason'], answer['part_changed']), (False, 'COMBINE_FAILED', False))
        self.assertIn('inset the tool by 0.03 mm', answer['hint'])
        self.assertIn('IBody2.Operations2', answer['hint'])

    def test_subtract_selects_the_main_body_with_mark_1(self):
        main, tool = self.body('Main'), self.body('Tool')
        calls = []

        def insert(code, main_body, tools):
            calls.append((code, main_body, tools))
            self.bodies.pop('Tool')
            return SimpleNamespace(Name='Combine1', GetErrorCode2=lambda: (0, False))
        self.doc.FeatureManager = SimpleNamespace(InsertCombineFeature=insert)
        answer = helpers.combine('subtract', ['Main', 'Tool'], check=False)
        self.assertEqual((main.selected, tool.selected), ([1], [2]))
        self.assertEqual(calls[0][1:], (None, None))
        self.assertEqual((answer['ok'], answer['bodies_out'], answer['consumed']), (True, ['Main'], ['Tool']))

    def test_add_selects_every_body_with_mark_2_and_renames_the_result(self):
        a, b = self.body('A'), self.body('B')

        def insert(code, main_body, tools):
            self.bodies.clear()
            self.body('Combine1')
            return SimpleNamespace(Name='Combine1', GetErrorCode2=lambda: (0, False))
        self.doc.FeatureManager = SimpleNamespace(InsertCombineFeature=insert)
        answer = helpers.combine('add', ['A', 'B'], name='Glass', check=False)
        self.assertEqual((a.selected, b.selected), ([2], [2]))
        self.assertEqual(answer['bodies_out'], ['Glass'])
        self.assertEqual(sorted(answer['consumed']), ['A', 'B'])

    def test_unknown_operations_are_refused(self):
        with self.assertRaises(ValueError):
            helpers.combine('union', ['A', 'B'])


class ChangesTests(unittest.TestCase):
    def state(self, count, **bodies):
        return ('D:/p.SLDPRT', count, {name: value for name, value in bodies.items()})

    def test_bodies_added_removed_and_renamed(self):
        before = self.state(10, A=(6, (0, 0, 0, 1, 1, 1)), B=(6, (2, 0, 0, 3, 1, 1)), C=(8, (5, 0, 0, 6, 1, 1)))
        after = self.state(12, B=(6, (2, 0, 0, 3, 1, 1)), Glass=(6, (0, 0, 0, 1, 1, 1)), D=(4, (9, 9, 9, 10, 10, 10)),
                           C=(9, (5, 0, 0, 6, 1, 2)))
        changes = server._tree_changes(before, after)
        self.assertEqual(changes['bodies_renamed'], [{'from': 'A', 'to': 'Glass'}])
        self.assertEqual(changes['bodies_added'], ['D'])
        self.assertNotIn('bodies_removed', changes)
        self.assertEqual(changes['bodies_changed'], ['C'])
        self.assertEqual(changes['features'], {'before': 10, 'after': 12})

    def test_nothing_changed_or_another_document_gives_none(self):
        state = self.state(3, A=(6, (0, 0, 0, 1, 1, 1)))
        self.assertIsNone(server._tree_changes(state, state))
        self.assertIsNone(server._tree_changes(state, ('D:/other.SLDPRT',) + state[1:]))
        self.assertIsNone(server._tree_changes(None, state))


RPC_E_DISCONNECTED = -2147417848


class FakeOle:
    """QueryInterface as pywin32 answers it for SolidWorks objects (measured on SW2026).

    There is no Python wrapper for SolidWorks IIDs, so the IID alone raises TypeError even for an
    interface the object has; with IID_IDispatch it answers with the dispatch of that interface.
    Unknown IIDs give E_NOINTERFACE.
    """

    def __init__(self, *iids, name=None, hresult=helpers.E_NOINTERFACE, **members):
        self.iids, self.name, self.hresult, self.members, self.calls = set(iids), name, hresult, members, []

    def QueryInterface(self, iid, use_iid=None):
        self.calls.append((iid, use_iid))
        if iid not in self.iids:
            raise pythoncom.com_error(self.hresult, 'No such interface supported', None, None)
        if use_iid is None:
            raise TypeError('There is no interface object registered that supports this IID')
        return SimpleNamespace(iid=iid, owner=self.name, members=self.members.get(iid, {}))


def fake_module(calls):
    """makepy classes that record which interface a call went through (the dispatch they were given)."""
    def interface(name):
        class Typed:
            CLSID = name

            def __init__(self, dispatch):
                self.dispatch = dispatch
                for member, value in dispatch.members.items():
                    setattr(self, member, value)

            def _record(self, method, append, data):
                calls.append((self.dispatch.owner, self.dispatch.iid, method, append, data))
                return True

            def Select2(self, append, data):
                return self._record('Select2', append, data)

            def Select4(self, append, data):
                return self._record('Select4', append, data)
        Typed.__name__ = name
        return Typed
    names = ('IFeature', 'IBody2', 'ISketchSegment', 'ISketchPoint', 'IEntity', 'ISketch', 'ISketchSpline')
    return SimpleNamespace(**{name: interface(name) for name in names})


class CastTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        patcher = patch.object(helpers, 'get_typed_module', return_value=fake_module(self.calls))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_an_implemented_interface_is_asked_for_as_idispatch(self):
        point = SimpleNamespace(_oleobj_=FakeOle('ISketchPoint'))
        self.assertTrue(helpers.supports(point, 'ISketchPoint'))
        self.assertFalse(helpers.supports(point, 'IFeature'))
        self.assertEqual(point._oleobj_.calls, [('ISketchPoint', pythoncom.IID_IDispatch),
                                                ('IFeature', pythoncom.IID_IDispatch)])

    def test_objects_without_com_and_unknown_interfaces_are_not_supported(self):
        self.assertFalse(helpers.supports(SimpleNamespace(), 'IFeature'))
        self.assertFalse(helpers.supports(None, 'IFeature'))
        self.assertIsNone(helpers.cast(SimpleNamespace(_oleobj_=FakeOle('IFeature')), 'INoSuchInterface'))

    def test_a_lost_solidworks_is_raised_not_read_as_a_wrong_type(self):
        lost = SimpleNamespace(_oleobj_=FakeOle(hresult=RPC_E_DISCONNECTED))
        with self.assertRaises(pythoncom.com_error):
            helpers.supports(lost, 'IFeature')

    def test_a_sketch_that_is_also_a_feature_is_used_as_the_sketch(self):
        # SW2026: a sketch answers QueryInterface for IFeature too; ISketch must win.
        sketch = SimpleNamespace(_oleobj_=FakeOle('ISketch', 'IFeature', name='sketch'))
        found = helpers.as_sketch(sketch)
        self.assertEqual((type(found).__name__, found.dispatch.iid), ('ISketch', 'ISketch'))
        # A feature object that is not its sketch gives the sketch through GetSpecificFeature2.
        inner = SimpleNamespace(_oleobj_=FakeOle('ISketch', name='inner'))
        feature = SimpleNamespace(_oleobj_=FakeOle('IFeature', name='feature',
                                                   IFeature={'GetSpecificFeature2': lambda: inner}))
        self.assertEqual(helpers.as_sketch(feature).dispatch.owner, 'inner')
        with self.assertRaises(TypeError):
            helpers.as_sketch(SimpleNamespace(_oleobj_=FakeOle('IBody2')))

    def test_select_marks_every_kind_through_its_own_interface(self):
        cleared = []
        doc = SimpleNamespace(ClearSelection2=cleared.append)
        items = [SimpleNamespace(_oleobj_=FakeOle('ISketchPoint', name='point')),
                 SimpleNamespace(_oleobj_=FakeOle('IEntity', name='face')),
                 SimpleNamespace(_oleobj_=FakeOle('ISketch', 'IFeature', name='sketch')),
                 SimpleNamespace(_oleobj_=FakeOle('IBody2', name='body')),
                 SimpleNamespace(_oleobj_=FakeOle('ISketchSegment', 'IEntity', name='line'))]
        with patch.object(helpers, '_context', return_value=(None, doc)), \
                patch.object(helpers, 'create_select_data', side_effect=lambda doc, mark: ('data', mark)):
            count = helpers.select(items, mark=2, doc=doc)
            with self.assertRaises(TypeError):
                helpers.select(SimpleNamespace(_oleobj_=FakeOle(name='plain')), append=True, doc=doc)
        self.assertEqual(count, 5)
        self.assertEqual(cleared, [True])
        self.assertEqual(self.calls, [('point', 'ISketchPoint', 'Select4', True, ('data', 2)),
                                      ('face', 'IEntity', 'Select4', True, ('data', 2)),
                                      ('sketch', 'IFeature', 'Select2', True, 2),
                                      ('body', 'IBody2', 'Select2', True, ('data', 2)),
                                      ('line', 'ISketchSegment', 'Select4', True, ('data', 2))])


class ProbeRaysTests(unittest.TestCase):
    def setUp(self):
        self.automation = SolidWorksAutomation()
        patcher = patch.object(self.automation, 'get_active_doc', return_value=(SimpleNamespace(), None))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_faces_go_through_ray_intersections_with_normals(self):
        hit = {'point': [1.0, 2.0, 0.0], 'distance': 10.0, 'normal': [0.0, 0.0, 1.0], 'body': 'Slab', 'kind': 'enter',
               'face': None, 'face_id': 'abc123'}
        with patch.object(helpers, 'ray_cast', return_value=[hit, None]) as cast:
            answer = self.automation.probe_rays([{'origin': [1, 2, 10], 'direction': [0, 0, -1]},
                                                 {'origin': [9, 9, 10], 'direction': [0, 0, -1]}], unit='mm')
        data = answer['data']
        self.assertEqual((data['method'], data['hits'], data['total']), ('RayIntersections', 1, 2))
        first = data['results'][0]
        self.assertEqual((first['point'], first['distance'], first['normal'], first['face_id'], first['body_name']),
                         ([1.0, 2.0, 0.0], 10.0, [0.0, 0.0, 1.0], 'abc123', 'Slab'))
        self.assertFalse(data['results'][1]['hit'])
        self.assertTrue(cast.call_args.kwargs['faces'])

    def test_edges_and_a_part_without_solid_bodies_probe_ray_by_ray(self):
        with patch.object(helpers, 'ray_cast', side_effect=ValueError('No visible solid body')), \
                patch.object(self.automation, '_probe_single_ray', return_value=None) as single:
            answer = self.automation.probe_rays([{'origin': [0, 0, 10], 'direction': [0, 0, -1]}], unit='mm')
            self.automation.probe_rays([{'origin': [0, 0, 10], 'direction': [0, 0, -1]}], sel_type='edge', unit='mm')
        self.assertNotIn('method', answer['data'])
        self.assertEqual(single.call_count, 2)


if __name__ == '__main__':
    unittest.main()
