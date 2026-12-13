"""Named stages after a script, timings, post=[...], CPU in RUNNING."""
import asyncio
import time
import unittest
from unittest.mock import patch

from solidworks_mcp import server
from solidworks_mcp.automation.progress import progress_snapshot
from solidworks_mcp.automation.runtime import RuntimeState
from solidworks_mcp.automation.sta_executor import StaExecutor
from tests.test_python_scripts import ScriptCase


class StageTimingTests(ScriptCase):
    def test_a_script_answer_names_where_the_time_went(self):
        answer = self.run_python(code="print('x')")
        timings = answer['data']['timings_ms']
        for key in ('tree_before', 'helpers', 'script', 'tree_after', 'colour_rules', 'total'):
            self.assertIn(key, timings)
        self.assertGreaterEqual(timings['total'], timings['script'])

    def test_post_leaves_out_the_checks_a_reading_script_does_not_need(self):
        with patch.object(server, '_tree_state', side_effect=AssertionError('no tree read')):
            answer = self.run_python(code="print('x')", post=[])
        self.assertTrue(answer['success'], answer)
        self.assertEqual(answer['data']['post'], [])
        self.assertNotIn('tree_after', answer['data']['timings_ms'])

    def test_an_unknown_post_step_is_refused(self):
        error = self.error(self.run_python(code="print('x')", post=['colours']))
        self.assertEqual(error['code'], 'INVALID_ARGUMENT')

    def test_the_stages_are_published_in_order(self):
        stages = []
        with patch.object(server.sw_automation._runtime, 'record_progress',
                          side_effect=lambda stage, **kw: stages.append(stage)):
            self.run_python(code="pass", checkpoint=False)
        self.assertEqual(stages[:2], ['execute_python', 'post:tree_state'])
        self.assertIn('post:colour_rules', stages)


class NoProgressTests(unittest.TestCase):
    def snapshot(self, phase, quiet):
        now = time.time()
        return progress_snapshot({'phase': phase, 'started_at': now - quiet, 'last_advance_at': now - quiet,
                                  'updated_at': now, 'completed': None, 'total': None}, now)

    def test_the_servers_own_stages_are_no_stall(self):
        for phase in ('post:colour_rules', 'post:health', 'checkpoint'):
            self.assertNotIn('warning', self.snapshot(phase, 120), phase)
        self.assertEqual(self.snapshot('execute_python', 120)['warning'], 'NO_PROGRESS_OBSERVED')

    def test_a_heartbeat_hands_the_cpu_time_to_the_operation(self):
        runtime = RuntimeState()
        events = []
        runtime.progress_sink = events.append
        with patch('solidworks_mcp.automation.session_identity.solidworks_cpu_seconds', side_effect=[10.0, 25.0]):
            runtime.record_progress('execute_python')
            runtime._cpu_sampled_at = 0.
            runtime.heartbeat()
        self.assertEqual(events[-1]['stage'], 'execute_python')
        self.assertEqual(events[-1]['cpu_seconds'], 25.0)
        self.assertIn('last_cpu_advance_at', events[-1])

    def test_the_executor_calls_the_hook_before_a_running_answer(self):
        import tempfile
        from pathlib import Path
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        # A lease of its own: the default one is the journal of the real server.
        executor = StaExecutor(Path(temp.name) / 'session.lock', identity_provider=lambda: [],
                               initialize=lambda: None, finalize=lambda: None, pump=lambda: None)
        self.addCleanup(executor.close)
        calls = []
        executor.before_running = lambda: calls.append(1)
        import threading
        release = threading.Event()
        op = executor.submit('long', {}, lambda: release.wait(2) and {'success': True})
        answer = asyncio.run(executor.wait(op, .05))
        release.set()
        self.assertEqual(answer['data']['status'], 'RUNNING')
        self.assertEqual(calls, [1])


if __name__ == '__main__':
    unittest.main()
