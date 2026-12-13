"""car-body-lite without SolidWorks: the program of the live acceptance (tests/fixtures/car_body_lite_program.py,
built natively by tests/live_car_body_lite.py) compiles into the three bodies without warnings, and the edit of one
point of one base curve plans exactly the rebuild the live test saw."""
import json
import unittest
from pathlib import Path

from solidworks_mcp.shape_checks import program_warnings
from solidworks_mcp.shape_draft import draft_components, draft_extents
from solidworks_mcp.shape_equations import plan_recipes
from solidworks_mcp.shape_program import run_program
from solidworks_mcp.shape_reconcile import reconcile_plan
from solidworks_mcp.shape_responses import compact_context

FIXTURE = (Path(__file__).parent / 'fixtures' / 'car_body_lite_program.py').read_text(encoding='utf-8')
# The edit of the live test: the floor point of the middle C curve drops 1 mm.
EDIT = ("model.curve('C3', [(0, 0, 0),", "model.curve('C3', [(0, -1, 0),")
REBUILT = ['C3', 'Half', 'Other', 'Shell', 'Nose', 'Tail', 'Pebble', 'Lip', 'Niche', 'Glass_Pocket', 'Glass_Blank',
           'Glass', 'Trim_Blank', 'Trim', 'Body', 'Band']


class CarBodyLiteProgramTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.program = run_program(FIXTURE)
        cls.items = draft_components(cls.program)
        cls.extents = draft_extents(cls.program, cls.items)

    def test_a_body_class_part_from_shape_constructors_alone(self):
        self.assertEqual(sorted(self.extents['bodies']), ['Body', 'Glass', 'Trim'])
        self.assertEqual(self.items.meta['failed'], {})
        self.assertEqual(program_warnings(self.program, self.items), [])
        self.assertEqual(len(self.program['nodes']), 33)
        self.assertEqual({node['kind'] for node in self.program['nodes']},
                         {'curve', 'boundary_surface', 'mirror', 'knit', 'planar_surface', 'plane', 'outline',
                          'extrude', 'groove', 'split_region'})
        self.assertEqual([(r['kind'], r['name'], r['host']) for r in self.program['recipes']],
                         [('recess', 'Niche', 'Lip'), ('inlay', 'Glass', 'Niche'),
                          ('raised_strip', 'Trim', 'Glass_Pocket'), ('groove', 'Body', 'Glass_Pocket')])
        self.assertEqual(len(self.program['appearances']), 4)

    def test_the_draft_boxes_the_live_test_compares(self):
        # Native on SW2026 SP2.1 (car_body_lite_b): Body -60, -0.0598, -25.1678 .. 60, 40.0922, 25.1678; Glass
        # -13.1944, 22.7603, 20.4173 .. 16.4713, 32.4895, 24.6853; Trim -15.4101, 20.8529, 19.9282 .. 18.6412,
        # 34.5024, 25.4826.
        native = {'Body': [-60, -0.0598, -25.1678, 60, 40.0922, 25.1678],
                  'Glass': [-13.1944, 22.7603, 20.4173, 16.4713, 32.4895, 24.6853],
                  'Trim': [-15.4101, 20.8529, 19.9282, 18.6412, 34.5024, 25.4826]}
        for name, box in native.items():
            drafted = self.extents['bodies'][name]
            self.assertLessEqual(max(abs(a - b) for a, b in zip(drafted, box)), .02, (name, drafted, box))
        self.assertEqual(sorted(self.extents['estimated']), ['Body', 'Glass', 'Trim'])

    def test_one_point_of_one_base_curve_rebuilds_the_base_and_what_sits_on_the_body(self):
        old, new = EDIT
        self.assertEqual(FIXTURE.count(old), 1)
        edited = run_program(FIXTURE.replace(old, new))
        plan = reconcile_plan(plan_recipes(self.program, {}), plan_recipes(edited, {}))
        self.assertEqual(plan['build'], REBUILT)
        for kept in ('C1', 'C2', 'C4', 'C5', 'Side', 'LampPlane', 'WindowPlane', 'Niche_Floor', 'BandOutline'):
            self.assertIn(kept, plan['preserve'])
        extents = draft_extents(edited, draft_components(edited))
        self.assertAlmostEqual(extents['bodies']['Body'][1], -1.02, delta=.02)


class CompactFaceIdTests(unittest.TestCase):
    def test_the_summary_leaves_out_the_persistent_id_of_an_end_face(self):
        # Found in the MCP check of car-body-lite: every extrude ending at a face (eight in the wagon) carried its
        # face as about 700 characters of base64 in get_model_context(components=[...]); no caller can use it. The
        # build keeps it in the extrude record (shape_freeform.build_extrude, **end_record): the first fix of
        # 6.43.0rc3 looked at the top of the record only and the MCP check of rc3 still saw it.
        face_id = 'OEoAAAMAAAD//v8A' * 44
        record = {'feature': 'Plate', 'bodies': [], 'kind': 'extrude', 'operation': 'cut', 'end': 'offset_from_face',
                  'extrude': {'flags': {'reverse': False, 'offset_reverse': True},
                              'attempts': [{'flags': {'reverse': False}, 'ok': True}],
                              'sketch_normal': [1, 0, 0], 'direction': [-1, 0, 0],
                              'face_point': [60, 16, 5], 'face_id': face_id, 'face_distance_mm': .5}}
        summary = compact_context({'body_state': {'bodies': []}, 'components': {'Plate': record}}, ['Plate'])
        trimmed = summary['components']['Plate']
        self.assertNotIn('face_id', json.dumps(trimmed))
        self.assertEqual((trimmed['extrude']['face_point'], trimmed['extrude']['face_distance_mm'], trimmed['end']),
                         ([60, 16, 5], .5, 'offset_from_face'))
        self.assertEqual(trimmed['extrude']['attempts'], record['extrude']['attempts'])
        self.assertEqual(record['extrude']['face_id'], face_id)      # the record itself, as detail='full' returns it
        top = compact_context({'body_state': {'bodies': []}, 'components': {'P': {'face_id': face_id, 'kind': 'x'}}},
                              ['P'])
        self.assertEqual(top['components']['P'], {'kind': 'x'})


if __name__ == '__main__':
    unittest.main()
