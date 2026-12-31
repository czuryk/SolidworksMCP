"""Measures for the printer: thin walls, narrow slots, rows of cut-outs, printability before the build, the height map by a
mesh. No SolidWorks."""
import asyncio
import contextlib
import json
import math
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import jsonschema
import numpy as np

from solidworks_mcp import mesh_checks, server
from solidworks_mcp import print_measures as pm
from solidworks_mcp.automation import model_probe
from solidworks_mcp.automation.print_tools import print_check
from solidworks_mcp.shape_program import ProgramError

ROW = """bar = model.prism('Raw', [(0, 0), (60, 0), (60, 8), (0, 8)], 10)
cuts = [model.prism(f'S{k}', [(10 + 3.5 * k, 6), (12 + 3.5 * k, 6), (12 + 3.5 * k, 9), (10 + 3.5 * k, 9)], 12) for k in range(5)]
model.combine('Bar', [bar, *cuts], operation='difference')
"""
PLATE = """plate = model.prism('Raw', [(0, 0), (40, 0), (40, 30), (0, 30)], 5, center=(0, 0, 2.5))
pocket = model.prism('Pocket', [(5, 5), (15, 5), (15, 15), (5, 15)], 5, center=(0, 0, 3.3))
slot = model.prism('Slot', [(25, 5), (25.33, 5), (25.33, 25), (25, 25)], 3, center=(0, 0, 4.5))
wide = model.prism('Wide', [(30, 5), (30.5, 5), (30.5, 25), (30, 25)], 3, center=(0, 0, 4.5))
model.combine('Plate', [plate, pocket, slot, wide], operation='difference')
"""


def triangles_of(solid):
    mesh = solid.to_mesh()
    return np.asarray(mesh.vert_properties)[:, :3][np.asarray(mesh.tri_verts)].astype(float)


class RowTests(unittest.TestCase):
    def test_five_slots_of_two_at_three_and_a_half(self):
        """The test of the report: five of 2.00 and four gaps of 1.50."""
        found, message = print_check(None, 'row', code=ROW, path={'from': [5, 8, 0], 'to': [40, 8, 0]})
        self.assertEqual([piece['length_mm'] for piece in found['pieces']], [2.] * 5, message)
        self.assertEqual([piece.get('gap_mm') for piece in found['pieces']], [1.5] * 4 + [None])
        self.assertEqual([piece['at_mm'] for piece in found['pieces']], [5. + 3.5 * k for k in range(5)])
        self.assertEqual({piece['depth_mm'] for piece in found['pieces']}, {2.})
        # The way into the surface may be told; a path that ends inside a slot says so.
        told, _ = print_check(None, 'row', code=ROW, path={'from': [5, 8, 0], 'to': [25, 8, 0], 'direction': [0, -1, 0]})
        self.assertEqual(len(told['pieces']), 5)
        self.assertTrue(told['pieces'][-1]['runs_past_the_path'])

    def test_along_an_arc(self):
        from manifold3d import Manifold
        disc = Manifold.cylinder(10, 20, 20, 256)
        for k in range(6):
            disc -= Manifold.cube([3, 2, 12]).translate([18, -1, -1]).rotate([0, 0, 10 + 15 * k])

        def at(angle):
            return [20 * math.cos(math.radians(angle)), 20 * math.sin(math.radians(angle)), 5]
        found = pm.row(pm.Rays(triangles_of(disc)), {'from': at(0), 'mid': at(50), 'to': at(100)})
        self.assertEqual(len(found['pieces']), 6)
        width = 2. * 20. * math.asin(1. / 20.)
        for k, piece in enumerate(found['pieces']):
            self.assertAlmostEqual(piece['length_mm'], width, delta=2e-3)
            self.assertAlmostEqual(piece['at_mm'] / 20. * 180. / math.pi + piece['span_deg'] / 2., 10 + 15 * k, delta=.01)

    def test_a_path_that_is_not_on_the_surface(self):
        for path, code in (({'from': [5, 80, 0], 'to': [40, 80, 0], 'direction': [0, 0, 1]}, 'PATH_MISSES_SURFACE'),
                           ({'from': [5, 8, 0], 'to': [5, 8, 0]}, 'INVALID_PATH_CURVE'),
                           ({'from': [5, 8, 0], 'mid': [6, 8, 0], 'to': [7, 8, 0]}, 'INVALID_PATH_CURVE')):
            with self.subTest(code=code), self.assertRaises(ProgramError) as raised:
                print_check(None, 'row', code=ROW, path=path)
            self.assertEqual(raised.exception.code, code)


class WallTests(unittest.TestCase):
    def test_the_wall_under_a_pocket_and_its_component(self):
        found, _ = print_check(None, 'thickness', code=PLATE)
        body, = found['bodies']
        spot, = body['spots']
        self.assertEqual((spot['thickness_mm'], spot['component'], spot['across']), (.8, 'Pocket', [0., 0., 1.]))
        self.assertAlmostEqual(spot['area_mm2'], 100., delta=12.)
        self.assertEqual(found['thinnest']['min_thickness_mm'], .8)
        self.assertFalse(body['passed'])
        thinner, _ = print_check(None, 'thickness', code=PLATE, min_mm=.7)
        self.assertEqual(thinner['bodies'], [])
        elsewhere, _ = print_check(None, 'thickness', code=PLATE, zone=[[20, 0, -1], [40, 30, 6]])
        self.assertEqual(elsewhere['bodies'], [])
        self.assertEqual(elsewhere['thinnest']['min_thickness_mm'], 3.)      # under the slots

    def test_the_draft_warns_of_a_wall_a_cut_leaves(self):
        from solidworks_mcp.shape_checks import program_warnings, thin_walls_left
        from solidworks_mcp.shape_draft import draft_components
        from solidworks_mcp.shape_program import run_program
        program = run_program(PLATE + "model.print_settings('Pocket', min_wall_mm=1.2)\n")
        drafted = draft_components(program)
        warning, = thin_walls_left(program, drafted)
        self.assertEqual((warning['code'], warning['component'], warning['thickness_mm'], warning['at_component']),
                         ('WALL_TOO_THIN', 'Plate', .8, 'Pocket'))
        self.assertIn('WALL_TOO_THIN', [item['code'] for item in program_warnings(program, drafted)])
        for text in ('', "model.print_settings('Plate', min_wall_mm=0.7)\n", "model.print_settings('Plate', supports='none')\n"):
            quiet = run_program(PLATE + text)
            self.assertEqual(thin_walls_left(quiet, draft_components(quiet)), [])
        with self.assertRaises(ProgramError):
            run_program(PLATE + "model.print_settings('Plate', min_wall_mm=0)\n")

    def test_a_low_wall_with_a_gap_in_its_samples_is_one_place(self):
        # Eight walls 0.8 x 1 x 20 mm of a rack: 60 samples each, and one of them had none along 2.3 mm (9 places).
        from solidworks_mcp.shape_draft import draft_components
        from solidworks_mcp.shape_program import run_program
        code = ("slab = model.rounded_prism('Slab', 60, 10, 20, 0)\n"
                "tools = [model.rounded_prism(f'Notch{k}', 5.2, 2, 30, 0, center=(-24 + 6 * k, 5, 0)) for k in range(9)]\n"
                "model.combine('Rack', [slab, *tools], operation='difference')\n")
        rack = pm.Rays(triangles_of(draft_components(run_program(code))['Rack']['solid']))
        spots = pm.thin_walls(rack)['spots']
        self.assertEqual(sorted(round(spot['at_mm'][0] // 6) for spot in spots), [-4, -3, -2, -1, 0, 1, 2, 3])
        self.assertAlmostEqual(sum(spot['area_mm2'] for spot in spots), 160., delta=8.)
        # Two fins in one plane, 3 mm of air between them, stay two places; so do two slots with a bridge between them.
        fins = ("base = model.rounded_prism('Base', 20, 4, 23, 0)\n"
                "fins = [model.rounded_prism(f'Fin{k}', .8, 1, 10, 0, center=(0, 2.45, 13 * k - 6.5)) for k in (0, 1)]\n"
                "model.combine('Part', [base, *fins])\n")
        part = pm.Rays(triangles_of(draft_components(run_program(fins))['Part']['solid']))
        self.assertEqual(len(pm.thin_walls(part)['spots']), 2)
        slits = ("base = model.rounded_prism('Base', 20, 4, 23, 0)\n"
                 "slits = [model.rounded_prism(f'Slit{k}', .3, 2, 8, 0, center=(0, 2, 13 * k - 6.5)) for k in (0, 1)]\n"
                 "model.combine('Part', [base, *slits], operation='difference')\n")
        part = pm.Rays(triangles_of(draft_components(run_program(slits))['Part']['solid']))
        self.assertEqual(len(pm.narrow_slots(part)['spots']), 2)

    def test_an_edge_is_no_wall(self):
        found, _ = print_check(None, 'thickness', code="model.prism('Wedge', [(0, 0), (30, 0), (0, 8)], 20)")
        body, = found['bodies']
        self.assertTrue(body['passed'])
        self.assertAlmostEqual(body['spots'][0]['wedge_deg'], math.degrees(math.atan(8 / 30)), delta=.2)

    def test_slots_a_slicer_closes(self):
        found, _ = print_check(None, 'narrow_slots', code=PLATE)
        spot, = found['bodies'][0]['spots']
        self.assertEqual((spot['width_mm'], spot['component']), (.33, 'Slot'))
        self.assertAlmostEqual(spot['area_mm2'], 40., delta=8.)
        both, _ = print_check(None, 'narrow_slots', code=PLATE, min_mm=.6)
        self.assertEqual([spot['width_mm'] for spot in both['bodies'][0]['spots']], [.33, .5])

    def test_rays_through_a_tree_of_boxes_meet_what_rays_at_every_triangle_meet(self):
        from manifold3d import Manifold
        body = triangles_of(Manifold.sphere(10., 48) - Manifold.cylinder(30, 3, 5, 40, True))
        rng = np.random.default_rng(3)
        start = rng.uniform(-14, 14, (400, 3))
        way = rng.normal(size=(400, 3))
        way /= np.linalg.norm(way, axis=1)[:, None]
        rays = pm.Rays(body)
        distance, facet = rays.first(start, way, 100.)
        slow, _ = mesh_checks._every_facet(start, way, rays.corners)
        np.testing.assert_allclose(distance, slow, atol=1e-9)
        self.assertEqual((facet < 0).tolist(), np.isinf(slow).tolist())


class PrintabilityTests(unittest.TestCase):
    def test_overhangs_before_the_build(self):
        code = "a = model.prism('A', [(-5, 0), (5, 0), (5, 30), (-5, 30)], 10)\n" \
               "b = model.prism('B', [(-5, 25), (40, 25), (40, 30), (-5, 30)], 10)\nmodel.combine('Arm', [a, b])"
        found, _ = print_check(None, 'printability', code=code)
        arm, = found['printability']['overhangs']
        self.assertTrue(arm['needs_support'])
        self.assertAlmostEqual(arm['overhang_area_mm2'], 350., delta=1.)
        self.assertEqual(found['source'], 'draft')

    def test_inspect_model_lists_narrow_slots(self):
        from solidworks_mcp.automation.model_inspection import model_print_options, printability_options
        from solidworks_mcp.shape_responses import compact_printability
        from solidworks_mcp.shape_draft import draft_components
        from solidworks_mcp.shape_program import run_program
        solid = draft_components(run_program(PLATE))['Plate']['solid']
        bodies = {'Plate': triangles_of(solid)}
        facts = mesh_checks.printability(bodies, up='Z', places={'Slot': {'bbox': [[25, 5, 3], [25.33, 25, 6]], 'bodies': None}})
        spot, = facts['narrow_slots'][0]['spots']
        self.assertEqual((facts['min_slot_mm'], spot['width_mm'], spot['component']), (.4, .33, 'Slot'))
        self.assertEqual(compact_printability(facts)['narrow_slots'][0]['body'], 'Plate')
        self.assertNotIn('narrow_slots', mesh_checks.printability(bodies, up='Z', min_slot_mm=0))
        # Printed twice as large the slot is 0.66 mm wide: nothing a slicer closes.
        options = model_print_options(printability_options({'scale': 2, 'up': 'Z'}))
        self.assertEqual(options['min_slot_mm'], .2)
        self.assertEqual(mesh_checks.printability(bodies, **options)['narrow_slots'], [])
        turned = mesh_checks.printability(bodies, up='-Z')
        self.assertEqual(turned['narrow_slots'][0]['spots'][0]['width_mm'], .33)
        jsonschema.validate({'document_path': 'C:/a.SLDPRT', 'expected_revision': 'current',
                             'printability': {'min_slot_mm': .5}},
                            server._full_tool('inspect_model').inputSchema)


class HeightMapTests(unittest.TestCase):
    FRAME, BOX = {'origin': [0, 0, 20], 'u': [1, 0, 0], 'v': [0, 1, 0], 'w': [0, 0, -1]}, [0, 40, 0, 30]

    def test_the_mesh_answers_like_the_rays(self):
        from solidworks_mcp.shape_draft import draft_components
        from solidworks_mcp.shape_program import run_program
        solid = triangles_of(draft_components(run_program(PLATE))['Plate']['solid'])
        automation = SimpleNamespace(_runtime=None, app=None)

        def cast(points, way, bodies=None, mode='first', doc=None):
            distance, facet = pm.Rays(solid).first(np.array(points), np.array(way), 1e4)
            return [None if not np.isfinite(t) else {'distance': t, 'body': 'Plate', 'normal': [0, 0, 1]} for t in distance]
        shared = dict(document_path='C:/x/plate.SLDPRT', frame=self.FRAME, box=self.BOX, step_mm=.5, image=False)
        with tempfile.TemporaryDirectory() as folder, \
                patch('solidworks_mcp.automation.mesh_reference._target', return_value=(None, None, 'r')), \
                patch('solidworks_mcp.automation.native_mesh.hidden_solid_names', return_value=[]), \
                patch.object(model_probe, 'read_scope', lambda automation: contextlib.nullcontext()), \
                patch('solidworks_mcp.automation.script_helpers._resolve_bodies', return_value=([None], ['Plate'])), \
                patch('solidworks_mcp.automation.script_helpers.ray_cast', side_effect=cast) as rays, \
                patch('solidworks_mcp.automation.print_tools.fine_meshes', return_value=({'Plate': solid}, [])):
            exact = model_probe.probe_model(automation, 'height_map', directory=folder, **shared)
            self.assertEqual(rays.call_count, 3)                    # 500 rays first, then 4000 at once
            fine = model_probe.probe_model(automation, 'height_map', directory=folder, precision='tessellation', **shared)
            self.assertEqual(rays.call_count, 3)
            one, two = (np.load(item['npz_path'])['depth'] for item in (exact, fine))
        self.assertIn('0.01 mm', fine['method'])
        both = np.isfinite(one) & np.isfinite(two)
        self.assertGreater(both.mean(), .95)
        self.assertLess(np.abs(one - two)[both].max(), .02)

    def test_long_ray_casts_say_how_long_they_take(self):
        reports = []
        automation = SimpleNamespace(_runtime=SimpleNamespace(record_progress=lambda stage, **facts: reports.append(facts)))
        clock = iter(np.arange(0., 1e5, 10.))
        with patch.object(model_probe, 'read_scope', lambda automation: contextlib.nullcontext()), \
                patch('solidworks_mcp.automation.script_helpers._resolve_bodies', return_value=([None], ['Plate'])), \
                patch('solidworks_mcp.automation.script_helpers.ray_cast', side_effect=lambda points, *_, **__: [None] * len(points)), \
                patch.object(model_probe.time, 'perf_counter', lambda: next(clock)):
            frame, grid = model_probe.parse_frame(self.FRAME), model_probe.parse_grid(self.BOX, .5)
            model_probe.native_depths(automation, None, frame, grid)
        self.assertEqual((reports[0]['completed'], reports[0]['total'], reports[0]['unit']), (500, 81 * 61, 'rays'))
        self.assertAlmostEqual(reports[0]['seconds_left'], 10. / 500 * (81 * 61 - 500), delta=.1)
        self.assertIn('tessellation', reports[0]['hint'])

    def test_the_schema_knows_the_argument(self):
        jsonschema.validate({'mode': 'height_map', 'document_path': 'C:/a.SLDPRT', 'precision': 'tessellation'},
                            server._full_tool('probe_model').inputSchema)
        with self.assertRaises(ProgramError):
            model_probe.probe_model(None, 'height_map', precision='rough')


class ToolTests(unittest.TestCase):
    def test_through_the_server(self):
        tool = server._full_tool('print_check')
        with tempfile.TemporaryDirectory() as folder:
            import trimesh
            path = Path(folder) / 'box.stl'
            trimesh.creation.box((30, 20, .9)).export(str(path))
            for call in ({'mode': 'thickness', 'mesh_path': str(path)},
                         {'mode': 'row', 'code': ROW, 'path': {'from': [5, 8, 0], 'to': [40, 8, 0]}},
                         {'mode': 'printability', 'code': PLATE, 'printability': {'up': 'Z'}}):
                jsonschema.validate(call, tool.inputSchema)
                self.assertTrue(server._is_com_free('print_check', call))
                self.assertFalse(server._is_effectively_mutating('print_check', call))
                answer = asyncio.run(server._mcp_call_tool('expert_tools', {'action': 'call', 'name': 'print_check',
                                                                            'arguments': call}))
                self.assertTrue(answer.structuredContent['success'], answer.structuredContent)
                json.dumps(answer.structuredContent)
        self.assertFalse(server._is_com_free('print_check', {'mode': 'thickness', 'document_path': 'C:/a.SLDPRT'}))
        self.assertLessEqual(len(tool.description), 1024)
        answer = asyncio.run(server._mcp_call_tool('probe_model', {'mode': 'row', 'document_path': 'C:/a.SLDPRT'}))
        self.assertIn("print_check(mode='row')", json.dumps(answer.structuredContent))


if __name__ == '__main__':
    unittest.main()
