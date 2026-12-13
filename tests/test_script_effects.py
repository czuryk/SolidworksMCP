"""A failed script says what it changed; new problems are named."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from solidworks_mcp import server
from solidworks_mcp.automation import feature_health as health


def state(count, tail, stamp=1, bodies=None):
    return ('C:/body.SLDPRT', count, bodies or {'Body': (6, (0., 0., 0., 1., 1., 1.))}, stamp, tuple(tail))


class FeatureNameTests(unittest.TestCase):
    def test_added_and_removed_features_are_named(self):
        before = state(10, ['F10', 'F9', 'F8', 'F7'])
        after = state(10, ['NEW', 'F10', 'F9', 'F7'])
        changes = server._tree_changes(before, after)
        self.assertEqual(changes['features_added'], ['NEW'])
        self.assertEqual(changes['features_removed'], ['F8'])

    def test_features_pushed_out_of_the_tail_are_not_removed(self):
        before = state(10, ['F10', 'F9', 'F8', 'F7'])
        after = state(12, ['N2', 'N1', 'F10', 'F9'])
        changes = server._tree_changes(before, after)
        self.assertEqual(changes['features_added'], ['N2', 'N1'])
        self.assertNotIn('features_removed', changes)

    def test_a_removal_further_back_is_counted(self):
        # Car body: three failed scripts deleted a plane created long before the last features.
        before = state(10, ['F10', 'F9', 'F8', 'F7'])
        after = state(9, ['F10', 'F9', 'F8', 'F7'])
        changes = server._tree_changes(before, after)
        self.assertEqual(changes['features_removed_unnamed'], 1)

    def test_a_rebuild_alone_is_due_a_health_check(self):
        self.assertTrue(server._health_due(state(10, [], stamp=1), state(10, [], stamp=2)))
        self.assertFalse(server._health_due(state(10, [], stamp=1), state(10, [], stamp=1)))


class TailShiftTests(unittest.TestCase):
    def test_a_removal_does_not_report_the_feature_it_shifts_in_as_added(self):
        # 6.45.0rc8 through MCP: 34 -> 33 features; the window of the last 4 took in Lights and Cameras.
        before = state(34, ['OUT_A', 'CRV_A', 'PL_TEST', 'PL_TEST_Points'])
        after = state(33, ['OUT_A', 'PL_TEST', 'PL_TEST_Points', 'Lights and Cameras'])
        changes = server._tree_changes(before, after)
        self.assertEqual(changes['features_removed'], ['CRV_A'])
        self.assertNotIn('features_added', changes)
        self.assertNotIn('features_removed_unnamed', changes)


class FailedScriptTests(unittest.TestCase):
    def failed(self):
        return {'success': False, 'message': 'RuntimeError: boom\n\n=== Traceback ===\nline',
                'error_name': 'PYTHON_EXECUTION_ERROR',
                'data': {'error': {'code': 'PYTHON_EXECUTION_ERROR',
                                   'details': {'script_state': 'PARTIAL_EFFECTS_POSSIBLE'}}}}

    def test_a_failed_script_reports_what_it_changed(self):
        before = state(10, ['F10', 'PL_CHROME_L', 'F8'])
        after = state(9, ['F10', 'F8', 'F7'], stamp=2)
        brief = {'healthy': False, 'error_count': 0, 'warning_count': 1, 'new_count': 1,
                 'new_warnings': [{'feature': 'SK_CHROME_L', 'code': 2, 'code_name': 'swSketchPlaneMissing'}]}
        failed = self.failed()
        with patch.object(server, '_solidworks_facts', return_value={'responding': True}), \
                patch.object(server, '_tree_state', return_value=after), \
                patch.object(server, '_tree_health', return_value=brief), \
                patch.object(server, '_stage'):
            server._post_after_failure(failed, RuntimeError('boom'), 'execute_python',
                                       {'changes', 'health', 'colour_rules'}, before)
        data = failed['data']
        self.assertEqual(data['post_state'], 'read')
        self.assertEqual(data['changes']['features_removed'], ['PL_CHROME_L'])
        self.assertEqual(data['feature_health']['new_warnings'][0]['feature'], 'SK_CHROME_L')
        self.assertIn('=== The part changed before the failure ===', failed['message'])
        self.assertIn('1 new warning: SK_CHROME_L', failed['message'])
        self.assertTrue(failed['message'].startswith('RuntimeError: boom'))
        self.assertEqual(data['error']['details']['script_state'], 'PARTIAL_EFFECTS_FOUND')

    def test_a_solidworks_that_does_not_answer_is_not_read(self):
        failed = self.failed()
        with patch.object(server, '_solidworks_facts', return_value={'responding': False}), \
                patch.object(server, '_tree_state', side_effect=AssertionError('never read')):
            server._post_after_failure(failed, RuntimeError('boom'), 'execute_python', {'changes'}, state(1, []))
        self.assertEqual(failed['data']['post_state'], 'unavailable')

    def test_a_script_that_never_ran_has_no_post_state(self):
        failed = self.failed()
        server._post_after_failure(failed, RuntimeError('boom'), 'namespace', {'changes'}, state(1, []))
        self.assertNotIn('post_state', failed['data'])


class SaveWarningTests(unittest.TestCase):
    def setUp(self):
        health.forget_problems()
        self.addCleanup(health.forget_problems)

    def test_a_save_with_new_problems_says_so(self):
        doc = SimpleNamespace()
        app = SimpleNamespace(ActiveDoc=doc)
        health.remember_problems('C:/body.SLDPRT', [])
        new = [{'feature': 'SK_CHROME_L', 'code': 2, 'warning': True, 'code_name': 'swSketchPlaneMissing'}]
        result = {'success': True, 'message': 'Saved', 'data': {}}
        with patch.object(server.sw_automation, '_sw_app', app), \
                patch.object(server.sw_automation, '_get_doc_path', lambda d: 'C:/body.SLDPRT', create=True), \
                patch('solidworks_mcp.automation.feature_health.whats_wrong', return_value=new), \
                patch('solidworks_mcp.automation.com_utils.read_scope', side_effect=lambda automation: _Null()):
            server._warn_new_problems_on_save(result)
        self.assertIn('saved with 1 new warning: SK_CHROME_L', result['message'])
        self.assertEqual(result['data']['warnings'][0]['code'], 'SAVED_WITH_NEW_PROBLEMS')

    def test_an_unknown_part_is_not_read_at_save(self):
        result = {'success': True, 'message': 'Saved', 'data': {}}
        with patch.object(server.sw_automation, '_sw_app', SimpleNamespace(ActiveDoc=SimpleNamespace())), \
                patch.object(server.sw_automation, '_get_doc_path', lambda d: 'C:/other.SLDPRT', create=True), \
                patch('solidworks_mcp.automation.feature_health.whats_wrong', side_effect=AssertionError('read')):
            server._warn_new_problems_on_save(result)
        self.assertEqual(result['message'], 'Saved')


class SeedTests(unittest.TestCase):
    def setUp(self):
        health.forget_problems()
        self.addCleanup(health.forget_problems)

    def test_the_problems_before_a_change_are_read_once(self):
        calls = []
        automation = SimpleNamespace(_get_doc_path=lambda d: 'C:/body.SLDPRT', _get_doc_title=lambda d: 'body')
        with patch.object(health, 'whats_wrong', side_effect=lambda a, d: calls.append(1) or []), \
                patch.object(health, 'read_scope', side_effect=lambda automation: _Null()):
            self.assertTrue(health.seed_problems(automation, object()))
            self.assertFalse(health.seed_problems(automation, object()))
        self.assertEqual(len(calls), 1)
        new, first = health.remember_problems('C:/body.SLDPRT', [{'feature': 'X', 'code': 1, 'warning': True}])
        self.assertEqual((len(new), first), (1, False))


class _Null:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


# 6.45.0rc13: sheet bodies in the changes of a script.
BOX = (6, (0., 0., 0., 40., 20., 40.))
OPEN_BOX = (5, (0., 0., 0., 40., 20., 40.))


def sheet_state(count, solids, sheets, tail=('F1',)):
    return ('C:/body.SLDPRT', count, solids, 1, tuple(tail), sheets)


class SheetChangesTests(unittest.TestCase):
    def test_a_solid_left_open_became_a_sheet_and_was_not_removed(self):
        # 6.45.0rc12 through MCP: delete_face(mode='delete') on a box gave changes.bodies_removed ['Box'].
        before = sheet_state(10, {'Box': BOX}, {})
        after = sheet_state(11, {}, {'Box': OPEN_BOX}, tail=('DeleteFace1', 'F1'))
        changes = server._tree_changes(before, after)
        self.assertEqual(changes['became_sheet'], ['Box'])
        for key in ('bodies_removed', 'sheets_added'):
            self.assertNotIn(key, changes)
        self.assertEqual((changes['bodies'], changes['sheets']), ({'before': 1, 'after': 0}, {'before': 0, 'after': 1}))
        self.assertEqual(changes['features_added'], ['DeleteFace1'])

    def test_a_sheet_closed_into_a_solid_is_checked_and_painted_as_a_solid(self):
        changes = server._tree_changes(sheet_state(10, {}, {'Box': OPEN_BOX}), sheet_state(11, {'Box': BOX}, {}))
        self.assertEqual(changes['became_solid'], ['Box'])
        self.assertNotIn('bodies_added', changes)
        self.assertEqual(server._solids_touched(changes), {'Box'})

    def test_sheets_trimmed_added_and_renamed_are_reported_apart_from_solids(self):
        before = sheet_state(10, {'Body': BOX}, {'SheetA': (1, (-20., 0., -20., 20., 0., 20.)),
                                                 'Skin': (1, (0., 0., 0., 10., 5., 10.))})
        after = sheet_state(12, {'Body': BOX}, {'SheetA': (1, (0., 0., -20., 20., 0., 20.)),
                                                'Patch': (1, (-5., 0., -5., 5., 0., 5.)),
                                                'Roof': (1, (0., 0., 0., 10., 5., 10.))})
        changes = server._tree_changes(before, after)
        self.assertEqual(changes['sheets_changed'], ['SheetA'])
        self.assertEqual(changes['sheets_changed_detail']['SheetA'], {'faces': [1, 1], 'box_moved_mm': 20.})
        self.assertEqual(changes['sheets_added'], ['Patch'])
        self.assertEqual(changes['sheets_renamed'], [{'from': 'Skin', 'to': 'Roof'}])
        self.assertNotIn('bodies_changed', changes)
        # The kernel brief and the colour rules work on solids: sheets are not handed to them.
        self.assertEqual(server._solids_touched(changes), set())

    def test_a_sheet_change_alone_is_a_change_and_no_change_is_none(self):
        before = sheet_state(10, {}, {'S': (1, (0., 0., 0., 1., 0., 1.))})
        after = sheet_state(10, {}, {'S': (1, (0., 0., 0., 2., 0., 1.))})
        self.assertEqual(server._tree_changes(before, after)['sheets_changed'], ['S'])
        self.assertIsNone(server._tree_changes(before, before))

    def test_a_state_without_sheets_gives_the_solid_changes_alone(self):
        before = ('C:/body.SLDPRT', 10, {'Box': BOX}, 1, ('F1',))
        changes = server._tree_changes(before, sheet_state(11, {}, {'Box': OPEN_BOX}))
        self.assertEqual(changes['bodies_removed'], ['Box'])
        for key in ('became_sheet', 'sheets', 'sheets_added'):
            self.assertNotIn(key, changes)

    def test_the_state_reads_sheets_apart_and_survives_an_unreadable_list(self):
        def body(name, faces, box):
            return SimpleNamespace(Name=name, GetFaceCount=lambda: faces, GetBodyBox=lambda: [v / 1000. for v in box])
        doc = SimpleNamespace(GetFeatureCount=lambda: 12, GetUpdateStamp=lambda: 3, GetType=lambda: 1,
                              FeatureByPositionReverse=lambda index: None)
        automation = SimpleNamespace(app=SimpleNamespace(ActiveDoc=doc), _get_doc_path=lambda d: 'C:/p.SLDPRT',
                                     _get_doc_title=lambda d: 'p',
                                     _get_solid_bodies=lambda d: [body('Box', 6, (0, 0, 0, 40, 20, 40))],
                                     _get_sheet_bodies=lambda d: [body('Lid', 1, (0, 25, 0, 60, 25, 60))])
        with patch.object(server, 'sw_automation', automation):
            state_read = server._tree_state()
        self.assertEqual(state_read[2], {'Box': (6, (0., 0., 0., 40., 20., 40.))})
        self.assertEqual(state_read[5], {'Lid': (1, (0., 25., 0., 60., 25., 60.))})

        def unreadable(d):
            raise RuntimeError('GetBodies2 (sheets) failed')
        automation._get_sheet_bodies = unreadable
        with patch.object(server, 'sw_automation', automation):
            state_read = server._tree_state()
        # The solids are read all the same; the sheets are unknown and give no sheet changes.
        self.assertEqual((list(state_read[2]), state_read[5]), (['Box'], None))

    def test_the_answer_lines_name_the_kind_changes(self):
        self.assertTrue({'became_sheet', 'became_solid', 'sheets_added', 'sheets_removed'} <=
                        {key for key, _ in server.BODY_LINES})


# 6.46.0rc44 (F6 / R6.2): bodies that lost their name to a feature.
BLOCK = (6, (0., 0., 0., 40., 20., 40.))
CUT_BLOCK = (10, (0., 0., 0., 40., 20., 40.))


class NameLostTests(unittest.TestCase):
    def test_a_cut_that_calls_the_body_after_itself_is_a_lost_name(self):
        # 6.46.0rc30 through MCP: a raw cut renamed the body Blk (its feature Blk too) to Cut-Extrude1.
        before = sheet_state(10, {'Blk': BLOCK}, {}, tail=('Blk', 'BLK_SK'))
        after = sheet_state(12, {'Cut-Extrude1': CUT_BLOCK}, {}, tail=('Cut-Extrude1', 'CUT_SK', 'Blk', 'BLK_SK'))
        changes = server._tree_changes(before, after)
        self.assertEqual(changes['name_lost'], [{'was': 'Blk', 'now': 'Cut-Extrude1'}])
        self.assertEqual((changes['bodies_removed'], changes['bodies_added']), (['Blk'], ['Cut-Extrude1']))
        self.assertIn('name_lost', {key for key, _ in server.BODY_LINES})
        self.assertEqual(server._body_item_text(changes['name_lost'][0]), 'Blk -> Cut-Extrude1')

    def test_two_bodies_cut_by_one_feature_pair_by_their_boxes(self):
        left, right = (6, (-30., 0., -5., -10., 10., 5.)), (6, (10., 0., -5., 30., 10., 5.))
        before = sheet_state(10, {'Left': left, 'Right': right}, {}, tail=('F1',))
        after = sheet_state(11, {'Cut-Extrude1[1]': (8, right[1]), 'Cut-Extrude1[2]': (8, left[1])}, {},
                            tail=('Cut-Extrude1', 'F1'))
        lost = server._tree_changes(before, after)['name_lost']
        self.assertEqual(sorted(lost, key=lambda item: item['was']),
                         [{'was': 'Left', 'now': 'Cut-Extrude1[2]'}, {'was': 'Right', 'now': 'Cut-Extrude1[1]'}])

    def test_a_suppression_round_trip_renames_a_body_with_its_geometry(self):
        # F7 probe p5: BlockA came back from a suppression as BossA, the same geometry.
        before = sheet_state(10, {'BlockA': BLOCK}, {}, tail=('CutA', 'BossA'))
        after = sheet_state(10, {'BossA': BLOCK}, {}, tail=('CutA', 'BossA'), )
        changes = server._tree_changes(before, after)
        self.assertEqual(changes['bodies_renamed'], [{'from': 'BlockA', 'to': 'BossA'}])
        self.assertEqual(changes['name_lost'], [{'was': 'BlockA', 'now': 'BossA'}])

    def test_names_of_its_own_and_default_names_are_no_loss(self):
        # A body renamed to a name of its own, a default name taken over by the next feature, an unrelated body.
        before = sheet_state(10, {'Skin': BLOCK, 'Boss-Extrude1': (6, (50., 0., 0., 60., 10., 10.))}, {},
                             tail=('Boss-Extrude1', 'F1'))
        after = sheet_state(11, {'Roof': BLOCK, 'Cut-Extrude1': (8, (50., 0., 0., 60., 10., 10.)),
                                 'Fillet1': (9, (200., 0., 0., 210., 10., 10.))}, {},
                            tail=('Fillet1', 'Cut-Extrude1', 'Boss-Extrude1', 'F1'))
        changes = server._tree_changes(before, after)
        self.assertEqual(changes['bodies_renamed'], [{'from': 'Skin', 'to': 'Roof'}])
        self.assertNotIn('name_lost', changes)

    def test_a_sheet_loses_its_name_like_a_solid(self):
        before = sheet_state(10, {}, {'Hood': (1, (0., 0., 0., 10., 0., 10.))}, tail=('Hood',))
        after = sheet_state(11, {}, {'Surface-Trim1': (1, (0., 0., 0., 6., 0., 10.))}, tail=('Surface-Trim1', 'Hood'))
        self.assertEqual(server._tree_changes(before, after)['name_lost'], [{'was': 'Hood', 'now': 'Surface-Trim1'}])


if __name__ == '__main__':
    unittest.main()
