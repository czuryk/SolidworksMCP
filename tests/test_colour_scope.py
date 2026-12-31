"""Kept colour rules repaint only the bodies a change touched, or later."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from solidworks_mcp import server
from solidworks_mcp.automation import appearance, colour_rules
from tests.test_python_scripts import ScriptCase


def body(name, faces):
    return SimpleNamespace(Name=name, GetFaces=lambda: [SimpleNamespace(name=f'{name}:{i}', GetFeature=None)
                                                        for i in range(faces)])


class BodyFilterTests(unittest.TestCase):
    def test_only_the_named_bodies_are_read(self):
        automation = SimpleNamespace(_get_solid_bodies=lambda doc: [body('Box', 3), body('Plate', 2)])
        with patch('solidworks_mcp.automation.shape_parametric.feature_owners', return_value={}):
            faces = appearance.collect_faces(automation, None, None, need_geometry=False, bodies=['Plate'])
        self.assertEqual([face['body'] for face in faces], ['Plate', 'Plate'])

    def test_a_face_that_has_its_colour_is_not_written_again(self):
        red = appearance.material_values([255, 0, 0])
        faces = [{'body': 'Box', 'index': 0, 'face': SimpleNamespace(name='Box:0', MaterialPropertyValues=red),
                  'feature': '', 'component': ''},
                 {'body': 'Box', 'index': 1, 'face': SimpleNamespace(name='Box:1', MaterialPropertyValues=None),
                  'feature': '', 'component': ''}]
        written = []
        with patch.object(appearance, 'collect_faces', return_value=faces), \
                patch.object(appearance, 'typed', side_effect=lambda obj, name: obj), \
                patch.object(appearance, 'write_face', side_effect=lambda face, values: written.append(face.name) or True):
            report = appearance.paint_faces(SimpleNamespace(), SimpleNamespace(GraphicsRedraw2=lambda: None), None,
                                            [{'rgb': [255, 0, 0], 'body': 'Box'}], propagate_mirror=False,
                                            bodies=['Box'])
        self.assertEqual(written, ['Box:1'])
        self.assertEqual((report['faces_painted'], report['faces_unchanged'], report['bodies']), (2, 1, ['Box']))

    def test_a_repaint_of_some_bodies_does_not_name_the_rules_of_the_others(self):
        record = {'native': {'components': {'Star': {'bodies': ['Star']}, 'Block': {'bodies': ['Block']},
                                            'Slot': {'bodies': [], 'consumed_by': 'Block'}}},
                  'program': {'nodes': [{'id': 'Lens', 'kind': 'split_region', 'geometry': {'seeds': ['Star']}}]}}
        rules = [{'rgb': [1, 2, 3], **where} for where in (
            {'component': 'Star'}, {'component': 'Slot'}, {'region': 'Lens'}, {'body': 'Star'}, {'body': 'Block'},
            {'component': 'Gone'})]
        with patch.object(appearance, 'collect_faces', return_value=[]), \
                patch('solidworks_mcp.automation.shape_regions.resolve_zone', return_value=[]), \
                patch.object(appearance, '_consumed_rules', return_value={}):
            def silent(bodies):
                return appearance.paint_faces(SimpleNamespace(), SimpleNamespace(GraphicsRedraw2=lambda: None), record, rules,
                                              propagate_mirror=False, bodies=bodies)['rules_without_faces']
            self.assertEqual(silent(['Block']), ['Slot', 'Block', 'Gone'])
            self.assertEqual(silent(['Star']), ['Star', 'Lens', 'Star', 'Gone'])
            self.assertEqual(len(silent(None)), len(rules))


class DeferTests(unittest.TestCase):
    def setUp(self):
        colour_rules._deferred.clear()
        self.addCleanup(colour_rules._deferred.clear)

    def test_defer_paints_nothing_now_and_the_save_paints_once(self):
        before = ('C:/p.SLDPRT', 5, {'Box': (6, (0, 0, 0, 1, 1, 1))}, 7)
        after = ('C:/p.SLDPRT', 6, {'Box': (8, (0, 0, 0, 1, 1, 1))}, 8)
        doc = SimpleNamespace()
        painted = []
        with patch.object(server.sw_automation, '_sw_app', SimpleNamespace(ActiveDoc=doc)), \
                patch.object(server.sw_automation, '_get_doc_path', return_value='C:/p.SLDPRT'), \
                patch('solidworks_mcp.automation.colour_rules.read_rules', return_value=[{'rgb': [1, 2, 3]}]), \
                patch('solidworks_mcp.automation.colour_rules.apply_kept',
                      side_effect=lambda *a, **k: painted.append(k.get('reason')) or {'faces_painted': 4}), \
                patch('solidworks_mcp.automation.shape_parametric.read_record', return_value=None):
            answer = server._colour_rules_after(before, after, 'defer')
            self.assertTrue(answer['deferred'])
            self.assertEqual(painted, [])
            self.assertEqual(server._apply_deferred_colours(), {'faces_painted': 4})
            self.assertIsNone(server._apply_deferred_colours())
        self.assertEqual(painted, ['deferred by execute_python changed the part'])


class ScriptModeTests(ScriptCase):
    def test_an_unknown_mode_is_refused(self):
        error = self.error(self.run_python(code='print(1)', colour_rules='some'))
        self.assertEqual(error['code'], 'INVALID_ARGUMENT')


# P2 p. 4 (6.46.0rc45): set_face_colors reads only the bodies its rules can colour; in "changed" mode an
# inside_outline rule decides again the bodies under its outline that a change reached.
LOOK_DOWN = {'plane': {'axis': 'Y', 'offset_mm': 50}, 'polygon': [[-21, 50, -21], [21, 50, -21], [21, 50, 21],
                                                                   [-21, 50, 21]], 'direction': [0, -1, 0]}
PLATE, BLOCK, AWAY = (-20., 0., -20., 20., 5., 20.), (-20., 5., -20., 20., 15., 20.), (100., 0., 0., 110., 5., 10.)


class ReachTests(unittest.TestCase):
    def test_a_box_under_an_outline_and_in_a_bbox(self):
        from solidworks_mcp.colour_rules import box_meets, box_under_outline, outline_plan
        plan = outline_plan(LOOK_DOWN)
        self.assertTrue(box_under_outline(PLATE, plan))
        self.assertFalse(box_under_outline(AWAY, plan))
        # A slanted direction moves the feet: a box 80 mm under the outline plane and 65 mm aside is seen along
        # (1, -1, 0) (its feet at x -15..-10), not straight down.
        slanted = outline_plan({**LOOK_DOWN, 'direction': [1, -1, 0]})
        self.assertTrue(box_under_outline((65., -30., -5., 70., -25., 5.), slanted))
        self.assertFalse(box_under_outline((65., -30., -5., 70., -25., 5.), plan))
        self.assertTrue(box_meets(PLATE, [[0, 0, 0], [1, 1, 1]]))
        self.assertFalse(box_meets(AWAY, [[0, 0, 0], [1, 1, 1]]))

    def test_a_block_taken_off_a_plate_reaches_the_plate(self):
        from solidworks_mcp.colour_rules import outline_reach
        rules = [{'rgb': '#ff0000', 'inside_outline': LOOK_DOWN}]
        self.assertEqual(outline_reach(rules, {'Plate': PLATE, 'Far': AWAY}, [BLOCK]), {'Plate'})
        # A change away from the outline, a rule with its own body and a bbox rule reach nothing more.
        self.assertEqual(outline_reach(rules, {'Plate': PLATE, 'Far': AWAY}, [AWAY]), set())
        self.assertEqual(outline_reach([{'rgb': '#ff0000', 'inside_outline': LOOK_DOWN, 'body': 'Plate'}],
                                       {'Plate': PLATE}, [BLOCK]), set())
        self.assertEqual(outline_reach([{'rgb': '#ff0000', 'bbox': [[-30, -30, -30], [30, 30, 30]]}],
                                       {'Plate': PLATE}, [BLOCK]), set())

    def test_a_script_that_removed_the_block_repaints_the_plate(self):
        before = ('C:/p.SLDPRT', 5, {'Plate': (6, PLATE), 'Block': (6, BLOCK)}, 7, ('F2', 'F1'))
        after = ('C:/p.SLDPRT', 6, {'Plate': (6, PLATE)}, 8, ('Body-Delete/Keep1', 'F2', 'F1'))
        painted = []
        rules = [{'rgb': [255, 0, 0], 'inside_outline': LOOK_DOWN}]
        with patch.object(server.sw_automation, '_sw_app', SimpleNamespace(ActiveDoc=SimpleNamespace())), \
                patch('solidworks_mcp.automation.colour_rules.read_rules', return_value=rules), \
                patch('solidworks_mcp.automation.colour_rules.apply_kept',
                      side_effect=lambda *a, **k: painted.append(k.get('bodies')) or {'faces_painted': 1}), \
                patch('solidworks_mcp.automation.shape_parametric.read_record', return_value=None):
            self.assertEqual(server._colour_rules_after(before, after), {'faces_painted': 1})
            # Without such a rule nothing is left to paint: the plate did not change.
            with patch('solidworks_mcp.automation.colour_rules.read_rules', return_value=[{'rgb': [1, 2, 3]}]):
                self.assertIsNone(server._colour_rules_after(before, after))
        self.assertEqual(painted, [['Plate']])

    def test_delete_features_paints_the_bodies_a_change_reached(self):
        # The states of delete_features (feature_graph.body_states): the block deleted, the plate unchanged under it.
        from solidworks_mcp.colour_rules import changed_bodies
        rules = [{'rgb': [255, 0, 0], 'inside_outline': LOOK_DOWN}]
        before = {'Plate': (6, PLATE), 'Block': (6, BLOCK), 'Far': (6, AWAY)}
        self.assertEqual(changed_bodies(before, {'Plate': (6, PLATE), 'Far': (6, AWAY)}, rules), {'Plate'})
        self.assertEqual(changed_bodies(before, {'Plate': (6, PLATE), 'Far': (6, AWAY)}, []), set())
        # A body changed far away reaches nothing under the outline; added bodies are painted themselves.
        self.assertEqual(changed_bodies(before, {**before, 'Far': (8, AWAY)}, rules), {'Far'})
        self.assertEqual(changed_bodies(before, {**before, 'New': (6, (0., 15., 0., 5., 20., 5.))}, rules),
                         {'New', 'Plate', 'Block'})


class RuleBodiesTests(unittest.TestCase):
    def setUp(self):
        boxes = {'Plate': PLATE, 'Block': BLOCK, 'Far': AWAY}
        bodies = [SimpleNamespace(Name=name, GetBodyBox=lambda box=box: [v / 1000. for v in box])
                  for name, box in boxes.items()]
        self.automation = SimpleNamespace(_get_solid_bodies=lambda doc: bodies)

    def bodies(self, rules, **patches):
        return colour_rules.rule_bodies(self.automation, SimpleNamespace(), rules)

    def test_a_body_a_bbox_and_an_outline_narrow_the_bodies_read(self):
        self.assertEqual(self.bodies([{'rgb': [1, 2, 3], 'body': 'Block'}]), {'Block'})
        self.assertEqual(self.bodies([{'rgb': [1, 2, 3], 'bbox': [[90, -1, -1], [120, 10, 20]]}]), {'Far'})
        self.assertEqual(self.bodies([{'rgb': [1, 2, 3], 'inside_outline': LOOK_DOWN}]), {'Plate', 'Block'})
        self.assertEqual(self.bodies([{'rgb': [1, 2, 3], 'body': 'Far'},
                                      {'rgb': [4, 5, 6], 'inside_outline': LOOK_DOWN}]), {'Plate', 'Block', 'Far'})

    def test_a_feature_names_the_bodies_of_its_faces(self):
        faces = [SimpleNamespace(GetBody=lambda: SimpleNamespace(Name='Block'))] * 3
        with patch('solidworks_mcp.automation.build_helpers.feature',
                   side_effect=lambda name, doc=None: SimpleNamespace(GetFaces=lambda: faces) if name == 'CUT' else None):
            self.assertEqual(self.bodies([{'rgb': [1, 2, 3], 'feature': 'CUT'}]), {'Block'})
            self.assertEqual(self.bodies([{'rgb': [1, 2, 3], 'feature': 'NOPE'}]), set())

    def test_rules_without_a_place_read_every_body(self):
        self.assertIsNone(self.bodies([{'rgb': [1, 2, 3], 'normal_dir': [0, 1, 0]}]))
        self.assertIsNone(self.bodies([{'rgb': [1, 2, 3], 'body': 'Block'}, {'rgb': [1, 2, 3], 'surface_kind': 'plane'}]))
        self.assertIsNone(self.bodies([{'rgb': [1, 2, 3], 'component': 'Lid'}]))

    def test_set_face_colors_reads_only_those_bodies(self):
        seen = {}
        report = {'faces_total': 6, 'faces_painted': 6, 'write_failed_count': 0}
        with patch.object(server.sw_automation, 'get_active_doc', return_value=(object(), None)), \
                patch.object(server.sw_automation, '_get_solid_bodies', self.automation._get_solid_bodies), \
                patch('solidworks_mcp.automation.shape_parametric.read_record', return_value=None), \
                patch('solidworks_mcp.automation.appearance.paint_faces',
                      side_effect=lambda *a, **k: seen.update(k) or dict(report)):
            result = server._set_face_colors([{'rgb': '#00ff00', 'body': 'Block'}])
            server._set_face_colors([{'rgb': '#00ff00', 'normal_dir': [0, 1, 0]}])
        self.assertTrue(result['success'], result)
        self.assertIsNone(seen['bodies'])
        with patch.object(server.sw_automation, 'get_active_doc', return_value=(object(), None)), \
                patch('solidworks_mcp.automation.shape_parametric.read_record', return_value=None), \
                patch('solidworks_mcp.automation.appearance.paint_faces',
                      side_effect=lambda *a, **k: seen.update(k) or dict(report)):
            server._set_face_colors([{'rgb': '#00ff00', 'body': 'Block'}])
        self.assertEqual(seen['bodies'], ['Block'])


if __name__ == '__main__':
    unittest.main()
