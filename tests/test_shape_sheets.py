"""Surfaces in shape programs: plans, checks, drafts and warnings."""
import math
import unittest

import numpy as np

from solidworks_mcp import shape_sheets as ss
from solidworks_mcp.shape_checks import program_warnings
from solidworks_mcp.shape_draft import draft_components, draft_extents
from solidworks_mcp.shape_equations import plan_recipes, topology
from solidworks_mcp.shape_limits import expansion
from solidworks_mcp.shape_program import ProgramError, run_program
from solidworks_mcp.shape_reconcile import reconcile_plan


def ring(name, x, ry, rz, count=16, reverse=False):
    """A closed curve through count points of an ellipse in the plane at x."""
    angles = [2 * math.pi * k / count for k in range(count)]
    if reverse:
        angles = angles[::-1]
    points = [(x, round(ry * math.cos(t), 6), round(rz * math.sin(t), 6)) for t in angles]
    return f"model.curve('{name}', {points!r}, closed=True)\n"


TUBE = ring('C1', 0, 8, 8) + ring('C2', 15, 8, 8) + ring('C3', 30, 8, 8) + \
    "skin = model.boundary_surface('Skin', ['C1', 'C2', 'C3'])\n"
CLOSED = TUBE + ("cap_a = model.planar_surface('CapA', skin, at=(0, 0, 0))\n"
                 "cap_b = model.planar_surface('CapB', skin, at=(30, 0, 0))\n"
                 "body = model.knit('Body', [skin, cap_a, cap_b])\n")
LINES = ("model.curve('L1', [(0, 0, 0), (20, 0, 0)])\n"
         "model.curve('L2', [(0, 0, 10), (20, 0, 10)])\n")
BOX = "box = model.rounded_prism('Box', 40, 20, 30, 0)\n"     # X -20..20, Y -10..10, Z -15..15
BLADE = ("cut_plane = model.plane('CutPlane', origin=(0, 2, 0), normal=(0, 1, 0))\n"
         "square = model.outline('Square', cut_plane, [('line', (-30, -30), (30, -30)), ('line', (30, -30), (30, 30)), "
         "('line', (30, 30), (-30, 30)), ('line', (-30, 30), (-30, -30))])\n"
         "blade = model.planar_surface('Blade', square)\n")


def failure(test, code, expected):
    with test.assertRaises(ProgramError) as caught:
        run_program(code)
    test.assertEqual(caught.exception.code, expected, (caught.exception, caught.exception.details))
    return caught.exception


def sheet_area(sheet):
    vertices, faces = sheet
    a, b, c = (vertices[faces[:, k]] for k in range(3))
    return float(np.linalg.norm(np.cross(b - a, c - a), axis=1).sum() / 2)


class SkinTests(unittest.TestCase):
    def test_a_skin_through_equal_rings_is_the_cylinder(self):
        drafted = draft_components(run_program(TUBE))
        vertices = drafted['Skin']['sheet'][0]
        radii = np.hypot(vertices[:, 1], vertices[:, 2])
        self.assertLess(float(np.max(np.abs(radii - 8))), 0.01)
        self.assertAlmostEqual(float(vertices[:, 0].min()), 0, places=6)
        self.assertAlmostEqual(float(vertices[:, 0].max()), 30, places=6)
        self.assertEqual(drafted['Skin']['output'], 'sheet')
        self.assertFalse(drafted['Skin']['estimated'])
        self.assertEqual(drafted['Skin']['pieces'], [])

    def test_between_curves_the_skin_is_a_natural_cubic(self):
        # Measured natively: 7.3733 at x=7.5 for (ry, rz) = (6,4), (8,5), (6,4); the natural cubic gives 7.375.
        code = ring('E1', 0, 6, 4) + ring('E2', 15, 8, 5) + ring('E3', 30, 6, 4) + \
            "model.boundary_surface('Pod', ['E1', 'E2', 'E3'])\n"
        vertices = draft_components(run_program(code))['Pod']['sheet'][0]
        top = vertices[np.abs(vertices[:, 0] - 7.5) < 1e-6]
        self.assertAlmostEqual(float(top[:, 1].max()), 7.375, delta=0.01)
        middle = vertices[np.abs(vertices[:, 0] - 15) < 1e-6]
        self.assertAlmostEqual(float(middle[:, 1].max()), 8, delta=0.005)

    def test_two_lines_give_a_flat_sheet(self):
        program = run_program(LINES + "model.boundary_surface('Flat', ['L1', 'L2'])\n")
        drafted = draft_components(program)
        sheet = drafted['Flat']['sheet']
        self.assertLess(float(np.max(np.abs(sheet[0][:, 1]))), 1e-9)
        self.assertAlmostEqual(sheet_area(sheet), 200, places=6)
        extents = draft_extents(program, drafted)
        self.assertEqual(extents['bodies'], {})
        self.assertEqual(extents['sheets'], {'Flat': [0, 0, 0, 20, 0, 10]})
        self.assertIsNone(extents['bbox'])

    def test_a_loft_surface_is_the_same_skin(self):
        boundary = draft_components(run_program(TUBE))['Skin']['sheet'][0]
        loft = draft_components(run_program(TUBE.replace("model.boundary_surface('Skin', ['C1', 'C2', 'C3'])",
                                                          "model.loft_surface('Skin', ['C1', 'C2', 'C3'])")))
        np.testing.assert_allclose(loft['Skin']['sheet'][0], boundary, atol=1e-9)

    def test_dir2_curves_through_the_ends_pull_the_side_edges(self):
        code = LINES + ("model.curve('S1', [(0, 0, 0), (0, 3, 5), (0, 0, 10)])\n"
                        "model.curve('S2', [(20, 0, 0), (20, 3, 5), (20, 0, 10)])\n"
                        "model.boundary_surface('Bent', ['L1', 'L2'], ['S1', 'S2'])\n")
        drafted = draft_components(run_program(code))
        vertices = drafted['Bent']['sheet'][0]
        edge = vertices[np.abs(vertices[:, 0]) < 1e-9]
        self.assertAlmostEqual(float(edge[:, 1].max()), 3, delta=0.01)
        self.assertFalse(drafted['Bent']['estimated'])

    def test_curves_that_meet_narrow_the_patch_to_a_point(self):
        code = ("model.curve('Upper', [(0, 0, 0), (10, 4, 0), (20, 0, 0)])\n"
                "model.curve('Mid', [(0, 0, 0), (10, 2, 3), (20, 0, 0)])\n"
                "model.curve('Lower', [(0, 0, 0), (10, 0, 5), (20, 0, 0)])\n"
                "model.boundary_surface('Lens', ['Upper', 'Mid', 'Lower'])\n")
        drafted = draft_components(run_program(code))
        self.assertEqual(drafted.meta['failed'], {})
        vertices = drafted['Lens']['sheet'][0]
        self.assertTrue(np.all(np.isfinite(vertices)))
        np.testing.assert_allclose(vertices[:, 0].min(), 0, atol=1e-9)

    def test_uneven_curves_keep_a_ruled_skin_flat(self):
        code = ("model.curve('R1', [(0, 0, 0), (20, 0, 0)])\nmodel.curve('R2', [(0, 0, 5), (20, 0, 5)])\n"
                "model.curve('R3', [(0, 0, 20), (20, 0, 20)])\n"
                "model.curve('S1', [(0, 0, 0), (0, 0, 20)])\nmodel.curve('S2', [(20, 0, 0), (20, 0, 20)])\n"
                "model.boundary_surface('Plate', ['R1', 'R2', 'R3'], ['S1', 'S2'])\n")
        program = run_program(code)
        vertices = draft_components(program)['Plate']['sheet'][0]
        self.assertLess(float(np.max(np.abs(vertices[:, 1]))), 1e-9)
        self.assertLess(float(np.max(vertices[:, 2])), 20 + 1e-9)
        self.assertEqual(expansion(program)['estimated_created_body_instances'], 0)

    def test_curves_are_shared_not_consumed(self):
        code = LINES + "model.curve('L3', [(0, 0, 20), (20, 0, 20)])\n" + \
            "model.boundary_surface('A', ['L1', 'L2'])\nmodel.boundary_surface('B', ['L2', 'L3'])\n"
        drafted = draft_components(run_program(code))
        self.assertIsNone(drafted['L2']['consumed_by'])
        self.assertEqual(sorted(draft_extents(run_program(code), drafted)['sheets']), ['A', 'B'])


class CheckTests(unittest.TestCase):
    def test_outer_dir2_curve_off_an_end(self):
        code = LINES + ("model.curve('S1', [(0, 0, 0), (0, 0, 10)])\n"
                        "model.curve('S2', [(20.5, 0, 0), (20.5, 0, 10)])\n"
                        "model.boundary_surface('Off', ['L1', 'L2'], ['S1', 'S2'])\n")
        error = failure(self, code, 'BOUNDARY_ENDS_OFF_CURVE')
        self.assertEqual(error.details['end'], 'end')
        self.assertAlmostEqual(error.details['gap_mm'], 0.5, places=4)
        self.assertEqual(error.details['cross_curve'], 'S2')

    def test_a_dir2_curve_that_misses_the_middle_curves(self):
        code = LINES + "model.curve('L3', [(0, 0, 20), (20, 0, 20)])\n" + \
            ("model.curve('S1', [(0, 0, 0), (0, 0, 20)])\nmodel.curve('S2', [(20, 0, 0), (20, 0, 20)])\n"
             "model.curve('Mid', [(10, 0, 0), (10, 1, 10), (10, 0, 20)])\n"
             "model.boundary_surface('Apart', ['L1', 'L2', 'L3'], ['S1', 'Mid', 'S2'])\n")
        error = failure(self, code, 'BOUNDARY_CURVES_APART')
        self.assertEqual((error.details['cross_curve'], error.details['curve']), ('Mid', 'L2'))

    def test_a_guide_must_cross_every_profile(self):
        code = TUBE.replace("skin = model.boundary_surface('Skin', ['C1', 'C2', 'C3'])\n", '') + \
            "model.curve('G', [(0, 8.5, 0), (30, 8.5, 0)])\nmodel.loft_surface('Guided', ['C1', 'C2', 'C3'], guides=['G'])\n"
        failure(self, code, 'LOFT_GUIDE_APART')

    def test_reversed_curves_twist_the_skin(self):
        failure(self, ring('C1', 0, 8, 8) + ring('C2', 15, 8, 8, reverse=True) +
                "model.boundary_surface('Twisted', ['C1', 'C2'])\n", 'SURFACE_CURVE_REVERSED')
        failure(self, LINES.replace("[(0, 0, 10), (20, 0, 10)]", "[(20, 0, 10), (0, 0, 10)]") +
                "model.boundary_surface('Twisted', ['L1', 'L2'])\n", 'SURFACE_CURVE_REVERSED')

    def test_closed_and_open_curves_do_not_mix(self):
        failure(self, ring('C1', 0, 8, 8) + "model.curve('L', [(15, 0, 0), (15, 5, 0)])\n"
                "model.boundary_surface('Mixed', ['C1', 'L'])\n", 'INVALID_SURFACE')

    def test_inputs_are_checked_by_kind(self):
        failure(self, BOX + LINES + "model.boundary_surface('S', ['L1', box])\n", 'INVALID_COMPONENT_TYPE')
        failure(self, BOX + "model.thicken('T', box, 1, toward=(0, 20, 0))\n", 'INVALID_COMPONENT_TYPE')
        failure(self, LINES + "s = model.boundary_surface('S', ['L1', 'L2'])\n"
                "model.combine('U', [s, model.dome('D', 4, 2)])\n", 'INVALID_COMPONENT_TYPE')
        failure(self, BOX + LINES + "s = model.boundary_surface('S', ['L1', 'L2'])\nmodel.mirror('M', [s, box])\n",
                'INVALID_COMPONENT_TYPE')
        failure(self, BOX + BLADE + "model.cut_with_surface('C', blade, box, keep=(0, 5, 0))\n",
                'INVALID_COMPONENT_TYPE')

    def test_one_sided_operations_need_their_side(self):
        failure(self, TUBE + "model.thicken('T', skin, 1)\n", 'INVALID_SURFACE')
        failure(self, TUBE + "model.thicken('T', skin, 1, toward=(15, 0, 0), both=True)\n", 'INVALID_SURFACE')
        failure(self, TUBE + "model.offset_surface('O', skin, 1)\n", 'INVALID_SURFACE')
        failure(self, TUBE + "model.offset_surface('O', skin, -1, toward=(15, 0, 0))\n", 'INVALID_SURFACE')

    def test_consumed_inputs(self):
        failure(self, CLOSED + "model.thicken('T', skin, 1, toward=(15, 0, 0))\n", 'COMPONENT_CONSUMED')
        program = run_program(BOX + BLADE + "model.cut_with_surface('Upper', box, blade, keep=(0, 5, 0))\n"
                              "box2 = model.rounded_prism('Box2', 10, 10, 10, 0, center=(60, 0, 0))\n"
                              "model.cut_with_surface('Box2Upper', box2, blade, keep=(60, 5, 0))\n")
        drafted = draft_components(program)
        self.assertEqual(drafted['Box']['consumed_by'], 'Upper')
        # The first cut leaves the sheet for the second one, which takes it out of the part.
        self.assertEqual(drafted['Blade']['consumed_by'], 'Box2Upper')
        self.assertEqual(drafted['Square']['consumed_by'], 'Blade')

    def test_a_cap_needs_a_planar_loop(self):
        code = LINES + ("model.curve('S1', [(0, 0, 0), (0, 3, 5), (0, 0, 10)])\n"
                        "model.curve('S2', [(20, 0, 0), (20, 3, 5), (20, 0, 10)])\n"
                        "bent = model.boundary_surface('Bent', ['L1', 'L2'], ['S1', 'S2'])\n"
                        "model.planar_surface('Cap', bent, at=(0, 1, 5))\n")
        program = run_program(code)
        drafted = draft_components(program)
        self.assertIn('Cap', drafted.meta['failed'])
        warnings = program_warnings(program, drafted)
        self.assertEqual([(w['code'], w['component'], w['line']) for w in warnings],
                         [('PLANAR_SURFACE_NOT_PLANAR', 'Cap', 6)])
        self.assertGreater(warnings[0]['deviation_mm'], 1)


class SolidTests(unittest.TestCase):
    def test_a_knit_of_a_skin_and_its_caps_is_a_closed_solid(self):
        program = run_program(CLOSED)
        drafted = draft_components(program)
        body = drafted['Body']
        self.assertIsNotNone(body['solid'])
        self.assertAlmostEqual(body['solid'].volume(), math.pi * 64 * 30, delta=0.01 * math.pi * 64 * 30)
        for key in ('Skin', 'CapA', 'CapB'):
            self.assertEqual(drafted[key]['consumed_by'], 'Body')
        extents = draft_extents(program, drafted)
        self.assertEqual(sorted(extents['bodies']), ['Body'])
        self.assertNotIn('sheets', extents)
        np.testing.assert_allclose(extents['bodies']['Body'], [0, -8, -8, 30, 8, 8], atol=0.02)
        self.assertEqual(expansion(program)['estimated_created_body_instances'], 1)

    def test_a_half_and_its_mirror_knit_into_one_solid(self):
        half = [(0, 8, 0), (0, 5.66, 5.66), (0, 0, 8), (0, -5.66, 5.66), (0, -8, 0)]
        code = ''
        for i, x in enumerate((-15, 0, 15), start=1):
            points = [(x, y, z) for _, y, z in half]
            code += f"model.curve('H{i}', {points!r})\n"
        code += ("half = model.boundary_surface('Half', ['H1', 'H2', 'H3'])\n"
                 "other = model.mirror('Other', [half], plane='Front')\n"
                 "shell = model.knit('Shell', [half, other], solid=False)\n"
                 "a = model.planar_surface('EndA', shell, at=(-15, 0, 0))\n"
                 "b = model.planar_surface('EndB', shell, at=(15, 0, 0))\n"
                 "model.knit('Pod', [shell, a, b])\n")
        program = run_program(code)
        drafted = draft_components(program)
        self.assertEqual(drafted['Other']['output'], 'sheet')
        self.assertGreater(float(drafted['Other']['sheet'][0][:, 2].max()), -1e-9)
        self.assertLess(float(drafted['Other']['sheet'][0][:, 2].min()), -7.9)
        self.assertEqual(drafted['Shell']['output'], 'sheet')
        self.assertIsNotNone(drafted['Pod']['solid'], drafted.meta['failed'])
        self.assertEqual(sorted(draft_extents(program, drafted)['bodies']), ['Pod'])

    def test_thicken_inward_is_a_shell(self):
        program = run_program(TUBE + "model.thicken('Wall', skin, 0.8, toward=(15, 0, 0))\n")
        drafted = draft_components(program)
        wall = drafted['Wall']
        expected = math.pi * (64 - 7.2 ** 2) * 30
        self.assertAlmostEqual(wall['solid'].volume(), expected, delta=0.01 * expected)
        self.assertTrue(wall['estimated'])
        np.testing.assert_allclose(draft_extents(program, drafted)['bodies']['Wall'], [0, -8, -8, 30, 8, 8], atol=0.02)
        both = draft_components(run_program(TUBE + "model.thicken('Wall', skin, 0.8, both=True)\n"))['Wall']
        expected = math.pi * (8.8 ** 2 - 7.2 ** 2) * 30
        self.assertAlmostEqual(both['solid'].volume(), expected, delta=0.01 * expected)
        outward = draft_components(run_program(TUBE + "model.thicken('Wall', skin, 0.8, toward=(15, 20, 0))\n"))
        self.assertAlmostEqual(float(outward['Wall']['solid'].bounding_box()[4]), 8.8, delta=0.02)

    def test_a_cut_keeps_the_side_of_keep(self):
        program = run_program(BOX + BLADE + "model.cut_with_surface('Upper', box, blade, keep=(0, 5, 0))\n")
        drafted = draft_components(program)
        self.assertAlmostEqual(drafted['Upper']['solid'].volume(), 40 * 8 * 30, delta=1)
        extents = draft_extents(program, drafted)
        np.testing.assert_allclose(extents['bodies']['Upper'], [-20, 2, -15, 20, 10, 15], atol=0.01)
        # The last cut that uses the sheet takes it out of the part; keep_sheet leaves it there.
        self.assertNotIn('sheets', extents)
        self.assertEqual(drafted['Blade']['consumed_by'], 'Upper')
        kept = run_program(BOX + BLADE + "model.cut_with_surface('Upper', box, blade, keep=(0, 5, 0), keep_sheet=True)\n")
        self.assertEqual(draft_extents(kept, draft_components(kept))['sheets'], {'Blade': [-30, 2, -30, 30, 2, 30]})
        lower = draft_components(run_program(BOX + BLADE + "model.cut_with_surface('Lower', box, blade, "
                                                           "keep=(0, -5, 0))\n"))
        self.assertAlmostEqual(lower['Lower']['solid'].volume(), 40 * 12 * 30, delta=1)

    def test_an_offset_moves_toward_its_point(self):
        drafted = draft_components(run_program(TUBE + "model.offset_surface('Out', skin, 2, toward=(15, 0, 20))\n"))
        vertices = drafted['Out']['sheet'][0]
        self.assertLess(float(np.max(np.abs(np.hypot(vertices[:, 1], vertices[:, 2]) - 10))), 0.02)
        self.assertIsNone(drafted['Skin']['consumed_by'])
        self.assertTrue(drafted['Out']['estimated'])
        # A copy (distance 0) is exact: measured natively, the same area and the same heights (MCP check 6.39).
        copy = draft_components(run_program(TUBE + "model.offset_surface('Copy', skin, 0)\n"))['Copy']
        self.assertFalse(copy['estimated'])
        np.testing.assert_allclose(copy['sheet'][0], drafted['Skin']['sheet'][0], atol=1e-9)

    def test_dir2_curves_through_both_ends_make_a_coons_patch(self):
        # Measured through MCP (6.39): the native boundary surface of this patch is 5.000 high at the centre and
        # within 0.015 mm of the draft at eight points (the facets of the draft lie below the true surface).
        code = ("model.curve('L1', [(50, 0, -10), (60, 2, -10), (70, 0, -10)])\n"
                "model.curve('L2', [(50, 0, 10), (60, 2, 10), (70, 0, 10)])\n"
                "model.curve('S1', [(50, 0, -10), (50, 3, 0), (50, 0, 10)])\n"
                "model.curve('S2', [(70, 0, -10), (70, 3, 0), (70, 0, 10)])\n"
                "model.boundary_surface('Roof', ['L1', 'L2'], ['S1', 'S2'])\n")
        roof = draft_components(run_program(code))['Roof']
        self.assertFalse(roof['estimated'])
        import trimesh
        mesh = trimesh.Trimesh(*roof['sheet'], process=False)
        points = [[55, 20, 5], [52, 20, 0], [60, 20, 8], [60, 20, 0], [68, 20, 9], [62, 20, 2]]
        native = [3.4375, 3.592, 2.888, 5.0, 1.0405, 4.72]
        locations, rays, _ = mesh.ray.intersects_location(np.array(points, float),
                                                          np.tile([0., -1., 0.], (len(points), 1)))
        heights = dict(zip(rays.tolist(), locations[:, 1].tolist()))
        for index, value in enumerate(native):
            self.assertAlmostEqual(heights[index], value, delta=0.02)


class WarningTests(unittest.TestCase):
    def test_dir2_across_more_than_two_dir1_curves_warns(self):
        code = LINES + "model.curve('L3', [(0, 0, 20), (20, 0, 20)])\n" + \
            ("model.curve('S1', [(0, 0, 0), (0, 0, 20)])\nmodel.curve('S2', [(20, 0, 0), (20, 0, 20)])\n"
             "model.boundary_surface('Rippled', ['L1', 'L2', 'L3'], ['S1', 'S2'])\n")
        program = run_program(code)
        warnings = program_warnings(program, draft_components(program))
        self.assertEqual([w['code'] for w in warnings], ['BOUNDARY_DIR2_RIPPLE_RISK'])
        self.assertEqual(warnings[0]['line'], 6)
        self.assertEqual(program_warnings(run_program(LINES + "model.curve('L3', [(0, 0, 20), (20, 0, 20)])\n"
                                                      "model.boundary_surface('Clean', ['L1', 'L2', 'L3'])\n")), [])

    def test_a_corner_inside_another_edge_warns(self):
        code = ("a = model.outline('A', 'Front', [('line', (0, 0), (20, 0)), ('line', (20, 0), (20, 10)), "
                "('line', (20, 10), (0, 10)), ('line', (0, 10), (0, 0))])\n"
                "b = model.outline('B', 'Front', [('line', (0, 10), (10, 10)), ('line', (10, 10), (10, 20)), "
                "('line', (10, 20), (0, 20)), ('line', (0, 20), (0, 10))])\n"
                "sa = model.planar_surface('SA', a)\nsb = model.planar_surface('SB', b)\n"
                "model.knit('Joined', [sa, sb], solid=False)\n")
        program = run_program(code)
        warnings = program_warnings(program, draft_components(program))
        self.assertEqual({w['code'] for w in warnings}, {'KNIT_T_JUNCTION'})
        self.assertEqual(warnings[0]['sheets'], ['SB', 'SA'])
        np.testing.assert_allclose(warnings[0]['at'], [10, 10, 0], atol=1e-6)
        self.assertEqual(program_warnings(run_program(CLOSED), draft_components(run_program(CLOSED))), [])


class RecipeTests(unittest.TestCase):
    def test_recipes_and_an_edit_of_one_curve(self):
        def specs(bulge):
            code = CLOSED.replace(ring('C2', 15, 8, 8), ring('C2', 15, bulge, 8)) + \
                "model.rounded_prism('Witness', 4, 4, 4, 0, center=(60, 0, 0))\n"
            return plan_recipes(run_program(code), {})
        before, after = specs(8), specs(9)
        body = next(s for s in before if s['id'] == 'Body')
        self.assertEqual(body['consumes'], ['Skin', 'CapA', 'CapB'])
        self.assertEqual(next(s for s in before if s['id'] == 'CapA')['live_hosts'], ['Skin'])
        self.assertIn('freeform', next(s for s in topology(before) if s['id'] == 'Skin'))
        plan = reconcile_plan(before, after)
        self.assertEqual(plan['build'], ['C2', 'Skin', 'CapA', 'CapB', 'Body'])
        for key in ('C1', 'C3', 'Witness'):
            self.assertIn(key, plan['preserve'])

    def test_sheet_plans_round_trip(self):
        program = run_program(CLOSED + "model.thicken('T', model.offset_surface('O', model.boundary_surface("
                                       "'S2', ['C1', 'C2']), 1, toward=(5, 0, 0)), 0.5, both=True)\n")
        for spec in plan_recipes(program, {}):
            if spec['kind'] in ss.SHEET_OUTPUT_KINDS | {'knit', 'thicken'}:
                self.assertIn('freeform', spec)
        self.assertEqual(ss.sheet_output('knit', {'solid': False}), 'sheet')
        self.assertEqual(ss.sheet_output('thicken', {}), 'solid')


class CompactAnswerTests(unittest.TestCase):
    """Found in the MCP check of 6.39.0rc1: the compact answers hid the surface bodies."""

    def test_the_context_summary_names_the_surface_bodies(self):
        from solidworks_mcp.shape_responses import compact_context
        data = {'mcp_version': 'x', 'body_state': {'bodies': [{'name': 'Pod', 'face_count': 3, 'bbox': None}],
                                                   'surface_bodies': [{'name': 'Roof', 'visible': False}]}}
        summary = compact_context(data)
        self.assertEqual([body['name'] for body in summary['bodies']], ['Pod'])
        self.assertEqual(summary['surface_bodies'], [{'name': 'Roof', 'visible': False}])
        self.assertNotIn('surface_bodies', compact_context({'body_state': {'bodies': []}}))

    def test_a_component_record_keeps_its_sheets_only_when_it_has_some(self):
        from solidworks_mcp.shape_responses import compact_component
        self.assertEqual(compact_component({'kind': 'boundary_surface', 'bodies': [], 'sheets': ['Roof'],
                                            'area_mm2': 429.8}),
                         {'kind': 'boundary_surface', 'bodies': [], 'sheets': ['Roof']})
        self.assertEqual(compact_component({'kind': 'knit', 'bodies': ['Pod'], 'sheets': []}),
                         {'kind': 'knit', 'bodies': ['Pod']})


if __name__ == '__main__':
    unittest.main()
