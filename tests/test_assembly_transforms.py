"""IMathTransform.ArrayData <-> mm and degrees, without SolidWorks.

The layouts are the ones measured on SolidWorks 2026 SP2.1 (06.12 and 12.12.2026): the rows of the rotation block
are the images of the part axes, the translation is in metres, then the scale and three unused numbers."""
import math
import random
import unittest

from solidworks_mcp.automation.assembly_transforms import (PlacementError, apply, difference, matrix16, placement,
                                                           same_placement)


class MeasuredLayouts(unittest.TestCase):
    def test_a_lid_turned_90_degrees_about_y(self):
        # p1_basic.py wrote these rows; the lid lay turned about Y, lifted to 20.5 mm.
        array = [0, 0, -1, 0, 1, 0, 1, 0, 0, .001, .0205, .002, 1, 0, 0, 0]
        place = placement(array)
        self.assertEqual(place['at'], [1.0, 20.5, 2.0])
        self.assertEqual(place['rotate'], [['y', 90.0]])
        self.assertEqual(matrix16(place['at'], ('y', 90)), [float(v) for v in array])

    def test_a_part_along_y_turned_onto_minus_x(self):
        # 06.12: a part along +Y with row Y = (-1, 0, 0) lay along -X: a quarter turn about Z.
        array = matrix16(rotate=('z', 90))
        self.assertEqual(array[3:6], [-1.0, 0.0, 0.0])
        self.assertEqual(apply(array, (0, 10, 0)), [-10.0, 0.0, 0.0])

    def test_translation_in_metres_and_the_tail(self):
        array = matrix16((37.4, 17.2, 61.7))
        self.assertEqual(len(array), 16)
        self.assertAlmostEqual(array[9], .0374, places=15)
        self.assertEqual(array[12:], [1.0, 0.0, 0.0, 0.0])
        self.assertEqual(placement(array)['at'], [37.4, 17.2, 61.7])


class RoundTrip(unittest.TestCase):
    def test_random_placements_come_back(self):
        rng = random.Random(12)
        for _ in range(500):
            rotate = [(rng.choice('xyz'), rng.uniform(-360, 360)) for _ in range(rng.randint(1, 4))]
            at = [rng.uniform(-800, 800) for _ in range(3)]
            array = matrix16(at, rotate)
            place = placement(array)
            again = matrix16(place['at'], place['rotate'] or None)
            self.assertTrue(same_placement(array, again, 1e-6, 1e-6), (rotate, place))
            self.assertLess(max(abs(a - b) for a, b in zip(array, again)), 1e-9)

    def test_axes_rows_are_a_rotation_too(self):
        array = matrix16((1, 2, 3), [('x', 90), ('z', 30)])
        rows = placement(array)['axes']
        self.assertTrue(same_placement(array, matrix16((1, 2, 3), {'axes': rows})))

    def test_gimbal_lock_still_comes_back(self):
        array = matrix16(rotate=[('y', 90), ('x', 30)])
        place = placement(array)
        self.assertTrue(same_placement(array, matrix16(place['at'], place['rotate'])))

    def test_extrinsic_order(self):
        # Turns about the assembly axes in the order given: X then Z differs from Z then X.
        self.assertFalse(same_placement(matrix16(rotate=[('x', 90), ('z', 90)]),
                                        matrix16(rotate=[('z', 90), ('x', 90)])))
        point = apply(matrix16(rotate=[('x', 90), ('z', 90)]), (0, 1, 0))
        self.assertEqual([round(v, 12) + 0. for v in point], [0.0, 0.0, 1.0])


class Measures(unittest.TestCase):
    def test_difference(self):
        change = difference(matrix16(), matrix16((3, 4, 0), ('z', 30)))
        self.assertEqual(change, {'moved_mm': 5.0, 'turned_deg': 30.0})
        self.assertTrue(same_placement(matrix16((1, 1, 1)), matrix16((1, 1, 1 + 5e-7))))
        self.assertFalse(same_placement(matrix16((1, 1, 1)), matrix16((1, 1, 1 + 5e-6))))

    def test_apply_turns_then_moves(self):
        self.assertEqual([round(v, 9) for v in apply(matrix16((10, 0, 0), ('y', 90)), (1, 0, 0))],
                         [10.0, 0.0, -1.0])


class Refusals(unittest.TestCase):
    def test_what_is_refused(self):
        for at, rotate in (((0, 0), None), ((0, 0, math.inf), None), ((0, 0, True), None), ((0, 0, 0), ('w', 9)),
                           ((0, 0, 0), ('x', math.nan)), ((0, 0, 0), {'axes': [[1, 0, 0], [0, 1, 0]]}),
                           ((0, 0, 0), {'axes': [[1, 0, 0], [0, 1, 0], [0, 1, 0]]}),
                           ((0, 0, 0), {'axes': [[1, 0, 0], [0, 1, 0], [0, 0, -1]]}),
                           ((0, 0, 0), {'rows': []}), ((0, 0, 0), []), ((0, 0, 0), [('x', 1, 2)])):
            with self.subTest(at=at, rotate=rotate):
                with self.assertRaises(PlacementError):
                    matrix16(at, rotate)


if __name__ == '__main__':
    unittest.main()
