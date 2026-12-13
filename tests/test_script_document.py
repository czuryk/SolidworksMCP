"""execute_python runs on the part it names; the answer names its document."""
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from solidworks_mcp import server
from solidworks_mcp.argument_check import normalize
from tests.test_python_scripts import ScriptCase


class ScriptDocumentTests(ScriptCase):
    def test_document_path_activates_the_part_before_the_script(self):
        part = self.root / 'wheel.SLDPRT'
        part.write_bytes(b'x')
        doc = SimpleNamespace(GetType=1)
        app = SimpleNamespace(ActiveDoc=None)

        def activate(automation, path):
            app.ActiveDoc = doc
            return True
        with patch.object(server.sw_automation, 'app', app, create=True), \
                patch.object(server.sw_automation, '_get_doc_path', lambda d: str(part), create=True), \
                patch.object(server.sw_automation, '_get_doc_title', lambda d: 'wheel.SLDPRT', create=True), \
                patch('solidworks_mcp.automation.shape_observation.activate_target', side_effect=activate) as called:
            answer = self.run_python(code="result = 'ran'", document_path=str(part), post=[])
        self.assertTrue(answer['success'], answer)
        self.assertEqual(called.call_args.args[1], str(part))
        self.assertEqual(answer['data']['document'], {'path': str(part), 'title': 'wheel.SLDPRT', 'type': 1})

    def test_a_part_that_does_not_become_active_is_refused_before_the_script(self):
        part = self.root / 'wheel.SLDPRT'
        part.write_bytes(b'x')
        other = SimpleNamespace(GetType=1)
        app = SimpleNamespace(ActiveDoc=other)
        with patch.object(server.sw_automation, 'app', app, create=True), \
                patch.object(server.sw_automation, '_get_doc_path', lambda d: 'C:/body.SLDPRT', create=True), \
                patch('solidworks_mcp.automation.shape_observation.activate_target', return_value=True):
            answer = self.run_python(code="print('never')", document_path=str(part))
        error = self.error(answer)
        self.assertEqual(error['code'], 'DOCUMENT_MISMATCH')
        self.assertEqual(answer['data']['stdout'], '')

    def test_path_of_execute_python_is_its_script(self):
        schema = {'properties': {'script_path': {}, 'document_path': {}, 'code': {}}}
        fixed, renamed = normalize('execute_python', schema, {'path': 'C:/s.py'})
        self.assertEqual(fixed, {'script_path': 'C:/s.py'})


class SessionDocumentTests(ScriptCase):
    COUNTER = "counter = globals().get('counter', 0) + 1\nprint(counter)\n"

    def test_a_session_namespace_refuses_another_active_part(self):
        with patch.object(server, '_document_key', return_value='D:/body.SLDPRT'):
            self.run_python(code=self.COUNTER, namespace='session')
        with patch.object(server, '_document_key', return_value='D:/wheel.SLDPRT'):
            refused = self.run_python(code=self.COUNTER, namespace='session')
        error = self.error(refused)
        self.assertEqual(error['code'], 'DOCUMENT_CHANGED')
        self.assertIn('D:/body.SLDPRT', error['message'])

    def test_a_named_part_starts_its_own_namespace(self):
        from solidworks_mcp.automation import python_scripts
        python_scripts.prepare_namespace({}, 'session', 'D:/body.SLDPRT', 1)
        names, info, _ = python_scripts.prepare_namespace({}, 'session', 'D:/wheel.SLDPRT', 1, document_named=True)
        self.assertEqual(info['session'], 'document_changed')


class RevisionPostTests(ScriptCase):
    def test_post_revision_adds_the_revision(self):
        # The revision with the script answer when asked for.
        with patch.object(server, '_script_revision', return_value='rev-after') as read:
            answer = self.run_python(code="result = 1", post=['revision'])
        self.assertEqual(answer['data']['revision'], 'rev-after')
        self.assertIn('revision', answer['data']['timings_ms'])
        read.assert_called_once()

    def test_no_revision_unless_asked(self):
        with patch.object(server, '_script_revision', side_effect=AssertionError('not asked')):
            answer = self.run_python(code="result = 1")
        self.assertNotIn('revision', answer['data'])
