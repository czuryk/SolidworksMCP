"""What's Wrong during server work: prevention and a strict Close, no SolidWorks."""
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from solidworks_mcp.automation import SolidWorksAutomation
from solidworks_mcp.automation import com_utils, rebuild_dialogs
from solidworks_mcp.error_actions import recovery_actions


def whats_wrong_dialog(title="What's Wrong", buttons=('Close', 'Help'), cls='#32770', confidence=None):
    detail = {'hwnd': 100, 'title': title, 'class': cls, 'blocking': True, 'context_text': 'SOLIDWORKS',
              'controls': [{'hwnd': 200 + i, 'class': 'Button', 'text': text, 'enabled': True, 'visible': True}
                           for i, text in enumerate(buttons)] +
                          [{'hwnd': 300, 'class': 'SysListView32', 'text': 'Cut-Extrude1', 'enabled': True,
                            'visible': True}]}
    detail['classification'], detail['confidence'] = com_utils._classify_dialog(detail)
    if confidence is not None:
        detail['confidence'] = confidence
    detail['text'] = '\n'.join(c['text'] for c in detail['controls'])
    return detail


class ClassificationTests(unittest.TestCase):
    def test_the_title_is_the_signature(self):
        for title in ("What's Wrong", 'What\u2019s Wrong', "WHAT'S WRONG"):
            self.assertEqual(com_utils._classify_dialog({'title': title, 'controls': []}), ('rebuild_error', 0.95))

    def test_other_dialogs_stay_unknown(self):
        self.assertEqual(com_utils._classify_dialog({'title': 'Options', 'controls': []})[0], 'unknown')


class CloseTests(unittest.TestCase):
    def click(self, dialog):
        clicks = []
        with patch('win32api.PostMessage', side_effect=lambda hwnd, message, w, l: clicks.append(hwnd)):
            answer = com_utils.close_rebuild_error_dialog(dialog)
        return answer, clicks

    def test_close_is_clicked_and_the_text_kept(self):
        answer, clicks = self.click(whats_wrong_dialog())
        self.assertTrue(answer['resolved'])
        self.assertEqual(answer['button'], 'Close')
        self.assertEqual(clicks, [200])
        self.assertIn('Cut-Extrude1', answer['text'])

    def test_ok_when_there_is_no_close(self):
        answer, clicks = self.click(whats_wrong_dialog(buttons=('&OK',)))
        self.assertTrue(answer['resolved'])
        self.assertEqual(clicks, [200])

    def test_nothing_else_is_clicked(self):
        cases = [whats_wrong_dialog(title='Options', buttons=('Close',)),
                 whats_wrong_dialog(confidence=0.5),
                 whats_wrong_dialog(cls='swPropertyManager'),
                 whats_wrong_dialog(buttons=('Help', 'Cancel'))]
        for dialog in cases:
            answer, clicks = self.click(dialog)
            self.assertFalse(answer['resolved'], dialog)
            self.assertEqual(clicks, [])


class RecoverEnvironmentTests(unittest.TestCase):
    def setUp(self):
        self.automation = SolidWorksAutomation()
        doc = SimpleNamespace(ClearSelection2=lambda value: True, SketchManager=SimpleNamespace(ActiveSketch=None))
        self.doc = doc
        patcher = patch.object(self.automation, 'get_active_doc', return_value=(doc, None))
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = patch.object(self.automation, 'ensure_features_not_frozen', return_value={'ok': True})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_only_the_rebuild_error_policy_is_accepted(self):
        answer = self.automation.recover_environment(dialog_policy={'unknown': 'close'})
        self.assertEqual(answer['error_name'], 'INVALID_ARGUMENT')
        answer = self.automation.recover_environment(dialog_policy={'rebuild_error': 'ok'})
        self.assertEqual(answer['error_name'], 'INVALID_ARGUMENT')

    def test_whats_wrong_is_closed_with_the_policy(self):
        blocked = {'modal': True, 'window_details': [whats_wrong_dialog()]}
        with patch('solidworks_mcp.automation.transactions.detect_modal_dialog', return_value=blocked), \
                patch('solidworks_mcp.automation.com_utils.detect_modal_dialog',
                      return_value={'modal': False, 'window_details': []}), \
                patch('win32api.PostMessage') as post, \
                patch('solidworks_mcp.automation.feature_health.feature_health',
                      return_value={'healthy': False, 'error_count': 1, 'warning_count': 0,
                                    'errors': [{'feature': 'Cut-Extrude1', 'code': 31}], 'missing_refs': []}):
            answer = self.automation.recover_environment(dialog_policy={'rebuild_error': 'close'})
        self.assertTrue(answer['success'], answer)
        post.assert_called_once()
        self.assertIn('rebuild_error_dialog_closed', answer['data']['actions'])
        self.assertEqual(answer['data']['closed_dialogs'][0]['button'], 'Close')
        self.assertEqual(answer['data']['feature_health']['error_count'], 1)

    def test_without_the_policy_it_closes_as_every_call_does(self):
        # Measured through MCP (6.36): the postflight closed the window right after a refusal
        # that asked for the policy; now the call itself closes it.
        blocked = {'modal': True, 'main_window_enabled': True, 'window_details': [whats_wrong_dialog()]}
        with patch('solidworks_mcp.automation.transactions.detect_modal_dialog', return_value=blocked), \
                patch('solidworks_mcp.automation.com_utils.detect_modal_dialog',
                      return_value={'modal': False, 'window_details': []}), \
                patch('win32api.PostMessage') as post, \
                patch('solidworks_mcp.automation.feature_health.feature_health',
                      return_value={'healthy': True, 'error_count': 0, 'warning_count': 0, 'errors': [],
                                    'missing_refs': []}):
            answer = self.automation.recover_environment()
        self.assertTrue(answer['success'], answer)
        post.assert_called_once()
        self.assertIn('rebuild_error_dialog_closed', answer['data']['actions'])

    def test_with_automatic_closing_off_only_the_policy_closes(self):
        blocked = {'modal': True, 'main_window_enabled': True, 'window_details': [whats_wrong_dialog()]}
        with patch.dict(os.environ, {'SOLIDWORKS_MCP_REBUILD_DIALOGS': '1'}), \
                patch('solidworks_mcp.automation.transactions.detect_modal_dialog', return_value=blocked), \
                patch('win32api.PostMessage') as post:
            answer = self.automation.recover_environment()
        self.assertEqual(answer['error_name'], 'MODAL_DIALOG_BLOCKING')
        post.assert_not_called()
        self.assertIn('dialog_policy', answer['message'])
        with patch.dict(os.environ, {'SOLIDWORKS_MCP_REBUILD_DIALOGS': '1'}), \
                patch('solidworks_mcp.automation.transactions.detect_modal_dialog', return_value=blocked), \
                patch('solidworks_mcp.automation.com_utils.detect_modal_dialog',
                      return_value={'modal': False, 'window_details': []}), \
                patch('win32api.PostMessage') as post, \
                patch('solidworks_mcp.automation.feature_health.feature_health',
                      return_value={'healthy': True, 'error_count': 0, 'warning_count': 0, 'errors': [],
                                    'missing_refs': []}):
            answer = self.automation.recover_environment(dialog_policy={'rebuild_error': 'close'})
        self.assertTrue(answer['success'], answer)
        post.assert_called_once()

    def test_another_dialog_is_named_as_one_for_a_person(self):
        other = dict(whats_wrong_dialog(title='Options', buttons=('OK',)), hwnd=101)
        blocked = {'modal': True, 'window_details': [other]}
        with patch('solidworks_mcp.automation.transactions.detect_modal_dialog', return_value=blocked), \
                patch('win32api.PostMessage') as post:
            answer = self.automation.recover_environment()
        self.assertEqual(answer['error_name'], 'MODAL_DIALOG_BLOCKING')
        post.assert_not_called()
        self.assertIn('by a person', answer['message'])

    def test_an_unknown_dialog_beside_it_blocks_everything(self):
        other = dict(whats_wrong_dialog(title='Options', buttons=('OK',)), hwnd=101)
        blocked = {'modal': True, 'window_details': [whats_wrong_dialog(), other]}
        with patch('solidworks_mcp.automation.transactions.detect_modal_dialog', return_value=blocked), \
                patch('win32api.PostMessage') as post:
            answer = self.automation.recover_environment(dialog_policy={'rebuild_error': 'close'})
        self.assertEqual(answer['error_name'], 'MODAL_DIALOG_BLOCKING')
        post.assert_not_called()


class ServerReportTests(unittest.TestCase):
    def test_a_window_closed_by_the_request_preflight_is_reported_with_the_answer(self):
        # Measured through MCP (6.36): a shape create closed What's Wrong in the preflight of
        # execute_request and the answer did not say so; _call_tool_direct dropped the record.
        from solidworks_mcp import server
        record = [{'windows': [{'title': "What's Wrong", 'resolved': True, 'button': '&Close'}]}]
        automation = SimpleNamespace(_closed_dialogs=[{'windows': 'left by an earlier call'}], _target_activated=None)
        automation.take_closed_dialogs = lambda: SolidWorksAutomation.take_closed_dialogs(automation)

        def preflight_then_body(owner, name, arguments, callback):
            owner._closed_dialogs = list(record)
            return callback()
        with patch.object(server, 'sw_automation', automation), \
                patch.object(server, 'execute_request', side_effect=preflight_then_body), \
                patch.object(server, '_call_tool_direct', return_value={'success': True, 'data': {}}):
            answer = server._execute_cad_request('execute_model_code', {'mode': 'create'})
        self.assertEqual(answer['data']['closed_dialogs'], record)
        self.assertIsNone(automation._closed_dialogs)

    def test_a_record_is_added_to_what_the_body_already_reported(self):
        from solidworks_mcp import server
        early = {'windows': [{'title': "What's Wrong", 'resolved': True}]}
        result = {'success': True, 'data': {'closed_dialogs': [early]}}
        automation = SimpleNamespace(_closed_dialogs=[{'windows': 'postflight'}])
        automation.take_closed_dialogs = lambda: SolidWorksAutomation.take_closed_dialogs(automation)
        with patch.object(server, 'sw_automation', automation):
            server._attach_closed_dialogs(result)
        self.assertEqual(result['data']['closed_dialogs'], [early, {'windows': 'postflight'}])


class RecommendedActionTests(unittest.TestCase):
    def test_a_blocking_whats_wrong_names_the_policy(self):
        details = {'ui': {'window_details': [whats_wrong_dialog()]}}
        actions = recovery_actions('MODAL_DIALOG_BLOCKING', 'execute_python', {}, details)
        self.assertEqual(actions[0]['arguments']['name'], 'recover_environment')
        self.assertEqual(actions[0]['arguments']['arguments'], {'dialog_policy': {'rebuild_error': 'close'}})

    def test_an_unknown_dialog_is_left_to_a_person(self):
        details = {'ui': {'window_details': [whats_wrong_dialog(title='Options')]}}
        actions = recovery_actions('MODAL_DIALOG_BLOCKING', 'execute_python', {}, details)
        self.assertNotIn('recover_environment', [a['arguments'].get('name') for a in actions])


class PreventionTests(unittest.TestCase):
    def test_a_test_double_is_never_touched(self):
        automation = SimpleNamespace(app=SimpleNamespace(GetUserPreferenceToggle=lambda ident: True))
        self.assertIsNone(rebuild_dialogs.suppress(automation))
        self.assertIsNone(rebuild_dialogs.restore(None))

    def test_the_opt_out_keeps_the_setting(self):
        with patch.dict(os.environ, {'SOLIDWORKS_MCP_REBUILD_DIALOGS': '1'}), \
                patch.object(rebuild_dialogs, 'real_application', return_value=True):
            self.assertIsNone(rebuild_dialogs.suppress(SimpleNamespace(app=object())))

    def test_the_option_is_switched_off_and_back(self):
        scope = SimpleNamespace(applied=None)
        scope.apply = lambda values: setattr(scope, 'applied', values)
        scope.restore = lambda: {'restored': ['swShowErrorsEveryRebuild'], 'kept_user_change': [], 'failed': []}
        with patch.object(rebuild_dialogs, 'real_application', return_value=True), \
                patch('solidworks_mcp.automation.export_options.PreferenceScope', return_value=scope):
            made = rebuild_dialogs.suppress(SimpleNamespace(app=object()))
        self.assertIs(made, scope)
        self.assertEqual(scope.applied, {'swShowErrorsEveryRebuild': False})
        self.assertEqual(rebuild_dialogs.restore(made)['restored'], ['swShowErrorsEveryRebuild'])

    def test_a_restart_during_the_call_restores_in_the_new_instance(self):
        results = [{'restored': [], 'kept_user_change': [], 'failed': ['swShowErrorsEveryRebuild']},
                   {'restored': ['swShowErrorsEveryRebuild'], 'kept_user_change': [], 'failed': []}]
        scope = SimpleNamespace(native='old app')
        scope.restore = lambda: results.pop(0)
        new_app = object()
        with patch.object(rebuild_dialogs, 'real_application', return_value=True), \
                patch('solidworks_mcp.automation.com_utils.typed', return_value=None):
            answer = rebuild_dialogs.restore(scope, SimpleNamespace(app=new_app))
        self.assertEqual(answer['restored'], ['swShowErrorsEveryRebuild'])
        self.assertIs(scope.native, new_app)


if __name__ == '__main__':
    unittest.main()
