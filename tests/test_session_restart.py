"""Recovery after the MCP owner process is lost."""
import asyncio
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from solidworks_mcp import server
from solidworks_mcp.automation import SolidWorksAutomation
from solidworks_mcp.automation.runtime import atomic_json_write
from solidworks_mcp.automation.sta_executor import StaExecutor
import os

# R5: tests never read the session lease a running server keeps in %LOCALAPPDATA% (a live lease skipped the
# automatic restart and refused restart_solidworks in these tests).
os.environ.setdefault('SOLIDWORKS_MCP_OWNER_FILE',
                      os.path.join(tempfile.mkdtemp(prefix='sw-mcp-tests-'), 'session-owner.json'))

MODULE = 'solidworks_mcp.automation.session_restart.'


def ok(**data):
    return {'success': True, 'message': 'test', 'error_code': 0, 'error_name': 'swSuccess', 'data': data}


class SaveableDoc(SimpleNamespace):
    """IModelDoc2 double: the dynamic Save3(options, errors, warnings); a document that saves clears its flag."""

    def Save3(self, options, errors, warnings):
        self.calls.append(options)
        if self.saves:
            self.GetSaveFlag = False
        return self.saves


class RestartTests(unittest.TestCase):
    """restart_solidworks protects unsaved work and proves the process changed."""

    def setUp(self):
        self.old = [{'pid': 100, 'created_at': 10.0}]
        self.new = [{'pid': 200, 'created_at': 99.0}]
        self.alive = True
        self.sw = SolidWorksAutomation()
        self.saved = SimpleNamespace(title='Saved.SLDPRT', path='C:\\work\\Saved.SLDPRT', GetSaveFlag=False)
        self.dirty = SimpleNamespace(title='Foreign.SLDPRT', path='C:\\other\\Foreign.SLDPRT', GetSaveFlag=True)
        self.untitled = SimpleNamespace(title='Part7', path='', GetSaveFlag=False)
        self.documents = [self.saved]
        self.app = SimpleNamespace(RevisionNumber='34.2.1', StartupProcessCompleted=True,
                                   CloseAllDocuments=Mock(), ExitApp=Mock(side_effect=self.exit_app))
        self.app.GetDocuments = lambda: list(self.documents)
        self.started = []
        patches = [
            patch(MODULE + 'solidworks_processes', side_effect=lambda: self.old if self.alive else self.new),
            patch(MODULE + 'process_created_at',
                  side_effect=lambda pid: 10.0 if (pid == 100 and self.alive) else None),
            patch(MODULE + 'process_image_path', return_value='C:\\SW\\SLDWORKS.exe'),
            patch(MODULE + 'os.path.exists', return_value=True),
            patch(MODULE + 'os.startfile', side_effect=self.started.append, create=True),
            patch.object(self.sw, '_try_connect_com', side_effect=self.attach),
            patch.object(self.sw, '_get_doc_path', side_effect=lambda doc: doc.path),
            patch.object(self.sw, '_get_doc_title', side_effect=lambda doc: doc.title),
            patch.object(self.sw, 'connect', return_value=ok()),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)

    def attach(self):
        self.sw._sw_app = self.app
        return True

    def exit_app(self):
        self.alive = False

    def test_saved_documents_restart_and_report_both_pids(self):
        result = self.sw.restart_solidworks(exit_timeout_sec=1, startup_timeout_sec=1)
        self.assertTrue(result['success'], result)
        data = result['data']
        self.assertEqual((data['previous_pids'], data['new_pids']), ([100], [200]))
        self.assertTrue(data['restarted'])
        self.assertEqual(data['closed_documents'][0]['path'], 'C:\\work\\Saved.SLDPRT')
        self.assertEqual(data['discarded_unsaved'], [])
        # COM activation starts the one instance; the executable is never launched beside it.
        self.assertEqual(self.started, [])
        self.app.ExitApp.assert_called_once()

    def test_unsaved_or_untitled_documents_refuse_without_the_flag(self):
        for foreign in (self.dirty, self.untitled):
            self.documents = [self.saved, foreign]
            result = self.sw.restart_solidworks(exit_timeout_sec=1, startup_timeout_sec=1)
            error = result['data']['error']
            self.assertEqual(error['code'], 'UNSAVED_DOCUMENTS')
            self.assertEqual([d['title'] for d in error['details']['unsaved_documents']], [foreign.title])
            self.assertFalse(error['details']['restarted'])
        self.app.ExitApp.assert_not_called()
        self.app.CloseAllDocuments.assert_not_called()
        self.assertEqual(self.started, [])
        self.assertTrue(self.alive)

    def test_explicit_discard_closes_everything_and_names_what_was_lost(self):
        self.documents = [self.saved, self.dirty]
        result = self.sw.restart_solidworks(discard_unsaved=True, exit_timeout_sec=1, startup_timeout_sec=1)
        self.assertTrue(result['success'], result)
        self.assertEqual([d['title'] for d in result['data']['discarded_unsaved']], ['Foreign.SLDPRT'])
        self.app.CloseAllDocuments.assert_called_once_with(True)

    def test_unresponsive_solidworks_is_not_killed_without_the_flag(self):
        with patch.object(self.sw, '_try_connect_com', return_value=False):
            result = self.sw.restart_solidworks(exit_timeout_sec=1, startup_timeout_sec=1)
        self.assertEqual(result['data']['error']['code'], 'SOLIDWORKS_UNRESPONSIVE')
        self.assertEqual(self.started, [])

    def test_process_that_does_not_exit_is_reported(self):
        self.app.ExitApp = Mock()
        result = self.sw.restart_solidworks(exit_timeout_sec=.2, startup_timeout_sec=1)
        self.assertEqual(result['data']['error']['code'], 'SOLIDWORKS_EXIT_TIMEOUT')
        self.assertEqual(self.started, [])

    def reopen(self, **kwargs):
        """restart_solidworks with reopen, the files present; (result, opened paths, activated paths)."""
        opened, activated = [], []
        by_path = {doc.path: doc for doc in (self.saved, self.dirty, self.second)}

        def open_document(path, options=0):
            opened.append((path, options))
            self.app.ActiveDoc = by_path[path]
            return ok()
        with patch(MODULE + 'os.path.isfile', side_effect=lambda path: path in by_path), \
                patch.object(self.sw, 'open_document', side_effect=open_document), \
                patch('solidworks_mcp.automation.shape_parametric.read_record', return_value=None), \
                patch('solidworks_mcp.automation.shape_observation.document_revision',
                      side_effect=lambda doc, record=None: 'rev-' + doc.title), \
                patch('solidworks_mcp.automation.shape_observation.activate_target',
                      side_effect=lambda automation, path: activated.append(path)):
            result = self.sw.restart_solidworks(exit_timeout_sec=1, startup_timeout_sec=1, **kwargs)
        return result, opened, activated

    def test_documents_open_again_in_order_and_the_active_one_is_active(self):
        # B4: two saved parts, the first active; the restart opens both again, silently, and activates the first.
        self.second = SimpleNamespace(title='Wheel.SLDPRT', path='C:\\work\\Wheel.SLDPRT', GetSaveFlag=False)
        self.documents = [self.saved, self.second]
        self.app.ActiveDoc = self.saved
        result, opened, activated = self.reopen(reopen=True)
        self.assertTrue(result['success'], result)
        self.assertEqual(opened, [(self.saved.path, 1), (self.second.path, 1)])
        self.assertEqual(activated, [self.saved.path])
        data = result['data']
        self.assertEqual(data['reopened'], [{'title': 'Saved.SLDPRT', 'path': self.saved.path,
                                             'revision': 'rev-Saved.SLDPRT'},
                                            {'title': 'Wheel.SLDPRT', 'path': self.second.path,
                                             'revision': 'rev-Wheel.SLDPRT'}])
        self.assertEqual(data['active_document'], self.saved.path)
        self.assertIn('2 of 2 documents open again', result['message'])

    def test_a_discarded_untitled_document_cannot_come_back(self):
        self.second = SimpleNamespace(title='Wheel.SLDPRT', path='C:\\work\\Wheel.SLDPRT', GetSaveFlag=False)
        self.documents = [self.saved, self.untitled, self.dirty]
        self.app.ActiveDoc = self.untitled
        result, opened, activated = self.reopen(reopen=True, discard_unsaved=True)
        self.assertTrue(result['success'], result)
        # The discarded part with a file comes back as last saved; the untitled one cannot.
        self.assertEqual([path for path, _ in opened], [self.saved.path, self.dirty.path])
        self.assertEqual(result['data']['not_reopened'], [{'title': 'Part7', 'reason': 'never saved'}])
        self.assertIsNone(result['data']['active_document'])
        self.assertEqual(activated, [])

    def writable(self, title, path, saves=True):
        """An unsaved document with a file; Save3 clears its save flag when saves is true."""
        doc = SaveableDoc(title=title, path=path, GetSaveFlag=True, saves=saves, calls=[])
        return doc

    def test_save_unsaved_saves_the_documents_with_a_file_then_restarts(self):
        # B4 save_unsaved: the unsaved part is written to its own file first, so nothing is lost.
        dirty = self.writable('Foreign.SLDPRT', 'C:\\other\\Foreign.SLDPRT')
        self.documents = [self.saved, dirty]
        result = self.sw.restart_solidworks(save_unsaved=True, exit_timeout_sec=1, startup_timeout_sec=1)
        self.assertTrue(result['success'], result)
        data = result['data']
        self.assertEqual(data['saved_before_restart'], [{'title': 'Foreign.SLDPRT', 'path': dirty.path,
                                                         'method': 'Save3(dynamic)'}])
        self.assertEqual(len(dirty.calls), 1)
        self.assertEqual(data['discarded_unsaved'], [])
        self.assertFalse(any(d['unsaved'] for d in data['closed_documents']))
        self.app.ExitApp.assert_called_once()

    def test_a_document_that_does_not_save_stops_the_restart(self):
        stuck = self.writable('ReadOnly.SLDPRT', 'C:\\other\\ReadOnly.SLDPRT', saves=False)
        self.documents = [self.saved, stuck]
        for discard in (False, True):
            result = self.sw.restart_solidworks(save_unsaved=True, discard_unsaved=discard,
                                                exit_timeout_sec=1, startup_timeout_sec=1)
            error = result['data']['error']
            self.assertEqual(error['code'], 'SAVE_BEFORE_RESTART_FAILED')
            self.assertEqual([d['title'] for d in error['details']['save_failed']], ['ReadOnly.SLDPRT'])
            self.assertFalse(error['details']['restarted'])
        self.app.ExitApp.assert_not_called()
        self.app.CloseAllDocuments.assert_not_called()
        self.assertTrue(self.alive)

    def test_a_document_never_saved_still_needs_discard(self):
        dirty = self.writable('Foreign.SLDPRT', 'C:\\other\\Foreign.SLDPRT')
        self.documents = [self.saved, dirty, self.untitled]
        result = self.sw.restart_solidworks(save_unsaved=True, exit_timeout_sec=1, startup_timeout_sec=1)
        error = result['data']['error']
        self.assertEqual(error['code'], 'UNSAVED_DOCUMENTS')
        self.assertIn('never saved', error['message'])
        self.assertEqual([d['title'] for d in error['details']['unsaved_documents']], ['Part7'])
        self.assertEqual([d['title'] for d in error['details']['saved_before_restart']], ['Foreign.SLDPRT'])
        self.app.ExitApp.assert_not_called()
        # With discard as well: the part with a file is saved, the untitled one is dropped.
        result = self.sw.restart_solidworks(save_unsaved=True, discard_unsaved=True, exit_timeout_sec=1,
                                            startup_timeout_sec=1)
        self.assertTrue(result['success'], result)
        self.assertEqual([d['title'] for d in result['data']['discarded_unsaved']], ['Part7'])
        self.assertEqual(result['data']['saved_before_restart'], [])     # saved by the refused call already

    def test_the_refusal_recommends_saving(self):
        from solidworks_mcp.error_actions import attach_recovery
        self.documents = [self.saved, self.dirty, self.untitled]
        result = attach_recovery('restart_solidworks', {'reopen': True},
                                 self.sw.restart_solidworks(exit_timeout_sec=1, startup_timeout_sec=1))
        self.assertIn('save_unsaved=true', result['data']['error']['message'])
        action, = result['data']['error']['recommended_actions']
        self.assertEqual(action['arguments'], {'action': 'call', 'name': 'restart_solidworks',
                                               'arguments': {'save_unsaved': True, 'reopen': True}})
        self.assertIn('Part7 never saved', action['why'])
        self.documents = [self.saved, self.untitled]
        alone = attach_recovery('restart_solidworks', {},
                                self.sw.restart_solidworks(exit_timeout_sec=1, startup_timeout_sec=1))
        self.assertEqual(alone['data']['error']['recommended_actions'], [])

    def test_without_reopen_solidworks_stays_empty(self):
        self.second = SimpleNamespace(title='Wheel.SLDPRT', path='C:\\work\\Wheel.SLDPRT', GetSaveFlag=False)
        result, opened, _ = self.reopen()
        self.assertTrue(result['success'], result)
        self.assertEqual(opened, [])
        self.assertNotIn('reopened', result['data'])
        self.assertIn('reopen documents by path', result['data']['next'])


class RestartArgumentTests(unittest.TestCase):
    def test_the_tool_takes_reopen_and_the_scripts_report_memory(self):
        tools = {tool.name: tool for tool in server._all_tools()}
        self.assertTrue(tools['restart_solidworks'].inputSchema['properties']['reopen']['default'])
        self.assertFalse(tools['restart_solidworks'].inputSchema['properties']['save_unsaved']['default'])
        for bad in ({'reopen': 'yes'}, {'save_unsaved': 1}):
            answer = asyncio.run(server._dispatch_tool('restart_solidworks', bad))
            self.assertTrue(answer.isError)
            self.assertIn('boolean discard_unsaved, save_unsaved and reopen', answer.content[0].text)
        high = {'solidworks_private_gb': 10.4, 'warning': 'SOLIDWORKS_MEMORY_HIGH', 'reasons': ['absolute'],
                'action': 'Save, then restart', 'commit_available_gb': 3.0}
        with patch.object(server, 'solidworks_memory', return_value=high):
            self.assertEqual(server._memory_brief(), {'solidworks_private_gb': 10.4, 'warning': 'SOLIDWORKS_MEMORY_HIGH',
                                                      'reasons': ['absolute'], 'action': 'Save, then restart'})
        with patch.object(server, 'solidworks_memory', return_value={'solidworks_private_gb': 5.9}):
            self.assertEqual(server._memory_brief(), {'solidworks_private_gb': 5.9})
        with patch.object(server, 'solidworks_memory', return_value=None):
            self.assertIsNone(server._memory_brief())


class QuarantinedSessionTests(unittest.TestCase):
    """The restart runs in a quarantined session and reconciliation then passes."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.identities = [{'pid': 100, 'created_at': time.time() - 500}]
        self.executor = StaExecutor(Path(self.temp.name) / 'session.lock',
                                    identity_provider=lambda: self.identities,
                                    initialize=lambda: None, finalize=lambda: None, pump=lambda: None)
        self.addCleanup(self.executor.close)
        atomic_json_write(self.executor.state_path, {
            'status': 'RUNNING', 'operation_id': 'orphan', 'tool': 'execute_model_code',
            'owner_pid': 999999, 'owner_started_at': 1.0, 'started_at': time.time() - 60,
            'solidworks_processes': list(self.identities)})

    def restart(self, **_):
        self.identities = [{'pid': 200, 'created_at': time.time() + 1}]
        return ok(restarted=True, previous_pids=[100], new_pids=[200])

    def test_status_and_error_explain_the_orphan(self):
        status = self.executor.status()
        self.assertTrue(status['quarantined'])
        self.assertIs(status['owner_alive'], False)
        self.assertEqual(status['cause'], 'MCP_OWNER_PROCESS_EXITED')
        self.assertEqual(status['recovery']['tool'], 'restart_solidworks')
        self.assertEqual(status['recovery']['then']['arguments'], {'operation_id': 'orphan'})
        early = self.executor.submit('reconcile_session', {}, lambda _: self.fail('No restart yet'),
                                     recovery_id='orphan').response.result(1)
        self.assertEqual(early['error_name'], 'SESSION_QUARANTINED')
        self.assertIn('restart_solidworks', early['message'])

    def test_restart_through_the_server_then_reconcile(self):
        async def scenario():
            blocked = await server.call_tool('get_document_info', {})
            self.assertEqual(blocked.structuredContent['error_name'], 'SESSION_QUARANTINED')
            restarted = await server.call_tool('expert_tools', {'action': 'call', 'name': 'restart_solidworks'})
            self.assertFalse(restarted.isError, restarted.structuredContent)
            self.assertEqual(restarted.structuredContent['data']['new_pids'], [200])
            # The orphan record is still the journal: maintenance must not replace it.
            self.assertEqual(self.executor.status()['journal']['operation_id'], 'orphan')
            self.assertTrue(self.executor.status()['quarantined'])
            reconciled = await server.call_tool('reconcile_session', {'operation_id': 'orphan'})
            self.assertFalse(reconciled.isError, reconciled.structuredContent)
            self.assertTrue(reconciled.structuredContent['data']['reconciliation']['solidworks_restart_verified'])
            after = await server.call_tool('get_document_info', {})
            self.assertFalse(after.isError)
        with patch.object(server, 'cad_executor', self.executor), \
             patch.object(server.sw_automation, 'restart_solidworks', side_effect=self.restart), \
             patch.object(server, '_reconcile_native', side_effect=lambda restarted: ok(
                 reconciliation={'solidworks_restart_verified': restarted})), \
             patch.object(server, '_call_tool_direct', return_value=ok()):
            asyncio.run(scenario())
        self.assertEqual(self.executor.status()['journal']['status'], 'COMPLETED')
        self.assertFalse(self.executor.status()['quarantined'])

    def test_restart_arguments_are_validated(self):
        with patch.object(server, 'cad_executor', self.executor), \
             patch.object(server.sw_automation, 'restart_solidworks', side_effect=self.restart) as restart:
            bad = asyncio.run(server.call_tool('restart_solidworks', {'discard_unsaved': 'yes'}))
            self.assertEqual(bad.structuredContent['error_name'], 'INVALID_ARGUMENT')
            restart.assert_not_called()
            asyncio.run(server.call_tool('restart_solidworks', {'discard_unsaved': True}))
            # B4: the tool reopens the documents unless reopen=false, and saves nothing unless asked.
            restart.assert_called_once_with(discard_unsaved=True, save_unsaved=False, reopen=True)

    def test_mutation_journals_its_checkpoint(self):
        atomic_json_write(self.executor.state_path, {'status': 'COMPLETED', 'operation_id': 'previous'})
        seen = {}

        def edit():
            self.assertTrue(self.executor.annotate(checkpoint='C:\\tmp\\shape-edit-1.SLDPRT',
                                                   source_sha256='a' * 64, starting_revision='r1'))
            seen.update(self.executor.status()['journal'])
            return ok()
        self.assertTrue(self.executor.submit('execute_model_code', {}, edit).response.result(2)['success'])
        self.assertEqual(seen['status'], 'RUNNING')
        self.assertEqual(seen['checkpoint'], 'C:\\tmp\\shape-edit-1.SLDPRT')
        self.assertEqual((seen['source_sha256'], seen['starting_revision']), ('a' * 64, 'r1'))
        self.assertFalse(self.executor.annotate(checkpoint='late'))


if __name__ == '__main__':
    unittest.main()
