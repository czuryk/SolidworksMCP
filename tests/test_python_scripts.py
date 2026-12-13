"""execute_python with script files, ARGS, helpers and a session namespace.

COM-free: the script runs on a fake automation without SolidWorks.
"""
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from solidworks_mcp import server
from solidworks_mcp.automation import SolidWorksAutomation, python_scripts
from solidworks_mcp.automation.runtime import RuntimeState


class FakeAutomation:
    is_connected = True
    app = None

    def __init__(self):
        self._runtime = RuntimeState()

    def _get_doc_path(self, doc):
        return ''

    def _get_doc_title(self, doc):
        return ''


class ScriptCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        patcher = patch.object(server, 'sw_automation', FakeAutomation())
        patcher.start()
        self.addCleanup(patcher.stop)
        python_scripts.register([])
        python_scripts.reset()
        self.addCleanup(python_scripts.register, [])
        self.addCleanup(python_scripts.reset)

    def file(self, name, text):
        path = self.root / name
        path.write_text(text, encoding='utf-8')
        return str(path)

    def run_python(self, **arguments):
        return server._execute_python_fixed(**arguments)

    def error(self, answer):
        self.assertFalse(answer['success'], answer)
        return answer['data']['error']


class ScriptFileTests(ScriptCase):
    def test_a_script_file_runs_with_args(self):
        path = self.file('double.py', "print(ARGS['n'] * 2)\nresult = 'done'\n")
        answer = self.run_python(script_path=path, args={'n': 21})
        self.assertTrue(answer['success'], answer)
        self.assertEqual(answer['data']['stdout'].strip(), '42')
        self.assertEqual(answer['data']['result'], 'done')
        self.assertEqual(answer['data']['script']['script_path'], str(Path(path).resolve()))

    def test_the_traceback_names_the_file_and_the_line(self):
        path = self.file('broken.py', "a = 1\nb = 2\nraise RuntimeError('at line three')\n")
        error = self.error(self.run_python(script_path=path))
        location = error['details']['script_location']
        self.assertEqual((location['file'], location['line']), (str(Path(path).resolve()), 3))
        self.assertIn("raise RuntimeError('at line three')", location['source'])
        self.assertEqual(error['details']['script_state'], 'PARTIAL_EFFECTS_POSSIBLE')

    def test_inline_code_names_its_line_too(self):
        location = self.error(self.run_python(code='a = 1\nb = a / 0\n'))['details']['script_location']
        self.assertEqual((location['file'], location['line'], location['source']),
                         ('<mcp-execute-python>', 2, 'b = a / 0'))

    def test_a_syntax_error_in_a_file_names_its_line(self):
        path = self.file('syntax.py', 'x = 1\nif x\n    pass\n')
        error = self.error(self.run_python(script_path=path))
        self.assertEqual(error['code'], 'PYTHON_SYNTAX_ERROR')
        self.assertEqual(error['details']['script_location']['line'], 2)
        self.assertEqual(error['details']['script_state'], 'NOT_EXECUTED')

    def test_code_or_script_path_exactly_one(self):
        path = self.file('one.py', 'pass\n')
        for arguments in ({'code': 'pass', 'script_path': path}, {}):
            error = self.error(self.run_python(**arguments))
            self.assertEqual(error['code'], 'INVALID_ARGUMENT')
            self.assertEqual(error['details']['script_state'], 'NOT_EXECUTED')

    def test_paths_are_checked(self):
        self.file('notes.txt', 'x')
        cases = {'relative.py': 'INVALID_PATH', str(self.root / 'notes.txt'): 'INVALID_PATH',
                 str(self.root / 'missing.py'): 'SCRIPT_NOT_FOUND'}
        for path, code in cases.items():
            self.assertEqual(self.error(self.run_python(script_path=path))['code'], code, path)

    def test_roots_limit_the_files_read_by_path(self):
        path = self.file('outside.py', 'pass\n')
        other = self.root / 'allowed'
        other.mkdir()
        with patch.dict(os.environ, {'SOLIDWORKS_MCP_SCRIPT_ROOTS': str(other)}):
            self.assertEqual(self.error(self.run_python(script_path=path))['code'], 'PATH_OUTSIDE_ROOTS')
            inside = other / 'inside.py'
            inside.write_text('print(1)\n', encoding='utf-8')
            self.assertTrue(self.run_python(script_path=str(inside))['success'])

    def test_args_must_be_an_object(self):
        self.assertEqual(self.error(self.run_python(code='pass', args=[1]))['code'], 'INVALID_ARGUMENT')


class NamespaceTests(ScriptCase):
    COUNTER = "counter = globals().get('counter', 0) + 1\nprint(counter)\n"

    def test_fresh_forgets_and_session_keeps(self):
        self.assertEqual(self.run_python(code=self.COUNTER)['data']['stdout'].strip(), '1')
        self.assertEqual(self.run_python(code=self.COUNTER)['data']['stdout'].strip(), '1')
        first = self.run_python(code=self.COUNTER, namespace='session')
        second = self.run_python(code=self.COUNTER, namespace='session')
        self.assertEqual((first['data']['stdout'].strip(), second['data']['stdout'].strip()), ('1', '2'))
        self.assertEqual(first['data']['script']['session'], 'new')
        self.assertEqual(second['data']['script']['session_calls'], 2)

    def test_another_document_or_a_reset_starts_over(self):
        self.run_python(code=self.COUNTER, namespace='session')
        with patch.object(server, '_document_key', return_value='D:/other.SLDPRT'):
            moved = self.run_python(code=self.COUNTER, namespace='session')
        self.assertEqual((moved['data']['stdout'].strip(), moved['data']['script']['session']), ('1', 'document_changed'))
        dropped = SolidWorksAutomation().reset_namespace()
        self.assertTrue(dropped['data']['reset'])
        self.assertGreaterEqual(dropped['data']['names_dropped'], 1)
        self.assertEqual(self.run_python(code=self.COUNTER, namespace='session')['data']['stdout'].strip(), '1')

    def test_the_server_names_are_fresh_in_a_session(self):
        self.run_python(code="ARGS['kept'] = 1\nresult = 'first'", namespace='session', args={'a': 1})
        answer = self.run_python(code='print(sorted(ARGS), result)', namespace='session', args={'b': 2})
        self.assertEqual(answer['data']['stdout'].strip(), "['b'] None")

    def test_an_unknown_namespace_is_refused(self):
        self.assertEqual(self.error(self.run_python(code='pass', namespace='global'))['code'], 'INVALID_ARGUMENT')


class HelperTests(ScriptCase):
    def register(self, *paths, replace=True):
        answer = SolidWorksAutomation().register_helpers(list(paths), replace)
        self.assertTrue(answer['success'], answer)
        return answer['data']

    def test_helpers_run_first_and_are_compiled_again_when_changed(self):
        path = self.file('swlib.py', 'def twice(x):\n    return 2 * x\nVERSION = 1\n')
        data = self.register(path)
        self.assertEqual(data['helpers'][0]['names'], ['VERSION', 'twice'])
        self.assertEqual(self.run_python(code='print(twice(4), VERSION)')['data']['stdout'].strip(), '8 1')
        Path(path).write_text('def twice(x):\n    return 2 * x\nVERSION = 2\n', encoding='utf-8')
        stamp = time.time() + 5
        os.utime(path, (stamp, stamp))
        self.assertEqual(self.run_python(code='print(twice(4), VERSION)')['data']['stdout'].strip(), '8 2')

    def test_a_session_runs_each_helper_version_once(self):
        path = self.file('count.py', "RUNS = globals().get('RUNS', 0) + 1\n")
        self.register(path)
        self.run_python(code='pass', namespace='session')
        answer = self.run_python(code='print(RUNS)', namespace='session')
        self.assertEqual(answer['data']['stdout'].strip(), '1')
        self.assertEqual(answer['data']['script']['helpers'], [])
        stamp = time.time() + 5
        os.utime(path, (stamp, stamp))
        self.assertEqual(self.run_python(code='print(RUNS)', namespace='session')['data']['stdout'].strip(), '2')

    def test_a_helper_failure_points_into_the_helper(self):
        path = self.file('bad_helper.py', 'x = 1\nraise ValueError("helper line two")\n')
        self.register(path)
        error = self.error(self.run_python(code='print(1)'))
        self.assertEqual(error['stage'], 'helpers')
        self.assertEqual(error['details']['script_location']['file'], str(Path(path).resolve()))
        self.assertEqual(error['details']['script_location']['line'], 2)

    def test_every_file_is_checked_before_the_list_changes(self):
        good = self.file('good.py', 'A = 1\n')
        self.register(good)
        answer = SolidWorksAutomation().register_helpers([good, str(self.root / 'missing.py')])
        self.assertEqual(answer['error_name'], 'SCRIPT_NOT_FOUND')
        self.assertEqual([item['path'] for item in python_scripts.helpers()], [str(Path(good).resolve())])

    def test_replace_false_adds_and_an_empty_list_clears(self):
        first, second = self.file('a.py', 'A = 1\n'), self.file('b.py', 'B = 2\n')
        self.register(first)
        self.assertEqual(self.register(second, replace=False)['count'], 2)
        self.assertEqual(self.run_python(code='print(A + B)')['data']['stdout'].strip(), '3')
        self.assertEqual(self.register()['count'], 0)

    def test_clear_empties_the_list_and_paths_are_required_otherwise(self):
        # Kiro drops paths=[] from nested expert arguments, so clear=true is the way to empty the list.
        automation = SolidWorksAutomation()
        self.register(self.file('a.py', 'A = 1\n'))
        missing = automation.register_helpers()
        self.assertEqual(missing['error_name'], 'INVALID_ARGUMENT')
        self.assertEqual(len(python_scripts.helpers()), 1, 'a call without paths changes nothing')
        self.assertEqual(automation.register_helpers(paths=[self.file('b.py', 'B = 1\n')], clear=True)['error_name'],
                         'INVALID_ARGUMENT')
        cleared = automation.register_helpers(clear=True)
        self.assertTrue(cleared['success'], cleared)
        self.assertEqual((cleared['data']['count'], python_scripts.helpers()), (0, []))

    def test_a_deleted_helper_is_named(self):
        path = self.file('gone.py', 'A = 1\n')
        self.register(path)
        os.remove(path)
        self.assertEqual(self.error(self.run_python(code='pass'))['code'], 'HELPER_NOT_FOUND')


class OutputTests(ScriptCase):
    def test_printed_lines_reach_the_progress(self):
        events = []
        server.sw_automation._runtime.progress_sink = events.append
        answer = self.run_python(code="print('hello')\nprogress(1, 2, 'Half')\n")
        self.assertTrue(answer['success'], answer)
        self.assertTrue(any(event.get('stdout_tail') == ['hello'] for event in events), events)


# The depth of the command scope as the script sees it (the scope is a double: the fake automation has no SolidWorks).
# The script gets the dictionary itself in its namespace: an import would find another copy of this module when the
# tests run by discovery (test_python_scripts against tests.test_python_scripts).
SCOPE = {'depth': 0, 'entered': 0}
KEEPER = """
class Kept:
    def __init__(self, scope):
        self.scope = scope              # not a global: the namespace is cleared around it
    def __del__(self):
        self.scope['released_at_depth'] = self.scope['depth']
kept = Kept(SCOPE)
print(SCOPE['depth'])
"""


class CommandScopeTests(ScriptCase):
    """6.44.0rc6: a script runs inside ISldWorks.CommandInProgress (command_scope) unless command_in_progress=false;
    the COM objects of a fresh namespace are released inside the scope."""

    def setUp(self):
        super().setUp()
        SCOPE.clear()
        SCOPE.update(depth=0, entered=0)
        from contextlib import contextmanager

        @contextmanager
        def scope(automation):
            SCOPE['depth'] += 1
            SCOPE['entered'] += 1
            try:
                yield
            finally:
                SCOPE['depth'] -= 1
        patcher = patch('solidworks_mcp.automation.com_utils.read_scope', side_effect=scope)
        patcher.start()
        self.addCleanup(patcher.stop)
        build = server._build_exec_context

        def context(app, doc):
            names = build(app, doc)
            names['SCOPE'] = SCOPE
            return names
        patcher = patch.object(server, '_build_exec_context', side_effect=context)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_script_runs_inside_the_scope_by_default(self):
        answer = self.run_python(code=KEEPER)
        self.assertTrue(answer['success'], answer)
        self.assertEqual(answer['data']['stdout'].strip(), '1')
        # What the fresh namespace kept was released before the scope ended.
        self.assertEqual(SCOPE['released_at_depth'], 1)
        self.assertEqual(SCOPE['depth'], 0)

    def test_command_in_progress_false_runs_it_outside(self):
        answer = self.run_python(code=KEEPER, command_in_progress=False)
        self.assertEqual(answer['data']['stdout'].strip(), '0')
        self.assertEqual((SCOPE['entered'], SCOPE['released_at_depth']), (0, 0))

    def test_a_failed_script_leaves_the_scope_and_releases_its_objects_inside(self):
        error = self.error(self.run_python(code=KEEPER + "raise RuntimeError('a failed step')\n"))
        self.assertEqual(error['details']['script_location']['source'], "raise RuntimeError('a failed step')")
        self.assertEqual((SCOPE['depth'], SCOPE['released_at_depth']), (0, 1))

    def test_a_session_namespace_keeps_its_objects(self):
        self.run_python(code=KEEPER, namespace='session')
        self.assertNotIn('released_at_depth', SCOPE)
        answer = self.run_python(code='print(type(kept).__name__)', namespace='session')
        self.assertEqual(answer['data']['stdout'].strip(), 'Kept')

    def test_the_result_is_read_inside_the_scope(self):
        answer = self.run_python(code="result = SCOPE['depth']\n")
        self.assertEqual(answer['data']['result'], '1')
        self.assertIn('=== Result ===\n1', answer['message'])

    def test_only_a_boolean_is_taken(self):
        error = self.error(self.run_python(code='print(1)', command_in_progress='yes'))
        self.assertEqual(error['code'], 'INVALID_ARGUMENT')
        self.assertEqual(error['details']['script_state'], 'NOT_EXECUTED')
        self.assertEqual(SCOPE['entered'], 0)

    def test_the_schema_declares_it(self):
        prop = server._full_tool('execute_python').inputSchema['properties']['command_in_progress']
        self.assertEqual((prop['type'], prop['default']), ('boolean', True))


if __name__ == '__main__':
    unittest.main()
