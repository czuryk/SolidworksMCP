"""Large reference meshes in probe_reference: the outline of a projection, the plane of a zone, the symmetry planes.

Found on the 510 962 facets of a hose: outline took over a minute and drew holes of no area, a plane fit needed 4 GB,
symmetry 53 s.
"""
import tracemalloc
import unittest

import numpy as np

from solidworks_mcp import reference_probe
from solidworks_mcp.projected_outline import covered, loops


def box(low, high):
    """The twelve facets of a box, normals outside."""
    (x0, y0, z0), (x1, y1, z1) = low, high
    corner = np.array([[x, y, z] for x in (x0, x1) for y in (y0, y1) for z in (z0, z1)], float)
    faces = [(0, 1, 3), (0, 3, 2), (4, 6, 7), (4, 7, 5), (0, 4, 5), (0, 5, 1), (2, 3, 7), (2, 7, 6), (0, 2, 6), (0, 6, 4),
             (1, 5, 7), (1, 7, 3)]
    return corner[np.array(faces)]


def tube(outer, inner, length, count=90):
    """A tube along Z, closed: two walls and two ring faces."""
    turn = np.linspace(0., 2. * np.pi, count, endpoint=False)
    ring = np.column_stack([np.cos(turn), np.sin(turn)])
    out0, out1 = (np.column_stack([outer * ring, np.full(count, z)]) for z in (0., length))
    in0, in1 = (np.column_stack([inner * ring, np.full(count, z)]) for z in (0., length))
    after = np.roll(np.arange(count), -1)
    pairs = [(out0, out1), (in1, in0), (out1, in1), (in0, out0)]
    return np.concatenate([np.concatenate([np.stack([a, a[after], b[after]], axis=1), np.stack([a, b[after], b], axis=1)])
                           for a, b in pairs])


class Outlines(unittest.TestCase):
    def union(self, flat):
        import shapely
        first, second = flat[:, 1] - flat[:, 0], flat[:, 2] - flat[:, 0]
        area = first[:, 0] * second[:, 1] - first[:, 1] * second[:, 0]
        return shapely.union_all(shapely.polygons(flat[np.abs(area) > 1e-9]))

    def test_any_triangles_cover_what_their_union_covers(self):
        """Triangles turned either way, crossing, with shared corners, repeated and without area."""
        import shapely
        random = np.random.default_rng(29)
        for case in range(60):
            points = random.uniform(-10., 10., (int(random.integers(4, 30)), 2)).round(int(random.integers(0, 4)))
            flat = points[random.integers(0, len(points), (int(random.integers(1, 50)), 3))]
            found, whole = shapely.union_all(covered(flat)), self.union(flat)
            self.assertLess(found.symmetric_difference(whole).area, 1e-3, case)

    def test_loops_go_round_a_point_once_for_every_triangle_over_it(self):
        flat = np.concatenate([box((0, 0, 0), (4, 3, 2)), box((3, 1, 5), (6, 4, 7))])[..., :2]
        turns = {}
        for place in ((1., 1.), (3.5, 2.), (5., 3.), (8., 8.)):
            total = 0.
            for ring in loops(flat):
                way = ring - place
                angle = np.arctan2(way[:, 1], way[:, 0])
                step = np.diff(np.append(angle, angle[0]))
                total += float(((step + np.pi) % (2 * np.pi) - np.pi).sum()) / (2 * np.pi)
            turns[place] = round(total)
        self.assertEqual(turns, {(1., 1.): 2, (3.5, 2.): 4, (5., 3.): 2, (8., 8.): 0})
        self.assertEqual(loops(np.zeros((0, 3, 2))), [])
        self.assertEqual(covered(np.zeros((5, 3, 2))), [])

    def test_ring_with_its_hole_and_an_open_mesh(self):
        mesh = tube(10., 6., 25.)
        answer = reference_probe.probe_outline(mesh, None, {'plane': 'Front'}, simplify_mm=0.)
        self.assertEqual([len(item['holes']) for item in answer['polygons']], [1])
        self.assertAlmostEqual(answer['polygons'][0]['area_mm2'], 90 / 2 * np.sin(2 * np.pi / 90) * (100 - 36), 2)
        side = reference_probe.probe_outline(mesh, None, {'plane': 'Right'}, simplify_mm=0.)['polygons']
        self.assertEqual([len(item['holes']) for item in side], [0])
        self.assertAlmostEqual(side[0]['area_mm2'], 20 * 25, 0)
        # Without its near ring face and some facets turned over: the far face still closes the outline.
        broken = np.delete(mesh, np.arange(4 * 90, 5 * 90), axis=0)
        broken[::7] = broken[::7, ::-1]
        again = reference_probe.probe_outline(broken, None, {'plane': 'Front'}, simplify_mm=0.)['polygons']
        self.assertAlmostEqual(again[0]['area_mm2'], answer['polygons'][0]['area_mm2'], 2)

    def test_no_holes_of_no_area_between_neighbours(self):
        """STL corners are single precision: turned into a frame, two facets used to leave a hair between them."""
        mesh = tube(10., 6., 25., 360).astype(np.float32).astype(float)
        frame = {'origin': [0, 0, 0], 'normal': [.3, .5, .81]}
        polygons = reference_probe.probe_outline(mesh, None, frame, simplify_mm=0.)['polygons']
        self.assertEqual(len(polygons), 1)
        self.assertEqual(polygons[0]['holes'], [])


class PlanesAndSymmetry(unittest.TestCase):
    def test_plane_fit_needs_no_matrix_of_all_points(self):
        random = np.random.default_rng(5)
        points = np.column_stack([random.uniform(-20, 20, (4000, 2)), np.zeros(4000)]) @ np.array(
            [[1., 0., 0.], [0., .8, .6], [0., -.6, .8]]) + [1., 2., 3.]
        normals = np.tile([0., -.6, .8], (len(points), 1))
        reference_probe.fit_primitive(points[:50], normals[:50], 'plane')           # its imports are not counted
        tracemalloc.start()
        try:
            facts, residual = reference_probe.fit_primitive(points, normals, 'plane')
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        self.assertLess(peak, 4e6)                      # 4000 x 4000 numbers are 128 MB
        self.assertLess(np.abs(residual).max(), 1e-9)
        self.assertTrue(np.allclose(facts['normal'], [0., -.6, .8], atol=1e-5))

    def test_symmetry_planes_of_a_plate_with_one_boss(self):
        mesh = np.concatenate([box((-30, 0, -20), (30, 4, 20)), box((8, 4, -5), (18, 12, 5))]) + [2., 0., -3.]
        answer = reference_probe.probe_symmetry(mesh, None, ['X', 'Y', 'Z'])
        self.assertEqual([item['median_mm'] for item in answer['candidates']][:2], [0., 0.])
        self.assertEqual(answer['candidates'][0]['axis'], 'Z')
        self.assertAlmostEqual(answer['candidates'][0]['offset_mm'], -3., 3)
        self.assertLess(answer['candidates'][0]['p95_mm'], 1e-3)
        self.assertEqual(answer['candidates'][0]['share_within_0_2mm'], 1.)
        self.assertLess(answer['candidates'][1]['share_within_0_2mm'], 1.)


if __name__ == '__main__':
    unittest.main()
