"""A RUNNING answer says whether a dialog or a hang holds SolidWorks."""
import asyncio
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from solidworks_mcp import server
from solidworks_mcp.automation.sta_executor import Operation, StaExecutor, running


def operation(elapsed, quiet, cpu_quiet=None):
    now = time.time()
    op = Operation('execute_python', {}, lambda: None, 60)
    op.created_at, op.stage = now - elapsed, 'execute_python'
    op.progress = {'phase': 'execute_python', 'started_at': now - elapsed, 'last_advance_at': now - quiet,
                   'last_cpu_advance_at': now - (quiet if cpu_quiet is None else cpu_quiet), 'updated_at': now,
                   'completed': None, 'total': None}
    return op


class RunningAnswerTests(unittest.TestCase):
    def test_a_dialog_in_the_way_is_named(self):
        answer = running(operation(70, 65), {'dialogs': [{'title': 'Open External Referenced documents'}],
                                             'responding': False})
        data = answer['data']
        self.assertEqual(data['solidworks']['dialogs'][0]['title'], 'Open External Referenced documents')
        self.assertIn('dialog holds the operation', data['next_hint'])
        self.assertNotIn('stuck_suspected', data)

    def test_a_window_that_does_not_answer_for_long_is_suspected(self):
        data = running(operation(1065, 900), {'responding': False})['data']
        self.assertTrue(data['stuck_suspected'])
        self.assertIn('restart_solidworks with force=true', data['next_hint'])

    def test_a_busy_but_answering_solidworks_is_no_hang(self):
        # Busy: its CPU time advanced a second ago (6.46.0rc50: an idle one with no CPU time is suspected, below).
        data = running(operation(1065, 900, cpu_quiet=1), {'responding': True})['data']
        self.assertNotIn('stuck_suspected', data)
        data = running(operation(100, 90), {'responding': False})['data']
        self.assertNotIn('stuck_suspected', data)

    def test_an_idle_solidworks_that_answers_is_suspected_as_the_forced_restart_decides(self):
        # 6.46.0rc50: restart_solidworks(force=true) ends an idle SolidWorks whose window answers; the hint says so.
        data = running(operation(1065, 900), {'responding': True})['data']
        self.assertTrue(data['stuck_suspected'])
        self.assertIn('used no CPU time for 900 s', data['next_hint'])

    def test_without_facts_the_answer_is_as_before(self):
        data = running(operation(50, 10))['data']
        self.assertNotIn('solidworks', data)


class FactHookTests(unittest.TestCase):
    def test_the_executor_asks_for_the_facts_of_a_running_answer(self):
        with tempfile.TemporaryDirectory() as directory:
            executor = StaExecutor(Path(directory) / 'session.lock', identity_provider=lambda: [],
                                   initialize=lambda: None, finalize=lambda: None, pump=lambda: None)
            executor.running_facts = lambda: {'responding': True}
            release = threading.Event()
            try:
                op = executor.submit('long', {}, lambda: release.wait(2) and {'success': True})
                answer = asyncio.run(executor.wait(op, .05))
            finally:
                release.set()
                executor.close()
        self.assertEqual(answer['data']['solidworks'], {'responding': True})

    def test_the_server_facts_come_from_the_window_list(self):
        state = {'window_details': [{'title': 'Rebuild', 'blocking': True, 'buttons': ['OK']}],
                 'main_window_hwnd': 0, 'main_window_enabled': False}
        with patch('solidworks_mcp.automation.com_utils.detect_modal_dialog', return_value=state):
            facts = server._solidworks_facts()
        self.assertEqual(facts['dialogs'], [{'title': 'Rebuild', 'buttons': ['OK']}])
        self.assertFalse(facts['main_window_enabled'])

    def test_an_unknown_window_answers_nothing_without_raising(self):
        self.assertIn(server._window_answers(1, timeout_ms=10), (False, None))


if __name__ == '__main__':
    unittest.main()
