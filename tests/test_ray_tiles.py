"""Rays of one direction go in tiles, each only to the bodies under it."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from solidworks_mcp.automation import script_helpers as helpers


def body(box_mm):
    return SimpleNamespace(GetBodyBox=lambda: [v / 1000. for v in box_mm])


class TileTests(unittest.TestCase):
    def test_each_tile_goes_to_the_bodies_under_it(self):
        # A plate and 100 pins on a 10 x 10 grid; 4096 rays from above on a 64 x 64 grid.
        items = [body((-50, -2, -50, 50, 0, 50))] + [body((-47 + 10 * i, 0, -47 + 10 * j, -45 + 10 * i, 4, -45 + 10 * j))
                                                     for i in range(10) for j in range(10)]
        points = [[-49 + 98 * a / 63, 20, -49 + 98 * b / 63] for a in range(64) for b in range(64)]
        with patch.object(helpers, 'com_get', side_effect=lambda obj, name, *a, default=None: getattr(obj, name)()):
            batches = helpers.ray_batches(points, [[0, -1, 0]], items)
        covered = sorted(index for rays, _ in batches for index in rays)
        self.assertEqual(covered, list(range(len(points))))
        self.assertTrue(all(0 in chosen for _, chosen in batches), 'the plate lies under every tile')
        self.assertLess(max(len(chosen) for _, chosen in batches), 12)

    def test_rays_beside_every_body_are_not_cast(self):
        items = [body((0, 0, 0, 1, 1, 1))] * 5
        points = [[100, 5, 100], [101, 5, 100]]
        with patch.object(helpers, 'com_get', side_effect=lambda obj, name, *a, default=None: getattr(obj, name)()):
            self.assertEqual(helpers.ray_batches(points, [[0, -1, 0]], items), [])

    def test_mixed_directions_or_few_bodies_go_as_before(self):
        items = [body((0, 0, 0, 1, 1, 1))] * 3
        batches = helpers.ray_batches([[0, 5, 0]] * 1500, [[0, -1, 0]], items)
        self.assertEqual([(len(rays), chosen) for rays, chosen in batches], [(1000, [0, 1, 2]), (500, [0, 1, 2])])


if __name__ == '__main__':
    unittest.main()
