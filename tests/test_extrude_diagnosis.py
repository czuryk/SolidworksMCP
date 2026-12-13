"""extrude_checked ends at a sheet and says why nothing built."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from solidworks_mcp.automation import extrude_checked as ec
from tests.test_extrude_checked import FakeAutomation, World


class EndTests(unittest.TestCase):
    def test_a_sheet_or_a_feature_names_the_end_face(self):
        self.assertEqual(ec.end_spec({'type': 'up_to_face', 'sheet': 'Floor'})['sheet'], 'Floor')
        self.assertEqual(ec.end_spec({'type': 'up_to_surface', 'feature': 'Skin'})['type'], 'up_to_face')
        with self.assertRaises(ValueError):
            ec.end_spec({'type': 'up_to_face'})

    def test_the_one_face_of_a_sheet_is_the_end(self):
        face = SimpleNamespace(kind='face')
        sheet = SimpleNamespace(Name='Floor', GetFaces=lambda: [face])
        with patch.object(ec.helpers, 'as_body', return_value=sheet), \
                patch.object(ec, 'native', side_effect=lambda obj, name: obj):
            self.assertIs(ec.end_face({'type': 'up_to_face', 'sheet': 'Floor'}, None), face)

    def test_a_sheet_of_several_faces_needs_a_ray(self):
        sheet = SimpleNamespace(Name='Floor', GetFaces=lambda: [object(), object()])
        with patch.object(ec.helpers, 'as_body', return_value=sheet), \
                patch.object(ec, 'native', side_effect=lambda obj, name: obj):
            with self.assertRaises(LookupError) as caught:
                ec.end_face({'type': 'up_to_face', 'sheet': 'Floor'}, None)
        self.assertIn('give face_ray', str(caught.exception))


class DiagnosisTests(unittest.TestCase):
    def run_failing(self, fallback='report', samples=None, distances=None):
        """Every variant to the body gives no feature; a blind trial builds."""
        def outcome(flags):
            return None
        world = World(outcome)
        automation = FakeAutomation(world)
        doc = SimpleNamespace(ClearSelection2=lambda flag: True)
        trials = []

        def build(automation_, doc_, kind, sketch_name, spec, flags, angle, scope, merge):
            if spec['type'] == 'blind':
                trials.append(spec['depth'])
                world.volume -= 50.
                return SimpleNamespace(Name='Cut-Extrude9', delta=-50., code=0)
            return world.build(automation_, doc_, kind, sketch_name, spec, flags, angle, scope, merge)
        samples = samples or [[0, 0, 0], [5, 0, 0], [10, 0, 0], [15, 0, 0]]
        distances = distances or [3.1, 3.4, None, 3.2]
        rays = [None if d is None else {'distance': d} for d in distances]
        target = SimpleNamespace(Name='BODY', Check3=lambda: SimpleNamespace(Count=0))
        with patch.object(ec.helpers, '_context', return_value=(automation, doc)), \
                patch.object(ec.helpers, 'as_feature', side_effect=lambda item, doc=None: SimpleNamespace(Name=item)), \
                patch.object(ec.helpers, 'as_body', side_effect=lambda item, doc=None: target), \
                patch.object(ec.helpers, 'error_code', side_effect=lambda feature, doc=None: (feature.code, False)), \
                patch.object(ec.helpers, 'sketch_points_mm', return_value=samples), \
                patch.object(ec.helpers, 'ray_cast', return_value=rays) as cast, \
                patch.object(ec, 'native', side_effect=lambda obj, name: obj), \
                patch.object(ec, 'sketch_normal', return_value=[0, 1, 0]), \
                patch.object(ec, 'body_states', return_value=None), \
                patch.object(ec, 'build', side_effect=build), \
                patch.object(ec, 'solid_state', side_effect=world.state), \
                patch.object(ec, 'measure', side_effect=world.measure), \
                patch.object(ec, 'keep_scope_names', return_value=[]):
            answer = ec.extrude_checked('cut', 'SK', end={'type': 'up_to_body', 'body': 'BODY'}, toward=[0, -1, 0],
                                        fallback=fallback)
        return answer, world, trials, cast

    def test_coverage_names_the_misses_and_the_blind_trial_is_deleted_again(self):
        answer, world, trials, cast = self.run_failing()
        self.assertFalse(answer['ok'])
        coverage = answer['diagnosis']['target_coverage']
        self.assertEqual((coverage['hit_share'], coverage['miss_at']), (.75, [[10, 0, 0]]))
        self.assertEqual((coverage['min_gap_mm'], coverage['max_gap_mm']), (3.1, 3.4))
        self.assertEqual(answer['diagnosis']['cause'], 'PROFILE_PAST_TARGET')
        self.assertEqual(trials, [3.4])
        self.assertEqual(answer['diagnosis']['fallback_worked'], 'blind 3.4 mm')
        self.assertIn('Cut-Extrude9', world.deleted)
        # The rays run where the cut goes: toward -Y.
        self.assertEqual(cast.call_args.args[1], [0, -1, 0])

    def test_fallback_use_keeps_the_blind_cut(self):
        answer, world, trials, _ = self.run_failing(fallback='use')
        self.assertTrue(answer['ok'], answer)
        self.assertTrue(answer['used_fallback'])
        self.assertEqual(answer['feature'], 'Cut-Extrude9')
        self.assertNotIn('Cut-Extrude9', world.deleted)

    def test_an_unknown_fallback_is_refused(self):
        with self.assertRaises(ValueError):
            ec.extrude_checked('cut', 'SK', end='blind', depth=2, fallback='maybe')


if __name__ == '__main__':
    unittest.main()
