"""Planes, outlines, curves, faces and extrudes in shape programs."""
import math
import random
import unittest

import numpy as np

from solidworks_mcp import shape_freeform as sf
from solidworks_mcp.shape_draft import draft_components, draft_extents
from solidworks_mcp.shape_equations import plan_recipes, topology
from solidworks_mcp.shape_program import ProgramError, run_program
from solidworks_mcp.shape_reconcile import hidden_host_consumers, reconcile_plan

BOX = "box = model.rounded_prism('Box', 40, 20, 30, 0)\n"     # X -20..20, Y -10..10, Z -15..15
SQUARE = "[('line', (-8, -6), (8, -6)), ('line', (8, -6), (8, 6)), ('line', (8, 6), (-8, 6)), ('line', (-8, 6), (-8, -6))]"


def failure(test, code, expected):
    with test.assertRaises(ProgramError) as caught:
        run_program(code)
    test.assertEqual(caught.exception.code, expected, (caught.exception, caught.exception.details))
    return caught.exception


def frustum(a, b, h, grow):
    """Volume of a rectangular frustum a x b at its base whose half widths grow by grow per mm of height."""
    g = grow * h
    return h * (a * b + (a + b) * g + 4 / 3 * g * g)


class PlaneTests(unittest.TestCase):
    def test_normal_frames_are_right_handed_and_orthonormal(self):
        rng = random.Random(7)
        for _ in range(50):
            normal = [rng.uniform(-1, 1) for _ in range(3)]
            frame = sf.plane_frame({'mode': 'normal', 'origin': (1, 2, 3), 'normal': normal})
            x, y, n = frame['x_axis'], frame['y_axis'], frame['normal']
            for a, b in ((x, y), (y, n), (n, x)):
                self.assertAlmostEqual(sf.dot(a, b), 0, places=12)
            for v in (x, y, n):
                self.assertAlmostEqual(sf.norm(v), 1, places=12)
            for a, b in zip(sf.cross(x, y), n):
                self.assertAlmostEqual(a, b, places=12)

    def test_default_axes_are_those_of_the_standard_planes(self):
        for name, normal in (('Front', (0, 0, 1)), ('Top', (0, 1, 0)), ('Right', (1, 0, 0))):
            frame = sf.plane_frame({'mode': 'normal', 'origin': (0, 0, 0), 'normal': normal})
            for key in ('x_axis', 'y_axis', 'normal'):
                np.testing.assert_allclose(frame[key], sf.STANDARD_PLANES[name][key], atol=1e-12, err_msg=name)

    def test_three_points_give_the_normal_of_their_order(self):
        frame = sf.plane_frame({'mode': 'points', 'points': [(0, 0, 0), (2, 0, 0), (0, 3, 0)]})
        np.testing.assert_allclose(frame['normal'], (0, 0, 1), atol=1e-12)
        np.testing.assert_allclose(frame['x_axis'], (1, 0, 0), atol=1e-12)
        frame = sf.plane_frame({'mode': 'points', 'points': [(0, 0, 0), (0, 3, 0), (2, 0, 0)]})
        np.testing.assert_allclose(frame['normal'], (0, 0, -1), atol=1e-12)

    def test_three_points_put_the_origin_on_the_first_and_x_toward_the_second(self):
        # Found writing the car-body-lite window: the reference said model X projected (here -Z, the plane faces -X);
        # the frame, the draft and the native build all use p0 and the direction toward p1.
        frame = sf.plane_frame({'mode': 'points', 'points': [(1, 2, 3), (1, 5, 3), (1, 2, 1)]})
        np.testing.assert_allclose(frame['origin'], (1, 2, 3), atol=1e-12)
        np.testing.assert_allclose(frame['x_axis'], (0, 1, 0), atol=1e-12)
        np.testing.assert_allclose(frame['normal'], (-1, 0, 0), atol=1e-12)
        np.testing.assert_allclose(sf.to_model(frame, 2, 0), (1, 4, 3), atol=1e-12)
        from solidworks_mcp.automation.shape_service import API
        self.assertIn('with points= from p0 toward p1', API['constructors']['model.plane'])

    def test_fit_reports_its_residual(self):
        rng = np.random.default_rng(3)
        xy = rng.uniform(-20, 20, (40, 2))
        exact = [(x, y, .1 * x + .2 * y + 3) for x, y in xy]
        frame = sf.plane_frame({'mode': 'fit', 'points': exact})
        expected = np.array([-.1, -.2, 1]) / np.linalg.norm([-.1, -.2, 1])
        np.testing.assert_allclose(frame['normal'], expected, atol=1e-9)
        self.assertLess(frame['fit_rms_mm'], 1e-9)
        noisy = [(x, y, z + rng.normal(0, .01)) for x, y, z in exact]
        frame = sf.plane_frame({'mode': 'fit', 'points': noisy})
        self.assertGreater(frame['fit_rms_mm'], .002)
        self.assertLess(frame['fit_rms_mm'], .03)
        self.assertGreater(frame['normal'][2], 0)            # the largest component is positive

    def test_invalid_planes(self):
        for g in ({'mode': 'points', 'points': [(0, 0, 0), (1, 1, 1), (2, 2, 2)]},
                  {'mode': 'normal', 'origin': (0, 0, 0), 'normal': (0, 0, 0)},
                  {'mode': 'normal', 'origin': (0, 0, 0), 'normal': (0, 1, 0), 'x_dir': (0, 2, 0)},
                  {'mode': 'fit', 'points': [(0, 0, 0), (1, 0, 0), (2, 0, 0), (3, 0, 0)]}):
            with self.assertRaises(ProgramError) as caught:
                sf.plane_frame(g, 'P')
            self.assertEqual(caught.exception.code, 'INVALID_PLANE')
        failure(self, "model.plane('P', origin=(0, 0, 0))", 'INVALID_PLANE')
        failure(self, "model.plane('P', normal=(0, 1, 0), points=[(0, 0, 0), (1, 0, 0), (0, 0, 1)])", 'INVALID_PLANE')


class OutlineTests(unittest.TestCase):
    @staticmethod
    def loops(segments):
        items = []
        for segment in segments:
            if segment[0] == 'circle':
                items.append({'kind': 'circle', 'center': segment[1], 'radius': segment[2]})
            else:
                items.append({'kind': segment[0], 'points': list(segment[1:]) if segment[0] != 'spline'
                              else segment[1], **({'closed': True} if segment[0] == 'spline' and len(segment) > 2
                                                  else {})})
        return sf.outline_loops(items, 'O')

    def error(self, segments, code):
        with self.assertRaises(ProgramError) as caught:
            self.loops(segments)
        self.assertEqual(caught.exception.code, code, caught.exception)
        return caught.exception

    def test_an_open_loop_names_where_it_starts(self):
        exc = self.error([('line', (0, 0), (10, 0)), ('line', (10, 0), (10, 10)), ('line', (10, 10), (0, .5))],
                         'OUTLINE_OPEN')
        self.assertEqual(exc.details['segment'], 1)
        self.assertAlmostEqual(exc.details['gap_mm'], .5)

    def test_a_gap_between_segments_names_the_segment(self):
        exc = self.error([('line', (0, 0), (10, 0)), ('line', (10, .2), (10, 10)), ('line', (10, 10), (0, 0))],
                         'OUTLINE_OPEN')
        self.assertEqual(exc.details['segment'], 2)
        self.assertAlmostEqual(exc.details['gap_mm'], .2)

    def test_crossing_segments_are_named(self):
        exc = self.error([('line', (0, 0), (10, 10)), ('line', (10, 10), (10, 0)), ('line', (10, 0), (0, 10)),
                          ('line', (0, 10), (0, 0))], 'OUTLINE_CROSSING')
        self.assertEqual(exc.details['segments'], [1, 3])
        np.testing.assert_allclose(exc.details['at'], [5, 5], atol=1e-3)

    def test_loops_that_cross_each_other(self):
        exc = self.error([('circle', (0, 0), 5), ('circle', (6, 0), 5)], 'OUTLINE_CROSSING')
        self.assertEqual(exc.details['segments'], [1, 2])

    def test_an_island_in_a_hole_is_a_loop_of_its_own(self):
        # 6.46.0rc68: refused before as OUTLINE_NESTING.
        loops = sf.outline_loops_checked([{'kind': 'circle', 'center': (0., 0.), 'radius': r} for r in (10., 6., 2.)], 'O')
        self.assertEqual(sorted(loop['depth'] for loop in loops), [0, 1, 2])

    def test_degenerate_segments(self):
        self.assertEqual(self.error([('arc', (0, 0), (5, 0), (10, 0)), ('line', (10, 0), (0, 0))],
                                    'INVALID_OUTLINE').details['segment'], 1)
        self.assertEqual(self.error([('line', (0, 0), (0, 0))], 'INVALID_OUTLINE').details['segment'], 1)
        failure(self, "model.outline('O', 'Top', [('spline', [(0, 0)])])", 'INVALID_OUTLINE')
        failure(self, "model.outline('O', 'Top', [('ellipse', (0, 0), 3)])", 'INVALID_OUTLINE')

    def test_holes_have_depth_one(self):
        loops = self.loops([('line', (-10, -10), (10, -10)), ('line', (10, -10), (10, 10)),
                            ('line', (10, 10), (-10, 10)), ('line', (-10, 10), (-10, -10)), ('circle', (0, 0), 4)])
        self.assertEqual([loop['depth'] for loop in loops], [0, 1])
        point, clearance = sf.interior_point(loops)
        self.assertGreater(math.dist(point, (0, 0)), 4)
        self.assertGreater(clearance, 1)

    def test_splines_enclose_what_solidworks_draws(self):
        # Measured on SW2026 SP2.1: CreateSpline2 through these points, extruded 5 mm (probe of 6.38).
        closed = [(-6, 25), (6, 25), (6, 35), (-6, 35)]
        self.assertAlmostEqual(abs(sf.polygon_area(sf.spline_samples(closed, True, 256))), 184.555, delta=.01)
        loops = self.loops([('spline', closed, True)])
        self.assertAlmostEqual(loops[0]['area'], 184.555, delta=184.555 * 1e-3)
        mixed = self.loops([('line', (-6, -30), (6, -30)),
                            ('spline', [(6, -30), (8, -25), (0, -20), (-8, -25), (-6, -30)])])
        self.assertAlmostEqual(mixed[0]['area'], 133.759, delta=133.759 * 1e-3)

    def test_model_points_must_lie_on_the_plane(self):
        exc = failure(self, "model.outline('O', 'Top', [('circle', (0, 0.002, 0), 3)], coords='model')",
                      'OUTLINE_OFF_PLANE')
        self.assertEqual(exc.details['segment'], 1)
        code = ("p = model.plane('P', origin=(1, 2, 3), normal=(1, 2, 3))\n"
                "a = model.outline('A', p, [('circle', (2, 1), 3)])\n")
        frame = sf.plane_frame({'mode': 'normal', 'origin': (1, 2, 3), 'normal': (1, 2, 3)})
        center = sf.to_model(frame, 2, 1)
        run_program(code + f"model.outline('B', p, [('circle', {center}, 3)], coords='model')")

    def test_compile_errors_name_the_component_and_line(self):
        exc = failure(self, "x = 1\nmodel.outline('O', 'Top', [('line', (0, 0), (10, 0)), ('line', (10, 0), (0, 5))])",
                      'OUTLINE_OPEN')
        self.assertEqual(exc.details['component'], 'O')
        self.assertEqual(exc.details['line'], 2)


class CurveTests(unittest.TestCase):
    def test_coincident_points(self):
        failure(self, "model.curve('C', [(0, 0, 0), (0, 0, 0), (5, 0, 0)])", 'INVALID_CURVE')
        exc = failure(self, "model.curve('C', [(0, 0, 0), (5, 0, 0), (5, 5, 0), (0, 0, 0)], closed=True)",
                      'INVALID_CURVE')
        self.assertIn('do not repeat the first point', str(exc))
        run_program("model.curve('C', [(0, 0, 0), (5, 0, 0), (5, 5, 0)], closed=True)")

    def test_samples_are_dense_and_keep_their_span(self):
        samples, source = sf.surface_samples([(0, 0, 0), (10, 0, 0), (10, 10, 0)])
        gaps = [math.dist(a, b) for a, b in zip(samples, samples[1:])]
        self.assertLess(max(gaps), 2.2)
        self.assertEqual(source[0], 1)
        self.assertEqual(source[-1], 2)
        np.testing.assert_allclose(samples[-1], (10, 10, 0), atol=1e-12)

    def test_graded_ends_keep_the_spline_on_a_circle(self):
        # SolidWorks splines have natural ends: with even steps the first and last step leave a 10 mm circle by
        # 0.012 mm; the graded samples keep the spline through their projections within 0.0005 mm.
        radius = 10.
        arc = [(radius * math.cos(a), 0., radius * math.sin(a)) for a in np.radians(100 + 70 * np.arange(5) / 4)]
        samples, source = sf.surface_samples(arc)
        self.assertEqual(len(samples), len(source))
        projected = [(x * radius / math.hypot(x, z), z * radius / math.hypot(x, z)) for x, _, z in samples]
        dense = sf.spline_samples(projected, False, 64)
        self.assertLess(max(abs(math.hypot(x, z) - radius) for x, z in dense), 5e-4)

    def sphere(self):
        from manifold3d import Manifold
        from solidworks_mcp.shape_solids import mesh_arrays
        vertices, triangles, _ = mesh_arrays(Manifold.sphere(20., 128))
        return vertices, triangles

    def test_projection_onto_a_sphere_mesh(self):
        vertices, triangles = self.sphere()
        ring = [(25 * math.cos(a), 3., 25 * math.sin(a)) for a in np.linspace(0, math.pi, 12)]
        closest = sf.mesh_projection(ring, vertices, triangles)
        for p in closest:
            self.assertAlmostEqual(math.dist(p, (0, 0, 0)), 20, delta=.03)
        above = [(x, 40., z) for x, _, z in [(5, 0, 0), (0, 0, 5), (-6, 0, 2)]]
        hits = sf.mesh_projection(above, vertices, triangles, (0., -1., 0.))
        for p, q in zip(hits, above):
            self.assertAlmostEqual(math.dist(p, (0, 0, 0)), 20, delta=.03)
            self.assertAlmostEqual(p[0], q[0], places=9)
        self.assertIsNone(sf.mesh_projection([(30., 40., 0.)], vertices, triangles, (0., -1., 0.))[0])

    def test_jumps_and_misses_name_the_points(self):
        plan = {'host': 'Host', 'max_jump_mm': 1., 'samples': [(float(i), 0., 0.) for i in range(6)],
                'source': [1, 1, 1, 2, 2, 2]}
        flat = [(float(i), 0., 5.) for i in range(6)]
        self.assertEqual(sf.check_projection('C', plan, flat), flat)
        jumping = flat[:4] + [(4., 0., 8.), (5., 0., 8.)]
        with self.assertRaises(ProgramError) as caught:
            sf.check_projection('C', plan, jumping)
        self.assertEqual(caught.exception.code, 'CURVE_OFF_SURFACE')
        self.assertEqual(caught.exception.details['span'], 2)
        self.assertIn('between points 2 and 3', str(caught.exception))
        with self.assertRaises(ProgramError) as caught:
            sf.check_projection('C', plan, flat[:2] + [None] + flat[3:])
        self.assertEqual(caught.exception.details['spans'], [1])

    def test_surface_curve_needs_a_live_single_body_host(self):
        failure(self, BOX + "cut = model.rounded_prism('Cut', 4, 4, 40, 0)\nr = model.combine('R', [box, cut], "
                "operation='difference')\nmodel.surface_curve('C', box, [(0, 10, 0), (5, 10, 0)])", 'HOST_CONSUMED')
        failure(self, BOX + "model.surface_curve('C', box, [(0, 10, 0), (5, 10, 0)], max_jump_mm=0)",
                'INVALID_CURVE')


class ExtrudeTests(unittest.TestCase):
    def test_flag_table(self):
        from solidworks_mcp.automation.shape_freeform import initial_flags, next_flags
        for operation in ('new', 'join', 'cut'):
            for cosine in (1., -1.):
                for side in (None, 'outward', 'inward'):
                    plan = {'operation': operation, 'end': {'type': 'blind'},
                            'draft': None if side is None else (10., side)}
                    flags = initial_flags(plan, cosine)
                    # A boss with Dir=False runs along the sketch normal, a cut against it.
                    self.assertEqual(flags['reverse'], (cosine > 0) if operation == 'cut' else (cosine < 0))
                    self.assertEqual(flags['draft_outward'], None if side is None else side == 'outward')
                    self.assertIsNone(flags['offset_reverse'])
        self.assertFalse(initial_flags({'operation': 'cut', 'end': {'type': 'mid_plane'}, 'draft': None}, 1.)['reverse'])
        before = {'operation': 'cut', 'end': {'type': 'offset_from_face', 'distance': 2.}, 'draft': None}
        self.assertIs(initial_flags(before, 1.)['offset_reverse'], False)
        # A cut from above that runs past the face took OffsetReverse1=True on SW2026.
        offset = {'operation': 'cut', 'end': {'type': 'offset_from_face', 'distance': -1.1}, 'draft': None}
        flags = initial_flags(offset, 1.)
        self.assertIs(flags['offset_reverse'], True)
        for reason in ('END_MISMATCH', 'NO_FEATURE'):
            second = next_flags(offset, flags, [{'flags': flags, 'reason': reason}])
            self.assertEqual(second, {**flags, 'offset_reverse': False})
        third = next_flags(offset, second, [{'flags': flags, 'reason': 'NO_FEATURE'},
                                            {'flags': second, 'reason': 'END_MISMATCH'}])
        self.assertEqual(third, {**flags, 'reverse': not flags['reverse']})
        blind = {'operation': 'new', 'end': {'type': 'blind'}, 'draft': None}
        first = initial_flags(blind, 1.)
        other = next_flags(blind, first, [{'flags': first, 'reason': 'WRONG_SIDE'}])
        self.assertEqual(other['reverse'], True)
        self.assertIsNone(next_flags(blind, other, [{'flags': first}, {'flags': other}]))

    def drafted(self, code):
        program = run_program(code)
        return program, draft_components(program)

    def test_drafted_pocket_is_a_frustum(self):
        program, drafted = self.drafted(
            BOX + "floor = model.plane('Floor', origin=(0, 2, 0), normal=(0, 1, 0))\n"
            f"o = model.outline('Pocket', floor, {SQUARE})\n"
            "model.extrude('PocketCut', o, operation='cut', until='through_all', draft=(25, 'outward'), scope=[box])")
        tan = math.tan(math.radians(25))
        # A cut tool starts CUT_MARGIN (1e-5 mm) before its plane: 0.0019 mm3 of this pocket of 16 x 12.
        self.assertAlmostEqual(drafted['PocketCut']['solid'].volume(), 24000 - frustum(16, 12, 8, tan), delta=.003)
        self.assertEqual(drafted['Box']['consumed_by'], 'PocketCut')
        self.assertEqual(drafted['Pocket']['consumed_by'], 'PocketCut')
        extents = draft_extents(program, drafted)
        self.assertEqual(sorted(extents['bodies']), ['PocketCut'])
        self.assertEqual(extents['estimated'], [])

    def test_inward_draft_and_mid_plane_with_a_hole(self):
        _, drafted = self.drafted(
            f"o = model.outline('Sq', 'Front', {SQUARE})\n"
            "model.extrude('Taper', o, depth=10, draft=(10, 'inward'))\n"
            "h = model.outline('Holed', 'Top', [('line', (-10, -10), (10, -10)), ('line', (10, -10), (10, 10)), "
            "('line', (10, 10), (-10, 10)), ('line', (-10, 10), (-10, -10)), ('circle', (0, 0), 4)])\n"
            "model.extrude('Plate', h, depth=6, until='mid_plane')")
        self.assertAlmostEqual(drafted['Taper']['solid'].volume(), frustum(16, 12, 10, -math.tan(math.radians(10))),
                               places=4)
        hole = abs(sf.polygon_area([(4 * math.cos(2 * math.pi * k / 64), 4 * math.sin(2 * math.pi * k / 64))
                                    for k in range(64)]))
        self.assertAlmostEqual(drafted['Plate']['solid'].volume(), (400 - hole) * 6, places=4)
        low, high = drafted['Plate']['solid'].bounding_box()[1], drafted['Plate']['solid'].bounding_box()[4]
        self.assertAlmostEqual(low, -3, places=9)
        self.assertAlmostEqual(high, 3, places=9)
        box = drafted['Taper']['solid'].bounding_box()
        self.assertAlmostEqual(box[2], 0, places=9)          # Front plane: along +Z from Z = 0
        self.assertAlmostEqual(box[5], 10, places=9)

    def test_direction_picks_the_side(self):
        _, drafted = self.drafted("o = model.outline('C', 'Top', [('circle', (0, 0), 3)])\n"
                                  "model.extrude('Down', o, depth=5, direction=(0.2, -1, 0))")
        box = drafted['Down']['solid'].bounding_box()
        self.assertAlmostEqual(box[1], -5, places=9)
        self.assertAlmostEqual(box[4], 0, places=9)

    def test_up_to_body_is_an_estimate_that_stops_at_the_body(self):
        program, drafted = self.drafted(
            "dome = model.revolve('Dome', [(20, 10), (30, 10)], center_xz=(0, 0))\n"
            "o = model.outline('Peg', 'Top', [('circle', (0, 0), 2)])\n"
            "model.extrude('PegBody', o, until=('up_to_body', dome))")
        extents = draft_extents(program, drafted)
        self.assertEqual(extents['estimated'], ['PegBody'])
        np.testing.assert_allclose(extents['bodies']['PegBody'], [-2, 0, -2, 2, 20, 2], atol=.01)

    def test_offset_from_face_estimate(self):
        program, drafted = self.drafted(
            BOX + "above = model.plane('Above', origin=(0, 30, 0), normal=(0, 1, 0))\n"
            "o = model.outline('R', above, [('circle', (0, 0), 3)])\n"
            "top = model.face(box, origin=(0, 30, 0), direction=(0, -1, 0))\n"
            "model.extrude('Recess', o, operation='cut', direction=(0, -1, 0), until=('offset_from_face', top, -1.5), "
            "scope=[box])")
        solid = drafted['Recess']['solid']
        removed = 24000 - solid.volume()
        circle = abs(sf.polygon_area([(3 * math.cos(2 * math.pi * k / 64), 3 * math.sin(2 * math.pi * k / 64))
                                      for k in range(64)]))
        self.assertAlmostEqual(removed, circle * 1.5, delta=circle * .02)
        self.assertEqual(draft_extents(program, drafted)['estimated'], ['Recess'])

    def test_argument_errors(self):
        o = "o = model.outline('O', 'Top', [('circle', (0, 0), 3)])\n"
        failure(self, BOX + o + "model.extrude('E', o, depth=5, scope=[box])", 'INVALID_SCOPE')
        failure(self, BOX + o + "model.extrude('E', o, operation='cut', depth=5)", 'INVALID_SCOPE')
        failure(self, BOX + "b2 = model.rounded_prism('B2', 4, 4, 4, 0, center=(30, 0, 0))\n" + o +
                "model.extrude('E', o, operation='join', depth=5, scope=[box, b2])", 'INVALID_SCOPE')
        failure(self, o + "model.extrude('E', o, until='through_all')", 'INVALID_EXTRUDE')
        failure(self, o + "model.extrude('E', o, depth=4, until='mid_plane', draft=(5, 'outward'))", 'INVALID_DRAFT')
        failure(self, o + "model.extrude('E', o, depth=4, draft=(95, 'outward'))", 'INVALID_DRAFT')
        failure(self, o + "model.extrude('E', o, depth=4, draft=5)", 'INVALID_DRAFT')
        failure(self, o + "model.extrude('E', o, depth=4, direction=(1, 0, 0))", 'INVALID_DIRECTION')
        failure(self, o + "model.extrude('E', o)", 'INVALID_EXTRUDE')
        failure(self, o + "model.extrude('E', o, depth=-2)", 'INVALID_EXTRUDE')
        failure(self, o + "model.extrude('E', o, until='up_to_face')", 'INVALID_END')
        failure(self, BOX + o + "f = model.face(box, origin=(0, 30, 0), direction=(0, 0, 0))\n"
                "model.extrude('E', o, until=('up_to_face', f))", 'INVALID_DIRECTION')
        failure(self, BOX + o + "f = model.face(box, origin=(0, 30, 0), direction=(0, -1, 0))\n"
                "model.extrude('E', o, operation='cut', until=('offset_from_face', f, 0), scope=[box])",
                'INVALID_EXTRUDE')
        failure(self, o + "model.extrude('E', o, depth=4, operation='bore')", 'INVALID_EXTRUDE')

    def test_types_and_consumption(self):
        o = "o = model.outline('O', 'Top', [('circle', (0, 0), 3)])\n"
        exc = failure(self, BOX + o + "model.combine('C', [box, o])", 'INVALID_COMPONENT_TYPE')
        self.assertEqual(exc.details['component'], 'O')
        failure(self, BOX + "model.outline('O', box, [('circle', (0, 0), 3)])", 'INVALID_COMPONENT_TYPE')
        failure(self, BOX + "model.extrude('E', box, depth=3)", 'INVALID_COMPONENT_TYPE')
        failure(self, "p = model.plane('P', origin=(0, 0, 0), normal=(0, 1, 0))\nmodel.mirror('M', [p])",
                'INVALID_COMPONENT_TYPE')
        # 6.46.0rc68: the second user of an outline gets a copy of it (refused before: COMPONENT_CONSUMED).
        twice = run_program(o + "a = model.extrude('A', o, depth=3)\nmodel.extrude('B', o, depth=4)")
        self.assertEqual([node['id'] for node in twice['nodes']], ['O', 'A', 'B_Outline', 'B'])
        failure(self, BOX + o + "c = model.extrude('C', o, operation='cut', depth=3, scope=[box])\n"
                "model.fillet('F', box, 1)", 'COMPONENT_CONSUMED')
        failure(self, BOX + o + "c = model.extrude('C', o, operation='cut', depth=3, scope=[box])\n"
                "model.face(box, origin=(0, 30, 0), direction=(0, -1, 0))", 'HOST_CONSUMED')
        # A plane is never consumed; an end body is not consumed either.
        run_program(BOX + "p = model.plane('P', origin=(0, 12, 0), normal=(0, 1, 0))\n"
                    "a = model.outline('A', p, [('circle', (-10, 0), 3)])\nb = model.outline('B', p, [('circle', (10, 0), 3)])\n"
                    "model.extrude('EA', a, until=('up_to_body', box), direction=(0, -1, 0))\n"
                    "model.extrude('EB', b, until=('up_to_body', box), direction=(0, -1, 0))\nmodel.fillet('F', box, 1)")

    def test_body_counts(self):
        two = ("o = model.outline('Two', 'Top', [('circle', (0, 0), 3), ('circle', (10, 0), 3)])\n"
               "e = model.extrude('E', o, depth=2)\n")
        # A feature per body; one body more than the limit is refused.
        rounded = next(spec for spec in plan_recipes(run_program(two + "model.fillet('F', e, .5)"), {}) if spec['id'] == 'F')
        self.assertEqual(rounded['edge_feature']['pieces'], 2)
        many = "b = model.prism('B', [(0, 0), (1, 0), (0, 1)], 1)\np = model.pattern('P', [b], count=66, step=(2, 0, 0))\n"
        failure(self, many + "model.fillet('F', p, .1)", 'INVALID_EDGE_SCOPE')
        _, drafted = self.drafted(two)
        self.assertIsNotNone(drafted['E']['solid'])
        failure(self, two + "o2 = model.outline('O2', 'Top', [('circle', (0, 0), 1)])\n"
                "model.extrude('J', o2, operation='join', depth=4, scope=[e])", 'EXTRUDE_BODY_SCOPE')

    def test_helpers_are_no_bodies_of_the_draft(self):
        program, drafted = self.drafted(
            "p = model.plane('P', origin=(0, 5, 0), normal=(0, 1, 0))\nc = model.curve('Rail', [(0, 0, 0), (9, 1, 2)])\n"
            "o = model.outline('O', p, [('circle', (0, 0), 3)])\nmodel.extrude('E', o, depth=2)")
        self.assertTrue(drafted['P']['helper'])
        self.assertEqual(sorted(draft_extents(program, drafted)['bodies']), ['E'])

    def test_plan_topology_and_reconcile(self):
        def specs(origin_x):
            program = run_program(
                BOX + "w = model.rounded_prism('Witness', 4, 4, 4, 0, center=(40, 0, 0))\n"
                "above = model.plane('Above', origin=(0, 30, 0), normal=(0, 1, 0))\n"
                "o = model.outline('R', above, [('circle', (0, 0), 3)])\n"
                f"top = model.face(box, origin=({origin_x}, 30, 0), direction=(0, -1, 0))\n"
                "model.extrude('Recess', o, operation='cut', direction=(0, -1, 0), "
                "until=('offset_from_face', top, -1.5), scope=[box])")
            return plan_recipes(program, {})
        before, after = specs(0), specs(1)
        recess = next(s for s in before if s['id'] == 'Recess')
        self.assertEqual(recess['consumes'], ['R', 'Box'])
        self.assertEqual(recess['live_hosts'], ['Box'])
        self.assertIn('freeform', next(s for s in topology(before) if s['id'] == 'Recess'))
        plan = reconcile_plan(before, after)
        self.assertEqual(plan['build'], ['Recess'])
        self.assertIn('Witness', plan['preserve'])
        self.assertIn('Box', plan['preserve'])

    def test_a_changed_host_rebuilds_what_is_fixed_to_it(self):
        def specs(height):
            program = run_program(
                "H = model.parameter('H', 18)\nknob = model.revolve('Knob', [(0, 18), (8, 18), (H, 0)])\n"
                "box = model.rounded_prism('Box', 10, 10, 10, 0, center=(40, 0, 0))\n"
                "top = model.plane('High', origin=(0, 40, 0), normal=(0, 1, 0))\n"
                "groove = model.surface_curve('Groove', knob, [(-10, 40, 0), (-8, 40, 6)], direction=(0, -1, 0))\n"
                "peg = model.outline('PegOutline', top, [('circle', (8, 0), 2)])\n"
                "model.extrude('Peg', peg, direction=(0, -1, 0), until=('up_to_body', knob))\n"
                "slot = model.outline('SlotOutline', top, [('circle', (40, 0), 2)])\n"
                "model.extrude('Slot', slot, operation='cut', direction=(0, -1, 0), until='through_all', scope=[box])",
                {'H': height})
            return plan_recipes(program, {'H': 'D1@ShapeParameters'})
        plan = reconcile_plan(specs(18), specs(20))
        self.assertEqual(sorted(plan['build']), ['Groove', 'Peg'])
        self.assertIn('Knob', plan['preserve'])
        self.assertIn('Slot', plan['preserve'])

    NEXT = ("box = model.rounded_prism('Box', 20, 20, 10, 0, center=(0, 5, 0), axis='Y')\n"      # Y 0..10
            "lid = model.rounded_prism('Lid', 20, 20, 2, 0, center=(0, 15, 0), axis='Y')\n"      # Y 14..16
            "gap = model.plane('Gap', origin=(0, 12, 0), normal=(0, 1, 0))\n"
            "up = model.outline('UpOutline', gap, [('circle', (0, 0), 1.5)])\n"
            "model.extrude('Up', up, until='up_to_next')\n"
            "down = model.outline('DownOutline', gap, [('circle', (0, -7), 1.5)])\n"
            "model.extrude('Down', down, until='up_to_next', direction=(0, -1, 0))\n"
            "high = model.plane('High', origin=(0, 20, 0), normal=(0, 1, 0))\n"
            "hole = model.outline('HoleOutline', high, [('circle', (-6, 6), 1.5)])\n"
            "model.extrude('Hole', hole, operation='cut', until='up_to_next', direction=(0, -1, 0), scope=[lid, box])\n")

    def test_up_to_next_meets_every_body_before_it(self):
        # Measured on SW2026 SP2.1 (6.38, MCP check): a boss stops at the first face it meets, a cut goes through
        # the first body it enters and stops where it leaves it; a body out of the cut's scope still stops it.
        program = run_program(self.NEXT)
        nodes = {node['id']: node['geometry'] for node in program['nodes']}
        roles = lambda key: [nodes[key]['seeds'][i] for i in nodes[key]['roles']['next']]
        self.assertEqual(roles('Up'), ['Box', 'Lid'])
        self.assertEqual(roles('Down'), ['Box', 'Lid', 'Up'])
        self.assertEqual(roles('Hole'), ['Box', 'Lid', 'Up', 'Down'])
        drafted = draft_components(program)
        bounds = lambda key: drafted[key]['solid'].bounding_box()
        self.assertAlmostEqual(bounds('Up')[1], 12, places=6)
        self.assertAlmostEqual(bounds('Up')[4], 14, places=6)
        self.assertAlmostEqual(bounds('Down')[1], 10, places=6)
        self.assertAlmostEqual(bounds('Down')[4], 12, places=6)
        circle = abs(sf.polygon_area([(1.5 * math.cos(2 * math.pi * k / 64), 1.5 * math.sin(2 * math.pi * k / 64))
                                      for k in range(64)]))
        # Through the lid (2 mm), the box below untouched.
        self.assertAlmostEqual(drafted['Hole']['solid'].volume(), 800 + 4000 - 2 * circle, places=3)
        self.assertEqual(sorted(draft_extents(program, drafted)['estimated']), ['Down', 'Hole', 'Up'])
        specs = {spec['id']: spec for spec in plan_recipes(program, {})}
        self.assertEqual(specs['Hole']['freeform']['end']['next'], ['Box', 'Lid', 'Up', 'Down'])
        self.assertEqual(specs['Hole']['consumes'], ['HoleOutline', 'Lid', 'Box'])
        failure(self, "o = model.outline('O', 'Top', [('circle', (0, 0), 2)])\nmodel.extrude('E', o, until='up_to_next')",
                'INVALID_END')

    COVERAGE = (
        # The cases of outputs/mcp638/probe_next2.py and probe_next3.py, measured on SW2026 SP2.1 (6.38).
        "low = model.plane('Low', origin=(0, 12, 0), normal=(0, 1, 0))\n"          # (u, v) = (x, -z)
        "high = model.plane('High', origin=(0, 40, 0), normal=(0, 1, 0))\n"
        "model.rounded_prism('ShelfA', 10, 10, 2, 0, center=(5, 21, 0), axis='Y')\n"       # x 0..10, y 20..22
        "model.rounded_prism('TallA', 10, 10, 2, 0, center=(-5, 27, 0), axis='Y')\n"       # x -10..0, y 26..28
        "two = model.outline('TwoOutline', low, [('circle', (0, 0), 1.5)])\n"
        "model.extrude('BossTwo', two, until='up_to_next')\n"                              # refused: two bodies
        "shelf_b = model.rounded_prism('ShelfB', 10, 10, 2, 0, center=(35, 21, 0), axis='Y')\n"
        "half = model.outline('HalfOutline', low, [('circle', (40, 3), 1.5)])\n"
        "model.extrude('BossHalf', half, until='up_to_next')\n"                            # refused: half covered
        "edge = model.outline('EdgeOutline', low, [('circle', (40, -3), 1.5)])\n"
        "model.extrude('BodyHalf', edge, until=('up_to_body', shelf_b))\n"                 # refused: half covered
        "step = model.prism('Step', [(60, 20), (70, 20), (70, 24), (80, 24), (80, 26), (60, 26)], 10)\n"
        "steps = model.outline('StepsOutline', low, [('circle', (70, 3), 1.5)])\n"
        "model.extrude('NextSteps', steps, until='up_to_next')\n"                          # built: one body covers
        "body = model.outline('BodyStepsOutline', low, [('circle', (70, -3), 1.5)])\n"
        "model.extrude('BodySteps', body, until=('up_to_body', step))\n"                   # built
        "lid = model.rounded_prism('Lid', 10, 10, 2, 0, center=(150, 15, 0), axis='Y')\n"
        "base = model.rounded_prism('Base', 10, 10, 10, 0, center=(150, 5, 0), axis='Y')\n"
        "vent = model.outline('VentOutline', high, [('circle', (150, 0), 1.5)])\n"
        "model.extrude('Vent', vent, operation='cut', until='up_to_next', direction=(0, -1, 0), scope=[base])\n"
        "shelf_d = model.rounded_prism('ShelfD', 10, 10, 2, 0, center=(115, 21, 0), axis='Y')\n"
        "base_d = model.rounded_prism('BaseD', 20, 10, 10, 0, center=(120, 5, 0), axis='Y')\n"
        "cut = model.outline('CutOutline', high, [('circle', (120, 0), 1.5)])\n"
        "model.extrude('CutHalf', cut, operation='cut', until='up_to_next', direction=(0, -1, 0), "
        "scope=[shelf_d, base_d])\n"                                                      # built: through BaseD
        "shelf = model.rounded_prism('Shelf', 12, 12, 4, 0, center=(45, 30, 40), axis='Y')\n"
        "pin = model.outline('PinOutline', 'Top', [('circle', (45, -40), 2)])\n"
        "model.extrude('Pin', pin, until='up_to_next')\n")                                 # built: under the shelf

    def test_ends_solidworks_refuses_are_predicted(self):
        from solidworks_mcp.shape_checks import extrude_end_coverage, program_warnings
        program = run_program(self.COVERAGE)
        drafted = draft_components(program)
        found = {w['component']: w for w in extrude_end_coverage(program, drafted)}
        self.assertEqual(sorted(found), ['BodyHalf', 'BossHalf', 'BossTwo', 'Vent'])
        self.assertEqual(found['BossTwo']['first_bodies'], ['ShelfA', 'TallA'])
        self.assertEqual(found['BossTwo']['rays_missing'], 0)
        self.assertEqual(found['BossHalf']['first_bodies'], ['ShelfB'])
        self.assertGreater(found['BossHalf']['rays_missing'], 0)
        self.assertEqual(found['BodyHalf']['target_component'], 'ShelfB')
        self.assertEqual((found['Vent']['target_component'], found['Vent']['scope']), ('Lid', ['Base']))
        self.assertEqual(found['Vent']['line'], 20)
        self.assertTrue(all(w['code'] == 'EXTRUDE_END_UNCOVERED' for w in found.values()))
        codes = [w['code'] for w in program_warnings(program, drafted)]
        self.assertEqual(codes.count('EXTRUDE_END_UNCOVERED'), 4)

    def test_bodies_off_the_path_are_left_out(self):
        plan = {'direction': (0., 1., 0.), 'draft': None}
        outline = {'frame': sf.plane_frame({'mode': 'normal', 'origin': (0, 12, 0), 'normal': (0, 1, 0)}),
                   'polygons': [{'points': [(-2, -2), (2, -2), (2, 2), (-2, 2)], 'depth': 0, 'area': 16}]}
        self.assertTrue(sf.in_path(plan, outline, ((-1, 20, -1), (1, 22, 1))))          # above: met
        self.assertTrue(sf.in_path(plan, outline, ((1.5, 20, -9), (9, 22, 9))))         # overlaps a side
        self.assertFalse(sf.in_path(plan, outline, ((3, 20, -1), (9, 22, 1))))          # beside the path
        self.assertFalse(sf.in_path(plan, outline, ((-1, 0, -1), (1, 10, 1))))          # behind the plane
        drafted = {**plan, 'draft': (45., 'outward')}                                     # grows 1 mm per mm
        self.assertTrue(sf.in_path(drafted, outline, ((3, 20, -1), (9, 22, 1))))

    def test_refusal_hints_follow_the_measured_rules(self):
        from solidworks_mcp.automation.shape_freeform import refusal_hint
        cut = refusal_hint({'end': {'type': 'up_to_next'}, 'operation': 'cut'}, {'next_body': 'Lid'})
        self.assertIn('not in scope', cut)
        self.assertIn('first body along the extrude from inside the outline is Lid', cut)
        self.assertNotIn('up_to_body', cut)
        boss = refusal_hint({'end': {'type': 'up_to_next'}, 'operation': 'new'}, {})
        self.assertIn('no single body', boss)
        self.assertIn('nothing lies ahead', boss)
        body = refusal_hint({'end': {'type': 'up_to_body', 'body': 'Shelf'}, 'operation': 'join'}, {})
        self.assertIn('no boss up to Shelf when that body covers only part of the outline', body)
        self.assertIsNone(refusal_hint({'end': {'type': 'blind'}, 'operation': 'new'}, {}))

    def test_a_rebuilt_up_to_next_rebuilds_what_follows(self):
        def specs(radius):
            program = run_program(
                "first = model.rounded_prism('First', 4, 4, 4, 0, center=(-20, 2, 0))\n"
                f"shelf = model.rounded_prism('Shelf', 12, 12, 4, {radius}, center=(45, 30, 20), axis='Y')\n"
                "pin = model.outline('PinOutline', 'Top', [('circle', (45, -20), 2)])\n"
                "model.extrude('Pin', pin, until='up_to_next')\n"
                "model.rounded_prism('After', 4, 4, 4, 0, center=(80, 2, 0))\n")
            return plan_recipes(program, {})
        plan = reconcile_plan(specs(0), specs(1))
        # The shelf changes its recipe (box -> rounded): the pin meets it again, and After stays after the pin.
        self.assertEqual(plan['build'], ['Shelf', 'Pin', 'After'])
        self.assertEqual(plan['preserve'], ['First', 'PinOutline'])
        from solidworks_mcp.automation.shape_preview import dependency_cone
        self.assertEqual(dependency_cone(run_program(
            "first = model.rounded_prism('First', 4, 4, 4, 0, center=(-20, 2, 0))\n"
            "pin = model.outline('PinOutline', 'Top', [('circle', (45, -20), 2)])\n"
            "model.extrude('Pin', pin, until='up_to_next')\n"), ['Pin']), ['First', 'PinOutline', 'Pin'])

    def test_live_hosts_rebuild_the_consumer_of_a_host(self):
        program = run_program(
            BOX + "cut = model.rounded_prism('Cut', 2, 2, 40, 0)\n"
            "groove = model.surface_curve('Groove', box, [(-5, 15, 0), (5, 15, 0)], direction=(0, -1, 0))\n"
            "model.combine('Done', [box, cut], operation='difference')")
        specs = plan_recipes(program, {})
        self.assertEqual(hidden_host_consumers(specs, {'Groove'}), {'Done'})

    def test_native_names_of_a_plane_are_reserved(self):
        program = run_program("model.plane('P', origin=(0, 0, 0), normal=(0, 1, 0))\n"
                              "model.rounded_prism('P_Points', 2, 2, 2, 0)")
        with self.assertRaises(ProgramError) as caught:
            plan_recipes(program, {})
        self.assertEqual(caught.exception.code, 'NATIVE_NAME_COLLISION')

    def test_examples_draft(self):
        from solidworks_mcp.automation.shape_service import API
        from solidworks_mcp.shape_checks import program_warnings
        for key in ('extrude', 'extrude_to_face'):
            program = run_program(API['examples'][key])
            drafted = draft_components(program)
            self.assertEqual(drafted.meta['failed'], {}, key)
            self.assertEqual([w['code'] for w in program_warnings(program, drafted)], [], key)
            plan_recipes(program, {})
        extents = draft_extents(run_program(API['examples']['extrude_to_face']))
        self.assertEqual(sorted(extents['bodies']), ['Peg', 'Recess'])


if __name__ == '__main__':
    unittest.main()
