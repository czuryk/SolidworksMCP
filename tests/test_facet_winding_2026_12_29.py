"""Facets turned alike and out of their solid (solidworks_mcp/facet_winding.py): the drafts of knitted solids, the
reference of compare_mesh and import_file. trimesh.repair walked from facet to facet in Python: 11 s for one hull."""

import time
import unittest

import numpy as np
import trimesh

from solidworks_mcp.facet_winding import outward, turned_alike


def volume(vertices, faces):
    corners = np.asarray(vertices, float)[faces]
    return float(np.einsum('ij,ij->i', corners[:, 0], np.cross(corners[:, 1], corners[:, 2])).sum() / 6.)


def joined(*items):
    """One mesh from (mesh, shift, whether it is inside out)."""
    points, faces, at = [], [], 0
    for mesh, shift, over in items:
        points.append(np.asarray(mesh.vertices, float) + shift)
        faces.append((np.asarray(mesh.faces)[:, ::-1] if over else np.asarray(mesh.faces)) + at)
        at += len(mesh.vertices)
    return np.vstack(points), np.vstack(faces)


class TurnedAlikeTests(unittest.TestCase):
    def test_a_sheet_turned_at_random(self):
        grid = np.arange(12 * 12).reshape(12, 12)
        quads = np.stack([grid[:-1, :-1], grid[1:, :-1], grid[1:, 1:], grid[:-1, 1:]], axis=-1).reshape(-1, 4)
        faces = np.vstack([quads[:, [0, 1, 2]], quads[:, [0, 2, 3]]])
        turned = np.random.default_rng(3).random(len(faces)) < .3
        spoiled = faces.copy()
        spoiled[turned] = spoiled[turned][:, ::-1]
        found, piece, count = turned_alike(spoiled)
        self.assertEqual((count, int(piece.max())), (int(turned.sum()), 0))      # the way most of them face stays
        np.testing.assert_array_equal(np.sort(found, axis=1), np.sort(faces, axis=1))
        at = np.column_stack([np.repeat(np.arange(12.), 12), np.tile(np.arange(12.), 12), np.zeros(144)])
        up = np.cross(at[found][:, 1] - at[found][:, 0], at[found][:, 2] - at[found][:, 0])[:, 2]
        self.assertTrue((up > 0).all())

    def test_nothing_to_turn_leaves_the_facets_alone(self):
        ball = trimesh.creation.icosphere(subdivisions=2)
        found, piece, count = turned_alike(ball.faces)
        self.assertEqual((count, int(piece.max())), (0, 0))
        np.testing.assert_array_equal(found, ball.faces)
        self.assertEqual(len(turned_alike(np.zeros((0, 3), int))[0]), 0)

    def test_an_edge_of_three_facets_joins_nothing(self):
        # Two boxes that share an edge: four facets meet there, and each box is a piece of its own.
        one, two = trimesh.creation.box((2, 2, 2)), trimesh.creation.box((2, 2, 2))
        points, faces = joined((one, np.zeros(3), False), (two, np.array([2., 2., 0]), True))
        _, first = np.unique(points.round(6), axis=0, return_inverse=True)
        points = np.unique(points.round(6), axis=0)
        faces = first.reshape(-1)[faces]
        self.assertEqual(int(turned_alike(faces)[1].max()), 1)
        self.assertAlmostEqual(volume(points, outward(points, faces)), 16., places=9)

    def test_a_one_sided_strip_stays(self):
        count, faces = 20, []
        for i in range(count):
            a, b = 2 * i, 2 * i + 1
            c, d = (2 * i + 2, 2 * i + 3) if i < count - 1 else (1, 0)
            faces += [(a, c, b), (b, c, d)]
        found, piece, turned = turned_alike(faces)
        self.assertEqual((turned, int(piece.max())), (0, 0))
        np.testing.assert_array_equal(found, faces)


class OutwardTests(unittest.TestCase):
    def test_closed_meshes_with_facets_turned_at_random(self):
        rng = np.random.default_rng(1)
        for mesh in (trimesh.creation.box((3, 4, 5)), trimesh.creation.icosphere(subdivisions=3, radius=7.),
                     trimesh.creation.torus(10., 3., major_sections=48, minor_sections=24),
                     trimesh.creation.annulus(3., 5., 9.)):
            for share in (0., .1, .5, .9, 1.):
                faces = np.asarray(mesh.faces).copy()
                turn = rng.random(len(faces)) < share
                faces[turn] = faces[turn][:, ::-1]
                self.assertAlmostEqual(volume(mesh.vertices, outward(mesh.vertices, faces)) / mesh.volume, 1., places=9)

    def test_islands_and_cavities(self):
        """A piece in no other one faces out, what it holds is turned with it or stays: trimesh made one island inside
        out (one sign for the whole mesh) or a solid of a cavity (a sign for every piece)."""
        ball, hole, core = (trimesh.creation.icosphere(subdivisions=2, radius=r) for r in (5., 3., 1.))
        box, here, far = trimesh.creation.box((2, 2, 2)), np.zeros(3), np.array([20., 0., 0.])
        shell = ball.volume - hole.volume
        for items, wanted in (([(ball, here, False), (box, far, True)], ball.volume + 8.),
                              ([(ball, here, True), (box, far, False)], ball.volume + 8.),
                              ([(ball, here, False), (hole, here, True)], shell),
                              ([(ball, here, True), (hole, here, False)], shell),
                              ([(ball, here, True), (hole, here, False), (core, here, True)], shell + core.volume),
                              ([(ball, here, False), (hole, here, True), (box, far, True)], shell + 8.)):
            points, faces = joined(*items)
            self.assertAlmostEqual(volume(points, outward(points, faces)), wanted, places=6)

    def test_open_pieces_are_only_turned_alike(self):
        box = trimesh.creation.box((2, 2, 2))
        faces = np.asarray(box.faces)[2:]
        np.testing.assert_array_equal(outward(box.vertices, faces), faces)
        over = faces[:, ::-1]
        np.testing.assert_array_equal(outward(box.vertices, over), over)

    def test_a_fine_mesh_takes_no_walk(self):
        mesh = trimesh.creation.torus(10., 3., major_sections=256, minor_sections=128)
        faces = np.asarray(mesh.faces).copy()
        faces[::3] = faces[::3][:, ::-1]
        started = time.perf_counter()
        found = outward(mesh.vertices, faces)
        self.assertLess(time.perf_counter() - started, 1.5)         # 65 536 facets: 0.1 s, trimesh 8 s
        self.assertAlmostEqual(volume(mesh.vertices, found) / mesh.volume, 1., places=9)


class UsersOfItTests(unittest.TestCase):
    def test_a_knitted_solid_from_facets_of_any_way_round(self):
        from solidworks_mcp.shape_sheets import closed_solid, oriented_normals
        mesh = trimesh.creation.icosphere(subdivisions=3, radius=4.)
        faces = np.asarray(mesh.faces).copy()
        faces[::2] = faces[::2][:, ::-1]
        solid = closed_solid(np.asarray(mesh.vertices, float), faces)
        self.assertAlmostEqual(solid.volume() / mesh.volume, 1., places=5)
        self.assertIsNone(closed_solid(np.asarray(mesh.vertices, float), faces[1:]))
        wound, normals = oriented_normals(np.asarray(mesh.vertices, float), faces)
        out = np.einsum('ij,ij->i', normals, np.asarray(mesh.vertices) / 4.)
        self.assertTrue((out > .99).all() or (out < -.99).all())
        self.assertAlmostEqual(abs(volume(mesh.vertices, wound)) / mesh.volume, 1., places=9)

    def test_import_keeps_a_cavity(self):
        from solidworks_mcp.automation.mesh_import import clean_triangles
        ball, hole = (trimesh.creation.icosphere(subdivisions=2, radius=r) for r in (5., 3.))
        points, faces = joined((ball, np.zeros(3), False), (hole, np.zeros(3), True))
        triangles, report = clean_triangles(points[faces])
        self.assertAlmostEqual(report['volume_mm3'], ball.volume - hole.volume, places=3)
        self.assertEqual((report['facets_reoriented'], report['watertight'], report['bodies']), (0, True, 2))
        faces[5] = faces[5][::-1]
        triangles, report = clean_triangles(points[faces])
        self.assertEqual((report['facets_reoriented'], report['winding_was_consistent']), (1, False))
        self.assertAlmostEqual(report['volume_mm3'], ball.volume - hole.volume, places=3)


if __name__ == '__main__':
    unittest.main()
