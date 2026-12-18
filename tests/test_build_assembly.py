"""The assembly helpers of execute_python on a fake assembly, without
SolidWorks (the native calls are the ones probed live on SW2026: AddComponents3, Select4 + FixComponent, Transform2
with IMathUtility.CreateTransform, GetBodies3 and copies moved by ApplyTransform)."""
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from solidworks_mcp.automation import build_assembly as helpers
from solidworks_mcp.automation.assembly_transforms import matrix16


def values(variant):
    return list(getattr(variant, 'value', variant))


class Component:
    def __init__(self, name, path, array=None, fixed=False, bodies=()):
        self.Name2, self.path = name, path
        self.Transform2 = SimpleNamespace(ArrayData=list(array or matrix16()))
        self.fixed, self.bodies, self.selected = fixed, list(bodies), 0
        self.Visible = 1

    def GetPathName(self):
        return self.path

    def IsFixed(self):
        return self.fixed

    def Select4(self, append, data, popup):
        self.selected += 1
        self.doc.selection = self
        return True

    def GetBodies3(self, kind, info):
        return (self.bodies, None)

    def GetSuppression2(self):
        return 2


class Assembly:
    def __init__(self, path, components=()):
        self.path, self.components, self.selection = path, list(components), None
        self.added_calls, self.rebuilds, self.solver = [], 0, None
        for item in self.components:
            item.doc = self
        self.SelectionManager = SimpleNamespace(CreateSelectData=lambda: 'select-data')

    def GetType(self):
        return 2

    def GetPathName(self):
        return self.path

    def GetComponents(self, top):
        return list(self.components)

    def GetComponentByName(self, name):
        return next((item for item in self.components if item.Name2 == name), None)

    def FirstFeature(self):
        return None

    def AddComponents3(self, names, transforms, systems):
        names, transforms = values(names), values(transforms)
        self.added_calls.append((names, transforms, values(systems)))
        made = []
        for index, path in enumerate(names):
            stem = os.path.splitext(os.path.basename(path))[0]
            count = sum(1 for item in self.components if item.path == path) + 1
            item = Component(f'{stem}-{count}', path, transforms[16 * index:16 * index + 16])
            item.doc = self
            self.components.append(item)
            made.append(item)
        return tuple(made)

    def FixComponent(self):
        self.selection.fixed = True

    def UnfixComponent(self):
        self.selection.fixed = False

    def ClearSelection2(self, all_):
        self.selection = None

    def EditRebuild3(self):
        self.rebuilds += 1
        if self.solver:
            self.solver()


class HelperCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        for name in ('block', 'pin'):
            open(os.path.join(self.folder, f'{name}.SLDPRT'), 'wb').close()
        self.doc = Assembly(os.path.join(self.folder, 'asm.SLDASM'))
        self.created = []
        app = SimpleNamespace(ActiveDoc=self.doc, GetMathUtility=lambda: SimpleNamespace(
            CreateTransform=lambda array: self.created.append(values(array)) or SimpleNamespace(
                ArrayData=values(array))))
        self.automation = SimpleNamespace(app=app)
        context = patch.object(helpers, '_context', side_effect=lambda doc=None: (self.automation,
                                                                                    doc or self.doc))
        context.start()
        self.addCleanup(context.stop)
        tree = patch('solidworks_mcp.automation.assembly_reading.tree_order', return_value=({}, []))
        tree.start()
        self.addCleanup(tree.stop)


class AddTests(HelperCase):
    def test_many_components_in_one_call_placed_and_fixed(self):
        answer = helpers.add_components([
            {'path': os.path.join(self.folder, 'block.SLDPRT')},
            {'path': 'pin.SLDPRT', 'at': [0, 5, 0], 'rotate': ('y', 30), 'fixed': False}])
        self.assertTrue(answer['ok'], answer)
        self.assertEqual(len(self.doc.added_calls), 1)
        names, transforms, systems = self.doc.added_calls[0]
        self.assertEqual(names, [os.path.join(self.folder, 'block.SLDPRT'), os.path.join(self.folder, 'pin.SLDPRT')])
        self.assertEqual(transforms, matrix16() + matrix16((0, 5, 0), ('y', 30)))
        self.assertEqual(systems, ['', ''])
        self.assertEqual([(item['component'], item['fixed'], item['placed']) for item in answer['components']],
                         [('block-1', True, True), ('pin-1', False, True)])
        self.assertEqual(answer['components'][1]['rotate'], [['y', 30.0]])
        self.assertEqual(answer['components'][1]['at'], [0.0, 5.0, 0.0])

    def test_one_component(self):
        answer = helpers.add_component(os.path.join(self.folder, 'pin.SLDPRT'), at=[1, 2, 3])
        self.assertEqual({key: answer[key] for key in ('ok', 'component', 'file', 'at', 'fixed', 'part_changed')},
                         {'ok': True, 'component': 'pin-1', 'file': 'pin.SLDPRT', 'at': [1.0, 2.0, 3.0],
                          'fixed': True, 'part_changed': True})

    def test_refusals_change_nothing(self):
        for item, reason in (({'path': os.path.join(self.folder, 'missing.SLDPRT')}, 'FILE_NOT_FOUND'),
                             ({'path': os.path.join(self.folder, 'notes.txt')}, 'NOT_A_MODEL'),
                             ({'path': 'pin.SLDPRT', 'at': [0, 0]}, 'INVALID_PLACEMENT'),
                             ({'path': 'pin.SLDPRT', 'rotate': ('q', 1)}, 'INVALID_PLACEMENT'),
                             ({'path': 'pin.SLDPRT', 'name': 'pin_a'}, 'INVALID_PLACEMENT')):
            with self.subTest(reason=reason, item=item):
                answer = helpers.add_components([{'path': os.path.join(self.folder, 'block.SLDPRT')}, item])
                self.assertEqual((answer['ok'], answer['reason'], answer['part_changed']), (False, reason, False))
        self.assertEqual(self.doc.added_calls, [])

    def test_a_relative_path_needs_a_saved_assembly(self):
        self.doc.path = ''
        answer = helpers.add_component('pin.SLDPRT')
        self.assertEqual(answer['reason'], 'INVALID_PLACEMENT')
        self.assertIn('saved assembly', answer['message'])

    def test_a_part_is_no_assembly(self):
        self.doc.GetType = lambda: 1
        with self.assertRaises(ValueError):
            helpers.add_component(os.path.join(self.folder, 'pin.SLDPRT'))


class MoveTests(HelperCase):
    def setUp(self):
        super().setUp()
        self.pin = Component('pin-1', os.path.join(self.folder, 'pin.SLDPRT'), matrix16((0, 5, 0), ('y', 30)))
        self.pin.doc = self.doc
        self.doc.components.append(self.pin)

    def test_transform_of(self):
        place = helpers.transform_of('pin-1')
        self.assertEqual((place['component'], place['at'], place['rotate'], place['fixed']),
                         ('pin-1', [0.0, 5.0, 0.0], [['y', 30.0]], False))

    def test_at_alone_keeps_the_rotation(self):
        answer = helpers.set_transform('pin-1', at=[0, -12, 0])
        self.assertTrue(answer['ok'], answer)
        self.assertEqual(self.created[-1][:9], matrix16(rotate=('y', 30))[:9])
        self.assertEqual((answer['at'], answer['rotate'], answer['moved_mm'], answer['turned_deg']),
                         ([0.0, -12.0, 0.0], [['y', 30.0]], 17.0, 0.0))
        self.assertEqual(self.doc.rebuilds, 1)

    def test_rotate_alone_keeps_the_position(self):
        answer = helpers.set_transform(self.pin, rotate=('y', 45))
        self.assertEqual((answer['at'], answer['rotate'], answer['turned_deg']), ([0.0, 5.0, 0.0], [['y', 45.0]],
                                                                                  15.0))

    def test_a_solver_that_puts_it_back(self):
        start = list(self.pin.Transform2.ArrayData)
        self.doc.solver = lambda: setattr(self.pin, 'Transform2', SimpleNamespace(ArrayData=start))
        answer = helpers.set_transform('pin-1', at=[9, 9, 9])
        self.assertEqual((answer['ok'], answer['reason'], answer['part_changed']), (False, 'PLACED_ELSEWHERE', False))
        self.assertEqual(answer['requested']['at'], [9.0, 9.0, 9.0])

    def test_fix_and_release(self):
        self.assertEqual(helpers.fix('pin-1'), {'ok': True, 'component': 'pin-1', 'fixed': True,
                                                'part_changed': True})
        self.assertEqual(helpers.fix('pin-1', False)['fixed'], False)
        self.assertEqual(self.pin.selected, 2)

    def test_unknown_component(self):
        self.assertIsNone(helpers.component('nope-1'))
        with self.assertRaises(ValueError):
            helpers.transform_of('nope-1')


class Copy:
    def __init__(self, box):
        self.box = box

    def GetBodyBox(self):
        return [v / 1000. for v in self.box]


class InterferenceTests(HelperCase):
    def setUp(self):
        super().setUp()
        for name, box in (('block-1', [-20, 0, -20, 20, 20, 20]), ('lid-1', [-20, 20, -20, 20, 25, 20]),
                          ('pin-1', [-3, 5, -3, 3, 35, 3]), ('far-1', [100, 0, 0, 110, 10, 10]),
                          ('empty-1', None)):
            item = Component(name, name + '.SLDPRT')
            item.box = box
            # H-03: a component with a box has a solid; empty-1 has none (unmeasured_components reads GetBodies3).
            item.bodies = [SimpleNamespace(name='Body')] if box else []
            item.doc = self.doc
            self.doc.components.append(item)
        copies = patch.object(helpers, '_placed_copies',
                              side_effect=lambda item, kind=0: [('Body', Copy(item.box))] if item.box else [])
        copies.start()
        self.addCleanup(copies.stop)
        evidence = {('block-1', 'lid-1'): {'relation': 'CONTACT_OR_NEAR', 'clearance_mm': 0.,
                                           'closest_points_mm': [[0, 20, 0], [0, 20, 0]]},
                    ('lid-1', 'pin-1'): {'relation': 'OVERLAP', 'intersection_volume_mm3': 132.104},
                    ('block-1', 'pin-1'): {'relation': 'SEPARATED', 'clearance_mm': .1,
                                           'closest_points_mm': [[0, 5, 2.9], [0, 5, 3.0]]}}
        names = {id(item.box): item.Name2 for item in self.doc.components if item.box}

        def measure(doc, a, b, query):
            key = tuple(sorted((names[id(a.box)], names[id(b.box)])))
            return {'errors': [], **evidence[key]}
        measured = patch('solidworks_mcp.automation.body_relations.measure_pair', side_effect=measure)
        measured.start()
        self.addCleanup(measured.stop)

    def test_pairs_culled_by_box_and_measured(self):
        answer = helpers.component_interference(self.automation, self.doc, min_clearance_mm=.2)
        self.assertEqual((answer['components'], answer['pairs'], answer['pruned_by_box'], answer['checked']),
                         (4, 6, 3, 3))
        # An overlap names its pairs of bodies.
        self.assertEqual(answer['overlaps'], [{'a': 'lid-1', 'b': 'pin-1', 'volume_mm3': 132.104,
                                               'bodies': [{'a_body': 'Body', 'b_body': 'Body', 'volume_mm3': 132.104}]}])
        self.assertEqual([(item['a'], item['b'], item['clearance_mm'], item.get('contact'))
                          for item in answer['too_close']],
                         [('block-1', 'lid-1', 0.0, True), ('block-1', 'pin-1', 0.1, None)])
        self.assertEqual(answer['without_bodies'], ['empty-1'])
        self.assertFalse(answer['passed'])
        # H-03: the component without bodies is named with its reason.
        self.assertEqual(answer['unmeasured_components'], [{'component': 'empty-1', 'reason': 'no_bodies'}])
        self.assertEqual(answer['reason'], 'UNMEASURED')

    def test_named_components_and_unknown_names(self):
        answer = helpers.component_interference(self.automation, self.doc, ['block-1', 'pin-1'])
        self.assertEqual((answer['components'], answer['overlaps'], answer['too_close']), (2, [], []))
        self.assertTrue(answer['passed'])
        with self.assertRaises(ValueError):
            helpers.component_interference(self.automation, self.doc, ['block-1', 'ghost-1'])

    def test_the_manager_agrees_or_not(self):
        def manager(doc, overlaps):
            return {'count': 1, 'items': [], 'agrees': [item['b'] for item in overlaps] == ['pin-1']}
        with patch.object(helpers, 'manager_interference', side_effect=manager):
            answer = helpers.component_interference(self.automation, self.doc, manager=True)
        self.assertTrue(answer['manager']['agrees'])

    def test_clearance_of_two_components(self):
        self.assertEqual(helpers.clearance('pin-1', 'block-1'),
                         {'a': 'pin-1', 'b': 'block-1', 'relation': 'SEPARATED', 'clearance_mm': .1,
                          'points_mm': [[0, 5, 2.9], [0, 5, 3.0]]})
        self.assertEqual(helpers.clearance('pin-1', 'lid-1')['overlap_mm3'], 132.104)
        self.assertEqual(helpers.clearance('pin-1', 'empty-1')['reason'], 'NO_BODIES')


class ManagerTests(unittest.TestCase):
    def test_agreement_with_the_body_copies(self):
        part = lambda name: SimpleNamespace(Name2=name)
        found = [SimpleNamespace(Components=[part('pin-1'), part('lid-1')], Volume=132.104e-9)]
        manager = SimpleNamespace(GetInterferenceCount=lambda: 1, GetInterferences=lambda: found, done=[])
        manager.Done = lambda: manager.done.append(True)
        doc = SimpleNamespace(InterferenceDetectionManager=manager)
        answer = helpers.manager_interference(doc, [{'a': 'lid-1', 'b': 'pin-1', 'volume_mm3': 132.104}])
        self.assertEqual(answer['items'], [{'components': ['lid-1', 'pin-1'], 'volume_mm3': 132.104}])
        self.assertTrue(answer['agrees'])
        self.assertEqual(manager.done, [True])
        self.assertFalse(helpers.manager_interference(doc, [])['agrees'])


class NamespaceTests(unittest.TestCase):
    def test_the_helpers_are_in_the_namespace_and_the_reference(self):
        from solidworks_mcp import server
        from solidworks_mcp.automation.shape_service import API
        names = server._namespace_names()
        for name in helpers.HELPERS:
            self.assertIn(name, names)
            self.assertIn(name + '(', API['assembly'])
        self.assertIn('interference(', API['assembly'])
        self.assertIn('model_api_lookup("assembly")', API['python'])


if __name__ == '__main__':
    unittest.main()
