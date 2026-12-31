"""The session lease holds back calls that change documents, and acquire can wait (27.12.2026), COM-free.

"""
import asyncio
import json
import os
import tempfile
import time
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ['SOLIDWORKS_MCP_AUTO_RESTART_ABOVE_GB'] = 'off'

import jsonschema  # noqa: E402

from solidworks_mcp import server  # noqa: E402
from solidworks_mcp.automation import lease_work, session_owner  # noqa: E402
from solidworks_mcp.automation.runtime import atomic_json_write  # noqa: E402
from solidworks_mcp.automation.session_identity import OWN_PROCESS  # noqa: E402
from solidworks_mcp.automation.session_lease import SessionLease  # noqa: E402
from solidworks_mcp.automation.sta_executor import StaExecutor  # noqa: E402
from solidworks_mcp.error_actions import recovery_actions  # noqa: E402

EDIT = {'mode': 'edit', 'document_path': 'C:/p.SLDPRT', 'expected_revision': 'r'}


class LeaseCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.path = self.folder / 'session-owner.json'
        stack = ExitStack()
        self.addCleanup(stack.close)
        # Never the real lease and journal of the running servers.
        stack.enter_context(patch.dict(os.environ, {'SOLIDWORKS_MCP_OWNER_FILE': str(self.path),
                                                    'LOCALAPPDATA': str(self.folder)}))
        self.executor = StaExecutor(self.folder / 'session.lock', identity_provider=lambda: [],
                                    initialize=lambda: None, finalize=lambda: None, pump=lambda: None)
        self.calls = []

        def direct(name, arguments, lease_token=None):
            self.calls.append((name, dict(arguments), lease_token))
            return {'success': True, 'message': 'done', 'error_code': 0, 'error_name': 'swSuccess', 'data': {}}
        stack.enter_context(patch.object(server, 'cad_executor', self.executor))
        stack.enter_context(patch.object(server, '_execute_cad_request', side_effect=direct))
        lease_work.forget_opened()
        self.addCleanup(lease_work.forget_opened)

    def tearDown(self):
        self.executor.close()

    def call(self, name, arguments):
        return asyncio.run(server._mcp_call_tool(name, arguments)).structuredContent

    def lease(self, label='A', ttl=600, pid=None, age=0.):
        """A lease another session holds: its token."""
        token = session_owner.session_lease('acquire', label, ttl)['token']
        record = json.loads(self.path.read_text())
        record['renewed_at'] -= age
        if pid:
            record['server'] = pid
        self.path.write_text(json.dumps(record))
        return token


class ChangingCallTests(LeaseCase):
    def test_a_create_or_an_edit_without_the_token_is_refused(self):
        self.lease('parallel session', 600)
        answer = self.call('execute_model_code', dict(EDIT))
        self.assertFalse(answer['success'])
        self.assertEqual(answer['error_name'], 'SESSION_LEASED')
        self.assertIn('parallel session', answer['message'])
        self.assertIn('lease_token', answer['message'])
        self.assertLessEqual(answer['data']['owner']['expires_in_sec'], 600)
        self.assertEqual(self.calls, [])
        self.assertFalse(answer['data']['request_executed'])

    def test_the_token_lets_it_through_and_never_reaches_the_request(self):
        token = self.lease()
        answer = self.call('execute_model_code', {**EDIT, 'lease_token': token})
        self.assertTrue(answer['success'], answer)
        self.assertEqual(self.calls, [('execute_model_code', EDIT, token)])

    def test_expert_tools_take_the_token_beside_the_name(self):
        token = self.lease()
        call = {'action': 'call', 'name': 'execute_python', 'arguments': {'code': 'result = 1'}}
        self.assertEqual(self.call('expert_tools', call)['error_name'], 'SESSION_LEASED')
        self.assertTrue(self.call('expert_tools', {**call, 'lease_token': token})['success'])
        nested = {**call, 'arguments': {'code': 'result = 1', 'lease_token': token}}
        self.assertTrue(self.call('expert_tools', nested)['success'])
        self.assertEqual([entry[2] for entry in self.calls], [token, token])
        self.assertTrue(all('lease_token' not in entry[1] for entry in self.calls))

    def test_reading_needs_no_lease(self):
        self.lease()
        for name, arguments in (
                ('inspect_model', {'document_path': 'C:/p.SLDPRT', 'expected_revision': 'current'}),
                ('observe_model', {'document_path': 'C:/p.SLDPRT', 'expected_revision': 'current',
                                   'directory': 'C:/v'}),
                ('export_model', {'document_path': 'C:/p.SLDPRT', 'expected_revision': 'r', 'directory': 'C:/e'})):
            with self.subTest(name=name):
                self.assertTrue(self.call(name, arguments)['success'])

    def test_an_expired_lease_or_one_of_a_gone_server_does_not_hinder(self):
        self.lease(ttl=60, age=61)
        self.assertTrue(self.call('execute_model_code', dict(EDIT))['success'])
        self.lease(pid={'pid': 999999, 'created_at': 1.})
        self.assertTrue(self.call('execute_model_code', dict(EDIT))['success'])

    def test_any_tool_takes_the_token_even_where_its_schema_does_not_name_it(self):
        token = self.lease()
        answer = self.call('inspect_model', {'document_path': 'C:/p.SLDPRT', 'expected_revision': 'current',
                                             'lease_token': token})
        self.assertTrue(answer['success'], answer)
        self.assertEqual(self.calls[0][2], token)

    def test_the_schemas_name_the_token(self):
        jsonschema.validate({'code': 'x', 'mode': 'create', 'output_path': 'C:/p.SLDPRT', 'lease_token': 't'},
                            server._full_tool('execute_model_code').inputSchema)
        jsonschema.validate({'action': 'call', 'name': 'x', 'lease_token': 't'},
                            server._full_tool('expert_tools').inputSchema)
        jsonschema.validate({'action': 'acquire', 'label': 'x', 'wait_sec': 600},
                            server._full_tool('session_lease').inputSchema)
        jsonschema.validate({'action': 'release', 'token': 't', 'close_opened': True},
                            server._full_tool('session_lease').inputSchema)
        self.assertLessEqual(len(server._full_tool('session_lease').description), 1024)

    def test_the_advice_is_a_valid_call(self):
        actions = recovery_actions('SESSION_LEASED', 'execute_model_code', dict(EDIT), {})
        call = actions[0]['arguments']
        self.assertEqual((call['name'], call['arguments']['wait_sec']), ('session_lease', 600))
        jsonschema.validate(call['arguments'], server._full_tool('session_lease').inputSchema)


class WaitingAcquireTests(LeaseCase):
    """A second session waits for the release instead of asking again and again."""

    def acquire(self, **arguments):
        return self.call('expert_tools', {'action': 'call', 'name': 'session_lease', 'arguments': {
            'action': 'acquire', 'label': 'B', **arguments}})

    def test_it_waits_for_the_release_and_goes_on(self):
        token = self.lease('A')

        async def scenario():
            waiting = asyncio.create_task(server._mcp_call_tool('expert_tools', {
                'action': 'call', 'name': 'session_lease',
                'arguments': {'action': 'acquire', 'label': 'B', 'wait_sec': 20}}))
            await asyncio.sleep(.2)
            self.assertFalse(waiting.done())
            session_owner.session_lease('release', token=token)
            return (await asyncio.wait_for(waiting, 5)).structuredContent
        with patch.object(server, 'LEASE_POLL_SEC', .05):
            answer = asyncio.run(scenario())
        self.assertTrue(answer['success'], answer)
        self.assertEqual(answer['data']['owner']['label'], 'B')
        self.assertTrue(answer['data']['token'])
        self.assertGreater(answer['data']['waited_sec'], .1)

    def test_it_names_the_holder_when_the_time_is_over(self):
        self.lease('A', 600)
        with patch.object(server, 'LEASE_POLL_SEC', .02):
            answer = self.acquire(wait_sec=.1)
        self.assertEqual(answer['error_name'], 'SESSION_LEASED')
        details = answer['data']['error']['details']
        self.assertEqual(details['owner']['label'], 'A')
        self.assertNotIn('repeat', details)

    def test_a_client_with_a_short_call_limit_is_told_to_go_on(self):
        self.lease('A', 600)
        with patch.object(server, 'LEASE_POLL_SEC', .02), patch.object(server, '_wait_limit', return_value=.1):
            answer = self.acquire(wait_sec=600)
        self.assertEqual(answer['error_name'], 'SESSION_LEASED')
        self.assertIn('same arguments', answer['data']['error']['details']['repeat'])

    def test_it_waits_for_the_operation_that_runs(self):
        journal = SessionLease().state_path
        journal.parent.mkdir(parents=True, exist_ok=True)
        running = {'status': 'RUNNING', 'tool': 'execute_model_code', 'operation_id': 'op', 'started_at': time.time() - 3,
                   'owner_pid': OWN_PROCESS['pid'], 'owner_started_at': OWN_PROCESS['created_at'],
                   'document_hint': 'C:/p.SLDPRT'}
        atomic_json_write(str(journal), running)
        with patch.object(server, 'LEASE_POLL_SEC', .02):
            answer = self.acquire(wait_sec=.1)
            # The lease is taken at once; the operation of the other session is named while it runs.
            self.assertTrue(answer['success'])
            self.assertEqual(answer['data']['running_now']['tool'], 'execute_model_code')
            atomic_json_write(str(journal), {**running, 'status': 'COMPLETED'})
            again = self.acquire(wait_sec=5, token=answer['data']['token'])
        self.assertNotIn('running_now', again['data'])
        self.assertLess(again['data']['waited_sec'], 2)

    def test_an_operation_of_a_gone_process_holds_nothing_up(self):
        self.assertEqual(lease_work.running_operation({'status': 'RUNNING', 'tool': 'x', 'owner_pid': 999999,
                                                       'owner_started_at': 1.}), {})


class OpenedDocumentTests(LeaseCase):
    """Release names what the session opened and closes it on request."""

    def documents(self):
        def document(path, unsaved=False, visible=True):
            return SimpleNamespace(GetPathName=path, GetSaveFlag=unsaved, Visible=visible)
        return [document('C:/part.SLDPRT'), document('C:/asm.SLDASM'), document('C:/changed.SLDPRT', unsaved=True),
                document('C:/inner.SLDPRT', visible=False), document('C:/theirs.SLDPRT')]

    def opened(self, token):
        lease_work.note_opened(['C:/theirs.SLDPRT'], ['C:/theirs.SLDPRT', 'C:/part.SLDPRT', 'C:/asm.SLDASM',
                                                     'C:/inner.SLDPRT'], 'execute_model_code', token)
        lease_work.note_opened(['C:/theirs.SLDPRT', 'C:/part.SLDPRT', 'C:/asm.SLDASM', 'C:/inner.SLDPRT'],
                               ['C:/theirs.SLDPRT', 'C:/part.SLDPRT', 'C:/asm.SLDASM', 'C:/inner.SLDPRT',
                                'C:/changed.SLDPRT'], 'execute_python', token)

    def automation(self):
        automation = Mock(spec=['app', 'close_document', '_error', '_result'])
        automation.app = SimpleNamespace(GetDocuments=self.documents())
        automation.close_document.side_effect = lambda document_path: {'success': True, 'message': ''}
        return automation

    def test_a_document_closed_meanwhile_is_forgotten(self):
        self.opened('t')
        lease_work.note_opened(['C:/part.SLDPRT'], ['C:/part.SLDPRT'], 'x', 't')
        self.assertEqual(lease_work.opened_under('t')[0], ['C:/part.SLDPRT'])

    def test_unchanged_documents_are_closed_the_assembly_first(self):
        self.opened('t')
        automation = self.automation()
        report = lease_work.close_opened(automation, 't')
        self.assertEqual(report['closed'], ['C:/asm.SLDASM', 'C:/part.SLDPRT'])
        self.assertEqual(report['kept'], [{'path': 'C:/changed.SLDPRT', 'reason': 'unsaved changes'}])
        self.assertNotIn('C:/theirs.SLDPRT', [call.kwargs['document_path']
                                              for call in automation.close_document.call_args_list])

    def test_what_a_call_without_the_token_opened_stays(self):
        self.opened(None)
        report = lease_work.close_opened(self.automation(), 't')
        self.assertEqual(report['closed'], [])
        self.assertEqual({item['reason'] for item in report['kept']}, {'opened by a call without lease_token'})

    def test_release_lists_them_without_solidworks(self):
        token = self.lease('A')
        self.opened(token)
        answer = self.call('expert_tools', {'action': 'call', 'name': 'session_lease',
                                            'arguments': {'action': 'release', 'token': token}})
        self.assertTrue(answer['success'], answer)
        self.assertIn('C:/part.SLDPRT', answer['data']['opened_documents'])
        self.assertIn('close_opened=true', answer['message'])
        self.assertIsNone(session_owner.live_owner())
        self.assertEqual(self.calls, [])

    def test_only_a_closing_release_needs_solidworks(self):
        self.assertTrue(server._is_com_free('session_lease', {'action': 'release'}))
        self.assertTrue(server._is_com_free('session_lease', {'action': 'acquire'}))
        self.assertFalse(server._is_com_free('session_lease', {'action': 'release', 'close_opened': True}))

    def test_a_wrong_token_closes_nothing(self):
        token = self.lease('A')
        self.opened(token)
        automation = SimpleNamespace(close_document=Mock(side_effect=AssertionError('not the holder')))
        for name in ('session_lease', 'lease_answer'):
            setattr(automation, name, getattr(session_owner.SessionOwnerOperations, name).__get__(automation))
        automation._error = lambda code, message, details=None: {'success': False, 'error_name': code}
        answer = automation.session_lease('release', token='other', close_opened=True)
        self.assertEqual(answer['error_name'], 'LEASE_NOT_HELD')
        self.assertIsNotNone(session_owner.live_owner())


if __name__ == '__main__':
    unittest.main()
