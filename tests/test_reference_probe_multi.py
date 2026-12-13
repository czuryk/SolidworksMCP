"""probe_reference with several meshes, COM-free: one reference made
of labelled parts, the map of which part is outermost with the lines between parts, and a height map in a frame of
your own. In the car body session the STL parts were glued by hand and the colour boundaries drawn by eye."""
import asyncio
import math
import shutil
import tempfile
import unittest
from pathlib import Path

import numpy as np
import trimesh

from solidworks_mcp import server
from solidworks_mcp.reference_probe import probe_reference
from solidworks_mcp.shape_program import ProgramError


def plate(x0, x1, y0, y1, z, thickness=0.):
    """A flat plate (two triangles facing +Z), or a box of that thickness below z."""
    if thickness:
        mesh = trimesh.creation.box(extents=[x1 - x0, y1 - y0, thickness])
        mesh.apply_translation([(x0 + x1) / 2, (y0 + y1) / 2, z - thickness / 2])
        return mesh
    vertices = np.array([[x0, y0, z], [x1, y0, z], [x1, y1, z], [x0, y1, z]], float)
    return trimesh.Trimesh(vertices, [[0, 1, 2], [0, 2, 3]], process=False)


class MultiMeshTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.directory, True)
        # The body at z 0 over x 0..20, a black part 5 mm higher over x 10..30: seen from +Z the black part covers
        # the body from x 10 on.
        self.body = self.mesh(plate(0, 20, 0, 20, 0, 2), 'body.stl')
        self.black = self.mesh(plate(10, 30, 0, 20, 5, 1), 'black.stl')

    def mesh(self, mesh, name):
        path = str(Path(self.directory) / name)
        mesh.export(path)
        return path

    def test_the_outermost_part_and_the_line_between(self):
        data = probe_reference(self.body, 'outermost_part_map', meshes=[{'path': self.black, 'label': 'trim'}],
                               zone=[[-1, -1, -5], [31, 21, 10]], direction='+Z', step_mm=0.5,
                               directory=self.directory)
        areas = {item['label']: item['area_mm2'] for item in data['labels']}
        self.assertEqual(set(areas), {'body', 'trim'})
        self.assertAlmostEqual(areas['body'], 10 * 20, delta=25)       # x 0..10 of the body
        self.assertAlmostEqual(areas['trim'], 20 * 20, delta=25)       # x 10..30
        line = data['boundaries'][0]
        self.assertEqual(line['between'], ['body', 'trim'])
        self.assertAlmostEqual(line['length_mm'], 20, delta=1.5)
        polyline = line['polylines'][0]
        # The cell edge between the labels lies at x 10 (within half a step); the first label is on the left, so
        # with x right and y up the line runs toward +y.
        xs = [point[0] for point in polyline['points_ab']]
        self.assertLessEqual(max(abs(x - 10) for x in xs), 0.5)
        self.assertLess(polyline['points_ab'][0][1], polyline['points_ab'][-1][1])
        # Lifted onto the outermost surface: the top of the trim at z 5 or the body at z 0 beside it.
        self.assertTrue(all(point[2] in (0, 5) for point in polyline['points_mm']))
        with np.load(data['npz_path']) as arrays:
            self.assertEqual(list(arrays['labels']), ['body', 'trim'])
            self.assertEqual(set(np.unique(arrays['label'])), {-1, 0, 1})
        self.assertTrue(Path(data['details_path']).is_file())
        self.assertTrue(Path(data['images'][0]['path']).is_file())
        self.assertEqual(data['reference']['meshes'][1], {'label': 'trim', 'path': self.black, 'triangles': 12})

    def test_a_round_boundary_measures_its_circumference(self):
        # The cell edges around a disc r 5 are 40 mm long at every step (8 r); the reported line is simplified within
        # a step and measures the circle (MCP check of 6.43.0rc1: a knob r 5 read 42 mm before).
        angles = np.linspace(0, 2 * math.pi, 129)[:-1]
        ring = np.stack([3.3 + 5 * np.cos(angles), -1.7 + 5 * np.sin(angles), np.full(128, 5.)], 1)
        fan = trimesh.Trimesh(np.vstack([[3.3, -1.7, 5.], ring]),
                              [[0, 1 + i, 1 + (i + 1) % 128] for i in range(128)], process=False)
        knob = self.mesh(fan, 'knob.stl')
        plate_path = self.mesh(plate(-20, 20, -20, 20, 0), 'plate.stl')
        for step, tolerance in ((0.25, .02), (0.5, .04)):
            data = probe_reference(plate_path, 'outermost_part_map', meshes=[{'path': knob}],
                                   zone=[[-15, -15, -1], [15, 15, 6]], direction='+Z', step_mm=step, image=False,
                                   directory=self.directory)
            length = data['boundaries'][0]['length_mm']
            self.assertAlmostEqual(length, 2 * math.pi * 5, delta=tolerance * 2 * math.pi * 5, msg=(step, length))
            self.assertTrue(data['boundaries'][0]['polylines'][0]['closed'])

    def test_the_same_map_in_a_frame_of_your_own(self):
        # Looking down from z 20: u = X, v = Y gives w = u x v = +Z, so w is given.
        data = probe_reference(self.body, 'outermost_part_map', meshes=[{'path': self.black}],
                               frame={'origin': [0, 0, 20], 'u': [1, 0, 0], 'v': [0, 1, 0], 'w': [0, 0, -1]},
                               box=[0, 30, 0, 20], step_mm=1, direction='+Z', directory=self.directory)
        self.assertEqual([item['label'] for item in data['labels']], ['black', 'body'])

    def test_a_height_map_in_a_tilted_frame(self):
        floor = self.mesh(plate(-60, 60, -60, 60, 0), 'floor.stl')
        tilt = math.radians(39)
        data = probe_reference(floor, 'height_map', frame={'origin': [0, 0, 10], 'u': [1, 0, 0], 'v': [0, 1, 0],
                                                            'w': [0, math.sin(tilt), -math.cos(tilt)]},
                               box=[-10, 10, -10, 10], step_mm=1, points=[[0, 0], [5, -5]], directory=self.directory)
        expected = 10 / math.cos(tilt)
        self.assertAlmostEqual(data['depth_mm']['min'], expected, places=3)
        self.assertAlmostEqual(data['depth_mm']['max'], expected, places=3)
        self.assertEqual([round(point['depth_mm'], 3) for point in data['points']], [round(expected, 3)] * 2)
        self.assertEqual(data['features'], [])
        with np.load(data['npz_path']) as arrays:
            np.testing.assert_allclose(arrays['depth'], expected, atol=1e-6)

    def test_other_modes_see_one_reference(self):
        data = probe_reference(self.body, 'components', meshes=[{'path': self.black}])
        self.assertEqual(data['reference']['triangles'], 24)
        self.assertEqual(data['components'], 2)

    def test_refusals(self):
        for arguments in (dict(mode='outermost_part_map', zone=[[0, 0, 0], [1, 1, 1]]),         # one mesh
                          dict(mode='sections', frame={'origin': [0, 0, 9], 'u': [1, 0, 0], 'v': [0, 1, 0]},
                               box=[0, 1, 0, 1]),
                          dict(mode='height_map', frame={'origin': [0, 0, 9], 'u': [1, 0, 0], 'v': [0, 1, 0]}),
                          dict(mode='outermost_part_map', meshes=[{'path': self.black}],
                               frame={'origin': [0, 0, 9], 'u': [1, 0, 0], 'v': [0, 1, 0]}, box=[0, 1, 0, 1],
                               direction='-Y'),
                          dict(mode='outermost_part_map', meshes=[{'path': self.black, 'label': 'a'},
                                                                  {'path': self.body, 'label': 'a'}],
                               zone=[[0, 0, 0], [1, 1, 1]]),
                          dict(mode='components', meshes=[{'file': self.black}])):
            with self.subTest(arguments=arguments), self.assertRaises(ProgramError) as refused:
                probe_reference(self.body, **arguments)
            self.assertEqual(refused.exception.code, 'INVALID_ARGUMENT')

    def test_through_the_tool_with_filled_in_defaults(self):
        from tests.test_client_compat import bridge_arguments
        schema = server._full_tool('probe_reference').inputSchema
        arguments = bridge_arguments(schema, {
            'reference_mesh': self.body, 'mode': 'outermost_part_map', 'meshes': [{'path': self.black}],
            'frame': {'origin': [0, 0, 20], 'u': [1, 0, 0], 'v': [0, 1, 0], 'w': [0, 0, -1]},
            'box': [0, 30, 0, 20], 'step_mm': 1, 'directory': self.directory})
        self.assertEqual(arguments['direction'], '+Z')            # filled in by the bridge
        answer = asyncio.run(server._mcp_call_tool('probe_reference', arguments))
        self.assertFalse(answer.isError, answer.content[0].text[:400])
        self.assertEqual(answer.structuredContent['data']['boundary_pairs'], 1)


if __name__ == '__main__':
    unittest.main()
