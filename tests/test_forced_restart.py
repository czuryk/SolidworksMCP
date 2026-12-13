"""A hung call no longer holds the session; restart_solidworks force=true."""
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from solidworks_mcp import server
from solidworks_mcp.automation import session_restart
from solidworks_mcp.automation.sta_executor import StaExecutor
from solidworks_mcp.error_actions import recovery_actions


def executor(directory):
    return StaExecutor(Path(directory) / 'session.lock', identity_provider=lambda: [{'pid': 4242, 'created_at': 1.}],
                       initialize=lambda: None, finalize=lambda: None, pump=lambda: None)


def started(op, timeout=2.):
    until = time.monotonic() + timeout
    while op.status != 'RUNNING' and time.monotonic() < until:
        time.sleep(.01)
    return op.status == 'RUNNING'


class ForceResetTests(unittest.TestCase):
    def test_a_call_that_never_returns_frees_the_queue_and_resolves_the_journal(self):
        release = threading.Event()
        with tempfile.TemporaryDirectory() as directory:
            work = executor(directory)
            try:
                hung = work.submit('execute_python', {}, lambda: release.wait(10) and {'success': True, 'data': {}})
                self.assertTrue(started(hung))
                reset = work.force_reset(join_sec=.2)
                self.assertEqual((reset['returned'], reset['status']), (False, 'TERMINATED'))
                answer = hung.response.result(1)
                self.assertEqual(answer['error_name'], 'SOLIDWORKS_TERMINATED')
                self.assertEqual(json.loads(Path(work.state_path).read_text())['status'], 'TERMINATED')
                following = work.submit('get_model_context', {}, lambda: {'success': True, 'data': {}})
                self.assertTrue(following.response.result(5)['success'])
                release.set()
                time.sleep(.3)
                journal = json.loads(Path(work.state_path).read_text())
            finally:
                release.set()
                work.close()
        # The late return of the old thread did not overwrite the record of the next call.
        self.assertEqual((journal['operation_id'], journal['status']), (following.id, 'COMPLETED'))
        self.assertEqual(hung.status, 'TERMINATED')

    def test_a_call_that_returns_after_the_end_of_solidworks_is_terminated(self):
        release = threading.Event()
        with tempfile.TemporaryDirectory() as directory:
            work = executor(directory)
            try:
                hung = work.submit('execute_python', {}, lambda: release.wait(10) and
                                   {'success': False, 'message': 'RPC server unavailable', 'data': {}})
                self.assertTrue(started(hung))
                threading.Timer(.1, release.set).start()
                reset = work.force_reset(join_sec=3)
                answer = hung.response.result(1)
                journal = json.loads(Path(work.state_path).read_text())
            finally:
                release.set()
                work.close()
        self.assertTrue(reset['returned'])
        self.assertEqual(answer['error_name'], 'SOLIDWORKS_TERMINATED')
        self.assertTrue(answer['data']['worker_returned'])
        self.assertEqual(journal['status'], 'TERMINATED')

    def test_without_a_running_operation_nothing_is_reset(self):
        with tempfile.TemporaryDirectory() as directory:
            work = executor(directory)
            try:
                self.assertEqual(work.force_reset(join_sec=0), {'operation_id': None, 'returned': None})
            finally:
                work.close()


class ForceRestartTests(unittest.TestCase):
    def run_force(self, active, facts, arguments=None):
        fake = SimpleNamespace(active_facts=lambda: active, force_reset=lambda reason: {'status': 'TERMINATED'})
        with patch.object(server, 'cad_executor', fake), \
                patch.object(server, '_solidworks_facts', return_value=facts), \
                patch.object(server.time, 'sleep'), \
                patch('solidworks_mcp.automation.session_restart.end_processes', return_value=([4242], [])) as ended, \
                patch('solidworks_mcp.automation.session_identity.known_documents',
                      return_value={'paths': ['C:/a.SLDPRT'], 'active': 'C:/a.SLDPRT'}):
            answer, paths, active_path = server._force_restart(arguments or {'force': True})
        return answer, paths, active_path, ended

    def test_a_fresh_call_is_not_ended(self):
        active = {'operation_id': 'op1', 'tool': 'execute_python', 'elapsed_sec': 40., 'seconds_without_progress': 35.,
                  'seconds_without_cpu': None, 'solidworks_processes': [{'pid': 4242, 'created_at': 1.}]}
        answer, paths, _, ended = self.run_force(active, {'responding': False})
        self.assertEqual(answer['error_name'], 'NOT_STUCK')
        self.assertIsNone(paths)
        ended.assert_not_called()

    def test_a_hung_window_after_minutes_without_progress_is_ended(self):
        active = {'operation_id': 'op1', 'tool': 'execute_python', 'elapsed_sec': 1300., 'seconds_without_progress': 1260.,
                  'seconds_without_cpu': 30., 'solidworks_processes': [{'pid': 4242, 'created_at': 1.}],
                  'document_hint': None}
        answer, paths, active_path, ended = self.run_force(active, {'responding': False})
        self.assertTrue(answer['success'], answer)
        self.assertEqual(ended.call_args.args[0], [{'pid': 4242, 'created_at': 1.}])
        self.assertEqual((paths, active_path), (['C:/a.SLDPRT'], 'C:/a.SLDPRT'))

    def test_an_idle_solidworks_without_progress_is_ended_even_if_its_window_answers(self):
        active = {'operation_id': 'op1', 'tool': 'execute_python', 'elapsed_sec': 900., 'seconds_without_progress': 880.,
                  'seconds_without_cpu': 870., 'solidworks_processes': [{'pid': 4242, 'created_at': 1.}]}
        answer, _, _, _ = self.run_force(active, {'responding': True})
        self.assertTrue(answer['success'], answer)

    def test_unconditional_needs_discard_unsaved(self):
        answer, _, _, ended = self.run_force(None, {'responding': True}, {'force': True, 'unconditional': True})
        self.assertEqual(answer['error_name'], 'INVALID_ARGUMENT')
        answer, _, _, ended = self.run_force(None, {'responding': True},
                                             {'force': True, 'unconditional': True, 'discard_unsaved': True})
        self.assertTrue(answer['success'], answer)


class HangSignsTests(unittest.TestCase):
    """6.46.0rc50: the live acceptance of 13.12.2026 (6.46.0rc49 through MCP) answered NOT_STUCK after 47 s without
    progress both for an idle SolidWorks (its CPU time never advanced, so seconds_without_cpu was null) and for a
    message box that held the call; a part opened by open_document was not opened again after the forced restart."""

    def signs(self, active, facts, sampled=None):
        fake = SimpleNamespace(active_facts=lambda: active, before_running=sampled)
        with patch.object(server, 'cad_executor', fake), \
                patch.object(server, '_solidworks_facts', return_value=facts), \
                patch.object(server.time, 'sleep'):
            return server._stuck_signs(30.)

    def test_cpu_time_that_never_advanced_stands_still_since_the_first_sample(self):
        from solidworks_mcp.automation.progress import progress_snapshot
        now = 1000.
        progress = {'phase': 'execute_python', 'started_at': now - 50., 'last_advance_at': now - 50.,
                    'updated_at': now - 50., 'completed': None, 'total': None, 'cpu_seconds': 20.19,
                    'cpu_baseline_at': now - 45.}
        self.assertEqual(progress_snapshot(progress, now)['seconds_without_cpu'], 45.)
        progress['last_cpu_advance_at'] = now - 5.
        self.assertEqual(progress_snapshot(progress, now)['seconds_without_cpu'], 5.)

    def test_the_first_cpu_sample_marks_its_time_for_the_operation(self):
        from solidworks_mcp.automation.runtime import RuntimeState
        runtime = RuntimeState()
        events = []
        runtime.progress_sink = events.append
        with patch('solidworks_mcp.automation.session_identity.solidworks_cpu_seconds', side_effect=[20.0, 20.1]):
            runtime.record_progress('execute_python')
            runtime._cpu_sampled_at = 0.
            runtime.heartbeat()
        self.assertIn('cpu_baseline_at', runtime.progress)
        self.assertNotIn('last_cpu_advance_at', runtime.progress)
        self.assertIn('cpu_baseline_at', events[-1])

    def test_an_idle_solidworks_is_stuck_and_sampled_before_the_verdict(self):
        sampled = Mock()
        active = {'operation_id': 'op1', 'tool': 'execute_python', 'elapsed_sec': 47., 'seconds_without_progress': 46.,
                  'seconds_without_cpu': 41., 'solidworks_processes': [{'pid': 4242, 'created_at': 1.}]}
        self.assertTrue(self.signs(active, {'responding': True}, sampled)['stuck'])
        sampled.assert_called_once()

    def test_a_dialog_that_holds_the_call_is_stuck_after_the_threshold_only(self):
        facts = {'responding': True, 'main_window_enabled': False, 'dialogs': [{'title': 'SOLIDWORKS Design'}]}
        active = {'operation_id': 'op1', 'tool': 'execute_python', 'elapsed_sec': 47., 'seconds_without_progress': 46.,
                  'seconds_without_cpu': None, 'solidworks_processes': [{'pid': 4242, 'created_at': 1.}]}
        self.assertTrue(self.signs(active, facts)['stuck'])
        self.assertFalse(self.signs(dict(active, elapsed_sec=6., seconds_without_progress=6.), facts)['stuck'])
        self.assertFalse(self.signs(active, {'responding': True})['stuck'])

    def test_each_cad_call_notes_the_open_documents_first(self):
        app = object()
        with patch.object(server.sw_automation, '_sw_app', app, create=True), \
                patch('solidworks_mcp.automation.session_identity.note_documents') as noted, \
                patch.object(server, 'execute_request', return_value={'success': True, 'data': {}}):
            server._execute_cad_request('get_model_context', {})
        noted.assert_called_once_with(app)

    def test_a_running_answer_suspects_an_unanswered_dialog_and_an_idle_solidworks(self):
        from solidworks_mcp.automation import sta_executor
        now = time.time()
        op = SimpleNamespace(id='op1', name='execute_python', stage='execute_python', created_at=now - 400.,
                             progress={'phase': 'execute_python', 'started_at': now - 400., 'last_advance_at': now - 400.,
                                       'updated_at': now - 400., 'completed': None, 'total': None, 'cpu_seconds': 20.,
                                       'cpu_baseline_at': now - 390.})
        held = sta_executor.running(op, {'responding': True, 'dialogs': [{'title': 'SOLIDWORKS Design'}]})['data']
        self.assertTrue(held['stuck_suspected'])
        self.assertIn('force=true', held['next_hint'])
        idle = sta_executor.running(op, {'responding': True})['data']
        self.assertTrue(idle['stuck_suspected'])
        self.assertNotIn('window does not answer', idle['next_hint'])
        op.created_at = now - 100.
        self.assertNotIn('stuck_suspected', sta_executor.running(op, {'responding': True,
                                                                      'dialogs': [{'title': 'x'}]})['data'])


class EndProcessTests(unittest.TestCase):
    def test_a_reused_pid_is_left_alone(self):
        started_at = {4242: 1., 777: 99.}
        killed = []

        def kill(command, **kwargs):
            killed.append(int(command[2]))
            started_at.pop(int(command[2]), None)
        with patch.object(session_restart, 'process_created_at', lambda pid: started_at.get(pid)), \
                patch.object(session_restart.subprocess, 'run', side_effect=kill):
            ended, alive = session_restart.end_processes([{'pid': 4242, 'created_at': 1.},
                                                          {'pid': 777, 'created_at': 5.}], timeout=1)
        self.assertEqual((ended, alive, killed), ([4242], [], [4242]))


class BusyActionTests(unittest.TestCase):
    def test_a_long_quiet_operation_offers_the_forced_restart(self):
        details = {'operation_id': 'op1', 'tool': 'execute_python', 'elapsed_sec': 1300.,
                   'progress': {'seconds_without_progress': 1260.}}
        actions = recovery_actions('CAD_SESSION_BUSY', 'restart_solidworks', {}, details)
        self.assertEqual(actions[0]['tool'], 'wait_operation')
        self.assertEqual(actions[1]['arguments']['arguments'], {'force': True})

    def test_a_working_operation_offers_only_the_wait(self):
        details = {'operation_id': 'op1', 'tool': 'execute_python', 'elapsed_sec': 100.,
                   'progress': {'seconds_without_progress': 5.}}
        actions = recovery_actions('CAD_SESSION_BUSY', 'restart_solidworks', {}, details)
        self.assertEqual([item['tool'] for item in actions], ['wait_operation'])


class StartAfterTerminationTests(unittest.TestCase):
    def test_the_saved_documents_open_again_with_their_newest_checkpoint(self):
        from solidworks_mcp.automation import SolidWorksAutomation
        sw = SolidWorksAutomation()
        with patch.object(sw, 'restart_solidworks', return_value={'success': True, 'data': {'restarted': True}}), \
                patch.object(session_restart, 'reopen_documents',
                             return_value={'reopened': [{'title': 'a.SLDPRT', 'path': 'C:/a.SLDPRT'}],
                                           'not_reopened': [], 'active_document': 'C:/a.SLDPRT'}), \
                patch.object(session_restart, 'latest_checkpoint', return_value={'checkpoint_id': 'cp9'}):
            answer = sw.start_after_termination(['C:/a.SLDPRT', 'C:/a.SLDPRT'], 'C:/a.SLDPRT')
        self.assertTrue(answer['success'], answer)
        self.assertEqual(answer['data']['reopened'][0]['latest_checkpoint'], {'checkpoint_id': 'cp9'})
        self.assertTrue(answer['data']['restarted_after_termination'])


if __name__ == '__main__':
    unittest.main()
