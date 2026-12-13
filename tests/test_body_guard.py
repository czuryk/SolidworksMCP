"""Solid bodies compared before and after a change (body_guard)."""
import unittest

from solidworks_mcp.automation import body_guard as guard


def body(volume, faces=6, box=(0, 0, 0, 10, 10, 10)):
    return {'volume_mm3': volume, 'faces': faces, 'box': list(box)}


class DifferenceTests(unittest.TestCase):
    def test_noise_under_the_tolerance_is_the_same_body(self):
        # The car body agent took 2 mm3 of 766 000 for a change (2.6e-6 of the volume).
        self.assertEqual(guard.differences(body(766000.), body(766002.)), {})
        self.assertIn('volume_mm3', guard.differences(body(766000.), body(766020.)))

    def test_a_move_with_the_same_volume_is_a_change(self):
        # Measured on SW2026: a sketch put on a plane 5 mm higher kept 15 600 mm3 and moved the box.
        moved = guard.differences(body(15600., 11, (-20, 0, -20, 20, 10, 20)), body(15600., 12, (-20, 5, -20, 20, 15, 20)))
        self.assertEqual(moved, {'faces': [11, 12], 'box_shift_mm': 5.0})

    def test_box_round_off_is_no_change(self):
        self.assertEqual(guard.differences(body(1000.), body(1000., box=(0, 0, 0.001, 10, 10, 10))), {})


class CompareTests(unittest.TestCase):
    def test_a_body_with_its_geometry_under_another_name_was_renamed(self):
        result = guard.compare({'BlockA': body(15600.), 'BlockB': body(600.)},
                               {'CutA': body(15600.), 'BlockB': body(600.)})
        self.assertEqual(result['renamed'], [{'from': 'BlockA', 'to': 'CutA'}])
        self.assertTrue(guard.same_geometry(result))

    def test_one_body_gone_and_one_come_with_another_geometry_changed_and_was_renamed(self):
        result = guard.compare({'Boss-Extrude1': body(16000.)}, {'Cut-Extrude1': body(15600., 11)})
        self.assertEqual(result['changed'], [{'body': 'Boss-Extrude1', 'now': 'Cut-Extrude1',
                                              'volume_mm3': [16000.0, 15600.0], 'faces': [6, 11]}])
        self.assertFalse(guard.same_geometry(result))

    def test_added_and_removed(self):
        result = guard.compare({'A': body(1.), 'B': body(2.)}, {'A': body(1.), 'C': body(3.), 'D': body(4.)})
        self.assertEqual((result['removed'], result['added']), (['B'], ['C', 'D']))
        self.assertEqual(guard.brief(result), {'removed': ['B'], 'added': ['C', 'D']})


class GuardTests(unittest.TestCase):
    BEFORE = {'Left': body(4000.), 'Right': body(4000., box=(20, 0, 0, 40, 10, 20))}

    def test_a_merge_that_made_a_new_body_fails(self):
        # Measured: merge with a body the boss does not touch made the body FarL and answered ok before.
        after = dict(self.BEFORE, FarL=body(500.))
        problems = guard.guard_problems(self.BEFORE, after, scope=['Left'])
        self.assertEqual([item['check'] for item in problems], ['new_bodies'])
        self.assertEqual(problems[0]['added'], ['FarL'])

    def test_a_body_outside_the_scope_must_stay(self):
        after = {'Left': body(4500.), 'Right': body(4100.)}
        problems = guard.guard_problems(self.BEFORE, after, scope=['Left'])
        self.assertEqual(problems[0]['check'], 'other_bodies')
        self.assertEqual([item['body'] for item in problems[0]['changed']], ['Right'])

    def test_the_scope_may_change_and_the_count_given_allows_new_bodies(self):
        split = {'Cut[1]': body(1800.), 'Cut[2]': body(1800.), 'Right': self.BEFORE['Right']}
        self.assertEqual(guard.guard_problems(self.BEFORE, split, scope=['Left'], expected_bodies=3), [])
        self.assertEqual([item['check'] for item in guard.guard_problems(self.BEFORE, split, scope=['Left'])],
                         ['new_bodies'])

    def test_an_unmerged_boss_adds_bodies_and_changes_none(self):
        after = dict(self.BEFORE, Tube=body(1161.))
        self.assertEqual(guard.guard_problems(self.BEFORE, after, new_body=True), [])
        touched = dict(after, Left=body(3900.))
        self.assertEqual(guard.guard_problems(self.BEFORE, touched, new_body=True)[0]['check'], 'other_bodies')

    def test_without_a_scope_any_body_may_change(self):
        after = {'Left': body(3900.), 'Right': body(3900.)}
        self.assertEqual(guard.guard_problems(self.BEFORE, after), [])


if __name__ == '__main__':
    unittest.main()
