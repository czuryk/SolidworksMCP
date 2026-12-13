"""Offline tests of the fixes from a test run (tasks 1-12 of its fix list)."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from solidworks_mcp import server
from solidworks_mcp.automation import delivery_check, request_execution
from solidworks_mcp.automation.shape_service import body_changes, skin_warnings
from solidworks_mcp.automation.shape_working_view import changed_components
from solidworks_mcp.error_actions import recovery_actions
from solidworks_mcp.mesh_compare import (compare_meshes, fit_translation, load_reference, section_compare,
                                         transform_matrix)
from solidworks_mcp.shape_draft import draft_components, draft_extents
from solidworks_mcp.shape_program import ProgramError, run_program


def box(low, high):
    (x0, y0, z0), (x1, y1, z1) = low, high
    p = [(x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0), (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1)]
    quads = [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (2, 3, 7, 6), (1, 2, 6, 5), (0, 4, 7, 3)]
    return np.array([[p[a], p[b], p[c]] for q in quads for a, b, c in ((q[0], q[1], q[2]), (q[0], q[2], q[3]))], float)


def subdivided(triangles, times=3):
    """Split every triangle into four, times times: a fine mesh of the same surface."""
    for _ in range(times):
        a, b, c = triangles[:, 0], triangles[:, 1], triangles[:, 2]
        ab, bc, ca = (a + b) / 2, (b + c) / 2, (c + a) / 2
        triangles = np.concatenate([np.stack(t, axis=1) for t in ((a, ab, ca), (ab, b, bc), (ca, bc, c), (ab, bc, ca))])
    return triangles


class ProgramErrorTests(unittest.TestCase):
    def test_section_order_names_component_station_and_line(self):
        code = 'def leg():\n    return model.revolve("HipTop", [(38, 5), (40.3, 6), (40.2, 8)])\nleg()\n'
        with self.assertRaises(ProgramError) as raised:
            run_program(code)
        error = raised.exception
        self.assertEqual(error.code, 'SECTION_ORDER')
        self.assertEqual((error.details['component'], error.details['station'], error.details['line'],
                          error.details['call_line']), ('HipTop', 3, 2, 3))
        self.assertEqual((error.details['value'], error.details['previous']), (40.2, 40.3))
        self.assertEqual(error.fix, 'code')
        actions = recovery_actions('SECTION_ORDER', 'execute_model_code', {}, error.details)
        self.assertIn('closed=True', actions[0]['why'])

    def test_a_vertical_step_is_allowed_and_repeats_are_not(self):
        program = run_program('model.revolve("Step", [(0, 5), (10, 5), (10, 8), (20, 8)])')
        extents = draft_extents(program)
        self.assertEqual(extents['bodies']['Step'], [-8.0, 0.0, -8.0, 8.0, 20.0, 8.0])
        self.assertAlmostEqual(draft_components(program)['Step']['solid'].volume(),
                               np.pi * (25 * 10 + 64 * 10), delta=12)
        for bad in ('[(0, 5), (10, 5), (10, 5), (20, 8)]', '[(0, 5), (10, 5), (10, 8), (10, 6), (20, 6)]'):
            with self.assertRaises(ProgramError) as raised:
                run_program(f'model.revolve("Bad", {bad})')
            self.assertEqual(raised.exception.code, 'INVALID_PROFILE')

    def test_a_crossed_outline_names_the_segments_and_the_point(self):
        with self.assertRaises(ProgramError) as raised:
            run_program('model.prism("TopBridges", [(0, 0), (10, 0), (0, 10), (12, 12)], 4, axis="Y", '
                        'center=(1, 150, 2))')
        details = raised.exception.details
        self.assertEqual(details['segments'], [2, 4])
        self.assertEqual(details['at'], [6.0, 7.0])           # Model x and z: the centre is added.
        self.assertEqual(details['plane_axes'], ['x', 'z'])
        self.assertIn('segments 2 and 4 cross', str(raised.exception))

    def test_python_errors_name_their_line(self):
        with self.assertRaises(ProgramError) as raised:
            run_program('x = 1\nmodel.revolv("T", [(0, 5), (10, 5)])\n')
        self.assertEqual((raised.exception.code, raised.exception.details['line']), ('PROGRAM_EXCEPTION', 2))
        with self.assertRaises(ProgramError) as raised:
            run_program('model.revolve("T", [(0, 5)\n')
        self.assertEqual(raised.exception.code, 'PROGRAM_SYNTAX')

    def test_the_domain_code_is_the_top_level_error(self):
        result = server.sw_automation._error('SECTION_ORDER', 'Heights', stage='shape_program', fix='code')
        self.assertEqual((result['error_name'], result['error_code']), ('SECTION_ORDER', -1))
        self.assertTrue(result['data']['error']['recoverable'])
        self.assertIn('Error Code: SECTION_ORDER', server.format_result(result))
        legacy = {'success': False, 'message': 'x', 'error_code': 103, 'error_name': 'swFeatureError'}
        self.assertIn('Error Code: 103 (swFeatureError)', server.format_result(legacy))
        state = server.sw_automation._error('DOCUMENT_DIRTY', 'Save')
        self.assertEqual(state['data']['error']['fix'], 'state')


class PanelTests(unittest.TestCase):
    FRAME = ("model.surface_panel('Frame', radius=35.5, angles=(-20, 20), heights=(60, 80), "
             "depth=0.35, outline='frame', line_width=0.6)")

    def test_a_frame_is_one_node_with_the_exact_outline_minus_opening(self):
        program = run_program(self.FRAME)
        self.assertEqual([(node['id'], node['kind']) for node in program['nodes']], [('Frame', 'surface_panel')])
        drafted = draft_components(program)
        self.assertEqual(list(draft_extents(program, drafted)['bodies']), ['Frame'])
        solid = drafted['Frame']['solid']
        box = solid.bounding_box()
        self.assertAlmostEqual(box[1], 59.7, places=6)
        self.assertAlmostEqual(box[4], 80.3, places=6)
        self.assertAlmostEqual(box[3], 36.5 * np.sin(np.radians(20) + .3 / 35.5), places=4)
        # The outline sector minus the opening; both lie between radii 35.15 and 36.5 there.
        band = 36.5 ** 2 - 35.15 ** 2
        exact = ((np.radians(40) + .6 / 35.5) / 2 * band * 20.6 -
                 (np.radians(40) - .6 / 35.5) / 2 * band * 19.4)
        self.assertAlmostEqual(solid.volume(), exact, delta=exact * 2e-4)
        from solidworks_mcp.shape_responses import compact_analysis
        self.assertEqual(compact_analysis(program)['components'], ['Frame'])

    def test_pieces_and_solid_agree_about_every_axis(self):
        from solidworks_mcp.shape_draft import _bounds
        exact = np.radians(40) / 2 * (21 ** 2 - 19.5 ** 2) * 10
        centres = {}
        for axis in 'XYZ':
            program = run_program(f"model.surface_panel('P', radius=20, angles=(30, 70), heights=(5, 15), "
                                  f"depth=0.5, axis='{axis}', origin=(1, 2, 3))")
            item = draft_components(program)['P']
            box = np.asarray(item['solid'].bounding_box())
            low, high = _bounds(item['pieces'])
            np.testing.assert_allclose(box, np.concatenate([low, high]), atol=1e-6)
            self.assertAlmostEqual(item['solid'].volume(), exact, delta=exact * 1e-4)
            centres[axis] = (box[:3] + box[3:]) / 2 - (1, 2, 3)
        # Angles turn right-handed from +Z (Y axis), +Y (X axis) and +X (Z axis); heights run along the axis.
        self.assertTrue(centres['Y'][0] > 0 and centres['Y'][2] > 0 and abs(centres['Y'][1] - 10) < 1e-6)
        self.assertTrue(centres['X'][1] > 0 and centres['X'][2] > 0 and abs(centres['X'][0] - 10) < 1e-6)
        self.assertTrue(centres['Z'][0] > 0 and centres['Z'][1] > 0 and abs(centres['Z'][2] - 10) < 1e-6)

    def test_a_sphere_panel_is_the_band_between_two_spheres(self):
        program = run_program("model.surface_panel('S', radius=34.4, angles=(-15, 15), heights=(10, 20), "
                              "depth=0.4, host='sphere', origin=(0, 120, 0))")
        solid = draft_components(program)['S']['solid']
        exact = np.radians(30) / 2 * (35.4 ** 2 - 34 ** 2) * 10
        self.assertAlmostEqual(solid.volume(), exact, delta=exact * 1e-3)
        self.assertAlmostEqual(solid.bounding_box()[1], 130, places=6)
        with self.assertRaises(ProgramError) as raised:
            run_program("model.surface_panel('P', radius=30, angles=(0, 20), heights=(30, 40), depth=.3, host='sphere')")
        self.assertIn('leave the sphere band', str(raised.exception))

    def test_the_native_recipe_is_one_sweep_per_sector_without_dimensions(self):
        from solidworks_mcp.shape_equations import plan_recipes, topology

        def plan(code):
            program = run_program(code)
            return plan_recipes(program, {k: '"' + k + '"' for k in program['parameters']})

        frame, = plan(self.FRAME)
        self.assertEqual([(s['name'], s['mode'], s['role'], len(s['curves'])) for s in frame['sketches']],
                         [('Frame_Path1', '3d', 'path', 1), ('Frame_Profile1', '3d', 'profile', 4),
                          ('Frame_Path2', '3d', 'path', 1), ('Frame_Profile2', '3d', 'profile', 4)])
        self.assertEqual([s['feature'] for s in frame['panel']['sweeps']], ['Frame_Outer', 'Frame_Opening'])
        self.assertEqual((frame['placement'], frame.get('dimensions')), ({}, None))
        rect, = plan("model.surface_panel('P', radius=20, angles=(30, 70), heights=(5, 15), depth=0.5)")
        self.assertEqual(rect['panel']['sweeps'], [{'path': 'P_Path1', 'profile': 'P_Profile1',
                                                    'feature': 'P', 'body': 'P'}])
        # New angles and heights rewrite the curves of the same sketches: an in-place edit.
        moved, = plan("model.surface_panel('P', radius=20, angles=(35, 80), heights=(6, 18), depth=0.5)")
        self.assertEqual(topology([rect]), topology([moved]))
        self.assertNotEqual(rect['sketches'][0]['curves'], moved['sketches'][0]['curves'])

    def test_the_section_stands_where_the_drawn_path_starts(self):
        import math
        import re
        from solidworks_mcp.shape_equations import plan_recipes

        def point(xyz, t):
            text = [re.sub(r'sqr\(', 'sqrt(', v).replace('^', '**') for v in xyz]
            return np.array([eval(v, {'sqrt': math.sqrt, 'sin': math.sin, 'cos': math.cos, 't': t}) for v in text])

        # A path drawn from 0 degrees would start with a stationary coordinate: it is drawn from 25.
        program = run_program("model.surface_panel('S', radius=34.4, angles=(0, 25), heights=(0, 20), depth=0.4, "
                              "host='sphere', origin=(0, 120, 0))")
        spec, = plan_recipes(program, {})
        path, profile = (s['curves'] for s in spec['sketches'])
        start = point(path[0]['xyz'], 0)
        self.assertAlmostEqual(np.degrees(np.arctan2(start[0], start[2])), 25, places=6)
        ends = [point(curve['xyz'], t) for curve in profile for t in (0, 1)]
        for p in ends:
            self.assertAlmostEqual(np.degrees(np.arctan2(p[0], p[2])), 25, places=6)
            self.assertEqual(sum(np.linalg.norm(p - q) < 1e-9 for q in ends), 2)     # A closed outline.
        radii = sorted(np.linalg.norm(point(curve['xyz'], .4) - (0, 120, 0)) for curve in profile)
        self.assertAlmostEqual(radii[0], 34.0, places=6)
        self.assertAlmostEqual(radii[-1], 35.4, places=6)

    def test_a_raised_rect_panel_and_bad_requests(self):
        program = run_program("model.surface_panel('Plate', radius=20, angles=(80, 100), heights=(0, 10), "
                              "depth=0.5, mode='raise', axis='Z')")
        box_ = draft_extents(program)['bodies']['Plate']
        self.assertAlmostEqual(box_[4], 20.5, delta=.01)          # Raised 0.5 above radius 20 along +Y (90 deg).
        for bad in ("angles=(0, 200), heights=(0, 1), depth=.3", "angles=(0, 20), heights=(1, 0), depth=.3",
                    "angles=(0, 20), heights=(0, 1), depth=.3, corner_radius=1",
                    "angles=(0, 20), heights=(0, 1), depth=.3, outline='frame'"):
            with self.assertRaises(ProgramError):
                run_program(f"model.surface_panel('P', radius=10, {bad})")


class DraftSkinTests(unittest.TestCase):
    def test_a_cutter_that_stops_short_of_a_parallel_face_is_reported(self):
        code = ("foot = model.rounded_prism('Foot', 24.6, 10, 20, 0)\n"
                "window = model.rounded_prism('Window', 1.2, 2, 30, 0, center=(11.6, 0, 0), axis='Y')\n"
                "model.combine('Leg', [foot, window], operation='difference')\n")
        program = run_program(code)
        drafted = draft_components(program)
        warning, = skin_warnings(program, drafted)
        self.assertEqual((warning['code'], warning['component'], warning['body']), ('NEAR_COINCIDENT_CUT', 'Window', 'Leg'))
        self.assertAlmostEqual(warning['gap_mm'], .1, delta=.005)
        self.assertEqual(warning['line'], 2)
        through = run_program(code.replace('1.2, 2, 30', '1.8, 2, 30').replace('11.6', '11.9'))
        self.assertEqual(skin_warnings(through, draft_components(through)), [])


class MeshCompareTests(unittest.TestCase):
    def test_a_missing_bump_and_extra_material_are_clustered(self):
        model = {'triangles': subdivided(box((0, 0, 0), (20, 20, 20)))}
        # The reference has a 4 x 4 x 2 bump on top the model lacks.
        reference = np.vstack([subdivided(box((0, 0, 0), (20, 20, 20))), subdivided(box((8, 20, 8), (12, 22, 12)))])
        result = compare_meshes(model, reference, tolerance_mm=.2, spacing_mm=.3)
        missing = [c for c in result['clusters'] if c['kind'] == 'REFERENCE_NOT_COVERED']
        self.assertTrue(missing)
        self.assertAlmostEqual(missing[0]['center_mm'][0], 10, delta=1)
        self.assertGreater(missing[0]['max_depth_mm'], 1.5)
        # Swapped, the bump is extra material of the model.
        swapped = compare_meshes({'triangles': reference}, subdivided(box((0, 0, 0), (20, 20, 20))), .2, spacing_mm=.3)
        self.assertEqual(swapped['clusters'][0]['kind'], 'MODEL_OUTSIDE_REFERENCE')
        # An exclude box removes it.
        excluded = compare_meshes(model, reference, .2, exclude=[[[7, 19, 7], [13, 23, 13]]], spacing_mm=.3)
        self.assertEqual(excluded['cluster_counts']['REFERENCE_NOT_COVERED'], 0)

    def test_transform_alignment_and_section(self):
        model = subdivided(box((0, 0, 0), (20, 30, 10)), 2)
        with tempfile.TemporaryDirectory() as folder:
            import trimesh
            # The same box as a Z-up STL with its front toward -Y, shifted.
            mesh = trimesh.creation.box(extents=(20, 10, 30))
            mesh.apply_translation((10 + 3, -5, 15))
            path = str(Path(folder) / 'ref.stl')
            mesh.export(path)
            triangles, info = load_reference(path, {'rotate_deg': [-90, 0, 0], 'translate': [-3, 0, 0]})
            self.assertTrue(info['watertight'])
            np.testing.assert_allclose(triangles.reshape(-1, 3).min(axis=0), [0, 0, 0], atol=1e-6)
            np.testing.assert_allclose(triangles.reshape(-1, 3).max(axis=0), [20, 30, 10], atol=1e-6)
            shift, rms = fit_translation(model, triangles + [0.4, -0.3, 0.2])
            np.testing.assert_allclose(shift, [-0.4, 0.3, -0.2], atol=.02)
            section = section_compare(model, triangles, {'axis': 'Y', 'offset_mm': 15}, folder)
            self.assertLess(section['model_to_reference']['max_mm'], .06)
            self.assertTrue(Path(section['images'][0]['path']).is_file())
        np.testing.assert_allclose(transform_matrix({'translate': [1, 2, 3]})[:3, 3], [1, 2, 3])
        with self.assertRaises(ProgramError):
            transform_matrix({'shear': 1})


class ClusterNamingTests(unittest.TestCase):
    def test_placed_and_mirrored_components_are_named_where_the_body_is(self):
        from solidworks_mcp.automation.mesh_reference import nearby_components, world_boxes
        program = run_program("foot = model.rounded_prism('Foot', 4, 2, 4, 0, center=(10, 1, 0))\n"
                              "strut = model.tube('Strut', [(10, 2, 0), (10, 20, 0)], 1)\n"
                              "leg = model.combine('LegSolid', [foot, strut])\n"
                              "right = model.place('LegRight', leg, frame=model.frame(origin=(0, 0, 5)))\n"
                              "model.mirror('LegLeft', [right])\n")
        drafted = draft_components(program)
        boxes = world_boxes(drafted, program['nodes'])
        np.testing.assert_allclose(boxes['Foot']['box'][0], [8, 0, 3], atol=1e-6)      # Moved by the place.
        self.assertEqual(boxes['Foot']['body'], 'LegRight')
        mirrored = boxes['Foot (mirror LegLeft)']
        np.testing.assert_allclose(mirrored['box'][0], [-12, 0, 3], atol=1e-6)
        self.assertEqual(mirrored['body'], 'LegLeft')
        cluster = {'bbox_mm': [[-11, 0.5, 4], [-9, 1.5, 6]], 'center_mm': [-10, 1, 5]}
        named = nearby_components(drafted, cluster, boxes=boxes, body='LegLeft')
        self.assertEqual(named[0]['component'], 'Foot (mirror LegLeft)')


class EditReportTests(unittest.TestCase):
    def test_changed_components_follow_dependents(self):
        before = run_program("w = model.rounded_prism('ArchWindow', 1.8, 1.8, 4.2, 0, center=(11.9, 5.7, 2.5))\n"
                             "row = model.pattern('ArchWindows', [w], count=4, step=(0, 2.7, 0))\n"
                             "left = model.mirror('ArchWindowsL', [w, row])\n"
                             "foot = model.rounded_prism('Foot', 30, 20, 10, 0, center=(0, 10, 2.5))\n"
                             "model.combine('CenterLeg', [foot, w, row, left], operation='difference')\n"
                             "model.dome('Other', 4, 2, center=(40, 0, 0))\n")
        after = run_program(json.dumps(None) and
                            "w = model.rounded_prism('ArchWindow', 1.8, 1.8, 4.2, 0, center=(11.95, 5.7, 2.5))\n"
                            "row = model.pattern('ArchWindows', [w], count=4, step=(0, 2.7, 0))\n"
                            "left = model.mirror('ArchWindowsL', [w, row])\n"
                            "foot = model.rounded_prism('Foot', 30, 20, 10, 0, center=(0, 10, 2.5))\n"
                            "model.combine('CenterLeg', [foot, w, row, left], operation='difference')\n"
                            "model.dome('Other', 4, 2, center=(40, 0, 0))\n")
        self.assertEqual(changed_components(before, after), ['ArchWindow', 'ArchWindows', 'ArchWindowsL', 'CenterLeg'])

    def test_body_changes_report_faces_volume_and_extents(self):
        box_ = {'min': [0, 0, 0], 'max': [1, 1, 1]}
        before = {'CenterLeg': {'face_count': 120, 'bbox': box_, 'volume_mm3': 100.}}
        after = {'CenterLeg': {'face_count': 118, 'bbox': box_, 'volume_mm3': 99.5}}
        change, = body_changes(before, after)
        self.assertEqual((change['face_count'], change['volume_delta_mm3']), ([120, 118], -.5))
        self.assertEqual(body_changes(before, before), [])


class DeliveryCacheTests(unittest.TestCase):
    def test_a_second_check_of_the_same_revision_is_read_from_the_cache(self):
        with tempfile.TemporaryDirectory() as folder:
            part = Path(folder) / 'Part.SLDPRT'
            part.write_bytes(b'part')
            bodies = {'A': SimpleNamespace(name='A'), 'B': SimpleNamespace(name='B')}
            checked = []
            automation = SimpleNamespace(_body_mass_props=lambda body, unit: {'volume_exact': 1., 'surface_area': 6.},
                                         _walk_features=lambda doc, include_sub=True: [])
            box_ = {'min': [0., 0, 0], 'max': [1., 1, 1]}
            extent = {'method': 'GetExtremePoint+tessellation', 'uncertainty_mm': .005, 'disagreements': [],
                      'points': {'min': [[0, 0, 0]] * 3, 'max': [[1, 1, 1]] * 3}}
            with patch('solidworks_mcp.automation.model_inspection.body_extents',
                       side_effect=lambda automation, doc, found: {name: (box_, extent) for name in found}), \
                 patch('solidworks_mcp.automation.model_inspection.kernel_health',
                       side_effect=lambda body: checked.append(body.name) or {'passed': True, 'fault_count': 0}), \
                 patch.object(delivery_check, 'com_get', return_value=6):
                record = {'program': {'program_hash': 'h'}}
                first = delivery_check.delivery_check(automation, None, str(part), record, 'r1', 'Default', bodies)
                second = delivery_check.delivery_check(automation, None, str(part), record, 'r1', 'Default', bodies)
                # An edit: a new revision; unchanged bodies keep the kernel verdict of r1.
                third = delivery_check.delivery_check(automation, None, str(part), record, 'r2', 'Default', bodies)
            self.assertEqual((first['cache'], second['cache'], third['cache']), ('miss', 'hit', 'partial'))
            self.assertEqual(sorted(checked), ['A', 'B'])
            self.assertEqual(third['kernel_reused'], ['A', 'B'])
            self.assertTrue(delivery_check.cache_path(str(part)).is_file())


class DirtyStateTests(unittest.TestCase):
    def test_one_diagnosis_for_a_stale_and_unsaved_part(self):
        with patch.object(request_execution, 'native_state', return_value=('new', None)), \
             patch.object(request_execution, 'unsaved_changes', return_value=('FEATURE_INVENTORY_CHANGED', {})), \
             tempfile.TemporaryDirectory() as folder:
            journal = request_execution.RequestJournal(Path(folder) / 'r.sqlite3')
            arguments = {'mode': 'edit', 'document_path': str(Path(folder) / 'p.SLDPRT'), 'expected_revision': 'old',
                         'patch': [{'old': 'a', 'new': 'b'}]}
            automation = SimpleNamespace(ui_preflight=lambda *a, **k: None)
            result = request_execution.execute_request(automation, 'execute_model_code', arguments,
                                                       lambda: {'success': True}, journal)
        self.assertEqual(result['error_name'], 'STALE_REVISION')
        self.assertTrue(result['data']['document_dirty'])
        self.assertEqual(result['data']['current_revision'], 'new')
        actions = recovery_actions('STALE_REVISION', 'execute_model_code', arguments, result['data'])
        self.assertEqual(actions[0]['arguments']['name'], 'save_document')

    def test_display_only_changes_are_saved_before_the_edit(self):
        states = iter([('rev', None), ('rev', {'saved_file_sha256': 'x'}), ('rev2', {'saved_file_sha256': 'y'})])
        saved = []
        with patch.object(request_execution, 'native_state', side_effect=lambda *_: next(states)), \
             patch.object(request_execution, 'unsaved_changes', return_value=('UNSAVED_DISPLAY_CHANGES',
                                                                              {'inventory': 'INVENTORY_MATCH'})), \
             tempfile.TemporaryDirectory() as folder:
            journal = request_execution.RequestJournal(Path(folder) / 'r.sqlite3')
            arguments = {'mode': 'edit', 'document_path': str(Path(folder) / 'p.SLDPRT'), 'expected_revision': 'rev',
                         'patch': [{'old': 'a', 'new': 'b'}]}
            automation = SimpleNamespace(ui_preflight=lambda *a, **k: None,
                                         save_document=lambda path: saved.append(path) or {'success': True})
            result = request_execution.execute_request(
                automation, 'execute_model_code', arguments,
                lambda: {'success': True, 'data': {'status': 'NATIVE_GEOMETRY_UPDATED', 'timings_ms': {'total': 1}}},
                journal)
        self.assertTrue(result['success'])
        self.assertEqual(result['data']['auto_saved']['reason'], 'UNSAVED_DISPLAY_CHANGES')
        self.assertEqual(len(saved), 1)


if __name__ == '__main__':
    unittest.main()
