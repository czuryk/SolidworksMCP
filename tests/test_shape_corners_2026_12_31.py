"""A cut that ends in a corner a fillet or chamfer has taken away leaves no skin there (solidworks_mcp/shape_corners.py).

The check of 31.12.2026: of nine NEAR_COINCIDENT_CUT in the programs of a real project eight were
false; the draft leaves fillets and chamfers out, so it saw 0.07 mm of material in corners the part does not have."""

import math
import unittest

import numpy as np

from solidworks_mcp.automation.shape_service import skin_warnings
from solidworks_mcp.shape_corners import _taken
from solidworks_mcp.shape_draft import _node_cache, draft_components
from solidworks_mcp.shape_program import run_program

BOX = "b = model.rounded_prism('B', 40, 20, 40, 0)\n"
# From y = 8 up and 0.1 mm short of the wall x = 20.
SLOT = ("s = model.rounded_prism('S', 1, 30, 60, 0, center=(19.4, 23, 0))\n"
        "model.combine('C', [{}, s], operation='difference')\n")


def skins(code):
    program = run_program(code)
    drafted = draft_components(program)
    assert not drafted.meta['failed'], drafted.meta['failed']
    return [(item['component'], item['gap_mm']) for item in skin_warnings(program, drafted)]


class CornerTests(unittest.TestCase):
    FOUND = [('S', .1)]

    def slot(self, rounded, on='f'):
        return skins(BOX + rounded + SLOT.format(on))

    def test_a_corner_the_fillet_took_leaves_no_skin(self):
        self.assertEqual(self.slot('', on='b'), self.FOUND)
        self.assertEqual(self.slot("f = model.fillet('F', b, 3, edges='all')\n"), [])
        self.assertEqual(self.slot("f = model.chamfer('F', b, 3, edges='all')\n"), [])

    def test_a_small_round_leaves_the_skin_below_it(self):
        self.assertEqual(self.slot("f = model.fillet('F', b, 1, edges='all')\n"), self.FOUND)
        self.assertEqual(self.slot("f = model.chamfer('F', b, 1, edges='all')\n"), self.FOUND)

    def test_only_the_edges_the_fillet_takes_count(self):
        loop = "f = model.fillet('F', b, 3, edges={{'planar_loop': {{'axis': 'Y', 'side': '{}'}}}})\n"
        self.assertEqual(self.slot(loop.format('max')), [])
        self.assertEqual(self.slot(loop.format('min')), self.FOUND)

    def test_two_sizes_count_with_the_smaller_one(self):
        top = "edges={'planar_loop': {'axis': 'Y', 'side': 'max'}}"
        self.assertEqual(self.slot(f"f = model.chamfer('F', b, (3, 4), {top})\n"), [])
        self.assertEqual(self.slot(f"f = model.chamfer('F', b, (1, 9), {top})\n"), self.FOUND)

    def test_the_loops_of_a_flat_face_are_told_apart(self):
        # A hole of radius 6 in the top; the cutter ends 0.1 mm short of its wall. Round the hole or only the outside.
        hole = ("h = model.rounded_prism('H', 40, 40, 10, 0, axis='Y')\n"
                "h = model.combine('Holed', [h, model.tube('Bore', [(0, -9, 0), (0, 9, 0)], 6)], operation='difference')\n"
                "f = model.fillet('F', h, 3, edges={{'planar_loop': {{'axis': 'Y', 'side': 'max', 'loops': '{}'}}}})\n"
                "r = model.revolve('Ring', [(3, 6.1), (3, 8), (9, 8), (9, 6.1)], axis='Y', closed=True)\n"
                "model.combine('C', [f, r], operation='difference')\n")
        found = {loops: skins(hole.format(loops)) for loops in ('outer', 'inner', 'all')}
        self.assertEqual([name for name, _ in found['outer']], ['Ring'])
        self.assertAlmostEqual(found['outer'][0][1], .1, delta=.02)
        self.assertEqual((found['inner'], found['all']), ([], []))

    def test_an_edge_between_two_components(self):
        code = ("lid = model.rounded_prism('Lid', 40, 10, 40, 0, center=(0, 10, 0))\n"
                "foot = model.rounded_prism('Foot', 30, 11, 30, 0, center=(0, .5, 0))\n"
                "u = model.combine('U', [lid, foot])\n"
                "e = model.fillet('E', u, 3, edges={'between': ['Lid', 'Foot']})\n"
                "f = model.fillet('F', e, 3, edges={'planar_loop': {'axis': 'Y', 'side': 'max'}})\n"
                "s = model.rounded_prism('S', 1, 30, 60, 0, center=(19.4, 28, 0))\n"
                "model.combine('C', [{}, s], operation='difference')\n")
        self.assertEqual(skins(code.replace('{}', 'f')), [])
        # The fillet between lid and foot is an inner corner: it takes nothing away.
        self.assertEqual(skins(code.replace('{}', 'e').replace("f = model.fillet('F', e, 3, edges={'planar_loop': {'axis': "
                                                               "'Y', 'side': 'max'}})\n", '')), self.FOUND)

    def test_a_corner_another_body_fills_is_there(self):
        rounded = "f = model.fillet('F', b, 3, edges='all')\n"
        filled = rounded + ("l = model.rounded_prism('L', 4, 4, 40, 0, center=(18, 8, 0))\nu = model.combine('U', [f, l])\n")
        self.assertEqual(self.slot(filled, on='u'), self.FOUND)
        apart = rounded + ("l = model.rounded_prism('L', 4, 4, 10, 0, center=(-18, 8, 0))\nu = model.combine('U', [f, l])\n")
        self.assertEqual(self.slot(apart, on='u'), [])
        shared = rounded + ("l = model.rounded_prism('L', 50, 50, 30, 0)\n"
                            "u = model.combine('U', [f, l], operation='intersection')\n")
        self.assertEqual(self.slot(shared, on='u'), [])

    def test_what_was_moved_stays_in_doubt(self):
        moved = ("f = model.fillet('F', b, 3, edges='all')\n"
                 "m = model.place('M', [f], frame=model.frame(origin=(0, 0, 0), rotation=(0, 0, 0)))\n")
        self.assertEqual(self.slot(moved, on='m'), self.FOUND)

    def test_a_cut_extrude_asks_the_bodies_of_its_scope(self):
        cut = ("p = model.plane('P', origin=(0, 10, 0), normal=(0, 1, 0), x_dir=(1, 0, 0))\n"
               "q = [(18.9, -25), (19.9, -25), (19.9, 25), (18.9, 25)]\n"
               "o = model.outline('O', p, [('line', q[i], q[(i + 1) % 4]) for i in range(4)])\n"
               "model.extrude('Cut', o, operation='cut', direction=(0, -1, 0), depth=2, scope=[{}])\n")
        plain = skins(BOX + cut.format('b'))
        self.assertEqual([name for name, _ in plain], ['Cut'])
        self.assertAlmostEqual(plain[0][1], .1, delta=.005)
        self.assertEqual(skins(BOX + "f = model.fillet('F', b, 3, edges='all')\n" + cut.format('f')), [])

    def test_a_component_from_the_cache_answers_the_same(self):
        _node_cache.clear()
        first = self.slot("f = model.fillet('F', b, 3, edges='all')\n")
        # The box and the fillet come from the cache now, only the slot is new.
        again = skins(BOX + "f = model.fillet('F', b, 3, edges='all')\n" + SLOT.format('f').replace('30, 60', '30, 61'))
        self.assertEqual((first, again), ([], []))


class RoundRimTests(unittest.TestCase):
    """The hub the check was found on: a disc rounded to a full round, a groove that ends 0.09 mm short of its rim."""

    def hub(self, radius):
        rounded = f"d = model.fillet('Core', d, {radius}, edges='all')\n" if radius else ''
        return ("d = model.tube('Disc', [(-4.4, 0, 0), (4.4, 0, 0)], 10.747)\n" + rounded +
                "p = model.plane('P', origin=(0, 0, 0), normal=(0, 0, 1), x_dir=(1, 0, 0))\n"
                "q = [(2.9, 9.3), (2.9, 10.658), (5.3, 10.658), (5.3, 9.3)]\n"
                "o = model.outline('O', p, [('line', q[i], q[(i + 1) % 4]) for i in range(4)])\n"
                "model.extrude('Groove', o, operation='cut', until='mid_plane', depth=1, scope=[d])\n")

    def test_the_groove_of_a_rounded_hub(self):
        self.assertEqual([name for name, _ in skins(self.hub(None))], ['Groove'])
        self.assertEqual(skins(self.hub(4.4)), [])
        self.assertEqual([name for name, _ in skins(self.hub(.5))], ['Groove'])


class TakenTests(unittest.TestCase):
    """The corner itself, on one edge along Z at the origin; the body lies at x < 0, y < 0."""

    EDGE = (np.array([[0., 0, -10]]), np.array([[0., 0, 10]]), np.array([[1., 0, 0]]), np.array([[0., 1, 0]]))

    def taken(self, kind, size, x, y, z=0.):
        return _taken(np.array([x, y, z], float), kind, size, *self.EDGE)

    def test_the_arc(self):
        middle = 2 * (1 - math.sqrt(.5))            # the arc of radius 2 crosses the diagonal this far from both faces
        self.assertTrue(self.taken('fillet', 2, -middle + .01, -middle + .01))
        self.assertFalse(self.taken('fillet', 2, -middle - .01, -middle - .01))
        self.assertTrue(self.taken('fillet', 2, -.001, -1.9))
        self.assertFalse(self.taken('fillet', 2, -.001, -2.1))
        self.assertFalse(self.taken('fillet', 2, -5, -5))

    def test_the_flat(self):
        self.assertTrue(self.taken('chamfer', 2, -.99, -.99))
        self.assertFalse(self.taken('chamfer', 2, -1.01, -1.01))
        self.assertFalse(self.taken('chamfer', 2, -.001, -2.1))

    def test_beyond_the_edge_or_the_faces(self):
        self.assertFalse(self.taken('fillet', 2, -.1, -.1, 11))
        self.assertFalse(self.taken('fillet', 2, .5, -.1))
        self.assertFalse(self.taken('chamfer', 2, .5, -.1))

    def test_an_edge_of_45_degrees(self):
        # Faces x = 0 and x + y = 0: the wedge x < 0, x + y < 0; normals 45 degrees apart.
        edge = (*self.EDGE[:3], np.array([[math.sqrt(.5), math.sqrt(.5), 0]]))
        reach = 2 * math.tan(math.radians(22.5))    # the arc of radius 2 leaves the face x = 0 this far down
        for depth, wanted in ((reach - .02, True), (reach + .02, False)):
            self.assertEqual(_taken(np.array([-1e-6, -depth, 0]), 'fillet', 2, *edge), wanted, depth)


if __name__ == '__main__':
    unittest.main()
