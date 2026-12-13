"""Recommended actions where they are promised; honest default codes."""
import unittest

from solidworks_mcp.automation.runtime import enrich_legacy_error
from solidworks_mcp.error_actions import recovery_actions


class ActionTests(unittest.TestCase):
    def test_invalid_views_names_the_accepted_views(self):
        actions = recovery_actions('INVALID_VIEWS', 'observe_model', {'document_path': 'C:/p.SLDPRT'}, {})
        self.assertEqual(actions[0]['tool'], 'observe_model')
        self.assertEqual(actions[0]['arguments'], {'document_path': 'C:/p.SLDPRT', 'views': ['front', 'right']})

    def test_a_vanished_helper_file_offers_a_new_list(self):
        actions = recovery_actions('HELPER_NOT_FOUND', 'execute_python', {}, {})
        self.assertEqual(actions[0]['arguments']['name'], 'register_helpers')

    def test_busy_behind_a_finishing_operation_says_so(self):
        actions = recovery_actions('CAD_SESSION_BUSY', 'execute_python', {},
                                   {'operation_id': 'op1', 'stage': 'post:colour_rules', 'elapsed_sec': 50.,
                                    'progress': {'seconds_without_progress': 3.}})
        self.assertIn('is finishing (stage post:colour_rules)', actions[0]['why'])

    def test_an_internal_error_offers_the_status(self):
        self.assertEqual(recovery_actions('INTERNAL_ERROR', 'observe_model', {}, {})[0]['tool'], 'get_executor_status')


class DefaultCodeTests(unittest.TestCase):
    def test_a_legacy_failure_without_a_pattern_is_a_tool_failure(self):
        result = enrich_legacy_error({'success': False, 'message': 'Failed to open (error 2)', 'data': {}})
        self.assertEqual(result['data']['error']['code'], 'TOOL_FAILED')
        result = enrich_legacy_error({'success': False, 'message': 'Call failed',
                                      'data': {'com_hresult': -2147352567}})
        self.assertEqual(result['data']['error']['code'], 'COM_CALL_FAILED')


if __name__ == '__main__':
    unittest.main()
