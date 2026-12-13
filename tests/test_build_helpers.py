"""Script helpers for a part without a shape program."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from solidworks_mcp import server
from solidworks_mcp.automation import build_helpers as build, script_helpers as helpers


class Feature:
    def __init__(self, name, kind='Sketch'):
        self.Name, self.kind, self.selected = name, kind, []

    def GetTypeName2(self):
        return self.kind

    def Select2(self, append, mark):
        self.selected.append(mark)
        return True


class Body:
    def __init__(self, name, volume_m3=1e-6, faces=6, box_mm=(0, 0, 0, 10, 10, 10), visible=True):
        self.Name, self.volume, self.faces, self.box, self.Visible = name, volume_m3, faces, box_mm, visible
        self.selected = []

    def GetMassProperties(self, density):
        return (0, 0, 0, self.volume, 6e-4, 0)

    def GetBodyBox(self):
        return [v / 1000. for v in self.box]

    def GetFaceCount(self):
        return self.faces

    def Check3(self):
        return SimpleNamespace(Count=2)

    def Select2(self, append, data):
        self.selected.append(data.Mark)
        return True


class Doc:
    def __init__(self):
        self.features = {}
        self.solids, self.sheets = [], []
        self.last = None
        self.suppressed = []
        self.rollback = []
        self.Extension = SimpleNamespace(GetLastFeatureAdded=lambda: self.last)
        self.FeatureManager = SimpleNamespace(InsertMoveCopyBody2=self.move_copy, InsertDeleteBody2=self.delete_body,
                                              EditRollback=lambda where, feature: self.rollback.append(
                                                  (where, feature)) or True)
        self.moved = []

    def GetType(self):
        return 1

    def FeatureByName(self, name):
        return self.features.get(name)

    def GetBodies2(self, kind, visible_only):
        items = self.solids if kind == 0 else self.sheets
        return [item for item in items if item.Visible or not visible_only]

    def ClearSelection2(self, flag):
        return True

    def EditSuppress2(self):
        self.suppressed.append('suppress')
        return True

    def EditUnsuppress2(self):
        self.suppressed.append('unsuppress')
        return True

    def move_copy(self, *args):
        self.moved.append(args)
        if args[10]:
            self.solids.append(Body('Body-Move/Copy1'))
        return Feature('Body-Move/Copy1', 'MoveCopyBody')

    def delete_body(self, keep):
        removed = [item for item in self.solids if item.selected]
        for item in removed:
            self.solids.remove(item)
        return Feature('Body-Delete/Keep1', 'BodyDelete')


def identity(obj, *args):
    return obj


class HelperCase(unittest.TestCase):
    def setUp(self):
        self.doc = Doc()
        automation = SimpleNamespace(_get_solid_bodies=lambda doc, include_hidden=True: list(self.doc.solids))
        stack = [patch.object(build, '_context', side_effect=lambda doc=None: (automation, self.doc)),
                 patch.object(helpers, '_context', side_effect=lambda doc=None: (automation, self.doc)),
                 patch.object(build, 'typed', side_effect=identity),
                 patch.object(helpers, 'typed', side_effect=identity),
                 patch.object(build, 'native', side_effect=identity),
                 patch.object(build, 'create_select_data', side_effect=lambda doc, mark=0: SimpleNamespace(Mark=mark)),
                 patch.object(build, 'error_code', return_value=(0, False))]
        for item in stack:
            item.start()
            self.addCleanup(item.stop)


class FeatureTests(HelperCase):
    def test_a_feature_is_found_by_name_without_a_walk(self):
        self.doc.features['PL_CHROME_L'] = Feature('PL_CHROME_L', 'RefPlane')
        self.assertEqual(build.feature('PL_CHROME_L').Name, 'PL_CHROME_L')
        self.assertIsNone(build.feature('NOPE'))
        self.assertTrue(build.exists('PL_CHROME_L'))
        self.assertFalse(build.exists('NOPE'))

    def test_the_last_feature_is_renamed_and_read_back(self):
        self.doc.last = Feature('Boss-Extrude7')
        self.assertEqual(build.rename_last('LID_BOSS'), {'name': 'LID_BOSS', 'previous': 'Boss-Extrude7',
                                                         'requested': 'LID_BOSS', 'refused': False})

    def test_a_taken_name_is_refused(self):
        self.doc.features['LID'] = Feature('LID')
        self.doc.last = Feature('Boss-Extrude7')
        answer = build.rename_last('LID')
        self.assertEqual((answer['refused'], answer['reason']), (True, 'NAME_TAKEN'))


class BodyTests(HelperCase):
    def test_bodies_by_kind_and_visibility(self):
        self.doc.solids = [Body('BODY'), Body('Hidden', visible=False)]
        self.doc.sheets = [Body('Skin')]
        self.assertEqual([b.Name for b in build.bodies()], ['BODY', 'Hidden'])
        self.assertEqual([b.Name for b in build.bodies('any', visible=True)], ['BODY', 'Skin'])
        self.assertEqual([b.Name for b in build.bodies('solid', visible=False)], ['Hidden'])
        self.assertEqual(build.body('Skin').Name, 'Skin')
        self.assertIsNone(build.body('Nope'))

    def test_measures_in_mm(self):
        self.doc.solids = [Body('BODY', volume_m3=2e-6, box_mm=(-5, 0, 1, 5, 2, 3))]
        self.assertAlmostEqual(build.volume('BODY'), 2000.)
        self.assertEqual(build.bbox('BODY'), {'min': [-5., 0., 1.], 'max': [5., 2., 3.]})
        self.assertEqual(build.faults('BODY'), 2)

    def test_as_body_finds_a_sheet_by_name(self):
        self.doc.sheets = [Body('Skin')]
        self.assertEqual(helpers.as_body('Skin').Name, 'Skin')

    def test_a_copy_gets_its_name(self):
        self.doc.solids = [Body('BODY')]
        with patch.object(build, 'rename_body', side_effect=lambda body, name, doc=None: {'name': name}) as rename:
            answer = build.copy_body('BODY', 'BODY_COPY', translate=(10, 0, 0))
        self.assertTrue(answer['ok'], answer)
        self.assertEqual(answer['bodies_added'], ['Body-Move/Copy1'])
        self.assertEqual(rename.call_args.args[:2], ('Body-Move/Copy1', 'BODY_COPY'))
        self.assertEqual(answer['result_body'], 'BODY_COPY')
        self.assertAlmostEqual(self.doc.moved[0][0], .01)
        self.assertTrue(self.doc.moved[0][10])

    def test_a_copy_under_a_taken_name_is_refused_first(self):
        self.doc.solids = [Body('BODY'), Body('BODY_COPY')]
        answer = build.copy_body('BODY', 'BODY_COPY')
        self.assertEqual((answer['ok'], answer['reason'], answer['part_changed']), (False, 'NAME_TAKEN', False))
        self.assertEqual(self.doc.moved, [])

    def test_bodies_are_deleted_by_one_feature(self):
        self.doc.solids = [Body('A'), Body('B'), Body('C')]
        answer = build.delete_bodies(['A', 'B'])
        self.assertEqual((answer['ok'], answer['deleted']), (True, ['A', 'B']))


class TreeTests(HelperCase):
    def test_features_are_suppressed_and_missing_ones_named(self):
        self.doc.features['Fillet3'] = Feature('Fillet3', 'Fillet')
        off = set()
        self.doc.EditSuppress2 = lambda: (off.add('Fillet3'), self.doc.suppressed.append('suppress')) and True
        self.doc.EditUnsuppress2 = lambda: (off.discard('Fillet3'), self.doc.suppressed.append('unsuppress')) and True

        def walk(automation, doc, members=(), include_sub=False):
            return [SimpleNamespace(name='Fillet3', type='Fillet', parent=None,
                                    values={'IsSuppressed': 'Fillet3' in off})]
        with patch.object(build, '_tree', side_effect=walk), patch.object(build, '_body_states', return_value={}):
            answer = build.suppress(['Fillet3', 'Nope'])
            self.assertEqual((answer['changed'], answer['not_found'], answer['ok']), (['Fillet3'], ['Nope'], False))
            self.assertEqual(self.doc.suppressed, ['suppress'])
            build.suppress('Fillet3', state=False)
        self.assertEqual(self.doc.suppressed[-1], 'unsuppress')

    def test_the_rollback_bar_moves_before_a_feature_and_back(self):
        self.doc.features['Cut9'] = Feature('Cut9')
        self.assertEqual(build.rollback_to('Cut9'), {'ok': True, 'at': 'before Cut9'})
        self.assertEqual(build.rollback_to(), {'ok': True, 'at': 'end'})
        self.assertEqual(self.doc.rollback, [(3, 'Cut9'), (1, '')])


class KeepNameTests(HelperCase):
    def test_a_body_renamed_by_a_feature_gets_its_name_back(self):
        self.doc.solids = [Body('Fillet1')]
        with patch.object(build, 'rename_body', side_effect=lambda body, name, doc=None: {'name': name}) as rename:
            kept = build.keep_body_names({'Far'})
        self.assertEqual(kept, {'from': 'Fillet1', 'to': 'Far'})
        self.assertEqual(rename.call_args.args[:2], ('Fillet1', 'Far'))

    def test_unchanged_names_need_nothing(self):
        self.doc.solids = [Body('Far')]
        self.assertIsNone(build.keep_body_names({'Far'}))


class Solid(Body):
    """A body with a centroid (mm) for mirror_bodies."""
    def __init__(self, name, centre, volume_mm3):
        super().__init__(name, volume_m3=volume_mm3 * 1e-9)
        self.centre = list(centre)

    def GetMassProperties(self, density):
        return (*[v / 1000. for v in self.centre], self.volume, 6e-4, 0)


class MirrorTests(HelperCase):
    """6.46.0rc44: mirror_bodies about the Right plane (x = 0) on a fake part; probe f6b on SW2026 named the mirrors
    of two bodies Mirror1[1] and Mirror1[2] in an order of its own."""

    def setUp(self):
        super().setUp()
        self.count, self.built, self.deleted, self.wrong_volume, self.make = 10, [], [], False, True
        self.doc.GetFeatureCount = lambda: self.count
        self.doc.FeatureManager.InsertMirrorFeature2 = self.mirror
        plane = Feature('Right Plane', 'RefPlane')
        stack = [patch('solidworks_mcp.automation.build_surfaces._compiler',
                       return_value=(SimpleNamespace(), self.doc, SimpleNamespace())),
                 patch('solidworks_mcp.automation.build_surfaces._base_of', return_value=('feature', plane, 'Right')),
                 patch('solidworks_mcp.automation.build_surfaces._base_frame', return_value=([0., 0., 0.], [1., 0., 0.])),
                 patch('solidworks_mcp.automation.build_surfaces._select_base',
                       side_effect=lambda doc, kind, item, mark=0, append=False: self.built.append(('plane', mark)) or True),
                 patch('solidworks_mcp.automation.build_edges._delete',
                       side_effect=lambda doc, feature: self.deleted.append(feature.Name) or True),
                 patch.object(build, 'rename_body', side_effect=self.rename),
                 patch.object(build, 'keep_body_names', return_value=None)]
        for item in stack:
            item.start()
            self.addCleanup(item.stop)

    def rename(self, old, new, doc=None):
        next(item for item in self.doc.solids if item.Name == old).Name = new
        return {'name': new}

    def mirror(self, bodies, geometry, merge, knit, scope):
        self.built.append(('mirror', merge))
        if not self.make:
            return None
        self.count += 1
        sources = [item for item in self.doc.solids if 256 in item.selected]
        if merge:
            for item in sources:
                item.volume *= 2
            return Feature('Mirror1', 'MirrorSolid')
        for index, item in enumerate(reversed(sources)):
            volume = item.volume * 1e9 * (1.5 if self.wrong_volume else 1.)
            self.doc.solids.append(Solid(f'Mirror1[{index + 1}]', [-item.centre[0]] + item.centre[1:], volume))
        return Feature('Mirror1', 'MirrorSolid')

    def test_mirrors_take_their_names_by_where_they_lie(self):
        self.doc.solids = [Solid('Left', (-20, 5, 0), 2000.), Solid('Far', (-50, 2.5, 25), 1000.)]
        answer = build.mirror_bodies(['Left', 'Far'], 'Right')
        self.assertTrue(answer['ok'], answer)
        self.assertEqual(answer['mirrors'], [{'source': 'Far', 'body': 'Far_mirror', 'volume_mm3': 1000.},
                                             {'source': 'Left', 'body': 'Left_mirror', 'volume_mm3': 2000.}])
        self.assertEqual([item.selected for item in self.doc.solids[:2]], [[256], [256]])
        self.assertEqual(self.built, [('plane', 2), ('mirror', False)])

    def test_names_in_use_are_refused_before_the_mirror(self):
        self.doc.solids = [Solid('Left', (-20, 5, 0), 2000.), Solid('Left_mirror', (20, 5, 0), 2000.)]
        answer = build.mirror_bodies('Left', 'Right')
        self.assertEqual((answer['ok'], answer['reason'], answer['names']), (False, 'NAME_TAKEN', ['Left_mirror']))
        self.assertEqual(self.built, [])
        with self.assertRaisesRegex(ValueError, 'one distinct name per body'):
            build.mirror_bodies('Left', 'Right', names=['A', 'B'])

    def test_a_mirror_off_its_source_volume_is_deleted_again(self):
        self.wrong_volume = True
        self.doc.solids = [Solid('Left', (-20, 5, 0), 2000.)]
        answer = build.mirror_bodies('Left', 'Right', names=['Right'])
        self.assertEqual((answer['ok'], answer['reason'], self.deleted), (False, 'MIRROR_CHECK_FAILED', ['Mirror1']))
        self.assertEqual(answer['problems'][0]['volume_mm3'], 3000.)

    def test_merge_joins_the_source_under_its_name(self):
        self.doc.solids = [Solid('Touch', (-5, 2, 30), 800.)]
        answer = build.mirror_bodies('Touch', 'Right', merge=True)
        self.assertEqual((answer['ok'], answer['mirrors'], answer['merged']), (True, [], ['Touch']))
        self.assertEqual(answer['volumes_mm3'], {'Touch': 1600.})

    def test_a_merge_that_makes_nothing_says_why(self):
        # Probe f6b: with merge=True a mirror that does not touch its source made no feature.
        self.make = False
        self.doc.solids = [Solid('Gap', (-25, 1.5, 55), 300.)]
        answer = build.mirror_bodies('Gap', 'Right', merge=True)
        self.assertEqual((answer['ok'], answer['reason']), (False, 'NO_FEATURE'))
        self.assertIn('must touch its source', answer['hint'])


class ConventionTests(unittest.TestCase):
    def test_a_structured_result_travels_as_json(self):
        self.assertEqual(server._result_json({'a': 1, 'b': [1, 2]}), {'a': 1, 'b': [1, 2]})
        self.assertEqual(server._result_json((1, 2)), [1, 2])
        self.assertIsNone(server._result_json('text'))
        self.assertIsNone(server._result_json(True))
        self.assertIsNone(server._result_json({'nan': float('nan')}))
        self.assertEqual(server._result_json({'x': object})['x'], str(object))

    def test_combine_takes_the_shape_program_names(self):
        self.assertEqual(helpers.OP_ALIASES['union'], 'add')
        with self.assertRaises(ValueError) as caught:
            helpers.combine('merge', ['A', 'B'])
        self.assertIn('union, difference, intersection', str(caught.exception))

    def test_describe_execute_python_lists_the_namespace(self):
        names = server._namespace_names()
        for name in ('sw', 'doc', 'ARGS', 'progress', 'combine', 'feature', 'exists', 'bodies', 'volume',
                     'copy_body', 'suppress', 'body_faults', 'combine_check', 'robust_bbox'):
            self.assertIn(name, names)


if __name__ == '__main__':
    unittest.main()
