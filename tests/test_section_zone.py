"""section_reference zone, COM-free: both sections are cut to the zone
box and the overlay is framed on it. In the car body session zone was not in the schema and the section of one lamp
answered for the whole car."""
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from solidworks_mcp import server
from solidworks_mcp.mesh_compare import box_section_bounds, clip_segments, section_compare
from solidworks_mcp.shape_program import ProgramError
from solidworks_mcp.tool_registry import dispatch_new_tool
from tests.test_task_fixes import box, subdivided


class ClipTests(unittest.TestCase):
    def test_segments_are_cut_at_the_box_faces(self):
        segments = np.array([[[-5, 0, 0], [5, 0, 0]],         # crosses x = -2 and x = 2
                             [[0, -1, 0], [0, 1, 0]],         # inside
                             [[-5, 3, 0], [5, 3, 0]],         # parallel to the y faces, outside
                             [[3, 0, 0], [6, 0, 0]]], float)  # wholly beyond x = 2
        clipped = clip_segments(segments, [-2, -2, -1], [2, 2, 1])
        self.assertEqual(len(clipped), 2)
        np.testing.assert_allclose(clipped[0], [[-2, 0, 0], [2, 0, 0]], atol=1e-5)
        np.testing.assert_allclose(clipped[1], [[0, -1, 0], [0, 1, 0]])
        self.assertEqual(len(clip_segments(np.empty((0, 2, 3)), [0, 0, 0], [1, 1, 1])), 0)

    def test_frame_of_the_zone_in_the_plane(self):
        u, v = np.array([1., 0, 0]), np.array([0, 0, -1.])           # plane Y as section_reference draws it
        low, high = box_section_bounds(np.array([-3., 0, -4]), np.array([5., 10, 6]), np.array([0, 7., 0]),
                                       np.array([0, 1., 0]), u, v)
        np.testing.assert_allclose(low, [-3, -6])
        np.testing.assert_allclose(high, [5, 4])
        # A flat zone in the plane and a tilted plane through the box centre.
        flat = box_section_bounds(np.array([-1., 7, -1]), np.array([1., 7, 1]), np.array([0, 7., 0]),
                                  np.array([0, 1., 0]), u, v)
        np.testing.assert_allclose(flat[1] - flat[0], [2, 2])
        normal = np.array([1., 1, 0]) / np.sqrt(2)
        tilted = box_section_bounds(np.array([-1., -1, -1]), np.array([1., 1, 1]), np.zeros(3), normal,
                                    np.array([0, 0, 1.]), np.cross(normal, [0, 0, 1.]))
        np.testing.assert_allclose(tilted[1] - tilted[0], [2, 2 * np.sqrt(2)], atol=1e-9)
        self.assertIsNone(box_section_bounds(np.array([-1., 0, -1]), np.array([1., 5, 1]), np.array([0, 9., 0]),
                                             np.array([0, 1., 0]), u, v))


class SectionZoneTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.directory, True)
        # A lamp the model has 0.5 mm too far out, beside a body both have the same; and far away a part only the
        # reference has.
        self.model = np.concatenate([box([0, 0, 0], [10, 10, 10.5]), box([10, 0, 0], [60, 10, 10])])
        self.reference = np.concatenate([subdivided(box([0, 0, 0], [10, 10, 10]), 2), box([10, 0, 0], [60, 10, 10]),
                                         box([200, 0, 0], [220, 10, 10])])

    def test_without_a_zone_the_far_part_dominates(self):
        whole = section_compare(self.model, self.reference, {'axis': 'Y', 'offset_mm': 5})
        self.assertGreater(whole['reference_to_model']['max_mm'], 100)
        self.assertNotIn('zone', whole)

    def test_both_sections_are_cut_to_the_zone(self):
        zone = [[-1, 0, -1], [12, 10, 12]]
        result = section_compare(self.model, self.reference, {'axis': 'Y', 'offset_mm': 5}, self.directory,
                                 zone=zone)
        self.assertAlmostEqual(result['model_to_reference']['max_mm'], 0.5, delta=1e-3)
        self.assertAlmostEqual(result['reference_to_model']['max_mm'], 0.5, delta=1e-3)
        # Plane Y: u = X, v = -Z. Nothing of either section leaves the zone.
        (u0, v0), (u1, v1) = result['bounds_uv_mm']
        self.assertGreaterEqual(u0, -1e-3)
        self.assertLessEqual(u1, 12 + 1e-3)
        self.assertGreaterEqual(v0, -12 - 1e-3)
        self.assertLessEqual(v1, 1e-3)
        self.assertEqual(result['zone']['frame_uv_mm'], [[-1, -12], [12, 1]])
        self.assertEqual(result['zone']['min'], [-1, 0, -1])
        image = result['images'][0]
        self.assertTrue(Path(image['path']).is_file())
        self.assertAlmostEqual(image['px_per_mm'], 1000 * .88 / 13, places=6)     # framed on the zone, not the part

    def test_origin_normal_plane_and_the_default_offset(self):
        zone = [[-1, 0, -1], [12, 10, 12]]
        result = section_compare(self.model, self.reference, {'origin': [0, 5, 0], 'normal': [0, 1, 0],
                                                              'offset_mm': 0}, zone=zone)
        self.assertAlmostEqual(result['model_to_reference']['max_mm'], 0.5, delta=1e-3)

    def test_refusals(self):
        with self.assertRaises(ProgramError) as missed:
            section_compare(self.model, self.reference, {'axis': 'Y', 'offset_mm': 5}, zone=[[0, 20, 0], [5, 30, 5]])
        self.assertEqual(missed.exception.code, 'INVALID_ARGUMENT')
        self.assertIn('does not meet the section plane', str(missed.exception))
        with self.assertRaises(ProgramError) as empty:
            section_compare(self.model, self.reference, {'axis': 'Y', 'offset_mm': 5},
                            zone=[[100, 0, 0], [150, 10, 10]])
        self.assertEqual(empty.exception.code, 'SECTION_EMPTY')
        self.assertIn('inside the zone', str(empty.exception))
        with self.assertRaises(ProgramError) as bad:
            section_compare(self.model, self.reference, {'axis': 'Y', 'offset_mm': 5}, zone=[[0, 0], [1, 1]])
        self.assertEqual(bad.exception.code, 'INVALID_ARGUMENT')

    def test_the_tool_passes_the_zone(self):
        self.assertIn('zone', server._full_tool('section_reference').inputSchema['properties'])
        reference = str(Path(self.directory) / 'reference.stl')
        import trimesh
        trimesh.Trimesh(**trimesh.triangles.to_kwargs(self.reference)).export(reference)
        part = str(Path(self.directory) / 'part.SLDPRT')
        module = 'solidworks_mcp.automation.mesh_reference.'
        with patch(module + '_target', return_value=(object(), {}, 'r1')), \
                patch(module + 'capture', return_value={'triangles': self.model, 'bodies': ['Lamp', 'Body']}):
            result = dispatch_new_tool(server.sw_automation, 'section_reference', {
                'document_path': part, 'reference_mesh': reference, 'plane': {'axis': 'Y', 'offset_mm': 5},
                'zone': [[-1, 0, -1], [12, 10, 12]], 'directory': self.directory})
        self.assertTrue(result['success'], result)
        self.assertAlmostEqual(result['data']['reference_to_model']['max_mm'], 0.5, delta=1e-3)
        self.assertIn('zone', result['data'])


if __name__ == '__main__':
    unittest.main()
