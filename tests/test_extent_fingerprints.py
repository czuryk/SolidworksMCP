"""P1 p. 5 (6.46.0rc34): exact extents kept across update stamps for bodies whose print did not change."""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from solidworks_mcp.automation import model_inspection


class FingerprintTests(unittest.TestCase):
    def run_states(self, prints_by_state, bodies=('A', 'B')):
        measured = []
        state = {'path': 'D:\\a.SLDPRT', 'configuration': 'Default', 'update_stamp': 0}
        automation = SimpleNamespace()
        current = {}

        def robust(body, **kwargs):
            measured.append((state['update_stamp'], body.Name))
            return {'min': [0, 0, 0], 'max': [state['update_stamp'], 1, 1]}, {'method': 'x'}

        with patch.object(model_inspection, 'geometry_state', lambda doc: dict(state)), \
                patch.object(model_inspection, 'robust_bbox', side_effect=robust), \
                patch.object(model_inspection, 'body_fingerprint', side_effect=lambda body: current[body.Name]):
            answers = []
            for stamp, prints in enumerate(prints_by_state, start=1):
                state['update_stamp'] = stamp
                current.update(prints)
                answers.append(model_inspection.body_extents(
                    automation, None, {name: SimpleNamespace(Name=name) for name in bodies}))
        return measured, answers

    def test_only_a_changed_body_is_measured_again(self):
        measured, answers = self.run_states([{'A': (1,), 'B': (2,)}, {'A': (1,), 'B': (3,)}])
        self.assertEqual(measured, [(1, 'A'), (1, 'B'), (2, 'B')])
        # A keeps the extents of its measure under stamp 1.
        self.assertEqual(answers[1]['A'][0]['max'][0], 1)
        self.assertEqual(answers[1]['B'][0]['max'][0], 2)

    def test_an_unreadable_print_measures_again(self):
        measured, _ = self.run_states([{'A': (1,), 'B': (2,)}, {'A': None, 'B': (2,)}])
        self.assertEqual(measured, [(1, 'A'), (1, 'B'), (2, 'A')])

    def test_the_same_state_measures_nothing(self):
        state_prints = {'A': (1,), 'B': (2,)}
        measured, _ = self.run_states([state_prints])
        self.assertEqual(len(measured), 2)

    def test_a_print_of_counts_box_and_mass_properties(self):
        body = SimpleNamespace(GetMassProperties=lambda density: [1e-3, 2e-3, 3e-3, 4e-6, 5e-4, 4e-6],
                               GetBodyBox=lambda: [0, 0, 0, .01, .02, .03], GetFaceCount=lambda: 6,
                               GetEdgeCount=lambda: 12)
        with patch.object(model_inspection, 'typed', side_effect=lambda obj, name: obj):
            print_ = model_inspection.body_fingerprint(body)
        self.assertEqual(print_[:2], (6, 12))
        self.assertEqual(len(print_), 2 + 6 + 5)
        broken = SimpleNamespace(GetMassProperties=lambda density: None, GetBodyBox=lambda: [], GetFaceCount=lambda: 6,
                                 GetEdgeCount=lambda: 12)
        with patch.object(model_inspection, 'typed', side_effect=lambda obj, name: obj):
            self.assertIsNone(model_inspection.body_fingerprint(broken))


if __name__ == '__main__':
    unittest.main()
