"""Recipes of shape programs: recess, inlay, raised strip, facet."""
import math
import unittest

import numpy as np

from solidworks_mcp.shape_checks import program_warnings
from solidworks_mcp.shape_draft import draft_components, draft_extents
from solidworks_mcp.shape_equations import plan_recipes
from solidworks_mcp.shape_program import ProgramError, run_program
from solidworks_mcp.shape_reconcile import reconcile_plan

BOX = ("box = model.rounded_prism('Box', 40, 30, 20, 0, center=(0, 10, 0), axis='Y')\n"      # X +-20, Y 0..20, Z +-15
       "top = model.plane('Top20', origin=(0, 20, 0), normal=(0, 1, 0))\n")                   # (u, v) = (x, -z)
RECT = "[('line', (-6, -4), (6, -4)), ('line', (6, -4), (6, 4)), ('line', (6, 4), (-6, 4)), ('line', (-6, 4), (-6, -4))]"
TAN25 = math.tan(math.radians(25))


def failure(test, code, expected):
    with test.assertRaises(ProgramError) as caught:
        run_program(code)
    test.assertEqual(caught.exception.code, expected, (caught.exception, caught.exception.details))
    return caught.exception


def frustum(a, b, h, grow):
    """Volume of a rectangular frustum a x b at its base whose half widths grow by grow per mm of height."""
    g = grow * h
    return h * (a * b + (a + b) * g + 4 / 3 * g * g)


def drafted(code):
    program = run_program(code)
    items = draft_components(program)
    return program, items, draft_extents(program, items)


class RecessTests(unittest.TestCase):
    def test_a_flat_floor_with_drafted_walls(self):
        program, items, extents = drafted(BOX + f"model.recess('Niche', box, model.outline('NicheOutline', top, {RECT}), "
                                          "depth=3, draft=25)\n")
        self.assertEqual(items.meta['failed'], {})
        removed = 40 * 30 * 20 - items['Niche']['solid'].volume()
        self.assertAlmostEqual(removed, frustum(12, 8, 3, TAN25), delta=0.01 * removed)
        self.assertEqual(sorted(extents['bodies']), ['Niche'])
        self.assertFalse(items['Niche']['estimated'])
        self.assertEqual(items['Box']['consumed_by'], 'Niche')
        recipe = program['recipes'][0]
        self.assertEqual((recipe['kind'], recipe['host'], recipe['outline'], recipe['floor']),
                         ('recess', 'Box', 'NicheOutline', 'plane'))
        self.assertEqual(recipe['nodes'], ['Niche_Floor', 'Niche_FloorOutline', 'Niche'])
        np.testing.assert_allclose(recipe['into'], [0, -1, 0])
        self.assertEqual(program_warnings(program, items), [])

    def test_the_floor_outline_in_model_coordinates_moves_with_the_floor(self):
        model_rect = ("[('line', (-6, 20, 4), (6, 20, 4)), ('line', (6, 20, 4), (6, 20, -4)), "
                      "('line', (6, 20, -4), (-6, 20, -4)), ('line', (-6, 20, -4), (-6, 20, 4))]")
        _, items, _ = drafted(BOX + f"model.recess('Niche', box, model.outline('NicheOutline', top, {model_rect}, "
                                    "coords='model'), depth=3)\n")
        self.assertAlmostEqual(40 * 30 * 20 - items['Niche']['solid'].volume(), 12 * 8 * 3, delta=0.01)

    def test_a_floor_that_follows_the_face(self):
        code = ("knob = model.revolve('Knob', [(0, 10), (30, 10)], axis='Z')\n"           # a cylinder r 10 along Z
                "above = model.plane('Above', origin=(0, 12, 15), normal=(0, 1, 0))\n"
                f"model.recess('Groove', knob, model.outline('GrooveOutline', above, {RECT}), depth=1, floor='offset')\n")
        program, items, extents = drafted(code)
        self.assertTrue(items['Groove']['estimated'])
        np.testing.assert_allclose(extents['bodies']['Groove'], [-10, -10, 0, 10, 10, 30], atol=0.05)
        failure(self, code.replace("floor='offset'", "floor='offset', draft=10"), 'INVALID_RECIPE')
        failure(self, code.replace("floor='offset'", "floor='bottom'"), 'INVALID_RECIPE')

    def test_inputs_are_checked(self):
        outline = f"model.outline('O', top, {RECT})"
        failure(self, BOX + f"model.recess('R', box, {outline}, depth=0)\n", 'INVALID_RECIPE')
        failure(self, BOX + f"model.recess('R', box, {outline}, depth=2, draft=95)\n", 'INVALID_RECIPE')
        failure(self, BOX + f"model.recess('R', box, {outline}, depth=2, direction=(1, 0, 0))\n", 'INVALID_DIRECTION')
        failure(self, BOX + "model.recess('R', box, top, depth=2)\n", 'INVALID_COMPONENT_TYPE')
        failure(self, BOX + f"o = {outline}\nmodel.recess('R', box, o, depth=2)\nmodel.recess('S', 'R', o, depth=1)\n",
                'COMPONENT_CONSUMED')

    def test_a_plane_normal_into_the_host_is_reported(self):
        down = BOX.replace("normal=(0, 1, 0)", "normal=(0, -1, 0)")
        program, items, _ = drafted(down + f"model.recess('Niche', box, model.outline('NicheOutline', top, {RECT}), "
                                           "depth=3)\n")
        warnings = program_warnings(program, items)
        # The floor 3 mm above the box: the cut from it would run through the whole box.
        self.assertEqual([(w['code'], w['component'], w['line']) for w in warnings],
                         [('RECIPE_FLOOR_OUTSIDE', 'Niche', 3)])
        np.testing.assert_allclose(warnings[0]['into'], [0, 1, 0])
        program, items, _ = drafted(down + f"model.recess('Niche', box, model.outline('NicheOutline', top, {RECT}), "
                                           "depth=3, direction=(0, -1, 0))\n")
        self.assertEqual(program_warnings(program, items), [])
        self.assertLess(items['Niche']['solid'].volume(), 40 * 30 * 20 - 1)


class InlayTests(unittest.TestCase):
    def test_a_pocket_and_the_inlay_in_it(self):
        program, items, extents = drafted(BOX + f"rest, glass = model.inlay('Glass', box, model.outline('GlassOutline', "
                                          f"top, {RECT}))\n")
        self.assertEqual(items.meta['failed'], {})
        self.assertEqual(sorted(extents['bodies']), ['Glass', 'Glass_Pocket'])
        np.testing.assert_allclose(extents['bodies']['Glass'], [-6, 18.9, -4, 6, 19.7, 4], atol=0.01)
        self.assertAlmostEqual(items['Glass']['solid'].volume(), 12 * 8 * 0.8, delta=0.05)
        self.assertAlmostEqual(40 * 30 * 20 - items['Glass_Pocket']['solid'].volume(), 12 * 8 * 1.1, delta=0.05)
        self.assertEqual(program['recipes'][0]['nodes'], ['Glass_BlankOutline', 'Glass_TopOutline', 'Glass_Pocket',
                                                          'Glass_Blank', 'Glass'])
        self.assertEqual(program_warnings(program, items), [])

    def test_an_inlay_standing_proud(self):
        raised = BOX.replace("origin=(0, 20, 0)", "origin=(0, 25, 0)")
        _, items, extents = drafted(raised + f"model.inlay('Lens', box, model.outline('LensOutline', top, {RECT}), "
                                             "thickness=1, proud=0.4)\n")
        np.testing.assert_allclose(extents['bodies']['Lens'], [-6, 19.4, -4, 6, 20.4, 4], atol=0.01)
        failure(self, raised + f"model.inlay('Lens', box, model.outline('LensOutline', top, {RECT}), thickness=1, "
                               "proud=1)\n", 'INVALID_RECIPE')
        failure(self, raised + f"model.inlay('Lens', box, model.outline('LensOutline', top, {RECT}), inset=-1)\n",
                'INVALID_RECIPE')


class StripAndFacetTests(unittest.TestCase):
    def test_a_strip_stands_on_the_face(self):
        above = BOX.replace("origin=(0, 20, 0)", "origin=(0, 30, 0)")
        program, items, extents = drafted(above + f"model.raised_strip('Trim', box, model.outline('TrimOutline', top, "
                                          f"{RECT}), 0.35)\n")
        np.testing.assert_allclose(extents['bodies']['Trim'], [-6, 20, -4, 6, 20.35, 4], atol=0.01)
        self.assertEqual(sorted(extents['bodies']), ['Box', 'Trim'])
        self.assertIsNone(items['Box']['consumed_by'])
        self.assertAlmostEqual(items['Trim']['solid'].volume(), 12 * 8 * 0.35, delta=0.02)

    def test_a_facet_cuts_a_corner_flat(self):
        # A plane through (20, 14, 0) and (14, 20, 0) with its normal (1, 1, 0) out of the box: a wedge 6 x 6 x 30.
        code = (BOX + "slant = model.plane('Slant', origin=(17, 17, 0), normal=(1, 1, 0))\n"
                "corner = model.outline('Corner', slant, [('circle', (0, 0), 25)])\n"
                "model.facet('Chamfered', box, corner)\n")
        program, items, extents = drafted(code)
        self.assertAlmostEqual(40 * 30 * 20 - items['Chamfered']['solid'].volume(), 0.5 * 6 * 6 * 30, delta=0.5)
        self.assertEqual(program_warnings(program, items), [])
        program, items, _ = drafted(code.replace("normal=(1, 1, 0)", "normal=(-1, -1, 0)"))
        self.assertEqual([w['code'] for w in program_warnings(program, items)], ['RECIPE_REMOVES_MOST'])
        program, items, _ = drafted(code.replace("normal=(1, 1, 0)", "normal=(-1, -1, 0)").replace(
            "model.facet('Chamfered', box, corner)", "model.facet('Chamfered', box, corner, direction=(-1, -1, 0))"))
        self.assertEqual(program_warnings(program, items), [])
        self.assertAlmostEqual(40 * 30 * 20 - items['Chamfered']['solid'].volume(), 0.5 * 6 * 6 * 30, delta=0.5)

    def test_an_inlay_beside_its_host_changes_nothing(self):
        beside = BOX.replace("origin=(0, 20, 0)", "origin=(0, 20, 0)") + \
            "far = model.outline('Far', top, [('circle', (80, 0), 4)])\n"
        program, items, _ = drafted(beside + "model.inlay('Glass', box, far)\n")
        codes = [w['code'] for w in program_warnings(program, items)]
        self.assertIn('RECIPE_NO_EFFECT', codes)


class RecipeEditTests(unittest.TestCase):
    def specs(self, depth, x=0):
        program = run_program(BOX + f"o = model.outline('O', top, [('circle', ({x}, 0), 5)])\n"
                              f"model.recess('Niche', box, o, depth={depth}, draft=20)\n"
                              "model.rounded_prism('Witness', 4, 4, 4, 0, center=(60, 0, 0))\n")
        return plan_recipes(program, {})

    def test_a_deeper_recess_rebuilds_its_floor_and_cut_only(self):
        plan = reconcile_plan(self.specs(2), self.specs(3))
        self.assertEqual(plan['build'], ['Niche_Floor', 'Niche_FloorOutline', 'Niche'])
        for key in ('Box', 'O', 'Witness'):
            self.assertIn(key, plan['preserve'])

    def test_a_moved_outline_rebuilds_the_recess(self):
        plan = reconcile_plan(self.specs(2), self.specs(2, x=4))
        self.assertEqual(plan['build'], ['O', 'Niche_FloorOutline', 'Niche'])


class GrooveTests(unittest.TestCase):
    ARC = ("knob = model.revolve('Knob', [(0, 10), (30, 10)])\n"
           "points = [(10 * sin(radians(a)), 15, 10 * cos(radians(a))) for a in range(-80, 81, 20)]\n")

    def plan(self, code):
        program = run_program(code)
        return program, next(s for s in plan_recipes(program, {}) if s['kind'] == 'groove')

    def test_a_long_line_is_cut_in_pieces(self):
        program, spec = self.plan(self.ARC + "model.groove('Gap', knob, points, max_piece_mm=10)\n")
        plan = spec['freeform']
        self.assertEqual((plan['runs'], len(plan['pieces'])), (1, 3))       # 27.9 mm of arc
        lengths = [sum(math.dist(a, b) for a, b in zip(p['samples'], p['samples'][1:])) for p in plan['pieces']]
        self.assertLessEqual(max(lengths), 10 + 1e-6)
        self.assertAlmostEqual(sum(lengths), 10 * math.radians(160), delta=0.05)
        for first, second in zip(plan['pieces'], plan['pieces'][1:]):
            np.testing.assert_allclose(first['samples'][-1], second['samples'][0])
        self.assertEqual((plan['width'], plan['depth'], plan['sink_mm']), (0.3, 0.15, 0))
        self.assertEqual(spec['consumes'], ['Knob'])
        self.assertEqual(spec['live_hosts'], ['Knob'])
        self.assertIn('host_state', plan)
        items = draft_components(program)
        self.assertTrue(items['Gap']['estimated'])
        self.assertEqual(items['Knob']['consumed_by'], 'Gap')
        self.assertEqual(sorted(draft_extents(program, items)['bodies']), ['Gap'])
        self.assertEqual(program['recipes'][0]['kind'], 'groove')

    def test_a_kink_starts_a_new_piece(self):
        code = (BOX + "model.groove('Vee', box, [(-10, 20, -8), (0, 20, 0), (10, 20, -8)], direction=(0, -1, 0))\n")
        _, spec = self.plan(code)
        pieces = spec['freeform']['pieces']
        self.assertEqual((spec['freeform']['runs'], len(pieces)), (2, 2))
        np.testing.assert_allclose(pieces[0]['samples'][-1], (0, 20, 0), atol=1e-9)
        np.testing.assert_allclose(pieces[1]['samples'][0], (0, 20, 0), atol=1e-9)
        # Each run is straight: a spline through two points, no overshoot at the corner.
        for piece in pieces:
            self.assertLess(max(abs(p[1] - 20) for p in piece['samples']), 1e-9)

    def test_depth_and_inputs(self):
        _, spec = self.plan(BOX + "model.groove('Deep', box, [(-10, 20, 0), (10, 20, 0)], width=0.4, depth=0.3, "
                                  "direction=(0, -1, 0))\n")
        self.assertAlmostEqual(spec['freeform']['sink_mm'], 0.1)
        failure(self, BOX + "model.groove('G', box, [(-10, 20, 0), (10, 20, 0)], depth=0.2)\n", 'INVALID_RECIPE')
        failure(self, BOX + "model.groove('G', box, [(-10, 20, 0), (10, 20, 0)], width=0.3, depth=0.3, "
                            "direction=(0, -1, 0))\n", 'INVALID_RECIPE')
        failure(self, BOX + "model.groove('G', box, [(-10, 20, 0), (10, 20, 0)], width=0)\n", 'INVALID_RECIPE')
        failure(self, BOX + "model.groove('G', box, [(-10, 20, 0), (-10, 20, 0)])\n", 'INVALID_CURVE')
        failure(self, BOX + "model.groove('G', box, [(-10, 20, 0), (10, 20, 0)], max_piece_mm=0.5)\n",
                'INVALID_RECIPE')
        failure(self, BOX + "other = model.rounded_prism('Other', 4, 4, 4, 0, center=(60, 0, 0))\n"
                "pair = model.combine('Pair', [box, other], expected_bodies=2)\n"
                "model.groove('G', pair, [(-10, 20, 0), (10, 20, 0)])\n", 'GROOVE_BODY_SCOPE')

    def test_a_changed_host_rebuilds_the_groove(self):
        def specs(height):
            return plan_recipes(run_program(BOX.replace("40, 30, 20, 0", f"40, 30, {height}, 0") +
                                            "model.groove('G', box, [(-10, 20, 0), (10, 20, 0)], "
                                            "direction=(0, -1, 0))\n"
                                            "model.rounded_prism('Witness', 4, 4, 4, 0, center=(60, 0, 0))\n"), {})
        plan = reconcile_plan(specs(20), specs(21))
        self.assertIn('G', plan['build'])
        self.assertIn('Witness', plan['preserve'])


class FaceWithoutOriginTests(unittest.TestCase):
    def test_the_face_ray_starts_inside_the_profile(self):
        code = (BOX + "o = model.outline('O', top, [('circle', (7, -3), 2)])\n"
                "model.extrude('Pit', o, operation='cut', direction=(0, -1, 0), "
                "until=('offset_from_face', model.face(box, direction=(0, -1, 0)), -2), scope=[box])\n")
        program = run_program(code)
        spec = next(s for s in plan_recipes(program, {}) if s['id'] == 'Pit')
        np.testing.assert_allclose(spec['freeform']['end']['face']['origin'], [7, 20, 3], atol=1e-9)
        _, items, extents = drafted(code)
        self.assertAlmostEqual(40 * 30 * 20 - items['Pit']['solid'].volume(), math.pi * 4 * 2, delta=0.1)


if __name__ == '__main__':
    unittest.main()
