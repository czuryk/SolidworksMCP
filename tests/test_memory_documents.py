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
    """SolidWorks holding gb of private memory on a machine with ram_gb of physical memory (None: not readable)."""

    def __init__(self, gb, ram_gb=64.):
        self.gb = gb
        self.ram_gb = ram_gb

    def __enter__(self):
        self.patches = [patch.object(identity, 'solidworks_processes', lambda: [{'pid': 999998}]),
                        patch.object(identity, 'process_private_bytes', lambda pid: self.gb * 2**30),
                        patch.object(identity, 'physical_memory',
                                     lambda: None if self.ram_gb is None else self.ram_gb * 2**30),
                        patch.object(identity, 'commit_memory', lambda: (40 * 2**30, 80 * 2**30)),
                        patch.dict(identity._baseline, {}, clear=True), patch.dict(identity._mark, {}, clear=True),
                        patch.dict(identity._documents, {}, clear=True),
                        # 6.46.0rc52: what the build after an automatic restart left (the restart-loop check).
                        patch.dict(shape_service._after_restart, {}, clear=True),
                        # The guard's decisions with a recorded restart stay out of solidworks_mcp.log: a test that
                        # imports the server logs into the real file, and on 13.12.2026 these tests wrote dozens of
                        # "Memory guard: restarted SolidWorks" lines there. assertLogs still sees them.
                        patch.object(shape_service.logger, 'propagate', False)]
        for item in self.patches:
            item.start()
        return self

    def __exit__(self, *exc):
        for item in reversed(self.patches):
            item.stop()
        return False


def app(count):
    return SimpleNamespace(GetDocumentCount=lambda: count)


def environment(value=None):
    """The environment without SOLIDWORKS_MCP_AUTO_RESTART_ABOVE_GB, or with it set to value; restored afterwards."""
    env = {key: item for key, item in os.environ.items() if key != identity.AUTO_RESTART_VARIABLE}
    if value is not None:
        env[identity.AUTO_RESTART_VARIABLE] = value
    return patch.dict(os.environ, env, clear=True)


def recorded(count=1):
    """An automation whose restart of SolidWorks is recorded, never done, and the list of its restarts."""
    restarted = []
    return SimpleNamespace(_sw_app=app(count),
                           restart_solidworks=lambda **kw: restarted.append(kw) or {'success': True}), restarted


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


class AdaptiveLimitTests(unittest.TestCase):
    """6.46.0rc52: the limit of the automatic restart is half the physical memory, 4-24 GB, unless
    SOLIDWORKS_MCP_AUTO_RESTART_ABOVE_GB says otherwise."""

    def limit(self, value=None, ram_gb=64.):
        physical = (lambda: None) if ram_gb is None else (lambda: ram_gb * 2**30)
        with environment(value), patch.object(identity, 'physical_memory', physical):
            return identity.auto_restart_limit()

    def test_half_the_physical_memory_between_4_and_24_gb(self):
        for ram, expected in ((7.8, 4.), (15.8, 7.9), (31.8, 15.9), (63.7, 24.), (127.7, 24.)):
            with self.subTest(ram_gb=ram):
                self.assertEqual(self.limit(ram_gb=ram), (expected, 'physical_memory'))

    def test_auto_is_the_adaptive_limit(self):
        self.assertEqual(self.limit('auto', 15.8), (7.9, 'physical_memory'))
        self.assertEqual(self.limit(' AUTO ', 63.7), (24., 'physical_memory'))

    def test_a_number_is_taken_as_it_is_even_outside_4_to_24(self):
        for value, expected in (('10', 10.), ('30', 30.), ('2.5', 2.5), (' 12.5 ', 12.5)):
            with self.subTest(value=value):
                self.assertEqual(self.limit(value, 63.7), (expected, 'environment'))

    def test_off_values_turn_the_automatic_restart_off(self):
        for value in ('0', 'off', 'OFF', 'none', 'false', '', '0.0'):
            with self.subTest(value=value):
                self.assertEqual(self.limit(value), (None, 'off'))

    def test_an_invalid_value_keeps_the_adaptive_limit_and_says_so(self):
        # Up to 6.46.0rc51 float('10GB') failed inside the guard: SOLIDWORKS_AUTO_RESTART_FAILED on every build.
        for value in ('10GB', '10,5', '-5', 'nan', 'inf'):
            with self.subTest(value=value):
                self.assertEqual(self.limit(value, 15.8), (7.9, 'invalid_environment'))

    def test_unreadable_physical_memory_falls_back_to_10_gb(self):
        self.assertEqual(self.limit(ram_gb=None), (10., 'fallback'))
        self.assertEqual(self.limit('auto', None), (10., 'fallback'))
        self.assertEqual(self.limit('10GB', None), (10., 'invalid_environment'))
        self.assertEqual(self.limit('12', None), (12., 'environment'))
        with environment(), patch.object(identity, 'physical_memory', side_effect=OSError('no memory status')):
            self.assertEqual(identity.auto_restart_limit(), (10., 'fallback'))


class LimitStateTests(unittest.TestCase):
    """The limit in force and its source travel with the memory state (get_executor_status, get_model_context and the
    memory of create and edit answers)."""

    def test_the_memory_state_names_the_limit_and_its_source(self):
        for value, ram, expected in ((None, 64., (24., 'physical_memory')), (None, 15.8, (7.9, 'physical_memory')),
                                     ('12', 64., (12., 'environment')), ('off', 64., (None, 'off')),
                                     ('10GB', 64., (24., 'invalid_environment')), (None, None, (10., 'fallback'))):
            with self.subTest(value=value, ram_gb=ram), Memory(3., ram), environment(value):
                state = identity.solidworks_memory(app(1))
                self.assertEqual((state['auto_restart_above_gb'], state['auto_restart_source']), expected)

    def test_the_action_of_the_warning_names_the_limit_in_force(self):
        with Memory(25.), environment():
            state = identity.solidworks_memory(app(1))
        self.assertIn('absolute', state['reasons'])
        self.assertIn('above 24 GB a create or edit restarts it first', state['action'])
        self.assertIn('SOLIDWORKS_MCP_AUTO_RESTART_ABOVE_GB', state['action'])
        with Memory(25.), environment('off'):
            state = identity.solidworks_memory(app(1))
        self.assertIn('the automatic restart before a build is off', state['action'])

    def test_get_executor_status_shows_the_limit(self):
        import asyncio
        from solidworks_mcp import server
        with Memory(3.), environment():
            status = asyncio.run(server.call_tool('get_executor_status', {})).structuredContent
        memory = status['data']['memory']
        self.assertEqual((memory['auto_restart_above_gb'], memory['auto_restart_source']), (24., 'physical_memory'))


class AdaptiveGuardTests(unittest.TestCase):
    """The guard of a shape build with no variable set (6.46.0rc52): on 64 GB the limit is 24 GB, no longer 10."""

    def prepare(self, gb, ram_gb=64., count=1, value=None):
        automation, restarted = recorded(count)
        with Memory(gb, ram_gb), environment(value):
            note = shape_service.prepare_build_memory(automation)
        return note, restarted

    def test_11_gb_on_64_gb_is_no_restart(self):
        # 13.12.2026: the unit suite restarted SolidWorks at 11.7 GB under the fixed 10 GB.
        note, restarted = self.prepare(11.)
        self.assertIsNone(note)
        self.assertEqual(restarted, [])

    def test_25_gb_on_64_gb_restarts_and_names_the_limit_and_its_source(self):
        note, restarted = self.prepare(25.)
        self.assertEqual(restarted, [{'discard_unsaved': False}])
        self.assertEqual(note, {'code': 'SOLIDWORKS_AUTO_RESTARTED', 'before_gb': 25., 'limit_gb': 24.,
                                'limit_source': 'physical_memory', 'restarted': True})

    def test_9_gb_on_16_gb_restarts(self):
        note, restarted = self.prepare(9., ram_gb=15.8)
        self.assertEqual(len(restarted), 1)
        self.assertEqual((note['code'], note['limit_gb'], note['limit_source']),
                         ('SOLIDWORKS_AUTO_RESTARTED', 7.9, 'physical_memory'))

    def test_a_skipped_restart_names_the_source_too(self):
        note, restarted = self.prepare(25., count=5)
        self.assertEqual(restarted, [])
        self.assertEqual((note['code'], note['open_documents'], note['limit_gb'], note['limit_source']),
                         ('SOLIDWORKS_AUTO_RESTART_SKIPPED', 5, 24., 'physical_memory'))

    def test_an_explicit_value_wins(self):
        self.assertEqual(self.prepare(25., value='30'), (None, []))
        note, restarted = self.prepare(11., value='10')
        self.assertEqual((note['limit_gb'], note['limit_source'], len(restarted)), (10., 'environment', 1))

    def test_off_reads_no_memory(self):
        automation, restarted = recorded()
        with Memory(25.), environment('off'), patch.object(identity, 'solidworks_memory',
                                                           side_effect=AssertionError('memory read with the guard off')):
            self.assertIsNone(shape_service.prepare_build_memory(automation))
        self.assertEqual(restarted, [])

    def test_an_invalid_value_keeps_the_guard_on(self):
        note, restarted = self.prepare(25., value='10GB')
        self.assertEqual((note['code'], note['limit_gb'], note['limit_source'], len(restarted)),
                         ('SOLIDWORKS_AUTO_RESTARTED', 24., 'invalid_environment', 1))

    def test_unreadable_physical_memory_keeps_10_gb(self):
        note, restarted = self.prepare(11., ram_gb=None)
        self.assertEqual((note['limit_gb'], note['limit_source'], len(restarted)), (10., 'fallback', 1))


class RestartLoopTests(unittest.TestCase):
    """6.46.0rc52: a document that needs more than the limit would restart SolidWorks before every build. The memory at
    the end of the build after an automatic restart is kept; less than 1 GB of growth since then is no restart."""

    def test_no_second_restart_when_the_build_after_it_needed_about_as_much(self):
        automation, restarted = recorded()
        with Memory(9., 15.8) as memory, environment():
            first = shape_service.prepare_build_memory(automation)
            memory.gb = 8.5                                  # the build after the restart: the large part open again
            shape_service.memory_warning([], None)
            memory.gb = 9.2
            second = shape_service.prepare_build_memory(automation)
        self.assertEqual((first['code'], len(restarted)), ('SOLIDWORKS_AUTO_RESTARTED', 1))
        self.assertEqual((second['code'], second['before_gb'], second['after_restart_gb'], second['limit_gb'],
                          second['limit_source']), ('SOLIDWORKS_AUTO_RESTART_SKIPPED', 9.2, 8.5, 7.9, 'physical_memory'))
        self.assertIn('would not help', second['message'])
        self.assertIn('SOLIDWORKS_MCP_AUTO_RESTART_ABOVE_GB', second['message'])

    def test_a_gigabyte_of_growth_since_then_restarts_again(self):
        automation, restarted = recorded()
        with Memory(9., 15.8) as memory, environment():
            shape_service.prepare_build_memory(automation)
            memory.gb = 8.5
            shape_service.memory_warning([], None)
            memory.gb = 9.6
            second = shape_service.prepare_build_memory(automation)
        self.assertEqual((second['code'], len(restarted)), ('SOLIDWORKS_AUTO_RESTARTED', 2))

    def test_only_the_build_after_the_restart_is_kept(self):
        automation, restarted = recorded()
        with Memory(9., 15.8) as memory, environment():
            shape_service.prepare_build_memory(automation)
            memory.gb = 2.
            shape_service.memory_warning([], None)           # the build after the restart: 2 GB kept
            memory.gb = 8.5
            shape_service.memory_warning([], None)           # a later build does not move it
            memory.gb = 8.6
            second = shape_service.prepare_build_memory(automation)
        self.assertEqual((second['code'], len(restarted)), ('SOLIDWORKS_AUTO_RESTARTED', 2))

    def test_a_refused_restart_keeps_nothing(self):
        refused = []
        automation = SimpleNamespace(_sw_app=app(1), restart_solidworks=lambda **kw: refused.append(kw) or {
            'success': False, 'message': 'Unsaved documents are open'})
        with Memory(9., 15.8), environment():
            note = shape_service.prepare_build_memory(automation)
            shape_service.memory_warning([], None)
            self.assertEqual(shape_service._after_restart, {})
        self.assertEqual((note['restarted'], note['message']), (False, 'Unsaved documents are open'))


class GuardLogTests(unittest.TestCase):
    def test_every_decision_is_one_line_of_the_server_log(self):
        automation, restarted = recorded()
        with self.assertLogs('solidworks_mcp.automation.shape_service', 'DEBUG') as logs:
            for gb, value in ((11., None), (25., None), (25., 'off')):
                with Memory(gb), environment(value):
                    shape_service.prepare_build_memory(automation)
            automation._sw_app = app(3)
            with Memory(25.), environment():
                shape_service.prepare_build_memory(automation)
        self.assertEqual(len(logs.records), 4, logs.output)
        below, restart, off, documents = logs.output
        self.assertIn('below the limit, no restart (SolidWorks 11 GB, limit 24 GB from physical_memory, open '
                      'documents 1)', below)
        self.assertIn('restarted SolidWorks (SolidWorks 25 GB, limit 24 GB from physical_memory', restart)
        self.assertIn("off (SOLIDWORKS_MCP_AUTO_RESTART_ABOVE_GB='off')", off)
        self.assertIn('not restarted, 3 documents open', documents)
        # A guard turned off decides nothing: its line stays below the INFO level of the server log.
        self.assertEqual([record.levelname for record in logs.records], ['INFO', 'INFO', 'DEBUG', 'INFO'])
        self.assertEqual(len(restarted), 1)

    def test_the_decisions_of_these_tests_stay_out_of_the_server_log(self):
        import logging
        seen = []
        root = logging.getLogger()
        handler = logging.Handler(logging.DEBUG)
        handler.emit = seen.append          # stands for the file handler of solidworks_mcp.log
        level = shape_service.logger.level
        root.addHandler(handler)
        shape_service.logger.setLevel(logging.DEBUG)
        try:
            automation, restarted = recorded()
            with Memory(25.), environment():
                shape_service.prepare_build_memory(automation)
        finally:
            shape_service.logger.setLevel(level)
            root.removeHandler(handler)
        self.assertEqual(len(restarted), 1)
        self.assertEqual([record.getMessage() for record in seen if 'Memory guard' in record.getMessage()], [])


class AssemblyGuardNoteTests(unittest.TestCase):
    def test_the_part_report_keeps_the_numbers_of_the_guard(self):
        # 12.12.2026 (6.46.0rc13): the part kept only SOLIDWORKS_AUTO_RESTARTED; what SolidWorks held was never known.
        from solidworks_mcp.automation.assembly_parts import build_part, no_restart
        automation, restarted = recorded()
        automation.execute_model_code = lambda **kw: {
            'success': True, 'data': {'warnings': [shape_service.prepare_build_memory(automation),
                                                   {'code': 'SOLIDWORKS_MEMORY_HIGH', 'reasons': ['absolute']}]}}
        with Memory(25.), environment(), no_restart(automation, 'A create of the assembly set.SLDASM builds its parts'):
            report = build_part(automation, {'component': 'axle', 'path': r'C:\Temp\axle.SLDPRT', 'text': ''})
        self.assertEqual(restarted, [])
        self.assertEqual(report['warnings'], ['SOLIDWORKS_AUTO_RESTART_SKIPPED', 'SOLIDWORKS_MEMORY_HIGH'])
        guard = report['memory_guard']
        self.assertEqual((guard['code'], guard['before_gb'], guard['limit_gb'], guard['limit_source']),
                         ('SOLIDWORKS_AUTO_RESTART_SKIPPED', 25., 24., 'physical_memory'))
        self.assertIn('A create of the assembly set.SLDASM builds its parts', guard['message'])

    def test_a_part_without_a_guard_note_has_none(self):
        from solidworks_mcp.automation.assembly_parts import build_part
        automation = SimpleNamespace(execute_model_code=lambda **kw: {'success': True, 'data': {'warnings': []}})
        report = build_part(automation, {'component': 'wheel', 'path': r'C:\Temp\wheel.SLDPRT', 'text': ''})
        self.assertNotIn('memory_guard', report)
        self.assertNotIn('warnings', report)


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
# 6.46.0rc52: the default limit follows the physical memory (24 GB on 64 GB, above the 11.7 GB read here); 16 GB of RAM
# keeps it at 8 GB, so a guard left on in these tests would still restart and be counted.
with patch.object(session_identity, 'solidworks_memory',
                  lambda app=None: {'solidworks_private_gb': 11.7, 'open_documents': 0}), \
        patch.object(session_identity, 'physical_memory', lambda: 16 * 2**30), \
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
