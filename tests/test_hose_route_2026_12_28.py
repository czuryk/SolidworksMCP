"""The shape of a hose between two ports and tubes that bend too tightly.
No SolidWorks."""
import asyncio
import json
import math
import tempfile
import time
import unittest
from pathlib import Path

import jsonschema
import numpy as np

from solidworks_mcp import server
from solidworks_mcp.automation.assembly_transforms import matrix16
from solidworks_mcp.automation.hose_route import route_hose
from solidworks_mcp.build_refusals import refuse_folding_tubes
from solidworks_mcp.error_actions import recovery_actions
from solidworks_mcp.shape_checks import tube_bends
from solidworks_mcp.shape_program import ProgramError, run_program


def port(point, direction):
    return {'point': list(point), 'direction': list(direction)}


UP, SIDE = (0, 1, 0), (1, 0, 0)


class HoseTests(unittest.TestCase):
    def test_a_quarter_circle_between_two_ports_at_right_angles(self):
        found, message = route_hose(port((0, 0, 0), UP), port((40, 40, 0), SIDE), 4., 25.)
        self.assertTrue(found['passed'])
        self.assertAlmostEqual(found['min_bend_radius_mm'], 40., delta=.4)                   # the report allows 2 %
        self.assertAlmostEqual(found['length_mm'], 20. * math.pi, delta=.05)
        self.assertIn('62.8', message)
        self.assertLessEqual(len(found['points']), 24)
        for x, y, z in found['points']:
            self.assertAlmostEqual(math.hypot(x - 40., y), 40., delta=.02)
            self.assertAlmostEqual(z, 0., delta=1e-6)

    def test_a_straight_run_has_no_bend(self):
        found, _ = route_hose(port((0, 0, 0), UP), port((0, 70, 0), UP), 4., 25.)
        self.assertEqual((found['straight'], found['min_bend_radius_mm'], found['length_mm'], len(found['points'])),
                         (True, None, 70., 2))
        self.assertNotIn('tightest', found)
        json.dumps(found, allow_nan=False)

    def test_the_example_of_the_report(self):
        found, _ = route_hose(port((0, 0, 0), UP), port((40, 60, 0), SIDE), 4., 25.)
        self.assertTrue(found['passed'])
        self.assertGreater(found['min_bend_radius_mm'], 25.)
        first, second = np.asarray(found['points'][0]), np.asarray(found['points'][1])
        self.assertGreater((second - first)[1] / np.linalg.norm(second - first), .99)       # leaves along the port

    def test_a_longer_hose_bends_aside_the_least(self):
        """70 mm between straight ports 60 mm apart: the bump of a clamped rod, R about 14.8 by the first buckling mode."""
        found, _ = route_hose(port((0, 0, 0), UP), port((0, 60, 0), UP), 4., length=70.)
        self.assertAlmostEqual(found['length_mm'], 70., delta=.1)
        self.assertAlmostEqual(found['min_bend_radius_mm'], 14.4, delta=.6)

    def test_what_cannot_be_is_said(self):
        found, message = route_hose(port((0, 0, 0), UP), port((15, 15, 0), SIDE), 4., 25.)
        self.assertEqual((found['passed'], found['reason']), (False, 'BENDS_TOO_TIGHT'))
        self.assertAlmostEqual(found['min_bend_radius_mm'], 15., delta=.2)
        self.assertIn('BENDS_TOO_TIGHT', message)
        with self.assertRaises(ProgramError) as raised:
            route_hose(port((0, 0, 0), UP), port((40, 40, 0), SIDE), 4., length=50.)
        self.assertEqual((raised.exception.code, raised.exception.details['shortest_mm']), ('HOSE_TOO_SHORT', 56.569))

    def test_the_gap_to_an_obstacle_is_exact(self):
        # The corner (20, 25) of the box and the quarter circle of R 40 about (40, 0): 40 - hypot(20, 25) - 2 = 5.98.
        found, _ = route_hose(port((0, 0, 0), UP), port((40, 40, 0), SIDE), 4.,
                              obstacles=[{'box': [20, 0, -10, 60, 25, 10], 'name': 'post'},
                                         {'box': [200, 0, 0, 210, 10, 10], 'name': 'far away'}])
        gap, = found['clearances']
        self.assertEqual((gap['obstacle'], found['farther']), ('post', 1))
        self.assertAlmostEqual(gap['gap_mm'], 40. - math.hypot(20., 25.) - 2., delta=.01)

    def test_a_hose_goes_around_what_is_in_its_way(self):
        obstacle = {'box': [-4, 45, -50, 5, 55, 50], 'name': 'post'}
        found, _ = route_hose(port((0, 0, 0), UP), port((0, 100, 0), UP), 4., 10., obstacles=[obstacle], clearance=1.)
        self.assertTrue(found['passed'], found)
        self.assertAlmostEqual(found['clearances'][0]['gap_mm'], 1., delta=.03)
        self.assertGreater(found['length_mm'], 100.5)
        wall = {'box': [-200, 45, -200, 200, 55, 200], 'name': 'wall'}
        found, _ = route_hose(port((0, 0, 0), UP), port((0, 100, 0), UP), 4., 10., obstacles=[wall])
        self.assertEqual((found['passed'], found['reason']), (False, 'TOUCHES'))
        self.assertLess(found['clearances'][0]['gap_mm'], -2.)

    def test_the_slopes_of_the_rod_are_those_of_its_energy(self):
        """The band of the normal equations against differences of the energy, with an obstacle and a free length."""
        from solidworks_mcp.automation.hose_route import NODES, Rod, _hermite
        from solidworks_mcp.automation.passage import Clearance
        from solidworks_mcp.automation.scene_meshes import scene_meshes
        ends = [np.array(v, float) for v in ((0, 0, 0), UP, (40, 60, 0), SIDE)]
        meshes, _ = scene_meshes([{'box': [5, 20, -10, 60, 40, 10], 'name': 'post'}], 'obstacles')
        nodes = _hermite(ends[0], ends[1], ends[2], ends[3], 80.)
        nodes[1:-1] += .2 * np.sin(np.arange(3 * (NODES - 1))).reshape(-1, 3)
        rod, size, weight = Rod(*ends, 3., Clearance(meshes), 4.), 85., 10.
        energy, band, gradient, border, corner, slope = rod._system(nodes, size, weight, True)
        self.assertIsNotNone(rod._pressed(nodes, size / NODES))
        for index in (3, 100, 143, 200, 284):
            found = []
            for way in (1e-5, -1e-5):
                moved = nodes.copy()
                moved[1 + index // 3, index % 3] += way
                found.append(rod._system(moved, size, weight, True)[0])
            self.assertAlmostEqual((found[0] - found[1]) / 2e-5, 2. * gradient[index], delta=1e-3 * (1. + abs(gradient[index])))
        longer = [rod._system(nodes, size * math.exp(way), weight, True)[0] for way in (1e-5, -1e-5)]
        self.assertAlmostEqual((longer[0] - longer[1]) / 2e-5, 2. * slope, delta=1e-3 * (1. + abs(slope)))
        # A step without damping solves the equations: the whole matrix, put together from the band, times the step.
        full = np.zeros((band.shape[1], band.shape[1]))
        for k in range(7):
            full += np.diag(band[k, :band.shape[1] - k], -k) + (np.diag(band[k, :band.shape[1] - k], k) if k else 0.)
        change, more = Rod._step((energy, band, gradient, border, corner, slope), 1e-9)
        self.assertLess(np.abs(full @ change.ravel() + border * more + gradient).max(), 1e-3 * np.abs(gradient).max())

    def test_a_port_that_is_covered_is_answered_in_seconds(self):
        """Every start and every length runs into the bar over the port: such a call took 65 s."""
        bars = [{'box': [-5, 0, -4, 105, 4, 4], 'name': 'bar'}, {'box': [95, 5, -40, 105, 25, 40], 'name': 'cover'}]
        started = time.perf_counter()
        found, _ = route_hose(port((0, 60, 0), UP), port((100, 0, 0), (0, -1, 0)), 6., 20., obstacles=bars, clearance=1.)
        # Beside the bar, a little nearer than the clearance asked for, or on it.
        self.assertIn((found['passed'], found['reason']), ((False, 'TOUCHES'), (False, 'TOO_CLOSE')), found)
        self.assertLess(found['clearances'][0]['gap_mm'], 1.)
        self.assertLess(time.perf_counter() - started, 20.)

    def test_meshes_that_are_open_or_turned_inside_out(self):
        """The mesh of a bought part pushed the hose to the side its facets happened to face."""
        from manifold3d import Manifold
        from solidworks_mcp.automation.hose_route import lay_hose
        from solidworks_mcp.automation.passage import side_of
        from solidworks_mcp.mesh_gap import solid_triangles
        block = solid_triangles(Manifold.cube([24, 24, 24], True).translate((50., 4., 0.)))
        top = block[:, :, 1].min(axis=1) > 15.
        cases = {'closed': (block, (1, True)), 'inside out': (block[:, ::-1], (-1, True)),
                 'open': (block[~top], (1, False)), 'open and inside out': (block[~top][:, ::-1], (-1, False))}
        ends = [np.array(place) for place in ((0., 0., 0.), (1., 0., 0.), (100., 0., 0.), (1., 0., 0.))]
        for name, (mesh, side) in cases.items():
            with self.subTest(name):
                self.assertEqual(side_of(mesh), side)
                found = lay_hose(*ends, 6., 10., meshes={'bought': mesh}, clearance=1.)
                self.assertTrue(found['passed'], found.get('reason'))
                self.assertGreaterEqual(found['clearances'][0]['gap_mm'], .99)
        # A sheet has no inside; a hose that must go through it is on it.
        sheet = np.array([[(50., -300., -300.), (50., 300., -300.), (50., 300., 300.)],
                          [(50., -300., -300.), (50., 300., 300.), (50., -300., 300.)]])
        self.assertEqual(side_of(sheet), (0, False))
        for mesh in (sheet, sheet[:, ::-1]):
            found = lay_hose(*ends, 6., 10., meshes={'sheet': mesh}, clearance=1.)
            self.assertEqual((found['passed'], found['reason']), (False, 'TOUCHES'))
            self.assertLess(found['clearances'][0]['gap_mm'], -2.5)
        # Both ends of a tube missing, their area vectors sum up to nothing all the same.
        tube = solid_triangles(Manifold.cylinder(40, 9., 9., 48))
        self.assertEqual(side_of(tube), (1, True))
        self.assertEqual(side_of(tube[np.ptp(tube[:, :, 2], axis=1) > 1.]), (1, False))

    def test_the_points_make_the_tube_of_a_program(self):
        found, _ = route_hose(port((0, 0, 0), UP), port((40, 40, 0), SIDE), 4., 25., grip=5.)
        self.assertAlmostEqual(found['length_mm'], 20. * math.pi + 10., delta=.05)
        self.assertEqual(found['points'][0], [0., -5., 0.])
        program = run_program(f"model.tube('Hose', {found['points']}, {found['tube']['radius']})")
        self.assertEqual(tube_bends(program), [])
        refuse_folding_tubes(program)
        self.assertLess(found['tube']['off_mm'], .1)

    def test_ports_and_obstacles_of_documents(self):
        from solidworks_mcp.automation import assembly_program as programs
        block = ("model.prism('Block', [(-5, -5), (5, -5), (5, 5), (-5, 5)], 10, center=(0, -5, 0), axis='Y')\n"
                 "model.port('out', (0, 0, 0), (0, 1, 0))\n")
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / 'block.py').write_text(block, encoding='utf-8')
            text = ("asm = assembly('Case')\n"
                    "asm.part_from_program('a', code_path='block.py', output_path='a.SLDPRT', fixed=True)\n"
                    "asm.part_from_program('b', code_path='block.py', output_path='b.SLDPRT', at=(60, 0, 0))\n"
                    "asm.part_from_program('post', code_path='block.py', output_path='c.SLDPRT', at=(30, 20, 0))\n")
            program = programs.resolve(programs.run_assembly_program(text, None, folder), folder)
            path = Path(folder) / 'Case.SLDASM'
            path.write_bytes(b'assembly')
            for component in program['components']:
                Path(component['path']).write_bytes(b'part')
            record = {'schema': programs.SCHEMA, 'program': programs.stored_program(program), 'placed': {
                'b': matrix16((60, 5, 0))}}
            programs.write_assembly_record(str(path), record)
            from unittest.mock import patch
            drafts = {component['path']: programs.draft_of(program, component) for component in program['components']}
            with patch.object(programs, 'component_draft', side_effect=lambda path, depth=0: drafts.get(path)):
                found, _ = route_hose({'document_path': str(path), 'component': 'a', 'port': 'out'},
                                      {'document_path': str(path), 'component': 'B', 'port': 'OUT'}, 4., 10.,
                                      obstacles=[{'document_path': str(path), 'exclude': ['a', 'b']}])
                self.assertEqual(found['start'], {'point': [0., 0., 0.], 'direction': [0., 1., 0.]})
                # The end stands where the saved assembly has it, and the hose comes in against the axis of the port.
                self.assertEqual(found['end'], {'point': [60., 5., 0.], 'direction': [-0., -1., -0.]})
                self.assertEqual([item['obstacle'] for item in found['clearances']], ['post'])
                with self.assertRaises(ProgramError) as raised:
                    route_hose({'document_path': str(path), 'component': 'a', 'port': 'in'}, port((9, 9, 9), UP), 4.)
                self.assertEqual((raised.exception.code, raised.exception.details['ports']), ('PORT_NOT_FOUND', ['out']))

    def test_it_is_an_expert_tool_without_solidworks(self):
        call = {'start': port((0, 0, 0), UP), 'end': port((40, 40, 0), SIDE), 'diameter': 4, 'min_bend_radius': 25,
                'obstacles': [{'box': [20, 0, -10, 60, 25, 10]}]}
        tool = server._full_tool('route_hose')
        jsonschema.validate(call, tool.inputSchema)
        self.assertLessEqual(len(tool.description), 1024)
        self.assertTrue(server._is_com_free('route_hose', call))
        started = time.perf_counter()
        answer = asyncio.run(server._mcp_call_tool('expert_tools', {'action': 'call', 'name': 'route_hose',
                                                                    'arguments': call})).structuredContent
        self.assertTrue(answer['success'], answer)
        self.assertAlmostEqual(answer['data']['min_bend_radius_mm'], 40., delta=.4)
        self.assertLess(time.perf_counter() - started, 20.)


KINK = "model.tube('Kink', [(0, 0, 0), (0, 30, 0), (0.01, 30, 0), (30, 30, 0)], 2.0)"


class TubeBendTests(unittest.TestCase):
    """model.tube of 26 points refused (64 pass now), a kink built for 17 s and failed; no hint named model.pipe."""

    def test_both_hints_name_the_pipe(self):
        with self.assertRaises(ProgramError) as raised:
            run_program("model.tube('Long', [(0, 4 * i, 0) for i in range(66)], 2.0)")
        action, = recovery_actions('INVALID_PATH', 'execute_model_code', {}, raised.exception.details)
        self.assertIn('model.pipe(name, points, radius, bend_radius)', action['why'])
        self.assertEqual(action['arguments']['topic'], 'model.pipe')
        warning, = tube_bends(run_program(KINK))
        self.assertIn('model.pipe(name, points, radius, bend_radius)', warning['action'])

    def test_a_kink_is_refused_before_solidworks(self):
        started = time.perf_counter()
        with tempfile.TemporaryDirectory() as folder:
            call = {'mode': 'create', 'code': KINK, 'output_path': str(Path(folder) / 'Kink.SLDPRT')}
            answer = server.sw_automation.execute_model_code(**call)
        self.assertLess(time.perf_counter() - started, 1.)
        self.assertEqual(answer['error_name'], 'TUBE_BEND_TOO_TIGHT')
        warning, = answer['data']['error']['details']['warnings']
        self.assertEqual(warning['between_points'], [2, 3])
        # Accepted, it builds; so does a tube that is only a little tight, and one an edit does not touch.
        program = run_program(KINK)
        refuse_folding_tubes(program, [warning['warning_id']])
        refuse_folding_tubes(program, None, only={'Other'})
        refuse_folding_tubes(run_program("model.tube('Leg', [(0, 0, 0), (0, 6, 0), (8, 10, 0), (24, 10, 0)], 4)"))
        accepted = run_program("model.accept_warning('TUBE_BEND_TOO_TIGHT', component='Kink')\n" + KINK)
        refuse_folding_tubes(accepted)


if __name__ == '__main__':
    unittest.main()
