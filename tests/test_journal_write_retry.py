"""A session journal write that meets a reader (the false quarantine of 12.12.2026 19:03).

Every MCP server process reads %LOCALAPPDATA%\\SolidworksMCP\\session-writer.state.json when it takes the session
lease, and on Windows os.replace onto a file another handle holds open fails with WinError 5. The executor then
recorded OUTCOME_UNKNOWN for an operation whose RUNNING record never reached the disk, although no COM call was made.
The same failure on the final record of a finished operation answered it NOT_EXECUTED and left RUNNING on disk.
These tests never touch the real journal or lease: the executor, its lease and its journal live in a temporary
folder, and the server's own lease is a fake that fails when taken.
"""

import asyncio
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from solidworks_mcp import server
from solidworks_mcp.automation import runtime
from solidworks_mcp.automation.runtime import atomic_json_write
from solidworks_mcp.automation.sta_executor import StaExecutor


WINDOWS_SHARING = unittest.skipUnless(os.name == 'nt', 'Windows refuses to replace a file another handle holds open')
# Pauses for the tests that hold the file through every retry (the real ones add up to 0.63 s).
FAST_RETRIES = (.001, .002, .004)


def ok(**data):
    return {'success': True, 'message': 'test', 'error_code': 0, 'error_name': 'swSuccess', 'data': data}


def access_denied(path):
    """The error os.replace raised at 19:03: PermissionError, WinError 5."""
    return OSError(None, 'Access is denied', str(path) + '.tmp-0', 5, str(path))


def leftovers(folder):
    return sorted(item.name for item in Path(folder).iterdir() if '.tmp-' in item.name)


class AtomicJsonWriteRetries(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.target = self.folder / 'session-writer.state.json'
        self.before = {'status': 'COMPLETED', 'operation_id': 'before'}
        atomic_json_write(self.target, self.before)

    def content(self):
        return json.loads(self.target.read_text(encoding='utf-8'))

    @WINDOWS_SHARING
    def test_a_reader_in_the_way_is_waited_for(self):
        reader = open(self.target, encoding='utf-8')
        self.addCleanup(reader.close)
        real_replace = os.replace
        failures = []

        def replace(source, target):
            try:
                return real_replace(source, target)
            except PermissionError as exc:
                failures.append(exc.winerror)
                reader.close()  # The other process ends its read while the writer waits.
                raise
        with patch.object(runtime.os, 'replace', side_effect=replace):
            atomic_json_write(self.target, {'status': 'RUNNING'})
        self.assertEqual(failures[0], 5)
        self.assertEqual(self.content(), {'status': 'RUNNING'})
        self.assertEqual(leftovers(self.folder), [])

    @WINDOWS_SHARING
    def test_a_reader_that_stays_fails_the_write_after_the_retries(self):
        real_replace = os.replace
        attempts = []

        def replace(source, target):
            attempts.append(Path(source).name)
            return real_replace(source, target)
        with open(self.target, encoding='utf-8'), \
             patch.object(runtime, 'REPLACE_RETRY_DELAYS_SEC', FAST_RETRIES), \
             patch.object(runtime.os, 'replace', side_effect=replace):
            with self.assertRaises(PermissionError) as raised:
                atomic_json_write(self.target, {'status': 'RUNNING'})
        self.assertIn(raised.exception.winerror, runtime.REPLACE_RETRY_WINERRORS)
        # One temporary file, offered at once and again after every pause, then removed.
        self.assertEqual(len(attempts), len(FAST_RETRIES) + 1)
        self.assertEqual(len(set(attempts)), 1)
        self.assertEqual(self.content(), self.before)
        self.assertEqual(leftovers(self.folder), [])

    def test_only_access_denied_and_sharing_violation_are_retried(self):
        real_replace = os.replace
        calls = []

        def sharing_once(source, target):
            calls.append(source)
            if len(calls) == 1:
                raise OSError(None, 'The process cannot access the file', str(source), 32, str(target))
            return real_replace(source, target)
        with patch.object(runtime.os, 'replace', side_effect=sharing_once):
            atomic_json_write(self.target, {'status': 'RUNNING'})
        self.assertEqual(len(calls), 2)
        self.assertEqual(self.content(), {'status': 'RUNNING'})
        # A permission error without WinError 5 or 32 (a real permission problem) and other errors: no retry.
        for error in (PermissionError(13, 'Permission denied'),
                      OSError(None, 'A required privilege is not held', 'a', 1314, 'b'),
                      FileNotFoundError(2, 'No such file or directory')):
            with self.subTest(error=repr(error)):
                calls.clear()

                def failing(source, target):
                    calls.append(source)
                    raise error
                with patch.object(runtime.os, 'replace', side_effect=failing), \
                     self.assertRaises(OSError) as raised:
                    atomic_json_write(self.target, {'status': 'OTHER'})
                self.assertIs(raised.exception, error)
                self.assertEqual(len(calls), 1)
                self.assertEqual(leftovers(self.folder), [])
        self.assertEqual(self.content(), {'status': 'RUNNING'})

    def test_a_write_that_fails_before_the_replace_leaves_no_temporary_file(self):
        with patch.object(runtime.os, 'fsync', side_effect=OSError(5, 'Input/output error')), \
             self.assertRaises(OSError):
            atomic_json_write(self.target, {'status': 'RUNNING'})
        self.assertEqual(self.content(), self.before)
        self.assertEqual(leftovers(self.folder), [])


class ExecutorJournalWriteFailure(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.executor = StaExecutor(self.folder / 'session-writer.lock',
                                    identity_provider=lambda: [{'pid': 123, 'created_at': 1.0}],
                                    initialize=lambda: None, finalize=lambda: None, pump=lambda: None)
        self.addCleanup(self.executor.close)
        self.native = []
        # A finished request leaves the journal that a failed write must leave as it is.
        first = self.executor.submit('get_model_context', {}, self.cad_call)
        self.assertTrue(first.response.result(2)['success'])
        self.wait_idle()
        self.before = self.journal()
        self.assertEqual((self.before['status'], self.before['operation_id']), ('COMPLETED', first.id))
        self.native.clear()

    def cad_call(self):
        self.native.append('called')
        return ok(document='fixture.SLDPRT')

    def journal(self):
        return json.loads(self.executor.state_path.read_text(encoding='utf-8'))

    def wait_idle(self):
        until = time.monotonic() + 2
        while self.executor.status()['worker_busy'] and time.monotonic() < until:
            time.sleep(.005)
        self.assertFalse(self.executor.status()['worker_busy'])

    def failing_write(self, status, switch=None, written=None):
        """The journal write of a record with this status fails (WinError 5) while switch['on'] (always without one).

        written collects (operation_id, status) of every record that reached the disk.
        """
        real_write = self.executor._write

        def write(record):
            if record.get('status') == status and (switch is None or switch['on']):
                raise access_denied(self.executor.state_path)
            real_write(record)
            if written is not None:
                written.append((record.get('operation_id'), record.get('status')))
        return patch.object(self.executor, '_write', side_effect=write)

    def assert_not_executed(self, op, result):
        self.assertEqual(self.native, [])
        self.assertFalse(result['success'])
        self.assertEqual(result['error_name'], 'NOT_EXECUTED')
        data = result['data']
        self.assertEqual((data['operation_id'], data['status'], data['request_executed'], data['reason']),
                         (op.id, 'NOT_EXECUTED', False, 'JOURNAL_WRITE_FAILED'))
        self.assertIn('WinError 5', data['journal_error'])
        status = self.executor.status(op.id)
        self.assertEqual(status['operation']['status'], 'NOT_EXECUTED')
        self.assertFalse(status['quarantined'])
        self.assertFalse(status['busy'])
        # The journal still holds the previous record: nothing to reconcile.
        self.assertEqual(self.journal(), self.before)
        self.assertEqual(leftovers(self.folder), [])

    def test_a_start_the_journal_could_not_record_is_not_executed(self):
        with self.failing_write('RUNNING'):
            op = self.executor.submit('execute_model_code', {'mode': 'create'}, self.cad_call)
            result = op.response.result(2)
        self.wait_idle()
        self.assert_not_executed(op, result)
        # The next request takes the lease and runs.
        again = self.executor.submit('execute_model_code', {'mode': 'create'}, self.cad_call)
        self.assertTrue(again.response.result(2)['success'])
        self.wait_idle()
        self.assertEqual(self.native, ['called'])
        self.assertEqual((self.journal()['status'], self.journal()['operation_id']), ('COMPLETED', again.id))

    @WINDOWS_SHARING
    def test_a_reader_holding_the_journal_through_every_retry(self):
        # 19:03: another server process read the journal while this one wrote RUNNING.
        with open(self.executor.state_path, encoding='utf-8'), \
             patch.object(runtime, 'REPLACE_RETRY_DELAYS_SEC', FAST_RETRIES):
            op = self.executor.submit('execute_model_code', {'mode': 'create'}, self.cad_call)
            result = op.response.result(5)
        self.wait_idle()
        self.assert_not_executed(op, result)
        # The reader is gone: the same request runs.
        again = self.executor.submit('execute_model_code', {'mode': 'create'}, self.cad_call)
        self.assertTrue(again.response.result(2)['success'])
        self.assertEqual(self.native, ['called'])

    @WINDOWS_SHARING
    def test_a_brief_reader_is_waited_for_and_the_request_runs(self):
        reader = open(self.executor.state_path, encoding='utf-8')
        self.addCleanup(reader.close)
        real_replace = os.replace
        failures = []

        def replace(source, target):
            try:
                return real_replace(source, target)
            except PermissionError as exc:
                failures.append(exc.winerror)
                reader.close()  # The other process ends its read while the writer waits.
                raise
        with patch.object(runtime.os, 'replace', side_effect=replace):
            op = self.executor.submit('execute_model_code', {'mode': 'create'}, self.cad_call)
            result = op.response.result(5)
        self.wait_idle()
        self.assertEqual(failures[0], 5)
        self.assertTrue(result['success'])
        self.assertEqual(result['data']['executor'], {'operation_id': op.id, 'status': 'COMPLETED'})
        self.assertEqual(self.native, ['called'])
        self.assertEqual((self.journal()['status'], self.journal()['operation_id']), ('COMPLETED', op.id))
        self.assertFalse(self.executor.status()['quarantined'])

    def test_a_failure_after_the_callback_started_still_quarantines(self):
        with patch('solidworks_mcp.automation.sta_executor.rollback_unconfirmed',
                   side_effect=RuntimeError('bookkeeping failed')):
            op = self.executor.submit('execute_model_code', {'mode': 'create'}, self.cad_call)
            result = op.response.result(2)
        self.wait_idle()
        self.assertEqual(self.native, ['called'])
        self.assertEqual(result['error_name'], 'EXECUTOR_FAILED')
        self.assertEqual(result['data']['status'], 'OUTCOME_UNKNOWN')
        journal = self.journal()
        self.assertEqual((journal['operation_id'], journal['status'], journal['reason']),
                         (op.id, 'OUTCOME_UNKNOWN', 'EXECUTOR_FAILED'))
        self.assertTrue(self.executor.status()['quarantined'])
        blocked = self.executor.submit('execute_model_code', {'mode': 'create'}, self.cad_call)
        self.assertEqual(blocked.response.result(2)['error_name'], 'SESSION_QUARANTINED')
        self.assertEqual(self.native, ['called'])

    def test_a_finished_operation_keeps_its_outcome_when_the_journal_cannot_record_its_end(self):
        switch = {'on': True}
        with self.failing_write('COMPLETED', switch):
            op = self.executor.submit('execute_model_code', {'mode': 'create'}, self.cad_call)
            result = op.response.result(2)
            self.wait_idle()
            # The callback ran: its answer stands, with the journal error beside it.
            self.assertEqual(self.native, ['called'])
            self.assertTrue(result['success'])
            self.assertEqual(result['data']['executor']['status'], 'COMPLETED')
            self.assertIn('WinError 5', result['data']['executor']['journal_error'])
            # On disk its start is still the last record; status() reports the end held in memory.
            self.assertEqual((self.journal()['operation_id'], self.journal()['status']), (op.id, 'RUNNING'))
            status = self.executor.status(op.id)
            self.assertEqual((status['journal']['status'], status['journal']['unwritten']), ('COMPLETED', True))
            self.assertFalse(status['quarantined'])
            self.assertFalse(status['busy'])
            self.assertNotIn('cause', status)
            self.assertEqual(status['operation']['status'], 'COMPLETED')
            # While the end still cannot be written, the next request does not run.
            blocked = self.executor.submit('execute_model_code', {'mode': 'create'}, self.cad_call)
            answer = blocked.response.result(2)
            self.assertEqual((answer['error_name'], answer['data']['reason']), ('NOT_EXECUTED', 'JOURNAL_WRITE_FAILED'))
            self.assertEqual(self.native, ['called'])
            switch['on'] = False
            # Once it can, the end is written first and the request runs.
            again = self.executor.submit('execute_model_code', {'mode': 'create'}, self.cad_call)
            self.assertTrue(again.response.result(2)['success'])
            self.wait_idle()
        self.assertEqual(self.native, ['called', 'called'])
        self.assertEqual((self.journal()['operation_id'], self.journal()['status']), (again.id, 'COMPLETED'))
        self.assertNotIn('unwritten', self.executor.status()['journal'])

    def test_the_end_is_written_between_operations_once_the_journal_takes_it(self):
        switch = {'on': True}
        written = []
        with self.failing_write('COMPLETED', switch, written):
            op = self.executor.submit('execute_model_code', {'mode': 'create'}, self.cad_call)
            self.assertTrue(op.response.result(2)['success'])
            self.wait_idle()
            self.assertEqual(self.journal()['status'], 'RUNNING')
            switch['on'] = False
            # No request follows: the STA thread writes the end between operations (at most once a second).
            until = time.monotonic() + 5
            while (op.id, 'COMPLETED') not in written and time.monotonic() < until:
                time.sleep(.02)
        self.assertIn((op.id, 'COMPLETED'), written)
        journal = self.journal()
        self.assertEqual((journal['operation_id'], journal['status']), (op.id, 'COMPLETED'))
        self.assertTrue(journal['result_summary']['success'])
        self.assertNotIn('unwritten', self.executor.status()['journal'])
        self.assertEqual(self.native, ['called'])

    def test_an_unwritten_end_never_overwrites_a_journal_that_moved_on(self):
        switch = {'on': True}
        written = []
        with self.failing_write('COMPLETED', switch, written):
            op = self.executor.submit('execute_model_code', {'mode': 'create'}, self.cad_call)
            self.assertTrue(op.response.result(2)['success'])
            self.wait_idle()
            # Another process reconciled the RUNNING record this one left (after a SolidWorks restart).
            atomic_json_write(self.executor.state_path, {'status': 'RECONCILED', 'operation_id': 'elsewhere',
                                                         'reconciles': op.id})
            self.assertEqual(self.executor.status()['journal']['status'], 'RECONCILED')
            switch['on'] = False
            again = self.executor.submit('execute_model_code', {'mode': 'create'}, self.cad_call)
            self.assertTrue(again.response.result(2)['success'])
            self.wait_idle()
        self.assertNotIn((op.id, 'COMPLETED'), written)
        self.assertEqual((self.journal()['operation_id'], self.journal()['status']), (again.id, 'COMPLETED'))
        self.assertEqual(self.native, ['called', 'called'])

    def test_an_unwritten_unresolved_end_still_quarantines(self):
        def unconfirmed():
            self.native.append('called')
            return {'success': False, 'message': 'edit failed', 'error_name': 'NATIVE_EDIT_FAILED',
                    'data': {'error': {'document_restored': False, 'details': {'native_mutation_started': True}}}}
        switch = {'on': True}
        with self.failing_write('ROLLBACK_UNCONFIRMED', switch):
            op = self.executor.submit('execute_model_code', {'mode': 'edit'}, unconfirmed)
            result = op.response.result(2)
            self.wait_idle()
            self.assertEqual(result['data']['executor']['status'], 'ROLLBACK_UNCONFIRMED')
            self.assertIn('journal_error', result['data']['executor'])
            status = self.executor.status()
            self.assertEqual((status['journal']['status'], status['journal']['unwritten'], status['quarantined']),
                             ('ROLLBACK_UNCONFIRMED', True, True))
            switch['on'] = False
            # The lease lets the next request in only to write the end; the quarantine check follows it.
            blocked = self.executor.submit('execute_model_code', {'mode': 'create'}, self.cad_call)
            self.assertEqual(blocked.response.result(2)['error_name'], 'SESSION_QUARANTINED')
            self.assertEqual((self.journal()['operation_id'], self.journal()['status']),
                             (op.id, 'ROLLBACK_UNCONFIRMED'))
            recovered = self.executor.submit('reconcile_session', {}, lambda restarted: ok(restarted=restarted),
                                             recovery_id=op.id)
            self.assertFalse(recovered.response.result(2)['data']['restarted'])
            self.wait_idle()
        self.assertEqual(self.native, ['called'])
        self.assertEqual(self.journal()['status'], 'RECONCILED')

    def test_the_mcp_answer_says_the_request_did_not_run(self):
        switch = {'on': True}
        direct = []
        with patch.object(server, 'cad_executor', self.executor), \
             patch.object(server, 'SessionLease', side_effect=AssertionError('unit tests never take the real lease')), \
             patch.object(server, '_call_tool_direct', side_effect=lambda name, arguments: direct.append(name) or ok()), \
             self.failing_write('RUNNING', switch):
            answer = asyncio.run(server.call_tool('get_document_info', {}))
            switch['on'] = False
            repeated = asyncio.run(server.call_tool('get_document_info', {}))
        self.assertTrue(answer.isError)
        self.assertEqual(answer.structuredContent['error_name'], 'NOT_EXECUTED')
        data = answer.structuredContent['data']
        self.assertIs(data['request_executed'], False)
        self.assertEqual(data['reason'], 'JOURNAL_WRITE_FAILED')
        # No quarantine facts and no reconcile_session in the answer.
        self.assertNotIn('unresolved_operation_id', data)
        self.assertNotIn('reconcile_session', json.dumps(answer.structuredContent))
        self.assertFalse(repeated.isError)
        self.assertEqual(direct, ['get_document_info'])
        self.assertFalse(self.executor.status()['quarantined'])


if __name__ == '__main__':
    unittest.main()
