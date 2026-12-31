"""A point and a normal on a shell, holes square to it. No SolidWorks."""
import json
import math
import unittest

import numpy as np

from solidworks_mcp.automation.shape_service import API, cheatsheet
from solidworks_mcp.shape_draft import draft_components
from solidworks_mcp.shape_program import ProgramError, run_program
from solidworks_mcp.surface_points import facets_of, surface_point


def degrees_between(first, second):
    return math.degrees(math.acos(min(1., float(np.dot(first, second)))))


def cylinder(radius=10., height=40.):
    from manifold3d import Manifold
    return Manifold.cylinder(height, radius, radius, 64, True)


class NormalTests(unittest.TestCase):
    """64 flat facets turn the normal of a cylinder by up to 2.8 degrees; the report allows 0.1."""

    def test_a_cylinder_from_outside_and_inside(self):
        from manifold3d import Manifold
        bodies = ((cylinder(), 14., 1.), (Manifold.cube([40, 40, 20], True) - cylinder(), 7., -1.))
        for body, far, side in bodies:
            facets = facets_of({'solid': body})
            for angle in np.linspace(.013, 6.27, 61):
                way = np.array([math.cos(angle), math.sin(angle), 0.])
                point = surface_point(facets, way * far + (0., 0., 3.7), None, 'C')
                self.assertLess(degrees_between(point.normal, side * way), .1)
                self.assertLess(np.linalg.norm(np.subtract(point.origin, way * 10. + (0., 0., 3.7))), .002)

    def test_a_sphere_and_the_end_of_an_arc(self):
        from manifold3d import Manifold
        facets = facets_of({'solid': Manifold.sphere(20., 96)})
        rng = np.random.default_rng(5)
        for way in rng.normal(size=(40, 3)):
            way /= np.linalg.norm(way)
            self.assertLess(degrees_between(surface_point(facets, way * 25., None, 'S').normal, way), .1)
        half = facets_of({'solid': cylinder().trim_by_plane([0, 1, 0], 0.)})
        for angle in np.linspace(.01, math.pi - .01, 50):
            way = np.array([math.cos(angle), math.sin(angle), 0.])
            self.assertLess(degrees_between(surface_point(half, way * 14., None, 'H').normal, way), .1)

    def test_a_flat_face_stays_flat_beside_chamfers_and_rounds(self):
        from manifold3d import CrossSection, Manifold
        rise = 3. * math.tan(math.radians(10.))
        bar = Manifold.extrude(CrossSection([[(-20, 0), (20, 0), (20, 10 - rise), (17, 10), (-17, 10),
                                              (-20, 10 - rise)]]), 30)
        arc = [(20 + 8 * math.sin(a), 2 + 8 * math.cos(a)) for a in np.linspace(math.pi / 2, 0, 17)]
        slab = Manifold.extrude(CrossSection([[(-20, 0), (28, 0), *arc, (-20, 10)]]), 30)
        for body, right in ((bar, 16.9), (slab, 19.9)):
            facets = facets_of({'solid': body})
            for x in np.linspace(-16.9, right, 30):
                self.assertEqual(surface_point(facets, (x, 14., 11.), None, 'B').normal, (0., 1., 0.))
        facets = facets_of({'solid': slab})
        for a in np.linspace(.01, math.pi / 2 - .01, 50):       # the round, with the two facets it ends with
            way = np.array([math.sin(a), math.cos(a), 0.])
            self.assertLess(degrees_between(surface_point(facets, way * 12. + (20., 2., 11.), None, 'B').normal, way), .1)

    def test_a_ray_picks_the_point_under_it(self):
        facets = facets_of({'solid': cylinder()})
        for y in np.linspace(-9., 9., 19):
            point = surface_point(facets, (30., y, 5.), (-2., 0., 0.), 'C')
            x = math.sqrt(100. - y * y)
            np.testing.assert_allclose(point.origin, (x, y, 5.), atol=2e-3)
            self.assertLess(degrees_between(point.normal, (x / 10., y / 10., 0.)), .1)


HULL = "hull = model.tube('Hull', [(0, 0, -30), (0, 0, 30)], model.parameter('R', 20))\n"
BLOCK = "a = model.prism('A', [(0, 0), (9, 0), (9, 9), (0, 9)], 9)\n"


class ProgramTests(unittest.TestCase):
    def test_a_plane_on_the_hull_follows_the_parameter(self):
        text = HULL + ("p = model.on_surface(hull, near=(30, 30, 5))\n"
                       "model.plane('Pad', origin=p.origin, normal=p.normal, x_dir=p.x_dir)\n")
        for radius in (20., 25.):
            plane = run_program(text, {'R': radius})['nodes'][-1]['geometry']
            half = math.sqrt(.5)
            np.testing.assert_allclose(plane['origin'], (radius * half, radius * half, 5.), atol=1e-3)
            np.testing.assert_allclose(plane['normal'], (half, half, 0.), atol=1e-4)
            np.testing.assert_allclose(plane['x_dir'], (half, -half, 0.), atol=1e-4)

    def test_holes_stand_square_to_the_surface(self):
        program = run_program(HULL + "model.surface_holes('Drilled', hull, [(30, 30, 5), (0, 40, -10)], 3, 4)\n")
        self.assertEqual([node['id'] for node in program['nodes']],
                         ['Hull', 'Drilled_Hole1', 'Drilled_Hole2', 'Drilled'])
        drafted = draft_components(program)
        taken = drafted['Hull']['solid'].volume() - drafted['Drilled']['solid'].volume()
        self.assertAlmostEqual(taken, 2 * math.pi * 1.5 ** 2 * 4., delta=1.2)      # less the cap of the hull over each
        first, second = (np.asarray(point, float) for point in program['nodes'][1]['geometry']['points'])
        self.assertAlmostEqual(float(np.linalg.norm(first - second)), 1.5 + 4., places=6)
        self.assertLess(degrees_between((first - second) / 5.5, (math.sqrt(.5), math.sqrt(.5), 0.)), .1)

    def test_a_half_space_before_it_keeps_its_own_size(self):
        """compile() in the middle of a program sizes the slabs to what they cut so far."""
        cut = "b = model.plane_cut('Cut', hull, (0, 0, 0), (0, -1, 0))\n"
        after = "model.combine('Both', [b, model.tube('Far', [(0, 0, 25), (0, 0, 400)], 5)], operation='union')\n"
        plain = run_program(HULL + cut + after)
        asked = run_program(HULL + cut + "model.on_surface(b, near=(30, 30, 5))\n" + after)
        self.assertEqual(plain['program_hash'], asked['program_hash'])

    def test_refusals_say_what_to_give(self):
        cases = (("model.on_surface(a, near=(20, 20, 0))", 'SURFACE_POINT_ON_EDGE', 'normals'),
                 ("model.on_surface(a, near=(20, 20, 0), direction=(1, 0, 0))", 'SURFACE_MISSED', 'nearest'),
                 ("model.surface_holes('B', a, [(5, 5, 9), (6, 5, 9)], 3, 2)", 'HOLES_OVERLAP', 'pairs'),
                 ("model.surface_holes('B', a, [], 3, 2)", 'INVALID_RECIPE', 'component'))
        for text, code, key in cases:
            with self.subTest(code=code), self.assertRaises(ProgramError) as raised:
                run_program(BLOCK + text)
            self.assertEqual((raised.exception.code, raised.exception.details['line']), (code, 2))
            self.assertIn(key, raised.exception.details)

    def test_both_are_documented(self):
        for name in ('on_surface', 'surface_holes'):
            self.assertIn('model.' + name, API['constructors'])
            self.assertIn(name, json.dumps(cheatsheet()))


if __name__ == '__main__':
    unittest.main()
