"""Offline checks of the session review fixes: C1, C2, H1-H5, M1-M9, L1-L3."""

import json
import math
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import numpy as np
import trimesh

from solidworks_mcp import mesh_features as features
from solidworks_mcp.mesh_compare import compare_meshes
from solidworks_mcp.reference_probe import fit_primitive, probe_reference, rasterize_heights
from solidworks_mcp.shape_program import ProgramError, run_program


def box(low, high, subdivisions=3):
    mesh = trimesh.creation.box(bounds=[low, high])
    for _ in range(subdivisions):
        mesh = mesh.subdivide()
    return np.asarray(mesh.triangles, float)


def mesh_file(triangles, directory, name='reference.stl'):
    vertices = triangles.reshape(-1, 3)
    faces = np.arange(len(vertices)).reshape(-1, 3)
    mesh = trimesh.Trimesh(vertices, faces, process=True)
    path = Path(directory) / name
    mesh.export(path)
    return str(path)


class SectionCreases(unittest.TestCase):
    """Creases of a polyline sit at the corner when sharp and at the middle of a rounding (C1/C2)."""

    def test_sharp_corner_is_found_at_the_vertex(self):
        points = np.array([[0, 0], [10, 0], [10, 10]], float)
        corners = features.polyline_corners(points, False, min_turn_deg=25, window_mm=2)
        self.assertEqual(len(corners), 1)
        self.assertAlmostEqual(corners[0]['at'][0], 10, delta=.1)
        self.assertAlmostEqual(corners[0]['at'][1], 0, delta=.1)
        self.assertAlmostEqual(corners[0]['turn_deg'], 90, delta=3)

    def test_rounded_corner_is_found_at_the_middle_of_the_arc(self):
        angles = np.linspace(-math.pi / 2, 0, 30)
        arc = np.column_stack([7 + 3 * np.cos(angles), 3 + 3 * np.sin(angles)])
        points = np.vstack([[[0, 0]], arc, [[10, 10]]])
        corner, = features.polyline_corners(points, False, min_turn_deg=25, window_mm=2)
        middle = np.array([7 + 3 * math.cos(-math.pi / 4), 3 + 3 * math.sin(-math.pi / 4)])
        self.assertLess(np.linalg.norm(np.array(corner['at']) - middle), .2)

    def test_box_section_is_one_counter_clockwise_loop_with_four_convex_corners(self):
        triangles = box([0, 0, 0], [20, 10, 30], 1)
        segments = features.axis_section(triangles, 'Y', 5.)
        loops = features.chain_segments(segments)
        self.assertEqual(len(loops), 1)
        points, closed = loops[0]
        self.assertTrue(closed)
        corners = features.polyline_corners(points, closed, min_turn_deg=25, window_mm=2)
        self.assertEqual(len(corners), 4)
        self.assertTrue(all(c['turn_deg'] > 80 for c in corners))
        runs = features.straight_runs(points, closed, corners)
        self.assertTrue(any(run['slope'] is not None and abs(run['slope']) < 1e-3 for run in runs))
        self.assertEqual(features.crossings(points, closed, 0, 10.), [0.0, 30.0])


class FeatureMetrics(unittest.TestCase):
    """compare_meshes reports turned faces, moved creases and sub-tolerance offsets (C1, M9)."""

    @classmethod
    def setUpClass(cls):
        cls.reference = box([0, 0, 0], [20, 20, 20], 4)

    def model(self, triangles):
        return {'triangles': triangles, 'body': np.zeros(len(triangles), int), 'bodies': ['Body']}

    def test_identical_meshes_have_no_findings(self):
        result = compare_meshes(self.model(self.reference.copy()), self.reference, 1.0, spacing_mm=.5)
        self.assertEqual(result['findings'], [])
        self.assertLess(result['normal']['p95_deg'], 1)
        self.assertLess(result['creases']['mean_shift_mm'], .1)

    def test_offset_face_within_tolerance_is_a_systematic_finding_and_a_crease_shift(self):
        moved = box([0, 0, 0], [20.6, 20, 20], 4)
        result = compare_meshes(self.model(moved), self.reference, 1.0, spacing_mm=.5)
        self.assertEqual(result['cluster_counts']['MODEL_OUTSIDE_REFERENCE'], 0)
        kinds = {item['kind'] for item in result['findings']}
        self.assertIn('SUBTOL_SYSTEMATIC', kinds)
        offset = next(item for item in result['findings'] if item['kind'] == 'SUBTOL_SYSTEMATIC')
        self.assertAlmostEqual(abs(offset['mean_signed_mm']), .6, delta=.1)
        # Only the four edges of the moved face shift; they do by the offset.
        self.assertGreater(result['creases']['p95_shift_mm'], .5)
        self.assertIn('CREASE_SHIFT', kinds)

    def test_turned_face_is_an_orientation_finding(self):
        # Turn the +X face about the line z = 10: x grows with z by tan(6 deg); within 1 mm everywhere.
        turned = self.reference.copy()
        side = turned[..., 0] > 19.9
        turned[..., 0] = np.where(side, 20 + (turned[..., 2] - 10) * math.tan(math.radians(6)), turned[..., 0])
        result = compare_meshes(self.model(turned), self.reference, 2.0, spacing_mm=.5, normal_threshold_deg=3)
        self.assertEqual(result['cluster_counts']['MODEL_OUTSIDE_REFERENCE'], 0)
        self.assertGreater(result['normal']['share_gt_threshold'], .1)
        finding = next(item for item in result['findings'] if item['kind'] == 'ORIENTATION')
        self.assertAlmostEqual(finding['mean_angle_deg'], 6, delta=1.5)
        self.assertIn('about', finding['hint'])

    def test_accept_zone_leaves_max_and_clusters_and_is_measured(self):
        bumped = box([0, 0, 0], [24, 20, 20], 4)
        accept = [{'bbox': [[19, -1, -1], [25, 21, 21]], 'max_mm': 5, 'reason': 'joint'}]
        result = compare_meshes(self.model(bumped), self.reference, .3, spacing_mm=.5, accept=accept)
        self.assertEqual(result['accepted'][0]['reason'], 'joint')
        self.assertTrue(result['accepted'][0]['passed'])
        self.assertLess(result['model_to_reference']['max_mm'], 3)

    def test_deviation_field_delta_names_the_region_that_improved(self):
        bad = compare_meshes(self.model(box([0, 0, 0], [21.5, 20, 20], 4)), self.reference, 1.0, spacing_mm=.5)
        good = compare_meshes(self.model(self.reference.copy()), self.reference, 1.0, spacing_mm=.5)
        delta = features.field_delta(bad['_field'], good['_field'], distance_step_mm=.2, angle_step_deg=3)
        self.assertTrue(delta['improved'])
        self.assertGreater(delta['improved'][0]['center_mm'][0], 15)


class Generality(unittest.TestCase):
    """The shape checks are not tuned to one part size or one mesh density."""

    @staticmethod
    def model(triangles):
        return {'triangles': triangles, 'body': np.zeros(len(triangles), int), 'bodies': ['Body']}

    def test_detail_scale_is_one_for_mid_sizes_and_proportional_outside(self):
        self.assertEqual(features.detail_scale(100), 1.)
        self.assertAlmostEqual(features.detail_scale(10), .25)
        self.assertAlmostEqual(features.detail_scale(1600), 10.)

    def test_a_turned_face_is_found_on_a_small_and_a_large_part(self):
        for size in (.1, 1., 10.):
            with self.subTest(size=size):
                reference = box([0, 0, 0], [20, 20, 20], 4) * size
                turned = reference.copy()
                side = turned[..., 0] > 19.9 * size
                turned[..., 0] = np.where(side, 20 * size + (turned[..., 2] - 10 * size) *
                                          math.tan(math.radians(6)), turned[..., 0])
                result = compare_meshes(self.model(turned), reference, 2. * size, normal_threshold_deg=3)
                finding = next(item for item in result['findings'] if item['kind'] == 'ORIENTATION')
                self.assertAlmostEqual(finding['mean_angle_deg'], 6, delta=1.5)
                self.assertEqual(result['cluster_counts']['MODEL_OUTSIDE_REFERENCE'], 0)

    def test_coarse_reference_of_a_smooth_part_is_not_a_turned_face(self):
        # 36 facets around (10 degrees between neighbours) against a smooth model of the same cylinder.
        reference = np.asarray(trimesh.creation.cylinder(radius=10, height=30, sections=36).triangles, float)
        smooth = np.asarray(trimesh.creation.cylinder(radius=10, height=30, sections=256).triangles, float)
        result = compare_meshes(self.model(smooth), reference, .5, normal_threshold_deg=4)
        kinds = {item['kind'] for item in result['findings']}
        self.assertNotIn('ORIENTATION', kinds)
        self.assertNotIn('DETAIL_MISMATCH', kinds)
        self.assertLess(result['normal']['p95_deg'], 3)

    def test_probe_defaults_follow_the_zone(self):
        with tempfile.TemporaryDirectory() as directory:
            small = mesh_file(box([0, 0, 0], [4, 4, 4], 3), directory, 'small.stl')
            data = probe_reference(small, 'sections', sections={'axis': 'Y', 'from': 1, 'to': 3})
            self.assertEqual(len(data["stations"]), 11)    # step 0.2 mm on a 4 mm part, not 2 mm
            fit = probe_reference(small, 'fit', zone=[[-.1, -.1, 3.9], [4.1, 4.1, 4.1]], fit=['plane'])
            self.assertLess(fit['fits'][0]['rms_mm'], .01)


class ProbeReference(unittest.TestCase):
    """probe_reference answers numeric questions about the reference itself (C2)."""

    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.mkdtemp()
        # A slab with a 0.5 mm deep recess in its top face.
        outer = trimesh.creation.box(bounds=[[0, 0, 0], [40, 20, 10]])
        pocket = trimesh.creation.box(bounds=[[10, 5, 9.5], [30, 12, 11]])
        try:
            body = outer.difference(pocket)
        except Exception:
            body = None
        cls.slab = None if body is None else mesh_file(np.asarray(body.triangles), cls.directory, 'slab.stl')
        cls.boxed = mesh_file(box([-10, 0, -5], [10, 30, 5], 2), cls.directory, 'box.stl')

    def test_sections_report_corners_and_slopes(self):
        result = probe_reference(self.boxed, 'sections', sections={'axis': 'Y', 'offsets': [10, 20]})
        self.assertEqual(len(result['stations']), 2)
        self.assertEqual(len(result['stations'][0]['creases']), 4)
        self.assertEqual(result['plane_axes'], ['x', 'z'])

    def test_height_map_finds_the_recess(self):
        if self.slab is None:
            self.skipTest('no Boolean engine for the test mesh')
        result = probe_reference(self.slab, 'height_map', zone=[[1, 1, 0], [39, 19, 11]], direction='+Z',
                                 step_mm=.2, threshold_mm=.2)
        recess = next(item for item in result['features'] if item['kind'] == 'RECESS')
        self.assertAlmostEqual(recess['depth_mm'], .5, delta=.05)
        self.assertAlmostEqual(recess['size_mm'][0], 20, delta=.5)
        self.assertAlmostEqual(recess['size_mm'][1], 7, delta=.5)

    def test_fit_prefers_the_simplest_primitive(self):
        result = probe_reference(self.boxed, 'fit', zone=[[-9, 1, 4.9], [9, 29, 5.1]], fit=['plane', 'cylinder'])
        self.assertEqual(result['best'], 'plane')

    def test_cylinder_fit(self):
        cylinder = trimesh.creation.cylinder(radius=4, height=20, sections=96)
        points = np.asarray(cylinder.triangles_center)
        normals = np.asarray(cylinder.face_normals)
        side = np.abs(normals[:, 2]) < .5
        parameters, residual = fit_primitive(points[side], normals[side], 'cylinder')
        self.assertAlmostEqual(parameters['radius'], 4, delta=.05)
        self.assertGreater(abs(parameters['axis'][2]), .999)

    def test_components_and_symmetry(self):
        components = probe_reference(self.boxed, 'components')
        self.assertEqual(components['components'], 1)
        symmetry = probe_reference(self.boxed, 'symmetry', axes=['X'])
        self.assertAlmostEqual(symmetry['candidates'][0]['offset_mm'], 0, delta=.05)

    def test_render_writes_an_image(self):
        result = probe_reference(self.boxed, 'render', views=['front'],
                                 cameras=[{'name': 'front_left', 'direction': [.55, -.22, -1]}],
                                 directory=self.directory)
        self.assertEqual(len(result['images']), 2)
        self.assertTrue(all(Path(item['path']).is_file() for item in result['images']))

    def test_height_raster_of_a_tilted_triangle(self):
        triangle = np.array([[[0, 0, 0], [10, 0, 10], [0, 10, 0]]], float)
        heights = rasterize_heights(triangle, 2, 0, 1, 1., (0., 0.), 1., (11, 11))
        self.assertAlmostEqual(heights[0, 5], 5, delta=1e-6)
        self.assertTrue(np.isnan(heights[10, 10]))


class ShapeLanguage(unittest.TestCase):
    """copy, split, appearance, while and the math functions of the program sandbox (M7, H1)."""

    def test_copy_clones_the_whole_recipe_under_new_names(self):
        program = run_program(
            "a = model.rounded_prism('A', 10, 10, 10, 1)\n"
            "b = model.tube('B', [(0, 0, -8), (0, 0, 8)], 2)\n"
            "c = model.combine('C', [a, b], operation='difference')\n"
            "d = model.copy('D', c)\n"
            "model.combine('E', [c, model.place('F', [d], frame=model.frame(origin=(20, 0, 0)))])\n")
        ids = [node['id'] for node in program['nodes']]
        self.assertIn('D', ids)
        self.assertIn('D_A', ids)
        self.assertIn('D_B', ids)
        clone = next(node for node in program['nodes'] if node['id'] == 'D')
        self.assertEqual(clone['geometry']['seeds'], ['D_A', 'D_B'])

    def test_split_gives_inside_and_rest(self):
        program = run_program(
            "body = model.rounded_prism('Body', 40, 20, 10, 2)\n"
            "cut = model.rounded_prism('Cut', 10, 8, 20, 1, center=(5, 0, 0))\n"
            "outer = model.rounded_prism('Outer', 10.4, 8.4, 20, 1.2, center=(5, 0, 0))\n"
            "model.split('Plate', 'Shell', body, cut, outer_cutter=outer)\n")
        nodes = {node['id']: node for node in program['nodes']}
        self.assertEqual(nodes['Plate']['geometry']['operation'], 'intersection')
        self.assertEqual(nodes['Shell']['geometry']['seeds'], ['Body', 'Outer'])

    def test_appearance_rules_are_outside_the_hash(self):
        base = "a = model.dome('A', 8, 6)\n"
        plain = run_program(base)
        painted = run_program(base + "model.appearance(a, '#4e7db6', surface_kind='sphere')\n")
        self.assertEqual(plain['program_hash'], painted['program_hash'])
        self.assertEqual(painted['appearances'][0], {'component': 'A', 'rgb': [78, 125, 182], 'surface_kind': 'sphere'})
        with self.assertRaises(ProgramError):
            run_program(base + "model.appearance('Missing', (1, 2, 3))\n")

    def test_while_loops_and_new_builtins_and_math(self):
        program = run_program(
            "n = 0\nsizes = []\nwhile n < 3:\n    sizes.append(4 + n)\n    n += 1\n"
            "sizes = sorted(reversed(sizes))\nassert any(s > 5 for s in sizes) and all(isinstance(s, int) for s in sizes)\n"
            "angle = atan2(1, 1)\nH = model.parameter('H', 30)\nt = tan(radians(45)) * H\n"
            "model.rounded_prism('P', hypot(3, 4) * 2, 6, 4, 0)\n"
            "model.dome('D', 5, 4, center=(0, t * 0 + 10, 0))\n")
        self.assertEqual(len(program['nodes']), 2)
        with self.assertRaises(ProgramError) as raised:
            run_program("H = model.parameter('H', 30)\nx = atan2(H, 1)\nmodel.dome('D', 5, 4)\n")
        self.assertEqual(raised.exception.code, 'SYMBOLIC_FUNCTION')
        self.assertEqual(raised.exception.details.get('line'), 2)

    def test_endless_while_stops_at_the_step_budget(self):
        with self.assertRaises(ProgramError) as raised:
            run_program("while True:\n    pass\n")
        self.assertEqual(raised.exception.code, 'PROGRAM_LIMIT')

    def test_private_name_message_explains_the_rule(self):
        with self.assertRaises(ProgramError) as raised:
            run_program("_tmp = 1\n")
        self.assertIn('reserved', str(raised.exception))


class DraftPredictions(unittest.TestCase):
    """Native failures predicted by the draft: disconnected unions, oversized fillets (H2)."""

    def test_disconnected_union_is_predicted(self):
        from solidworks_mcp.shape_checks import union_connectivity
        from solidworks_mcp.shape_draft import draft_components
        program = run_program(
            "a = model.rounded_prism('A', 10, 10, 10, 0)\n"
            "b = model.rounded_prism('B', 10, 10, 10, 0, center=(30, 0, 0))\n"
            "model.combine('AB', [a, b])\n")
        warning, = union_connectivity(program, draft_components(program))
        self.assertEqual(warning['code'], 'UNION_DISCONNECTED_PREDICTED')
        self.assertEqual(warning['predicted_pieces'], 2)
        self.assertAlmostEqual(warning['gaps'][0]['box_gap_mm'], 20, delta=.01)

    def test_touching_union_is_not_reported(self):
        from solidworks_mcp.shape_checks import union_connectivity
        from solidworks_mcp.shape_draft import draft_components
        program = run_program(
            "a = model.rounded_prism('A', 10, 10, 10, 0)\n"
            "b = model.rounded_prism('B', 10, 10, 10, 0, center=(9, 0, 0))\n"
            "model.combine('AB', [a, b])\n")
        self.assertEqual(union_connectivity(program, draft_components(program)), [])

    def test_fillet_larger_than_half_the_plate_is_certain_to_fail(self):
        from solidworks_mcp.shape_checks import edge_feature_room
        from solidworks_mcp.shape_draft import draft_components
        program = run_program("p = model.rounded_prism('P', 30, 30, 2, 0)\nmodel.fillet('R', p, 1.2)\n")
        warning = next(w for w in edge_feature_room(program, draft_components(program))
                       if w['code'] == 'FILLET_EXCEEDS_GEOMETRY')
        self.assertEqual(warning['certainty'], 'certain')
        loop = run_program("p = model.rounded_prism('P', 30, 30, 2, 0)\n"
                           "model.fillet('R', p, 1.2, edges={'planar_loop': {'axis': 'Z', 'side': 'max'}})\n")
        self.assertFalse([w for w in edge_feature_room(loop, draft_components(loop))
                          if w['code'] == 'FILLET_EXCEEDS_GEOMETRY'])

    def test_a_full_round_is_not_called_impossible(self):
        # Two round parts of a real model (28.12.2026): half the thickness on every edge, and both are built.
        from solidworks_mcp.shape_checks import edge_feature_room
        from solidworks_mcp.shape_draft import draft_components
        for body, size in (("model.tube('P', [(3.1, 0, 0), (11.9, 0, 0)], 18.4)", '4.4'),
                           ("model.rounded_prism('P', 90, 60, 4.2, 8, axis='X')", '4.2 / 2')):
            for bigger, codes in (('', []), (' + .01', ['FILLET_EXCEEDS_GEOMETRY'])):
                program = run_program(f"p = {body}\nmodel.fillet('R', p, {size}{bigger})\n")
                self.assertEqual([w['code'] for w in edge_feature_room(program, draft_components(program))], codes)


    def rooms(self, code):
        from solidworks_mcp.shape_checks import edge_feature_room
        from solidworks_mcp.shape_draft import draft_components
        program = run_program(code)
        return [w for w in edge_feature_room(program, draft_components(program)) if w['certainty'] == 'certain']

    def test_a_loop_is_limited_by_its_flat_face_and_not_by_the_thickness(self):
        # What SolidWorks built and refused in the probes of 28.12.2026, sizes in mm.
        plate, long = ("b = model.rounded_prism('B', 30, 20, 8, 0)\n", "b = model.rounded_prism('B', 60, 10, 8, 0)\n")
        disc = "b = model.tube('B', [(0, 0, -4), (0, 0, 4)], 10)\n"
        ring = (disc.replace("'B'", "'O'").replace('b =', 'o =') + "i = model.tube('I', [(0, 0, -9), (0, 0, 9)], 7)\n"
                "b = model.combine('B', [o, i], operation='difference')\n")
        for body, call, fine, refused in ((plate, 'fillet', 10, 10.5), (plate, 'chamfer', 10, 10.1), (long, 'fillet', 5, 5.5),
                                          (disc, 'fillet', 10, 10.5), (disc, 'chamfer', 10, 10.1), (ring, 'fillet', 4, 11)):
            for size, codes in ((fine, []), (refused, ['FILLET_EXCEEDS_GEOMETRY'])):
                found = self.rooms(body + f"model.{call}('R', b, {size}, edges={{'planar_loop': {{'axis': 'Z', 'side': 'max'}}}})\n")
                self.assertEqual([w['code'] for w in found], codes, (body, call, size))
        self.assertAlmostEqual(found[0]['face_width_mm'], 20, delta=.02)
        self.assertAlmostEqual(found[0]['largest_suggested_mm'], 9.5, delta=.02)

    def test_a_loop_on_sloping_walls(self):
        # The walls turn down by 45 degrees: a fillet takes 0.41 of its radius of the face, a chamfer of one size nothing.
        stump = "b = model.revolve('B', [(0, 12), (8, 4)], axis='Z')\n"
        top = "edges={'planar_loop': {'axis': 'Z', 'side': 'max'}})\n"
        self.assertEqual(self.rooms(stump + "model.fillet('R', b, 5, " + top), [])
        self.assertEqual([w['code'] for w in self.rooms(stump + "model.fillet('R', b, 11, " + top)], ['FILLET_EXCEEDS_GEOMETRY'])
        flat, = self.rooms(stump + "model.chamfer('R', b, 1, " + top)
        self.assertEqual(flat['code'], 'CHAMFER_EDGE_TOO_FLAT')
        self.assertIn('(1, 1)', flat['action'])
        self.assertEqual(self.rooms(stump + "model.chamfer('R', b, (1, 2), " + top), [])
        steeper = "b = model.revolve('B', [(0, 12), (6, 6.965)], axis='Z')\n"
        self.assertEqual(self.rooms(steeper + "model.chamfer('R', b, 1, " + top), [])

    def test_one_flat_edge_among_others_stops_a_chamfer_of_one_size(self):
        # Built or refused by SolidWorks on 29.12.2026: a roof of 30 degrees beside upright walls, bevels of 20 degrees.
        roof = "b = model.prism('B', [(0, 0), (40, 0), (40, 20), (20, 20), (0, 8.453)], 12)\n"
        steep = "b = model.prism('B', [(0, 0), (40, 0), (40, 20), (20, 20), (12, 6.144), (0, 6.144)], 12)\n"
        soft = "b = model.prism('B', [(0, 0), (40, 0), (40, 6), (30, 9.64), (10, 9.64), (0, 6)], 12)\n"
        top = ", edges={'planar_loop': {'axis': 'Y', 'side': 'max'}}"
        for body, edges, turns in ((roof, '', 30), (roof, top, 30), (soft, '', 20), (soft, top, 20), (steep, '', None),
                                   (steep, top, None)):
            found = self.rooms(body + f"model.chamfer('R', b, 1{edges})\n")
            self.assertEqual([w['code'] for w in found], ['CHAMFER_EDGE_TOO_FLAT'] if turns else [], (body, edges))
            if turns:
                self.assertAlmostEqual(found[0]['edge_turns_deg'], turns, delta=.05)
                self.assertIn('(1, 1)', found[0]['action'])
            # The way out that is named: both builds are free of warnings, a fillet too.
            for call in ('chamfer', 'fillet'):
                size = '(1, 1)' if call == 'chamfer' else '1'
                self.assertEqual(self.rooms(body + f"model.{call}('R', b, {size}{edges})\n"), [], (body, edges, call))
        found, = self.rooms(roof + "model.chamfer('R', b, 1)\n")
        self.assertEqual((found['component'], found['near_mm']), ('R', [20, 20, 0]))

    def test_round_faces_and_countersinks_are_no_flat_edges(self):
        rounded = "b = model.rounded_prism('B', 40, 30, 10, 6)\n"
        ball = "b = model.dome('B', 12, 12)\n"
        sunk = ("p = model.rounded_prism('P', 40, 30, 10, 0)\n"
                "h = model.revolve('H', [(-6, 3), (2, 3), (6, 7)], axis='Z')\nb = model.combine('B', [p, h], operation='difference')\n")
        loop = ", edges={'planar_loop': {'axis': 'Z', 'side': 'max'}}"
        for body, edges in ((rounded, ''), (rounded, loop), (ball, ''), (sunk, loop)):
            self.assertEqual(self.rooms(body + f"model.chamfer('R', b, 1{edges})\n"), [], (body, edges))
        # The rim of the countersink itself turns by 45 degrees.
        self.assertEqual([w['code'] for w in self.rooms(sunk + "model.chamfer('R', b, .5)\n")], ['CHAMFER_EDGE_TOO_FLAT'])

    def test_a_flat_edge_between_two_components(self):
        from solidworks_mcp.build_refusals import edge_selection
        from solidworks_mcp.shape_draft import draft_components
        for rise, codes in ((11.547, ['CHAMFER_EDGE_TOO_FLAT']), (30, [])):
            for size in ('1', '(1, 1)'):
                program = run_program(
                    "p = model.prism('P', [(0, 0), (40, 0), (40, 10), (0, 10)], 12)\n"
                    f"w = model.prism('W', [(20, 9), (40, 9), (40, {10 + rise}), (20, 10)], 12)\n"
                    f"b = model.combine('B', [p, w])\nmodel.chamfer('R', b, {size}, edges={{'between': [p, w]}})\n")
                found = edge_selection(program, draft_components(program))
                self.assertEqual([w['code'] for w in found], codes if size == '1' else [], (rise, size))

    def test_inner_edges_have_no_certain_limit(self):
        # An inner corner of a plate 5 mm thick took 30 mm, the neck of two balls of 10 mm took 14 mm.
        corner = ("p = model.prism('P', [(0, 0), (40, 0), (40, 12), (0, 12)], 5)\n"
                  "q = model.prism('Q', [(0, 0), (12, 0), (12, 40), (0, 40)], 5)\nb = model.combine('B', [p, q])\n")
        self.assertEqual(self.rooms(corner + "model.fillet('R', b, 30, edges={'between': ['P', 'Q']})\n"), [])
        balls = ("p = model.ellipsoid('P', (10, 10, 10))\nq = model.ellipsoid('Q', (10, 10, 10), center=(15, 0, 0))\n"
                 "b = model.combine('B', [p, q])\n")
        self.assertEqual(self.rooms(balls + "model.fillet('R', b, 14)\n"), [])


class SlotEdits(unittest.TestCase):
    """A native slot is rebuilt when its sizes change, not resized in place (M6)."""

    def test_slot_size_change_rebuilds_the_component(self):
        from solidworks_mcp.shape_equations import plan_recipes
        from solidworks_mcp.shape_reconcile import reconcile_plan
        source = ("W = model.parameter('W', 21.8)\n"
                  "model.rounded_prism('Slot', {width}, 40.8, 8.3, {radius})\n"
                  "model.rounded_prism('Other', 10, 10, 10, 1, center=(30, 0, 0))\n")
        old = run_program(source.format(width='W', radius='W / 2'))
        new = run_program(source.format(width='W + 2', radius='(W + 2) / 2'))
        dims = {'W': 'D1@ShapeParameters'}
        before, after = plan_recipes(old, dims), plan_recipes(new, dims)
        self.assertNotIn('Slot', reconcile_plan(before, after)['build'])
        plan = reconcile_plan(before, after, rebuild_native_shapes=True)
        self.assertIn('Slot', plan['build'])
        self.assertIn('Other', plan['preserve'])


class Appearance(unittest.TestCase):
    """Guarded colour writes and colour rules (H1, M8)."""

    def test_material_assignments_are_routed_through_the_guard(self):
        from solidworks_mcp.automation.appearance import guard_material_writes
        calls = []
        code = "face.MaterialPropertyValues = (0.1, 0.2, 0.3, 1, 1, .45, .35, 0, 0)\nother = 5\n"
        compiled, count = guard_material_writes(code)
        self.assertEqual(count, 1)
        scope = {'face': object(), 'set_material_values': lambda *args: calls.append(args)}
        exec(compiled, scope)
        self.assertEqual(calls[0][2], 'MaterialPropertyValues')
        self.assertEqual(scope['other'], 5)

    def test_colours_and_rules(self):
        from solidworks_mcp.automation.appearance import hex_color, material_values, rgb_unit, validate_rules
        self.assertEqual(hex_color([78, 125, 182]), '#4e7db6')
        self.assertEqual(rgb_unit('#ffffff'), (1.0, 1.0, 1.0))
        self.assertEqual(material_values((255, 0, 0), .5)[:3], [1.0, 0.0, 0.0])
        self.assertEqual(material_values((255, 0, 0), .5)[7], .5)
        rules = validate_rules([{'component': 'Torso', 'rgb': [46, 48, 52], 'surface_kind': 'cylinder'}])
        self.assertEqual(rules[0]['rgb'], '#2e3034')
        with self.assertRaises(ProgramError):
            validate_rules([{'component': 'Torso'}])

    def test_3mf_objects_take_the_body_names(self):
        from solidworks_mcp.automation.export_options import rename_3mf_objects
        directory = tempfile.mkdtemp()
        path = Path(directory) / 'model.3mf'
        model = ('<?xml version="1.0"?><model unit="millimeter"><resources>'
                 '<object id="1" name="body1" type="model"><mesh><vertices>'
                 '<vertex x="0" y="0" z="0"/><vertex x="10" y="5" z="2"/></vertices></mesh></object>'
                 '<object id="2" name="body2" type="model"><mesh><vertices>'
                 '<vertex x="20" y="0" z="0"/><vertex x="30" y="5" z="2"/></vertices></mesh></object>'
                 '</resources></model>')
        with zipfile.ZipFile(path, 'w') as archive:
            archive.writestr('3D/3dmodel.model', model)
            archive.writestr('[Content_Types].xml', '<Types/>')
        report = rename_3mf_objects(path, {'Right': {'min': [20, 0, 0], 'max': [30, 5, 2]},
                                           'Left': {'min': [0, 0, 0], 'max': [10, 5, 2]}})
        self.assertEqual(report['renamed'], 2)
        with zipfile.ZipFile(path) as archive:
            text = archive.read('3D/3dmodel.model').decode()
        self.assertIn('name="Left"', text)
        self.assertIn('name="Right"', text)


class LocalFits(unittest.TestCase):
    """Pin and hole fits from analytic cylinders; duplicate facet cleanup (M2, M5)."""

    def test_coaxial_pin_and_hole(self):
        from solidworks_mcp.automation.fit_checks import coaxial_fits
        axis = np.array([0., 1., 0.])
        pin = [{'kind': 'cylinder', 'index': 3, 'origin': np.zeros(3), 'axis': axis, 'radius': 1.4, 'convex': True,
                'box': (np.array([-1.4, 0, -1.4]), np.array([1.4, 6, 1.4]))},
               {'kind': 'plane', 'index': 4, 'normal': axis, 'point': np.array([0, 6, 0.]),
                'box': (np.array([-1.4, 6, -1.4]), np.array([1.4, 6, 1.4]))}]
        hole = [{'kind': 'cylinder', 'index': 7, 'origin': np.array([0.05, 2, 0]), 'axis': -axis, 'radius': 1.6,
                 'convex': False, 'box': (np.array([-1.6, -1, -1.6]), np.array([1.6, 7, 1.6]))},
                {'kind': 'plane', 'index': 8, 'normal': -axis, 'point': np.array([0, 6.3, 0.]),
                 'box': (np.array([-1.6, 6.3, -1.6]), np.array([1.6, 6.3, 1.6]))}]
        fit, = coaxial_fits(pin, hole)
        self.assertAlmostEqual(fit['radial_clearance_mm'], .2, places=6)
        self.assertAlmostEqual(fit['coaxiality_mm'], .05, places=6)
        self.assertAlmostEqual(fit['end_gaps'][0]['gap_mm'], .3, places=6)

    def test_duplicate_facets(self):
        from solidworks_mcp.mesh_cleanup import duplicate_facets
        faces = np.array([[0, 1, 2], [0, 2, 1], [3, 4, 5], [4, 5, 3], [6, 7, 8]])
        drop = duplicate_facets(faces, np.ones(len(faces), bool))
        self.assertEqual(drop.tolist(), [True, True, False, True, False])

    def test_point_beside_an_edge_takes_the_side_of_the_face_it_faces(self):
        # Measured on a pin in a hole (SOLIDWORKS 2026): a point in the gap just below the top face
        # was reported 0.3 mm inside the plate, by the top face whose edge was as near as the wall.
        from solidworks_mcp.mesh_compare import Surface
        plate = trimesh.creation.box(extents=[20, 20, 8]).difference(
            trimesh.creation.cylinder(radius=3.3, height=12, sections=48))
        surface = Surface(np.asarray(plate.triangles, float), .12)
        signed, _ = surface.signed_distance(np.array([[3.0, 0., 4 - .035], [0., 3.0, 4 - .02]]))
        self.assertTrue(np.all(signed > .25), signed)

    def test_chord_error_of_a_cylinder_and_contact_of_two_faces(self):
        from solidworks_mcp.automation.fit_checks import near_places, sagitta
        cylinder = np.asarray(trimesh.creation.cylinder(radius=3, height=8, sections=24).triangles, float)
        radial = cylinder.copy()
        radial[..., 2] = 0
        normals = radial / np.maximum(np.linalg.norm(radial, axis=2, keepdims=True), 1e-12)
        wall = np.abs(np.cross(cylinder[:, 1] - cylinder[:, 0], cylinder[:, 2] - cylinder[:, 0])[:, 2]) < 1e-9
        self.assertAlmostEqual(sagitta(cylinder[wall], normals[wall]).max(), 3 * (1 - math.cos(math.pi / 24)), places=3)
        # A block resting on a plate: contact, not an overlap.
        plate, block = box([0, 0, 0], [20, 8, 20], 2), box([5, 8, 5], [9, 12, 9], 2)
        places, best = near_places(block, plate, threshold_mm=1.)
        self.assertEqual(best['state'], 'contact')
        self.assertEqual(places[0]['min_distance_mm'], 0.)


class ServerSurface(unittest.TestCase):
    """Flat schemas, argument repair, short RUNNING answers, long waits for Claude Code (H4, H5, M1, L2)."""

    def test_shape_tool_schemas_have_no_nested_unions(self):
        from solidworks_mcp.shape_tools import SHAPE_TOOLS
        for tool in SHAPE_TOOLS:
            text = json.dumps(tool.inputSchema)
            self.assertNotIn('oneOf', text, tool.name)
            self.assertNotIn('anyOf', text, tool.name)

    def test_arguments_sent_as_json_text_are_repaired(self):
        from solidworks_mcp import server
        schema = {'properties': {'observe_views': {'type': 'array'}, 'observe': {'type': 'boolean'},
                                 'tolerance_mm': {'type': 'number'}, 'code': {'type': 'string'}}}
        fixed, coerced = server._coerce_arguments('execute_model_code', schema, {
            'observe_views': '["front"]', 'observe': 'false', 'tolerance_mm': '0.5', 'code': '[1]'})
        self.assertEqual(fixed['observe_views'], ['front'])
        self.assertIs(fixed['observe'], False)
        self.assertEqual(fixed['tolerance_mm'], .5)
        self.assertEqual(fixed['code'], '[1]')
        self.assertEqual(sorted(coerced), ['observe', 'observe_views', 'tolerance_mm'])

    def test_legacy_call_shapes_map_onto_the_flat_schemas(self):
        from solidworks_mcp import server
        legacy = server._legacy_shapes('execute_model_code', {'observe': ['front', {'name': 'c', 'direction': [0, 0, -1]}],
                                                              'accept_warnings': ['W1']})
        self.assertEqual(legacy['observe_views'], ['front'])
        self.assertEqual(legacy['observe_cameras'][0]['name'], 'c')
        self.assertEqual(legacy['accept_warnings'], [{'warning_id': 'W1'}])
        self.assertEqual(server._legacy_shapes('inspect_model', {'printability': True})['printability'], {})
        zones = server._legacy_shapes('compare_mesh', {'include': [[[0, 0, 0], [1, 1, 1]]]})
        self.assertEqual(zones['include'], [{'bbox': [[0, 0, 0], [1, 1, 1]]}])

    def test_running_answer_is_short(self):
        from solidworks_mcp.automation.sta_executor import Operation, running
        from concurrent.futures import Future
        op = Operation('execute_model_code', {}, lambda: None, 60)
        op.status, op.stage = 'RUNNING', 'native_create'
        op.progress = {'phase': 'native_create', 'completed': 25, 'total': 185, 'unit': 'components',
                       'updated_at': 1., 'started_at': 0., 'last_advance_at': 1., 'cpu_seconds': 2372.6,
                       'component': 'HeadVentAL'}
        text = json.dumps(running(op), separators=(',', ':'))
        self.assertLess(len(text), 420, text)
        self.assertEqual(running(op)['data']['next'], 'wait_operation')

    def test_claude_code_waits_long_and_the_desktop_bridge_does_not(self):
        from solidworks_mcp import server
        with patch.object(server, '_client_name', return_value='claude-code'):
            self.assertTrue(server._long_waits())
            self.assertGreaterEqual(server._default_wait(), 300)
        with patch.object(server, '_client_name', return_value='local-agent-mode-solidworks'):
            self.assertFalse(server._long_waits())
            self.assertLess(server._wait_limit(), 180)
            self.assertIn('Claude Code', server._client_transport()['note'])

    def test_expert_catalog_finds_colour_tools(self):
        from solidworks_mcp import server
        found = server._resolve_expert({'action': 'list', 'query': 'colour'})
        names = {tool['name'] for tool in found['data']['tools']}
        self.assertTrue({'set_body_color', 'set_face_colors'} <= names)
        saving = {tool['name'] for tool in server._resolve_expert({'action': 'list', 'query': 'save'})['data']['tools']}
        self.assertIn('export_file', saving)

    def test_probe_reference_is_com_free_without_a_part(self):
        from solidworks_mcp import server
        self.assertTrue(server._is_com_free('probe_reference', {'mode': 'sections'}))
        self.assertFalse(server._is_com_free('probe_reference', {'mode': 'render', 'document_path': 'C:/a.SLDPRT'}))
        self.assertNotIn('probe_reference', server.MUTATING_TOOLS)

    def test_cheatsheet_is_small(self):
        from solidworks_mcp.automation.shape_service import cheatsheet
        # 6.46.0rc58: the specialised constructors (pipe, helix, ...) are named in one line, without arguments.
        # 6.46.0rc66: model.folder joined that line (3700 bytes then).
        self.assertLess(len(json.dumps(cheatsheet())), 3750)


class CompactAnswers(unittest.TestCase):
    """Only what was asked comes back (H4)."""

    def test_inspection_with_only_body_pairs_lists_no_bodies(self):
        from solidworks_mcp.shape_responses import compact_inspection
        bodies = [{'name': f'B{i}', 'bbox': {'min': [0, 0, 0], 'max': [1, 1, 1]}, 'volume': 1., 'face_count': 6,
                   'surface_types': {'plane': 6}, 'components': [{'name': f'B{i}', 'id': 'x'}],
                   'bbox_method': 'GetExtremePoint+tessellation'} for i in range(18)]
        data = {'bodies': bodies, 'body_pairs': [{'id': 'p', 'relation': 'SEPARATED', 'clearance_mm': .2}],
                'sections': [], 'revision': 'r'}
        compact = compact_inspection(data, {})
        self.assertEqual(compact['bodies'], [])
        self.assertEqual(compact['body_count'], 18)
        self.assertLess(len(json.dumps(compact)), 2048)
        chosen = compact_inspection(data, {'bodies': ['B3']})
        self.assertEqual([b['name'] for b in chosen['bodies']], ['B3'])

    def test_printability_lists_failing_walls_in_full_only(self):
        from solidworks_mcp.shape_responses import compact_printability
        facts = {'support': {'stable': True}, 'min_wall_mm': 1.2, 'walls_passed': False,
                 'walls': [{'body': 'A', 'passed': True, 'min_thickness_mm': 3},
                           {'body': 'B', 'passed': False, 'min_thickness_mm': .4,
                            'thin_spots': [{'at_mm': [0, 0, 0], 'thickness_mm': .4, 'area_mm2': 3}] * 5}]}
        compact = compact_printability(facts)
        self.assertEqual(compact['bodies_passed'], ['A'])
        self.assertEqual(len(compact['walls'][0]['thin_spots']), 3)
        self.assertEqual(compact['walls'][0]['thin_spot_count'], 5)


if __name__ == '__main__':
    unittest.main()
