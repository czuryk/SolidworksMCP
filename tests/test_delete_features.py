"""delete_features on a fake graph "body -> mirror -> combine", no SolidWorks.

Exactly the named features (and the sketches only they use) are deleted with swDelete_Advanced;
dependents refuse the call unless allow_cascade=true; a checkpoint comes first and a loss beyond
the plan restores the part from it.
"""
import os
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from solidworks_mcp.automation import SolidWorksAutomation
from solidworks_mcp.automation import checkpoints, feature_graph
from tests.feature_tree_fakes import ADVANCED, FakePart, mirror_combine_part


class DeleteCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.dict(os.environ, {'LOCALAPPDATA': str(root / 'local')}))
        self.part = mirror_combine_part(root / 'Probe.SLDPRT')
        self.automation = SolidWorksAutomation()
        self.automation._sw_app = SimpleNamespace(ActiveDoc=self.part, GetDocuments=lambda: [self.part],
                                                  RevisionNumber='34.2.1')
        self.automation._connected = True
        self.automation._config = SimpleNamespace(keep_last_n_checkpoints=10)
        # A fake that stopped looking connected must never reach the real SolidWorks.
        stack.enter_context(patch.object(self.automation, 'connect',
                                         side_effect=AssertionError('unit tests never connect')))

    def call(self, names, **options):
        return self.automation.delete_features(names, **options)

    def alive(self):
        return [f.Name for f in self.part.features if f.alive]


class PlanTests(DeleteCase):
    def test_the_plan_lists_every_dependent_transitively(self):
        plan = feature_graph.plan_deletion(self.automation, self.part, ['B_BOX'])
        self.assertEqual(plan['absorbed'], ['B_SK'])
        broken = {item['feature']: item['depends_on'] for item in plan['would_break']}
        self.assertEqual(broken, {'A_UPTO': 'B_BOX', 'B_MIRROR': 'B_BOX', 'BB_JOIN': 'B_BOX', 'E_SK': 'B_BOX',
                                  'E_BOSS': 'E_SK'})

    def test_without_allow_cascade_nothing_is_changed(self):
        answer = self.call(['B_BOX'])
        self.assertFalse(answer['success'])
        self.assertEqual(answer['error_name'], 'DELETE_CASCADE_REFUSED')
        self.assertEqual(self.part.Extension.deletions, [])
        self.assertEqual(self.part.GetFeatureCount, 13)
        self.assertFalse(checkpoints.checkpoint_root().exists(), 'no checkpoint for a refused call')
        error = answer['data']['error']
        self.assertEqual(error['details']['would_break_count'], 5)
        actions = error['recommended_actions']
        self.assertEqual(actions[0]['arguments']['arguments']['names'],
                         ['B_BOX', 'A_UPTO', 'B_MIRROR', 'BB_JOIN', 'E_SK', 'E_BOSS'])
        self.assertTrue(actions[1]['arguments']['arguments']['allow_cascade'])

    def test_dry_run_reports_and_deletes_nothing(self):
        answer = self.call(['B_BOX'], dry_run=True)
        self.assertTrue(answer['success'], answer)
        self.assertTrue(answer['data']['would_refuse'])
        self.assertEqual(answer['data']['would_break_count'], 5)
        self.assertEqual(self.part.Extension.deletions, [])
        self.assertIn('refused without allow_cascade', answer['message'])

    def test_unknown_names_are_refused_before_anything(self):
        answer = self.call(['B_BOX', 'NOPE'])
        self.assertEqual(answer['error_name'], 'FEATURE_NOT_FOUND')
        self.assertEqual(answer['data']['error']['details']['missing'], ['NOPE'])
        self.assertEqual(self.part.Extension.deletions, [])

    def test_repeated_names_are_refused(self):
        self.assertEqual(self.call(['B_BOX', 'B_BOX'])['error_name'], 'INVALID_ARGUMENT')

    def test_a_sketch_another_feature_uses_is_kept(self):
        shared = self.part.by_name('C_SK')
        self.part.add('C2', 'Extrusion', parents=['C_SK'], body=True)
        plan = feature_graph.plan_deletion(self.automation, self.part, ['C_CYL'])
        self.assertEqual(plan['absorbed'], [])
        self.assertEqual(plan['kept_shared_sketches'], [{'sketch': 'C_SK', 'used_by': ['C2']}])
        self.assertTrue(shared.alive)


class DeletionTests(DeleteCase):
    def test_a_leaf_goes_with_its_sketch_and_a_checkpoint(self):
        answer = self.call(['C_CYL'])
        self.assertTrue(answer['success'], answer)
        data = answer['data']
        # The feature first; its sketch, released to the top of the tree, second.
        self.assertEqual(self.part.Extension.deletions, [ADVANCED, ADVANCED])
        self.assertEqual(data['deleted'], ['C_CYL', 'C_SK'])
        self.assertNotIn('C_SK', self.alive())
        self.assertNotIn('C_CYL', self.alive())
        self.assertEqual(data['bodies_removed'], ['C_CYL'])
        self.assertEqual(data['broken_count'], 0)
        self.assertTrue(data['health']['healthy'])
        self.assertTrue(data['document_dirty'])
        checkpoint_id = data['checkpoint']['checkpoint_id']
        self.assertEqual(data['undo']['arguments']['arguments'],
                         {'checkpoint_id': checkpoint_id, 'discard_unsaved': True})
        manifest, stored = checkpoints.find_checkpoint(checkpoint_id)
        self.assertIn('C_CYL', stored.read_text())

    def test_allow_cascade_deletes_only_the_named_and_reports_the_broken(self):
        answer = self.call(['B_BOX'], allow_cascade=True)
        self.assertTrue(answer['success'], answer)
        data = answer['data']
        self.assertEqual(data['deleted'], ['B_BOX', 'B_SK'])
        for kept in ('A_UPTO', 'B_MIRROR', 'BB_JOIN', 'E_SK', 'E_BOSS'):
            self.assertIn(kept, self.alive())
        self.assertEqual(data['broken'], ['A_UPTO', 'B_MIRROR', 'BB_JOIN', 'E_SK'])
        self.assertEqual(data['unexpected_breaks'], [])
        self.assertFalse(data['health']['healthy'])

    def test_naming_the_dependents_deletes_the_whole_chain(self):
        names = ['B_BOX', 'A_UPTO', 'B_MIRROR', 'BB_JOIN', 'E_SK', 'E_BOSS']
        answer = self.call(names)
        self.assertTrue(answer['success'], answer)
        self.assertEqual(sorted(answer['data']['deleted']), sorted(names + ['B_SK', 'A_SK']))
        self.assertEqual(self.alive(), ['Front Plane', 'Top Plane', 'Right Plane', 'C_CYL', 'C_SK'])
        self.assertTrue(answer['data']['health']['healthy'])

    def test_a_named_sketch_of_a_named_feature_goes_in_the_second_pass(self):
        answer = self.call(['C_CYL', 'C_SK'], delete_absorbed=False)
        self.assertTrue(answer['success'], answer)
        self.assertEqual(self.part.Extension.deletions, [ADVANCED, ADVANCED])
        self.assertEqual(sorted(answer['data']['deleted']), ['C_CYL', 'C_SK'])

    def test_without_delete_absorbed_the_sketch_stays_as_a_sketch(self):
        answer = self.call(['C_CYL'], delete_absorbed=False)
        self.assertTrue(answer['success'], answer)
        self.assertEqual(answer['data']['deleted'], ['C_CYL'])
        self.assertIn('C_SK', self.alive())
        self.assertIsNone(self.part.by_name('C_SK').sub_of)

    def test_errors_that_were_there_before_are_not_counted_as_broken(self):
        self.part.by_name('C_CYL').error = 31
        answer = self.call(['B_BOX'], allow_cascade=True)
        self.assertNotIn('C_CYL', answer['data']['broken'])

    def test_a_loss_beyond_the_plan_restores_the_part(self):
        self.part.extra_loss = ['B_MIRROR']
        restored = []
        with patch.object(feature_graph, 'restore_after',
                          side_effect=lambda automation, checkpoint_id: restored.append(checkpoint_id) or True):
            answer = self.call(['B_BOX'], allow_cascade=True)
        self.assertEqual(answer['error_name'], 'DELETE_UNEXPECTED_LOSS')
        self.assertEqual(len(restored), 1)
        details = answer['data']['error']['details']
        self.assertEqual(details['unexpected_loss'], ['B_MIRROR'])
        self.assertTrue(answer['data']['error']['document_restored'])

    def test_nothing_deleted_needs_no_restore(self):
        self.part.Extension.DeleteSelection2 = lambda options: False
        with patch.object(feature_graph, 'restore_after') as restore:
            answer = self.call(['C_CYL'])
        self.assertEqual(answer['error_name'], 'DELETE_FAILED')
        restore.assert_not_called()
        self.assertIn('nothing was deleted', answer['message'])

    def test_without_a_saved_file_the_deletion_needs_checkpoint_false(self):
        self.part.GetPathName = ''
        answer = self.call(['C_CYL'])
        self.assertEqual(answer['error_name'], 'CHECKPOINT_FAILED')
        self.assertEqual(self.part.Extension.deletions, [])
        answer = self.call(['C_CYL'], checkpoint=False)
        self.assertTrue(answer['success'], answer)
        self.assertNotIn('undo', answer['data'])

    def test_the_rollback_bar_waits_before_the_first_deleted_feature(self):
        moves = []
        self.part.FeatureManager = SimpleNamespace(EditRollback=lambda location, name: moves.append((location, name))
                                                   or True)
        for feature in self.part.features:
            feature.IsRolledBack = lambda: False
        answer = self.call(['C_CYL'])
        self.assertTrue(answer['success'], answer)
        # Before the first of them in the tree, then back to the end once.
        self.assertEqual(moves, [(3, 'C_CYL'), (1, '')])
        self.assertIn('roll_forward', answer['data']['timings_ms'])

    def test_a_rolled_back_tree_keeps_its_bar(self):
        moves = []
        self.part.FeatureManager = SimpleNamespace(EditRollback=lambda location, name: moves.append(location) or True)
        for feature in self.part.features:
            feature.IsRolledBack = lambda: True
        self.assertTrue(self.call(['C_CYL'])['success'])
        self.assertEqual(moves, [])

    def test_an_assembly_is_refused(self):
        self.part.GetType = 2
        self.assertEqual(self.call(['C_CYL'])['error_name'], 'PART_REQUIRED')


class LegacyDeleteTests(unittest.TestCase):
    """The internal primitive used by rollbacks deletes exactly its feature."""

    def run_delete(self, delete_absorbed):
        part = FakePart('D:/x.SLDPRT')
        part.add('Front Plane', 'RefPlane')
        part.add('BOSS', 'Extrusion', parents=['Front Plane'], body=True)
        part.add('SK', 'ProfileFeature', parents=['Front Plane'], sub_of='BOSS')
        part.add('FILLET', 'Fillet', parents=['BOSS'])
        automation = SolidWorksAutomation()
        with patch.object(automation, 'connect', side_effect=AssertionError('unit tests never connect')):
            self.assertTrue(automation._delete_feature_object(part, part.by_name('BOSS'), 'BOSS', delete_absorbed))
        return part

    def test_children_are_never_deleted(self):
        part = self.run_delete(False)
        self.assertEqual(part.Extension.deletions, [4])
        self.assertTrue(part.by_name('FILLET').alive)
        self.assertTrue(part.by_name('SK').alive)

    def test_absorbed_sketches_go_with_the_absorbed_flag(self):
        part = self.run_delete(True)
        self.assertEqual(part.Extension.deletions[0], 4 | 2)
        self.assertTrue(part.by_name('FILLET').alive)
        self.assertFalse(part.by_name('SK').alive)


if __name__ == '__main__':
    unittest.main()
