"""Zones and trimmed sheets in shape programs."""
import math
import unittest

import numpy as np

from solidworks_mcp import shape_regions as sr
from solidworks_mcp.shape_checks import program_warnings
from solidworks_mcp.shape_draft import draft_components, draft_extents
from solidworks_mcp.shape_equations import plan_recipes
from solidworks_mcp.shape_limits import expansion
from solidworks_mcp.shape_program import ProgramError, run_program
from solidworks_mcp.shape_reconcile import reconcile_plan

BOX = ("box = model.rounded_prism('Box', 40, 30, 20, 0, center=(0, 10, 0), axis='Y')\n"       # X +-20, Y 0..20, Z +-15
       "above = model.plane('Above', origin=(0, 40, 0), normal=(0, 1, 0))\n")
DISC = "disc = model.outline('Disc', above, [('circle', (0, 0), 6)])\n"
ZONE = BOX + DISC + "zone = model.split_region('Zone', box, disc)\n"
FLAT = ("flat = model.planar_surface('Flat', model.outline('FlatOutline', 'Front', [('line', (100, 0), (140, 0)), "
        "('line', (140, 0), (140, 30)), ('line', (140, 30), (100, 30)), ('line', (100, 30), (100, 0))]))\n"
        "front2 = model.plane('Front2', origin=(120, 15, 20), normal=(0, 0, 1))\n"
        "window = model.outline('Window', front2, [('circle', (0, 0), 6)])\n")
ROOF = ("model.curve('L1', [(150, 0, -10), (160, 2, -10), (170, 0, -10)])\n"
        "model.curve('L2', [(150, 0, 10), (160, 2, 10), (170, 0, 10)])\n"
        "model.curve('S1', [(150, 0, -10), (150, 3, 0), (150, 0, 10)])\n"
        "model.curve('S2', [(170, 0, -10), (170, 3, 0), (170, 0, 10)])\n"
        "roof = model.boundary_surface('Roof', ['L1', 'L2'], ['S1', 'S2'])\n"
        "hole = model.outline('RoofHole', model.plane('RoofAbove', origin=(160, 20, 0), normal=(0, 1, 0)), "
        "[('circle', (0, 0), 4)])\n")
POLYGON_64 = 0.5 * 64 * 36 * math.sin(2 * math.pi / 64)     # the drafted circle of radius 6


def failure(test, code, expected):
    with test.assertRaises(ProgramError) as caught:
        run_program(code)
    test.assertEqual(caught.exception.code, expected, (caught.exception, caught.exception.details))
    return caught.exception


def sheet_area(sheet):
    vertices, faces = sheet
    a, b, c = (vertices[faces[:, k]] for k in range(3))
    return float(np.linalg.norm(np.cross(b - a, c - a), axis=1).sum() / 2)


class ZoneTests(unittest.TestCase):
    def test_a_region_is_a_helper_and_the_host_stays_a_body(self):
        program = run_program(ZONE + "model.appearance(zone, (200, 30, 30))\n")
        drafted = draft_components(program)
        self.assertTrue(drafted['Zone']['helper'])
        self.assertIsNone(drafted['Box']['consumed_by'])
        extents = draft_extents(program, drafted)
        self.assertEqual(sorted(extents['bodies']), ['Box'])
        self.assertEqual(expansion(program)['estimated_created_body_instances'], 1)
        self.assertEqual(program['appearances'][0]['component'], 'Zone')
        spec = next(s for s in plan_recipes(program, {}) if s['id'] == 'Zone')
        self.assertEqual(spec['consumes'], ['Disc'])
        self.assertEqual(spec['live_hosts'], ['Box'])
        self.assertIn('host_state', spec['freeform'])
        self.assertEqual(program_warnings(program, drafted), [])

    def test_the_host_stays_usable_and_a_region_is_no_solid(self):
        program = run_program(ZONE + "model.combine('Both', [box, model.dome('Cap', 6, 4, center=(0, 20, 0))])\n")
        self.assertEqual(sorted(draft_extents(program)['bodies']), ['Both'])
        failure(self, ZONE + "model.combine('Bad', [zone, box])\n", 'INVALID_COMPONENT_TYPE')
        # 6.46.0rc68: an outline that is used again is copied (refused before: COMPONENT_CONSUMED).
        again = run_program(ZONE + "model.split_region('Again', box, disc, direction=(0, -1, 0))\n")
        self.assertIn('Again_Outline', [node['id'] for node in again['nodes']])
        failure(self, BOX + DISC + "model.combine('Both', [box, model.dome('Cap', 6, 4)])\n"
                "model.split_region('Late', box, disc)\n", 'HOST_CONSUMED')
        failure(self, FLAT + "model.split_region('OnSheet', flat, window)\n", 'INVALID_COMPONENT_TYPE')
        failure(self, BOX + DISC + "model.split_region('Sideways', box, disc, direction=(1, 0, 0))\n",
                'INVALID_DIRECTION')

    def test_a_host_of_two_bodies_is_refused(self):
        failure(self, BOX + DISC + "other = model.rounded_prism('Other', 4, 4, 4, 0, center=(60, 0, 0))\n"
                "pair = model.combine('Pair', [box, other], expected_bodies=2)\n"
                "model.split_region('Zone', pair, disc)\n", 'SPLIT_BODY_SCOPE')

    def test_coverage_warnings_from_the_draft(self):
        miss = BOX + "model.split_region('Miss', box, model.outline('Far', above, [('circle', (200, 0), 6)]))\n"
        program = run_program(miss)
        warnings = program_warnings(program, draft_components(program))
        self.assertEqual([(w['code'], w['component'], w['line']) for w in warnings],
                         [('SPLIT_OUTSIDE_FACES', 'Miss', 3)])
        middle = ("box = model.rounded_prism('Box', 40, 30, 20, 0, center=(0, 10, 0), axis='Y')\n"
                  "mid = model.plane('Mid', origin=(0, 10, 0), normal=(0, 1, 0))\n"
                  "model.split_region('Both', box, model.outline('Ring', mid, [('circle', (0, 0), 6)]))\n")
        program = run_program(middle)
        self.assertEqual([w['code'] for w in program_warnings(program, draft_components(program))],
                         ['SPLIT_DIRECTION_AMBIGUOUS'])
        program = run_program(middle.replace("[('circle', (0, 0), 6)]))", "[('circle', (0, 0), 6)]), "
                                                                          "direction=(0, 1, 0))"))
        self.assertEqual(program_warnings(program, draft_components(program)), [])

    def test_the_zone_test(self):
        program = run_program(ZONE)
        from solidworks_mcp.shape_freeform import plan_freeform
        plans = {}
        for node in program['nodes']:
            if node['kind'] in ('plane', 'outline', 'split_region'):
                plans[node['id']] = plan_freeform(node['kind'], node['id'], node['geometry'], plans)
        plan = plans['Zone']
        direction = (0., -1., 0.)
        samples = [(0, 20, 0), (5, 20, 0), (10, 20, 0), (0, 10, 15), (0, 0, 0)]
        # The top is met 20 mm under the plane at y 40; the side and the bottom are not the first points met.
        first = [20., 20., 20., 20., 20.]
        self.assertEqual(sr.zone_mask(plan, direction, samples, first).tolist(), [True, True, False, False, False])
        u, v, t = sr.plane_coords(plan, [(3, 20, -4)], direction)
        self.assertAlmostEqual(float(u[0]), 3)
        self.assertAlmostEqual(float(v[0]), 4)          # v is -z on a plane facing +Y
        self.assertAlmostEqual(float(t[0]), 20)
        samples = np.asarray(sr.outline_samples(plan))
        self.assertGreaterEqual(len(samples), 64)
        np.testing.assert_allclose(np.hypot(samples[:, 0], samples[:, 2]).max(), 6, atol=1e-9)
        np.testing.assert_allclose(samples[:, 1], 40)
        holes = [{'points': [(-5, -5), (5, -5), (5, 5), (-5, 5)], 'depth': 0},
                 {'points': [(-2, -2), (-2, 2), (2, 2), (2, -2)], 'depth': 1}]
        self.assertEqual(sr.inside([0, 3, 6], [0, 0, 0], holes).tolist(), [False, True, False])


class TrimTests(unittest.TestCase):
    def test_a_window_cut_out_of_a_flat_sheet(self):
        program = run_program(FLAT + "model.trim_sheet('Framed', flat, window, keep=(102, 2, 0))\n")
        drafted = draft_components(program)
        self.assertEqual(drafted.meta['failed'], {})
        self.assertAlmostEqual(sheet_area(drafted['Framed']['sheet']), 1200 - POLYGON_64, delta=0.05)
        self.assertEqual(drafted['Flat']['consumed_by'], 'Framed')
        self.assertEqual(drafted['Window']['consumed_by'], 'Framed')
        self.assertEqual(draft_extents(program, drafted)['sheets'], {'Framed': [100, 0, 0, 140, 30, 0]})
        kept = draft_components(run_program(FLAT + "model.trim_sheet('Disc', flat, window, keep=(120, 15, 0))\n"))
        self.assertAlmostEqual(sheet_area(kept['Disc']['sheet']), POLYGON_64, delta=0.05)
        np.testing.assert_allclose(draft_extents(run_program(
            FLAT + "model.trim_sheet('Disc', flat, window, keep=(120, 15, 0))\n"))['sheets']['Disc'],
            [114, 9, 0, 126, 21, 0], atol=0.01)

    def test_a_disc_kept_on_a_curved_sheet(self):
        # Native: 51.1136 mm2 (outputs/mcp640/probe_s6.py); the draft circle is a 64-gon.
        program = run_program(ROOF + "model.trim_sheet('Lid', roof, hole, keep=(160, 5, 0))\n")
        drafted = draft_components(program)
        self.assertAlmostEqual(sheet_area(drafted['Lid']['sheet']), 51.1136, delta=0.5)
        vertices = drafted['Lid']['sheet'][0]
        self.assertLess(float(np.max(np.hypot(vertices[:, 0] - 160, vertices[:, 2]))), 4 + 1e-6)

    def test_a_trimmed_sheet_still_knits_and_thickens(self):
        program = run_program(FLAT + "framed = model.trim_sheet('Framed', flat, window, keep=(102, 2, 0))\n"
                              "model.thicken('Plate', framed, 2, toward=(120, 15, 5))\n")
        drafted = draft_components(program)
        expected = 2 * (1200 - POLYGON_64)
        self.assertAlmostEqual(drafted['Plate']['solid'].volume(), expected, delta=0.01 * expected)
        self.assertEqual(sorted(draft_extents(program, drafted)['bodies']), ['Plate'])

    def test_trim_refusals_become_warnings(self):
        program = run_program(FLAT + "model.trim_sheet('Away', flat, window, keep=(120, 15, 0), "
                                     "direction=(0, 0, 1))\n")
        warnings = program_warnings(program, draft_components(program))
        self.assertEqual([w['code'] for w in warnings], ['SPLIT_OUTSIDE_FACES'])
        program = run_program(FLAT + "far = model.outline('Far', front2, [('circle', (60, 0), 3)])\n"
                                     "model.trim_sheet('None', flat, far, keep=(120, 15, 0))\n")
        self.assertEqual([w['code'] for w in program_warnings(program, draft_components(program))],
                         ['SPLIT_OUTSIDE_FACES'])
        failure(self, FLAT + "model.trim_sheet('T', flat, window)\n", 'PROGRAM_EXCEPTION')


class RecipeTests(unittest.TestCase):
    def specs(self, radius, extra=''):
        program = run_program(BOX + f"disc = model.outline('Disc', above, [('circle', (0, 0), {radius})])\n"
                              "zone = model.split_region('Zone', box, disc)\n"
                              "model.combine('Both', [box, model.dome('Cap', 6, 4, center=(0, 20, 0))])\n"
                              "model.rounded_prism('Witness', 4, 4, 4, 0, center=(60, 0, 0))\n" + extra)
        return plan_recipes(program, {})

    def test_a_changed_outline_rebuilds_the_region_and_the_consumer_of_its_host(self):
        plan = reconcile_plan(self.specs(6), self.specs(7))
        self.assertEqual(plan['build'], ['Disc', 'Zone', 'Both'])
        for key in ('Box', 'Cap', 'Witness'):
            self.assertIn(key, plan['preserve'])

    def test_a_changed_host_rebuilds_the_region(self):
        before = self.specs(6)
        after = plan_recipes(run_program(BOX.replace("40, 30, 20, 0", "42, 30, 20, 0") +
                                         "disc = model.outline('Disc', above, [('circle', (0, 0), 6)])\n"
                                         "zone = model.split_region('Zone', box, disc)\n"
                                         "model.combine('Both', [box, model.dome('Cap', 6, 4, center=(0, 20, 0))])\n"
                                         "model.rounded_prism('Witness', 4, 4, 4, 0, center=(60, 0, 0))\n"), {})
        plan = reconcile_plan(before, after)
        self.assertIn('Zone', plan['build'])
        self.assertIn('Witness', plan['preserve'])


class CompactContextTests(unittest.TestCase):
    def test_a_region_record_leaves_its_outline_to_the_full_answer(self):
        # Found in the MCP check of 6.40.0rc1: get_model_context(components=['Ring']) listed about 130 points.
        from solidworks_mcp.shape_responses import compact_context
        ring = {'feature': 'Ring', 'bodies': [], 'output': 'region', 'host': 'Plate', 'direction': [0, -1, 0],
                'frame': {'origin': [0, 0, 0]}, 'polygons': [{'points': [[8, 0]] * 64, 'depth': 0},
                                                             {'points': [[4, 0]] * 64, 'depth': 1}],
                'zone_faces': 1, 'zone_area_mm2': 150.7964, 'kind': 'split_region'}
        plate = {'feature': 'Plate', 'bodies': ['Plate'], 'kind': 'rounded_prism'}
        summary = compact_context({'body_state': {'bodies': []}, 'components': {'Ring': ring, 'Plate': plate}},
                                  ['Ring', 'Plate'])
        record = summary['components']['Ring']
        self.assertNotIn('polygons', record)
        self.assertNotIn('frame', record)
        self.assertEqual((record['outline_loops'], record['zone_faces'], record['host']), (2, 1, 'Plate'))
        self.assertEqual(summary['components']['Plate'], plate)
        self.assertIn('polygons', ring)


class AppearanceTests(unittest.TestCase):
    def test_region_rules_and_scopes(self):
        from solidworks_mcp.automation.appearance import _component_scopes, program_rules, validate_rules
        program = run_program(ZONE + "model.combine('Both', [box, model.dome('Cap', 6, 4, center=(0, 20, 0))])\n"
                              "model.appearance('Both', (90, 90, 90))\nmodel.appearance(zone, '#c81e1e')\n")
        record = {'program': program, 'native': {'components': {
            'Box': {'bodies': [], 'consumed_by': 'Both'}, 'Cap': {'bodies': [], 'consumed_by': 'Both'},
            'Both': {'bodies': ['Both']}, 'Zone': {'bodies': []}, 'Disc': {'bodies': [], 'consumed_by': 'Zone'}}}}
        rules = program_rules(record)
        self.assertEqual([sorted(rule) for rule in rules], [['component', 'rgb'], ['region', 'rgb']])
        self.assertEqual(rules[1]['region'], 'Zone')
        validate_rules(rules)
        scopes = _component_scopes(record)
        # The split pieces (owned by the Zone feature) still count as faces of the box and of Both.
        self.assertIn('Zone', scopes['Box'])
        self.assertIn('Zone', scopes['Both'])
        self.assertNotIn('Zone', scopes['Cap'])


if __name__ == '__main__':
    unittest.main()
