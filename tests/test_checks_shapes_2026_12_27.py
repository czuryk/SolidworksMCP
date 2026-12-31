"""Wrong parts reported as built (27.12.2026): closed sections joined one corner off,
bodies that hang together by an edge and meshes that are not closed. Without SolidWorks: the plans, the draft,
the check of surface edges against the corners of the sections, and the mesh check on fake bodies."""
import contextlib
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from solidworks_mcp import shape_sheets as ss
from solidworks_mcp.shape_checks import program_warnings
from solidworks_mcp.shape_draft import draft_components
from solidworks_mcp.shape_equations import plan_recipes, topology
from solidworks_mcp.shape_program import ProgramError, run_program

HEXAGON = [(0, 0), (6, 0), (6, 4), (-1, 4), (-1, 2.5), (0, 1)]


def rings(sections, match='', kind='boundary_surface', segments=None):
    """A program of closed outlines at the given heights and a surface through them."""
    lines = []
    for number, (z, points) in enumerate(sections):
        count = len(points)
        drawn = [('line', points[k], points[(k + 1) % count]) for k in range(count)]
        if segments:
            drawn = segments(points)
        lines += [f"model.plane('P{number}', origin=(0, 0, {z}), normal=(0, 0, 1))",
                  f"model.outline('O{number}', 'P{number}', {drawn!r})"]
    names = [f'O{number}' for number in range(len(sections))]
    return '\n'.join(lines + [f"skin = model.{kind}('Skin', {names!r}{match})"]) + '\n'


CAPS = ("model.knit('Body', [skin, model.planar_surface('Low', 'O0'), model.planar_surface('High', 'O2')])\n")
SECTIONS = [(0, HEXAGON), (10, [(1.1 * x, 1.1 * y) for x, y in HEXAGON]), (20, [(x + 1, y) for x, y in HEXAGON])]


def plan_of(code, name='Skin'):
    return next(spec for spec in plan_recipes(run_program(code), {}) if spec['id'] == name)['freeform']


def refused(test, code, expected):
    with test.assertRaises(ProgramError) as caught:
        plan_recipes(run_program(code), {})
    test.assertEqual(caught.exception.code, expected, caught.exception)
    return str(caught.exception)


class StripTests(unittest.TestCase):
    def test_a_hexagon_becomes_six_strips(self):
        plan = plan_of(rings(SECTIONS))
        self.assertEqual((len(plan['rails']), {len(rail) for rail in plan['rails']}), (6, {3}))
        np.testing.assert_allclose(plan['rails'][1], [(6., 0., 0.), (6.6, 0., 10.), (7., 0., 20.)])
        self.assertNotIn('rails', plan_of(rings(SECTIONS, ", match='auto'")))
        self.assertIn('corners', plan_of(rings(SECTIONS, ", match='auto'")), 'left to SolidWorks, and checked')

    def test_the_draft_keeps_the_corners_and_closes_with_flat_caps(self):
        drafted = draft_components(run_program(rings(SECTIONS) + CAPS))
        self.assertEqual((drafted['Body']['estimated'], drafted.meta['failed']), (False, {}))
        flat = [(0, HEXAGON), (10, HEXAGON), (20, HEXAGON)]
        body = draft_components(run_program(rings(flat) + CAPS))['Body']
        area = abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(HEXAGON, HEXAGON[1:] + HEXAGON[:1]))) / 2
        self.assertAlmostEqual(body['solid'].volume(), 20 * area, places=4)

    def test_what_cannot_be_strips_says_why(self):
        def arc(points):
            count = len(points)
            return [('arc', points[0], (3, -.5), points[1])] + [('line', points[k], points[(k + 1) % count])
                                                               for k in range(1, count)]
        curved = rings(SECTIONS, segments=arc)
        self.assertNotIn('rails', plan_of(curved))
        self.assertEqual({len(corners) for corners in plan_of(curved)['corners']}, {6})
        self.assertIn('curved side', refused(self, rings(SECTIONS, ", match='corners'", segments=arc), 'INVALID_SURFACE'))
        fewer = [(0, HEXAGON), (10, HEXAGON[:5])]
        self.assertIn('5 to 6 corners', refused(self, rings(fewer, ", match='corners'"), 'INVALID_SURFACE'))
        self.assertNotIn('rails', plan_of(rings(fewer)))
        refused(self, rings(SECTIONS, ", match='twist'"), 'INVALID_SURFACE')

    def test_a_smooth_joint_of_an_arc_is_no_corner(self):
        slot = ("model.plane('P0', origin=(0, 0, 0), normal=(0, 0, 1))\nmodel.outline('O0', 'P0', "
                "[('line', (0, 0), (10, 0)), ('arc', (10, 0), (12, 2), (10, 4)), ('line', (10, 4), (0, 4)), "
                "('line', (0, 4), (0, 0))])\n")
        specs = {spec['id']: spec for spec in plan_recipes(run_program(slot), {})}
        corners, straight = ss.section_corners(specs['O0']['freeform'])
        self.assertFalse(straight)
        self.assertEqual(corners, [(0., 0., 0.), (0., 4., 0.)])

    def test_the_topology_key_of_older_parts_stays(self):
        # A key with the rails in it would refuse every definition edit of a part built before (TOPOLOGY_CHANGE_...).
        specs = plan_recipes(run_program(rings(SECTIONS)), {})
        key = next(item for item in topology(specs) if item['id'] == 'Skin')['freeform']
        self.assertEqual(sorted(key), ['closed', 'dir1', 'dir2'])

    def test_the_names_of_the_strips_are_taken(self):
        code = rings(SECTIONS) + "model.curve('Skin_Rail2', [(0, 0, 0), (1, 0, 0)])\n"
        refused(self, code, 'NATIVE_NAME_COLLISION')


class MatchTests(unittest.TestCase):
    """The edges of a surface against the corners of its sections, on polylines."""

    def edges(self, shift_after=None):
        corners = [[np.array([x, y, float(z)]) for x, y in points] for z, points in SECTIONS]
        lines = []
        for k in range(6):
            line = [corners[0][k], corners[1][k]]
            line.append(corners[2][(k + (1 if shift_after else 0)) % 6])
            lines.append(np.vstack([np.linspace(a, b, 9) for a, b in zip(line, line[1:])]))
        # The sides of the first and the last section are edges as well.
        for section in (corners[0], corners[2]):
            lines += [np.vstack([section[k], section[(k + 1) % 6]]) for k in range(6)]
        return lines, corners

    def test_a_right_surface_and_one_that_goes_a_corner_off(self):
        lines, corners = self.edges()
        self.assertEqual(ss.match_shifts(lines, corners), [])
        lines, corners = self.edges(shift_after=2)
        shifts = ss.match_shifts(lines, corners)
        self.assertEqual(len(shifts), 6)
        self.assertEqual(shifts[0], {'edge': 1, 'sections': [2, 3], 'corners': [1, 2], 'at': [7., 0., 20.]})

    def test_corners_that_lie_together_decide_nothing(self):
        corners = [[(0, 0, z), (5, 0, z), (5, 0 if z else 5, z)] for z in (0., 10., 20.)]
        edge = [(5, 5, 0), (5, 0, 10), (5, 0, 20)]
        self.assertEqual(ss.match_shifts([edge], corners), [])


class SectionWarningTests(unittest.TestCase):
    def warnings(self, code):
        program = run_program(code)
        return [item for item in program_warnings(program, draft_components(program))
                if item['code'].startswith('SECTION')]

    def test_a_side_that_vanishes(self):
        closing = [(0, HEXAGON), (10, HEXAGON[:5] + [(-.95, 2.45)])]
        found = self.warnings(rings(closing, ", match='auto'"))
        self.assertEqual([(item['code'], item['side'], item['section']) for item in found],
                         [('SECTION_SIDE_VANISHES', 5, 2)])
        self.assertEqual(self.warnings(rings(closing)), [], 'strips have no side to mistake')
        self.assertEqual(self.warnings(rings(SECTIONS, ", match='auto'")), [])

    def test_a_thin_rectangle_is_no_vanishing_side(self):
        bar = [(0, 0), (40, 0), (40, 1), (0, 1)]
        self.assertEqual(self.warnings(rings([(0, bar), (10, bar)], ", match='auto'")), [])

    def test_a_section_that_starts_at_another_corner(self):
        turned = [(0, HEXAGON), (10, HEXAGON[2:] + HEXAGON[:2])]
        found = self.warnings(rings(turned))
        self.assertEqual([(item['code'], item['section'], item['nearest_to_corner_1']) for item in found],
                         [('SECTION_STARTS_APART', 2, 5)])


class NativeMatchTests(unittest.TestCase):
    """build_through_curves with a fake document: when the surface is checked, built again with guides, refused."""

    def setUp(self):
        from solidworks_mcp.automation import shape_sheets as native
        self.native, self.calls, self.shifted = native, [], []
        self.feature = SimpleNamespace(Name='')
        c = SimpleNamespace(stage='', component='Skin', last_feature=lambda: self.feature, components={},
                            a=SimpleNamespace(_delete_feature_object=lambda *a: True), doc=None)
        c.require = lambda ok, text, code='X', **d: None if ok else self.fail(text)
        self.compiler = c
        for name, fake in (('through_curves', lambda c, kind, rows, crosses=(): self.calls.append((kind, list(crosses)))
                            or ['sheet']),
                           ('section_shifts', lambda bodies, sections: self.shifted.pop(0)),
                           ('name_bodies', lambda c, name, made: [name]), ('area', lambda made: 1.),
                           ('record', lambda c, name, spec, **facts: c.components.update({name: facts})),
                           ('build_strips', lambda c, spec: self.calls.append(('strips', len(spec['freeform']['rails'])))),
                           ('_spline_sketch', lambda c, name, points, closed: SimpleNamespace(Name=name))):
            patcher = patch.object(native, name, side_effect=fake)
            patcher.start()
            self.addCleanup(patcher.stop)

    def build(self, plan, kind='boundary_surface'):
        self.native.build_through_curves(self.compiler, {'id': 'Skin', 'kind': kind, 'freeform': plan})

    PLAN = {'dir1': ['O0', 'O1'], 'dir2': [], 'closed': True,
            'corners': [[(0., 0., z), (5., 0., z), (5., 5., z)] for z in (0., 10.)]}
    SHIFT = [{'edge': 1, 'sections': [1, 2], 'corners': [1, 2], 'at': [0, 0, 10]}]

    def test_strips_need_no_check(self):
        self.build({**self.PLAN, 'rails': [1, 2, 3]})
        self.assertEqual(self.calls, [('strips', 3)])

    def test_curved_sides_are_checked_and_built_again_with_guides(self):
        self.shifted = [self.SHIFT, []]
        self.build(self.PLAN)
        self.assertEqual(self.calls, [('boundary_surface', []), ('loft_surface', ['Skin_Rail1', 'Skin_Rail2',
                                                                                 'Skin_Rail3'])])
        self.assertEqual(self.compiler.components['Skin']['sections']['match'], 'corner_guides')

    def test_a_surface_that_stays_shifted_is_an_error(self):
        self.shifted = [self.SHIFT, self.SHIFT]
        with self.assertRaises(ProgramError) as caught:
            self.build(self.PLAN)
        self.assertEqual((caught.exception.code, caught.exception.details['shifts']),
                         ('SECTION_MATCH_SHIFTED', self.SHIFT))
        self.calls.clear()
        self.shifted = [self.SHIFT]
        with self.assertRaises(ProgramError) as caught:
            self.build({**self.PLAN, 'match': 'auto'})
        self.assertIn("Leave match='auto' out", str(caught.exception))
        self.assertEqual(len(self.calls), 1, "match='auto' is SolidWorks' own match, without a second attempt")


class GrooveRunTests(unittest.TestCase):
    HOST = "hull = model.prism('Hull', [(-20, -10), (20, -10), (20, 0), (-20, 0)], 100, center=(0, 0, 0), axis='Z')\n"

    def draft(self, rails):
        program = run_program(self.HOST + f"model.groove_run('Grooved', hull, {rails!r})\n")
        drafted = draft_components(program)
        self.assertEqual([item['code'] for item in program_warnings(program, drafted)], [])
        return program, drafted

    def test_a_groove_that_runs_out_to_a_point_and_to_a_line(self):
        zs, w, d = [-40, -20, 0, 20, 40], [0, 2, 3, 2, 1], [0, 1, 2, 1, 0]
        left = [(-w[i], .02, z) for i, z in enumerate(zs)]
        right = [(w[i], .02, z) for i, z in enumerate(zs)]
        floor = [(0, .02 - d[i], z) for i, z in enumerate(zs)]
        floor[-1] = left[-1]
        program, drafted = self.draft([left, right, floor])
        kinds = [node['kind'] for node in program['nodes']]
        self.assertEqual((kinds.count('boundary_surface'), kinds.count('planar_surface')), (3, 0))
        self.assertFalse(drafted['Grooved']['estimated'])
        self.assertLess(drafted['Grooved']['solid'].volume(), 40000)

    def test_open_ends_get_flat_faces(self):
        rails = [[(-1, 1, -60), (-2, 1, 60)], [(1, 1, -60), (2, 1, 60)], [(1, -2, -60), (2, -3, 60)],
                 [(-1, -2, -60), (-2, -3, 60)]]
        program, drafted = self.draft(rails)
        self.assertEqual([node['id'] for node in program['nodes'] if node['kind'] == 'planar_surface'],
                         ['Grooved_End1', 'Grooved_End2'])
        self.assertEqual(program['recipes'][-1]['kind'], 'groove_run')
        self.assertEqual(len(drafted['Grooved']['solid'].decompose()), 1)

    def test_rails_that_cannot_close(self):
        def code(rails):
            return self.HOST + f"model.groove_run('G', hull, {rails!r})\n"
        a, b = [(-1, 1, -60), (-1, 1, 60)], [(1, 1, -60), (1, 1, 60)]
        self.assertIn('3 to 24', refused(self, code([a, b]), 'INVALID_RECIPE'))
        self.assertIn('one point per station', refused(self, code([a, b, [(0, -1, -60), (0, -1, 0), (0, -1, 60)]]),
                                                       'INVALID_RECIPE'))
        self.assertIn('pair by pair', refused(self, code([a, b, [(0, -1, -60), (0, 1, 60)]]), 'INVALID_RECIPE'))
        bent = [a, b, [(1, -1, -60), (1, -1, 60)], [(-1, -1, -60), (-1, -1, 61)]]
        self.assertIn('off one plane', refused(self, code(bent), 'PLANAR_SURFACE_NOT_PLANAR'))


BOX = """
def box(name, x, y, z, cx=0, cy=0, cz=0):
    return model.prism(name, [(-x/2, -y/2), (x/2, -y/2), (x/2, y/2), (-x/2, y/2)], z, center=(cx, cy, cz), axis='Z')
"""


def pockets(at, block="box('Block', 40, 40, 10)"):
    return BOX + (f"model.combine('Body', [{block}, box('Slot', 10, 10, 6, -5, -5, 5), "
                  f"box('Pocket', 10, 10, 6, {at}, {at}, 5)], operation='difference')\n")


class TouchingCutterTests(unittest.TestCase):
    """CUTTERS_TOUCH_ALONG_EDGE and CUTTERS_NEARLY_TOUCH."""

    def touching(self, code):
        program = run_program(code)
        return [item for item in program_warnings(program, draft_components(program))
                if item['code'].startswith('CUTTERS')]

    def test_the_example_of_the_report(self):
        for at, gap in ((5.0002, .000283), (4.9998, .000283)):
            found = self.touching(pockets(at))
            self.assertEqual([item['code'] for item in found], ['CUTTERS_NEARLY_TOUCH'], at)
            self.assertEqual((sorted(found[0]['components']), found[0]['gap_mm'], found[0]['length_mm']),
                             (['Pocket', 'Slot'], gap, 3.))
            np.testing.assert_allclose(found[0]['at_mm'], [0, 0, 3.5], atol=2e-4)
        exact = self.touching(pockets(5))
        self.assertEqual([(item['code'], sorted(item['components'])) for item in exact],
                         [('CUTTERS_TOUCH_ALONG_EDGE', ['Pocket', 'Slot'])])
        self.assertIn('NATIVE_BOOLEAN_FAILED', exact[0]['action'])

    def test_a_real_distance_or_overlap_is_silent(self):
        for at in (5.05, 4.95, 6, 4):
            self.assertEqual(self.touching(pockets(at)), [], at)

    def test_a_small_step_is_no_contact(self):
        # The two pockets share a wall line with a step of 0.01 mm: two edges close together, one arc of material.
        code = BOX + ("model.combine('Body', [box('Block', 40, 40, 10), box('Slot', 10, 10, 6, -5, -5, 5), "
                      "box('Pocket', 10, 10, 6, 5, -4.99, 5)], operation='difference')\n")
        self.assertEqual(self.touching(code), [])

    def test_a_chain_of_differences_and_a_cut_that_reaches_the_surface(self):
        chained = BOX + ("a = model.combine('A', [box('Block', 40, 40, 10), box('Slot', 10, 10, 6, -5, -5, 5)], "
                         "operation='difference')\nmodel.combine('Body', [a, box('Pocket', 10, 10, 6, 5.0002, 5.0002, 5)], "
                         "operation='difference')\n")
        self.assertEqual([item['code'] for item in self.touching(chained)], ['CUTTERS_NEARLY_TOUCH'])
        wedge = BOX + ("model.combine('Body', [box('Block', 40, 40, 10), model.prism('Wedge', [(20, 0), (10, 5), "
                       "(10, -5)], 20, center=(0, 0, 0), axis='Z')], operation='difference')\n")
        found = self.touching(wedge)
        self.assertEqual([(item['code'], sorted(item['components'])) for item in found],
                         [('CUTTERS_TOUCH_ALONG_EDGE', ['Block', 'Wedge'])])
        self.assertIn('Wedge and the surface of Block', found[0]['action'])

    def test_rings_that_meet_on_a_circle(self):
        code = ("hole = model.combine('Groove', [model.revolve('Disc', [(0, 25), (5, 25)], axis='X'), "
                "model.revolve('Core', [(-1, 15), (6, 15)], axis='X')], operation='difference')\n"
                "model.combine('Body', [model.revolve('Block', [(-10, 20), (10, 20)], axis='X'), hole, "
                "model.revolve('Bore', [(-15, 15.0003), (0.0003, 15.0003)], axis='X')], operation='difference')\n")
        found = self.touching(code)
        self.assertEqual([item['code'] for item in found], ['CUTTERS_NEARLY_TOUCH'])
        self.assertAlmostEqual(found[0]['length_mm'], 2 * np.pi * 15, delta=.2)
        self.assertEqual(self.touching(code.replace('15.0003', '15.1').replace('0.0003', '0.1')), [])

    def test_a_union_that_touches_by_an_edge_keeps_its_own_warning(self):
        program = run_program(BOX + "model.combine('Body', [box('A', 10, 10, 10), box('B', 10, 10, 10, 10, 10)], "
                                    "operation='union')\n")
        codes = [item['code'] for item in program_warnings(program, draft_components(program))]
        self.assertEqual(codes, ['NON_MANIFOLD_EDGE_PREDICTED'])


class HalfSpaceTests(unittest.TestCase):
    """plane_cut and half_space without size cover everything they cut."""

    BAR = BOX + "b = box('B', 200, 100, 300)\n"

    def cut(self, code):
        program = run_program(self.BAR + code)
        drafted = draft_components(program)
        return (program['plane_cuts'][0], drafted['Cut']['solid'],
                [item for item in program_warnings(program, drafted) if item['code'] == 'PLANE_CUT_PARTIAL'])

    TOOL = ("h = model.half_space('H', (0, 40, 0), (0, 1, 0){size})\ng = box('G', 10, 10, 10, 0, 38, 0)\n"
            "t = model.combine('Tool', [h, g], operation='union')\nmodel.combine('Cut', [b, t], operation='difference')\n")

    def test_a_half_space_inside_a_tool(self):
        # Before: sized to G (30 mm), a 30 x 30 mm square was cut and the top stayed at 50, without a warning.
        cut, solid, warnings = self.cut(self.TOOL.format(size=''))
        self.assertEqual((cut['size'], cut['targets'], warnings), (413., ['G', 'B'], []))
        self.assertAlmostEqual(solid.volume(), 5399300., places=3)
        self.assertAlmostEqual(solid.bounding_box()[4], 40., places=6)

    def test_a_given_size_that_is_too_small_is_told_at_any_depth(self):
        _, _, warnings = self.cut(self.TOOL.format(size=', size=60'))
        self.assertEqual([(item['component'], item['cutter'], item['needed_size_mm']) for item in warnings],
                         [('Cut', 'H', 413.)])
        self.assertGreater(warnings[0]['remaining_mm3'], 1e5)

    def test_copies_of_a_half_space(self):
        cut, solid, warnings = self.cut("h = model.half_space('H', (90, 0, 0), (1, 0, 0))\nm = model.mirror('M', [h])\n"
                                        "model.combine('Cut', [b, m], operation='difference')\n")
        self.assertEqual((warnings, round(solid.volume(), 3), round(solid.bounding_box()[0], 6)), ([], 5700000., -90.))
        cut, solid, warnings = self.cut("h = model.half_space('H', (0, 1, 0), (0, 1, 0))\nm = model.place('M', [h], "
                                        "frame=model.frame(origin=(0, 39, 100), rotation=(0, 0, 0)))\n"
                                        "model.combine('Cut', [b, m], operation='difference')\n")
        self.assertEqual((warnings, round(solid.volume(), 3)), ([], 5400000.))
        self.assertGreater(cut['size'], 413)

    def test_an_intersection_keeps_the_whole_side(self):
        code = "h = model.half_space('H', (0, 40, 0), (0, -1, 0){size})\nmodel.combine('Cut', [b, h], operation='intersection')\n"
        _, solid, warnings = self.cut(code.format(size=''))
        self.assertEqual((round(solid.volume(), 3), warnings), (5400000., []))
        _, _, warnings = self.cut(code.format(size=', size=150'))
        self.assertEqual([(item['lost_mm3'], item['needed_size_mm']) for item in warnings], [(3374625., 413.)])

    def test_bodies_made_of_sheets(self):
        rails = ("s = model.boundary_surface('S', [model.curve('C1', [(-100, 0, -100), (0, 10, -100), (100, 0, -100)]), "
                 "model.curve('C2', [(-100, 0, 100), (0, 10, 100), (100, 0, 100)])])\n"
                 "t = model.thicken('T', s, 20, toward=(0, -50, 0))\nmodel.plane_cut('Cut', t, (0, 5, 0), (0, 1, 0))\n")
        cut, solid, warnings = self.cut(rails)
        self.assertEqual(warnings, [])
        self.assertGreater(cut['size'], 280)
        self.assertLessEqual(solid.bounding_box()[4], 5.001)
        square = [(-80, -80), (80, -80), (80, 80), (-80, 80)]
        sides = [('line', square[k], square[(k + 1) % 4]) for k in range(4)]
        knit = (f"o = [model.outline(f'O{{i}}', model.plane(f'P{{i}}', origin=(0, 0, z), normal=(0, 0, 1)), {sides!r}) "
                "for i, z in enumerate((-100, 100))]\nk = model.knit('K', [model.boundary_surface('S', o), "
                "model.planar_surface('Low', o[0]), model.planar_surface('High', o[1])])\n"
                "model.plane_cut('Cut', k, (0, 5, 0), (0, 1, 0))\n")
        cut, solid, warnings = self.cut(knit)
        self.assertEqual((cut['size'], round(solid.volume(), 3), warnings), (318., 2720000., []))

    def test_a_target_without_extents_is_an_error(self):
        with patch('solidworks_mcp.plane_reach.target_box', lambda *args: None):
            with self.assertRaises(ProgramError) as caught:
                run_program(self.BAR + "model.plane_cut('Cut', b, (0, 40, 0), (0, 1, 0))\n")
        self.assertEqual((caught.exception.code, caught.exception.details['targets']), ('HALF_SPACE_SIZE_UNKNOWN', ['B']))

    def test_a_tool_with_a_hole_may_leave_material(self):
        _, _, warnings = self.cut("h = model.half_space('H', (0, 40, 0), (0, 1, 0))\nt = model.combine('Tool', [h, "
                                  "box('Hole', 20, 60, 20, 0, 60)], operation='difference')\n"
                                  "model.combine('Cut', [b, t], operation='difference')\n")
        self.assertEqual(warnings, [])


def triangles_of(code, name='Body'):
    from solidworks_mcp.shape_solids import mesh_arrays
    drafted = draft_components(run_program(code))
    vertices, triangles, _ = mesh_arrays(drafted[name]['solid'])
    return vertices[triangles], drafted


class DefectPlaceTests(unittest.TestCase):
    def test_a_place_with_the_components_beside_it(self):
        from solidworks_mcp.mesh_places import defect_places, name_places
        mesh, drafted = triangles_of(pockets(5))
        places, count = defect_places(mesh)
        self.assertEqual((count, places), (1, [{'at_mm': [0., 0., 3.5], 'vertices_mm': [[0., 0., 2.], [0., 0., 5.]],
                                                'incident_count': 4, 'edges': 1, 'length_mm': 3.}]))
        name_places(places, drafted['Body'], drafted.meta['owners'])
        self.assertEqual(sorted(places[0]['components']), ['Pocket', 'Slot'])

    def test_edges_of_one_hole_are_one_place(self):
        from solidworks_mcp.mesh_places import defect_places
        mesh, _ = triangles_of(BOX + "box('Body', 10, 10, 10)\nbox('Far', 1, 1, 1, 50)\n")
        self.assertEqual(defect_places(mesh), ([], 0))
        places, count = defect_places(mesh[1:])
        self.assertEqual((count, places[0]['edges'], places[0]['incident_count']), (1, 3, 1))

    def test_shells_that_meet_in_a_point(self):
        from solidworks_mcp.mesh_places import defect_places
        one, _ = triangles_of(BOX + "box('Body', 10, 10, 10)\n")
        places, count = defect_places(np.concatenate([one, one + 10.]))
        self.assertEqual((count, places[0]['at_mm']), (1, [5., 5., 5.]))


class Automation:
    """The part of the automation the mesh check uses: bodies with one mesh per tessellation."""

    def __init__(self, meshes):
        self.meshes, self.tries = meshes, []
        self._runtime = SimpleNamespace(record_progress=lambda *args, **kwargs: None)

    def _get_solid_bodies(self, doc):
        return [SimpleNamespace(Name=name) for name in self.meshes]

    def _resolve_stl_settings(self, options, unit):
        return dict(options)

    @contextlib.contextmanager
    def _stl_export_scope(self, doc, settings, bodies=None, facts=None):
        yield None

    def _body_stl_triangles(self, doc, body, settings):
        first, later = self.meshes[body.Name]
        self.tries.append((body.Name, settings['deviation_mm']))
        return later if self.tries.count((body.Name, settings['deviation_mm'])) > 1 or \
            settings['deviation_mm'] != .02 or settings.get('selection') else first


class MeshCheckTests(unittest.TestCase):
    """MESH_NOT_MANIFOLD after create and edit."""

    def setUp(self):
        self.broken, self.drafted = triangles_of(pockets(5))
        self.sound, _ = triangles_of(BOX + "box('Body', 10, 10, 10)\n")
        self.native = {'components': {'Body': {'bodies': ['Boss1']}, 'Block': {'bodies': [], 'consumed_by': 'Body'}}}

    def check(self, meshes, **options):
        from solidworks_mcp.automation.mesh_health import mesh_warnings
        report = {}
        automation = Automation(meshes)
        return mesh_warnings(automation, None, self.native, self.drafted, report=report, **options), report, automation

    def test_a_body_no_tessellation_closes(self):
        found, report, _ = self.check({'Boss1': (self.broken, self.broken), 'Other': (self.sound, self.sound)})
        self.assertEqual((report['bodies'], report['closed']), (2, False))
        warning, = found
        self.assertEqual((warning['code'], warning['component'], warning['body'], warning['at_mm']),
                         ('MESH_NOT_MANIFOLD', 'Body', 'Boss1', [0., 0., 3.5]))
        self.assertEqual(sorted(warning['components']), ['Pocket', 'Slot'])
        self.assertIn('mesh_cleanup="bounded"', warning['action'])
        self.assertEqual(warning['nonmanifold_edges'], 1)

    def test_a_body_the_export_closes_itself_is_no_warning(self):
        found, report, automation = self.check({'Boss1': (self.broken, self.sound)})
        self.assertEqual((found, report['closed']), ([], True))
        self.assertGreater(len(automation.tries), 1)

    def test_only_the_changed_bodies(self):
        found, report, automation = self.check({'Boss1': (self.broken, self.broken), 'Other': (self.sound, self.sound)},
                                               names={'Other'})
        self.assertEqual((found, report['bodies'], {name for name, _ in automation.tries}), ([], 1, {'Other'}))

    def test_a_check_that_cannot_run_says_so(self):
        found, report, _ = self.check({'Boss1': (None, None)})
        self.assertEqual(found, [])
        self.assertIn('skipped', report)

    def test_a_body_with_kernel_faults_is_left_out(self):
        from solidworks_mcp.automation.shape_service import built_mesh_warnings
        report = {}
        automation = Automation({'Boss1': (self.broken, self.broken), 'Other': (self.sound, self.sound)})
        found = built_mesh_warnings(automation, None, self.native, self.drafted,
                                    [{'code': 'NATIVE_BODY_INVALID', 'body': 'Boss1'}], None, report)
        self.assertEqual((found, report['bodies']), ([], 1))

    def test_every_part_of_an_assembly_in_one_call(self):
        from solidworks_mcp.automation import mesh_health
        parts = {'Plate-1': 'Plate', 'Pin-1': 'Pin', 'Pin-2': 'Pin', 'Scan-1': 'Scan'}
        meshes = {'Plate': (self.broken, self.broken), 'Pin': (self.sound, self.sound)}

        class Model:
            def __init__(self, name):
                self.name = name

            def GetBodies2(self, kind, visible):
                return [SimpleNamespace(Name=self.name)] if self.name in meshes else None

        items = [SimpleNamespace(name=name, GetChildren=None, GetModelDoc2=Model(part)) for name, part in parts.items()]
        with patch('solidworks_mcp.automation.assembly_reading.components', lambda *a, **k: items), \
                patch('solidworks_mcp.automation.assembly_reading.component_record',
                      lambda item, full=True: {'name': item.name, 'path': f'C:/{parts[item.name]}.SLDPRT',
                                               'file': f'{parts[item.name]}.SLDPRT', 'configuration': 'Default'}), \
                patch('solidworks_mcp.automation.com_utils.read_scope', lambda *a: contextlib.nullcontext()), \
                patch('solidworks_mcp.automation.com_utils.typed', lambda item, kind: item), \
                patch('solidworks_mcp.automation.shape_parametric.read_record', lambda model, use_cache=True: None):
            report = mesh_health.assembly_meshes(Automation(meshes), None)
            self.assertEqual([(row['part'], row['passed'], row['instances']) for row in report['parts']],
                             [('Plate.SLDPRT', False, 1), ('Scan.SLDPRT', None, 1), ('Pin.SLDPRT', True, 2)])
            self.assertEqual((report['failing'], report['passed']), (['Plate.SLDPRT'], False))
            self.assertEqual(report['parts'][0]['failing'][0]['at_mm'], [0., 0., 3.5])
            one = mesh_health.assembly_meshes(Automation(meshes), None, names=['Pin-2'])
            self.assertEqual([row['part'] for row in one['parts']], ['Pin.SLDPRT'])
            with self.assertRaises(ProgramError) as caught:
                mesh_health.assembly_meshes(Automation(meshes), None, names=['Nut-1'])
            self.assertEqual(caught.exception.code, 'UNKNOWN_COMPONENT')



class FailingCheckTests(unittest.TestCase):
    def test_a_check_that_fails_is_in_the_log_and_breaks_nothing(self):
        from solidworks_mcp import shape_checks
        program = run_program("model.prism('A', [(0, 0), (10, 0), (10, 10), (0, 10)], 5)")
        with patch.object(shape_checks, 'tube_bends', side_effect=RuntimeError('no such bend')), \
                self.assertLogs('solidworks_mcp.shape_checks', 'WARNING') as logged:
            self.assertEqual([], shape_checks.program_warnings(program, None))
        self.assertIn('no such bend', '\n'.join(logged.output))


if __name__ == '__main__':
    unittest.main()
