"""The checks of a print mesh without loops over vertices and directions, and the faces at exactly 45 degrees (29.12.2026):
a print set of 98 files spent two of its six minutes in them. The rays of the printability check: every one
of 4000 at every facet took 22 GB of a hose of 510 962 facets."""
import math
import time
import tracemalloc
import unittest

import numpy as np
import trimesh

from solidworks_mcp import mesh_checks
from solidworks_mcp.mesh_acceptance import inspect_mesh, loose_vertices, unique_rows
from solidworks_mcp.mesh_checks import overhangs
from solidworks_mcp.print_project.geometry import align_down, orientation, score


def by_hand(faces, count):
    """The definition: the links of a vertex (the two other corners of each of its facets) are one ring."""
    links = [{} for _ in range(count)]
    for a, b, c in np.asarray(faces).tolist():
        for at, one, two in ((a, b, c), (b, c, a), (c, a, b)):
            links[at].setdefault(one, set()).add(two)
            links[at].setdefault(two, set()).add(one)
    loose = []
    for near in links:
        seen, pending = set(), list(near)[:1]
        while pending:
            vertex = pending.pop()
            if vertex not in seen:
                seen.add(vertex)
                pending.extend(near[vertex] - seen)
        loose.append(len(seen) != len(near) or any(len(item) != 2 for item in near.values()))
    return loose


def checked(triangles, **options):
    points = np.asarray(triangles, float).reshape(-1, 3)
    volume = abs(trimesh.Trimesh(points, np.arange(len(points)).reshape(-1, 3), process=False).volume)
    return inspect_mesh(triangles, volume, {'min': points.min(axis=0), 'max': points.max(axis=0)}, .02, **options)


def box(size=4., at=(0, 0, 0)):
    return np.asarray(trimesh.creation.box((size,) * 3).triangles, float) + at


def foot(lean_deg, at=(0, 0, 0), scale=1.):
    """A block on a narrower foot: its underside leans so many degrees from the vertical, on both sides."""
    out = 10. * math.tan(math.radians(lean_deg))
    outline = [(-5, 0), (5, 0), (5 + out, 10), (5 + out, 20), (-5 - out, 20), (-5 - out, 10)]
    points = np.array([[x * scale, y * scale, z] for z in (0, 30.) for x, y in outline]) + at
    count = len(outline)
    faces = [face for i in range(1, count - 1) for face in ((0, i + 1, i), (count, count + i, count + i + 1))]
    for i in range(count):
        j = (i + 1) % count
        faces += [(i, j, count + j), (i, count + j, count + i)]
    return points[np.array(faces)]


class SoundMeshes(unittest.TestCase):
    def test_rows_as_numpy_names_them(self):
        rng = np.random.default_rng(1)
        for columns in (1, 2, 3):
            rows = rng.integers(-3, 4, (200, columns))
            wanted = np.unique(rows, axis=0, return_inverse=True, return_counts=True)
            for found, right in zip(unique_rows(rows), wanted):
                np.testing.assert_array_equal(found, right.reshape(found.shape))

    def test_fans_of_every_vertex(self):
        """Random facets over few vertices: open, forked, doubled and folded ones, against the definition."""
        rng, seen = np.random.default_rng(2), set()
        for _ in range(300):
            count = int(rng.integers(3, 9))
            faces = rng.integers(0, count, (int(rng.integers(1, 16)), 3))
            _, faces = np.unique(faces, return_inverse=True)        # every vertex belongs to a facet, as in a mesh
            faces = faces.reshape(-1, 3)
            found = loose_vertices(faces, int(faces.max()) + 1).tolist()
            self.assertEqual(found, by_hand(faces, int(faces.max()) + 1), faces.tolist())
            seen.update(found)
        self.assertEqual(seen, {True, False})

    def test_shells_that_touch(self):
        corner = checked(np.concatenate([box(), box(at=(4, 4, 4))]))
        self.assertEqual((corner['nonmanifold_vertices'], corner['nonmanifold_edges'], corner['passed']), (1, 0, False))
        edge = np.concatenate([box(), box(at=(4, 4, 0))])
        self.assertEqual({key: checked(edge)[key] for key in ('nonmanifold_vertices', 'nonmanifold_edges', 'split_edges')},
                         {'nonmanifold_vertices': 2, 'nonmanifold_edges': 1, 'split_edges': 1})
        split = checked(edge, allow_split_edges=True)
        self.assertEqual((split['nonmanifold_vertices'], split['nonmanifold_edges'], split['passed']), (0, 0, True))

    def test_a_large_mesh_takes_a_moment(self):
        coil = np.asarray(trimesh.creation.torus(30, 5, major_sections=400, minor_sections=125).triangles, float)
        started = time.perf_counter()
        self.assertTrue(checked(coil)['passed'])
        rotation, report = orientation(coil)
        self.assertLess(time.perf_counter() - started, 6., 'one second alone; eight before')
        self.assertGreater(abs(report['down'][2]), .99)
        self.assertEqual(rotation.shape, (3, 3))


class RaysOfTheWallCheck(unittest.TestCase):
    def test_the_answers_of_every_facet(self):
        """The nearest facet and its number, also where a ray leaves through an edge two facets share."""
        body = np.asarray(trimesh.creation.torus(20, 6, major_sections=48, minor_sections=24).triangles, float)
        body = np.concatenate([body, box(8., (0, 0, 0)), box(3., (40, 0, 0))])
        rng = np.random.default_rng(5)
        start, way = rng.uniform(-30, 30, (900, 3)), rng.normal(size=(900, 3))
        start[:300], way[:300] = np.round(start[:300]), np.eye(3)[rng.integers(0, 3, 300)]
        way /= np.linalg.norm(way, axis=1)[:, None]
        self.assertGreater(len(start) * len(body), mesh_checks.FEW_PAIRS)
        slow, facet = mesh_checks._every_facet(start, way, body)
        found, which = mesh_checks._ray_hits(start, way, body)
        np.testing.assert_array_equal(found, slow)
        np.testing.assert_array_equal(which, facet)
        self.assertTrue(0 < np.isinf(slow).sum() < len(slow))

    def test_a_large_body_takes_little_memory(self):
        """160 000 facets: 4000 rays at each of them held 6 GB and took a minute."""
        coil = np.asarray(trimesh.creation.torus(30, 5, major_sections=500, minor_sections=160).triangles, float)
        tracemalloc.start()
        started = time.perf_counter()
        try:
            walls, hanging = mesh_checks.wall_thickness(coil), overhangs(coil, 'Z')
            spent, most = time.perf_counter() - started, tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        self.assertAlmostEqual(walls['min_thickness_mm'], 10., delta=.05)
        self.assertTrue(walls['passed'])
        self.assertTrue(hanging['needs_support'])
        self.assertLess(most, 1.2e9)
        self.assertLess(spent, 40., 'four seconds alone')


class FacesAtTheLimit(unittest.TestCase):
    def test_forty_five_degrees_print_without_support(self):
        """Rounding decided: half of such blocks "needed support" by inspect_model, a quarter by the print side."""
        rng = np.random.default_rng(3)
        for _ in range(60):
            block = foot(45., rng.uniform(-100, 100, 3), rng.uniform(.3, 2)).astype(np.float32).astype(float)
            self.assertFalse(overhangs(block, 'Y')['needs_support'])
            self.assertEqual(score(block, align_down((0, -1, 0)))['overhang_mm2'], 0.)

    def test_a_little_more_needs_support(self):
        for lean, wanted in ((44.5, False), (45.5, True), (60., True)):
            block = foot(lean)
            self.assertEqual(overhangs(block, 'Y')['needs_support'], wanted, lean)
            self.assertEqual(score(block, align_down((0, -1, 0)))['overhang_mm2'] > 0., wanted, lean)
        self.assertFalse(overhangs(foot(60.), 'Y', overhang_deg=60)['needs_support'])

    def test_the_measures_are_those_of_the_turned_mesh(self):
        """score reads the heights only; the definition turns the mesh."""
        rng = np.random.default_rng(4)
        for _ in range(20):
            block = foot(float(rng.uniform(20, 70)), rng.uniform(-20, 20, 3))
            rotation = align_down(rng.normal(size=3) if rng.random() < .7 else np.eye(3)[rng.integers(3)])
            turned = block @ rotation.T
            cross = np.cross(turned[:, 1] - turned[:, 0], turned[:, 2] - turned[:, 0])
            area = np.linalg.norm(cross, axis=1) / 2.
            facing, z = cross[:, 2] / (2. * area), turned[:, :, 2]
            on_bed = (z.max(axis=1) <= z.min() + .05) & (facing < -.98)
            found = score(block, rotation)
            self.assertAlmostEqual(found['height_mm'], np.ptp(z), 9)
            self.assertAlmostEqual(found['contact_mm2'], area[on_bed].sum(), 6)
            self.assertAlmostEqual(found['overhang_mm2'], area[(facing < -math.sin(math.radians(45.1))) & ~on_bed].sum(), 6)


if __name__ == '__main__':
    unittest.main()
