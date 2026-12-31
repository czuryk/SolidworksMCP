"""From a mesh to the numbers of a program. No SolidWorks."""
import asyncio
import json
import math
import tempfile
import time
import unittest
from pathlib import Path

import jsonschema
import numpy as np

from solidworks_mcp import mesh_faces as mf
from solidworks_mcp import mesh_numbers as mn
from solidworks_mcp import server
from solidworks_mcp.automation.mesh_tools import mesh_geometry
from solidworks_mcp.reference_probe import probe_outline, probe_planes
from solidworks_mcp.shape_draft import draft_components
from solidworks_mcp.shape_program import ProgramError, run_program

BAR = """p = model.outline('P', 'Front', [
    ('line', (-50, -10), (50, -10)), ('arc', (50, -10), (60, 0), (50, 10)), ('line', (50, 10), (-50, 10)),
    ('line', (-50, 10), (-50, -10)), ('circle', (-30, 0), 5),
    ('line', (0, -4), (20, -4)), ('arc', (20, -4), (24, 0), (20, 4)), ('line', (20, 4), (0, 4)), ('arc', (0, 4), (-4, 0), (0, -4))])
b = model.extrude('Raw', p, depth=6)
q = model.outline('Q', model.plane('T', origin=(0, 0, 6), normal=(0, 0, 1)), [
    ('line', (30, -3), (40, -3)), ('line', (40, -3), (40, 3)), ('line', (40, 3), (30, 3)), ('line', (30, 3), (30, -3)),
    ('circle', (-15, 0), 2.5)])
model.extrude('Bar', q, operation='cut', depth=4, direction=(0, 0, -1), scope=[b])
"""


def triangles_of(code, name):
    """The draft of a part as an STL holds it: single precision."""
    mesh = draft_components(run_program(code))[name]['solid'].to_mesh()
    corners = np.asarray(mesh.vert_properties)[:, :3][np.asarray(mesh.tri_verts)]
    return corners.astype(np.float32).astype(float)


def solid(manifold):
    mesh = manifold.to_mesh()
    return np.asarray(mesh.vert_properties)[:, :3][np.asarray(mesh.tri_verts)].astype(np.float32).astype(float)


def write_stl(path, triangles):
    import trimesh
    flat = np.asarray(triangles).reshape(-1, 3)
    trimesh.Trimesh(flat, np.arange(len(flat)).reshape(-1, 3), process=False).export(str(path))


def ask(mode, triangles, **arguments):
    return mn.mesh_geometry(mode, triangles if isinstance(triangles, dict) else {'part': triangles}, **arguments)


class BarTests(unittest.TestCase):
    """The test of the report: a bar with a hole, a slot and an arc; the same mesh without one face."""

    @classmethod
    def setUpClass(cls):
        cls.bar = triangles_of(BAR, 'Bar')
        side = np.abs(cls.bar[:, :, 1] + 10.).max(axis=1) < 1e-6
        assert side.sum() >= 2
        cls.open_bar = cls.bar[~side]

    def check_loops(self, loops):
        outer, slot, hole, pocket, blind = loops
        self.assertEqual([loop['level'] for loop in loops], ['outer'] + ['hole'] * 4)
        self.assertEqual([loop['outline'] for loop in loops],
                         ['3 lines, 1 arc', '2 lines, 2 arcs', 'circle r 5 at (-30, 0)', '4 lines', 'circle r 2.5 at (-15, 0)'])
        arc = next(item for item in outer['segments'] if item[0] == 'arc')
        np.testing.assert_allclose(arc[1:], [(50, -10), (60, 0), (50, 10)], atol=1e-3)
        ends = {tuple(np.round(point, 3) + 0.) for item in slot['segments'] for point in (item[1], item[-1])}
        self.assertEqual(ends, {(0., -4.), (0., 4.), (20., -4.), (20., 4.)})
        self.assertAlmostEqual(hole['segments'][0][2], 5., delta=1e-3)
        corners = {tuple(np.round(item[1], 3) + 0.) for item in pocket['segments']}
        self.assertEqual(corners, {(30., -3.), (40., -3.), (40., 3.), (30., 3.)})

    def test_a_section_is_the_outline_of_the_program(self):
        found, _ = ask('sketch', self.bar, plane={'plane': 'Front', 'offset': 3})
        self.check_loops(found['loops'])
        self.assertNotIn('warnings', found)
        # The segments go back into a program as they are.
        segments = [item for loop in found['loops'] for item in loop['segments']]
        again = run_program(f"p = model.outline('P', 'Front', {segments!r})\nmodel.extrude('B', p, depth=6)")
        volume = draft_components(again)['B']['solid'].volume()
        flat = 100. * 20. + math.pi * 50. - math.pi * 25. - 160. - math.pi * 16. - 60. - math.pi * 6.25
        self.assertAlmostEqual(volume / 6., flat, delta=.002 * flat)

    def test_and_so_it_is_without_one_face(self):
        found, _ = ask('sketch', self.open_bar, plane={'plane': 'Front', 'offset': 3})
        self.check_loops(found['loops'])
        join, = found['closed_by_lines']
        self.assertAlmostEqual(join['gap_mm'], 100., delta=1e-3)
        self.assertEqual(found['warnings'][0]['code'], 'MESH_OPEN')
        self.assertGreater(found['open_edges'], 0)

    def test_the_faces_with_their_borders(self):
        for triangles, planes in ((self.bar, 13), (self.open_bar, 12)):
            found, _ = ask('cad_faces', triangles)
            self.assertEqual(found['faces_found'], {'cylinder': 5, 'plane': planes})
            top = found['faces'][1]
            self.assertEqual(top['outline'], '3 lines, 1 arc + 2 lines, 2 arcs + circle r 5 at (-30, 0) + 4 lines + '
                                             'circle r 2.5 at (-15, 0)')
            self.assertNotIn('segments', top)                    # a long list: asked for by number
            whole, _ = ask('cad_faces', triangles, faces=[2])
            self.assertEqual(len(whole['faces'][0]['segments']), 4 + 4 + 1 + 4 + 1)
            rounds, _ = ask('cad_faces', triangles, types=['cylinder'], min_area_mm2=0)
            self.assertEqual(sorted((row['radius'], row['arc_deg'], row['side']) for row in rounds['faces']),
                             [(2.5, 360., 'hole'), (4., 180., 'hole'), (4., 180., 'hole'), (5., 360., 'hole'), (10., 180., 'pin')])

    def test_holes_and_pockets(self):
        found, _ = ask('features', self.bar)
        self.assertEqual(found['counts'], {'holes': 2, 'pins': 0, 'pockets': 2, 'bosses': 0})
        self.assertEqual([(h['radius'], h['through'], h['depth_mm'], h['opening']) for h in found['holes']],
                         [(5., True, 6., [-30., 0., 6.]), (2.5, False, 4., [-15., 0., 6.])])
        self.assertEqual([(p['size_mm'], p['depth_mm'], p['through']) for p in found['pockets']],
                         [([28., 8.], 6., True), ([10., 6.], 4., False)])

    def test_planes_have_their_true_border(self):
        """probe_reference(mode='planes') gave the convex hull: notches and holes were lost."""
        notched = triangles_of("model.prism('L', [(0, 0), (30, 0), (30, 10), (10, 10), (10, 30), (0, 30)], 8)", 'L')
        top = next(item for item in probe_planes(notched, None)['planes'] if item['normal'][2] > .9)
        self.assertEqual({tuple(point[:2]) for point in top['outline_mm']},
                         {(0., 0.), (30., 0.), (30., 10.), (10., 10.), (10., 30.), (0., 30.)})
        top = next(item for item in probe_planes(self.bar, None)['planes'] if item['normal'][2] > .9)
        self.assertIn('hole: circle r 5 at (-30, 0)', top['border'])

    def test_an_open_mesh_still_has_an_outline(self):
        frame = {'origin': [0, 0, 3], 'normal': [0, 0, 1]}
        whole, open_mesh = (probe_outline(item, None, frame, section=True) for item in (self.bar, self.open_bar))
        self.assertAlmostEqual(whole['polygons'][0]['area_mm2'], open_mesh['polygons'][0]['area_mm2'], delta=.01)
        self.assertEqual(len(whole['polygons'][0]['holes']), 4)
        self.assertTrue(open_mesh['open_mesh'])


class FaceTests(unittest.TestCase):
    def test_a_ball_a_cone_and_a_ring_run_into_flat_faces(self):
        from manifold3d import CrossSection, Manifold
        turn = np.linspace(math.pi / 2, 0, 9)
        # A round boss with a rounded edge of 2 mm on a plate, a countersunk hole and a ball end.
        profile = [(0, 0), (12, 0), (12, 6)] + [(10 + 2 * math.cos(math.pi / 2 - a), 6 + 2 * math.sin(math.pi / 2 - a))
                                                for a in turn] + [(0, 8)]
        body = Manifold.revolve(CrossSection([profile]), 72) + \
            Manifold.cube([60, 60, 4], True).translate([0, 0, 0]) - Manifold.cylinder(3, 2, 5, 72).translate([22, 22, -1]) - \
            Manifold.sphere(3., 72).translate([-22, -22, 2])
        found, _ = ask('cad_faces', solid(body), min_area_mm2=0, limit=100)
        kinds = {}
        for row in found['faces']:
            kinds.setdefault(row['type'], []).append(row)
        self.assertEqual(set(kinds), {'plane', 'cylinder', 'torus', 'cone', 'sphere'})
        ring, = kinds['torus']
        self.assertAlmostEqual(ring['radius'], 10., delta=2e-3)
        self.assertAlmostEqual(ring['tube_radius'], 2., delta=2e-3)
        cone, = kinds['cone']
        self.assertAlmostEqual(cone['half_angle_deg'], 45., delta=.01)
        ball, = kinds['sphere']
        self.assertAlmostEqual(ball['radius'], 3., delta=2e-3)
        np.testing.assert_allclose(ball['centre'], (-22, -22, 2), atol=2e-3)
        self.assertEqual((cone['side'], ball['side'], ring['side']), ('hole', 'hole', 'pin'))

    def test_two_equal_rounds_beside_a_flat_face_are_two_cylinders(self):
        """The ends of a flat face and the next corners of both rounds lie on one circle too."""
        from manifold3d import CrossSection, Manifold
        slab = CrossSection.square([30, 10], True).offset(3., circular_segments=48)
        found, _ = ask('cad_faces', solid(Manifold.extrude(slab, 20)), min_area_mm2=0, limit=100)
        self.assertEqual(found['faces_found'], {'plane': 6, 'cylinder': 4})
        self.assertEqual({(row['radius'], row['arc_deg']) for row in found['faces'] if row['type'] == 'cylinder'}, {(3., 90.)})

    def test_a_drawn_out_curve_and_a_free_skin(self):
        from manifold3d import CrossSection, Manifold
        t = np.linspace(0, 1, 60)
        wave = np.column_stack([60 * t, 8 + 4 * np.sin(5 * t) + 3 * t * t])
        body = Manifold.extrude(CrossSection([[(0, 0), (60, 0), *wave[::-1]]]), 12)
        found, _ = ask('cad_faces', solid(body), limit=100)
        self.assertEqual(found['faces_found'].get('extruded'), 1, found['faces_found'])
        drawn = next(row for row in found['faces'] if row['type'] == 'extruded')
        np.testing.assert_allclose(np.abs(drawn['along']), (0, 0, 1), atol=1e-6)
        top = next(row for row in ask('sketch', solid(body), plane={'plane': 'Front', 'offset': 5})[0]['loops'])
        self.assertIn('spline', top['outline'])

    def test_a_fit_is_as_exact_as_single_precision(self):
        rng = np.random.default_rng(0)
        for kind in ('cylinder', 'cone', 'torus'):
            for _ in range(20):
                axis = rng.normal(size=3)
                axis /= np.linalg.norm(axis)
                u, v = mf._frame(axis)
                around, high, radius = rng.uniform(0, 2.5, 60), rng.uniform(0, 10, 60), rng.uniform(4, 30)
                out = np.outer(np.cos(around), u) + np.outer(np.sin(around), v)
                if kind == 'torus':
                    turn = rng.uniform(0, 2., 60)
                    points = np.outer(.4 * radius * np.sin(turn), axis) + (radius + .4 * radius * np.cos(turn))[:, None] * out
                    normals = np.cos(turn)[:, None] * out + np.outer(np.sin(turn), axis)
                else:
                    slope = 0. if kind == 'cylinder' else rng.uniform(.1, .5)
                    points = np.outer(high, axis) + (radius + slope * high)[:, None] * out
                    normals = out - slope * axis
                points = (points + rng.uniform(-50, 50, 3)).astype(np.float32).astype(float)
                if kind == 'cylinder':
                    tilted = axis + .02 * rng.normal(size=3)
                    surface = mf.fit_cylinder(points, tilted / np.linalg.norm(tilted), 1e-6)
                else:
                    normals = normals / np.linalg.norm(normals, axis=1)[:, None] + .01 * rng.normal(size=(60, 3))
                    surface = next(item for item in mf.fit_turned(points, points, normals, np.ones(60)) if item.kind == kind)
                self.assertLess(np.abs(surface.off(points)).max(), 2e-5, kind)


class PlaceTests(unittest.TestCase):
    def setUp(self):
        self.pins = triangles_of("""p = model.prism('P', [(-30, -10), (30, -10), (30, 10), (-30, 10)], 4)
x = model.tube('X', [(-20, 0, 2), (-20, 0, 8)], 3)
y = model.tube('Y', [(15, 5, 2), (15, 5, 8)], 3)
z = model.tube('Z', [(22, -6, 2), (22, -6, 6)], 1.5)
model.combine('A', [p, x, y, z])""", 'A') + (100., 50., 7.)
        self.holes = triangles_of("""p = model.prism('P', [(-40, -20), (40, -20), (40, 20), (-40, 20)], 20)
x = model.tube('X', [(-20, 0, 3), (-20, 0, 11)], 3.1)
y = model.tube('Y', [(15, -5, 3), (15, -5, 11)], 3.1)
z = model.tube('Z', [(22, 6, 3), (22, 6, 11)], 1.6)
w = model.tube('W', [(30, 15, -11), (30, 15, 11)], 3.1)
model.combine('B', [p, x, y, z, w], operation='difference')""", 'B')

    def test_the_pins_find_their_holes(self):
        from solidworks_mcp.automation.assembly_transforms import apply, matrix16
        found, message = ask('mate_search', {'A': self.pins, 'B': self.holes})
        best = found['places'][0]
        self.assertEqual((len(best['pairs']), best['overlap_mm3'], best['relation']), (3, 0., 'CONTACT_OR_NEAR'), message)
        array = matrix16(best['at'], best['rotate'])
        for own, there in (((-20, 0, 2), (-20, 0, 10)), ((15, 5, 2), (15, -5, 10)), ((22, -6, 2), (22, 6, 10))):
            np.testing.assert_allclose(apply(array, np.add(own, (100, 50, 7)).tolist()), there, atol=.02)
        # Two pins fit the wrong way round as well: the part then goes into the plate.
        self.assertTrue(all(place['overlap_mm3'] > 1. for place in found['places'][1:]))
        self.assertEqual(ask('mate_search', {'A': self.holes, 'B': self.pins})[0]['places'][0]['pairs'][0]['of'], 'fixed')

    def test_overlaps_of_meshes(self):
        found, _ = ask('overlap', {'A': self.pins, 'B': self.holes, 'C': self.pins + (0., 0., 4.01)})
        rows = {(row['a'], row['b']): row for row in found['pairs']}
        # The pins of A in the plate and in the pins of C above it: two of r 3 from 2.01 to 8, one of r 1.5 from 2.01 to 6.
        circle = 32. * math.sin(math.tau / 64)                      # a unit circle of 64 segments
        self.assertAlmostEqual(rows['A', 'C']['overlap_mm3'], circle * (2 * 9 * 5.99 + 2.25 * 3.99), delta=.01)
        self.assertEqual(rows['A', 'C']['relation'], 'OVERLAP')
        self.assertEqual(rows['A', 'B']['relation'], 'SEPARATED')
        self.assertGreater(rows['A', 'B']['gap_at_least_mm'], 20.)


class StationTests(unittest.TestCase):
    def test_equal_points_beside_each_other(self):
        from manifold3d import Manifold
        body = Manifold.sphere(1., 128).scale([20., 15., 50.])
        found, _ = ask('stations', solid(body), axis='Z', at=[-30, -10, 10, 30], points=16)
        rows = [np.array(row['points']) for row in found['stations']]
        self.assertEqual({row.shape for row in rows}, {(16, 3)})
        for row, height in zip(rows, (-30, -10, 10, 30)):
            self.assertLess(np.abs(row[:, 2] - height).max(), 1e-3)
            share = math.sqrt(1 - (height / 50.) ** 2)
            self.assertLess(np.abs((row[:, 0] / 20.) ** 2 + (row[:, 1] / 15.) ** 2 - share ** 2).max(), 2e-3)
        for one, other in zip(rows, rows[1:]):                  # point k beside point k
            self.assertEqual([int(np.argmin(np.linalg.norm(other[:, :2] - point[:2], axis=1))) for point in one], list(range(16)))

    def test_an_open_skin_and_a_wrong_offset(self):
        from manifold3d import Manifold
        half = solid(Manifold.cylinder(60, 20, 20, 64))
        half = half[(half[:, :, 1] > -1e-6).all(axis=1) & (np.ptp(half[:, :, 2], axis=1) > 1.)]
        found, _ = ask('stations', half, at=[10, 50], points=9)
        self.assertFalse(found['stations'][0]['closed'])
        np.testing.assert_allclose(np.array(found['stations'][0]['points'])[:, :2],
                                   np.array(found['stations'][1]['points'])[:, :2], atol=1e-3)
        with self.assertRaises(ProgramError) as raised:
            ask('stations', half, at=[10, 70], points=9)
        self.assertEqual((raised.exception.code, raised.exception.details['at']), ('SECTION_EMPTY', 70.))


class ToolTests(unittest.TestCase):
    def test_files_zones_and_the_faces_kept_between_calls(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'bar.stl'
            write_stl(path, triangles_of(BAR, 'Bar'))
            kept = Path(folder) / 'faces.py'
            found, _ = mesh_geometry('cad_faces', str(path), save_path=str(kept))
            names = {}
            exec(kept.read_text(encoding='utf-8'), names)
            self.assertEqual(names['FACE_2_PLANE']['normal'], [0., 0., 1.])
            program = run_program(f"p = model.outline('P', model.plane('T', origin={names['FACE_2_PLANE']['origin']}, "
                                  f"normal=(0, 0, 1)), {names['FACE_2']!r})\nmodel.extrude('B', p, depth=1)")
            self.assertIn('B', draft_components(program))
            started = time.perf_counter()
            again, _ = mesh_geometry('cad_faces', str(path), faces=[1, 2])
            self.assertLess(time.perf_counter() - started, .5)
            self.assertEqual(len(again['faces']), 2)
            zone, _ = mesh_geometry('features', str(path), zone=[[-20, -8, -1], [-10, 8, 7]])
            self.assertIn(2.5, [row['radius'] for row in zone['holes']])
            both, _ = mesh_geometry('overlap', documents=[{'mesh_path': str(path)}, {'mesh_path': str(path), 'at': [0, 0, 5]}])
            self.assertEqual(both['pairs'][0]['relation'], 'OVERLAP')
            cases = ((dict(mode='cad_faces'), 'INVALID_ARGUMENT'),
                     (dict(mode='cad_faces', reference_mesh=str(path), faces=[400]), 'FACE_NOT_FOUND'),
                     (dict(mode='sketch', reference_mesh=str(path), plane={'plane': 'Front', 'offset': 90}), 'SECTION_EMPTY'),
                     (dict(mode='stations', reference_mesh=str(path)), 'INVALID_ARGUMENT'),
                     (dict(mode='sketch', reference_mesh=str(path), save_path='faces.json'), 'INVALID_PATH'))
            for call, code in cases:
                with self.subTest(code=code), self.assertRaises(ProgramError) as raised:
                    mesh_geometry(**call)
                self.assertEqual(raised.exception.code, code)

    def test_it_is_an_expert_tool_without_solidworks(self):
        tool = server._full_tool('mesh_geometry')
        calls = ({'mode': 'cad_faces', 'reference_mesh': 'C:/a.stl', 'types': ['plane'], 'transform': {'scale': 1000}},
                 {'mode': 'sketch', 'reference_mesh': 'C:/a.stl', 'plane': {'plane': 'Top', 'offset': 3}},
                 {'mode': 'stations', 'documents': [{'document_path': 'C:/a.SLDPRT'}], 'axis': 'X', 'at': [1, 2], 'points': 12},
                 {'mode': 'mate_search', 'documents': [{'mesh_path': 'C:/a.stl'}, {'mesh_path': 'C:/b.stl', 'at': [1, 2, 3]}]})
        for call in calls:
            jsonschema.validate(call, tool.inputSchema)
            self.assertTrue(server._is_com_free('mesh_geometry', call))
            self.assertFalse(server._is_effectively_mutating('mesh_geometry', call))
        self.assertLessEqual(len(tool.description), 1024)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'bar.stl'
            write_stl(path, triangles_of(BAR, 'Bar'))
            answer = asyncio.run(server._mcp_call_tool('expert_tools', {
                'action': 'call', 'name': 'mesh_geometry', 'arguments': {'mode': 'features', 'reference_mesh': str(path)}}))
            self.assertTrue(answer.structuredContent['success'], answer.structuredContent)
            json.dumps(answer.structuredContent)

    def test_the_old_tool_names_the_new_one(self):
        answer = asyncio.run(server._mcp_call_tool('probe_reference', {'reference_mesh': 'C:/a.stl', 'mode': 'cad_faces'}))
        self.assertIn("mesh_geometry(mode='cad_faces')", json.dumps(answer.structuredContent))


if __name__ == '__main__':
    unittest.main()
