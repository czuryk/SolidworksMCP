"""Overhangs and undercuts in printability (finishing pass, 6.46.0rc23)."""
import math
import unittest

import numpy as np

from solidworks_mcp import mesh_checks
from solidworks_mcp.shape_program import ProgramError


def box(x0, y0, z0, x1, y1, z1):
    """Outward-wound triangles of an axis-aligned box (mm)."""
    p = [[x0, y0, z0], [x1, y0, z0], [x1, y1, z0], [x0, y1, z0],
         [x0, y0, z1], [x1, y0, z1], [x1, y1, z1], [x0, y1, z1]]
    quads = [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (2, 3, 7, 6), (1, 2, 6, 5), (0, 4, 7, 3)]
    triangles = []
    for a, b, c, d in quads:
        triangles += [[p[a], p[b], p[c]], [p[a], p[c], p[d]]]
    return np.array(triangles, float)


def tee():
    """A T standing on its stem: stem 10 x 20 x 10 (y 0..20), a 30 x 5 x 10 bar on top (y 20..25) reaching 10 mm out on
    both sides. The bar's underside outside the stem overhangs: 2 x 10 x 10 = 200 mm2 at y 20."""
    stem = box(-5, 0, -5, 5, 20, 5)
    bar = box(-15, 20, -5, 15, 25, 5)
    # The faces where stem and bar meet are inside the union: drop the stem top and split the bar bottom.
    stem = np.array([t for t in stem if not np.allclose(t[:, 1], 20)])
    bar = np.array([t for t in bar if not np.allclose(t[:, 1], 20)])
    under = []
    for x0, x1 in ((-15, -5), (5, 15)):
        a, b, c, d = [x0, 20, -5], [x1, 20, -5], [x1, 20, 5], [x0, 20, 5]
        under += [[a, b, c], [a, c, d]]
    return np.concatenate([stem, bar, np.array(under, float)])


class OverhangTests(unittest.TestCase):
    def test_a_box_on_the_plate_needs_no_support(self):
        result = mesh_checks.overhangs(box(0, 0, 0, 10, 10, 10), up='Y')
        self.assertEqual((result['needs_support'], result['overhang_area_mm2']), (False, 0.))
        self.assertNotIn('spots', result)

    def test_the_arms_of_a_tee_are_two_spots_on_the_plate(self):
        result = mesh_checks.overhangs(tee(), up='Y')
        self.assertTrue(result['needs_support'])
        self.assertAlmostEqual(result['overhang_area_mm2'], 200.)
        self.assertEqual(len(result['spots']), 2)
        for spot in result['spots']:
            self.assertEqual((spot['area_mm2'], spot['height_mm'], spot['from_vertical_deg'], spot['support_on']),
                             (100., [20., 20.], 90., 'plate'))
            self.assertEqual(spot['support_height_mm'], 20.)
        self.assertNotIn('undercut_area_mm2', result)

    def test_printed_on_its_side_the_tee_has_no_overhang_down_to_the_plate(self):
        # Up along Z: the tee lies on its z = -5 faces; nothing faces down above the plate.
        result = mesh_checks.overhangs(tee(), up='Z')
        self.assertFalse(result['needs_support'])

    def test_a_roof_over_a_floor_is_an_undercut(self):
        # A C shape open to +X: floor y 0..2, wall x 0..2, roof y 8..10: the roof underside x 2..10 has part below.
        floor = box(0, 0, 0, 10, 2, 10)
        wall = box(0, 2, 0, 2, 8, 10)
        roof = box(0, 8, 0, 10, 10, 10)
        result = mesh_checks.overhangs(np.concatenate([floor, wall, roof]), up='Y')
        trapped = [spot for spot in result['spots'] if spot['support_on'] == 'part']
        self.assertTrue(trapped)
        self.assertAlmostEqual(trapped[0]['support_height_mm'], 6., places=3)
        self.assertGreater(result['undercut_area_mm2'], 0)

    def test_a_slope_steeper_than_the_limit_is_free(self):
        # A wedge whose sloped underside leans 30 degrees from the vertical: printable at 45, not at 20.
        lean = math.tan(math.radians(30)) * 10
        a, b, c, d = [0, 2, 0], [0, 2, 10], [lean, 12, 10], [lean, 12, 0]
        slope = np.array([[a, d, c], [a, c, b]], float)      # outward normal faces down and to +X
        self.assertFalse(mesh_checks.overhangs(slope, up='Y', ground=0.)['needs_support'])
        self.assertTrue(mesh_checks.overhangs(slope, up='Y', ground=0., overhang_deg=20)['needs_support'])

    def test_arguments(self):
        with self.assertRaises(ProgramError):
            mesh_checks.overhangs(box(0, 0, 0, 1, 1, 1), up='W')
        with self.assertRaises(ProgramError):
            mesh_checks.overhangs(box(0, 0, 0, 1, 1, 1), overhang_deg=90)

    def test_printability_reports_the_overhangs_of_every_body(self):
        facts = mesh_checks.printability({'Tee': tee(), 'Block': box(30, 0, 0, 40, 10, 10)}, min_wall_mm=1.)
        self.assertEqual(facts['overhang_deg'], 45.)
        by_body = {item['body']: item for item in facts['overhangs']}
        self.assertTrue(by_body['Tee']['needs_support'])
        self.assertFalse(by_body['Block']['needs_support'])


class CompactTests(unittest.TestCase):
    def test_the_summary_lists_bodies_that_need_support(self):
        from solidworks_mcp.shape_responses import compact_printability
        facts = mesh_checks.printability({'Tee': tee(), 'Block': box(30, 0, 0, 40, 10, 10)}, min_wall_mm=1.)
        compact = compact_printability(facts)
        self.assertEqual([item['body'] for item in compact['overhangs']], ['Tee'])
        self.assertEqual(compact['no_overhang_bodies'], ['Block'])
        self.assertEqual(compact['overhang_deg'], 45.)


if __name__ == '__main__':
    unittest.main()
