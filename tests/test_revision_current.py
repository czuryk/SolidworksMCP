""""current" for read-only tools, the current revision in STALE_REVISION,
get_model_context(detail="revision")."""
import unittest
from unittest.mock import Mock, patch

from solidworks_mcp.automation.shape_observation import require_target
from solidworks_mcp.error_actions import recovery_actions
from solidworks_mcp.shape_program import ProgramError
from solidworks_mcp.tool_registry import dispatch_new_tool
from tests.test_shape_observation import ObservationTests


class CurrentRevisionTests(ObservationTests):
    def test_current_takes_the_revision_the_part_has_now(self):
        data = self.run_observe(expected_revision='current')
        self.assertEqual(data['revision'], '1')

    def test_a_stale_revision_carries_the_current_one(self):
        with self.assertRaises(ProgramError) as raised:
            self.run_observe(expected_revision='0')
        self.assertEqual(raised.exception.code, 'STALE_REVISION')
        self.assertEqual(raised.exception.details['current_revision'], '1')
        self.assertIn('current revision: 1', str(raised.exception))

    def test_a_delivery_needs_an_exact_revision(self):
        with self.assertRaises(ProgramError) as raised:
            require_target(self.sw, str(self.path), 'current', allow_current=False)
        self.assertEqual(raised.exception.code, 'INVALID_ARGUMENT')


class StaleRecoveryTests(unittest.TestCase):
    def test_a_read_only_call_is_repeated_with_the_current_revision(self):
        arguments = {'document_path': 'C:/p.SLDPRT', 'expected_revision': 'old', 'cameras': [{'name': 'c'}]}
        actions = recovery_actions('STALE_REVISION', 'observe_model', arguments,
                                   {'current_revision': 'new', 'document_dirty': False})
        self.assertEqual(actions[0]['tool'], 'observe_model')
        self.assertEqual(actions[0]['arguments']['expected_revision'], 'new')
        self.assertEqual(actions[0]['arguments']['cameras'], [{'name': 'c'}])
        self.assertEqual(actions[1]['arguments'], {'document_path': 'C:/p.SLDPRT'})

    def test_an_unsaved_change_or_an_edit_is_not_repeated_blindly(self):
        for tool, details in (('observe_model', {'current_revision': 'new', 'document_dirty': True}),
                              ('execute_model_code', {'current_revision': 'new', 'document_dirty': False})):
            actions = recovery_actions('STALE_REVISION', tool, {'document_path': 'C:/p.SLDPRT'}, details)
            self.assertNotIn(tool, [item['tool'] for item in actions if item['tool'] != 'get_model_context'])


class RevisionDetailTests(unittest.TestCase):
    def test_detail_revision_reads_the_revision_only(self):
        automation = Mock()
        automation.model_revision.return_value = {'success': True, 'data': {'revision': 'r', 'detail': 'revision'}}
        answer = dispatch_new_tool(automation, 'get_model_context', {'detail': 'revision', 'document_path': 'C:/p.SLDPRT'})
        self.assertEqual(answer['data']['revision'], 'r')
        automation.model_revision.assert_called_once_with(document_path='C:/p.SLDPRT')
        automation.get_model_context.assert_not_called()

    def test_detail_revision_takes_no_other_argument(self):
        automation = Mock()
        automation._error.side_effect = lambda code, message, **kw: {'success': False, 'error_name': code}
        answer = dispatch_new_tool(automation, 'get_model_context', {'detail': 'revision',
                                                                     'check_edit_compatibility': True})
        self.assertEqual(answer['error_name'], 'INVALID_ARGUMENT')

    def test_defaults_the_desktop_bridge_fills_in_are_no_request(self):
        # 6.45.0rc8 through MCP: the bridge sent include_source and check_edit_compatibility as false.
        automation = Mock()
        automation.model_revision.return_value = {'success': True, 'data': {'revision': 'r'}}
        answer = dispatch_new_tool(automation, 'get_model_context', {
            'detail': 'revision', 'document_path': 'C:/p.SLDPRT', 'include_source': False,
            'check_edit_compatibility': False, 'verbose': False})
        self.assertEqual(answer['data']['revision'], 'r')


if __name__ == '__main__':
    unittest.main()


from tests.test_checkpoints import CheckpointCase  # noqa: E402


class ModelRevisionTests(CheckpointCase):
    def test_the_revision_comes_without_body_extents(self):
        from contextlib import nullcontext
        with patch('solidworks_mcp.automation.shape_service.typed', side_effect=lambda obj, name: obj), \
                patch('solidworks_mcp.automation.shape_service.command_scope', side_effect=lambda app: nullcontext()), \
                patch('solidworks_mcp.automation.shape_service.read_record', return_value=None), \
                patch.object(self.automation, '_shape_body_state', side_effect=AssertionError('no extents')):
            answer = self.automation.model_revision()
        self.assertTrue(answer['success'], answer)
        data = answer['data']
        self.assertEqual((data['revision'], data['feature_count'], data['body_count']), ('rev-v1', 12, 2))
        self.assertFalse(data['document_editable'])
        self.assertEqual(data['document']['title'], 'Body.SLDPRT')
