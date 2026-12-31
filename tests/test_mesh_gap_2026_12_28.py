"""The least distance of two meshes (solidworks_mcp/mesh_gap.py): exact for open meshes too, and quick. The acceptance of
6.46.0rc68 on a copy of a real project needed 255 s for nine positions beside three parts imported as
graphics; rays along every edge and the nearest points of up to 20000 vertices took it."""

import math
import os
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np  # noqa: E402

from solidworks_mcp import mesh_gap  # noqa: E402
from solidworks_mcp.automation import assembly_motion as motion, assembly_program as programs, mesh_pairs  # noqa: E402
from solidworks_mcp.mesh_gap import (Surface, least_gap, piece_points, solid_triangles, solids_gap, triangle_gaps,  # noqa: E402
                                     winding)


def cuboid(low, high, open_by=0):
    """The triangles of a box, without its last facets when it has to be open."""
    import trimesh
    triangles = np.asarray(trimesh.creation.box(bounds=[low, high]).triangles)
    return triangles[:len(triangles) - open_by]


def ball(radius, center, subdivisions=3):
    import trimesh
    return np.asarray(trimesh.creation.icosphere(subdivisions, radius).triangles) + np.asarray(center, float)


def turned(seed):
    """A 3 x 4 matrix of a turn and a shift."""
    rng = np.random.default_rng(seed)
    turn = np.linalg.qr(rng.normal(size=(3, 3)))[0]
    turn[:, 0] *= np.sign(np.linalg.det(turn))
    return np.column_stack([turn, rng.normal(size=3) * 30.])


class TrianglePairTests(unittest.TestCase):
    """The distance of two triangles in every way they can stand."""

    def gap(self, first, second):
        distance, p, q = triangle_gaps(np.array([first], float), np.array([second], float))
        if distance[0] > 0:
            self.assertAlmostEqual(float(np.linalg.norm(p[0] - q[0])), distance[0], places=9)
        return float(distance[0])

    FLAT = [(0, 0, 0), (10, 0, 0), (0, 10, 0)]

    def test_a_corner_over_a_face(self):
        self.assertAlmostEqual(self.gap(self.FLAT, [(2, 2, 3), (2, 3, 9), (3, 2, 9)]), 3.)

    def test_two_edges_that_pass_each_other(self):
        # No corner of one is nearest to the other: the distance of the vertices to the surfaces is 5 mm and more.
        first = [(-10, 0, 0), (10, 0, 0), (0, 0, -10)]
        second = [(0, -10, 2), (0, 10, 2), (0, 0, 12)]
        self.assertAlmostEqual(self.gap(first, second), 2.)

    def test_parallel_faces_and_edges(self):
        self.assertAlmostEqual(self.gap(self.FLAT, [(1, 1, 4), (11, 1, 4), (1, 11, 4)]), 4.)
        self.assertAlmostEqual(self.gap(self.FLAT, [(0, -5, 0), (10, -5, 0), (0, -15, 0)]), 5.)

    def test_triangles_that_cross_or_touch(self):
        self.assertEqual(self.gap(self.FLAT, [(2, 2, -5), (2, 2, 5), (9, 9, 5)]), 0.)
        self.assertEqual(self.gap(self.FLAT, [(2, 2, 0), (2, 3, 9), (3, 2, 9)]), 0.)

    def test_a_triangle_without_area(self):
        self.assertAlmostEqual(self.gap(self.FLAT, [(1, 1, 6), (1, 1, 6), (1, 1, 6)]), 6.)
        self.assertAlmostEqual(self.gap([(0, 0, 0), (5, 0, 0), (10, 0, 0)], [(4, 3, 0), (4, 8, 0), (4, 9, 0)]), 3.)


class LeastGapTests(unittest.TestCase):
    def test_the_tree_answers_what_all_pairs_do(self):
        rng = np.random.default_rng(11)
        for trial in range(12):
            count, other, size = rng.integers(5, 220), rng.integers(5, 220), (.3, 2., 8.)[trial % 3]
            first = rng.normal(size=(count, 1, 3)) * 10. + rng.normal(size=(count, 3, 3)) * size
            second = rng.normal(size=(other, 1, 3)) * 10. + rng.normal(size=(other, 3, 3)) * size + \
                np.array([(0., 25., 90.)[trial // 4], 4., 0.])
            i, j = (index.ravel() for index in np.meshgrid(np.arange(count), np.arange(other), indexing='ij'))
            every = float(triangle_gaps(first[i], second[j])[0].min())
            with self.subTest(trial=trial, distance=every):
                self.assertAlmostEqual(least_gap(Surface(first), Surface(second))[0], every, places=6)
                place = turned(trial)
                self.assertAlmostEqual(least_gap(Surface(first).moved(place), Surface(second).moved(place))[0], every,
                                       places=6)

    def test_two_balls(self):
        distance, p, q = least_gap(Surface(ball(10., (0, 0, 0))), Surface(ball(5., (40, 0, 0))))
        # Facets lie a little inside of the round surface.
        self.assertTrue(25. <= distance <= 25.2, distance)
        self.assertLess(np.linalg.norm(np.array(p) - (10, 0, 0)), 1.)
        self.assertLess(np.linalg.norm(np.array(q) - (35, 0, 0)), 1.)

    def test_a_bound_leaves_a_farther_pair_out(self):
        first, second = Surface(cuboid([0, 0, 0], [10, 10, 10])), Surface(cuboid([30, 0, 0], [40, 10, 10]))
        self.assertEqual(least_gap(first, second, within=15.), (math.inf, None, None))
        self.assertAlmostEqual(least_gap(first, second, within=25.)[0], 20.)

    def test_slanted_faces_far_apart_are_quick(self):
        # 82000 facets 60 mm apart, turned: their boxes overlap, the line of the nearest places parts them.
        place = turned(5)
        first = Surface(ball(30., (0, 0, 0), 5)).moved(place)
        second = Surface(np.concatenate([ball(30., (120, 0, 0), 5), ball(30., (120, 0, 65), 5),
                                         ball(30., (120, 65, 0), 5)])).moved(place)
        started = time.perf_counter()
        distance = least_gap(first, second)[0]
        self.assertAlmostEqual(distance, 60., delta=.05)
        self.assertLess(time.perf_counter() - started, 5.)


class Searched:
    """A manifold3d solid that writes down within how far it was searched."""

    def __init__(self, solid, searches):
        self.solid, self.searches = solid, searches

    def min_gap(self, other, within):
        self.searches.append(within)
        return self.solid.min_gap(other.solid, within)


class SolidsTests(unittest.TestCase):
    """The distance of two solids for the checks of a draft: the same number either way."""

    def test_both_ways_agree(self):
        from manifold3d import Manifold
        ball = Manifold.sphere(10., 64)
        for gap in (.05, 1., 4.):
            other = ball.translate((20. + gap, .3, .2))
            for coarse in (0, 10 ** 9):
                with self.subTest(gap=gap, coarse=coarse), patch.object(mesh_gap, 'COARSE', coarse):
                    self.assertAlmostEqual(solids_gap(ball, other, 5.), float(ball.min_gap(other, 5.)), places=4)
        for coarse in (0, 10 ** 9):
            with patch.object(mesh_gap, 'COARSE', coarse):
                self.assertEqual(solids_gap(ball, ball.translate((40., 0, 0)), 5.), 5.)         # no less than that
                self.assertEqual(solids_gap(ball, ball - ball, 5.), 5.)

    def test_fine_pieces_near_each_other_are_quick(self):
        from manifold3d import Manifold
        ball = Manifold.sphere(10., 256)
        started = time.perf_counter()
        self.assertAlmostEqual(solids_gap(ball, ball.translate((21., 0., 0.)), 5.), 1., delta=.01)
        self.assertLess(time.perf_counter() - started, .8)                                      # 1.2 s and more before


class EvenPlayTests(unittest.TestCase):
    """A pin in its hole, a nut on its thread: the two are near each other everywhere. The nut of a real model took
    49 s (28.12.2026)."""

    @classmethod
    def setUpClass(cls):
        from manifold3d import Manifold
        cls.pin = Manifold.cylinder(20., 10., 10., 90).refine(6)
        cls.sleeve = (Manifold.cylinder(20., 14., 14., 80) - Manifold.cylinder(30., 10.25, 10.25, 70, True)).refine(6)
        cls.surfaces = Surface(solid_triangles(cls.pin)), Surface(solid_triangles(cls.sleeve))
        cls.exact = float(cls.pin.min_gap(cls.sleeve, 1.))

    def search(self, **options):
        searches = []
        with patch.object(mesh_gap, 'MANY', 200):
            found = least_gap(*self.surfaces, solids=(Searched(self.pin, searches), Searched(self.sleeve, searches)),
                              **options)
        return found, searches

    def test_the_trees_alone(self):
        distance, p, q = least_gap(*self.surfaces)
        self.assertAlmostEqual(distance, self.exact, places=6)
        self.assertAlmostEqual(float(np.linalg.norm(np.subtract(p, q))), distance, places=6)

    def test_two_solids_are_searched_within_the_distance_found(self):
        (distance, p, q), searches = self.search()
        self.assertAlmostEqual(distance, self.exact, places=6)
        self.assertEqual(len(searches), 1)
        self.assertTrue(self.exact <= searches[0] < .4, searches)
        # The places belong to the distance.
        self.assertAlmostEqual(float(np.linalg.norm(np.subtract(p, q))), distance, delta=mesh_gap.PLACE_MM + 1e-6)

    def test_a_bound_holds_for_the_solids_too(self):
        self.assertEqual(self.search(within=self.exact - .01)[0], (math.inf, None, None))
        self.assertAlmostEqual(self.search(within=self.exact + .01)[0][0], self.exact, places=6)

    def test_a_pair_apart_needs_no_solid(self):
        found, searches = Surface(solid_triangles(self.sleeve.translate((60., 0., 0.)))), []
        self.assertGreater(least_gap(self.surfaces[0], found, solids=(Searched(self.pin, searches), None))[0], 30.)
        self.assertEqual(searches, [])

    def test_the_bounds_of_a_pair_of_triangles(self):
        rng = np.random.default_rng(7)
        first = rng.normal(size=(600, 1, 3)) * 6. + rng.normal(size=(600, 3, 3)) * 2.
        second = rng.normal(size=(600, 1, 3)) * 6. + rng.normal(size=(600, 3, 3)) * 2.
        first[:40, 2] = first[:40, 1] + (first[:40, 0] - first[:40, 1]) * .5 + 1e-9                  # slivers
        first[40:50, 1:] = first[40:50, :1]                                                          # points
        one, other = Surface(first), Surface(second)
        normal = one.planes[0]
        self.assertEqual(int((np.linalg.norm(normal, axis=1) == 0).sum()), 50)
        i, j = np.arange(600), rng.permutation(600)
        exact = triangle_gaps(one.triangles[i], other.triangles[j])[0]
        limit = float(np.median(exact))
        kept, _, squares = mesh_gap._bounded(one, other, i, j, limit)
        self.assertTrue(np.all(squares <= (exact[kept] + 1e-9) ** 2))
        dropped = np.setdiff1d(i, kept)
        self.assertGreater(len(dropped), 150)
        self.assertTrue(np.all(exact[dropped] >= limit - 1e-9))


class InsideTests(unittest.TestCase):
    def test_winding_numbers(self):
        box = cuboid([0, 0, 0], [10, 10, 10])
        self.assertEqual([round(abs(value), 6) for value in winding([(5, 5, 5), (15, 5, 5), (1, 9, 1)], box)], [1., 0., 1.])

    def test_a_point_of_every_piece(self):
        soup = np.concatenate([cuboid([0, 0, 0], [1, 1, 1]), ball(3., (50, 0, 0)), cuboid([9, 0, 0], [10, 1, 1], 2)])
        points = piece_points(soup)
        self.assertEqual(len(points), 3)
        self.assertAlmostEqual(float(np.linalg.norm(points[0] - (50, 0, 0))), 3., places=4)      # the largest first


class OpenMeshPairTests(unittest.TestCase):
    """pair_evidence of a mesh with holes: a number where there is one, UNKNOWN where the overlap cannot be known."""

    BODY = cuboid([0, 0, 0], [40, 40, 40])

    def evidence(self, triangles, **options):
        mesh = mesh_pairs.MeshItem('mesh', triangles)
        self.assertFalse(mesh.closed)
        return mesh_pairs.pair_evidence(mesh, mesh_pairs.MeshItem('body', self.BODY), **options)

    def test_a_distance_between_two_edges(self):
        # An edge of the mesh passes a corner edge of the body at 2 mm, both edges far from their ends.
        roof = np.array([[(-30., 20., 42.), (70., 20., 42.), (20., 20., 90.)], [(-30., 20., 42.), (70., 20., 42.),
                                                                               (20., 60., 90.)]])
        found = self.evidence(roof)
        self.assertEqual((found['relation'], round(found['clearance_mm'], 6)), ('SEPARATED', 2.))
        self.assertEqual(found['closed'], [False, True])
        self.assertAlmostEqual(abs(found['closest_points_mm'][0][2] - found['closest_points_mm'][1][2]), 2.)

    def test_crossing_touching_and_inside_are_unknown(self):
        cases = {'crosses': cuboid([30, 10, 10], [50, 20, 20], 2), 'touches': cuboid([40, 10, 10], [50, 20, 20], 2),
                 'inside': cuboid([10, 10, 10], [20, 20, 20], 2)}
        for name, triangles in cases.items():
            with self.subTest(name):
                found = self.evidence(triangles, min_clearance_mm=1.)
                self.assertEqual((found['relation'], found['clearance_mm']), ('UNKNOWN', 0.))
                self.assertEqual([item['code'] for item in found['errors']], ['OPEN_MESH_OVERLAP_UNKNOWN'])
                self.assertNotIn('interference', found)

    def test_one_piece_inside_is_enough(self):
        soup = np.concatenate([cuboid([60, 0, 0], [70, 10, 10], 2), cuboid([10, 10, 10], [12, 12, 12])])
        self.assertEqual(self.evidence(soup)['relation'], 'SEPARATED')          # its box reaches out: not looked for
        soup = np.concatenate([cuboid([2, 2, 2], [38, 38, 38], 2), cuboid([10, 10, 10], [12, 12, 12])])
        self.assertEqual(self.evidence(soup)['relation'], 'UNKNOWN')

    def test_a_body_inside_an_open_shell_has_a_clearance(self):
        # A housing without a lid: its inside is no material.
        shell = mesh_pairs.MeshItem('housing', cuboid([0, 0, 0], [60, 60, 60], 2))
        insert = mesh_pairs.MeshItem('insert', cuboid([10, 20, 20], [40, 40, 40]))
        found = mesh_pairs.pair_evidence(shell, insert, 1.)
        self.assertEqual((found['relation'], round(found['clearance_mm'], 6)), ('SEPARATED', 10.))

    def test_a_pair_past_the_bound_has_no_number(self):
        far = cuboid([90, 0, 0], [95, 10, 10], 2)
        found = self.evidence(far, within=20.)
        self.assertEqual((found['relation'], found['clearance_mm'], found['errors']), ('SEPARATED', None, []))
        self.assertAlmostEqual(self.evidence(far, within=60.)['clearance_mm'], 50.)

    def test_the_minimum_asked_says_near(self):
        self.assertEqual(self.evidence(cuboid([43, 0, 0], [50, 10, 10], 2), min_clearance_mm=5.)['relation'],
                         'CONTACT_OR_NEAR')


class MotionTests(unittest.TestCase):
    """The nearest of the meshes and of the bodies, each measured only as far as it can matter."""

    def test_the_bound_of_the_pairs_before(self):
        mover = mesh_pairs.MeshItem('mover', cuboid([0, 0, 0], [10, 10, 10], 2))
        still = [mesh_pairs.MeshItem(name, cuboid([start, 0, 0], [start + 5, 10, 10], 2))
                 for name, start in (('near', 14), ('next', 14.5), ('far', 60))]
        pairs = {}
        found = motion.measure_meshes([(mover, item) for item in still], set(), 6., pairs, (0., None, None))
        self.assertEqual((round(found[1], 6), found[2]), (4., {'a': 'mover', 'b': 'near'}))
        # Every pair nearer than the clearance asked is listed, also one behind the nearest.
        self.assertEqual({key[1]: round(entry['clearance_mm'], 6) for key, entry in pairs.items()},
                         {'near': 4., 'next': 4.5})

    def test_a_moved_mesh_keeps_its_tree(self):
        from solidworks_mcp.automation.motion_rules import motion_array
        mover = mesh_pairs.MeshItem('mover', ball(10., (0, 0, 0))[:-1])
        other = mesh_pairs.MeshItem('other', cuboid([100, -50, -50], [110, 50, 50]))
        for travel in (0., 40., 80.):
            moved = mover.moved(motion_array('slide', (0, 0, 0), (1, 0, 0), travel))
            self.assertAlmostEqual(mesh_pairs.pair_evidence(moved, other)['clearance_mm'], 90. - travel, delta=.1)
            self.assertIs(moved.surface.order, mover.surface.order)


class MeshItemsTests(unittest.TestCase):
    """_mesh_items reads the meshes and tessellates the bodies that some pair outside of ignore needs."""

    MESHES = {'holder-1': cuboid([0, 0, 0], [10, 10, 10]), 'hinge-1': cuboid([20, 0, 0], [30, 10, 10]),
              'spool-1': cuboid([40, 0, 0], [50, 10, 10])}

    def items(self, moving, static, bodies, others, ignored=()):
        read = []

        def body(name):
            read.append(name)
            return {'triangles': cuboid([0, 0, 0], [5, 5, 5])}
        still = [1., 0., 0., 0., 1., 0., 0., 0., 1., 0., 0., 0., 1., 0., 0., 0.]
        with patch.object(motion, '_name', lambda item: item), patch.object(motion, '_descendants', lambda item: []), \
                patch('solidworks_mcp.automation.mesh_pairs.part_triangles', lambda path: self.MESHES[path]), \
                patch('solidworks_mcp.automation.assembly_reading.transform_array', lambda item: still), \
                patch('solidworks_mcp.automation.native_mesh.body_mesh', body):
            found = motion._mesh_items(moving, static, [{'component': name, 'mesh': name} for name in self.MESHES
                                                        if name in moving + static],
                                       [(name, name) for name in bodies], [(name, [name], None) for name in others],
                                       {tuple(sorted(pair)) for pair in ignored})
        return [[item.name for item in group] for group in found], read

    def test_every_pair_is_wanted(self):
        self.assertEqual(self.items(['arm-1'], ['holder-1', 'hinge-1', 'base-1'], ['arm-1'], ['base-1']),
                         ([[], ['holder-1', 'hinge-1'], ['arm-1'], []], ['arm-1']))
        self.assertEqual(self.items(['spool-1'], ['holder-1', 'base-1'], [], ['base-1']),
                         ([['spool-1'], ['holder-1'], [], ['base-1']], ['base-1']))

    def test_ignored_pairs_cost_nothing(self):
        found, read = self.items(['arm-1'], ['holder-1', 'hinge-1', 'base-1'], ['arm-1', 'cap-1'], ['base-1'],
                                 [('arm-1', 'holder-1'), ('arm-1', 'hinge-1'), ('cap-1', 'holder-1')])
        self.assertEqual((found, read), ([[], ['hinge-1'], ['cap-1'], []], ['cap-1']))
        found, read = self.items(['arm-1'], ['holder-1', 'base-1'], ['arm-1'], ['base-1'], [('holder-1', 'arm-1')])
        self.assertEqual((found, read), ([[], [], [], []], []))


class DraftTests(unittest.TestCase):
    """The draft of an assembly measures with the same distance."""

    def test_a_bound_and_a_move(self):
        import manifold3d
        a = programs.DraftSolid(manifold3d.Manifold.cube([10, 10, 10]))
        b = programs.DraftSolid(manifold3d.Manifold.sphere(5., 64).translate([40, 5, 5]))
        self.assertAlmostEqual(programs._solid_pair(a, b)[1], 25., places=3)
        self.assertEqual(programs._solid_pair(a, b, within=10.), (0., math.inf))
        near = b.moved([[1, 0, 0, -20], [0, 1, 0, 0], [0, 0, 1, 0]])
        self.assertAlmostEqual(programs._solid_pair(a, near, within=10.)[1], 5., places=3)
        self.assertEqual(solid_triangles(a.solid).shape, (12, 3, 3))


if __name__ == '__main__':
    unittest.main()
