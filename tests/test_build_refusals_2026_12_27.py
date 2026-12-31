"""What SolidWorks refuses, said before the build (27.12.2026), without SolidWorks: every warning on one block, its
neighbour silent."""
import math
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from solidworks_mcp import after_build, build_refusals, shape_recipes, shape_sheets
from solidworks_mcp.automation import native_refusals, shape_freeform as native
from solidworks_mcp.cache_budget import WeighedCache
from solidworks_mcp.shape_checks import program_warnings
from solidworks_mcp.shape_draft import draft_components
from solidworks_mcp.shape_equations import plan_recipes, topology
from solidworks_mcp.shape_freeform import plan_freeform
from solidworks_mcp.shape_program import ProgramError, run_program
from solidworks_mcp.union_contacts import cut_contacts

HELPERS = """def box(name, sx, sy, sz, x=0, y=0, z=0):
    corners = [(-sx/2, -sy/2), (sx/2, -sy/2), (sx/2, sy/2), (-sx/2, sy/2)]
    return model.prism(name, corners, sz, center=(x, y, z), axis='Z')
def poly(pts):
    return [('line', pts[i], pts[(i + 1) % len(pts)]) for i in range(len(pts))]
"""
BLOCK = ("b = box('B', 40, 20, 20)\n"
         "top = model.plane('Top_Plane', origin=(0, 10, 0), normal=(0, 1, 0))\n")


def cut(points, depth=5, more=''):
    return (BLOCK + f"line = model.outline('Line', top, poly({points}))\n"
            f"model.extrude('Cut', line, operation='cut', direction=(0, -1, 0), depth={depth}, scope=[b]{more})\n")


def drafted(code):
    program = run_program(HELPERS + code)
    return program, draft_components(program)


def said(code, *names):
    """The warnings of the program, only those of the codes when names are given."""
    found = program_warnings(*drafted(code))
    return [item for item in found if not names or item['code'] in names]


def line_of(code, text):
    return next(number for number, line in enumerate((HELPERS + code).splitlines(), start=1) if text in line)


class CutTests(unittest.TestCase):
    def test_a_layer_of_15_micrometres_is_not_cut(self):
        code = cut([(19.985, -5), (25, -5), (25, 5), (19.985, 5)])
        found, = said(code)
        self.assertEqual((found['code'], found['component'], found['cutter'], found['line']),
                         ('CUT_REMOVES_NOTHING', 'Cut', 'Cut', line_of(code, "'Cut'")))
        self.assertAlmostEqual(found['thickness_mm'], .015, delta=.002)
        self.assertAlmostEqual(found['at_mm'][0], 19.99, delta=.02)

    def test_a_layer_of_50_micrometres_is_cut(self):
        self.assertEqual(said(cut([(19.95, -5), (25, -5), (25, 5), (19.95, 5)])), [])

    def test_a_rounded_corner_of_a_quarter_of_a_cubic_millimetre_is_cut(self):
        # 42 of these in 37 programs of the user build: the 0.5 mm3 the report asked for would have warned about all.
        code = cut([(19.7, 9.7), (21, 9.7), (21, 11), (19.7, 11)], depth=2)
        self.assertEqual(said(code), [])

    def test_a_cutter_beside_the_body_of_a_difference(self):
        code = "model.combine('D', [box('B', 40, 20, 20), box('C', 5, 5, 5, 40), box('E', 5, 50, 5)], " \
               "operation='difference')\n"
        found, = said(code)
        self.assertEqual((found['code'], found['cutter'], found['removed_mm3']), ('CUT_REMOVES_NOTHING', 'C', 0.0))
        self.assertIn('the body stays as it is', found['action'])

    def test_a_cut_that_takes_the_whole_body(self):
        both = "[box('Small', 5, 5, 5), box('Big', 40, 20, 20)]"
        found, = said(f"model.combine('D', {both}, operation='difference')\n")
        self.assertEqual((found['code'], found['component'], found['cutters'], found['targets']),
                         ('CUT_REMOVES_ALL', 'D', ['Big'], ['Small']))
        self.assertIn('Big takes all of Small', found['action'])
        self.assertEqual(said(f"model.combine('D', {both[:-1]}][::-1], operation='difference')\n"), [])
        # A plane that keeps the other side, and a cut extrude: the same mistake.
        self.assertEqual([item['code'] for item in said(BLOCK + "model.plane_cut('D', b, (0, 30, 0), (0, -1, 0))\n")],
                         ['CUT_REMOVES_ALL'])
        found, = said(cut([(-30, -30), (30, -30), (30, 30), (-30, 30)], depth=25))
        self.assertEqual((found['code'], found['component'], found['targets']), ('CUT_REMOVES_ALL', 'Cut', ['B']))
        self.assertNotIn('cutters', found)

    def test_an_intersection_without_a_common_volume(self):
        for place, gap, words in ((25, 2.5, '2.5 mm apart'), (22.5, 0., 'they only touch'), (60, None, 'more than 5 mm')):
            found, = said(f"model.combine('D', [box('B', 40, 20, 20), box('C', 5, 5, 5, {place})], "
                          "operation='intersection')\n")
            self.assertEqual((found['code'], found['components']), ('INTERSECTION_EMPTY', ['B', 'C']))
            self.assertIn(words, found['action'])
            self.assertEqual(found.get('gap_mm'), gap)

    def test_only_the_first_empty_result_is_named(self):
        code = ("d = model.combine('D', [box('Small', 5, 5, 5), box('Big', 40, 20, 20)], operation='difference')\n"
                "model.combine('E', [d, box('F', 5, 50, 5)], operation='difference')\n")
        self.assertEqual([(item['code'], item['component']) for item in said(code)], [('CUT_REMOVES_ALL', 'D')])

    def test_a_slot_through_the_block_splits_it(self):
        found, = said(cut([(-1, -15), (1, -15), (1, 15), (-1, 15)], depth=25))
        self.assertEqual((found['code'], found['predicted_pieces'], found['expected_bodies'], found['gap_mm']),
                         ('CUT_SPLITS_BODY', 2, 1, 2.0))
        for piece in found['pieces']:
            self.assertAlmostEqual(piece['volume_mm3'], 7600.0, delta=.01)
        self.assertIn('EXTRUDE_BODY_COUNT', found['action'])

    def test_expected_bodies_says_that_it_is_meant(self):
        self.assertEqual(said(cut([(-1, -15), (1, -15), (1, 15), (-1, 15)], depth=25, more=', expected_bodies=2')), [])
        found, = said(cut([(-1, -15), (1, -15), (1, 15), (-1, 15)], depth=5, more=', expected_bodies=2'))
        self.assertEqual((found['code'], found['predicted_pieces']), ('CUT_LEAVES_FEWER_BODIES', 1))

    def test_a_blind_slot_leaves_one_body(self):
        self.assertEqual(said(cut([(-1, -15), (1, -15), (1, 15), (-1, 15)], depth=5)), [])

    def test_a_difference_that_splits(self):
        code = "model.combine('D', [box('B', 40, 20, 20), box('C', 5, 50, 50)], operation='difference')\n"
        self.assertEqual([item['code'] for item in said(code)], ['CUT_SPLITS_BODY'])
        self.assertEqual(said(code.replace("'difference')", "'difference', expected_bodies=2)")), [])

    def test_a_plane_that_cuts_the_ridge_off_an_estimated_shell_splits_it(self):
        # Found by a live build of 28.12.2026: the draft of a thickened sheet is an estimate and was not looked at, and
        # the build failed (expected 1, got 2). The ridge at x = 40 goes, the two feet lie 38 mm apart.
        shell = ("a = model.curve('A', [(0, 0, 0), (40, 14, 0), (80, 0, 0)])\n"
                 "b = model.curve('B', [(0, 0, 60), (40, 14, 60), (80, 0, 60)])\n"
                 "skin = model.boundary_surface('Skin', [a, b])\n"
                 "shell = model.thicken('Shell', skin, 3, toward=(40, -50, 30))\n")
        found, = said(shell + "model.plane_cut('Cut', shell, (0, 6, 0), (0, 1, 0))\n")
        self.assertEqual((found['code'], found['certainty'], found['predicted_pieces'], found['expected_bodies']),
                         ('CUT_SPLITS_BODY', 'likely', 2, 1))
        self.assertIn('Set expected_bodies=2', found['action'])
        # Meant, or cut above the ridge, or two halves nearer to each other than the draft can tell: nothing is said.
        meant = "model.combine('Cut', [shell, half], operation='difference', expected_bodies=2)\n"
        self.assertEqual(said(shell + "half = model.half_space('Half', (0, 6, 0), (0, 1, 0))\n" + meant), [])
        self.assertEqual(said(shell + "model.plane_cut('Cut', shell, (0, 12.5, 0), (0, 1, 0))\n", 'CUT_SPLITS_BODY'), [])
        saw = "saw = model.rounded_prism('Saw', .6, 80, 200, 0, center=(20, 0, 30))\n"
        self.assertEqual(said(shell + saw + "model.combine('Cut', [shell, saw], operation='difference')\n",
                              'CUT_SPLITS_BODY'), [])
        # A cut extrude through it in the same way.
        slot = ("line = model.outline('Line', 'Top', poly([(18, 10), (22, 10), (22, -70), (18, -70)]))\n"
                "model.extrude('Slot', line, operation='cut', direction=(0, 1, 0), until='through_all', scope=[shell]%s)\n")
        found, = said(shell + slot % '')
        self.assertEqual((found['code'], found['component'], found['certainty'], found['predicted_pieces'],
                          found['expected_bodies']), ('CUT_SPLITS_BODY', 'Slot', 'likely', 2, 1))
        self.assertIn('EXTRUDE_BODY_COUNT', found['action'])
        self.assertEqual(said(shell + slot % ', expected_bodies=2'), [])

    def test_a_gap_under_the_fillet_may_be_closed_by_it(self):
        code = ("u = model.combine('U', [box('A', 20, 20, 20), box('W', 5, 20, 40)])\n"
                "f = model.fillet('F', u, 1.5, edges={'between': ['A', 'W']})\n"
                "model.combine('D', [f, box('C', 30, 1, 60)], operation='difference')\n")
        found, = said(code, 'CUT_SPLITS_BODY')
        self.assertEqual((found['certainty'], found['fillet_mm'], found['gap_mm']), ('possible', 1.5, 1.0))
        self.assertIn('preview', found['action'])

    def test_pins_of_one_component_stay_as_many_as_they_were(self):
        # Three pins in one extrude, shortened by one cut: three bodies before and after.
        pins = ("low = model.plane('Low', origin=(0, 0, 0), normal=(0, 1, 0))\n"
                "line = model.outline('Pins', low, poly([(0, 0), (4, 0), (4, 4), (0, 4)]) + "
                "poly([(10, 0), (14, 0), (14, 4), (10, 4)]) + poly([(20, 0), (24, 0), (24, 4), (20, 4)]))\n"
                "pins = model.extrude('Pin', line, depth=20)\n"
                "up = model.plane('Up', origin=(0, 20, 0), normal=(0, 1, 0))\n"
                "wide = model.outline('Wide', up, poly([(-5, -5), (30, -5), (30, 10), (-5, 10)]))\n"
                "model.extrude('Short', wide, operation='cut', direction=(0, -1, 0), depth=5, scope=[pins])\n")
        self.assertEqual(said(pins, 'CUT_SPLITS_BODY', 'CUT_LEAVES_FEWER_BODIES'), [])

    def test_expected_bodies_of_an_extrude_is_checked_and_kept_out_of_older_parts(self):
        plain, _ = drafted(cut([(-1, -15), (1, -15), (1, 15), (-1, 15)], depth=25))
        split, _ = drafted(cut([(-1, -15), (1, -15), (1, 15), (-1, 15)], depth=25, more=', expected_bodies=2'))
        self.assertNotIn('expected_bodies', plain['nodes'][-1]['geometry'])
        self.assertEqual(split['nodes'][-1]['geometry']['expected_bodies'], 2)
        plans = [plan_recipes(program, {}) for program in (plain, split)]
        self.assertNotEqual(*(topology(plan) for plan in plans))
        for wrong in ('0', '33', "'two'", 'True'):
            with self.assertRaises(ProgramError) as caught:
                run_program(HELPERS + cut([(-1, -15), (1, -15), (1, 15), (-1, 15)], more=f', expected_bodies={wrong}'))
            self.assertEqual(caught.exception.code, 'INVALID_BODY_COUNT', wrong)


class SelectorTests(unittest.TestCase):
    def test_components_that_do_not_meet_have_no_edge_between_them(self):
        code = ("u = model.combine('U', [box('A', 20, 20, 20), box('M', 5, 10, 5, 0, 14), box('C', 5, 5, 5, 0, 20)])\n"
                "model.fillet('F', u, 1, edges={'between': ['A', 'C']})\n")
        found, = said(code, 'EDGES_NOT_FOUND')
        self.assertEqual((found['component'], found['line']), ('F', line_of(code, "'F'")))
        self.assertGreater(found['apart_mm'], 0)
        self.assertEqual(len(found['nearest_edge_mm']), 2)

    def test_components_that_meet_are_silent(self):
        code = ("u = model.combine('U', [box('A', 20, 20, 20), box('C', 5, 40, 5)])\n"
                "model.fillet('F', u, 1, edges={'between': ['A', 'C']})\n")
        self.assertEqual(said(code, 'EDGES_NOT_FOUND'), [])

    def test_a_component_without_a_face_left(self):
        code = ("u = model.combine('U', [box('A', 20, 20, 20), box('In', 5, 5, 5)])\n"
                "model.fillet('F', u, 1, edges={'between': ['A', 'In']})\n")
        found, = said(code, 'EDGES_NOT_FOUND')
        self.assertEqual(found['without_faces'], ['In'])

    def test_a_ball_has_no_flat_face(self):
        code = ("e = model.ellipsoid('Ball', (6, 6, 6), center=(0, 0, 0))\n"
                "model.fillet('F', e, 1, edges={'planar_loop': {'axis': 'Y', 'side': 'max'}})\n")
        self.assertEqual([item['component'] for item in said(code, 'EDGES_NOT_FOUND')], ['F'])
        flat = "model.fillet('F', box('B', 20, 20, 20), 1, edges={'planar_loop': {'axis': 'Y', 'side': 'max'}})\n"
        self.assertEqual(said(flat, 'EDGES_NOT_FOUND'), [])


class EndFaceTests(unittest.TestCase):
    CODE = ("b = box('B', 40, 20, 20)\npl = model.plane('P', origin=(0, 40, 0), normal=(0, 1, 0))\n"
            "o = model.outline('O', pl, poly([({0}, -3), ({1}, -3), ({1}, 3), ({0}, 3)]))\n"
            "model.extrude('E', o, direction=(0, -1, 0), until=('up_to_face', model.face(b, origin=(0, 30, 0), "
            "direction=(0, {2}, 0))))\n")

    def test_an_outline_beside_the_face(self):
        found, = said(self.CODE.format(55, 65, -1), 'FACE_BEHIND_PROFILE', 'FACE_MISS')
        self.assertEqual((found['code'], found['component'], found['host']), ('FACE_BEHIND_PROFILE', 'E', 'B'))

    def test_an_outline_over_the_face(self):
        self.assertEqual(said(self.CODE.format(-5, 5, -1), 'FACE_BEHIND_PROFILE', 'FACE_MISS'), [])

    def test_a_face_ray_that_looks_away(self):
        # Native: FACE_MISS after the host was built (tests/live_drafts.py, slots on a drum).
        found, = said(self.CODE.format(-5, 5, 1), 'FACE_BEHIND_PROFILE', 'FACE_MISS')
        self.assertEqual((found['code'], found['face_direction']), ('FACE_MISS', [0.0, 1.0, 0.0]))
        self.assertIn('The opposite direction meets it', found['action'])


class SurfaceTests(unittest.TestCase):
    def cap(self, deviation):
        ring = [(round(20 * math.cos(math.radians(a)), 6),
                 round(10 + deviation * math.cos(math.radians(2 * a)), 6), round(12 * math.sin(math.radians(a)), 6))
                for a in range(0, 360, 15)]
        return (f"model.curve('Low', {[(x, 0, z) for x, _, z in ring]}, closed=True)\n"
                f"model.curve('High', {ring}, closed=True)\n"
                "skin = model.boundary_surface('Skin', ['Low', 'High'])\n"
                "model.planar_surface('Cap', skin, at=(20, 10, 0))\n")

    def test_curves_that_cross_inside_the_skin(self):
        code = ("a = model.curve('C1', [(0, 0, 0), (20, 0, 0), (40, 0, 0)])\n"
                "b = model.curve('C2', [(0, 0, 10), (20, 0, 0), (40, 0, -10)])\nmodel.boundary_surface('S', [a, b])\n")
        found, = said(code, 'SURFACE_CURVES_CROSS')
        self.assertEqual(found['curves'], ['C1', 'C2'])
        self.assertAlmostEqual(math.dist(found['at_mm'], (20, 0, 0)), 0, delta=.01)

    def test_curves_that_share_an_end(self):
        code = ("a = model.curve('C1', [(0, 0, 0), (20, 0, 0), (40, 0, 0)])\n"
                "b = model.curve('C2', [(0, 0, 0), (20, 0, 5), (40, 0, 10)])\nmodel.boundary_surface('S', [a, b])\n")
        self.assertEqual(said(code, 'SURFACE_CURVES_CROSS'), [])

    def test_a_loop_farther_off_its_plane_than_solidworks_caps(self):
        # SW2026 SP2.1 caps a loop 0.0057 mm off its plane and refuses one of 0.0113 (tests/live_drafts.py).
        found, = said(self.cap(.01), 'PLANAR_SURFACE_NOT_PLANAR')
        self.assertEqual((found['component'], found['sheet']), ('Cap', 'Skin'))
        self.assertAlmostEqual(found['deviation_mm'], .0112, delta=.0005)
        self.assertEqual(len(found['at_mm']), 3)
        self.assertEqual(said(self.cap(.005), 'PLANAR_SURFACE_NOT_PLANAR'), [])

    def test_a_loop_the_draft_cannot_cap_names_its_farthest_point(self):
        found, = said(self.cap(.2), 'PLANAR_SURFACE_NOT_PLANAR')
        self.assertAlmostEqual(found['deviation_mm'], .2244, delta=.001)
        self.assertAlmostEqual(abs(found['at_mm'][1] - 10), .2, delta=.01)

    def test_off_plane(self):
        off, at = shape_sheets.off_plane([(0, 0, 0), (10, 0, 0), (10, 10, 0), (0, 10, 0), (5, 5, .5)])
        self.assertAlmostEqual(off, .4, delta=.01)
        self.assertEqual(at, [5, 5, .5])


class DraftAngleTests(unittest.TestCase):
    def slot(self, depth):
        return (BLOCK + "line = model.outline('Line', top, poly([(-15, -.35), (15, -.35), (15, .35), (-15, .35)]))\n"
                f"model.extrude('Groove', line, operation='cut', direction=(0, -1, 0), depth={depth}, "
                "draft=(22, 'inward'), scope=[b])\n")

    def test_walls_that_meet_before_the_depth(self):
        found, = said(self.slot(1.2), 'DRAFT_ANGLE_CLOSES_EDGES')
        self.assertAlmostEqual(found['closed_at_mm'], .35 / math.tan(math.radians(22)), delta=1e-3)
        self.assertEqual((found['component'], found['draft_deg']), ('Groove', 22))

    def test_walls_that_do_not_meet(self):
        self.assertEqual(said(self.slot(.6)), [])

    def test_a_drafted_pocket_is_one_piece_without_a_film_over_it(self):
        # Slot2 of the report: 5066.6 mm3 and one piece; a film stayed over the pocket at a face that is not a binary
        # number, and the block fell into two.
        code = ("b = model.prism('Slot2_Block', [(-10, -10), (10, -10), (10, 10), (-10, 10)], 24.972, "
                "center=(0, 12.486, 0), axis='Y')\n"
                "face = model.plane('Face', origin=(0, 24.972, 0), normal=(0, 1, 0))\n"
                "o = model.outline('O', face, poly([(-3, -3), (3, -3), (3, 3), (-3, 3)]))\n"
                "model.extrude('Pocket', o, operation='cut', direction=(0, -1, 0), depth=3, draft=(5, 'inward'), "
                "scope=[b])\n")
        program, found = drafted(code)
        solid = found['Pocket']['solid']
        a = 6 - 2 * 3 * math.tan(math.radians(5))
        self.assertAlmostEqual(solid.volume(), 400 * 24.972 - (36 + a * a + 6 * a), delta=.02)
        self.assertEqual(len(build_refusals.pieces(solid)), 1)
        self.assertEqual(program_warnings(program, found), [])


class PieceTests(unittest.TestCase):
    """The bodies of a large mesh of many pieces: a lattice tower waited three minutes for decompose()."""

    def scattered(self, balls=30, sides=96):
        """Balls of several sizes apart from each other, one of them hollow, and a grain below the limit."""
        from manifold3d import Manifold
        parts = [Manifold.sphere(1 + index % 5 * .1, sides).translate((4. * (index % 6), 4. * (index // 6), index * .01))
                 for index in range(balls)]
        if balls > 7:
            parts[7] -= Manifold.sphere(.5, sides).translate((4., 4., .07))
        return Manifold.batch_boolean([*parts, Manifold.sphere(.03, 8).translate((-9., 0., 0.))], self.add)

    def setUp(self):
        from manifold3d import OpType
        self.add = OpType.Add

    def test_a_large_mesh_gives_what_decompose_gives_without_calling_it(self):
        solid = self.scattered()
        self.assertGreater(solid.num_tri() * 32, build_refusals.QUICK_STEPS)
        plain = sorted((piece.volume(), piece.bounding_box()) for piece in solid.decompose())
        self.assertEqual(len(plain), 32)
        self.assertLess(plain[0][0], 0.)                # the hollow inside one ball
        for smallest, expected in ((build_refusals.PIECE_MM3, 30), (0., 31)):
            with patch.object(build_refusals, 'QUICK_STEPS', 0):
                many = build_refusals._pieces_of_many(solid, smallest)
            found = build_refusals.pieces(solid, smallest)
            self.assertEqual((len(many), len(found)), (expected, expected))
            volumes = [piece.volume() for piece in found]
            self.assertEqual(volumes, sorted(volumes, reverse=True))
            for (volume, box), piece in zip(plain[-expected:], reversed(found)):
                self.assertAlmostEqual(piece.volume(), volume, places=9)
            boxes = sorted(tuple(round(v, 9) for v in piece.bounding_box()) for piece in found)
            self.assertEqual(boxes, sorted(tuple(round(v, 9) for v in box) for _, box in plain[-expected:]))

    def test_the_quick_case_and_a_piece_that_comes_out_wrong_go_to_decompose(self):
        from manifold3d import Manifold
        solid = self.scattered(4, 48)
        self.assertIsNone(build_refusals._pieces_of_many(solid, 0.))
        with patch.object(build_refusals, 'QUICK_STEPS', 0):
            self.assertEqual(len(build_refusals._pieces_of_many(solid, build_refusals.PIECE_MM3)), 4)
            with patch('manifold3d.Mesh64', lambda points, faces: __import__('manifold3d').Mesh(
                    np.asarray(points * .5, np.float32), np.asarray(faces, np.uint32))):
                self.assertIsNone(build_refusals._pieces_of_many(solid, build_refusals.PIECE_MM3))
        self.assertEqual(build_refusals.pieces(Manifold()), [])

    def test_a_union_of_many_pieces_is_warned_of_as_before(self):
        rows = ''.join(f"parts.append(model.dome('D{i}', 2, 2, center=({i % 6 * 5}, 0, {i // 6 * 5})))\n" for i in range(12))
        program = run_program('parts = []\n' + rows + "model.combine('All', parts, expected_bodies=12)\n")
        self.assertNotIn('UNION_DISCONNECTED_PREDICTED', [item['code'] for item in program_warnings(program, draft_components(program))])


class UnionTests(unittest.TestCase):
    def test_a_cavity_is_no_body(self):
        code = ("h = model.combine('Hollow', [box('B', 20, 20, 20), box('In', 10, 10, 10)], operation='difference')\n"
                "model.combine('U', [h, box('Lug', 5, 30, 5)])\n")
        self.assertEqual(said(code, 'UNION_DISCONNECTED_PREDICTED'), [])

    def test_two_blocks_apart_are_two_bodies(self):
        found, = said("model.combine('U', [box('A', 10, 10, 10), box('B', 10, 10, 10, 30)])\n",
                      'UNION_DISCONNECTED_PREDICTED')
        self.assertEqual(found['predicted_pieces'], 2)
        self.assertNotIn('certainty', found)

    def test_a_gap_under_the_fillet_is_only_possible(self):
        code = ("f = model.fillet('F', box('A', 10, 10, 10), 1, edges='all')\n"
                "model.combine('U', [f, box('B', 10, 10, 10, 10.5)])\n")
        found, = said(code, 'UNION_DISCONNECTED_PREDICTED')
        self.assertEqual((found['certainty'], found['fillet_mm']), ('possible', 1.0))

    def test_inputs_that_touch_where_a_cutter_goes(self):
        code = ("u = model.combine('U', [box('A', 10, 10, 10), box('B', 10, 10, 10, 10, 10)])\n"
                "model.combine('D', [u, box('C', 4, 4, 20, 5, 5)], operation='difference')\n")
        found = cut_contacts(*drafted(code))
        self.assertEqual([(item['code'], item['component'], item['components'], item['cut_by']) for item in found],
                         [('UNION_INPUTS_TOUCH', 'U', ['A', 'B'], 'C')])
        self.assertAlmostEqual(math.dist(found[0]['at_mm'][:2], (5, 5)), 0, delta=.05)
        overlapping = code.replace("'B', 10, 10, 10, 10, 10", "'B', 10, 10, 10, 9.9, 9.9")
        self.assertEqual(cut_contacts(*drafted(overlapping)), [])


class ThinSectionTests(unittest.TestCase):
    def frame(self, wall):
        w = wall
        return ("o = model.outline('Frame', 'Top', poly([(-50, -30), (50, -30), (50, 30), (-50, 30)]) + "
                f"poly([({-50 + w}, {-30 + w}), ({50 - w}, {-30 + w}), ({50 - w}, {30 - w}), ({-50 + w}, {30 - w})]))\n"
                "model.extrude('Rim', o, depth=3)\n")

    def test_frames_of_every_wall_have_their_volume(self):
        for wall, volume in ((2, 1872.0), (1.5, 1413.0), (1, 948.0), (.4, 382.1), (.05, 48.0)):
            program, found = drafted(self.frame(wall))
            self.assertAlmostEqual(found['Rim']['solid'].volume(), volume, delta=.06, msg=wall)

    def test_a_thin_ring(self):
        code = "o = model.outline('Ring', 'Top', [('circle', (0, 0), 50), ('circle', (0, 0), 49.6)])\n" \
               "model.extrude('Rim', o, depth=3)\n"
        _, found = drafted(code)
        self.assertAlmostEqual(found['Rim']['solid'].volume(), 374.4, delta=1.5)

    def test_the_inner_point_lies_in_the_material(self):
        for wall in (1.5, .4, .05):
            program = run_program(HELPERS + self.frame(wall))
            plans = {}
            for node in program['nodes']:
                plans[node['id']] = plan_freeform(node['kind'], node['id'], node['geometry'], plans)
            for point in plans['Rim']['interiors']:
                x, z = abs(point[0]), abs(point[2])
                self.assertTrue(x <= 50 and z <= 30 and (x > 50 - wall or z > 30 - wall), (wall, point))


class Hits:
    """ray_hits of a body that is a pocket of the given floor: one hit per ray, or none."""

    def __init__(self, floors):
        self.floors = floors

    def __call__(self, doc, bodies, origins, direction):
        origins = origins if isinstance(origins, list) else [origins]
        return [[] if self.floors(origin) is None else
                [{'distance': self.floors(origin), 'exit': False, 'point': origin, 'normal': (0, 1, 0), 'body': 0}]
                for origin in origins]


class EndCheckTests(unittest.TestCase):
    def plan(self, depth=.6, draft=(22, 'inward'), points=5, rooms=None):
        interiors = [(x, 10., 0.) for x in np.linspace(-20, 20, points)]
        return {'operation': 'cut', 'interior': interiors[0], 'interiors': interiors, 'direction': (0., -1., 0.),
                'draft': draft, 'depth': depth, 'end': {'type': 'blind'},
                **({'interior_rooms': rooms} if rooms else {})}

    def measure(self, plan, floors, expected):
        with patch.object(native, 'ray_hits', Hits(floors)):
            return native._measure_end(SimpleNamespace(doc=None), plan, ['body'], expected)

    def test_rays_that_end_in_a_drafted_wall_do_not_count(self):
        # The first point lies 0.22 from an edge: at 22 degrees the wall is met at 0.544 of 0.6 (L1392 of the session).
        plan = self.plan(rooms=[.22, .35, .35, .35, .35])
        self.assertAlmostEqual(self.measure(plan, lambda p: .544 if p[0] == -20 else .6, .6), .6)

    def test_a_wrong_depth_is_still_measured(self):
        plan = self.plan(rooms=[.35] * 5)
        self.assertAlmostEqual(self.measure(plan, lambda p: .3, .6), .3)

    def test_an_end_on_a_curved_face_is_compared_ray_by_ray(self):
        plan = {**self.plan(draft=None), 'end': {'type': 'offset_from_face'}}
        floor = lambda p: 5 + (p[0] / 20) ** 2
        expected = native.RayEnds.of([floor(p) for p in [plan['interior']] + plan['interiors']])
        self.assertIsInstance(expected, native.RayEnds)
        with patch.object(native, 'ray_hits', Hits(floor)):
            measured, planned = native._compare_ends(SimpleNamespace(doc=None), plan, ['body'], expected)
        self.assertAlmostEqual(measured, planned)
        with patch.object(native, 'ray_hits', Hits(lambda p: floor(p) - .5)):
            measured, planned = native._compare_ends(SimpleNamespace(doc=None), plan, ['body'], expected)
        self.assertAlmostEqual(planned - measured, .5)

    def test_equal_distances_are_one_number(self):
        self.assertEqual(native.RayEnds.of([5., None, 5.00001]), 5.)
        self.assertIsNone(native.RayEnds.of([None, None]))


class GrooveTests(unittest.TestCase):
    LINE = "model.groove('G', box('B', 40, 20, 20), [(-10, 10, 0), (0, 10, 2), (10, 10, 0)], width=.8{0})\n"

    def plan(self, more):
        program = run_program(HELPERS + self.LINE.format(more))
        return shape_recipes.plan_groove('G', program['nodes'][-1]['geometry'], {})

    def refused(self, more):
        with self.assertRaises(ProgramError) as caught:
            self.plan(more)
        return caught.exception.code

    def test_the_depth_of_a_v_follows_from_its_angle(self):
        self.assertAlmostEqual(self.plan(", profile='v'")['depth'], .4)
        self.assertAlmostEqual(self.plan(", profile='v', angle=60")['depth'], .4 / math.tan(math.radians(30)))
        self.assertAlmostEqual(self.plan(", profile='v', depth=.5")['depth'], .5)

    def test_what_a_v_does_not_take(self):
        self.assertEqual(self.refused(", profile='u'"), 'INVALID_RECIPE')
        self.assertEqual(self.refused(', angle=60'), 'INVALID_RECIPE')
        self.assertEqual(self.refused(", profile='v', angle=60, depth=.5"), 'INVALID_RECIPE')
        self.assertEqual(self.refused(", profile='v', angle=5"), 'INVALID_RECIPE')

    def test_a_round_groove_keeps_the_key_of_older_parts(self):
        program = run_program(HELPERS + self.LINE.format(''))
        self.assertEqual({'profile', 'angle'} & set(program['nodes'][-1]['geometry']), set())

    def test_the_section_is_as_wide_as_asked_at_the_surface(self):
        low, left, right = shape_recipes.vee_section((0, 10, 0), (1, 0, 0), (0, 1, 0), .8, .4)
        self.assertEqual(low, (0, 9.6, 0))
        share = (10 - low[1]) / (left[1] - low[1])
        self.assertAlmostEqual(abs(left[2] - right[2]) * share, .8)
        self.assertGreater(left[1], 10)


class SettledTests(unittest.TestCase):
    NATIVE = {'components': {'Part': {'bodies': ['Part']}, 'Union': {'bodies': [], 'consumed_by': 'Part'},
                             'Other': {'bodies': ['Other']}}}

    def codes(self, *warnings, **checks):
        kept, settled = after_build.settle([dict(zip(('code', 'component'), item)) for item in warnings], self.NATIVE,
                                           **checks)
        return [item['code'] for item in kept], settled

    def test_a_built_part_disproves_a_predicted_refusal(self):
        kept, settled = self.codes(('CUT_SPLITS_BODY', 'Part'), ('CUT_REMOVES_NOTHING', 'Part'),
                                   ('CUT_REMOVES_ALL', 'Part'))
        self.assertEqual((kept, settled), (['CUT_REMOVES_NOTHING'], {'CUT_SPLITS_BODY': 1, 'CUT_REMOVES_ALL': 1}))
        # 28.12.2026: SolidWorks made the fillet or the chamfer, so the size had its room.
        rounds = ('FILLET_EXCEEDS_GEOMETRY', 'FILLET_ROOM_TIGHT', 'CHAMFER_EDGE_TOO_FLAT')
        self.assertEqual(self.codes(*((code, 'Part') for code in rounds)), ([], dict.fromkeys(rounds, 1)))

    def test_a_sound_body_settles_a_coplanar_contact_of_what_went_into_it(self):
        sound = {'checked': None, 'faulty': []}
        self.assertEqual(self.codes(('COPLANAR_UNION_CONTACT', 'Union'), kernel=sound)[0], [])
        self.assertEqual(self.codes(('COPLANAR_UNION_CONTACT', 'Union'))[0], ['COPLANAR_UNION_CONTACT'])

    def test_a_faulty_or_unchecked_body_keeps_it(self):
        for checks in ({'checked': None, 'faulty': ['Part']}, {'checked': ['Other'], 'faulty': []}):
            self.assertEqual(self.codes(('COPLANAR_UNION_CONTACT', 'Union'), kernel=checks)[0],
                             ['COPLANAR_UNION_CONTACT'], checks)

    def test_a_closed_mesh_settles_the_contacts_along_an_edge(self):
        closed = {'checked': ['Part', 'Other'], 'faulty': []}
        self.assertEqual(self.codes(('NON_MANIFOLD_EDGE_PREDICTED', 'Part'), ('CUTTERS_NEARLY_TOUCH', 'Union'),
                                    meshes=closed)[0], [])

    def test_five_deviations_of_one_body_are_one_line(self):
        rows = [{'code': 'NATIVE_EXTENT_DISAGREES', 'body': 'Tube', 'axis': axis, 'side': side, 'delta_mm': delta}
                for axis, side, delta in (('X', 'min', .06), ('X', 'max', -.14), ('Y', 'min', .07), ('Y', 'max', .051),
                                          ('Z', 'max', .09))]
        other = {'code': 'NATIVE_EXTENT_DISAGREES', 'body': 'Block', 'axis': 'X', 'side': 'min', 'delta_mm': .03}
        found = after_build.one_per_body([rows[0], {'code': 'ELSE'}, *rows[1:], other])
        self.assertEqual([item.get('body') for item in found], ['Tube', None, 'Block'])
        self.assertEqual((found[0]['axis'], found[0]['side'], found[0]['delta_mm']), ('X', 'max', -.14))
        self.assertEqual(set(found[0]['other_sides']), {'X min', 'Y min', 'Y max', 'Z max'})

    def test_tubes_have_a_wider_limit(self):
        from solidworks_mcp.automation.shape_service import extent_warnings
        native = {'ownership': {'Pipe': {'features': ['Sweep1'], 'support': []}}}
        program = {'nodes': [{'id': 'Pipe', 'kind': 'tube', 'geometry': {}}]}

        def state(delta):
            return {'bodies': [], 'extent_disagreements': [
                {'body': 'Pipe', 'axis': 'Y', 'side': 'max', 'native': 1., 'value': 1. + delta, 'delta_mm': delta,
                 'feature': 'Sweep1', 'point': [0, 1, 0], 'native_point': [0, 1, 0], 'face_index': 0}]}
        self.assertEqual(extent_warnings(state(.03), native, program), [])
        self.assertEqual([item['code'] for item in extent_warnings(state(.14), native, program)],
                         ['NATIVE_EXTENT_DISAGREES'])
        self.assertEqual(len(extent_warnings(state(.03), native, {'nodes': [
            {'id': 'Pipe', 'kind': 'prism', 'geometry': {}}]})), 1)

    def test_an_estimated_draft_accuses_nobody(self):
        from solidworks_mcp.automation.shape_service import extent_warnings
        state = {'bodies': [{'name': name, 'bbox': {'min': [-10, 0, -20], 'max': [10, 12, 20]}} for name in 'AB']}
        native = {'components': {name: {'bodies': [name]} for name in 'AB'}}
        found = {name: {'kind': 'prism', 'consumed_by': None, 'estimated': True, 'solid': None,
                        'pieces': [np.array([[-10, 0, -20], [10, 12 + reach, 20]])]}
                 for name, reach in (('A', 35), ('B', 3))}
        program = {'nodes': [{'id': name, 'kind': 'prism', 'geometry': {}} for name in 'AB']}
        warning, = extent_warnings(state, native, program, found)
        self.assertEqual((warning['code'], warning['components'], warning['delta_mm']),
                         ('DRAFT_ESTIMATED', ['A', 'B'], 35))

    def test_an_end_proven_by_its_volume_only_is_told_once(self):
        def part(made, off=.02):
            return {'components': {
                'Cut': {'extrude': {'attempts': [{'end_check': 'draft_volume', 'end_mm': 3.1, 'expected_end_mm': 3.5,
                                                  'volume_delta_mm3': made, 'draft_volume_delta_mm3': -100.}]}},
                'Skin': {'draft_deviation': {'max_mm': off, 'at_mm': [1, 2, 3]}}}}
        self.assertEqual(after_build.measured(part(-100.1)), [])
        found, = after_build.measured(part(-100.8))
        self.assertEqual((found['code'], found['difference_percent']), ('EXTRUDE_END_BY_VOLUME', .8))
        self.assertEqual(after_build.measured(part(-100.8), part(-100.8)), [])
        found, = after_build.measured(part(-100, off=.6))
        self.assertEqual((found['code'], found['deviation_mm'], found['at_mm']), ('SURFACE_OFF_DRAFT', .6, [1, 2, 3]))


class NativeRefusalTests(unittest.TestCase):
    def test_the_farthest_point_of_a_loop(self):
        edges = [[(0, 0, 0), (10, 0, 0)], [(10, 0, 0), (10, 0, 10)], [(10, 0, 10), (0, .3, 10)], [(0, .3, 10), (0, 0, 0)]]
        with patch('solidworks_mcp.automation.shape_sheets.edge_points', lambda edge: edge):
            found = native_refusals.loop_plane(edges)
            flat = native_refusals.loop_plane([[(x, 0, z) for x, _, z in edge] for edge in edges])
        self.assertAlmostEqual(found['deviation_mm'], .1, delta=.05)
        self.assertEqual(flat['deviation_mm'], 0)
        self.assertEqual(native_refusals.loop_plane([]), {})

    def test_the_widest_gap_of_a_path(self):
        pieces = {'P1': [(0, 0, 0), (10, 0, 0)], 'P2': [(20, 0, 0), (10.001, 0, 0)], 'P3': [(20, .4, 0), (30, 0, 0)]}
        with patch('solidworks_mcp.automation.sweep_checked.path_geometry', lambda name: {'points': pieces[name]}), \
                patch('solidworks_mcp.automation.com_utils.com_get', lambda name, _: name):
            found = native_refusals.joint_gaps(list(pieces))
        self.assertEqual((found['between'], found['gap_mm'], found['at_mm']), (['P2', 'P3'], .4, [20, 0, 0]))


class SheetCutTests(unittest.TestCase):
    """The body a surface leaves: by the side of the sheet every piece lies on (a hull part was 32 % too large)."""
    FLAT = ("a = model.curve('C1', [(-30, 0, -30), (0, 0, -30), (30, 0, -30)])\n"
            "b = model.curve('C2', [(-30, 0, 30), (0, 0, 30), (30, 0, 30)])\n"
            "s = model.boundary_surface('S', [a, b])\n")

    def arch(self, keep):
        # Legs down to y = -30, a half circle of radius 10 above y = 0: the block reaches from y = -10 to 10.
        points = [(-10, -30), (-10, -15), (-10, 0)] + [(-10 * math.cos(math.radians(a)), 10 * math.sin(math.radians(a)))
                                                       for a in range(15, 180, 15)] + [(10, 0), (10, -15), (10, -30)]
        rows = [[(round(x, 6), round(y - 3, 6), z) for x, y in points] for z in (-30, 30)]
        return (f"a = model.curve('C1', {rows[0]})\nb = model.curve('C2', {rows[1]})\n"
                "s = model.boundary_surface('S', [a, b])\n"
                f"model.cut_with_surface('Left', box('B', 40, 20, 20), s, keep={keep})\n")

    def test_inside_and_outside_of_an_arch(self):
        # Inside: 20 x 7 mm of legs from y = -10 to -3 and half a circle of radius 10 above, cut at the top by nothing.
        inside = 20 * (20 * 7 + math.pi * 50)
        for keep, volume, count in (((0, -5, 0), inside, 1), ((18, 9, 0), 16000 - inside, 1)):
            _, found = drafted(self.arch(keep))
            solid = found['Left']['solid']
            self.assertAlmostEqual(solid.volume(), volume, delta=.004 * volume, msg=keep)
            self.assertEqual(len(build_refusals.pieces(solid)), count, keep)
            self.assertFalse(found['Left']['estimated'])

    def test_cavities_stay_cavities(self):
        code = self.FLAT + ("h = model.combine('H', [box('B', 40, 20, 20), box('I', 4, 4, 4, 5, 5, 0), "
                            "box('J', 4, 4, 4, 5, -5, 0)], operation='difference')\n"
                            "model.cut_with_surface('Half', h, s, keep=(0, 5, 0))\n")
        _, found = drafted(code)
        self.assertAlmostEqual(found['Half']['solid'].volume(), 8000 - 64, delta=.1)

    def test_a_sheet_that_ends_inside_the_body_is_an_estimate(self):
        code = (self.FLAT.replace('30, 0, ', '10, 0, ') + "h = model.cut_with_surface('Half', box('B', 40, 20, 20), s, "
                "keep=(0, 5, 0))\nmodel.combine('U', [h, box('Lug', 5, 30, 5)])\n")
        _, found = drafted(code)
        self.assertTrue(found['Half']['estimated'])
        # What is made of an estimate is one.
        self.assertTrue(found['U']['estimated'])

    def test_the_faces_of_the_sheet_belong_to_the_cut(self):
        code = self.FLAT + ("h = model.cut_with_surface('Half', box('B', 40, 20, 20), s, keep=(0, 5, 0))\n"
                            "u = model.combine('U', [h, box('Low', 10, 10, 10, 0, -2, 0)])\n"
                            "model.fillet('F', u, 1, edges={'between': ['Half', 'Low']})\n")
        self.assertEqual(said(code, 'EDGES_NOT_FOUND'), [])


class AssemblyDraftTests(unittest.TestCase):
    def test_an_overlap_with_an_estimated_draft_says_so(self):
        from solidworks_mcp.automation import assembly_program as programs
        from solidworks_mcp.shape_draft import DraftResult
        _, block = drafted("box('B', 10, 10, 10)\n")
        solid = block['B']['solid']
        rough = DraftResult({'B': {**block['B'], 'estimated': True}}, {})
        with patch.object(programs, '_DRAFTS', WeighedCache('test')), \
                patch.dict('os.environ', {'SOLIDWORKS_MCP_PART_DRAFTS_MB': '0'}), \
                patch('solidworks_mcp.shape_draft.draft_components', lambda program, **options: rough):
            self.assertTrue(programs._drafted(HELPERS + "box('B', 10, 10, 10)\n", {})['estimated'])
        unturned = [1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0]

        def overlap(estimated):
            parts = {name: {'box': [-5., -5., -5., 5., 5., 5.], 'entities': {}, 'solid': solid, 'solids': 1,
                            'estimated': estimated and name == 'a'} for name in 'ab'}
            program = {'components': [{'name': name, 'path': name, 'at': [0, 0, 0], 'rotate': [0, 0, 0],
                                       'fixed': True, 'matrix': unturned} for name in 'ab'],
                       'checks': [{'kind': 'no_interference', 'ignore': []}]}
            with patch.object(programs, 'draft_of', lambda _, component: parts[component['name']]):
                return programs.draft(program)['checks'][0]
        self.assertEqual(overlap(True)['draft_overlaps'], [{'a': 'a', 'b': 'b', 'volume_mm3': 1000.0,
                                                           'estimated': True}])
        self.assertIn('too large', overlap(True)['method'])
        self.assertNotIn('estimated', overlap(False)['draft_overlaps'][0])


if __name__ == '__main__':
    unittest.main()
