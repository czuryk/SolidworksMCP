"""probe_model, COM-free: frames, grids, triangles in a frame, the
npz format and every mode on the draft through the tool; the native rays are in tests/live_probe_model.py."""
import math
import shutil
import tempfile
import unittest
from pathlib import Path

import numpy as np

from solidworks_mcp import server
from solidworks_mcp.model_probe import (clip_front, mesh_depths, parse_frame, parse_grid, parse_plane, parse_rays,
                                        section_polylines, to_frame)
from solidworks_mcp.shape_program import ProgramError
from solidworks_mcp.tool_registry import MUTATING_TOOLS, dispatch_new_tool

POCKET = ("box = model.rounded_prism('Box', 40, 30, 20, 0, center=(0, 10, 0), axis='Y')\n"      # y 0..20
          "top = model.plane('Above', origin=(0, 20, 0), normal=(0, 1, 0))\n"
          "pit = model.outline('PitOutline', top, [('line', (-8, -5), (8, -5)), ('line', (8, -5), (8, 5)), "
          "('line', (8, 5), (-8, 5)), ('line', (-8, 5), (-8, -5))])\n"
          "model.extrude('Pocket', pit, operation='cut', direction=(0, -1, 0), depth={depth}, scope=[box])\n")
# Rays from y = 30 straight down: u = X, v = Z gives w = u x v = -Y.
DOWN = {'origin': [0, 30, 0], 'u': [1, 0, 0], 'v': [0, 0, 1]}
BOX = [-15.25, 15.25, -12.25, 12.25]
# The cylinder of outputs/mcp642/check_probe.py: r 20 along Z (z 0..60), a niche 3 mm deep in its crest (floor y 17,
# x -6..6, z 26..34, walls drafted 20 degrees).
CYLINDER = ("body = model.revolve('Body', [(0, 20), (60, 20)], axis='Z')\n"
            "top = model.plane('Top20', origin=(0, 20, 0), normal=(0, 1, 0))\n"
            "lamp = model.outline('LampOutline', top, [('line', (-6, -34), (6, -34)), ('line', (6, -34), (6, -26)), "
            "('line', (6, -26), (-6, -26)), ('line', (-6, -26), (-6, -34))])\n"
            "model.recess('Lamp', body, lamp, depth=3, draft=20)\n")


def probe(**arguments):
    return dispatch_new_tool(server.sw_automation, 'probe_model', arguments)


def square(z, size=2.):
    """Two triangles of a square in the plane z (frame depth z)."""
    a = np.array([[0, 0, z], [size, 0, z], [size, size, z]])
    b = np.array([[0, 0, z], [size, size, z], [0, size, z]])
    return np.stack([a, b])


class FrameTests(unittest.TestCase):
    def test_v_is_made_orthogonal_and_w_defaults_to_u_cross_v(self):
        frame = parse_frame({'origin': [1, 2, 3], 'u': [2, 0, 0], 'v': [1, 0, 1]})
        np.testing.assert_allclose(frame['u'], [1, 0, 0])
        np.testing.assert_allclose(frame['v'], [0, 0, 1])
        np.testing.assert_allclose(frame['w'], [0, -1, 0])
        oblique = parse_frame({'origin': [0, 0, 0], 'u': [1, 0, 0], 'v': [0, 1, 0], 'w': [0, 1, 1]})
        np.testing.assert_allclose(oblique['w'], [0, 1 / math.sqrt(2), 1 / math.sqrt(2)])
        # A point on the frame plane plus depth along the oblique w.
        point = np.array([[3., 4., 0.]]) + 2 * oblique['w']
        np.testing.assert_allclose(to_frame(point, oblique), [[3, 4, 2]], atol=1e-12)

    def test_bad_frames(self):
        for frame in ({'origin': [0, 0, 0], 'u': [1, 0, 0]},
                      {'origin': [0, 0, 0], 'u': [1, 0, 0], 'v': [2, 0, 0]},
                      {'origin': [0, 0, 0], 'u': [1, 0, 0], 'v': [0, 1, 0], 'w': [1, 1, 0]},
                      {'origin': [0, 0, 0], 'u': [0, 0, 0], 'v': [0, 1, 0]},
                      {'origin': [0, 0], 'u': [1, 0, 0], 'v': [0, 1, 0]},
                      {'origin': [0, 0, 0], 'u': [1, 0, 0], 'v': [0, 1, 0], 'x': 1}):
            with self.assertRaises(ProgramError) as caught:
                parse_frame(frame)
            self.assertEqual(caught.exception.code, 'INVALID_ARGUMENT', frame)

    def test_grid_nodes_and_limits(self):
        grid = parse_grid([-10, 10, 0, 5], 0.5)
        self.assertEqual((len(grid['a']), len(grid['b'])), (41, 11))
        self.assertAlmostEqual(grid['a'][-1], 10)
        self.assertEqual(len(parse_grid([0, 20, 0, 10])['a']), 201)          # default: the longer side / 200
        with self.assertRaises(ProgramError):
            parse_grid([0, 1000, 0, 1000], 0.1)                              # 10001 x 10001 nodes
        with self.assertRaises(ProgramError):
            parse_grid([0, 0, 0, 0])                                         # no area, no step
        self.assertEqual(len(parse_grid([5, 5, 0, 4], 1)['a']), 1)            # one line of rays
        with self.assertRaises(ProgramError):
            parse_grid([1, 0, 0, 1], 0.5)

    def test_rays_and_planes(self):
        origins, directions = parse_rays([{'origin': [0, 30, 0], 'direction': [0, -2, 0]}])
        self.assertEqual(directions, [[0, -1, 0]])
        for rays in ([], [{'origin': [0, 0, 0]}], [{'origin': [0, 0, 0], 'direction': [0, 0, 0]}],
                     [{'origin': [0, 0, 0], 'direction': [0, 1, 0]}] * 1001):
            with self.assertRaises(ProgramError):
                parse_rays(rays)
        origin, normal, u, v = parse_plane({'axis': 'Y', 'offset_mm': 5})
        np.testing.assert_allclose(origin, [0, 5, 0])
        np.testing.assert_allclose((u, v), ([1, 0, 0], [0, 0, -1]))
        with self.assertRaises(ProgramError):
            parse_plane({'origin': [0, 0, 0]})


class TriangleTests(unittest.TestCase):
    def test_the_part_behind_the_plane_is_clipped(self):
        triangle = np.array([[[0, 0, -1.], [2, 0, 1.], [0, 2, 1.]]])
        pieces = clip_front(triangle)
        self.assertTrue(np.all(pieces[:, :, 2] >= -1e-12))

        def area(t):
            return .5 * np.linalg.norm(np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0]), axis=1).sum()
        # Two vertices in front: the quad in front of z = 0 is 3/4 of the projected triangle.
        flat = pieces.copy()
        flat[:, :, 2] = 0
        self.assertAlmostEqual(area(flat), .75 * 2, places=9)
        lone = clip_front(np.array([[[0, 0, 1.], [2, 0, -1.], [0, 2, -1.]]]))
        flat = lone.copy()
        flat[:, :, 2] = 0
        self.assertAlmostEqual(area(flat), .25 * 2, places=9)
        self.assertEqual(len(clip_front(np.array([[[0, 0, -1.], [1, 0, -1.], [0, 1, -2.]]]))), 0)

    def test_the_nearest_surface_ahead_of_the_plane_wins(self):
        frame = parse_frame({'origin': [0, 0, 0], 'u': [1, 0, 0], 'v': [0, 1, 0], 'w': [0, 0, 1]})
        grid = parse_grid([0.5, 1.5, 0.5, 1.5], 0.5)
        tilted = square(3.)
        tilted[:, :, 2] += .5 * tilted[:, :, 0]                               # z = 3 + x/2 under the nodes
        mesh = np.concatenate([square(5.), tilted, square(-1.)])             # one behind the plane
        depth, normal = mesh_depths(mesh, frame, grid)
        np.testing.assert_allclose(depth, 3 + .5 * grid['a'][None, :] + 0 * grid['b'][:, None])
        # The facet normal of the nearest surface, in model coordinates.
        np.testing.assert_allclose(np.abs(normal), np.broadcast_to(np.array([.5, 0, 1]) / math.sqrt(1.25),
                                                                   normal.shape), atol=1e-12)
        depth, normal = mesh_depths(square(-2.), frame, grid)
        self.assertTrue(np.all(np.isnan(depth)) and np.all(np.isnan(normal)))

    def test_a_steep_face_counts_its_normal_distance(self):
        from solidworks_mcp.model_probe import diff_summary
        frame = parse_frame({'origin': [0, 0, 0], 'u': [1, 0, 0], 'v': [0, 1, 0], 'w': [0, 0, 1]})
        grid = parse_grid([0.25, 9.75, 0.25, 9.75], 0.5)

        def ramp(offset, slope):
            """z = 5 + slope * x moved offset along its normal (toward the frame plane: smaller depth)."""
            mesh = square(0., 10.)
            mesh[:, :, 2] = 5 + slope * mesh[:, :, 0] - offset * math.sqrt(1 + slope * slope)
            return mesh
        for slope, offset, regions in ((3., .03, 0), (0., .03, 0), (3., .2, 1), (0., .2, 1)):
            model_depth, model_normal = mesh_depths(ramp(offset, slope), frame, grid)
            reference_depth, _ = mesh_depths(ramp(0., slope), frame, grid)
            summary = diff_summary(model_depth, reference_depth, grid, frame, .05, model_normal)
            # The answer rounds to 0.0001 mm; the arrays keep every digit.
            along = summary['difference_mm']['max_abs']
            self.assertAlmostEqual(along, offset * math.sqrt(1 + slope * slope), delta=1e-4)
            self.assertAlmostEqual(summary['normal_mm']['max_abs'], offset, delta=1e-4)
            np.testing.assert_allclose(summary['_normal_difference'], offset, atol=1e-9)
            self.assertEqual(len(summary['regions']), regions, (slope, offset))
            self.assertEqual(summary['normal_mm']['steep_nodes'], 0)
            if regions:
                self.assertEqual(summary['regions'][0]['kind'], 'MODEL_ABOVE')
                self.assertAlmostEqual(summary['regions'][0]['max_normal_mm'], offset, delta=1e-4)
        # Without normals (unknown) the difference along w is the normal distance.
        model_depth, _ = mesh_depths(ramp(.03, 3.), frame, grid)
        reference_depth, _ = mesh_depths(ramp(0., 3.), frame, grid)
        self.assertEqual(len(diff_summary(model_depth, reference_depth, grid, frame, .05)['regions']), 1)

    def test_section_loops_of_a_box_with_a_hole(self):
        import trimesh
        outer = trimesh.creation.box(bounds=[[0, 0, 0], [40, 20, 10]])
        hole = trimesh.creation.cylinder(radius=3, height=30, sections=64)
        hole.apply_translation([20, 10, 5])
        try:
            body = outer.difference(hole)
        except Exception:
            self.skipTest('no Boolean engine for the test mesh')
        origin, normal, u, v = parse_plane({'axis': 'Z', 'offset_mm': 5})
        bodies, full = section_polylines([('Plate', np.asarray(body.triangles))], origin, normal, u, v)
        lines = {line['role']: line for line in bodies[0]['polylines']}
        self.assertAlmostEqual(lines['outer']['area_mm2'], 800, delta=1e-6)
        self.assertAlmostEqual(lines['outer']['length_mm'], 120, delta=1e-6)
        self.assertAlmostEqual(lines['hole']['area_mm2'], 64 / 2 * 9 * math.sin(2 * math.pi / 64), delta=1e-3)
        self.assertTrue(all(line['closed'] for line in lines.values()))
        self.assertEqual(len(full[0]['polylines']), 2)


class BaseTests(unittest.TestCase):
    """The robust base of a height map: a plane or a quadratic, fitted in centred coordinates and given back in a, b."""

    def grid(self):
        return np.meshgrid(np.arange(5., 15.01, .25), np.arange(-3., 7.01, .25))

    def test_a_quadratic_is_recovered_off_centre(self):
        from solidworks_mcp.model_probe import base_surface
        aa, bb = self.grid()
        true = [1., .2, -.3, .01, -.02, .005]
        height = true[0] + true[1] * aa + true[2] * bb + true[3] * aa ** 2 + true[4] * aa * bb + true[5] * bb ** 2
        coefficients, fitted = base_surface(aa, bb, height, 'quadratic')
        np.testing.assert_allclose(coefficients, true, atol=1e-9)
        self.assertLess(np.abs(fitted - height).max(), 1e-9)

    def test_the_plane_base_is_the_one_it_was(self):
        from solidworks_mcp.model_probe import base_plane, base_surface
        aa, bb = self.grid()
        height = 2. + .1 * aa - .05 * bb
        height[(aa > 8) & (aa < 10) & (bb > 0) & (bb < 2)] -= 3.      # a recess under half of the box
        coefficients = base_plane(aa, bb, height)
        np.testing.assert_allclose(coefficients, [2., .1, -.05], atol=1e-9)
        np.testing.assert_allclose(base_surface(aa, bb, height)[0], coefficients)
        with self.assertRaises(ProgramError):
            base_surface(aa, bb, height, 'cubic')

    def test_radii_have_the_sign_of_the_bulge(self):
        from solidworks_mcp.model_probe import base_radii
        crest = base_radii([0, 0, 0, -1 / 40., 0, 0], (0, 0), 13.5, .135)          # h = -a^2 / 40: r 20 bulging up
        self.assertEqual((crest[0]['radius_mm'], crest[0]['direction_ab']), (20.0, [1.0, 0.0]))
        self.assertIsNone(crest[1]['radius_mm'])
        self.assertEqual(base_radii([0, 0, 0, 1 / 40., 0, 0], (0, 0), 13.5, .135)[0]['radius_mm'], -20.0)
        # Seen from the other side (heights growing away from the eye) the crest is a trough.
        self.assertEqual(base_radii([0, 0, 0, -1 / 40., 0, 0], (0, 0), 13.5, .135, toward=-1.)[0]['radius_mm'], -20.0)
        # A dome turned 30 degrees: two radii along its axes, the tighter first.
        c, s = math.cos(math.radians(30)), math.sin(math.radians(30))
        k1, k2 = -1 / 20., -1 / 50.                                                  # second derivatives
        hessian = np.array([[c, -s], [s, c]]) @ np.diag([k1, k2]) @ np.array([[c, s], [-s, c]])
        dome = base_radii([0, 0, 0, hessian[0, 0] / 2, hessian[0, 1], hessian[1, 1] / 2], (0, 0), 13.5, .135)
        self.assertEqual([item['radius_mm'] for item in dome], [20.0, 50.0])
        np.testing.assert_allclose(dome[0]['direction_ab'], [c, s], atol=1e-4)
        # Flat within the threshold over the box: no radius.
        self.assertEqual([item['radius_mm'] for item in base_radii([0, .3, 0, 1e-4, 0, 1e-4], (0, 0), 13.5, .135)],
                         [None, None])


class ToolTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.directory, True)

    def test_names_other_probes_use_are_suggested(self):
        from solidworks_mcp.argument_check import ArgumentError, check
        schema = server._full_tool('probe_model').inputSchema
        with self.assertRaises(ArgumentError) as caught:
            check('probe_model', schema, {'mode': 'height_map', 'zone': [[0, 0, 0], [1, 1, 1]], 'direction': '+Z'})
        self.assertEqual(caught.exception.details['did_you_mean'],
                         {'zone': ['box', 'frame'], 'direction': ['frame', 'directory']})
        self.assertIn('zone -> box', str(caught.exception))

    def test_the_tool_is_a_read_only_shape_tool(self):
        from solidworks_mcp.shape_tools import SHAPE_TOOL_NAMES
        self.assertIn('probe_model', SHAPE_TOOL_NAMES)
        self.assertNotIn('probe_model', MUTATING_TOOLS)
        self.assertTrue(server._is_com_free('probe_model', {'source': 'draft'}))
        self.assertFalse(server._is_com_free('probe_model', {'mode': 'rays'}))

    def test_a_height_map_of_the_draft_shows_the_pocket(self):
        # Nodes 0.25 off the outline: none lies on a pocket wall.
        result = probe(mode='height_map', source='draft', code=POCKET.format(depth=3), frame=DOWN, box=BOX,
                       step_mm=0.5, points=[[0.25, 0.25], [12.25, 0.25]], directory=self.directory)
        self.assertTrue(result['success'], result)
        data = result['data']
        self.assertEqual(data['grid']['cells'], [62, 50])
        self.assertEqual(data['depth_mm'], {'min': 10.0, 'max': 13.0, 'mean': data['depth_mm']['mean']})
        self.assertEqual(data['base_plane']['tilt_deg'], 0)
        recess = [item for item in data['features'] if item['kind'] == 'RECESS']
        self.assertEqual(len(recess), 1)
        self.assertEqual(len(data['features']), 1)
        self.assertAlmostEqual(recess[0]['max_mm'], 3, delta=1e-6)
        self.assertEqual(recess[0]['depth_mm'], [13.0, 13.0])
        self.assertEqual(recess[0]['size_mm'], [16.0, 10.0])
        self.assertEqual(recess[0]['area_mm2'], 160.0)
        self.assertEqual([p['depth_mm'] for p in data['points']], [13.0, 10.0])
        self.assertEqual(data['points'][0]['point_mm'], [0.25, 17.0, 0.25])
        with np.load(data['npz_path']) as arrays:
            self.assertEqual(sorted(arrays.files),
                             ['a', 'b', 'bodies', 'body', 'depth', 'normal', 'origin', 'step', 'u', 'v', 'w'])
            np.testing.assert_allclose(np.abs(arrays['normal'][0, 0]), [0, 1, 0])     # the facets of the draft
            self.assertEqual(arrays['depth'].shape, (50, 62))
            self.assertEqual(arrays['a'].shape, (50, 62))
            np.testing.assert_allclose(arrays['w'], [0, -1, 0])
            self.assertEqual(list(arrays['bodies']), ['Pocket'])
        self.assertTrue(Path(data['images'][0]['path']).is_file())

    def test_the_difference_to_a_mesh_of_the_same_part_is_zero(self):
        import trimesh
        from solidworks_mcp.shape_draft import draft_components, item_triangles
        from solidworks_mcp.shape_program import run_program
        stl = str(Path(self.directory) / 'pocket2.stl')
        shallow = item_triangles(draft_components(run_program(POCKET.format(depth=2)))['Pocket'])
        trimesh.Trimesh(**trimesh.triangles.to_kwargs(shallow)).export(stl)
        same = probe(mode='diff_reference', source='draft', code=POCKET.format(depth=2), frame=DOWN, box=BOX,
                     step_mm=0.5, reference_mesh=stl, directory=self.directory)
        self.assertTrue(same['success'], same)
        self.assertLessEqual(same['data']['difference_mm']['max_abs'], 1e-4)
        self.assertEqual(same['data']['regions'], [])
        deeper = probe(mode='diff_reference', source='draft', code=POCKET.format(depth=3), frame=DOWN, box=BOX,
                       step_mm=0.5, reference_mesh=stl, tolerance_mm=0.05, directory=self.directory)
        data = deeper['data']
        below = [item for item in data['regions'] if item['kind'] == 'MODEL_BELOW']
        self.assertEqual(len(data['regions']), 1)
        self.assertAlmostEqual(below[0]['max_mm'], 1, delta=1e-4)
        self.assertAlmostEqual(below[0]['area_mm2'], 160, delta=1e-6)
        self.assertEqual(data['coverage']['model_only'] + data['coverage']['reference_only'], 0)
        self.assertLess(data['difference_mm']['max_at']['value_mm'], 0)
        with np.load(data['npz_path']) as arrays:
            self.assertIn('difference', arrays.files)
        self.assertEqual(data['images'][0]['kind'], 'difference_map')

    def test_sections_of_the_draft(self):
        result = probe(mode='sections', source='draft', code=POCKET.format(depth=3), plane={'axis': 'Z', 'offset_mm': 0},
                       directory=self.directory)
        self.assertTrue(result['success'], result)
        body = result['data']['bodies'][0]
        self.assertEqual(body['body'], 'Pocket')
        loop = body['polylines'][0]
        # The outline of the box cut by the pocket: 40 x 20 less the 16 x 3 notch.
        self.assertTrue(loop['closed'])
        self.assertEqual(loop['role'], 'outer')
        self.assertAlmostEqual(loop['area_mm2'], 40 * 20 - 16 * 3, delta=1e-3)
        self.assertTrue(Path(result['data']['details_path']).is_file())

    def test_sections_in_a_window_of_the_plane(self):
        # The window cuts the outer loop of the box into open polylines inside it.
        result = probe(mode='sections', source='draft', code=POCKET.format(depth=3), plane={'axis': 'Z', 'offset_mm': 0},
                       box=[0, 30, -30, 30], directory=self.directory)
        self.assertTrue(result['success'], result)
        self.assertEqual(result['data']['window_uv'], [0., 30., -30., 30.])
        lines = result['data']['bodies'][0]['polylines']
        self.assertTrue(lines)
        self.assertTrue(all(not line['closed'] for line in lines))
        self.assertTrue(all(line['bounds_uv'][0][0] >= -1e-6 for line in lines))

    def test_a_quadratic_base_follows_a_curved_face(self):
        # The case 6.42 documented: a cylinder r 20 under a 27 mm box. The plane base turns the crest into a BUMP and
        # the flanks into RECESS regions and reads the 3 mm niche 0.6 mm deep; the quadratic base finds the niche
        # 3 mm deep, leaves only slivers at the box edge (a circle bends away faster than a parabola) and gives the
        # radius of the base across the cylinder.
        box = [-13.5, 13.5, -13.5, 13.5]
        frame = {'origin': [0, 30, 30], 'u': [1, 0, 0], 'v': [0, 0, 1]}
        plane = probe(mode='height_map', source='draft', code=CYLINDER, frame=frame, box=box, step_mm=.25,
                      image=False, directory=self.directory)['data']
        kinds = [item['kind'] for item in plane['features']]
        self.assertIn('BUMP', kinds)
        self.assertGreaterEqual(kinds.count('RECESS'), 3)
        self.assertLess(max(item['max_mm'] for item in plane['features'] if item['kind'] == 'RECESS'
                            and not item.get('at_box_edge')), 1)
        quadratic = probe(mode='height_map', source='draft', code=CYLINDER, frame=frame, box=box, step_mm=.25,
                          image=False, base='quadratic', directory=self.directory)['data']
        self.assertNotIn('base_plane', quadratic)
        base = quadratic['base_surface']
        self.assertEqual(base['kind'], 'quadratic')
        self.assertIn('*a^2', base['depth_formula'])
        across, along = base['radii']
        self.assertTrue(15 < across['radius_mm'] < 22, across)           # a crest: positive
        self.assertAlmostEqual(abs(across['direction_ab'][0]), 1, delta=1e-3)
        self.assertIsNone(along['radius_mm'])                             # flat along the axis
        inner = [item for item in quadratic['features'] if not item.get('at_box_edge')]
        self.assertEqual([item['kind'] for item in inner], ['RECESS'])
        self.assertAlmostEqual(inner[0]['max_mm'], 3, delta=.1)
        self.assertTrue(all(item['max_mm'] < .5 for item in quadratic['features'] if item.get('at_box_edge')))
        self.assertIn('quadratic', quadratic['feature_rule'])

    def test_the_base_is_checked(self):
        code = POCKET.format(depth=3)
        wrong = probe(mode='height_map', source='draft', code=code, frame=DOWN, box=BOX, base='cubic',
                      directory=self.directory)
        self.assertEqual(wrong['error_name'], 'INVALID_ARGUMENT')
        stray = probe(mode='sections', source='draft', code=code, plane={'axis': 'Z'}, base='quadratic',
                      directory=self.directory)
        self.assertEqual(stray['error_name'], 'INVALID_ARGUMENT')
        self.assertIn('base', stray['message'])
        # The default a client fills in is not a choice.
        self.assertTrue(probe(mode='sections', source='draft', code=code, plane={'axis': 'Z'}, base='plane',
                              directory=self.directory)['success'])

    def test_the_zone_height_map_of_a_reference_takes_the_quadratic_base(self):
        import trimesh
        from solidworks_mcp.reference_probe import probe_reference
        from solidworks_mcp.shape_draft import draft_components, item_triangles
        from solidworks_mcp.shape_program import run_program
        stl = str(Path(self.directory) / 'cylinder.stl')
        triangles = item_triangles(draft_components(run_program(CYLINDER))['Lamp'])
        trimesh.Trimesh(**trimesh.triangles.to_kwargs(triangles)).export(stl)
        zone = [[-13.5, 0, 16.5], [13.5, 25, 43.5]]
        data = probe_reference(stl, 'height_map', zone=zone, direction='+Y', step_mm=.25, base='quadratic',
                               directory=self.directory)
        radii = [item['radius_mm'] for item in data['base_surface']['radii']]
        self.assertTrue(15 < radii[0] < 22 and radii[1] is None, radii)
        inner = [item for item in data['features'] if not item.get('at_zone_edge')]
        self.assertEqual([item['kind'] for item in inner], ['RECESS'])
        self.assertAlmostEqual(inner[0]['depth_mm'], 3, delta=.1)
        # Seen from below (heights are y, growing away from that eye) the underside bulges toward the eye as well.
        under = probe_reference(stl, 'height_map', zone=[[-13.5, -25, 16.5], [13.5, 0, 43.5]], direction='-Y',
                                step_mm=.25, base='quadratic', directory=self.directory)
        self.assertTrue(15 < under['base_surface']['radii'][0]['radius_mm'] < 22, under['base_surface'])
        self.assertTrue(under['base_surface']['formula'].startswith('y = -20.0'), under['base_surface'])
        with self.assertRaises(ProgramError):
            probe_reference(stl, 'sections', zone=zone, base='quadratic', directory=self.directory)

    def test_arguments_are_checked_per_mode(self):
        code = POCKET.format(depth=3)
        # Sections take box as their window, so a frame is what they refuse.
        refusals = [dict(mode='sections', source='draft', code=code, plane={'axis': 'Z'}, frame=DOWN),
                    dict(mode='sections', source='draft', code=code, plane={'axis': 'Z'}, box=[1, 0, 0, 1]),
                    dict(mode='rays', source='draft', code=code, rays=[{'origin': [0, 30, 0], 'direction': [0, -1, 0]}]),
                    dict(mode='height_map', source='draft', code=code, box=[0, 1, 0, 1]),
                    dict(mode='diff_reference', source='draft', code=code, frame=DOWN, box=[0, 1, 0, 1]),
                    dict(mode='height_map', source='draft', frame=DOWN, box=[0, 1, 0, 1]),
                    dict(mode='height_map', code=code, frame=DOWN, box=[0, 1, 0, 1]),
                    dict(mode='slice', source='draft', code=code)]
        for arguments in refusals:
            result = probe(directory=self.directory, **arguments)
            self.assertFalse(result['success'], arguments)
            self.assertEqual(result['error_name'], 'INVALID_ARGUMENT', (arguments, result['message']))
        unknown = probe(mode='height_map', source='draft', code=code, frame=DOWN, box=[-1, 1, -1, 1],
                        bodies=['Nothing'], directory=self.directory)
        self.assertEqual(unknown['error_name'], 'UNKNOWN_BODY')


if __name__ == '__main__':
    unittest.main()
