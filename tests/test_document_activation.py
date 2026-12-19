"""Opening an already loaded part must activate and verify the exact target."""
import copy,tempfile,unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock,patch
from solidworks_mcp.automation import SolidWorksAutomation

class DocumentActivationTests(unittest.TestCase):
    def test_loaded_document_is_activated(self):self.check('switch')
    def test_wrong_active_document_cannot_report_success(self):self.check('wrong')
    def test_current_document_does_not_need_activation(self):self.check('current')

    def check(self,mode):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'requested.SLDPRT';path.write_bytes(b'fixture')
            wanted=SimpleNamespace(path=str(path));other=SimpleNamespace(path=str(Path(directory)/'other.SLDPRT'))
            sw=SolidWorksAutomation();sw._connected=True
            app=SimpleNamespace(RevisionNumber='34.2.1',ActiveDoc=wanted if mode=='current' else other,
                                OpenDoc6=Mock(return_value=wanted))
            def activate(*args):
                if mode=='switch':app.ActiveDoc=wanted
                return wanted,0
            app.ActivateDoc3=Mock(side_effect=activate);sw._sw_app=app
            with patch.object(sw,'_get_doc_path',side_effect=lambda d:d.path), \
                    patch.object(sw,'_get_doc_title',return_value=path.name), \
                    patch('solidworks_mcp.automation.documents.typed',side_effect=lambda obj,name:obj), \
                    patch('solidworks_mcp.automation.documents.resolve_solidworks_constant',return_value=1):
                result=sw.open_document(str(path))
            self.assertEqual(result['success'],mode!='wrong',result)
            if mode=='wrong':self.assertEqual(result['data']['error']['code'],'DOCUMENT_ACTIVATION_FAILED')
            else:self.assertTrue(result['data']['active_document_verified'])
            self.assertEqual(app.ActivateDoc3.call_count,0 if mode=='current' else 1)

class FakeApp:
    """Open documents by file name (saved) or title (unsaved); ActivateDoc3 switches the active one."""

    def __init__(self, docs, active):
        self.docs = {(Path(d.path).name if d.path else d.title): d for d in docs}
        self.ActiveDoc = active
        self.RevisionNumber = '34.2.1'
        self.OpenDoc6 = Mock(side_effect=lambda path, *args: next(d for d in docs if d.path == path))
        self.ActivateDoc3 = Mock(side_effect=self.activate)

    def activate(self, name, *args):
        doc = self.docs.get(name)
        if doc is not None:
            self.ActiveDoc = doc
        return doc, 0


class ActiveDocumentRestoreTests(unittest.TestCase):
    """Read-only tools addressed by document_path leave the active
    document as they found it; get_model_context(document_path) describes that part."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.body = SimpleNamespace(path=str(Path(folder.name) / 'Body.SLDPRT'), title='Body.SLDPRT')
        self.wheel = SimpleNamespace(path=str(Path(folder.name) / 'Wheel.SLDPRT'), title='Wheel.SLDPRT')
        self.draft = SimpleNamespace(path='', title='Part1')
        for doc in (self.body, self.wheel):
            Path(doc.path).write_bytes(b'fixture')
        self.sw = SolidWorksAutomation()
        self.sw._connected = True
        self.sw._target_activated = None
        self.sw._previous_active = None
        for target, name in ((self.sw, '_get_doc_path'), (self.sw, '_get_doc_title')):
            attribute = 'path' if name == '_get_doc_path' else 'title'
            patcher = patch.object(target, name, side_effect=lambda d, a=attribute: getattr(d, a))
            patcher.start()
            self.addCleanup(patcher.stop)
        for module in ('documents', 'shape_observation'):
            for name, value in (('typed', lambda obj, interface: obj), ('resolve_solidworks_constant', lambda n: 1)):
                patcher = patch(f'solidworks_mcp.automation.{module}.{name}', side_effect=value)
                patcher.start()
                self.addCleanup(patcher.stop)

    def use(self, active):
        self.sw._sw_app = FakeApp([self.body, self.wheel, self.draft], active)
        return self.sw._sw_app

    def test_the_previous_document_becomes_active_again(self):
        from solidworks_mcp.automation.shape_observation import activate_target, restore_previous_active
        app = self.use(self.body)
        self.assertTrue(activate_target(self.sw, self.wheel.path))
        self.assertIs(app.ActiveDoc, self.wheel)
        self.assertEqual(restore_previous_active(self.sw), {'active_restored': self.body.path})
        self.assertIs(app.ActiveDoc, self.body)
        self.assertIsNone(restore_previous_active(self.sw))          # once

    def test_nothing_to_restore_when_the_target_was_active(self):
        from solidworks_mcp.automation.shape_observation import activate_target, restore_previous_active
        app = self.use(self.wheel)
        self.assertFalse(activate_target(self.sw, self.wheel.path))
        self.assertIsNone(restore_previous_active(self.sw))
        self.assertEqual(app.ActivateDoc3.call_count, 0)

    def test_the_document_found_active_comes_back_after_later_switches(self):
        """An assembly edit found its assembly active, closed it while a part was rebuilt (SolidWorks then made another
        open part active) and switched to the next part: the assembly is the document to give back, not that part
        (6.46.0rc60, through MCP)."""
        from solidworks_mcp.automation.shape_observation import activate_target, restore_previous_active
        gear = SimpleNamespace(path=str(Path(self.body.path).with_name('Gear.SLDPRT')), title='Gear.SLDPRT')
        Path(gear.path).write_bytes(b'fixture')
        app = FakeApp([self.body, self.wheel, gear], self.body)
        self.sw._sw_app = app
        self.assertFalse(activate_target(self.sw, self.body.path))
        app.ActiveDoc = self.wheel                  # the assembly closed: SolidWorks activates another window
        self.assertTrue(activate_target(self.sw, gear.path))
        self.assertIs(app.ActiveDoc, gear)
        self.assertEqual(restore_previous_active(self.sw), {'active_restored': self.body.path})
        self.assertIs(app.ActiveDoc, self.body)

    def test_an_unsaved_document_is_found_by_its_title(self):
        from solidworks_mcp.automation.shape_observation import activate_target, restore_previous_active
        app = self.use(self.draft)
        activate_target(self.sw, self.wheel.path)
        self.assertEqual(restore_previous_active(self.sw), {'active_restored': 'Part1'})
        self.assertIs(app.ActiveDoc, self.draft)

    def test_a_failed_restore_is_reported(self):
        from solidworks_mcp.automation.shape_observation import activate_target, restore_previous_active
        app = self.use(self.body)
        activate_target(self.sw, self.wheel.path)
        app.ActivateDoc3 = Mock(return_value=(None, 2))
        restored = restore_previous_active(self.sw)
        self.assertEqual(restored['active_restore_error'], 'SolidWorks kept another document active')
        self.assertEqual(restored['active_document'], self.wheel.path)

    def test_context_of_another_part(self):
        from solidworks_mcp.automation.shape_observation import restore_previous_active
        app = self.use(self.body)
        described = []

        def read(include_source, check):
            described.append(app.ActiveDoc.path)
            return self.sw._result(True, 'Shape modeling context', data={'document': {'path': app.ActiveDoc.path}})
        with patch.object(self.sw, '_read_model_context', side_effect=read), \
                patch('solidworks_mcp.automation.shape_service.command_scope'):
            result = self.sw.get_model_context(document_path=self.wheel.path)
            refused = self.sw.get_model_context(document_path='Wheel.SLDPRT')
        self.assertEqual(described, [self.wheel.path])
        self.assertEqual(result['data']['document']['path'], self.wheel.path)
        self.assertEqual(refused['error_name'], 'INVALID_PATH')
        self.assertEqual(restore_previous_active(self.sw), {'active_restored': self.body.path})

    def test_the_server_restores_after_read_only_tools_only(self):
        from solidworks_mcp import server
        self.assertTrue({'get_model_context', 'compare_mesh', 'probe_model', 'probe_reference',
                         'section_reference'} <= server.RESTORE_ACTIVE_TOOLS)
        self.assertNotIn('execute_model_code', server.RESTORE_ACTIVE_TOOLS)
        restore = Mock(return_value={'active_restored': 'Body.SLDPRT'})
        ok = {'success': True, 'message': 'ok', 'error_code': 0, 'error_name': 'swSuccess', 'data': {}}
        with patch.object(server.sw_automation, 'ui_preflight', return_value=None), \
                patch.object(server.sw_automation, 'ui_postflight', side_effect=lambda name, result, **kw: result), \
                patch.object(server, 'dispatch_new_tool', side_effect=lambda *a, **k: copy.deepcopy(ok)), \
                patch.object(server.sw_automation, 'get_document_info', return_value=copy.deepcopy(ok)), \
                patch('solidworks_mcp.automation.shape_observation.restore_previous_active', restore):
            context = server._call_tool_direct('get_model_context', {'document_path': self.wheel.path})
            info = server._call_tool_direct('get_document_info', {})
        self.assertEqual(context['data']['active_restored'], 'Body.SLDPRT')
        self.assertNotIn('active_restored', info.get('data') or {})
        restore.assert_called_once()

    def test_an_edit_or_revert_by_document_path_gives_the_active_document_back(self):
        """After the receipt, not for create, not after an unknown outcome."""
        from solidworks_mcp import server
        ok = {'success': True, 'message': 'ok', 'error_code': 0, 'error_name': 'swSuccess', 'data': {}}

        def run(mode, switched=True, result=None):
            restore = Mock(return_value={'active_restored': 'Body.SLDPRT'})

            def request(automation, name, arguments, callback, journal=None):
                automation._target_activated = switched
                return copy.deepcopy(result or ok)
            with patch.object(server, 'execute_request', side_effect=request), \
                    patch('solidworks_mcp.automation.shape_observation.restore_previous_active', restore):
                answer = server._execute_cad_request('execute_model_code', {'mode': mode,
                                                                            'document_path': self.wheel.path})
            return answer, restore.call_count
        for mode in ('edit', 'revert'):
            answer, calls = run(mode)
            self.assertEqual((answer['data']['active_restored'], answer['data']['activated'], calls),
                             ('Body.SLDPRT', True, 1), mode)
        self.assertEqual(run('create')[1], 0)
        self.assertEqual(run('edit', switched=False)[1], 0)
        # The shape execute_request really answers after a journal failure (the review of 6.46.0rc21): the code is
        # in error_name, not in data.error.
        from solidworks_mcp.automation.sta_executor import failure
        unknown = failure('REQUEST_OUTCOME_UNKNOWN', 'journal write failed', original_result={'success': True},
                          request_key='k', retry_allowed=False)
        self.assertEqual(run('edit', result=unknown)[1], 0)
        structured = {'success': False, 'message': 'x', 'data': {'error': {'code': 'REQUEST_OUTCOME_UNKNOWN'}}}
        self.assertEqual(run('edit', result=structured)[1], 0)
        failed = {'success': False, 'message': 'x', 'data': {'error': {'code': 'NATIVE_REBUILD_FAILED'}}}
        self.assertEqual(run('edit', result=failed)[1], 1)
        self.assertEqual(run('edit', result={'success': True, 'data': {'native_outcome_unknown': True}})[1], 0)


if __name__=='__main__':unittest.main()
