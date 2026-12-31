"""compare_mesh without deviations that are not there; COM-free."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from solidworks_mcp import curved_mesh, facet_error, mesh_compare, reference_set
from solidworks_mcp.shape_program import ProgramError
from solidworks_mcp.shape_responses import compact_mesh_comparison
from solidworks_mcp.triangle_boxes import TriangleBoxes

FACES = ((0, 1, 3), (0, 3, 2), (4, 6, 7), (4, 7, 5), (0, 4, 5), (0, 5, 1), (2, 3, 7), (2, 7, 6), (0, 2, 6), (0, 6, 4),
         (1, 5, 7), (1, 7, 3))


def block(low, high):
    """Twelve outward triangles of an axis-aligned block."""
    x, y, z = low
    sx, sy, sz = np.subtract(high, low)
    corners = np.array([[x + i * sx, y + j * sy, z + k * sz] for i in (0, 1) for j in (0, 1) for k in (0, 1)], float)
    return np.array([corners[list(face)] for face in FACES])


def plate_with_blocks():
    mesh = [block((0, 0, -3), (200, 100, 0))]
    mesh += [block((80 + 4 * i, 30 + 4 * j, 0), (82 + 4 * i, 32 + 4 * j, .3)) for i in range(10) for j in range(10)]
    return np.vstack(mesh)


def tube(radius, height, sections, turn=0.):
    """A closed cylinder along Z of a given number of facets."""
    angles = np.linspace(0, 2 * np.pi, sections, endpoint=False) + turn
    ring = np.column_stack([radius * np.cos(angles), radius * np.sin(angles)])
    triangles = []
    for i in range(sections):
        a, b = ring[i], ring[(i + 1) % sections]
        low_a, low_b, top_a, top_b = (*a, 0.), (*b, 0.), (*a, height), (*b, height)
        triangles += [(low_a, low_b, top_b), (low_a, top_b, top_a), ((0, 0, 0), low_b, low_a),
                      ((0, 0, height), top_a, top_b)]
    return np.array(triangles, float)


def tube_normals(sections, turn=0., inside=False):
    """The normals of the faces of tube() at the corners of its facets."""
    angles = np.linspace(0, 2 * np.pi, sections, endpoint=False) + turn
    ring = np.column_stack([np.cos(angles), np.sin(angles), np.zeros(sections)]) * (-1 if inside else 1)
    rows = []
    for i in range(sections):
        a, b = ring[i], ring[(i + 1) % sections]
        rows += [(a, b, b), (a, b, a), ((0, 0, -1),) * 3, ((0, 0, 1),) * 3]
    return np.array(rows, float)


def bar(width, depth, height, radius, step, shift=0.):
    """(triangles, normals) of a bar along Y with rounded edges; its side at +X stands out by shift more."""
    outline, around = [], []
    for sx, sz, start in ((1, 1, 0.), (-1, 1, 90.), (-1, -1, 180.), (1, -1, 270.)):
        for a in np.radians(np.arange(start, start + 90. + 1e-9, step)):
            outline.append((sx * (width / 2 - radius) + (shift if sx > 0 else 0.) + radius * np.cos(a),
                            sz * (depth / 2 - radius) + radius * np.sin(a)))
            around.append((np.cos(a), 0., np.sin(a)))
    outline, around = np.array(outline), np.array(around)
    count, rows, normals = len(outline), [], []
    low = np.column_stack([outline[:, 0], np.zeros(count), outline[:, 1]])
    high = low + [0, height, 0]
    for i in range(count):
        j = (i + 1) % count
        rows += [(low[i], high[j], low[j]), (low[i], high[i], high[j])]
        normals += [(around[i], around[j], around[j]), (around[i], around[i], around[j])]
        if 0 < i < count - 1:
            rows += [(high[0], high[i + 1], high[i]), (low[0], low[i], low[i + 1])]
            normals += [((0, 1, 0),) * 3, ((0, -1, 0),) * 3]
    return np.array(rows), np.array(normals, float)


def volume(triangles):
    return float(np.einsum('ij,ij->', triangles[:, 0], np.cross(triangles[:, 1], triangles[:, 2]))) / 6.


def write_stl(path, triangles):
    data = np.zeros(len(triangles), np.dtype([('normal', '<f4', 3), ('corners', '<f4', (3, 3)), ('flags', '<u2')]))
    data['corners'] = triangles
    Path(path).write_bytes(b'\0' * 80 + np.uint32(len(triangles)).tobytes() + data.tobytes())
    return str(path)


def as_model(*bodies):
    triangles = np.vstack([item for _, item in bodies])
    return {'triangles': triangles, 'bodies': [name for name, _ in bodies],
            'body': np.concatenate([np.full(len(item), i) for i, (_, item) in enumerate(bodies)]),
            'faces': np.arange(len(triangles)) // 2}


class NearestPointTests(unittest.TestCase):
    def test_points_on_a_plate_among_small_blocks_are_on_it(self):
        points = np.array([[83. + 4 * i, 33. + 4 * j, 0.] for i in range(9) for j in range(9)])
        surface = mesh_compare.Surface(plate_with_blocks(), .35)
        self.assertGreater(np.abs(surface.signed_distance(points, exact=False)[0]).max(), 1.)       # the old answer
        signed, nearest = surface.signed_distance(points)
        self.assertLess(np.abs(signed).max(), .001)
        self.assertTrue(np.all(surface.normals[nearest] @ [0, 0, 1] > .99))

    def test_a_mesh_lies_on_itself(self):
        mesh = plate_with_blocks()
        points, _, _, spacing = mesh_compare.sample_surface(mesh, .05, cap=30000)
        signed, _ = mesh_compare.Surface(mesh, max(spacing, .35)).signed_distance(points)
        self.assertLess(np.abs(signed).max(), .005)

    def test_the_second_look_keeps_side_and_triangle(self):
        surface = mesh_compare.Surface(plate_with_blocks(), .35)
        for height in (.12, -.12):
            points = np.array([[83. + 4 * i, 33. + 4 * j, height] for i in range(9) for j in range(9)])
            signed, nearest = surface.signed_distance(points)
            np.testing.assert_allclose(signed, height, atol=.001)
            self.assertTrue(np.all(surface.triangles[nearest][:, :, 2] == 0))

    def test_the_answers_are_the_true_distances(self):
        rng = np.random.default_rng(3)
        mesh = plate_with_blocks()
        surface = mesh_compare.Surface(mesh, .35)
        points = np.column_stack([rng.uniform(75, 125, 400), rng.uniform(25, 75, 400), rng.uniform(-1, 3, 400)])
        found = np.abs(surface.signed_distance(points)[0])
        true = np.full(len(points), np.inf)
        for triangle in mesh:
            spread = np.broadcast_to(triangle, (len(points), 3, 3))
            closest = mesh_compare._closest_on_triangles(points, spread[:, 0], spread[:, 1], spread[:, 2])
            true = np.minimum(true, np.linalg.norm(points - closest, axis=1))
        self.assertLess(np.abs(found - true).max(), .0011)

    def test_many_points_give_the_same_answer_in_threads(self):
        surface = mesh_compare.Surface(plate_with_blocks(), .35)
        points = mesh_compare.sample_surface(plate_with_blocks(), .01, cap=40000)[0] + [0, 0, .2]
        whole = surface.signed_distance(points)
        with patch.object(mesh_compare, 'CHUNK', 10 ** 9):
            alone = surface.signed_distance(points)
        np.testing.assert_array_equal(whole[0], alone[0])
        np.testing.assert_array_equal(whole[1], alone[1])

    def test_boxes_against_every_triangle(self):
        rng = np.random.default_rng(5)
        triangles = rng.uniform(-50, 50, (900, 1, 3)) + rng.normal(0, 10 ** rng.uniform(-2, 1.3, (900, 1, 1)),
                                                                   (900, 3, 3))
        points, reach = rng.uniform(-60, 60, (150, 3)), rng.uniform(0, 15, 150)
        owner, triangle = TriangleBoxes(triangles).within(points, reach)
        low, high = triangles.min(axis=1), triangles.max(axis=1)
        gap = np.maximum(np.maximum(low[None] - points[:, None], points[:, None] - high[None]), 0)
        expected = np.argwhere((gap * gap).sum(axis=2) < (reach * reach)[:, None])
        self.assertEqual(sorted(zip(owner.tolist(), triangle.tolist())), sorted(map(tuple, expected.tolist())))
        self.assertTrue(np.all(np.diff(owner) >= 0))
        self.assertEqual(len(TriangleBoxes(triangles).within(np.zeros((0, 3)), np.zeros(0))[0]), 0)


class FacetTests(unittest.TestCase):
    def test_the_error_of_a_cylinder(self):
        for sections in (24, 64):
            rises, sinks = facet_error.facet_errors(tube(20., 30., sections))
            self.assertAlmostEqual(rises.max(), 20. * (1 - np.cos(np.pi / sections)), delta=2e-4)
            self.assertEqual(sinks.max(), 0.)

    def test_flat_faces_have_none(self):
        self.assertEqual(facet_error.facet_errors(plate_with_blocks())[0].max(), 0.)

    def test_a_sphere(self):
        import trimesh
        sphere = trimesh.creation.icosphere(subdivisions=3, radius=10)
        triangles = np.asarray(sphere.triangles)
        rises, _ = facet_error.facet_errors(triangles)
        true = 10. - np.linalg.norm(triangles.mean(axis=1), axis=1)
        self.assertGreater(rises.min(), .8 * true.min())
        self.assertLess(rises.max(), 1.1 * true.max())

    def compare(self, model, reference, normals=None, tolerance=.3, spacing=.5, **options):
        return mesh_compare.compare_meshes({**as_model(('Body', model)), 'normals': normals}, reference,
                                           tolerance_mm=tolerance, spacing_mm=spacing, metrics=['subtolerance'], **options)

    def offsets(self, answer):
        return [(round(item['area_mm2']), item['mean_signed_mm']) for item in answer['findings']
                if item['kind'] == 'SUBTOL_SYSTEMATIC']

    def test_the_facets_of_the_reference_are_not_an_offset_of_the_model(self):
        reference, model = tube(20., 30., 24), tube(20., 30., 720)          # facets 0.171 mm inside the cylinder
        self.assertEqual(self.offsets(self.compare(model, reference, tube_normals(720))), [])
        # Without the normals of the model nothing tells whether its face is bent: the offset is reported.
        self.assertTrue(self.offsets(self.compare(model, reference)))

    def test_a_real_offset_is_still_found(self):
        found = self.compare(tube(20.25, 30., 720), tube(20., 30., 64), tube_normals(720))
        self.assertTrue(self.offsets(found))
        self.assertAlmostEqual(found['reference_facets']['max_mm'], .0241, delta=.001)

    def test_a_flat_side_between_two_rounds(self):
        # 29.12.2026: its neighbours turn from it as the facets of a curve do; the offset of the whole side was taken for
        # the error of a facet 24 mm wide.
        reference = bar(40, 30, 20, 3, 10.)[0]
        self.assertGreater(facet_error.facet_errors(reference)[0].max(), .3)
        for shift in (.08, -.08):
            triangles, normals = bar(40, 30, 20, 3, 10., shift)
            found = self.offsets(self.compare(triangles, reference, normals, .2, .35))
            self.assertEqual(len(found), 1)
            self.assertGreater(found[0][0], 450)                              # of 24 x 20 mm and a little of the rounds
            self.assertAlmostEqual(found[0][1], shift, delta=.003)
        same = self.compare(reference, reference, bar(40, 30, 20, 3, 10.)[1], .2, .35)
        self.assertEqual(self.offsets(same), [])
        self.assertAlmostEqual(same['reference_facets']['max_mm'], 3 * (1 - np.cos(np.radians(5))), delta=2e-4)


class CurvedFaceTests(unittest.TestCase):
    """The model is measured on its faces, not on the facets that show them."""

    def test_a_cylinder_and_its_ends(self):
        for sections in (12, 24):
            triangles, parents = curved_mesh.refine(tube(20., 30., sections), tube_normals(sections), .002)
            place = triangles.reshape(-1, 3)
            wall = np.abs(triangles[:, :, 2] - triangles[:, :1, 2]).max(axis=1) > 0
            self.assertLess(np.abs(np.hypot(*place[np.repeat(wall, 3)][:, :2].T) - 20.).max(), .02 if sections == 12 else 2e-3)
            # The flat ends reach the rim of the true circle, and the whole stays closed.
            self.assertAlmostEqual(volume(triangles), np.pi * 400 * 30, delta=np.pi * 400 * 30 * (2e-3 if sections == 12 else 3e-4))
            corner = facet_error._corners(triangles)
            low, high = np.minimum(corner, np.roll(corner, -1, 1)), np.maximum(corner, np.roll(corner, -1, 1))
            uses = np.unique(np.column_stack([low.reshape(-1), high.reshape(-1)]), axis=0, return_counts=True)[1]
            self.assertEqual(set(uses.tolist()), {2})
            normals = tube_normals(sections)[parents].mean(axis=1)
            cross = np.cross(triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0])
            self.assertTrue(np.all(np.einsum('ij,ij->i', cross, normals) > 0))

    def test_a_hole_and_flat_faces(self):
        wall = np.arange(4 * 24) % 4 < 2
        hole = tube(5., 10., 24)[wall][:, ::-1]
        triangles, _ = curved_mesh.refine(hole, tube_normals(24, inside=True)[wall][:, ::-1], .001)
        self.assertLess(np.abs(np.hypot(*triangles.reshape(-1, 3)[:, :2].T) - 5.).max(), 1e-3)
        plate = plate_with_blocks()
        cross = np.cross(plate[:, 1] - plate[:, 0], plate[:, 2] - plate[:, 0])
        normals = np.repeat((cross / np.linalg.norm(cross, axis=1)[:, None])[:, None], 3, axis=1)
        same, parents = curved_mesh.refine(plate, normals, .001)
        self.assertEqual(len(same), len(plate))
        np.testing.assert_array_equal(plate[parents], same)

    def test_surfaces_bent_both_ways(self):
        import trimesh
        ball = trimesh.creation.icosphere(subdivisions=2, radius=10)
        corners = np.asarray(ball.triangles)
        triangles, _ = curved_mesh.refine(corners, corners / 10., .002)
        middle = np.linalg.norm(triangles.mean(axis=1), axis=1)
        self.assertGreater(10. - np.linalg.norm(corners.mean(axis=1), axis=1).min(), .1)
        self.assertLess(np.abs(middle - 10.).max(), .003)
        # A saddle z = (x2 - y2) / 40: over a facet it rises on one side and sinks on the other.
        grid = np.linspace(-10, 10, 9)
        height = lambda x, y: (x * x - y * y) / 40.
        rows = [[(a, b), (a + 2.5, b), (a + 2.5, b + 2.5)] for a in grid[:-1] for b in grid[:-1]]
        rows += [[(a, b), (a + 2.5, b + 2.5), (a, b + 2.5)] for a in grid[:-1] for b in grid[:-1]]
        flat = np.array(rows)
        saddle = np.dstack([flat, height(flat[..., 0], flat[..., 1])])
        normals = np.dstack([-flat[..., 0] / 20., flat[..., 1] / 20., np.ones(flat.shape[:2])])
        normals /= np.linalg.norm(normals, axis=2, keepdims=True)
        triangles, parents = curved_mesh.refine(saddle, normals, .001)
        middle = triangles.mean(axis=1)
        self.assertGreater(len(triangles), len(saddle))
        self.assertLess(np.abs(middle[:, 2] - height(middle[:, 0], middle[:, 1])).max(), .002)
        # The same bend over facets of another mesh of the saddle.
        coarse = np.array([[(-5., -5.), (5., -5.), (5., 5.)], [(-5., -5.), (5., 5.), (-5., 5.)]])
        coarse = np.dstack([coarse, height(coarse[..., 0], coarse[..., 1])])
        points, owner, _, _ = mesh_compare.sample_surface(coarse, .5)
        nearest = np.argmin(np.linalg.norm(saddle.mean(axis=1)[None, :, :2] - points[:, None, :2], axis=2), axis=1)
        bends = curved_mesh.bending(saddle, normals)[nearest]
        found = curved_mesh.stand_off(coarse[owner], points, bends, 60.)
        true = height(points[:, 0], points[:, 1]) - points[:, 2]
        self.assertGreater(np.abs(true).max(), .5)
        self.assertLess(np.abs(found - true).max(), .06)
        self.assertEqual(np.abs(curved_mesh.stand_off(coarse[owner], points, bends * 10, 25.)).max(), 0.)

    def test_two_bodies_that_touch_stay_apart(self):
        rod, normals = tube(5., 10., 24), tube_normals(24)
        rows = np.vstack([rod, rod + [0, 0, 10.]])
        triangles, parents = curved_mesh.refine(rows, np.vstack([normals, normals]), .001, np.repeat([0, 1], len(rod)))
        for body in (0, 1):
            self.assertAlmostEqual(volume(triangles[parents // len(rod) == body]), np.pi * 250, delta=.3)

    def test_a_coarse_model_against_a_fine_reference(self):
        # The display mesh of a hull part stood off its own STL by 0.1 mm.
        fine, (coarse, normals) = bar(40, 30, 20, 12, 1.)[0], bar(40, 30, 20, 12, 15.)
        flat = mesh_compare.compare_meshes(as_model(('Bar', coarse)), fine, tolerance_mm=.05, metrics=['distance'])
        true = mesh_compare.compare_meshes({**as_model(('Bar', coarse)), 'normals': normals}, fine, tolerance_mm=.05,
                                           metrics=['distance'])
        for side in ('model_to_reference', 'reference_to_model'):
            self.assertGreater(flat[side]['max_mm'], .1)
            self.assertLess(true[side]['max_mm'], .003)
        self.assertEqual((flat['clusters'] != [], true['clusters']), (True, []))

    def test_a_mesh_without_a_face_behind_it(self):
        rng = np.random.default_rng(3)
        triangles = rng.uniform(-5, 5, (40, 3, 3))
        for normals in (np.zeros((40, 3, 3)), -np.repeat(np.cross(triangles[:, 1] - triangles[:, 0],
                                                                  triangles[:, 2] - triangles[:, 0])[:, None], 3, axis=1)):
            same, parents = curved_mesh.refine(triangles, normals, .001)
            np.testing.assert_array_equal(triangles[parents], same)
            self.assertEqual(np.abs(curved_mesh.bending(triangles, normals)).max(), 0.)
        few, _ = curved_mesh.refine(tube(20., 30., 24), tube_normals(24), 1e-6, most=500)
        self.assertLessEqual(len(few), 500)


class EdgeTests(unittest.TestCase):
    """A corner of a section found on one mesh only is no moved, missing or extra edge when both surfaces have it."""
    ROD = """rod = model.tube('Blank', [(0, 0, 0), (0, {long}, 0)], {r})
model.thread('Bolt', rod, radius={r}, pitch=3, length=9, depth={deep}, center=(0, {at}, 0), profile='v60', starts=2, lead_in=1)
"""

    def rod(self, long=15, r=7, deep=1.2, at=3):
        from solidworks_mcp.shape_draft import draft_components, item_triangles
        from solidworks_mcp.shape_program import run_program
        code = self.ROD.format(long=long, r=r, deep=deep, at=at)
        return np.asarray(item_triangles(draft_components(run_program(code))['Bolt']), float)

    def edges(self, model, reference):
        found = mesh_compare.compare_meshes(as_model(('Bolt', model)), reference, tolerance_mm=.03, metrics=['creases'])
        return sorted({item['kind'] for item in found['findings']}), found['creases']

    def test_the_turns_of_a_thread_against_the_same_thread(self):
        # The same surface within 0.001 mm in other triangles: of two turns alike a corner took the next one, 1 to 3 mm off.
        model, reference = self.rod(), self.rod(15.0005, 7.0004)
        kinds, creases = self.edges(model, reference)
        self.assertEqual((kinds, creases['matched_share']), ([], 1.))
        with patch.object(mesh_compare.features, 'on_both', lambda creases, members, *rest: np.zeros(len(members), bool)):
            self.assertLess(self.edges(model, reference)[1]['matched_share'], 1.)

    def test_a_thread_that_moved_or_is_less_deep(self):
        model = self.rod()
        for change in ({'at': 3.5}, {'deep': 1.}):
            self.assertIn('CREASE_SHIFT', self.edges(model, self.rod(**change))[0], change)

    def test_what_counts_as_the_same_place(self):
        from solidworks_mcp import mesh_features
        surface = SimpleNamespace(signed_distance=lambda points: (points[:, 2], None))
        around = np.zeros((4, 5, 3))
        around[:, 1, 2] = (.04, -.11, .04, .11)         # how far one point of the line lies off the other surface
        creases = {'around': around, 'turn_deg': np.array([20., 90., -30., 170.])}
        self.assertEqual(mesh_features.on_both(creases, np.arange(4), surface, .1).tolist(), [True, False, True, False])
        self.assertEqual(mesh_features.on_both(creases, np.array([0, 2]), surface, .07).tolist(), [False, False])

    def test_the_line_on_both_sides_of_a_corner(self):
        from solidworks_mcp import mesh_features
        corner, = mesh_features.polyline_corners(np.array([(0., 0.), (10., 0.), (10., 10.)]), False, window_mm=2., sides=True)
        np.testing.assert_allclose(corner['around'], [(9, 0), (9.5, 0), (10, 0), (10, .5), (10, 1)], atol=.11)
        self.assertNotIn('around', mesh_features.polyline_corners(np.array([(0., 0.), (10., 0.), (10., 10.)]), False)[0])


class ReferenceSetTests(unittest.TestCase):
    LEFT, RIGHT = block((0, 0, 0), (30, 20, 10)), block((30, 0, 0), (60, 20, 10))
    BAR = block((0, 0, 0), (60, 20, 10))

    def halves(self, model, reference, parts, **options):
        return mesh_compare.compare_meshes(as_model(('Bar', model)), reference, tolerance_mm=.2,
                                           reference_parts=parts, **options)

    def test_two_halves_of_a_bar_differ_in_nothing(self):
        parts = np.repeat([0, 1], 12)
        result = self.halves(self.BAR, np.vstack([self.LEFT, self.RIGHT]), parts)
        self.assertEqual(result['clusters'], [])
        self.assertEqual(result['findings'], [])
        self.assertLess(result['reference_to_model']['max_mm'], .021)
        self.assertGreater(result['samples']['inside_model']['reference'], 0)
        self.assertEqual({item['covered_share'] for item in result['references'].values()}, {1.})
        # As one mesh the faces of the cut are 5 mm deep in the model, and its seams are creases the model lacks.
        old = mesh_compare.compare_meshes(as_model(('Bar', self.BAR)), np.vstack([self.LEFT, self.RIGHT]),
                                          tolerance_mm=.2)
        self.assertGreater(old['reference_to_model']['max_mm'], 4.)
        self.assertIn('CREASE_MISSING', [item['kind'] for item in old['findings']])

    def test_ignore_inside_leaves_inner_faces_of_one_mesh_out(self):
        reference = np.vstack([self.LEFT, self.RIGHT])
        result = mesh_compare.compare_meshes(as_model(('Bar', self.BAR)), reference, tolerance_mm=.2,
                                             metrics=['distance'], ignore_inside=True)
        self.assertLess(result['reference_to_model']['max_mm'], .2)

    def test_a_missing_half_is_named(self):
        parts = np.repeat([0, 1], 12)
        result = self.halves(self.LEFT, np.vstack([self.LEFT, self.RIGHT]), parts)
        entries = [{'path': r'C:\left.stl', 'placed': True}, {'path': r'C:\right.stl', 'placed': True}]
        report = reference_set.report(entries, result['references'])
        self.assertEqual([item['reference'] for item in report['not_in_model']], ['right.stl'])
        self.assertEqual(report['incomplete'], [])

    def test_items_of_every_shape(self):
        self.assertEqual(reference_set.as_items(['a.stl', {'path': 'b.stl'}]), [{'path': 'a.stl'}, {'path': 'b.stl'}])
        self.assertEqual(reference_set.as_items({'Arm': 'a.stl', 'Leg': {'path': 'b.stl', 'transform': {'scale': 2}}}),
                         [{'path': 'a.stl', 'component': 'Arm'},
                          {'path': 'b.stl', 'transform': {'scale': 2}, 'component': 'Leg'}])

    def test_wrong_items(self):
        for items in ([], [{'transform': {}}], [{'path': 'x.stl', 'at': 1}], [{'path': 'x.stl', 'component': ''}]):
            with self.assertRaises(ProgramError) as raised:
                reference_set.load(items)
            self.assertEqual(raised.exception.code, 'INVALID_ARGUMENT')
        with self.assertRaises(ProgramError) as raised:
            reference_set.load([r'C:\nowhere\x.stl'])
        self.assertEqual(raised.exception.code, 'REFERENCE_NOT_FOUND')

    def test_small_clusters_without_the_area_threshold(self):
        model = np.vstack([self.BAR, block((10, 5, 10), (10.6, 5.6, 11))])
        reference = self.BAR
        usual = mesh_compare.compare_meshes(as_model(('Bar', model)), reference, .2, metrics=['distance'],
                                            spacing_mm=1.)
        every = mesh_compare.compare_meshes(as_model(('Bar', model)), reference, .2, metrics=['distance'],
                                            spacing_mm=1., every_cluster=True)
        self.assertEqual(usual['clusters'], [])
        self.assertGreater(usual['cluster_counts']['dropped_below_area'], 0)
        self.assertGreater(len(every['clusters']), 0)
        self.assertEqual(every['cluster_counts']['dropped_below_area'], 0)


class PlacedTests(unittest.TestCase):
    """Meshes of parts at the components of an assembly."""

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.arm = write_stl(Path(self.folder.name) / 'Arm.stl', block((0, 0, 0), (10, 10, 10)))
        self.leg = write_stl(Path(self.folder.name) / 'Leg.stl', block((0, 0, 0), (5, 20, 5)))

    PLACES = {'Arm-1': {'part': 'Arm', 'matrix': [[1, 0, 0, 100.], [0, 1, 0, 0.], [0, 0, 1, 0.]]},
              'Arm-2': {'part': 'Arm', 'matrix': [[0, -1, 0, 0.], [1, 0, 0, 0.], [0, 0, 1, 50.]]}}

    def test_a_part_goes_to_each_of_its_components(self):
        triangles, info, parts, entries = reference_set.join(reference_set.load({'Arm': self.arm}), self.PLACES)
        self.assertEqual([entry['component'] for entry in entries], ['Arm-1', 'Arm-2'])
        np.testing.assert_allclose(triangles[parts == 0].reshape(-1, 3).min(axis=0), [100, 0, 0], atol=1e-5)
        np.testing.assert_allclose(triangles[parts == 1].reshape(-1, 3).min(axis=0), [-10, 0, 50], atol=1e-5)
        self.assertEqual(info['triangles'], 24)

    def test_a_component_the_model_lacks_is_reported(self):
        loaded = reference_set.load({'Arm-1': self.arm, 'Leg': self.leg})
        *_, entries = reference_set.join(loaded, self.PLACES)
        report = reference_set.report(entries, {0: {'samples': 5, 'covered_share': 1.}}, ['Arm-1', 'Arm-2'])
        self.assertEqual([item['reference'] for item in report['not_in_model']], ['Leg'])
        self.assertEqual(report['without_reference'], ['Arm-2'])
        self.assertEqual(reference_set.compact(report), {
            'meshes': 2, 'not_in_model': [{'reference': 'Leg', 'reason': 'the model has no such component'}],
            'without_reference': ['Arm-2']})

    def test_no_mesh_belongs_to_the_model(self):
        with self.assertRaises(ProgramError) as raised:
            reference_set.join(reference_set.load({'Leg': self.leg}), self.PLACES)
        self.assertEqual(raised.exception.code, 'REFERENCE_NOT_PLACED')
        with self.assertRaises(ProgramError) as raised:
            reference_set.join(reference_set.load({'Leg': self.leg}), None)
        self.assertEqual(raised.exception.code, 'INVALID_ARGUMENT')


class ToolTests(unittest.TestCase):
    """compare_mesh itself with the model of a part, and what the schema takes."""

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        root = Path(self.folder.name)
        self.left = write_stl(root / 'left.stl', block((0, 0, 0), (30, 20, 10)))
        self.right = write_stl(root / 'right.stl', block((0, 0, 0), (30, 20, 10)))
        self.part = str(root / 'bar.SLDPRT')

    def compare(self, model, scope, places=None, **options):
        from solidworks_mcp.automation import mesh_reference
        with patch.object(mesh_reference, 'compared_model', return_value=(object(), None, 'r1', model, scope)), \
                patch.object(mesh_reference, 'component_places', return_value=places), \
                patch.object(mesh_reference, 'face_owners', return_value={}):
            return mesh_reference.compare_mesh(SimpleNamespace(), self.part, views=[], directory=self.folder.name,
                                               **options)

    def test_halves_with_their_own_transforms(self):
        meshes = [{'path': self.left}, {'path': self.right, 'transform': {'translate': [30, 0, 0]}}]
        data = self.compare(as_model(('Bar', block((0, 0, 0), (60, 20, 10)))), {'kind': 'part'},
                            reference_meshes=meshes)
        self.assertEqual((data['clusters'], data['findings']), ([], []))
        self.assertEqual(data['references']['not_in_model'], [])
        self.assertEqual(compact_mesh_comparison(data)['references'], {'meshes': 2})
        # Without its transform the second half lies on the first: half of the bar has no reference.
        wrong = self.compare(as_model(('Bar', block((0, 0, 0), (60, 20, 10)))), {'kind': 'part'},
                             reference_mesh=[self.left, self.right])
        self.assertIn('MODEL_OUTSIDE_REFERENCE', [item['kind'] for item in wrong['clusters']])

    def test_the_parts_of_an_assembly(self):
        model = {**as_model(('Left-1:Body', block((0, 0, 0), (30, 20, 10)))), 'labelled': True}
        places = {'Left-1': {'part': 'Left', 'matrix': None}}
        data = self.compare(model, {'kind': 'assembly'}, places,
                            reference_meshes=reference_set.as_items({'Left': self.left, 'Right': self.right}))
        self.assertEqual([item['reference'] for item in data['references']['not_in_model']], ['Right'])
        self.assertEqual(data['clusters'], [])

    def test_one_or_the_other(self):
        for options in ({}, {'reference_mesh': self.left, 'reference_meshes': [{'path': self.right}]},
                        {'reference_mesh': self.left, 'clusters': 'most'}):
            with self.assertRaises(ProgramError) as raised:
                self.compare(as_model(('Bar', block((0, 0, 0), (30, 20, 10)))), {'kind': 'part'}, **options)
            self.assertEqual(raised.exception.code, 'INVALID_ARGUMENT')

    def test_the_schema_takes_the_new_arguments(self):
        import jsonschema
        from solidworks_mcp import server
        schema = server._full_tool('compare_mesh').inputSchema
        for given in ({'reference_mesh': [self.left, {'path': self.right, 'transform': {'scale': 2}}]},
                      {'reference_mesh': {'Arm': self.left}}, {'reference_mesh': self.left, 'ignore_inside': True},
                      {'reference_meshes': [{'path': self.left, 'component': 'Arm-1'}], 'clusters': 'all'}):
            call = server._legacy_shapes('compare_mesh', {'document_path': self.part, **given})
            jsonschema.validate(call, schema)
            self.assertNotIsInstance(call.get('reference_mesh'), (list, dict))


if __name__ == '__main__':
    unittest.main()
