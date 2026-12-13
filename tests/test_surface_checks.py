"""Curvature, surface grids, ripples and edge continuity (6.46.0rc24)."""
import math
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from solidworks_mcp.automation import surface_checks as sc
from solidworks_mcp.shape_program import ProgramError


class Surface:
    """EvaluateAtPoint as SolidWorks answers it (probe v1): normal, direction 1, direction 2, k1, k2 in 1/m."""

    def __init__(self, normal=(0., 0., -1.), k=(0., 100.)):
        self.normal, self.k = normal, k

    def EvaluateAtPoint(self, x, y, z):
        return list(self.normal) + [0., -1., 0.] + [1., 0., 0.] + list(self.k)


class Face:
    def __init__(self, reversed_=False, box=(0, 0, 0, .01, .01, .01)):
        self.reversed_, self.box = reversed_, box

    def FaceInSurfaceSense(self):
        return self.reversed_

    def GetBox(self):
        return list(self.box)

    def GetClosestPointOn(self, x, y, z):
        return [x, y, z]


class CurvatureTests(unittest.TestCase):
    def setUp(self):
        for item in (patch.object(sc, 'typed', side_effect=lambda obj, name: obj),
                     patch.object(sc, 'wrap', side_effect=lambda obj: obj)):
            item.start()
            self.addCleanup(item.stop)

    def test_a_cylinder_side_read_as_probe_v1(self):
        face = Face()
        with patch.object(sc, '_surface', return_value=Surface()):
            facts = sc.curvature(face, [0, 15, -10])
        self.assertEqual((facts['k1_per_mm'], facts['k2_per_mm'], facts['r1_mm'], facts['r2_mm'], facts['kind']),
                         (0., .1, None, 10., 'cylindrical'))
        self.assertEqual(facts['point_mm'], [0., 15., -10.])
        self.assertEqual(facts['normal'], [0., 0., -1.])

    def test_a_face_against_its_surface_turns_normal_and_curvatures(self):
        # Probe v3: FaceInSurfaceSense() answered True exactly where the surface normal pointed into the body.
        with patch.object(sc, '_surface', return_value=Surface((0., 1., 0.), (66.6667, 66.6667))):
            facts = sc.curvature(Face(reversed_=True))
        self.assertEqual(facts['normal'], [0., -1., 0.])
        self.assertEqual(facts['kind'], 'concave')
        self.assertAlmostEqual(facts['r1_mm'], 15., places=3)

    def test_classify(self):
        self.assertEqual(sc.classify(0, 0), 'flat')
        self.assertEqual(sc.classify(.1, 0), 'cylindrical')
        self.assertEqual(sc.classify(.1, .2), 'convex')
        self.assertEqual(sc.classify(-.1, -.2), 'concave')
        self.assertEqual(sc.classify(.09, -.09), 'saddle')

    def test_grid_needs_a_sensible_size(self):
        for n in (1, 41, 2.5, True):
            with self.assertRaises(ValueError):
                sc.surface_grid(Face(), n)


def sample(x, mean):
    return {'point_mm': [float(x), 0., 0.], 'k1': mean, 'k2': mean, 'mean': mean}


class GridMetricTests(unittest.TestCase):
    def test_a_wavy_row_counts_its_sign_changes(self):
        row = [sample(x, .05 * math.sin(x)) for x in range(0, 13)]       # crosses zero at pi, 2 pi, 3 pi
        facts = sc.grid_metrics({'samples': [row]})
        self.assertEqual(facts['ripples'], 3)
        self.assertEqual(facts['samples'], 13)
        self.assertGreater(facts['max_mean_change_per_mm2'], 0)

    def test_noise_near_zero_is_no_ripple_and_gaps_break_the_line(self):
        row = [sample(0, .05), sample(1, 1e-6), sample(2, -1e-6), sample(3, .05), None, sample(5, -.05)]
        facts = sc.grid_metrics({'samples': [row]})
        self.assertEqual(facts['ripples'], 0)
        self.assertEqual(sc.grid_metrics({'samples': [[None]]}), {'samples': 0})

    def test_a_cylinder_grid_is_smooth(self):
        rows = [[{'point_mm': [float(i), float(j), 0.], 'k1': 0., 'k2': .1, 'mean': .05} for j in range(4)]
                for i in range(4)]
        facts = sc.grid_metrics({'samples': rows})
        self.assertEqual((facts['ripples'], facts['k_min_per_mm'], facts['k_max_per_mm']), (0, 0., .1))
        self.assertEqual(facts['kinds'], {'cylindrical': 16})


class Edge:
    def __init__(self, points):
        self.points = points
        self.params = SimpleNamespace(UMinValue=0., UMaxValue=1.)

    def GetCurveParams3(self):
        return self.params

    def Evaluate2(self, t, derivatives):
        a, b = self.points
        return [a[i] + (b[i] - a[i]) * t for i in range(3)]


class ContinuityTests(unittest.TestCase):
    def setUp(self):
        for item in (patch.object(sc, 'typed', side_effect=lambda obj, name: obj),
                     patch.object(sc, 'wrap', side_effect=lambda obj: obj)):
            item.start()
            self.addCleanup(item.stop)

    def continuity(self, first, second):
        faces = [Face(), Face()]
        surfaces = {id(faces[0]): first, id(faces[1]): second}
        with patch.object(sc, '_surface', side_effect=lambda face: surfaces[id(face)]):
            return sc.edge_continuity(Edge(([0., .016, .01], [0., .016, -.01])), faces)

    def test_a_fillet_on_a_plane_is_tangent(self):
        # Probe v2: the R4 fillet of a box meets its planes at 0 degrees, the mean curvature jumps by 0.125 / mm.
        facts = self.continuity(Surface((1., 0., 0.), (0., 250.)), Surface((1., 0., 0.), (0., 0.)))
        self.assertEqual((facts['kind'], facts['g1_max_deg']), ('tangent', 0.))
        self.assertAlmostEqual(facts['g2_max_jump_per_mm'], .125)
        self.assertEqual(facts['at_mm'][1], 16.)

    def test_two_planes_at_a_right_angle_are_a_corner_and_a_slight_bend_a_kink(self):
        self.assertEqual(self.continuity(Surface((1., 0., 0.), (0., 0.)), Surface((0., 1., 0.), (0., 0.)))['kind'],
                         'corner')
        bent = (math.cos(math.radians(1)), math.sin(math.radians(1)), 0.)
        facts = self.continuity(Surface((1., 0., 0.), (0., 0.)), Surface(bent, (0., 0.)))
        self.assertEqual(facts['kind'], 'kink')
        self.assertAlmostEqual(facts['g1_max_deg'], 1., places=3)
        self.assertEqual(self.continuity(Surface((1., 0., 0.), (0., 0.)), Surface((1., 0., 0.), (0., 0.)))['kind'],
                         'smooth')


class OptionTests(unittest.TestCase):
    def test_options_and_their_refusals(self):
        self.assertIsNone(sc.smoothness_options(None))
        self.assertIsNone(sc.smoothness_options(False))
        self.assertEqual(sc.smoothness_options(True), {'bodies': None, 'grid': 12, 'edges': True})
        self.assertEqual(sc.smoothness_options({'bodies': ['Hood'], 'grid': 20, 'edges': False}),
                         {'bodies': ['Hood'], 'grid': 20, 'edges': False})
        for bad in ({'grid': 1}, {'grid': 50}, {'bodies': []}, {'bodies': 'Hood'}, {'edges': 'yes'}, {'faces': 3}):
            with self.assertRaises(ProgramError):
                sc.smoothness_options(bad)

    def test_the_summary_keeps_ripples_kinks_and_tangent_edges(self):
        facts = {'summary': {'faces': 3}, 'grid': 12,
                 'faces': [{'body': 'A', 'face': i, 'ripples': i, 'k_max_per_mm': .1} for i in range(15)],
                 'edges': [{'kind': 'corner', 'g1_max_deg': 90}, {'kind': 'kink', 'g1_max_deg': 1.},
                           {'kind': 'tangent', 'g1_max_deg': 0.}]}
        compact = sc.compact_smoothness(facts)
        self.assertEqual([item['face'] for item in compact['faces']][:2], [14, 13])
        self.assertEqual((len(compact['faces']), compact['faces_listed']), (12, 12))
        self.assertEqual([item['kind'] for item in compact['edges']], ['kink', 'tangent'])

    def test_the_helpers_are_in_the_namespace_and_inspect_model_takes_smoothness(self):
        from solidworks_mcp import server
        from solidworks_mcp.automation.shape_service import API
        names = server._namespace_names()
        for name in ('curvature', 'surface_grid', 'smoothness'):
            self.assertIn(name, names)
            self.assertIn(name + '(', API['python_build'])
        self.assertIn('smoothness', server._full_tool('inspect_model').inputSchema['properties'])


if __name__ == '__main__':
    unittest.main()
