"""extrude_checked: the order of the variants and the attempt loop on fakes."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from solidworks_mcp.automation import extrude_checked as ec


class World:
    """A part whose solid volume and probe distances follow the variant that was built last.

    outcome(flags) gives None (SolidWorks makes no feature) or {delta, probes, code}.
    """

    def __init__(self, outcome, volume=1000.0, names=('BODY',)):
        self.outcome = outcome
        self.volume = volume
        self.names = list(names)
        self.built, self.deleted = [], []
        self.probes = []
        self.states = None          # F4 guard: states(world) -> {body: {volume_mm3, faces, box}} or None (no guard)

    def build(self, automation, doc, kind, sketch_name, spec, flags, angle, scope, merge):
        self.built.append(dict(flags))
        result = self.outcome(flags)
        if result is None:
            return None
        feature = SimpleNamespace(Name=f'Feature{len(self.built)}', delta=result.get('delta', -100.0),
                                  probes=result.get('probes', []), code=result.get('code', 0))
        self.volume += feature.delta
        self.probes = feature.probes
        return feature

    def state(self, automation, doc):
        return {'names': list(self.names), 'volume_mm3': self.volume}

    def facts(self, automation, doc):
        return self.states(self) if self.states else None

    def measure(self, automation, doc, checks, before):
        measured = {'volume_delta_mm3': round(self.volume - before['volume_mm3'], 4), 'bodies': len(self.names),
                    'probes': list(self.probes)}
        return measured, self.state(automation, doc)


class FakeAutomation:
    def __init__(self, world):
        self.world = world

    def _delete_feature_object(self, doc, feature, name):
        self.world.deleted.append(name)
        self.world.volume -= feature.delta
        return True

    def _rename_feature_safe(self, doc, feature, name):
        feature.Name = name
        return name, None


class LoopCase(unittest.TestCase):
    def run_loop(self, outcome, normal=(0, 1, 0), states=None, **kwargs):
        world = World(outcome)
        world.states = states
        automation = FakeAutomation(world)
        doc = SimpleNamespace(ClearSelection2=lambda flag: True)
        with patch.object(ec.helpers, '_context', return_value=(automation, doc)), \
                patch.object(ec.helpers, 'as_feature', side_effect=lambda item, doc=None: SimpleNamespace(Name=item)), \
                patch.object(ec.helpers, 'as_body', side_effect=lambda item, doc=None: SimpleNamespace(Name=item)), \
                patch.object(ec.helpers, 'error_code', side_effect=lambda feature, doc=None: (feature.code, False)), \
                patch.object(ec, 'sketch_normal', return_value=list(normal)), \
                patch.object(ec, 'build', side_effect=world.build), \
                patch.object(ec, 'solid_state', side_effect=world.state), \
                patch.object(ec, 'measure', side_effect=world.measure), \
                patch.object(ec, 'body_states', side_effect=world.facts), \
                patch.object(ec, 'keep_scope_names', return_value=[]):
            answer = ec.extrude_checked(**{'kind': 'cut', 'sketch': 'SK', 'end': {'type': 'blind', 'depth': 5},
                                           **kwargs})
        return answer, world


class PredictionTests(unittest.TestCase):
    def test_a_boss_runs_along_the_normal_and_a_cut_against_it(self):
        # Measured on SW2026 (Top-plane sketch, normal +Y): Dir=False builds a boss toward +Y, cuts toward -Y.
        self.assertEqual(ec.predict_reverse('boss', [0, 1, 0], [0, 1, 0])[0], False)
        self.assertEqual(ec.predict_reverse('boss', [0, 1, 0], [0, -2, 0])[0], True)
        self.assertEqual(ec.predict_reverse('cut', [0, 1, 0], [0, 1, 0])[0], True)
        self.assertEqual(ec.predict_reverse('cut', [0, 1, 0], [0.1, -1, 0])[0], False)
        self.assertEqual(ec.predict_reverse('cut', [0, 1, 0], [1, 0, 0]), (None, 0.0))
        self.assertEqual(ec.predict_reverse('cut', [0, 1, 0], None), (None, None))

    def test_the_predicted_direction_comes_first_then_offset_and_draft_sides(self):
        order = ec.candidates('offset_from_face', [True, False], predicted=True)
        self.assertEqual([(v['reverse'], v['offset_reverse'], v['draft_outward']) for v in order],
                         [(True, False, True), (True, True, True), (True, False, False), (True, True, False),
                          (False, False, True), (False, True, True), (False, False, False), (False, True, False)])

    def test_without_a_prediction_both_directions_go_first(self):
        order = ec.candidates('blind', [False, True], predicted=None)
        self.assertEqual([(v['reverse'], v['draft_outward']) for v in order],
                         [(False, False), (True, False), (False, True), (True, True)])
        self.assertEqual(len(ec.candidates('blind', [None], predicted=False)), 2)


class LoopTests(LoopCase):
    def test_a_rejected_variant_is_deleted_and_the_next_kept(self):
        # The floor probe says 30 mm; the predicted side gives 25, the other one 30.
        def outcome(flags):
            return {'probes': [25.0]} if not flags['reverse'] else {'probes': [30.0]}
        answer, world = self.run_loop(outcome, kind='boss', toward=[0, 1, 0], name='POCKET',
                                      expect={'probes': [{'origin': [0, 40, 0], 'direction': [0, -1, 0],
                                                          'hit_mm': 30}]})
        self.assertTrue(answer['ok'], answer)
        self.assertEqual((answer['feature'], answer['tried'], answer['flags']), ('POCKET', 2, {'reverse': True}))
        first = answer['attempts'][0]
        self.assertEqual((first['reason'], first['rolled_back'], first['problems'][0]['actual']),
                         ('PROBE_MISMATCH', True, 25.0))
        self.assertEqual(world.deleted, ['Feature1'])
        self.assertEqual(answer['prediction']['reverse'], False)

    def test_a_refused_variant_is_skipped(self):
        answer, world = self.run_loop(lambda flags: None if not flags['reverse'] else {'delta': -50.0},
                                      expect={'volume_delta': [-60, -40]})
        self.assertTrue(answer['ok'], answer)
        self.assertEqual([item.get('reason') for item in answer['attempts']], ['NO_FEATURE', None])
        self.assertEqual(world.deleted, [])
        self.assertEqual(answer['volume_delta_mm3'], -50.0)

    def test_no_variant_matches_and_the_part_is_as_before(self):
        answer, world = self.run_loop(lambda flags: {'delta': -10.0}, draft=10,
                                      expect={'volume_delta': [-60, -40], 'bodies': 1})
        self.assertFalse(answer['ok'])
        self.assertEqual((answer['reason'], answer['tried'], answer['part_changed']), ('NO_VARIANT_MATCHED', 4, False))
        self.assertEqual(len(world.deleted), 4)
        self.assertEqual(world.volume, 1000.0)
        self.assertEqual({item['reason'] for item in answer['attempts']}, {'VOLUME_OUT_OF_RANGE'})

    def test_errors_and_variants_that_change_nothing_are_rejected(self):
        outcomes = iter([{'code': 31}, {'delta': 0.0}, {'delta': -5.0}])
        answer, world = self.run_loop(lambda flags: next(outcomes), draft={'angle': 5, 'outward': None})
        self.assertTrue(answer['ok'], answer)
        self.assertEqual([item.get('reason') for item in answer['attempts']], ['FEATURE_ERROR', 'NO_CHANGE', None])
        self.assertEqual(answer['attempts'][0]['problems'][0]['code_name'], 'swFeatureErrorExtrusionNoEndFound')
        self.assertEqual(world.deleted, ['Feature1', 'Feature2'])

    def test_max_attempts_limits_the_variants(self):
        answer, world = self.run_loop(lambda flags: None, max_attempts=1)
        self.assertEqual((answer['ok'], answer['tried'], len(world.built)), (False, 1, 1))


def facts(volume, box=(0, 0, 0, 20, 10, 20)):
    return {'volume_mm3': volume, 'faces': 6, 'box': list(box)}


BLOCKS = {'Left': facts(4000.), 'Right': facts(4000., (20, 0, 0, 40, 10, 20))}


class GuardTests(LoopCase):
    """F4: merge=<body> and the guard "bodies outside the scope unchanged, no new bodies" (measured on SW2026 SP2.1:
    a boss merged with a body it does not touch made a new body, a scoped cut split its body; both answered ok)."""

    def test_a_merge_that_makes_a_new_body_is_rejected_in_every_variant(self):
        def states(world):
            return dict(BLOCKS, FarL=facts(500.)) if world.volume != 1000.0 else dict(BLOCKS)
        answer, world = self.run_loop(lambda flags: {'delta': 500.0}, kind='boss', merge='Left', states=states)
        self.assertFalse(answer['ok'])
        self.assertEqual([item['reason'] for item in answer['attempts']], ['NEW_BODIES', 'NEW_BODIES'])
        self.assertEqual(answer['merge_with'], ['Left'])
        self.assertEqual(len(world.deleted), 2)
        self.assertIn("expect={'bodies': n}", answer['hint'])

    def test_a_merged_boss_may_change_its_body_only(self):
        def states(world):
            if world.volume == 1000.0:
                return dict(BLOCKS)
            return {'Left': facts(4500.), 'Right': facts(4100., (20, 0, 0, 40, 10, 20))}
        answer, _ = self.run_loop(lambda flags: {'delta': 600.0}, kind='boss', merge='Left', states=states)
        self.assertEqual({item['reason'] for item in answer['attempts']}, {'OTHER_BODIES_CHANGED'})
        problem = answer['attempts'][0]['problems'][0]
        self.assertEqual([item['body'] for item in problem['changed']], ['Right'])

    def test_a_scoped_cut_that_splits_its_body_needs_the_count(self):
        def states(world):
            if world.volume == 1000.0:
                return dict(BLOCKS)
            return {'Cut[1]': facts(1800.), 'Cut[2]': facts(1800.), 'Right': BLOCKS['Right']}
        refused, _ = self.run_loop(lambda flags: {'delta': -400.0} if flags['reverse'] is False else None,
                                   scope=['Left'], states=states)
        self.assertEqual([item['reason'] for item in refused['attempts']], ['NEW_BODIES', 'NO_FEATURE'])
        allowed, _ = self.run_loop(lambda flags: {'delta': -400.0}, scope=['Left'], states=states,
                                   expect={'bodies': 1})
        # World.measure counts the names it was made with (1): the count given replaces "no new bodies".
        self.assertTrue(allowed['ok'], allowed)

    def test_guard_false_keeps_the_old_answer(self):
        def states(world):
            return dict(BLOCKS, FarL=facts(500.)) if world.volume != 1000.0 else dict(BLOCKS)
        answer, _ = self.run_loop(lambda flags: {'delta': 500.0}, kind='boss', merge='Left', states=states,
                                  guard=False)
        self.assertTrue(answer['ok'])

    def test_merge_names_one_body(self):
        self.assertEqual(ec.merge_spec('boss', 'Left', None), (True, ['Left']))
        self.assertEqual(ec.merge_spec('boss', 'Left', ['Left']), (True, ['Left']))
        self.assertEqual(ec.merge_spec('boss', True, ['A', 'B']), (True, ['A', 'B']))
        self.assertEqual(ec.merge_spec('cut', False, ['A']), (False, ['A']))
        for args in (('boss', 'Left', ['Right']), ('cut', 'Left', None), ('cut', True, None),
                     ('boss', False, ['A']), ('boss', 1, None)):
            with self.assertRaises(ValueError, msg=str(args)):
                ec.merge_spec(*args)


class ArgumentTests(unittest.TestCase):
    def test_end_specs(self):
        self.assertEqual(ec.end_spec('blind', 5)['depth'], 5)
        self.assertEqual(ec.end_spec({'type': 'up_to_surface', 'face_ray': {'origin': [0, 9, 0],
                                                                            'direction': [0, -1, 0]}})['type'],
                         'up_to_face')
        for end, depth in (('blind', None), ('mid_plane', -1), ({'type': 'up_to_body'}, None),
                           ({'type': 'offset_from_face', 'face_ray': {'origin': [0, 0, 0], 'direction': [0, 1, 0]}},
                            None),
                           ({'type': 'up_to_face'}, None), ({'type': 'blind', 'deep': 3}, None), ('sideways', 3)):
            with self.assertRaises(ValueError, msg=str(end)):
                ec.end_spec(end, depth)

    def test_draft_and_expect_specs(self):
        self.assertEqual(ec.draft_spec(None), (0.0, [None]))
        self.assertEqual(ec.draft_spec(25), (25.0, [False, True]))
        self.assertEqual(ec.draft_spec({'angle': 25, 'outward': True}), (25.0, [True]))
        for draft in (0, 90, 'x', {'angle': 10, 'outward': 'yes'}, {'angle': 10, 'side': 1}):
            with self.assertRaises(ValueError, msg=str(draft)):
                ec.draft_spec(draft)
        checks = ec.expect_spec({'probes': [{'origin': [0, 0, 9], 'direction': [0, 0, -1], 'hit_mm': 4}],
                                 'volume_delta': [-10, -5], 'bodies': 2})
        self.assertEqual((checks['probes'][0]['tol'], checks['volume_delta'], checks['bodies']),
                         (0.05, [-10.0, -5.0], 2))
        for expect in ({'probes': [{'origin': [0, 0, 0], 'direction': [0, 0, 1]}]}, {'volume_delta': [5, -5]},
                       {'bodies': -1}, {'probe': []}, {'probes': [{'origin': [0, 0, 0], 'direction': [0, 0, 0],
                                                                    'miss': True}]}):
            with self.assertRaises(ValueError, msg=str(expect)):
                ec.expect_spec(expect)

    def test_kind_merge_and_scope_are_checked_before_anything_changes(self):
        for kwargs in ({'kind': 'pocket'}, {'kind': 'cut', 'merge': True}, {'kind': 'boss', 'scope': ['A']},
                       {'kind': 'cut', 'max_attempts': 0}):
            with self.assertRaises(ValueError, msg=str(kwargs)):
                ec.extrude_checked(sketch='SK', end='blind', depth=5, **kwargs)

    def test_probe_results_against_expectations(self):
        checks = ec.expect_spec({'probes': [{'origin': [0, 0, 9], 'direction': [0, 0, -1], 'hit_mm': 4},
                                            {'origin': [9, 9, 9], 'direction': [0, 0, -1], 'miss': True}]})
        self.assertEqual(ec.problems(checks, {'bodies': 1, 'volume_delta_mm3': -3, 'probes': [4.04, None]}), [])
        found = ec.problems(checks, {'bodies': 1, 'volume_delta_mm3': -3, 'probes': [4.2, 2.0]})
        self.assertEqual([item['index'] for item in found], [0, 1])


class ScopeNameTests(unittest.TestCase):
    def test_a_scope_body_renamed_after_the_feature_gets_its_name_back(self):
        with patch.object(ec.helpers, 'body_names', return_value=['Cut-Extrude1', 'X']), \
                patch.object(ec.helpers, 'rename_body', side_effect=lambda body, name, doc=None:
                             {'name': name, 'previous': body, 'refused': False}) as rename:
            restored = ec.keep_scope_names(['BODY'], ['BODY', 'X'], doc=None)
        rename.assert_called_once_with('Cut-Extrude1', 'BODY', None)
        self.assertEqual(restored[0]['name'], 'BODY')
        with patch.object(ec.helpers, 'body_names', return_value=['BODY', 'X']):
            self.assertEqual(ec.keep_scope_names(['BODY'], ['BODY', 'X'], doc=None), [])



class ProfileOnEdgesTests(unittest.TestCase):
    """6.46.0rc29: a profile along edges of the target is named in the diagnosis."""

    def test_points_on_an_edge_and_beside_it(self):
        segments = [([0., 0., 0.], [10., 0., 0.])]
        found = ec.profile_on_edges([[0., 0., 0.], [5., .005, 0.], [5., 5., 0.]], segments)
        self.assertEqual((found['share'], found['at']), (.6667, [[0., 0., 0.], [5., .005, 0.]]))
        self.assertIn('inset', found['hint'])
        self.assertIsNone(ec.profile_on_edges([[5., .5, 0.]], segments))
        self.assertIsNone(ec.profile_on_edges([[1., 1., 1.]], []))

    def test_edges_are_read_as_chords_in_mm(self):
        from types import SimpleNamespace
        edge = SimpleNamespace(GetCurveParams3=SimpleNamespace(StartPoint=[0., 0., 0.], EndPoint=[.01, 0., 0.]))
        body = SimpleNamespace(GetEdges=[edge, edge])
        with patch.object(ec, 'native', side_effect=lambda obj, name: obj):
            self.assertEqual(ec.edge_segments([body], limit=1), [([0., 0., 0.], [10., 0., 0.])])


if __name__ == '__main__':
    unittest.main()
