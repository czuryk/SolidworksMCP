"""Command batching must never leave application state changed after a read.

SolidWorks counts ISldWorks.CommandInProgress (measured on SW2026 SP2.1, 29.11.2026): every True
write adds one, every False write removes one, and the property reads True while the count is
above zero. The fake below behaves that way.
"""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from solidworks_mcp import server
from solidworks_mcp.automation import com_utils
from solidworks_mcp.automation.com_utils import app_scope, command_scope, read_scope, release_command_in_progress


class CountingApp:
    """CommandInProgress as SolidWorks keeps it: a count, read as count > 0."""

    def __init__(self, count=0):
        self.count = count
        self.writes = []

    @property
    def CommandInProgress(self):
        return self.count > 0

    @CommandInProgress.setter
    def CommandInProgress(self, value):
        self.writes.append(bool(value))
        self.count = self.count + 1 if value else max(0, self.count - 1)


class CommandScopeTests(unittest.TestCase):
    def scope(self, app):
        return patch('solidworks_mcp.automation.com_utils.typed', return_value=app)

    def test_restore_after_success_and_exception(self):
        app = CountingApp()
        with self.scope(app):
            with command_scope(app):
                self.assertTrue(app.CommandInProgress)
            self.assertFalse(app.CommandInProgress)
            with self.assertRaisesRegex(ValueError, 'read failed'):
                with command_scope(app):
                    raise ValueError('read failed')
        self.assertEqual(app.count, 0)
        self.assertEqual(app.writes, [True, False, True, False])

    def test_nested_scopes_write_once(self):
        # Restoring the value read on entry left +2 per nested scope (37 after two live exports).
        app = CountingApp()
        with self.scope(app):
            with command_scope(app):
                with command_scope(app):
                    with command_scope(app):
                        self.assertTrue(app.CommandInProgress)
                    self.assertTrue(app.CommandInProgress)
                self.assertTrue(app.CommandInProgress)
        self.assertEqual(app.count, 0)
        self.assertEqual(app.writes, [True, False])

    def test_a_count_of_another_client_is_left_as_it_was(self):
        app = CountingApp(count=2)
        with self.scope(app):
            with command_scope(app):
                with command_scope(app):
                    pass
        self.assertEqual(app.count, 2)

    def test_failed_restore_is_reported(self):
        class App:
            value = False

            @property
            def CommandInProgress(self):
                return self.value

            @CommandInProgress.setter
            def CommandInProgress(self, value):
                if not value:
                    raise RuntimeError('Restore unavailable')
                self.value = value
        app = App()
        with self.scope(app):
            with self.assertRaisesRegex(RuntimeError, 'Restore unavailable'):
                with command_scope(app):
                    pass

    def test_unavailable_interface_fails_before_body(self):
        with patch('solidworks_mcp.automation.com_utils.typed', return_value=None):
            with self.assertRaisesRegex(RuntimeError, 'Typed ISldWorks'):
                with command_scope(object()):
                    self.fail('Scope body must not execute')

    def test_a_leaked_count_is_released_outside_a_scope_only(self):
        app = CountingApp(count=5)
        with self.scope(app):
            with command_scope(app):
                self.assertEqual(release_command_in_progress(app), 0)
            self.assertEqual(app.count, 5)
            self.assertEqual(release_command_in_progress(app), 5)
        self.assertEqual(app.count, 0)
        stuck = CountingApp(count=10 ** 6)
        with self.scope(stuck):
            self.assertEqual(release_command_in_progress(stuck, limit=8), 8)


class OpenDocuments(CountingApp):
    """A SolidWorks with documents open; it notes every document read outside a command scope."""

    def __init__(self, paths):
        super().__init__()
        self.outside = []
        self.documents = [self.Document(self, path) for path in paths]

    class Document:
        def __init__(self, app, path):
            self.app, self.path = app, path

        def __bool__(self):
            return True

        def read(self, value):
            if not self.app.count:
                self.app.outside.append(self.path)
            return value

        GetPathName = property(lambda self: self.read(self.path))
        GetTitle = property(lambda self: self.read(self.path.rsplit('\\', 1)[-1] or 'Part9'))
        GetType = property(lambda self: self.read(1))

        @property
        def GetNext(self):
            row = self.app.documents
            at = row.index(self) + 1
            return self.read(row[at] if at < len(row) else None)

    GetDocuments = property(lambda self: tuple(self.documents))
    GetDocumentCount = property(lambda self: len(self.documents))
    GetFirstDocument = property(lambda self: self.documents[0])
    ActiveDoc = property(lambda self: self.documents[-1])

    def GetOpenDocumentByName(self, name):
        return None


class OpenDocumentsTests(unittest.TestCase):
    """30.12.2026: with 25 documents open every call of the server spent 4.5 s on their paths, read one by one outside a
    command scope before and after it: a script 5.3 s, get_model_context 4.9 s; in one scope 1.0 and 0.5 s."""
    PATHS = ['C:\\parts\\A.SLDPRT', 'C:\\parts\\B.SLDPRT', '']

    def setUp(self):
        self.app = OpenDocuments(self.PATHS)
        real = com_utils.typed
        self.enterContext(patch.object(com_utils, 'typed', side_effect=lambda obj, name: self.app if obj is self.app else real(obj, name)))

    def balanced(self, scopes=1):
        self.assertEqual(self.app.outside, [])
        self.assertEqual(self.app.writes, [True, False] * scopes)

    def test_the_state_around_a_call_is_read_in_one_scope(self):
        with patch.object(server.sw_automation, '_sw_app', self.app):
            state = server._solidworks_state()
        self.assertEqual(state['documents'], sorted(self.PATHS[:2] + ['unsaved: Part9']))
        self.balanced()

    def test_the_documents_noted_before_a_call_are_read_in_one_scope(self):
        from solidworks_mcp.automation import session_identity
        with patch.object(server.sw_automation, '_sw_app', self.app), patch.dict(session_identity._documents, clear=True):
            server._note_open_documents()
            self.assertEqual(session_identity.known_documents()['paths'], self.PATHS[:2])
        self.balanced()

    def test_a_document_is_found_and_listed_in_one_scope(self):
        automation = server.sw_automation
        with patch.object(automation, '_sw_app', self.app), patch.object(type(automation), 'is_connected', True):
            self.assertIs(automation.open_document_at('c:/parts/b.sldprt'), self.app.documents[1])
            self.balanced()
            self.assertIsNone(automation.open_document_at('c:/parts/c.sldprt'))
            self.assertEqual([row['path'] for row in automation._open_document_names()], self.PATHS[:2] + [None])
            listed = automation.list_open_documents()
        self.assertEqual([row['title'] for row in listed['data']['documents']], ['A.SLDPRT', 'B.SLDPRT', 'Part9'])
        self.balanced(4)

    def test_the_names_of_the_open_documents_are_compared_in_one_scope(self):
        from solidworks_mcp.automation import same_name
        found = same_name.taken(SimpleNamespace(app=self.app), ['C:\\other\\A.SLDPRT', 'C:\\parts\\B.SLDPRT'])
        self.assertEqual([(row['wanted'], row['open']) for row in found], [('C:\\other\\A.SLDPRT', 'C:\\parts\\A.SLDPRT')])
        self.balanced()

    def test_a_scope_of_the_application_never_connects(self):
        """read_scope asks the automation for its application, which connects; the state around a call must not."""
        class Automation:
            @property
            def app(self):
                raise AssertionError('connected')
        with app_scope(None):
            pass
        with app_scope(SimpleNamespace()):          # no typed application: the reads run as they are
            pass
        self.assertEqual(self.app.writes, [])
        with self.assertRaisesRegex(AssertionError, 'connected'):
            with read_scope(Automation()):
                pass
        with read_scope(SimpleNamespace(app=self.app)):
            self.assertTrue(self.app.CommandInProgress)
        self.assertEqual(self.app.writes, [True, False])

    def test_a_failed_reading_leaves_no_command_in_progress(self):
        with patch.object(OpenDocuments.Document, 'GetPathName', property(lambda self: 1 / 0)), \
                patch.object(server.sw_automation, '_sw_app', self.app), \
                patch('solidworks_mcp.automation.com_utils.com_get', side_effect=[self.app.documents, ZeroDivisionError()]):
            self.assertIsNone(server._solidworks_state())
        self.assertEqual(self.app.writes, [True, False])


if __name__ == '__main__':
    unittest.main()
