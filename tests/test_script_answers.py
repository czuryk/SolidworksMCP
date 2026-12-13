"""A script answer carries its output once, its real code and a size limit."""
import os
from pathlib import Path
from unittest.mock import patch

from solidworks_mcp import server
from solidworks_mcp.automation import python_diagnostics
from tests.test_python_scripts import ScriptCase


class ScriptAnswerTests(ScriptCase):
    def setUp(self):
        super().setUp()
        environment = patch.dict(os.environ, {'SOLIDWORKS_MCP_OUTPUT_DIR': str(self.root / 'output')})
        environment.start()
        self.addCleanup(environment.stop)

    def test_a_failure_is_headed_by_its_own_code(self):
        answer = self.run_python(code="print('before')\nraise RuntimeError('probe failure')")
        self.assertEqual((answer['error_code'], answer['error_name']), (-1, 'PYTHON_EXECUTION_ERROR'))
        text = server.format_result(answer)
        self.assertIn('Error Code: PYTHON_EXECUTION_ERROR', text)
        self.assertNotIn('swUnknownError', text)

    def test_the_traceback_keeps_the_script_and_drops_the_server_frame(self):
        answer = self.run_python(code="x = 1\nraise RuntimeError('probe failure')")
        traceback_text = answer['data']['traceback']
        self.assertIn('<mcp-execute-python>', traceback_text)
        self.assertNotIn('server.py', traceback_text)
        self.assertIn('RuntimeError: probe failure', traceback_text)

    def test_details_do_not_repeat_what_the_message_prints(self):
        answer = self.run_python(code="print('before the failure')\nraise RuntimeError('probe failure')")
        text = server.format_result(answer)
        self.assertEqual(text.count('before the failure'), 1)
        details = text.split('Details: ', 1)[1]
        self.assertNotIn('"traceback"', details)
        self.assertNotIn('"stdout"', details)
        self.assertEqual(answer['data']['stdout'].strip(), 'before the failure')

    def test_a_success_carries_its_output_once(self):
        answer = self.run_python(code="print('first')\nprint('second')")
        self.assertEqual(answer['data']['stdout'], 'first\nsecond\n')
        self.assertNotIn('first', answer['message'])
        self.assertIn('2 line(s) of output in data.stdout', answer['message'])

    def test_a_long_output_is_clipped_and_kept_whole_in_a_file(self):
        answer = self.run_python(code="for i in range(3000):\n    print('line %05d' % i)")
        stdout = answer['data']['stdout']
        self.assertLess(len(stdout), python_diagnostics.OUTPUT_LIMIT)
        self.assertTrue(stdout.startswith('line 00000'))
        self.assertTrue(stdout.rstrip().endswith('line 02999'))
        path = Path(answer['data']['stdout_path'])
        self.assertEqual(path.read_text(encoding='utf-8').count('\n'), 3000)
        self.assertIn(str(path), answer['message'])
