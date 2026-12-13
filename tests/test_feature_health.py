"""feature_health on a fake feature tree, without SolidWorks."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from solidworks_mcp import server
from solidworks_mcp.automation import SolidWorksAutomation
from solidworks_mcp.automation import feature_health as health
from tests.feature_tree_fakes import mirror_combine_part


class FakeExtrudeData:
    """IExtrudeFeatureData2: the reference is only readable between AccessSelections and Release."""

    def __init__(self, condition, reference):
        self.condition, self.reference = condition, reference
        self.accessed = False
        self.released = 0
        self.BothDirections = False

    def GetEndCondition(self, forward):
        return self.condition if forward else 0

    def AccessSelections(self, doc, component):
        # SW2026 rolls the model back to the feature and sets the save flag.
        self.accessed = True
        doc.GetSaveFlag = True
        return True

    def GetEndConditionReference(self, forward):
        return (self.reference if self.accessed else None), self.condition

    def ReleaseSelectionAccess(self):
        self.accessed = False
        self.released += 1


class HealthCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.part = mirror_combine_part(Path(temp.name) / 'Probe.SLDPRT')
        self.automation = SolidWorksAutomation()
        self.automation._sw_app = SimpleNamespace(ActiveDoc=self.part, RevisionNumber='34.2.1')
        self.automation._connected = True
        # R6: what this server has reported per part is process state; every test starts without it.
        health.forget_problems()
        self.addCleanup(health.forget_problems)
        connect = patch.object(self.automation, 'connect', side_effect=AssertionError('unit tests never connect'))
        connect.start()
        self.addCleanup(connect.stop)

    def report(self, **options):
        return health.feature_health(self.automation, self.part, **options)


class WhatsWrongTests(HealthCase):
    def test_a_clean_tree_is_healthy(self):
        report = self.report()
        self.assertTrue(report['healthy'])
        self.assertEqual((report['error_count'], report['warning_count']), (0, 0))
        self.assertEqual(report['feature_count'], self.part.GetFeatureCount)
        self.assertEqual(report['bodies']['names'], ['A_UPTO', 'B_BOX', 'B_MIRROR', 'C_CYL', 'E_BOSS'])
        self.assertIn('healthy', health.message(report))

    def test_dependents_of_a_deleted_feature_are_listed_before_any_rebuild(self):
        self.part.by_name('B_BOX').alive = False
        report = self.report()
        self.assertFalse(report['healthy'])
        self.assertEqual([item['feature'] for item in report['errors']],
                         ['A_UPTO', 'B_MIRROR', 'BB_JOIN', 'E_SK'])
        self.assertEqual(self.part.rebuilds, 0)
        self.assertIn('4 feature(s) with errors', health.message(report))

    def test_codes_carry_their_swconst_names_when_available(self):
        self.part.by_name('C_CYL').error = 31
        item = self.report()['errors'][0]
        self.assertEqual((item['feature'], item['code']), ('C_CYL', 31))
        if 'code_name' in item:
            self.assertEqual(item['code_name'], 'swFeatureErrorExtrusionNoEndFound')

    def test_warnings_are_counted_apart_and_only_a_new_one_breaks_healthy(self):
        # "healthy" with warnings nobody named hid wheel discs at the origin (car body).
        self.part.by_name('E_SK').error, self.part.by_name('E_SK').warning = 1, True
        first = self.report()
        self.assertFalse(first['healthy'])
        self.assertEqual(first['warning_count'], 1)
        self.assertEqual(first['warnings'][0]['feature'], 'E_SK')
        self.assertEqual([item['feature'] for item in first['new_warnings']], ['E_SK'])
        self.assertIn('first_report', first)
        self.assertIn('1 new warning: E_SK', health.message(first))
        again = self.report()
        self.assertTrue(again['healthy'])
        self.assertEqual((again['warning_count'], again['new_count']), (1, 0))
        self.assertNotIn('new_warnings', again)

    def test_scope_names_and_after(self):
        self.part.by_name('B_BOX').alive = False
        named = self.report(scope={'names': ['BB_JOIN', 'NOPE']})
        self.assertEqual([item['feature'] for item in named['errors']], ['BB_JOIN'])
        self.assertEqual(named['scope'], {'features': 1, 'unknown': ['NOPE']})
        after = self.report(scope={'after': 'B_MIRROR'})
        self.assertEqual([item['feature'] for item in after['errors']], ['BB_JOIN', 'E_SK'])

    def test_a_wrong_scope_is_refused(self):
        from solidworks_mcp.shape_program import ProgramError
        with self.assertRaises(ProgramError) as caught:
            self.report(scope={'after': 'B_BOX', 'names': ['x']})
        self.assertEqual(caught.exception.code, 'INVALID_ARGUMENT')
        with self.assertRaises(ProgramError) as caught:
            self.report(scope={'after': 'MISSING'})
        self.assertEqual(caught.exception.code, 'FEATURE_NOT_FOUND')

    def test_bodies_before_give_added_and_removed(self):
        before = health.body_names(self.automation, self.part)
        self.part.by_name('B_MIRROR').alive = False
        self.part.add('NEW', 'Extrusion', parents=['Front Plane'], body=True)
        report = self.report(bodies_before=before)
        self.assertEqual(report['bodies']['removed'], ['B_MIRROR'])
        self.assertEqual(report['bodies']['added'], ['NEW'])

    def test_rebuild_runs_with_the_dialogs_suppressed(self):
        calls = []
        with patch('solidworks_mcp.automation.rebuild_dialogs.suppress', side_effect=lambda a: calls.append('off')), \
                patch('solidworks_mcp.automation.rebuild_dialogs.restore',
                      side_effect=lambda scope, automation=None: calls.append('back')):
            report = self.report(rebuild=True)
        self.assertEqual(self.part.rebuilds, 1)
        self.assertEqual(calls, ['off', 'back'])
        self.assertTrue(report['rebuilt'])
        self.assertIn('rebuild_ms', report['timings_ms'])

    def test_a_clean_part_marked_changed_by_a_rebuild_is_reported(self):
        self.assertFalse(self.part.GetSaveFlag)
        report = self.report(rebuild=True)
        self.assertTrue(report['document_dirty'])
        self.assertEqual(report['dirtied_by'], ['rebuild'])
        self.assertIn('save_document', report['dirty_note'])

    def test_reading_alone_leaves_the_part_clean_and_says_nothing(self):
        report = self.report(sketch_relations=True)
        self.assertNotIn('document_dirty', report)
        self.assertFalse(self.part.GetSaveFlag)

    def test_an_already_dirty_part_is_not_reported_as_dirtied(self):
        self.part.GetSaveFlag = True
        self.assertNotIn('document_dirty', self.report(rebuild=True))

    def test_summary_is_short(self):
        self.part.by_name('B_BOX').alive = False
        brief = health.summary(self.report())
        self.assertEqual(set(brief), {'healthy', 'error_count', 'warning_count', 'new_count', 'errors', 'new_errors'})
        self.assertEqual(brief['errors'][0], {'feature': 'A_UPTO', 'code': 1, **(
            {'code_name': health.error_name(1)} if health.error_name(1) else {})})


class EndReferenceTests(HealthCase):
    def test_references_are_read_only_after_access_selections_and_released(self):
        body = SimpleNamespace(Name='B_BOX')
        data = FakeExtrudeData(7, body)
        self.part.by_name('A_UPTO').definition = data
        report = self.report(end_refs=True)
        self.assertEqual(report['missing_refs'], [])
        self.assertEqual(report['end_refs_checked'], 1)
        self.assertEqual(data.released, 1)
        # The rollback of AccessSelections marks the part as changed: the answer says so.
        self.assertEqual(report['dirtied_by'], ['end_refs'])
        self.assertEqual(health.end_condition_refs(self.part, self.part.by_name('A_UPTO')),
                         [{'direction': 'forward', 'end_condition': 'up_to_body', 'reference': 'B_BOX'}])

    def test_a_missing_reference_is_reported(self):
        self.part.by_name('A_UPTO').definition = FakeExtrudeData(7, None)
        report = self.report(end_refs=True)
        self.assertFalse(report['healthy'])
        self.assertEqual(report['missing_refs'],
                         [{'feature': 'A_UPTO', 'kind': 'end_condition', 'direction': 'forward',
                           'end_condition': 'up_to_body', 'reference': None}])

    def test_the_limit_reads_the_last_extrudes_and_lists_the_rest(self):
        early, late = FakeExtrudeData(7, None), FakeExtrudeData(4, SimpleNamespace(Name='x'))
        self.part.by_name('A_UPTO').definition = early
        self.part.by_name('C_CYL').definition = late
        self.part.by_name('B_BOX').definition = FakeExtrudeData(0, None)   # blind: free, not counted
        report = self.report(end_refs=True, end_refs_limit=1)
        self.assertEqual(report['end_refs_checked'], 1)
        self.assertEqual((early.released, late.released), (0, 1))
        self.assertEqual(report['end_refs_not_checked']['features'], ['A_UPTO'])
        self.assertEqual(report['missing_refs'], [])

    def test_blind_extrudes_need_no_selection_access(self):
        data = FakeExtrudeData(0, None)
        self.part.by_name('C_CYL').definition = data
        self.assertEqual(health.end_condition_refs(self.part, self.part.by_name('C_CYL')), [])
        self.assertEqual(data.released, 0)

    def test_a_face_reference_is_named_by_its_body(self):
        face = SimpleNamespace(GetBody=lambda: SimpleNamespace(Name='B_BOX'))
        self.part.by_name('A_UPTO').definition = FakeExtrudeData(4, face)
        refs = health.end_condition_refs(self.part, self.part.by_name('A_UPTO'))
        self.assertEqual(refs[0]['reference'], 'face of B_BOX')
        self.assertEqual(refs[0]['end_condition'], 'up_to_surface')


class SketchRelationTests(HealthCase):
    def test_dangling_relations_are_counted_per_sketch(self):
        manager = SimpleNamespace(GetRelationsCount=lambda kind: 3 if kind == health.SW_DANGLING else 9)
        self.part.by_name('E_SK').specific = SimpleNamespace(RelationManager=manager)
        report = self.report(sketch_relations=True)
        self.assertEqual(report['missing_refs'], [{'feature': 'E_SK', 'kind': 'dangling_relations', 'count': 3}])
        # Dangling relations are reported but do not make the tree unhealthy by themselves.
        self.assertTrue(report['healthy'])


class ExecutePythonSummaryTests(unittest.TestCase):
    def test_a_script_that_changes_the_tree_gets_a_summary(self):
        with patch.object(server, '_tree_state', return_value=('D:/p.SLDPRT', 21)), \
                patch('solidworks_mcp.automation.feature_health.feature_health',
                      return_value={'healthy': False, 'error_count': 2, 'warning_count': 0,
                                    'errors': [{'feature': 'X', 'code': 1}], 'missing_refs': []}), \
                patch.object(server, 'sw_automation', SimpleNamespace(app=SimpleNamespace(ActiveDoc=object()))):
            summary = server._tree_health(('D:/p.SLDPRT', 27))
        self.assertEqual(summary['feature_count'], {'before': 27, 'after': 21})
        self.assertEqual(summary['error_count'], 2)

    def test_an_unchanged_tree_or_another_document_gets_none(self):
        with patch.object(server, '_tree_state', return_value=('D:/p.SLDPRT', 27)):
            self.assertIsNone(server._tree_health(('D:/p.SLDPRT', 27)))
            self.assertIsNone(server._tree_health(('D:/other.SLDPRT', 20)))
            self.assertIsNone(server._tree_health(None))


if __name__ == '__main__':
    unittest.main()
