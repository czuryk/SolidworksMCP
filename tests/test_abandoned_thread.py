"""6.46.0rc53: the thread of an operation a forced restart answered wakes later and touches nothing shared.

The MCP check of 14.12.2026: restart_solidworks(force=true) left the thread of a sleeping script behind; it woke during
the next script and ran the server's usual cleanup. It put the process-wide sys.stdout back, so the next script's
print reached the MCP stdio stream and the client restarted the server; it restored a SolidWorks option through COM
objects of the ended process and of another thread. Output is now captured per thread (output_router), and such a
thread reports, journals, writes and restores nothing (abandoned).
"""
import io
import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from solidworks_mcp.automation import abandoned, com_utils, export_options, output_router
from solidworks_mcp.automation.python_output import ScriptOutput
from solidworks_mcp.automation.sta_executor import StaExecutor
from tests.test_python_scripts import ScriptCase


EVENTS = {}            # the scripts of LateScriptTests wait on these (the module, under the name it was loaded with)
EVENTS_IMPORT = f"import importlib\nt = importlib.import_module({__name__!r})\n"


def executor(directory):
    return StaExecutor(Path(directory) / 'session.lock', identity_provider=lambda: [{'pid': 4242, 'created_at': 1.}],
                       initialize=lambda: None, finalize=lambda: None, pump=lambda: None)


def started(op, timeout=2.):
    until = time.monotonic() + timeout
    while op.status != 'RUNNING' and time.monotonic() < until:
        time.sleep(.01)
    return op.status == 'RUNNING'


def run_in_thread(target):
    thread = threading.Thread(target=target)
    thread.start()
    thread.join(10)
    return thread


class Streams:
    """The real streams of the process are StringIO doubles, so a write that escapes a capture is seen."""

    def keep_streams(self):
        self.real_out, self.real_err = io.StringIO(), io.StringIO()
        saved = (sys.stdout, sys.stderr, output_router._routers, output_router._protocol)

        def restore():
            sys.stdout, sys.stderr, output_router._routers, output_router._protocol = saved
        self.addCleanup(restore)
        self.addCleanup(lambda: [abandoned.release(ident) for ident in abandoned.abandoned_threads()])
        sys.stdout, sys.stderr = self.real_out, self.real_err
        output_router._routers = None
        output_router._protocol = False


class RouterTests(Streams, unittest.TestCase):
    def setUp(self):
        self.keep_streams()

    def test_each_thread_writes_into_its_own_capture_and_the_streams_stay(self):
        routers = output_router.install()
        found, barrier = {}, threading.Barrier(2)

        def script(name):
            out, err = io.StringIO(), io.StringIO()
            with output_router.capture(out, err):
                barrier.wait(5)
                for index in range(3):
                    print(f'{name} {index}')
                    time.sleep(.01)
                print(f'{name} error', file=sys.stderr)
            found[name] = (out.getvalue(), err.getvalue())
        threads = [threading.Thread(target=script, args=(name,)) for name in ('a', 'b')]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
        self.assertEqual(found['a'], ('a 0\na 1\na 2\n', 'a error\n'))
        self.assertEqual(found['b'], ('b 0\nb 1\nb 2\n', 'b error\n'))
        self.assertEqual((self.real_out.getvalue(), self.real_err.getvalue()), ('', ''))
        self.assertEqual((sys.stdout, sys.stderr), routers)

    def test_outside_a_capture_stdout_goes_to_stderr_in_the_mcp_server(self):
        output_router.install()
        print('a line')
        self.assertEqual(self.real_out.getvalue(), 'a line\n')
        output_router.install(protocol=True)
        print('another line')
        self.assertEqual((self.real_out.getvalue(), self.real_err.getvalue()), ('a line\n', 'another line\n'))

    def test_the_transport_keeps_the_real_buffer_and_a_script_has_none(self):
        real = SimpleNamespace(buffer=io.BytesIO(), write=lambda text: len(text), flush=lambda: None)
        sys.stdout = real
        output_router.install(protocol=True)
        self.assertIs(sys.stdout.buffer, real.buffer)
        with output_router.capture(io.StringIO(), io.StringIO()):
            self.assertFalse(hasattr(sys.stdout, 'buffer'))

    def test_a_left_behind_thread_writes_nowhere(self):
        output_router.install()

        def late():
            abandoned.abandon(threading.get_ident())
            print('late line')
            print('late error', file=sys.stderr)
            abandoned.release()
        run_in_thread(late)
        self.assertEqual((self.real_out.getvalue(), self.real_err.getvalue()), ('', ''))

    def test_streams_another_tool_put_in_place_get_the_routers_again(self):
        output_router.install()
        replaced = io.StringIO()
        sys.stdout = replaced
        out = io.StringIO()
        with output_router.capture(out, io.StringIO()):
            print('captured')
        self.assertEqual((out.getvalue(), replaced.getvalue()), ('captured\n', ''))


class WokenThreadTests(Streams, unittest.TestCase):
    def setUp(self):
        self.keep_streams()

    def test_the_woken_thread_leaves_the_next_script_its_output_progress_and_journal(self):
        output_router.install(protocol=True)
        wake, woken = threading.Event(), threading.Event()
        first_out, second_out = io.StringIO(), io.StringIO()
        late = {}
        with tempfile.TemporaryDirectory() as directory:
            work = executor(directory)
            try:
                def first():
                    with output_router.capture(first_out, io.StringIO()):
                        print('first before')
                        wake.wait(10)        # the call that did not return in time
                        print('first after')
                    # What the server did after a script: a stage, a journal fact, a line outside the capture.
                    work.report_stage('post:tree_state')
                    late['annotated'] = work.annotate(late_fact=True)
                    print('first cleanup')
                    late['abandoned'] = abandoned.is_abandoned()
                    woken.set()
                    return {'success': True, 'data': {}}
                hung = work.submit('execute_python', {}, first)
                self.assertTrue(started(hung))
                reset = work.force_reset(join_sec=.2)
                self.assertEqual((reset['returned'], reset['status']), (False, 'TERMINATED'))

                def second():
                    with output_router.capture(second_out, io.StringIO()):
                        print('second 1')
                        wake.set()           # the left-behind thread wakes while this script runs
                        woken.wait(10)
                        print('second 2')
                    return {'success': True, 'data': {}}
                following = work.submit('execute_python', {}, second)
                answer = following.response.result(15)
                progress = dict(following.progress or {})
                journal = json.loads(Path(work.state_path).read_text())
            finally:
                wake.set()
                work.close()
        self.assertTrue(answer['success'], answer)
        self.assertEqual(second_out.getvalue(), 'second 1\nsecond 2\n')
        self.assertEqual(first_out.getvalue(), 'first before\nfirst after\n')
        # Nothing reached the real stdout (the MCP stdio stream), and the late line went nowhere.
        self.assertEqual(self.real_out.getvalue(), '')
        self.assertNotIn('first cleanup', self.real_err.getvalue())
        self.assertEqual(late, {'annotated': False, 'abandoned': True})
        self.assertNotEqual(progress.get('phase'), 'post:tree_state')
        self.assertEqual((journal['operation_id'], journal['status']), (following.id, 'COMPLETED'))
        self.assertNotIn('late_fact', journal)
        self.assertEqual(hung.status, 'TERMINATED')


class LeftBehindStateTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(lambda: [abandoned.release(ident) for ident in abandoned.abandoned_threads()])

    def test_a_left_behind_command_scope_writes_no_false(self):
        writes = []

        class Native:
            def __setattr__(self, name, value):
                writes.append((name, value))
        native = Native()

        def late():
            with patch.object(com_utils, 'typed', return_value=native):
                with com_utils.command_scope(SimpleNamespace()):
                    abandoned.abandon(threading.get_ident())
        run_in_thread(late)
        self.assertEqual(writes, [('CommandInProgress', True)])

    def test_a_left_behind_script_publishes_nothing_more(self):
        events = []

        def late():
            output = ScriptOutput(publish=events.append, interval=0)
            output.stdout.write('one\n')
            abandoned.abandon(threading.get_ident())
            output.stdout.write('two\n')
            output.close()
        run_in_thread(late)
        self.assertEqual([event['stdout_lines'] for event in events], [1])


class CpuBaselineTests(unittest.TestCase):
    def test_the_first_sample_of_an_operation_is_taken_at_once_after_a_recent_one(self):
        # Live 14.12.2026: the call before had sampled less than 2 s earlier, the baseline waited for the first RUNNING
        # answer, and the forced restart read 29 s of idle at the 34th second (NOT_STUCK under 30).
        from solidworks_mcp.automation.runtime import RuntimeState
        runtime = RuntimeState()
        runtime._cpu_sampled_at = time.time()
        with patch('solidworks_mcp.automation.session_identity.solidworks_cpu_seconds', return_value=20.):
            runtime.record_progress('execute_python')
        self.assertEqual(runtime.progress.get('cpu_seconds'), 20.)
        self.assertIn('cpu_baseline_at', runtime.progress)


class LeftBehindOptionTests(unittest.TestCase):
    """The option a left-behind thread turned off is put back by the next scope of the live thread, not by it."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.values, self.writes = {77: True}, []

        def write(native, kind, ident, value):
            self.writes.append((threading.get_ident(), value))
            self.values[ident] = value
        stack = [patch.object(export_options, 'journal_directory', return_value=Path(temp.name)),
                 patch.object(export_options, 'constant', return_value=77),
                 patch.object(export_options, 'typed', return_value=None),
                 patch.object(export_options, '_read', side_effect=lambda native, kind, ident: self.values[ident]),
                 patch.object(export_options, '_write', side_effect=write)]
        for item in stack:
            item.start()
            self.addCleanup(item.stop)
        self.addCleanup(lambda: [abandoned.release(ident) for ident in abandoned.abandoned_threads()])

    def test_the_left_behind_scope_restores_nothing_and_the_live_one_replays_it(self):
        scopes, go, done = {}, threading.Event(), threading.Event()

        def late():
            scope = export_options.PreferenceScope(SimpleNamespace(), 'rebuild_errors')
            scope.apply({'swShowErrorsEveryRebuild': False})
            scopes['late'] = scope
            go.wait(10)
            scopes['restored'] = scope.restore()
            done.set()
        thread = threading.Thread(target=late)
        thread.start()
        until = time.monotonic() + 5
        while 'late' not in scopes and time.monotonic() < until:
            time.sleep(.01)
        abandoned.abandon(thread.ident)
        self.assertTrue(json.loads(scopes['late'].path.read_text())['abandoned'])
        # The next scope, on the live thread, replays the abandoned journal before its own change.
        live = export_options.PreferenceScope(SimpleNamespace(), 'rebuild_errors')
        self.assertEqual([record['restored'] for record in live.recovered], [['swShowErrorsEveryRebuild']])
        self.assertTrue(self.values[77])
        live.apply({'swShowErrorsEveryRebuild': False})
        go.set()
        done.wait(10)
        thread.join(10)
        self.assertTrue(scopes['restored']['abandoned'])
        self.assertEqual([value for ident, value in self.writes if ident == thread.ident], [False])
        self.assertFalse(self.values[77])     # the live scope's value stands while it runs
        live.restore()
        self.assertTrue(self.values[77])


class LateScriptTests(Streams, ScriptCase):
    def setUp(self):
        super().setUp()
        self.keep_streams()

    def test_a_script_whose_thread_is_left_behind_returns_the_dropped_answer_and_prints_nowhere(self):
        path = self.file('late.py', "import threading\nfrom solidworks_mcp.automation import abandoned\n"
                                    "print('before')\nabandoned.abandon(threading.get_ident())\nprint('after')\n")
        try:
            answer = self.run_python(script_path=path)
        finally:
            abandoned.release()
        self.assertEqual((answer['success'], answer['error_name']), (False, 'SOLIDWORKS_TERMINATED'))
        self.assertTrue(answer['data']['abandoned'])
        self.assertEqual((self.real_out.getvalue(), self.real_err.getvalue()), ('', ''))

    def test_a_script_that_ends_during_another_one_leaves_that_one_its_output(self):
        # With the swap of sys.stdout before 6.46.0rc53, the first script put the real stdout back while the second
        # ran: 'second 2' went to the real stdout (the MCP stdio stream) and 'first 2' into the second's capture.
        EVENTS.update(first=threading.Event(), second=threading.Event(), first_done=threading.Event())
        first = self.file('first.py', EVENTS_IMPORT + "print('first 1')\n"
                                      "t.EVENTS['first'].set()\nt.EVENTS['second'].wait(10)\nprint('first 2')\n")
        second = self.file('second.py', EVENTS_IMPORT + "t.EVENTS['first'].wait(10)\n"
                                        "print('second 1')\nt.EVENTS['second'].set()\n"
                                        "t.EVENTS['first_done'].wait(10)\nprint('second 2')\n")
        answers = {}

        def run(name, path):
            answers[name] = self.run_python(script_path=path)
            if name == 'first':
                EVENTS['first_done'].set()
        threads = [threading.Thread(target=run, args=(name, path)) for name, path in (('first', first),
                                                                                       ('second', second))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(20)
        self.assertEqual(answers['first']['data']['stdout'], 'first 1\nfirst 2\n')
        self.assertEqual(answers['second']['data']['stdout'], 'second 1\nsecond 2\n')
        self.assertEqual(self.real_out.getvalue(), '')

    def test_an_ordinary_script_keeps_its_output_and_the_streams_stay(self):
        answer = self.run_python(code="print('hello')\nimport sys\nprint('oops', file=sys.stderr)\n")
        self.assertTrue(answer['success'], answer)
        self.assertEqual((answer['data']['stdout'], answer['data']['stderr']), ('hello\n', 'oops\n'))
        self.assertEqual((self.real_out.getvalue(), self.real_err.getvalue()), ('', ''))


if __name__ == '__main__':
    unittest.main()
