"""probe_model sections in a window of the plane."""
import unittest

import numpy as np

from solidworks_mcp.model_probe import clip_segments


class ClipTests(unittest.TestCase):
    def test_a_square_loop_cut_by_the_window_keeps_its_inner_part(self):
        square = np.array([[[0, 0], [10, 0]], [[10, 0], [10, 10]], [[10, 10], [0, 10]], [[0, 10], [0, 0]]], float)
        clipped = clip_segments(square, (5., 20., -5., 20.))
        self.assertEqual(len(clipped), 3)
        self.assertTrue(np.allclose(clipped[0], [[5, 0], [10, 0]]))
        self.assertTrue(np.allclose(clipped[2], [[10, 10], [5, 10]]))

    def test_segments_outside_are_dropped_and_inside_kept(self):
        segments = np.array([[[20, 20], [30, 30]], [[1, 1], [2, 2]]], float)
        clipped = clip_segments(segments, (0., 5., 0., 5.))
        self.assertEqual(len(clipped), 1)
        self.assertTrue(np.allclose(clipped[0], [[1, 1], [2, 2]]))

    def test_an_axis_parallel_segment_on_the_wrong_side_is_dropped(self):
        segments = np.array([[[0, 7], [10, 7]]], float)
        self.assertEqual(len(clip_segments(segments, (0., 10., 0., 5.))), 0)

    def test_no_segment_no_work(self):
        self.assertEqual(len(clip_segments(np.zeros((0, 2, 2)), (0., 1., 0., 1.))), 0)


if __name__ == '__main__':
    unittest.main()
