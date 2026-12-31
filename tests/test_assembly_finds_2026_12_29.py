"""What random assembly programs brought up: a part that leaves no material, a tool of no length, a hinge whose plane
the program does not have (6.46.0rc68, 29.12.2026)."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from solidworks_mcp.automation import assembly_program as programs
from solidworks_mcp.mesh_gap import Surface, least_gap
from solidworks_mcp.shape_program import ProgramError

GONE = ("a = model.prism('A', [(0, 0), (5, 0), (5, 5), (0, 5)], 5)\n"
        "b = model.prism('B', [(-5, -5), (15, -5), (15, 15), (-5, 15)], 20)\n"
        "model.combine('C', [a, b], operation='difference')\nmodel.port('hub', (0, 0, 0), (0, 0, 1))\n")
BOX = "model.prism('B', [(0, 0), (20, 0), (20, 12), (0, 12)], 8)\nmodel.port('hub', (10, 6, 4), (0, 0, 1))\n"
HEAD = ("asm = assembly('Top')\n"
        f"a = asm.part_from_program('a', code={GONE!r}, output_path='a.SLDPRT', at=(1, 2, 3))\n"
        f"b = asm.part_from_program('b', code={BOX!r}, output_path='b.SLDPRT', at=(30, 0, 0), fixed=True)\n"
        f"c = asm.part_from_program('c', code={BOX!r}, output_path='c.SLDPRT', at=(60, 0, 0))\n")


class AssemblyFindTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name

    def program(self, lines):
        return programs.resolve(programs.run_assembly_program(HEAD + lines, folder=self.folder), self.folder)

    def test_a_part_that_leaves_no_material_is_named_and_not_measured(self):
        """An empty solid ended every check with "zero-size array to reduction operation minimum"."""
        turn = "j = asm.joint('j', {0}, axis={0}.port('hub'))\n"
        for lines, measured in (('asm.check.clearance(a, b, min=1)\n', False),
                                ("asm.check.access(a.port('hub'))\n", False),
                                ("asm.check.insertion(a, (1, 0, 0), 5)\n", False),
                                (turn.format('a') + 'asm.check.motion(j, angles=[0, 30])\n', False),
                                (turn.format('c') + 'asm.check.motion(j, angles=[0, 30])\n', True),
                                ('asm.check.seating()\n', True), ('asm.check.passage((0, -20, 0), (60, -20, 0), 2)\n', True)):
            with self.subTest(lines):
                answer = programs.draft(self.program(lines))
                self.assertEqual([(item['code'], item['component']) for item in answer['warnings']],
                                 [('COMPONENT_DRAFT_EMPTY', 'a')])
                check = answer['checks'][-1]
                self.assertEqual(check.get('passed') is not None, measured)
                if measured:
                    self.assertIn('a', check.get('not_measured') or check['not_measured_components'])
                else:
                    self.assertIn('measured by create', check['method'])

    def test_a_kept_draft_of_such_a_part_says_it_too(self):
        from solidworks_mcp.automation import part_drafts
        with patch.dict('os.environ', LOCALAPPDATA=self.folder), patch.object(part_drafts, 'WORTH_SEC', -1.):
            for again in (False, True):
                programs._DRAFTS.clear()
                with patch.object(programs, 'draft_facts', side_effect=AssertionError('drafted again')) if again else \
                        patch.object(part_drafts, 'code_key', part_drafts.code_key):
                    found = programs._drafted(GONE, {})
                self.assertEqual((found['empty'], found['solid'], found['box'], found['solids']), (True, None, None, 1))
        programs._DRAFTS.clear()

    def test_a_pocket_for_such_a_part(self):
        with self.assertRaises(ProgramError) as caught:
            self.program('asm.pocket(b, a, 2)\n')
        self.assertEqual(caught.exception.code, 'POCKET_TOOL_UNKNOWN')
        self.assertIn('leaves no material', str(caught.exception))

    def test_a_surface_without_triangles_is_near_nothing(self):
        empty, one = Surface(np.zeros((0, 3, 3))), Surface(np.array([[[0, 0, 0], [1, 0, 0], [0, 1, 0.]]]))
        for pair in ((empty, one), (one, empty), (empty, empty)):
            self.assertEqual(least_gap(*pair), (np.inf, None, None))

    def test_a_tool_has_a_length_and_a_width(self):
        for sizes in ('length=1e-6', 'diameter=1e-6', 'length=0', "tool={'diameter': 6, 'length': .01}"):
            with self.subTest(sizes), self.assertRaises(ProgramError) as caught:
                self.program(f"asm.check.access(b.port('hub'), {sizes})\n")
            self.assertEqual(caught.exception.code, 'INVALID_CHECK')
            self.assertIn('0.1 or more', str(caught.exception))

    def test_a_hinge_names_the_plane_its_part_does_not_have(self):
        hinge = "asm.mate.hinge_angle(b.plane({}), c.plane({}), 0, 0, 95, b.port('{}'))\n"
        for places, words in ((("'Face'", "'Right'", 'hub'), ["b.SLDPRT has no plane 'Face'", 'Front, Right, Top, hub_Plane']),
                              (("'Top'", "'Face'", 'pin'), ["c.SLDPRT has no plane 'Face'", "b.SLDPRT has no port 'pin'",
                                                             'it has hub'])):
            with self.subTest(places), self.assertRaises(ProgramError) as caught:
                self.program(hinge.format(*places))
            self.assertEqual(caught.exception.code, 'HINGE_GEOMETRY')
            for word in words:
                self.assertIn(word, str(caught.exception))
            self.assertNotIn('no program)', str(caught.exception))

    def test_a_hinge_on_a_part_without_a_program(self):
        Path(self.folder, 'bought.SLDPRT').write_bytes(b'')
        with self.assertRaises(ProgramError) as caught:
            self.program("d = asm.part('d', 'bought.SLDPRT')\n"
                         "asm.mate.hinge_angle(b.plane('Top'), d.plane('Lid'), 0, 0, 95, b.port('hub'))\n")
        self.assertIn("the plane 'Lid' of d is not known before the build (bought.SLDPRT has no program): use mate.angle",
                      str(caught.exception))


def fins(count, gap=6., pitch=6., width=24., height=6.):
    """A closed box with a labyrinth of fins in it, and a place at either end."""
    from manifold3d import Manifold

    def box(low, high):
        return Manifold.cube([b - a for a, b in zip(low, high)]).translate(low)
    long = (count + 1) * pitch
    body = box((-2, -2, -2), (long + 2, width + 2, height + 2)) - box((0, 0, 0), (long, width, height))
    for k in range(count):
        x = (k + 1) * pitch
        body += box((x - .5, 0 if k % 2 else gap, 0), (x + .5, width - gap if k % 2 else width, height))
    return body, (3., width / 2, 3.), (long - 3., width / 2, 3.)


class PassageTests(unittest.TestCase):
    def free_along(self, meshes, route):
        from solidworks_mcp.automation.passage import Clearance
        route = np.asarray(route)
        line = [a + (b - a) * np.linspace(0, 1, 100)[:, None] for a, b in zip(route, route[1:])]
        return float(Clearance(meshes)(np.concatenate(line))[0].min())

    def test_the_points_of_a_long_way_keep_clear_of_the_walls(self):
        """Every second point of more than 32 was left out: the way went through 20 fins, 346 mm instead of 392."""
        from solidworks_mcp.automation.passage import find_passage
        from solidworks_mcp.mesh_gap import solid_triangles
        body, start, end = fins(20)
        meshes = {'box': solid_triangles(body)}
        found = find_passage(meshes, start, end, 2., 12.)
        self.assertTrue(found['passed'])
        self.assertGreater(len(found['points']), 32)
        self.assertGreater(self.free_along(meshes, found['points']), .9)
        self.assertGreater(found['length_mm'], 380.)
        self.assertNotIn('points_left_out', found)
        with patch('solidworks_mcp.automation.passage.MAX_ROUTE_POINTS', 10):
            short = find_passage(meshes, start, end, 2., 12.)
        self.assertEqual((len(short['points']), short['points_left_out'], short['length_mm']),
                         (10, len(found['points']) - 10, found['length_mm']))
        self.assertEqual(short['points'][-1], list(end))

    def test_a_wire_too_thick_for_its_way_still_gets_the_widest_one(self):
        from solidworks_mcp.automation.passage import find_passage
        from solidworks_mcp.mesh_gap import solid_triangles
        body, start, end = fins(6, gap=3.)
        meshes = {'box': solid_triangles(body)}
        found = find_passage(meshes, start, end, 4., 12.)
        self.assertFalse(found['passed'])
        self.assertAlmostEqual(found['widest_mm'], 3., delta=.2)
        self.assertLess(len(found['points']), 40)
        self.assertGreater(self.free_along(meshes, found['points']), 1.3)

    def test_a_thick_wire_over_a_short_way(self):
        """A line of two cells has nothing between its ends to look at: that was a Python error."""
        lines = ('asm.check.passage((-25, -3, 16), (19, 28, 13), 45)\n', 'asm.check.passage((13, -26, 4), (6, -28, -7), 90)\n',
                 'asm.check.passage((0, -20, 0), (0, -20, 0), 2)\n')
        with tempfile.TemporaryDirectory() as folder:
            for line in lines:
                with self.subTest(line):
                    code = f"asm = assembly('Top')\nb = asm.part_from_program('b', code={BOX!r}, output_path='b.SLDPRT')\n"
                    found = programs.draft(programs.resolve(programs.run_assembly_program(code + line, folder=folder),
                                                            folder))['checks'][0]
                    self.assertIsNotNone(found['passed'])
                    self.assertGreaterEqual(len(found['points']), 2)

    def test_the_line_between_two_points(self):
        """A thin wall between far places is not missed: 400 places on a line of 900 mm lay 2.2 mm apart."""
        from manifold3d import Manifold
        from solidworks_mcp.automation.passage import Clearance, _stays_clear
        from solidworks_mcp.mesh_gap import solid_triangles
        wall = Manifold.cube([.05, 40, 40], True).translate((300.3, 0, 0))
        clearance = Clearance({'wall': solid_triangles(wall)})

        def free(points):
            return np.abs(clearance(points)[0])
        start, end = np.array([0., 0, 0]), np.array([900., 0, 0])
        self.assertFalse(_stays_clear(start, end, .2, free))
        beside = np.array([0., 21., 0])
        self.assertTrue(_stays_clear(start + beside, end + beside, .9, free))
        self.assertFalse(_stays_clear(start + beside, end + beside, 1.1, free))
        self.assertTrue(_stays_clear(start, start, .2, free))

    def test_a_hole_in_a_thin_plate_is_as_wide_as_it_is(self):
        """The points of the way left the hole along it: a wire of 2.4 mm went through a hole of 2 mm."""
        from manifold3d import Manifold
        from solidworks_mcp.automation.passage import find_passage
        from solidworks_mcp.mesh_gap import solid_triangles
        for thick in (.5, 1.):
            plate = Manifold.cube([40, 40, thick], True) - Manifold.cylinder(20, 1., 1., 64, True)
            for wire, passes in ((1.95, True), (2.4, False)):
                with self.subTest(thick=thick, wire=wire):
                    found = find_passage({'plate': solid_triangles(plate)}, (4., 3., -10.), (-3., 5., 10.), wire, 12.)
                    self.assertEqual(found['passed'], passes)
                    self.assertAlmostEqual(found['widest_mm'], 2., delta=.02)
                    self.assertLess(abs(found['narrowest']['at'][2]), thick / 2 + .1)
                    self.assertAlmostEqual(found['ends_not_measured_mm'], 1.5 * wire, places=2)

    def test_the_wider_of_two_holes_of_nearly_one_size(self):
        """The cells of .46 mm cannot tell the two apart: the way through the narrower one was the answer."""
        from manifold3d import Manifold
        from solidworks_mcp.automation.passage import find_passage
        from solidworks_mcp.mesh_gap import solid_triangles
        for first, second in ((2.1, 2.4), (2.4, 2.1)):
            plate = Manifold.cube([50, 30, 2], True)
            for x, size in ((-6., first), (6.13, second)):
                plate -= Manifold.cylinder(20, size / 2, size / 2, 64, True).translate((x, .21, 0.))
            found = find_passage({'plate': solid_triangles(plate)}, (0., 0., -10.), (0., 0., 10.), 2.3, 12.)
            self.assertTrue(found['passed'])
            self.assertAlmostEqual(found['widest_mm'], 2.4, delta=.03)
            self.assertAlmostEqual(found['narrowest']['at'][0], -6. if first > second else 6.13, delta=.3)

    def test_the_side_of_a_thin_wall_seen_from_afar(self):
        """1 % of the distance took the far face of a wall of .5 mm from 75 mm on: that place was inside of it."""
        from manifold3d import Manifold
        from solidworks_mcp.mesh_compare import Surface as Compared
        from solidworks_mcp.mesh_gap import solid_triangles
        wall = Compared(solid_triangles(Manifold.cube([.5, 40, 40], True)), 2.)
        places = np.array([[x, y, 3.] for x in (-90., -50., -5., -1., 1., 5., 50., 90.) for y in (0., 19.9, 20.5, 25.)])
        for exact in (True, False):
            self.assertTrue((wall.signed_distance(places, exact)[0] > 0).all())
        self.assertLess(wall.signed_distance(np.array([[.1, 3., 3.]]))[0][0], 0.)

    def test_an_open_mesh_has_no_side(self):
        """The mesh of a bought part may be open or turned inside out: a wire past it was called stuck."""
        from manifold3d import Manifold
        from solidworks_mcp.automation.passage import find_passage
        from solidworks_mcp.mesh_gap import solid_triangles
        turned = solid_triangles(Manifold.cube([20, 20, 4], True))[:, ::-1]
        found = find_passage({'bought': turned}, (0., 0., -10.), (0., 0., 10.), 2., 15.)
        self.assertTrue(found['passed'])
        self.assertGreater(found['length_mm'], 28.)


class BetweenPositionsTests(unittest.TestCase):
    """A path and an insertion measured their positions only: a lid of 1 mm passed through a rib of .5 mm."""

    @staticmethod
    def solid(size, at=(0., 0., 0.)):
        from manifold3d import Manifold
        return programs.DraftSolid(Manifold.cube(size, True).translate(at))

    def slide(self, items, clearance=0., distance=40.):
        from solidworks_mcp.automation.assembly_transforms import matrix16
        from solidworks_mcp.automation.pose_program import measure_path
        check = {'kind': 'insertion', 'components': ['lid'], 'direction': [0, 0, -1], 'distance_mm': distance,
                 'step': 2., 'min_clearance_mm': clearance, 'ignore': [], 'exclude': []}
        return measure_path(check, items, lambda name: matrix16())

    def test_a_thin_rib_between_two_positions(self):
        for lid, rib, at in ((1., .5, 10.), (.8, .4, 11.), (1., .5, 11.), (3., .5, 11.), (.4, .4, 21.)):
            with self.subTest(lid=lid, rib=rib, at=at):
                found = self.slide({'lid': self.solid((30, 30, lid)), 'rib': self.solid((60, 5, rib), (0, 0, at))})
                self.assertFalse(found['passed'])
                self.assertAlmostEqual(found['first_contact']['position'], at + (lid + rib) / 2., delta=.05)
                self.assertAlmostEqual(found['first_contact']['still_to_go_mm'], at + (lid + rib) / 2., delta=.05)
                self.assertEqual(found['positions'], 21)
                self.assertNotIn('unseen_mm', found)

    def test_a_way_that_is_free_and_one_that_is_only_too_near(self):
        items = {'lid': self.solid((30, 30, 1.)), 'left': self.solid((4, 40, .5), (-17.3, 0, 11.)),
                 'right': self.solid((4, 40, 60.), (17.2, 0, 20.))}
        self.assertTrue(self.slide(items)['passed'])
        found = self.slide(items, clearance=.25)
        self.assertEqual((found['passed'], found['first_contact']['pairs'][0]['b']), (False, 'right'))
        found = self.slide({name: item for name, item in items.items() if name != 'right'}, clearance=.4)
        self.assertFalse(found['passed'])                       # .3 mm beside the lid, for 1.5 mm of its way
        self.assertGreater(found['first_contact']['position'], 11.)

    def test_the_tip_of_a_long_arm_and_the_pin_it_turns_on(self):
        """The tip moves 10 mm in 2 degrees, the pin of .2 mm play nowhere: only the tip is measured in between."""
        from manifold3d import Manifold
        from solidworks_mcp.automation import pose_checks
        from solidworks_mcp.automation.motion_rules import motion_array
        arm = (Manifold.cube([300, 1., 10]).translate((0, -.5, -5)) + Manifold.cylinder(10, 6, 6, 48, True) -
               Manifold.cylinder(20, 3.2, 3.2, 48, True))
        items = {'arm': programs.DraftSolid(arm), 'pin': programs.DraftSolid(Manifold.cylinder(30, 3., 3., 48, True))}
        angle = np.radians(45.)
        items['wire'] = programs.DraftSolid(Manifold.cylinder(30, .25, .25, 16, True).translate(
            (290. * np.cos(angle), 290. * np.sin(angle), 0.)))
        measured = []
        real = programs._solid_pair

        def counted(a, b, *args, **options):
            measured.append(1)
            return real(a, b, *args, **options)

        def turned(items):
            return pose_checks.sweep_solids(items, range(0, 91, 2), lambda position: {
                'arm': motion_array('turn', [0, 0, 0], [0, 0, 1], position)}, lambda name: name == 'arm', touch_ok=True)
        with patch.object(programs, '_solid_pair', counted):
            found = turned(items)
        self.assertFalse(found['passed'])
        self.assertAlmostEqual(found['first_contact']['position'], 45. - np.degrees(.75 / 290.), delta=.02)
        self.assertLess(len(measured), 200)
        free = turned({name: item for name, item in items.items() if name != 'wire'})
        self.assertTrue(free['passed'])
        self.assertAlmostEqual(free['margin_mm'], .2, delta=.02)

    def test_what_took_too_long_is_said(self):
        from solidworks_mcp.automation import swept_gaps
        items = {'lid': self.solid((30, 30, 3.)), 'wall': self.solid((4, 40, 60.), (17.2, 0, 20.))}
        with patch.object(swept_gaps, 'MOST_PAIRS', 10):
            found = self.slide(items)
        self.assertTrue(found['passed'])
        self.assertEqual(found['unseen_mm'], 2.)
        self.assertNotIn('unseen_mm', self.slide(items))


if __name__ == '__main__':
    unittest.main()
