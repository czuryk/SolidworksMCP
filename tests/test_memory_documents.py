"""Open documents are not a leak; no auto-restart with several open."""
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from solidworks_mcp.automation import session_identity as identity
from solidworks_mcp.automation import shape_service
import tempfile

# R5: tests never read the session lease a running server keeps in %LOCALAPPDATA% (a live lease skipped the
# automatic restart and refused restart_solidworks in these tests).
os.environ.setdefault('SOLIDWORKS_MCP_OWNER_FILE',
                      os.path.join(tempfile.mkdtemp(prefix='sw-mcp-tests-'), 'session-owner.json'))


class Memory:
    def __init__(self, gb):
        self.gb = gb

    def __enter__(self):
        self.patches = [patch.object(identity, 'solidworks_processes', lambda: [{'pid': 999998}]),
                        patch.object(identity, 'process_private_bytes', lambda pid: self.gb * 2**30),
                        patch.object(identity, 'physical_memory', lambda: 64 * 2**30),
                        patch.object(identity, 'commit_memory', lambda: (40 * 2**30, 80 * 2**30)),
                        patch.dict(identity._baseline, {}, clear=True), patch.dict(identity._mark, {}, clear=True),
                        patch.dict(identity._documents, {}, clear=True)]
        for item in self.patches:
            item.start()
        return self

    def __exit__(self, *exc):
        for item in reversed(self.patches):
            item.stop()
        return False


def app(count):
    return SimpleNamespace(GetDocumentCount=lambda: count)


class OpenDocumentTests(unittest.TestCase):
    def test_seven_open_documents_are_no_growth_warning(self):
        # 06.12.2026: a fresh SolidWorks (0.32 GB) with seven small documents held 6.4 GB.
        with Memory(.32) as memory:
            identity.solidworks_memory(app(0))
            memory.gb = 6.4
            state = identity.solidworks_memory(app(7))
        self.assertEqual(state['open_documents'], 7)
        self.assertNotIn('warning', state)

    def test_growth_beyond_the_documents_still_warns_and_names_them(self):
        with Memory(.32) as memory:
            identity.solidworks_memory(app(1))
            memory.gb = 12.
            state = identity.solidworks_memory(app(3))
        self.assertEqual(state['reasons'], ['growth_since_start'])
        self.assertIn('3 open documents', state['action'])
        self.assertIn('close_document', state['action'])

    def test_one_document_keeps_the_restart_advice(self):
        with Memory(.32) as memory:
            identity.solidworks_memory(app(1))
            memory.gb = 9.
            state = identity.solidworks_memory(app(1))
        self.assertIn('restart_solidworks', state['action'])
        self.assertNotIn('after many rebuilds', state['action'])

    def test_the_count_read_on_the_sta_reaches_the_com_free_reader(self):
        with Memory(2.):
            identity.solidworks_memory(app(4))
            self.assertEqual(identity.solidworks_memory()['open_documents'], 4)
            identity.forget_documents()
            self.assertNotIn('open_documents', identity.solidworks_memory())


class AutoRestartTests(unittest.TestCase):
    def prepare(self, count):
        restarted = []
        automation = SimpleNamespace(_sw_app=app(count),
                                     restart_solidworks=lambda **kw: restarted.append(kw) or {'success': True})
        with Memory(11.), patch.dict(os.environ, {'SOLIDWORKS_MCP_AUTO_RESTART_ABOVE_GB': '10'}):
            note = shape_service.prepare_build_memory(automation)
        return note, restarted

    def test_several_open_documents_stop_the_auto_restart(self):
        note, restarted = self.prepare(5)
        self.assertEqual(restarted, [])
        self.assertEqual((note['code'], note['open_documents']), ('SOLIDWORKS_AUTO_RESTART_SKIPPED', 5))

    def test_one_open_document_restarts_as_before(self):
        note, restarted = self.prepare(1)
        self.assertEqual(len(restarted), 1)
        self.assertEqual(note['code'], 'SOLIDWORKS_AUTO_RESTARTED')

    def test_no_restart_while_an_assembly_program_rebuilds_its_parts(self):
        # 6.46.0rc13 through MCP: an assembly edit closed its assembly to rebuild a part, one document was left open,
        # and the memory guard restarted SolidWorks under it.
        from solidworks_mcp.automation.assembly_parts import no_restart
        restarted = []
        automation = SimpleNamespace(_sw_app=app(1),
                                     restart_solidworks=lambda **kw: restarted.append(kw) or {'success': True})
        with Memory(11.), patch.dict(os.environ, {'SOLIDWORKS_MCP_AUTO_RESTART_ABOVE_GB': '10'}):
            with no_restart(automation, 'An edit of set.SLDASM rebuilds its parts'):
                note = shape_service.prepare_build_memory(automation)
            self.assertIsNone(getattr(automation, '_hold_restart'))
            after = shape_service.prepare_build_memory(automation)
        self.assertEqual(note['code'], 'SOLIDWORKS_AUTO_RESTART_SKIPPED')
        self.assertIn('An edit of set.SLDASM rebuilds its parts', note['message'])
        self.assertEqual((len(restarted), after['code']), (1, 'SOLIDWORKS_AUTO_RESTARTED'))


class ServerMemoryTests(unittest.TestCase):
    def test_the_report_names_the_process_memory_and_the_allocating_lines(self):
        import tracemalloc
        from solidworks_mcp.automation import SolidWorksAutomation
        sw = SolidWorksAutomation()
        was = tracemalloc.is_tracing()
        try:
            first = sw.server_memory(start_tracing=True, object_types=False)
            kept = [bytearray(1024) for _ in range(200)]
            answer = sw.server_memory(top=5)
        finally:
            if not was:
                tracemalloc.stop()
        self.assertTrue(first['success'], first)
        self.assertTrue(answer['data']['tracing'])
        self.assertGreater(answer['data']['private_mb'], 0)
        self.assertLessEqual(len(answer['data']['top_allocations']), 5)
        self.assertEqual(len(answer['data']['top_object_types']), 5)
        self.assertEqual(len(kept), 200)

    def test_without_tracing_the_answer_says_how_to_start_it(self):
        import tracemalloc
        from solidworks_mcp.automation import SolidWorksAutomation
        if tracemalloc.is_tracing():
            self.skipTest('tracemalloc runs for the whole test process')
        answer = SolidWorksAutomation().server_memory(object_types=False)
        self.assertIn('start_tracing=true', answer['data']['note'])



SUITE_CHECK = r"""
import json, os, sys, tempfile, unittest
from unittest.mock import patch
root, tests, var = sys.argv[1], sys.argv[2], sys.argv[3]
modules, names = sys.argv[4].split(','), sys.argv[5].split(',')
sys.path[:0] = [root, tests]
os.environ['SOLIDWORKS_MCP_OWNER_FILE'] = os.path.join(tempfile.mkdtemp(prefix='sw-mcp-tests-'), 'owner.json')
from solidworks_mcp.automation import session_identity, session_restart
guard = {}
for name in modules:
    os.environ.pop(var, None)
    __import__(name)
    guard[name] = os.environ.get(var)
restarts = []
with patch.object(session_identity, 'solidworks_memory',
                  lambda app=None: {'solidworks_private_gb': 11.7, 'open_documents': 0}), \
        patch.object(session_restart.SessionRecoveryOperations, 'restart_solidworks',
                     lambda self, **kw: restarts.append(kw) or {'success': True}):
    result = unittest.TextTestRunner(stream=open(os.devnull, 'w')).run(
        unittest.defaultTestLoader.loadTestsFromNames(names))
print(json.dumps({'guard': guard, 'ran': result.testsRun, 'problems': len(result.failures) + len(result.errors),
                  'restarts': len(restarts)}))
"""


class SuiteRestartTests(unittest.TestCase):
    """13.12.2026: the full unit suite restarted SolidWorks while it held 11.7 GB with no document open. These tests
    run an edit on a real SolidWorksAutomation (with a fake application), and the memory guard of shape builds read
    the real SolidWorks process and called the real restart_solidworks. Their modules turn the guard off as they are
    imported; this runs them in a process of their own with SolidWorks reading 11.7 GB and the restart recorded."""

    MODULES = ('test_shape_limits', 'test_shape_patch', 'test_shape_service_commit')
    TESTS = ('test_shape_limits.ShapeLimitTests.test_edit_code_patch_and_parameter_overrides',
             'test_shape_patch.ServiceTests.test_rejected_patch_leaves_the_document_untouched',
             'test_shape_service_commit.ShapeServiceCommitTests.test_committed_edit_survives_parameter_read_failure',
             'test_shape_service_commit.ShapeServiceCommitTests.test_committed_edit_survives_revision_read_failure',
             'test_shape_service_commit.ShapeServiceCommitTests.'
             'test_mutation_scope_restores_owner_before_save_or_rollback',
             'test_shape_service_commit.ShapeServiceCommitTests.'
             'test_program_preflight_failure_preserves_saved_document_without_checkpoint')

    def test_the_shape_edit_tests_never_restart_solidworks(self):
        import json
        import subprocess
        import sys
        from pathlib import Path
        tests = Path(__file__).resolve().parent
        var = 'SOLIDWORKS_MCP_AUTO_RESTART_ABOVE_GB'
        env = {key: value for key, value in os.environ.items() if key != var}
        done = subprocess.run([sys.executable, '-c', SUITE_CHECK, str(tests.parent), str(tests), var,
                               ','.join(self.MODULES), ','.join(self.TESTS)],
                              capture_output=True, text=True, timeout=600, env=env, cwd=str(tests.parent))
        self.assertEqual(done.returncode, 0, done.stderr[-3000:])
        answer = json.loads(done.stdout.strip().splitlines()[-1])
        self.assertEqual(answer['guard'], {name: 'off' for name in self.MODULES})
        self.assertEqual((answer['ran'], answer['problems'], answer['restarts']), (len(self.TESTS), 0, 0), answer)


if __name__ == '__main__':
    unittest.main()
