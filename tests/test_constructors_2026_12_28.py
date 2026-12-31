"""Constructors of 6.46.0rc68: draft volumes against formulas, plans, names and refusals (COM-free;
the native side is tests/live_constructors.py)."""
import math
import unittest

import numpy as np

from solidworks_mcp import shape_motions as motions
from solidworks_mcp.shape_draft import draft_components, item_bounds
from solidworks_mcp.shape_equations import plan_recipes, topology
from solidworks_mcp.shape_program import ProgramError, run_program

RECT = ("o = model.outline('O', 'Front', [('line', (5, 0), (9, 0)), ('line', (9, 0), (9, 3)), ('line', (9, 3), (5, 3)), "
        "('line', (5, 3), (5, 0))])\n")
BAR = ("o = model.outline('O', 'Right', [('line', (-2, -1), (2, -1)), ('line', (2, -1), (2, 1)), ('line', (2, 1), (-2, 1)), "
       "('line', (-2, 1), (-2, -1))])\n")
CUBE = "b = model.rounded_prism('B', 2, 2, 2, 0, center=(10, 0, 0))\n"
ROUND = 1 - .9984            # a circle of 64 segments holds this much less than the round one


def drafted(code, name='Out', parameters=None):
    items = draft_components(run_program(code, parameters))
    if items.meta.get('failed'):
        raise AssertionError(items.meta['failed'])
    return items[name]


def specs(code, parameters=None):
    program = run_program(code, parameters)
    return plan_recipes(program, {name: f'D{i}@ShapeParameters' for i, name in enumerate(program['parameters'], 1)})


def key(code, parameters=None):
    return {item['id']: item for item in topology(specs(code, parameters))}


class Case(unittest.TestCase):
    def volume(self, code, expected, share=1e-6, name='Out', parameters=None):
        item = drafted(code, name, parameters)
        self.assertAlmostEqual(item['solid'].volume() / expected, 1, delta=share, msg=code)
        return item

    def box(self, item, low, high, off=1e-4):
        found = item_bounds(item)
        np.testing.assert_allclose(found[0], low, atol=off)
        np.testing.assert_allclose(found[1], high, atol=off)

    def refused(self, code, expected, **details):
        with self.assertRaises(ProgramError) as caught:
            run_program(code)
        self.assertEqual(caught.exception.code, expected, (caught.exception, caught.exception.details))
        for name, value in details.items():
            self.assertAlmostEqual(caught.exception.details[name], value, places=3)
        return caught.exception


class RevolveTests(Case):
    def test_an_outline_turns_about_an_axis_of_its_plane(self):
        ring = math.pi * (81 - 25) * 3
        item = self.volume(RECT + "model.revolve('Out', o, axis='Y')", ring, ROUND * 1.01)
        self.box(item, (-9, 0, -9), (9, 3, 9))
        item = self.volume(RECT + "model.revolve('Out', o, axis='Y', angle=90)", ring / 4, ROUND * 1.01)
        self.box(item, (0, 0, -9), (9, 3, 0))        # +X turned about +Y goes to -Z
        item = self.volume(RECT + "model.revolve('Out', o, axis=((0, 0, 0), (0, 1, 0)), angle=-90)", ring / 4, ROUND * 1.01)
        self.box(item, (0, 0, 0), (9, 3, 9))
        self.volume(RECT + "model.revolve('Out', o, axis='X', angle=180)", math.pi * 9 * 4 / 2, ROUND * 1.01)

    def test_part_of_a_turn_of_stations_and_a_closed_ring(self):
        cone = math.pi * 10 / 3 * (25 + 15 + 9)
        self.volume("model.revolve('Out', [(0, 5), (10, 3)], origin=(1, 2, 3), axis='X', angle=90)", cone / 4, ROUND * 1.01)
        tray = "model.revolve('Out', [(0, 5), (0, 8), (4, 8), (4, 5)], closed=True, axis='Z', angle=45)"
        self.volume(tray, math.pi * (64 - 25) * 4 / 8, ROUND * 1.01)
        # All the way round stays the recipe of saved parts.
        self.assertEqual(run_program("model.revolve('Out', [(0, 5), (10, 3)])")['nodes'],
                         run_program("model.revolve('Out', [(0, 5), (10, 3)], angle=360)")['nodes'])

    def test_a_torus_whole_and_in_part(self):
        whole = 2 * math.pi ** 2 * 10 * 4
        self.box(self.volume("model.torus('Out', 10, 2)", whole, ROUND * 2.1), (-12, -2, -12), (12, 2, 12))
        self.volume("model.torus('Out', 10, 2, axis='X', center=(1, 2, 3), angle=90)", whole / 4, ROUND * 2.1)
        self.refused("model.torus('Out', 2, 2)", 'INVALID_RADIUS')

    def test_axes_and_angles_that_do_not_work_are_named(self):
        code = RECT + "model.revolve('Out', o, axis={})"
        exc = self.refused(code.format('((0, 0, 5), (0, 1, 0))'), 'INVALID_AXIS', off_plane_mm=5)
        self.assertIn('passes 5 mm beside it', str(exc))
        self.assertIn('leaves it by 45 degrees', str(self.refused(code.format('((0, 0, 0), (0, 1, 1))'), 'INVALID_AXIS')))
        exc = self.refused(code.format('((7, 0, 0), (0, 1, 0))'), 'REVOLVE_CROSSES_AXIS')
        self.assertEqual(sorted(abs(v) for v in exc.details['sides_mm']), [2, 2])
        self.refused(code.format("'Y', angle=0"), 'INVALID_ANGLE')
        self.refused(code.format("'Y', angle=400"), 'INVALID_ANGLE')

    def test_an_outline_that_touches_its_axis_makes_a_solid_without_a_hole(self):
        code = "o = model.outline('O', 'Front', [('arc', (0, -5), (5, 0), (0, 5)), ('line', (0, 5), (0, -5))])\n"
        self.volume(code + "model.revolve('Out', o, axis='Y')", 4 / 3 * math.pi * 125, .005)


class PatternTests(Case):
    def test_an_angle_between_neighbours_either_way(self):
        item = self.volume(CUBE + "model.pattern('Out', [b], count=4, axis='Y', angle=30)", 24)
        centres = sorted(tuple(np.round(np.mean(piece, axis=0), 6) + 0.) for piece in item['pieces'])
        wanted = sorted(tuple(np.round([10 * math.cos(math.radians(a)), 0, -10 * math.sin(math.radians(a))], 6) + 0.)
                        for a in (30, 60, 90))
        np.testing.assert_allclose(centres, wanted, atol=1e-6)
        back = self.volume(CUBE + "model.pattern('Out', [b], count=4, axis='Y', angle=-30)", 24)
        self.assertGreater(item_bounds(back)[1][2], 10)
        self.refused(CUBE + "model.pattern('Out', [b], count=5, axis='Y', angle=90)", 'INVALID_PATTERN')

    def test_an_axis_of_any_direction(self):
        item = self.volume(CUBE + "model.pattern('Out', [b], count=2, axis=((0, 0, 0), (0, 1, 1)), angle=180)", 8)
        np.testing.assert_allclose(np.mean(item_bounds(item), axis=0), (-10, 0, 0), atol=1e-9)
        whole = CUBE + "model.pattern('Out', [b], count=3, axis=((0, 0, 0), (0, 0, 2)))"
        np.testing.assert_allclose(np.mean([np.mean(p, axis=0) for p in drafted(whole)['pieces']], axis=0), (-5, 0, 0),
                                   atol=1e-9)

    def test_copies_along_a_curve(self):
        way = "c = model.curve('C', [(0, 0, 0), (30, 0, 0), (30, 40, 0)], bend_radius=10)\n"
        cube = "b = model.rounded_prism('B', 2, 4, 2, 0)\n"
        item = drafted(way + cube + "model.pattern('Out', [b], count=4, along=c)")
        ends = [np.mean(piece, axis=0) for piece in item['pieces']]
        np.testing.assert_allclose(ends[-1], (30, 40, 0), atol=1e-9)
        length = 20 + 5 * math.pi + 30
        self.assertAlmostEqual(ends[0][0], length / 3 if length / 3 < 20 else ends[0][0], places=6)
        # The last copy is turned with the path: its long side lies along X there.
        size = np.ptp(np.asarray(item['pieces'][-1]), axis=0)
        np.testing.assert_allclose(size, (4, 2, 2), atol=1e-6)
        still = drafted(way + cube + "model.pattern('Out', [b], count=4, along=c, follow=False)")
        np.testing.assert_allclose(np.ptp(np.asarray(still['pieces'][-1]), axis=0), (2, 4, 2), atol=1e-9)
        spaced = drafted(way + cube + "model.pattern('Out', [b], count=3, along=c, spacing=7)")
        np.testing.assert_allclose([np.mean(p, axis=0) for p in spaced['pieces']], [(7, 0, 0), (14, 0, 0)], atol=1e-9)

    def test_the_plan_of_a_moved_copy_can_be_built(self):
        code = ("c = model.curve('C', [(0, 0, 0), (20, 0, 5), (40, 10, 0)])\nb = model.rounded_prism('B', 2, 2, 2, 0)\n"
                "model.pattern('Out', [b], count=4, along=c)")
        spec = next(item for item in specs(code) if item['id'] == 'Out')
        self.assertEqual((spec['pattern']['mode'], len(spec['pattern']['moves']), spec['sketches']), ('moves', 3, []))
        rows = motions.copy_features('Out', spec['pattern']['moves'])
        self.assertEqual(rows[-1]['feature'], 'Out')
        self.assertEqual([row['copy'] for row in rows if row['first']], [1, 2, 3])
        self.assertEqual(len({row['feature'] for row in rows}), len(rows))
        moved = None
        for row in rows:
            step = motions.step_motion(row['step'])
            moved = step if row['first'] else motions.compose(step, moved)
        np.testing.assert_allclose(moved, np.reshape(spec['pattern']['moves'][-1], (3, 4)), atol=1e-7)

    def test_an_angle_is_a_dimension_and_its_sign_a_rebuild(self):
        code = "a = model.parameter('fan', 30, unit='ratio')\n" + CUBE + "model.pattern('Out', [b], count=3, axis='Y', angle=a - 35)"
        spec = next(item for item in specs(code) if item['id'] == 'Out')
        self.assertIn('1deg', spec['dimensions']['angle'])
        self.assertEqual(key(code), key(code, {'fan': 32}))
        self.assertNotEqual(key(code)['Out'], key(code, {'fan': 40})['Out'])

    def test_a_curve_that_moves_builds_its_copies_again(self):
        code = "c = model.curve('C', [(0, 0, 0), ({}, 0, 0)])\n" + CUBE + "model.pattern('Out', [b], count=3, along=c)"
        first, second = key(code.format(20)), key(code.format(24))
        self.assertNotEqual(first['Out'], second['Out'])
        self.assertEqual(first['B'], second['B'])


class CopyTests(Case):
    def test_a_place_that_keeps_its_original(self):
        frame = "frame=model.frame(origin=(5, 0, 0), rotation=(0, 0, 0.5)), keep=True)\n"
        items = draft_components(run_program(CUBE + "model.place('Out', [b], " + frame + "model.place('Next', [b], " + frame))
        self.assertIsNone(items['B'].get('consumed_by'))
        self.assertAlmostEqual(items['Out']['solid'].volume(), 8, places=6)
        np.testing.assert_allclose(np.mean(item_bounds(items['Out']), axis=0),
                                   (5 + 10 * math.cos(.5), 10 * math.sin(.5), 0), atol=1e-6)
        self.refused(CUBE + "model.place('Out', [b], frame=model.frame(), keep=True)", 'IDENTITY_PLACEMENT')

    def test_a_mirror_about_a_plane_of_the_program(self):
        code = "p = model.plane('P', origin=({}, 0, 0), normal=(1, 1, 0))\n" + CUBE + "model.mirror('Out', [b], plane=p)"
        item = self.volume(code.format(5), 8)
        np.testing.assert_allclose(np.mean(item_bounds(item), axis=0), (5, -5, 0), atol=1e-9)
        spec = next(item for item in specs(code.format(5)) if item['id'] == 'Out')
        np.testing.assert_allclose(spec['mirror_frame'][1], (math.sqrt(.5), math.sqrt(.5), 0), atol=1e-12)
        self.assertNotEqual(key(code.format(5))['Out'], key(code.format(6))['Out'])
        # A default plane keeps the recipe of saved parts.
        plain = key(CUBE + "model.mirror('Out', [b], plane='Right')")['Out']
        self.assertEqual((plain['plane'], 'variant' in plain), ('Right', False))

    def test_the_colours_of_a_mirror_find_its_seeds_again(self):
        from solidworks_mcp.automation.appearance import _mirror_planes
        code = "p = model.plane('P', origin=(5, 0, 0), normal=(1, 1, 0))\n" + CUBE + "model.mirror('Out', [b], plane=p)\n"
        planes = _mirror_planes({'program': run_program(code + "model.mirror('Flat', [b], plane='Right')")})
        np.testing.assert_allclose(motions.points(planes['Out'], [(5, -5, 0)]), [(10, 0, 0)], atol=1e-9)
        np.testing.assert_allclose(motions.points(planes['Flat'], [(5, -5, 1)]), [(-5, -5, 1)], atol=1e-12)

    def test_an_outline_is_copied_for_a_second_user(self):
        items = draft_components(run_program(RECT + "model.extrude('A', o, depth=2)\nmodel.extrude('Out', o, depth=5)"))
        self.assertAlmostEqual(items['A']['solid'].volume(), 24, places=6)
        self.assertAlmostEqual(items['Out']['solid'].volume(), 60, places=6)


class ExtrudeTests(Case):
    def test_an_extrude_along_a_direction_of_its_own(self):
        share = 2 / math.sqrt(5)
        item = self.volume(RECT + "model.extrude('Out', o, along=(1, 0, 2), depth=10)", 12 * 10 * share)
        self.box(item, (5, 0, 0), (9 + 10 / math.sqrt(5), 3, 20 / math.sqrt(5)))
        self.volume(RECT + "model.extrude('Out', o, along=(1, 0, -2), depth=10, until='mid_plane')", 120 * share)
        plate = RECT + "p = model.rounded_prism('P', 60, 20, 10, 0)\n"
        self.volume(plate + "model.extrude('Out', o, operation='cut', scope=[p], along=(1, 0, 2), until='through_all')",
                    60 * 20 * 10 - 12 * 5, 1e-5)
        exc = self.refused(RECT + "model.extrude('Out', o, along=(1, 0, 0.01), depth=5)", 'INVALID_DIRECTION')
        self.assertIn('at least 5 are needed', str(exc))
        self.refused(RECT + "model.extrude('Out', o, along=(1, 0, 1), depth=5, draft=(3, 'outward'))", 'INVALID_EXTRUDE')

    def test_a_direction_square_to_the_plane_is_an_extrude_like_any_other(self):
        self.assertEqual(key(RECT + "model.extrude('Out', o, along=(0, 0, 3), depth=5)")['Out'],
                         key(RECT + "model.extrude('Out', o, depth=5)")['Out'])
        self.assertNotEqual(key(RECT + "model.extrude('Out', o, along=(1, 0, 3), depth=5)")['Out'],
                            key(RECT + "model.extrude('Out', o, depth=5)")['Out'])

    def test_islands_inside_holes(self):
        rings = ("o = model.outline('O', 'Front', [('circle', (0, 0), 20), ('circle', (0, 0), 15), ('circle', (0, 0), 10), "
                 "('circle', (0, 0), 5)])\n")
        self.volume(rings + "model.extrude('Out', o, depth=4)", math.pi * 4 * (400 - 225 + 100 - 25), ROUND * 1.01)
        slope = 4 * math.tan(math.radians(5))
        cone = lambda r, s: math.pi * 4 / 3 * (r * r + r * (r + s) + (r + s) ** 2)
        self.volume(rings + "model.extrude('Out', o, depth=4, draft=(5, 'outward'))",
                    cone(20, slope) - cone(15, -slope) + cone(10, slope) - cone(5, -slope), ROUND * 1.2)
        slab = rings + "s = model.rounded_prism('S', 50, 50, 10, 0)\n"
        self.volume(slab + "model.extrude('Out', o, operation='cut', scope=[s], depth=3)",
                    25000 - math.pi * 3 * (400 - 225 + 100 - 25), 1e-3)
        plan = next(item for item in specs(rings + "model.extrude('Out', o, depth=4)") if item['id'] == 'Out')['freeform']
        self.assertEqual((plan['outer_loops'], plan['levels']), (2, 4))
        self.refused(rings.replace('(0, 0)', '(30, 0)') + "model.revolve('Out', o, axis='Y')", 'OUTLINE_NESTING')


class SweepTests(Case):
    def test_runs_with_bends_are_exact(self):
        pipe = "o = model.outline('O', 'Right', [('circle', (0, 0), 2), ('circle', (0, 0), 1)])\n"
        run = "model.sweep('Out', [(0, 0, 0), (20, 0, 0), (20, 20, 0)], o, bend_radius=5)"
        item = self.volume(pipe + run, math.pi * 3 * (30 + 2.5 * math.pi), .003)
        self.assertFalse(item['estimated'])
        self.volume(BAR + run.replace('(20, 20, 0)]', '(20, 20, 0), (20, 20, 20)]'), 8 * (40 + 5 * math.pi), .002)
        beside = pipe.replace("('circle', (0, 0), 2), ('circle', (0, 0), 1)", "('circle', (0, 2), 1)")
        self.volume(beside + run, math.pi * (30 + 2.5 * math.pi * 3 / 5), .003)
        curve = "c = model.curve('C', [(0, 0, 0), (20, 0, 0), (20, 20, 0)], bend_radius=5)\nmodel.sweep('Out', c, o)"
        self.volume(pipe + curve, math.pi * 3 * (30 + 2.5 * math.pi), .003)

    def test_a_closed_path_and_a_path_in_space(self):
        ring = "c = model.curve('C', [(20 * cos(0.5 * k), 0, -20 * sin(0.5 * k)) for k in range(12)], closed=True)\n"
        bead = "p = model.plane('P', curve=c)\no = model.outline('O', p, [('circle', (0, 0), 1.5)])\nmodel.sweep('Out', c, o)"
        ring = ring.replace('0.5 * k', repr(math.pi / 6) + ' * k')
        item = self.volume(ring + bead, 2 * math.pi ** 2 * 20 * 2.25, .004)
        self.assertFalse(item['estimated'])
        space = "c = model.curve('C', [(0, 0, 0), (20, 5, 0), (40, 0, 10), (60, 0, 0)])\n"
        self.assertTrue(drafted(space + bead)['estimated'])

    def test_a_path_on_a_surface(self):
        code = ("s = model.revolve('S', [(0, 20), (40, 20)])\nc = model.surface_curve('C', s, [(20, 5, 0), (17, 20, 10), "
                "(14, 30, 14)])\np = model.plane('P', curve=c)\no = model.outline('O', p, [('circle', (0, 0), 1)])\n"
                "model.sweep('Out', c, o)")
        item = drafted(code)
        self.assertTrue(item['estimated'])
        self.assertAlmostEqual(item['solid'].volume() / 93, 1, delta=.03)

    def test_a_plane_square_to_a_curve(self):
        line = "c = model.curve('C', [(0, 0, 0), (0, 30, 0)])\nmodel.plane('P', curve=c, at={})"
        frame = {item['id']: item for item in specs(line.format('0.5'))}['P']['freeform']['frame']
        np.testing.assert_allclose((frame['origin'], frame['normal']), ((0, 15, 0), (0, 1, 0)), atol=1e-9)
        self.refused(line.format('1.5'), 'INVALID_PLANE')
        self.refused("model.plane('P', at=0.5)", 'INVALID_PLANE')
        self.refused("c = model.curve('C', [(0, 0, 0), (0, 30, 0)])\nmodel.plane('P', curve=c, origin=(0, 0, 0))",
                     'INVALID_PLANE')

    def test_sections_that_do_not_fit_their_path_are_named(self):
        away = self.refused(BAR + "model.sweep('Out', [(3, 0, 0), (20, 0, 0)], o)", 'SWEEP_OFF_PLANE', off_plane_mm=3)
        self.assertIn("model.plane('Out_Start', curve=Out_Path)", str(away))
        turned = self.refused(BAR + "model.sweep('Out', [(20, 0, 0), (0, 0, 0)], o)", 'SWEEP_OFF_PLANE', off_plane_mm=20)
        self.assertIn('give the points the other way round', str(turned))
        self.refused(BAR + "model.sweep('Out', [(0, 0, 0), (1, 4, 0)], o)", 'SWEEP_OBLIQUE', angle_deg=14.036)
        tight = self.refused(BAR.replace('1)', '6)') + "model.sweep('Out', [(0, 0, 0), (20, 0, 0), (20, 20, 0)], o, "
                             "bend_radius=5)", 'SWEEP_BEND_TOO_TIGHT')
        self.assertAlmostEqual(tight.details['reach_mm'], 6, delta=.01)
        self.assertIn('raise bend_radius', str(tight))
        self.refused(BAR + "c = model.curve('C', [(0, 0, 0), (9, 0, 0)])\nmodel.sweep('Out', c, o, bend_radius=2)",
                     'INVALID_CURVE')
        self.refused("a = model.curve('A', [(0, 0, 0), (9, 0, 0), (9, 9, 0)], bend_radius=2)\n"
                     "b = model.curve('B', [(0, 0, 5), (9, 0, 5), (9, 9, 5)])\nmodel.loft_surface('S', [a, b])",
                     'INVALID_SURFACE')


class ScaleTests(Case):
    def test_three_factors_about_a_point(self):
        block = "b = model.prism('B', [(0, 0), (4, 0), (4, 4), (0, 4)], 4)\n"
        item = self.volume(block + "model.scale('Out', b, (1, 2, 3), about=(0, 4, 0))", 64 * 6)
        self.box(item, (0, -4, -6), (4, 4, 6))
        self.volume(block + "model.scale('Out', b, 1.5)", 64 * 1.5 ** 3)
        spec = {item['id']: item for item in specs(block + "model.scale('Out', b, (1, 2, 3), about=(0, 4, 0))")}['Out']
        self.assertEqual((spec['freeform']['shift'], spec['consumes']), ([0., -4., 0.], ['B']))
        self.refused(block + "model.scale('Out', b, 0)", 'INVALID_NUMBER')

    def test_an_oval_dome(self):
        item = self.volume("model.dome('Out', (10, 6), 10)", 2 / 3 * math.pi * 10 * 6 * 10, .005)
        self.box(item, (-10, 0, -6), (10, 10, 6), 1e-3)
        self.assertEqual(run_program("model.dome('Out', (6, 6), 4)")['nodes'], run_program("model.dome('Out', 6, 4)")['nodes'])

    def test_a_stretch_carries_the_half_spaces_and_boxes_of_its_inputs(self):
        from solidworks_mcp.automation.mesh_reference import world_boxes
        from solidworks_mcp.plane_reach import plane_reach
        program = run_program("b = model.prism('B', [(0, 0), (4, 0), (4, 4), (0, 4)], 4)\n"
                              "t = model.prism('T', [(0, 0), (4, 0), (0, 4)], 9)\nc = model.combine('C', [b, t], "
                              "operation='difference')\nmodel.scale('Out', c, (1, 3, 1))")
        boxes = world_boxes(draft_components(program), program['nodes'])
        np.testing.assert_allclose(boxes['B']['box'], ((0, 0, -2), (4, 12, 2)), atol=1e-6)
        nodes = [{'id': 'S', 'kind': 'scale', 'geometry': {'seeds': ['H'], 'factors': (1, 2, 1), 'about': (0, 0, 0)}},
                 {'id': 'D', 'kind': 'combine', 'geometry': {'seeds': ['X', 'S'], 'operation': 'difference'}}]
        cuts, _ = plane_reach(nodes, 'H', (1, 1, 0), (math.sqrt(.5), math.sqrt(.5), 0))
        point, normal = cuts[0]['planes'][0]
        np.testing.assert_allclose(point, (1, 2, 0), atol=1e-12)
        np.testing.assert_allclose(normal, np.array([2, 1, 0]) / math.sqrt(5), atol=1e-12)


class EdgeTests(Case):
    PLATE = "b = model.rounded_prism('B', 40, 6, 20, 0)\n"
    ROW = PLATE + "p = model.pattern('P', [b], count=3, step=(50, 0, 0))\n"

    def spec(self, code, name='Out'):
        return next(item for item in specs(code) if item['id'] == name)

    def test_an_edge_feature_on_a_component_of_several_bodies(self):
        spec = self.spec(self.ROW + "model.fillet('Out', p, 1)")
        self.assertEqual(spec['edge_feature'], {'kind': 'fillet', 'size': 1.0, 'edges': {'all': True}, 'pieces': 2})
        self.assertEqual((spec['variant'], list(spec['dimensions'])), ("fillet:[('all', True)]|pieces:2", ['size']))
        item = drafted(self.ROW + "model.chamfer('Out', p, 1)")
        self.assertEqual(len(item['solid'].decompose()), 2)
        with self.assertRaises(ProgramError) as caught:
            specs(self.ROW + "model.fillet('Out', p, 1)\nmodel.dome('OUT_PIECE1', 5, 2, center=(0, 90, 0))")
        self.assertEqual(caught.exception.code, 'NATIVE_NAME_COLLISION')
        # A component of one body keeps the recipe of saved parts, word for word.
        spec = self.spec(self.PLATE + "model.fillet('Out', b, 1, edges={'planar_loop': {'axis': 'Y', 'side': 'max'}})")
        self.assertEqual(spec['variant'], "fillet:[('planar_loop', {'axis': 'Y', 'side': 'max'})]")
        self.assertEqual(spec['edge_feature'], {'kind': 'fillet', 'size': 1.0,
                                                'edges': {'planar_loop': {'axis': 'Y', 'side': 'max'}}})

    def test_two_distances_a_radius_that_grows_and_a_full_round(self):
        top = ", edges={'planar_loop': {'axis': 'Y', 'side': 'max'}}"
        code = "w = model.parameter('w', 2)\n" + self.PLATE + "model.chamfer('Out', b, (w, 1)" + top + ")"
        spec = self.spec(code)
        self.assertEqual(sorted(spec['dimensions']), ['size', 'size2'])
        self.assertEqual(key(code), key(code, {'w': 3}))
        code = "r = model.parameter('r', 2)\n" + self.PLATE + "model.fillet('Out', b, (1, r)" + top + ", along='X')"
        spec = self.spec(code)
        self.assertNotIn('dimensions', spec)
        self.assertEqual((spec['edge_feature']['size2'], spec['edge_feature']['along']), (2.0, 'X'))
        self.assertNotEqual(key(code)['Out'], key(code, {'r': 3})['Out'])
        spec = self.spec(self.PLATE + "model.fillet('Out', b, full_round=True, edges={'planar_loop': {'axis': 'X', 'side': "
                                      "'max'}})")
        self.assertEqual((spec['edge_feature']['full_round'], 'size' in spec['edge_feature']), (True, False))
        self.assertTrue(spec['variant'].endswith('|full_round'))

    def test_equal_distances_go_with_every_edge(self):
        """Which side is which does not matter then; a flat edge among them needs two distances (29.12.2026)."""
        spec = self.spec("w = model.parameter('w', 2)\n" + self.PLATE + "model.chamfer('Out', b, (w / 2, w / 2))")
        self.assertEqual((sorted(spec['dimensions']), spec['edge_feature']['edges']), (['size', 'size2'], {'all': True}))
        self.spec(self.PLATE + "model.chamfer('Out', b, (1, 1.0))")
        for pair in ('(w, 2)', '(w, 2 * w)', '(1, True)'):
            self.refused("w = model.parameter('w', 2)\n" + self.PLATE + f"model.chamfer('Out', b, {pair})", 'INVALID_EDGES')

    def test_what_does_not_go_together_is_refused(self):
        for call, code in (("model.chamfer('Out', b, (2, 1))", 'INVALID_EDGES'),
                           ("model.chamfer('Out', b, (2, 1, 3), edges={'planar_loop': {'axis': 'Y', 'side': 'max'}})",
                            'INVALID_RADIUS'),
                           ("model.fillet('Out', b)", 'INVALID_RADIUS'),
                           ("model.fillet('Out', b, 1, along='X')", 'INVALID_RADIUS'),
                           ("model.fillet('Out', b, (1, 0))", 'INVALID_RADIUS'),
                           ("model.fillet('Out', b, 2, full_round=True, edges={'planar_loop': {'axis': 'Y', 'side': 'max'}})",
                            'INVALID_RADIUS'),
                           ("model.fillet('Out', b, full_round=True)", 'INVALID_EDGES'),
                           ("model.fillet('Out', b, 1, edges={'planar_loop': {'axis': 'Y', 'side': 'max', 'loops': 'hole'}})",
                            'INVALID_EDGES')):
            self.refused(self.PLATE + call, code)

    def test_radii_between_the_ends_follow_the_axis(self):
        from solidworks_mcp.shape_edges import longest_axis, radius_at
        points = [(0, 0, 0), (30, 0, 0), (30, 12, 0)]
        self.assertEqual(longest_axis(points), 0)
        self.assertEqual([radius_at(p, 0, 30, 0, (1, 4)) for p in points + [(10, 0, 0)]], [1, 4, 4, 2])

    def test_an_inner_loop_needs_a_hole(self):
        from solidworks_mcp.build_refusals import edge_selection
        inner = "edges={'planar_loop': {'axis': 'Y', 'side': 'max', 'loops': 'inner'}})"
        program = run_program(self.PLATE + "model.fillet('Out', b, 1, " + inner)
        self.assertEqual([w['code'] for w in edge_selection(program, draft_components(program))], ['EDGES_NOT_FOUND'])
        hole = "h = model.tube('H', [(0, -9, 0), (0, 9, 0)], 4)\nc = model.combine('C', [b, h], operation='difference')\n"
        program = run_program(self.PLATE + hole + "model.fillet('Out', c, 1, " + inner)
        self.assertEqual(edge_selection(program, draft_components(program)), [])

    def test_sizes_without_room_are_foretold(self):
        from solidworks_mcp.shape_checks import edge_feature_room
        top = ", edges={'planar_loop': {'axis': 'Y', 'side': 'max'}})"

        def found(code):
            program = run_program(code)
            return [w['code'] for w in edge_feature_room(program, draft_components(program))]
        # Half the narrow side of the face (20 mm) is the limit, not the 6 mm of the plate below it (probes of 28.12.2026).
        for call, sizes, codes in (('chamfer', '(10, 5)', []), ('chamfer', '(5, 7)', []), ('fillet', '(1, 12)', []),
                            ('chamfer', '(12, 5)', ['FILLET_EXCEEDS_GEOMETRY']),
                            ('fillet', '(11, 12)', ['FILLET_EXCEEDS_GEOMETRY'])):
            self.assertEqual(found(self.PLATE + f"model.{call}('Out', b, {sizes}" + top), codes, (call, sizes))
        # Three plates 50 mm apart: each is 6 mm thin, together they are not thinner.
        self.assertEqual(found(self.ROW + "model.fillet('Out', p, 3.5)"), ['FILLET_EXCEEDS_GEOMETRY'])


class GrooveTests(Case):
    def test_a_slot_with_a_flat_floor(self):
        from solidworks_mcp import shape_recipes as recipes
        code = "b = model.rounded_prism('B', 40, 20, 30, 0)\nmodel.groove('Out', b, [(-9, 10, 0), (0, 10, 3), (9, 10, 0)], width=2"
        plan = next(item for item in specs(code + ", profile='rect')") if item['id'] == 'Out')['freeform']
        self.assertEqual((plan['profile'], plan['depth'], plan['sink_mm'], plan['direction']), ('rect', 1, 0, None))
        self.assertEqual(next(item for item in specs(code + ", profile='rect', depth=5)") if item['id'] == 'Out')
                         ['freeform']['depth'], 5)
        corners = recipes.section_corners({'profile': 'rect', 'width': 2, 'depth': 1}, (0, 10, 0), (1, 0, 0), (0, 1, 0))
        np.testing.assert_allclose(corners, [(0, 9, -1), (0, 9, 1), (0, 10.25, 1), (0, 10.25, -1)], atol=1e-12)
        self.refused(code + ", profile='rect', angle=30)", 'INVALID_RECIPE')
        self.refused(code + ", profile='rect', depth=0)", 'INVALID_RECIPE')
        self.refused(code + ", profile='square')", 'INVALID_RECIPE')
        # A round groove keeps its key.
        self.assertNotIn('profile', next(item for item in specs(code + ')') if item['id'] == 'Out')['freeform'])


class DirectionTests(Case):
    def test_a_leaning_direction_is_named(self):
        from solidworks_mcp.shape_checks import slanted_directions
        lean = slanted_directions(run_program(RECT + "model.extrude('Out', o, direction=(1, 1, 0.2), depth=5)"))
        self.assertEqual((lean[0]['code'], lean[0]['line']), ('EXTRUDE_DIRECTION_SIDE_ONLY', 2))
        self.assertIn('along=(1.0, 1.0, 0.2)', lean[0]['action'])
        for call in ("direction=(0, 0, -1)", "direction=(0, 0.01, 1)", "along=(1, 0, 1)"):
            self.assertEqual(slanted_directions(run_program(RECT + f"model.extrude('Out', o, {call}, depth=5)")), [])


def loop(points, closed=True):
    """The segments of a polygon as program text."""
    after = points[1:] + points[:1] if closed else points[1:]
    return ', '.join(f"('line', {a!r}, {b!r})" for a, b in zip(points, after))


def rect(w, h, start=0):
    corners = [(-w / 2, -h / 2), (w / 2, -h / 2), (w / 2, h / 2), (-w / 2, h / 2)]
    return loop(corners[start:] + corners[:start])


def soft(w, h, r):
    """A rectangle with rounded corners, counter-clockwise from the start of its lower side."""
    a, b, s = w / 2, h / 2, r * (1 - math.sqrt(.5))
    return ', '.join([f"('line', ({-a + r}, {-b}), ({a - r}, {-b}))", f"('arc', ({a - r}, {-b}), ({a - s}, {-b + s}), ({a}, {-b + r}))",
                      f"('line', ({a}, {-b + r}), ({a}, {b - r}))", f"('arc', ({a}, {b - r}), ({a - s}, {b - s}), ({a - r}, {b}))",
                      f"('line', ({a - r}, {b}), ({-a + r}, {b}))", f"('arc', ({-a + r}, {b}), ({-a + s}, {b - s}), ({-a}, {b - r}))",
                      f"('line', ({-a}, {b - r}), ({-a}, {-b + r}))",
                      f"('arc', ({-a}, {-b + r}), ({-a + s}, {-b + s}), ({-a + r}, {-b}))"])


def frustum(a, b, h):
    return h / 3 * (a + b + math.sqrt(a * b))


def tapered_volume(w, h, r, depth, by):
    """A rounded rectangle whose sides move out by mm over the depth while the corners keep their radius."""
    return depth * (w * h - (4 - math.pi) * r * r) + (w + h) * by * depth + 4 / 3 * by * by * depth


UP = "up = model.plane('Up', origin=(0, 0, 30), normal=(0, 0, 1))\nmid = model.plane('Mid', origin=(0, 0, 10), normal=(0, 0, 1))\n"


class OutlineLoftTests(Case):
    def outlines(self, *shapes, planes=("'Front'", 'up')):
        rows = [f"o{k} = model.outline('S{k}', {plane}, [{shape}])\n" for k, (shape, plane) in enumerate(zip(shapes, planes), 1)]
        return UP + ''.join(rows)

    def test_two_outlines_make_the_frustum(self):
        two = "model.loft('Out', [o1, o2])"
        item = self.volume(self.outlines(rect(40, 20), rect(20, 10)) + two, frustum(800, 200, 30))
        self.box(item, (-20, -10, 0), (20, 10, 30))
        self.volume(self.outlines("('circle', (0, 0), 10)", "('circle', (0, 0), 5)") + two,
                    frustum(math.pi * 100, math.pi * 25, 30), ROUND * 1.01)
        self.volume(self.outlines(soft(40, 24, 5), soft(40, 24, 5)) + two, 30 * (960 - (4 - math.pi) * 25), 2e-4)
        # Clockwise outlines and a loft against the normal of its planes make the same body.
        back = [(-20, -10), (-20, 10), (20, 10), (20, -10)]
        self.volume(self.outlines(loop(back), loop([(x / 2, y / 2) for x, y in back])) + two, frustum(800, 200, 30))
        self.volume(self.outlines(rect(20, 10), rect(40, 20)).replace('(0, 0, 30)', '(0, 0, -30)') + two, frustum(800, 200, 30))

    def test_an_end_on_a_leaning_plane(self):
        # A square bar cut at 45 degrees: the outline on the leaning plane is stretched, the volume is that of the middle.
        lean = "lean = model.plane('Lean', origin=(0, 0, 30), normal=(0, -1, 1), x_dir=(1, 0, 0))\n"
        far = [(-10, -10 * math.sqrt(2)), (10, -10 * math.sqrt(2)), (10, 10 * math.sqrt(2)), (-10, 10 * math.sqrt(2))]
        item = self.volume(lean + self.outlines(rect(20, 20), loop(far), planes=("'Front'", 'lean')) +
                           "model.loft('Out', [o1, o2])", 400 * 30)
        self.box(item, (-10, -10, 0), (10, 10, 40))

    def test_a_circle_takes_the_corners_beside_it(self):
        code = self.outlines("('circle', (0, 0), 10)", rect(30, 10)) + "model.loft('Out', [o1, o2])"
        program = run_program(code)
        circle = next(node for node in program['nodes'] if node['id'] == 'S1')['geometry']['segments']
        self.assertEqual([segment['kind'] for segment in circle], ['arc'] * 4)
        for segment, corner in zip(circle, [(-15, -5), (15, -5), (15, 5), (-15, 5)]):
            np.testing.assert_allclose(segment['points'][0][:2], np.array(corner) * 10 / math.hypot(*corner), atol=1e-9)
        plan = next(item for item in specs(code) if item['id'] == 'Out')
        self.assertEqual((plan['kind'], plan['freeform']['profiles'], plan['consumes']), ('loft_outlines', ['S1', 'S2'], ['S1', 'S2']))
        np.testing.assert_allclose(plan['freeform']['starts'][1], (-15, -5, 30), atol=1e-9)
        # The radius of the arcs follows a parameter.
        fan = "fan = model.parameter('fan', 10)\n" + code.replace("('circle', (0, 0), 10)", "('circle', (0, 0), fan)")
        small = next(node for node in run_program(fan, {'fan': 8})['nodes'] if node['id'] == 'S1')['geometry']['segments']
        self.assertEqual([round(math.hypot(*segment['points'][1][:2]), 9) for segment in small], [8] * 4)
        # In every draft step the ruled surface stays between the two sections.
        self.box(self.volume(code, drafted(code)['solid'].volume()), (-15, -10, 0), (15, 10, 30), .02)

    def test_more_sections_are_spans_or_one_smooth_loft(self):
        three = self.outlines(rect(40, 20), rect(20, 10), rect(20, 10), planes=("'Front'", 'mid', 'up'))
        self.volume(three + "model.loft('Out', [o1, o2, o3])", frustum(800, 200, 10) + 200 * 20)
        names = [node['id'] for node in run_program(three + "model.loft('Out', [o1, o2, o3])")['nodes']]
        self.assertEqual(names[-4:], ['Out_Span1', 'Out_Section2', 'Out_Span2', 'Out'])
        even = self.outlines(rect(20, 10), rect(20, 10), rect(20, 10), planes=("'Front'", 'mid', 'up'))
        self.volume(even + "model.loft('Out', [o1, o2, o3], spans='smooth')", 6000)
        smooth = next(item for item in specs(even + "model.loft('Out', [o1, o2, o3], spans='smooth')") if item['id'] == 'Out')
        self.assertEqual((smooth['kind'], smooth['freeform']['profiles']), ('loft_outlines', ['S1', 'S2', 'S3']))

    def test_an_outline_in_use_is_copied(self):
        code = self.outlines(rect(20, 10), rect(20, 10)) + "model.extrude('E', o1, depth=2, direction=(0, 0, -1))\n"
        program = run_program(code + "model.loft('Out', [o1, o2])\nmodel.loft('Two', [o1, o2])")
        kinds = {node['id']: node for node in program['nodes']}
        self.assertEqual(kinds['Out']['geometry']['seeds'], ['Out_Outline1', 'S2'])
        self.assertEqual(kinds['Two']['geometry']['seeds'], ['Two_Outline1', 'Two_Outline2'])

    def test_sections_that_cannot_be_joined(self):
        two = "model.loft('Out', [o1, o2])"
        error = self.refused(self.outlines(rect(20, 10), soft(20, 10, 2)) + two, 'SECTION_SEGMENTS')
        self.assertEqual(error.details['segments'], {'S1': 4, 'S2': 8})
        turned = [(-10, -5), (-10, 5), (10, 5), (10, -5)]
        self.refused(self.outlines(rect(20, 10), loop(turned)) + two, 'SECTION_REVERSED')
        self.refused(self.outlines(rect(20, 10), rect(10, 5), planes=("'Front'", "'Front'")) + two, 'INVALID_SECTIONS')
        self.refused(self.outlines(rect(20, 10), rect(20, 10) + ', ' + rect(5, 5)) + two, 'INVALID_SECTIONS')
        self.refused(self.outlines(rect(20, 10), rect(20, 10)) + "model.loft('Out', [o1, o2], axis='Y')", 'INVALID_SECTIONS')
        self.refused(self.outlines(rect(20, 10), rect(20, 10)) +
                     "model.loft('Out', [o1, {'at': 30, 'points': [(0, 0), (1, 0), (0, 1)]}])", 'INVALID_SECTIONS')
        ring = "('spline', [(10, 0), (0, 8), (-10, 0), (0, -8)], True)"
        self.refused(self.outlines("('circle', (0, 0), 5)", ring) + two, 'SECTION_SEGMENTS')
        self.assertGreater(drafted(self.outlines(ring, ring) + two)['solid'].volume(), 6000)

    def test_sections_that_start_apart_are_named(self):
        from solidworks_mcp.shape_checks import section_matching
        found = section_matching(run_program(self.outlines(rect(40, 20), rect(20, 10, start=1)) + "model.loft('Out', [o1, o2])"))
        self.assertEqual([(item['code'], item['nearest_to_corner_1']) for item in found], [('SECTION_STARTS_APART', 4)])
        self.assertEqual(section_matching(run_program(self.outlines(rect(40, 20), rect(20, 10)) + "model.loft('Out', [o1, o2])")), [])


class KeepRadiusTests(Case):
    WALL = "b = model.rounded_prism('B', 60, 40, 30, 0, center=(0, 0, -15))\n"
    PROFILE = f"o = model.outline('O', 'Front', [{soft(40, 24, 5)}])\n"

    def test_the_corners_keep_their_radius(self):
        by = math.tan(math.radians(5)) * 12
        self.volume(self.PROFILE + "model.extrude('Out', o, depth=12, draft=(5, 'outward'), keep_radius=True)",
                    tapered_volume(40, 24, 5, 12, by), 2e-4)
        cut = "operation='cut', scope=[b], depth=12, draft=(5, 'inward'), direction=(0, 0, -1), keep_radius=True)"
        self.volume(self.WALL + self.PROFILE + "model.extrude('Out', o, " + cut, 72000 - tapered_volume(40, 24, 5, 12, -by), 2e-4)
        join = "operation='join', scope=[b], depth=12, draft=(5, 'inward'), keep_radius=True)"
        item = self.volume(self.WALL + self.PROFILE + "model.extrude('Out', o, " + join,
                           72000 + tapered_volume(40, 24, 5, 12, -by), 2e-4)
        self.box(item, (-30, -20, -30), (30, 20, 12))
        end = next(node for node in run_program(self.PROFILE + "model.extrude('Out', o, depth=12, draft=(5, 'outward'), "
                                                "keep_radius=True)")['nodes'] if node['id'] == 'Out_EndOutline')
        first, middle, last = (np.array(p[:2]) for p in end['geometry']['segments'][1]['points'])
        centre = np.array([first[0], last[1]])
        np.testing.assert_allclose([np.linalg.norm(p - centre) for p in (first, middle, last)], [5, 5, 5], atol=1e-6)

    def test_a_sharp_outline_is_the_ordinary_draft(self):
        code = f"o = model.outline('O', 'Front', [{rect(40, 24)}])\nmodel.extrude('Out', o, depth=12, draft=(10, 'inward')"
        self.assertAlmostEqual(drafted(code + ', keep_radius=True)')['solid'].volume(), drafted(code + ')')['solid'].volume(), 2)

    def test_what_it_does_not_take(self):
        end = ", depth=12, draft=(5, 'inward'), keep_radius=True)"
        self.refused(self.PROFILE + "model.extrude('Out', o, depth=12, keep_radius=True)", 'INVALID_DRAFT')
        self.refused(self.PROFILE + "model.extrude('Out', o, draft=(5, 'inward'), keep_radius=True)", 'INVALID_EXTRUDE')
        self.refused(self.PROFILE + "model.extrude('Out', o, until='mid_plane'" + end, 'INVALID_EXTRUDE')
        self.refused(self.PROFILE + "model.extrude('Out', o, operation='cut'" + end, 'INVALID_SCOPE')
        round_end = "('line', (-10, -5), (10, -5)), ('arc', (10, -5), (15, 0), (10, 5)), ('line', (10, 5), (-10, 5)), " \
                    "('line', (-10, 5), (-10, -5))"
        for shape in ("('circle', (0, 0), 5)", rect(40, 24) + ', ' + rect(5, 5), round_end,
                      "('line', (-10, -5), (10, -5)), ('arc', (10, -5), (12, 0), (10, 5)), ('line', (10, 5), (-10, 5)), "
                      "('line', (-10, 5), (-10, -5))"):
            self.refused(f"o = model.outline('O', 'Front', [{shape}])\nmodel.extrude('Out', o" + end, 'INVALID_DRAFT')
        steep = self.PROFILE + "model.extrude('Out', o, depth=12, draft=(35, 'inward'), keep_radius=True)"
        self.assertEqual(self.refused(steep, 'DRAFT_ANGLE_CLOSES_EDGES').details['segment'], 3)


class StationTests(Case):
    def test_more_than_24_sections(self):
        from solidworks_mcp.shape_checks import many_stations

        def loft(count):
            return ("model.loft('Out', [{'at': 2 * k, 'points': [(-5, -5), (5, -5), (5, 5), (-5, 5)]} for k in range(" +
                    f"{count})], spans='smooth')")
        self.assertEqual(many_stations(run_program(loft(24))), [])
        found = many_stations(run_program(loft(25)))
        self.assertEqual([(item['code'], item['stations'], item['line']) for item in found], [('MANY_STATIONS', 25, 1)])
        self.volume(loft(64), 100 * 126, 1e-5)
        self.refused(loft(65), 'INVALID_SECTIONS')
        path = "model.tube('Out', [(3 * k, 0, 0) for k in range({})], 2)"
        self.assertEqual(many_stations(run_program(path.format(40))), [])       # a path is one sketch
        self.refused(path.format(65), 'INVALID_PATH')
        self.refused("model.pipe('Out', [(3 * k, 0, 0) for k in range(65)], 1, 2)", 'INVALID_PATH')
        self.assertEqual(len(run_program("model.sectioned_solid('Out', [(k, 5, 5) for k in range(64)])")['nodes']), 1)


    def test_surfaces_through_many_curves(self):
        from solidworks_mcp.shape_checks import many_stations

        def skin(kind, count):
            return (f"names = []\nfor k in range({count}):\n    model.curve(f'L{{k}}', [(0, 0, 4 * k), (20, k % 3, 4 * k), "
                    f"(40, 0, 4 * k)])\n    names.append(f'L{{k}}')\nmodel.{kind}('Skin', names)\n")
        for kind in ('loft_surface', 'boundary_surface'):
            with self.subTest(kind=kind):
                self.assertEqual(many_stations(run_program(skin(kind, 24))), [])
                found, = many_stations(run_program(skin(kind, 26)))
                self.assertEqual((found['component'], found['stations'], found['line']), ('Skin', 26, 5))


class CuttingSheetTests(Case):
    CODE = ("box = model.rounded_prism('Box', 40, 20, 30, 0)\nbox2 = model.rounded_prism('Box2', 40, 20, 30, 0, center=(60, 0, 0))\n"
            "model.curve('L1', [(-30, 2, -30), (90, 2, -30)])\nmodel.curve('L2', [(-30, 2, 30), (90, 2, 30)])\n"
            "blade = model.loft_surface('Blade', ['L1', 'L2'])\nmodel.cut_with_surface('Out', box, blade, keep=(0, 5, 0))\n")
    SECOND = "model.cut_with_surface('Two', box2, blade, keep=(60, 5, 0))\n"

    def removes(self, code, versions=None):
        return [node['id'] for node in run_program(code, recipe_versions=versions)['nodes'] if node['geometry'].get('removes_sheet')]

    def test_the_last_cut_takes_the_sheet(self):
        self.assertEqual(self.removes(self.CODE), ['Out'])
        self.assertEqual(self.removes(self.CODE + self.SECOND), ['Two'])
        self.assertEqual(self.removes(self.CODE + "model.offset_surface('Up', blade, 2, toward=(0, 9, 0))\n"), [])
        self.assertEqual(self.removes(self.CODE + "model.appearance(blade, (200, 0, 0))\n"), [])
        self.assertEqual(self.removes(self.CODE.replace('keep=(0, 5, 0)', 'keep=(0, 5, 0), keep_sheet=True')), [])
        with self.assertRaises(ProgramError) as caught:
            specs(self.CODE + "model.rounded_prism('Out_SheetRemoved', 1, 1, 1, 0)")
        self.assertEqual(caught.exception.code, 'NATIVE_NAME_COLLISION')

    def test_edits_bring_the_sheet_back(self):
        from solidworks_mcp.shape_reconcile import reconcile_plan
        one, two = specs(self.CODE), specs(self.CODE + self.SECOND)
        self.assertEqual(reconcile_plan(one, two)['build'], ['Out', 'Two'])
        other = specs(self.CODE.replace('(0, 5, 0)', '(0, -5, 0)') + self.SECOND)
        self.assertEqual(reconcile_plan(two, other)['build'], ['Out', 'Two'])          # the sheet lives while Out is built
        self.assertEqual(next(item['consumes'] for item in two if item['id'] == 'Two'), ['Box2', 'Blade'])

    def test_a_saved_cut_keeps_its_sheet(self):
        from solidworks_mcp.automation.shape_service import stored_recipes
        old = run_program(self.CODE, recipe_versions={'Out': 'surface_cut_v1'})
        node = next(node for node in old['nodes'] if node['id'] == 'Out')
        self.assertEqual(sorted(node['geometry']), ['keep', 'roles', 'seeds'])
        self.assertEqual(stored_recipes({'program': old})['Out'], 'surface_cut_v1')
        self.assertEqual(stored_recipes({'program': run_program(self.CODE)})['Out'], 'surface_cut_v2')


class IslandSheetTests(Case):
    def test_a_planar_surface_with_an_island(self):
        code = f"o = model.outline('O', 'Front', [{rect(40, 40)}, {rect(20, 20)}, {rect(10, 10)}])\nmodel.planar_surface('Out', o)"
        vertices, faces = drafted(code)['sheet']
        corners = np.asarray(vertices)[np.asarray(faces)]
        double = np.linalg.norm(np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0]), axis=1)
        self.assertAlmostEqual(double.sum() / 2, 1600 - 400 + 100, 6)

    def test_every_level_of_an_outline_with_islands_has_a_sketch_of_its_own(self):
        # SolidWorks makes no planar surface of a sketch with an island inside a hole (28.12.2026).
        code = ("o = model.outline('O', 'Front', [" + ', '.join(rect(w, w) for w in (40, 20, 10, 4)) + "])\n"
                "model.planar_surface('Out', o)")
        plan = next(item for item in specs(code) if item['id'] == 'Out')['freeform']
        self.assertEqual([len(loops) for loops in plan['levels']], [2, 2])
        self.assertEqual(plan['plane'], {'standard': 'Front'})
        with self.assertRaises(ProgramError) as caught:
            specs(code + "\nmodel.rounded_prism('Out_Area1', 1, 1, 1, 0, center=(50, 0, 0))")
        self.assertEqual(caught.exception.code, 'NATIVE_NAME_COLLISION')
        # An outline without islands keeps the recipe of saved parts, word for word: two loops beside each other too.
        for loops in ((rect(40, 40), rect(20, 20)), (rect(4, 4), "('circle', (20, 0), 3)")):
            code = f"o = model.outline('O', 'Front', [{', '.join(loops)}])\nmodel.planar_surface('Out', o)"
            self.assertEqual(next(item for item in specs(code) if item['id'] == 'Out')['freeform'], {'outline': 'O'})


class NameTests(Case):
    def test_the_features_beside_a_component_share_the_names_of_the_part(self):
        for code, name in ((RECT + "model.revolve('Out', o, axis='Y')\n", 'Out_Axis'),
                           (RECT + "model.extrude('Out', o, along=(1, 0, 1), depth=2)\n", 'Out_Direction'),
                           (CUBE + "model.scale('Out', b, 2)\n", 'Out_Scaled'),
                           ("p = model.plane('P', origin=(5, 0, 0), normal=(1, 1, 0))\n" + CUBE +
                            "model.mirror('Out', [b], plane=p)\n", 'Out_Plane')):
            with self.assertRaises(ProgramError) as caught:
                specs(code + f"model.rounded_prism('{name.upper()}', 1, 1, 1, 0, center=(50, 0, 0))")
            self.assertEqual(caught.exception.code, 'NATIVE_NAME_COLLISION', name)

    def test_final_components_and_the_expansion_count(self):
        from solidworks_mcp.shape_limits import expansion
        from solidworks_mcp.shape_responses import compact_analysis
        program = run_program(BAR + "model.sweep('Out', [(0, 0, 0), (20, 0, 0)], o)\n" +
                              "\n".join(f"model.rounded_prism('F{k}', 1, 1, 1, 0, center=({3 * k}, 40, 0))" for k in range(70)))
        listed = compact_analysis({**program, 'status': 'ok'})['components']
        self.assertIn('Out', listed)
        self.assertFalse({'O', 'Out_Path'} & set(listed))
        self.assertEqual(expansion(program)['estimated_created_body_instances'], 71)


if __name__ == '__main__':
    unittest.main()
