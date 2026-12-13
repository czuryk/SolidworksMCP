"""The output of a running execute_python script in RUNNING answers."""
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from solidworks_mcp import server
from solidworks_mcp.automation import python_output
from solidworks_mcp.automation.progress import progress_snapshot, update_progress
from solidworks_mcp.automation.python_output import ScriptOutput, clip_tail
from solidworks_mcp.automation.runtime import RuntimeState
from solidworks_mcp.automation.sta_executor import Operation, StaExecutor, compact_progress, running


class TailTests(unittest.TestCase):
    def test_the_last_30_lines_are_kept_and_all_are_counted(self):
        out = ScriptOutput()
        for i in range(100):
            out.stdout.write(f'line {i}\n')
        tail = out.snapshot()
        self.assertEqual(out.lines, 100)
        self.assertEqual((len(tail), tail[0], tail[-1]), (30, 'line 70', 'line 99'))
        self.assertEqual(out.value('stdout').count('\n'), 100)

    def test_a_partial_line_stderr_and_long_lines(self):
        out = ScriptOutput()
        out.stdout.write('first\nhalf')
        out.stderr.write('oops\n')
        out.stdout.write('x' * 1000 + '\n')
        tail = out.snapshot()
        self.assertIn('stderr: oops', tail)
        self.assertEqual(len(tail[-1]), 400)
        self.assertTrue(tail[-1].startswith('halfx'))

    def test_print_goes_through_the_streams(self):
        out = ScriptOutput()
        print('a', 1, file=out.stdout)
        self.assertEqual(out.snapshot(), ['a 1'])


class PublishTests(unittest.TestCase):
    def test_publishing_is_limited_and_the_last_state_follows(self):
        events = []
        out = ScriptOutput(publish=events.append, interval=0.2)
        out.stdout.write('a\n')
        out.stdout.write('b\n')
        self.assertEqual([event['stdout_tail'] for event in events], [['a']])
        time.sleep(0.45)
        self.assertEqual(events[-1]['stdout_tail'], ['a', 'b'])
        self.assertEqual((events[-1]['completed'], events[-1]['unit']), (2, 'lines of output'))
        out.close()
        count = len(events)
        out.stdout.write('c\n')
        time.sleep(0.3)
        self.assertEqual(len(events), count, 'nothing is published after close')

    def test_close_publishes_what_the_interval_held_back(self):
        # Measured through MCP: a 1 s script kept the counter of its first write (0 lines).
        events = []
        out = ScriptOutput(publish=events.append, interval=60)
        out.stdout.write('a')
        out.stdout.write('\n')
        out.stdout.write('b\n')
        self.assertEqual(len(events), 1)
        out.close()
        self.assertEqual((events[-1]['completed'], events[-1]['stdout_tail']), (2, ['a', 'b']))
        out.close()
        self.assertEqual(len(events), 2, 'close publishes once')
        quiet = ScriptOutput(publish=events.append, interval=60)
        quiet.stdout.write('only\n')
        quiet.close()
        self.assertEqual(len(events), 3, 'nothing was held back')

    def test_progress_replaces_the_line_counter(self):
        events = []
        out = ScriptOutput(publish=events.append, interval=0)
        out.stdout.write('x\n')
        out.progress(3, 10, 'Fog chain')
        last = events[-1]
        self.assertEqual((last['stage'], last['completed'], last['total'], last['unit']), ('Fog chain', 3, 10, 'steps'))
        self.assertTrue(last['reset'])
        out.progress(4, 10)
        self.assertNotIn('reset', events[-1])
        self.assertEqual(events[-1]['stage'], 'Fog chain')
        progress = None
        for event in events:
            progress = update_progress(progress, dict(event))
        self.assertEqual((progress['completed'], progress['total']), (4, 10))

    def test_progress_takes_numbers(self):
        out = ScriptOutput()
        for args in (('a',), (1, 0), (True,), (float('nan'),)):
            with self.assertRaises(ValueError):
                out.progress(*args)


class RunningAnswerTests(unittest.TestCase):
    def progress(self, lines):
        return progress_snapshot(update_progress(None, {'stage': 'execute_python', 'stdout_tail': lines,
                                                        'stdout_lines': len(lines), 'completed': len(lines)}))

    def test_five_lines_of_at_most_400_characters(self):
        compact = compact_progress(self.progress([chr(65 + i % 26) * 150 for i in range(30)]))
        self.assertLessEqual(len(compact['tail']), 5)
        self.assertLessEqual(sum(map(len, compact['tail'])), 400)
        self.assertEqual(compact['tail'], ['C' * 150, 'D' * 150])
        self.assertEqual(compact['lines'], 30)
        self.assertNotIn('tail', compact_progress(self.progress(['a']), tail=False))
        self.assertEqual(clip_tail(['x' * 900]), ['x' * 400])

    def test_a_running_answer_carries_the_tail(self):
        op = Operation('execute_python', {}, lambda: None, 10)
        op.progress = update_progress(None, {'stage': 'execute_python', 'stdout_tail': ['one', 'two'],
                                             'stdout_lines': 2, 'completed': 2})
        op.stage = 'execute_python'
        data = running(op)['data']
        self.assertEqual(data['progress']['tail'], ['one', 'two'])


class FakeAutomation:
    is_connected = True
    app = None

    def __init__(self, runtime):
        self._runtime = runtime

    def _get_doc_path(self, doc):
        return ''

    def _get_doc_title(self, doc):
        return ''


class ExecutorTests(unittest.TestCase):
    def test_a_running_script_shows_its_lines_and_fraction(self):
        code = ("import time\nfor i in range(6):\n    print('step', i)\n    progress(i + 1, 6, 'Steps')\n"
                "    time.sleep(0.15)\n")
        with tempfile.TemporaryDirectory() as directory:
            executor = StaExecutor(Path(directory) / 'session.lock', identity_provider=lambda: [],
                                   initialize=lambda: None, finalize=lambda: None, pump=lambda: None)
            runtime = RuntimeState()
            runtime.progress_sink = executor.report_stage
            try:
                with patch.object(server, 'sw_automation', FakeAutomation(runtime)), \
                        patch.object(python_output, 'PUBLISH_INTERVAL', 0.1):
                    op = executor.submit('execute_python', {}, lambda: server._execute_python_fixed(code))
                    time.sleep(0.55)
                    answer = executor.release_waiter(op)
                    final = op.response.result(5)
                status = executor.status(op.id)
            finally:
                executor.close()
        progress = answer['data']['progress']
        self.assertEqual(answer['data']['status'], 'RUNNING')
        self.assertTrue(any(line.startswith('step') for line in progress['tail']), progress)
        self.assertEqual(progress['total'], 6)
        self.assertTrue(final['success'], final)
        self.assertEqual(final['data']['stdout'].count('step'), 6)
        self.assertNotIn('tail', final['data']['executor'].get('progress', {}))
        self.assertTrue(status['operation']['progress']['stdout_tail'])

    def test_the_status_of_a_running_script_has_its_30_lines_once(self):
        lines = [f'line {i}' for i in range(30)]
        gate = threading.Event()
        with tempfile.TemporaryDirectory() as directory:
            executor = StaExecutor(Path(directory) / 'session.lock', identity_provider=lambda: [],
                                   initialize=lambda: None, finalize=lambda: None, pump=lambda: None)
            try:
                op = executor.submit('execute_python', {},
                                     lambda: {'success': gate.wait(5), 'message': '', 'data': {}})
                deadline = time.time() + 5
                while executor.status().get('active') is None and time.time() < deadline:
                    time.sleep(0.01)
                executor.report_stage({'stage': 'execute_python', 'stdout_tail': lines, 'stdout_lines': 30,
                                       'completed': 30})
                status = executor.status(op.id)
            finally:
                gate.set()
                op.response.result(5)
                executor.close()
        self.assertEqual(status['active']['progress']['stdout_tail'], lines)
        self.assertEqual(status['operation']['progress']['stdout_tail'], clip_tail(lines))


if __name__ == '__main__':
    unittest.main()
