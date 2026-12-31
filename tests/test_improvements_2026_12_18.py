"""Fixes found in two projects of 14-18.12.2026 (a printer accessory and a game model).

One test class per item; the item id (H-nn, R-nn) heads each class. Everything here runs on fakes: no SolidWorks.
"""

import copy
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault('SOLIDWORKS_MCP_AUTO_RESTART_ABOVE_GB', 'off')

from solidworks_mcp.automation.request_execution import execute_request, request_spec
from solidworks_mcp.automation.request_journal import RequestConflict, RequestJournal


class CodePathContentKeyTests(unittest.TestCase):
    """H-05: the request identity of a call with code_path (or script_path) includes the text of that file."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.part = self.folder / 'part.SLDPRT'
        self.part.write_bytes(b'baseline')
        self.program = self.folder / 'part.py'
        self.program.write_bytes(b"model.dome('Dome', 10, 5)\n")
        self.journal = RequestJournal(self.folder / 'requests.sqlite3')
        self.state = ('rev1', {'file': 'baseline'})
        self.calls = 0
        patcher = patch('solidworks_mcp.automation.request_execution.native_state',
                        side_effect=lambda *_: self.state)
        patcher.start()
        self.addCleanup(patcher.stop)

    def edit_args(self, **extra):
        return {'document_path': str(self.part), 'expected_revision': 'rev1', 'mode': 'edit',
                'code_path': str(self.program), **extra}

    def failing(self):
        self.calls += 1
        return {'success': False, 'message': 'Edited feature has no faces: P1', 'data': {}}

    def test_same_path_with_another_text_is_another_request(self):
        first = request_spec('execute_model_code', self.edit_args())
        self.assertEqual(request_spec('execute_model_code', self.edit_args())['key'], first['key'])
        self.program.write_bytes(b"model.dome('Dome', 12, 5)\n")
        second = request_spec('execute_model_code', self.edit_args())
        self.assertNotEqual(second['key'], first['key'])
        self.assertNotEqual(second['request']['arguments']['code_sha256'],
                            first['request']['arguments']['code_sha256'])

    def test_line_ends_and_bom_do_not_change_the_identity(self):
        first = request_spec('execute_model_code', self.edit_args())['key']
        self.program.write_bytes(b"\xef\xbb\xbfmodel.dome('Dome', 10, 5)\r\n")
        self.assertEqual(request_spec('execute_model_code', self.edit_args())['key'], first)

    def test_the_hash_is_source_sha256_of_the_answer(self):
        from solidworks_mcp.automation.shape_service import read_code_path, source_sha256
        spec = request_spec('execute_model_code', self.edit_args())
        self.assertEqual(spec['request']['arguments']['code_sha256'],
                         source_sha256(read_code_path(str(self.program))))

    def test_a_failed_edit_runs_again_after_the_file_was_fixed(self):
        failed = execute_request(None, 'execute_model_code', self.edit_args(), self.failing, self.journal)
        self.assertFalse(failed['success'])
        replay = execute_request(None, 'execute_model_code', self.edit_args(), self.failing, self.journal)
        self.assertTrue(replay['data']['request_receipt']['replayed'])
        self.assertIn('code_sha256', replay['data']['request_receipt'])
        self.assertEqual(self.calls, 1)
        # The agent fixes the program file and repeats the same call: a new attempt, not the old failure.
        self.program.write_bytes(b"model.dome('Dome', 11, 5)\n")

        def fixed():
            self.calls += 1
            self.state = ('rev2', {'file': 'after'})
            return {'success': True, 'message': 'saved', 'data': {'revision': 'rev2'}}
        again = execute_request(None, 'execute_model_code', self.edit_args(), fixed, self.journal)
        self.assertTrue(again['success'], again)
        self.assertFalse(again['data']['request_receipt']['replayed'])
        self.assertEqual(self.calls, 2)

    def test_an_explicit_key_with_another_file_text_is_a_named_conflict(self):
        args = self.edit_args(idempotency_key='k1')
        execute_request(None, 'execute_model_code', args, self.failing, self.journal)
        self.program.write_bytes(b"model.dome('Dome', 11, 5)\n")
        answer = execute_request(None, 'execute_model_code', args, self.failing, self.journal)
        self.assertEqual(answer['error_name'], 'IDEMPOTENCY_CONFLICT')
        self.assertIn('program file', answer['message'])
        self.assertIn('code_sha256', answer['data']['changed_files'])
        self.assertEqual(self.calls, 1)

    def test_create_from_an_edited_file_is_not_answered_from_the_old_receipt(self):
        target = self.folder / 'new.SLDPRT'
        args = {'mode': 'create', 'code_path': str(self.program), 'output_path': str(target)}

        def create():
            self.calls += 1
            target.write_bytes(b'part')
            return {'success': True, 'message': 'created', 'data': {'revision': 'rev1'}}
        self.assertTrue(execute_request(None, 'execute_model_code', args, create, self.journal)['success'])
        self.program.write_bytes(b"model.dome('Dome', 30, 5)\n")
        second = execute_request(None, 'execute_model_code', args, create, self.journal)
        # Not replayed: the new program is another request, and its output file exists already.
        self.assertFalse(second['success'])
        self.assertEqual(second['error_name'], 'OUTPUT_EXISTS')
        self.assertEqual(self.calls, 1)

    def test_script_path_of_a_keyed_script_is_hashed_too(self):
        script = self.folder / 'fix.py'
        script.write_bytes(b'print(1)\n')
        args = {'script_path': str(script), 'idempotency_key': 'k', 'document_path': str(self.part),
                'expected_revision': 'rev1'}
        first = request_spec('execute_python', args)
        script.write_bytes(b'print(2)\n')
        self.assertNotEqual(request_spec('execute_python', args)['request'], first['request'])
        self.assertIn('script_sha256', first['request']['arguments'])

    def test_a_missing_file_leaves_the_identity_to_the_call(self):
        spec = request_spec('execute_model_code', self.edit_args(code_path=str(self.folder / 'missing.py')))
        self.assertNotIn('code_sha256', spec['request']['arguments'])


class FakeDoc:
    """An open document: GetType, GetTitle, GetPathName and GetSaveFlag as dynamic COM shows them."""

    def __init__(self, path, kind=1, dirty=False):
        self.GetPathName = str(path)
        self.GetTitle = Path(path).name
        self.GetType = kind
        self.GetSaveFlag = dirty
        self.Visible = True
        self.saved_as = []

    def SaveAs(self, filepath):
        self.saved_as.append(filepath)
        Path(filepath).write_bytes(b'saved')
        return True


class FakeApp:
    """Open documents; ActivateDoc3 switches the active one, CloseDoc closes one by its title."""

    def __init__(self, docs, active):
        self.documents = list(docs)
        self.ActiveDoc = active
        self.RevisionNumber = '34.2.1'
        self.closed = []

    @property
    def GetDocuments(self):
        return list(self.documents)

    def GetOpenDocumentByName(self, name):
        return next((doc for doc in self.documents if doc.GetPathName.lower() == str(name).lower()), None)

    def ActivateDoc3(self, name, *args):
        doc = next((d for d in self.documents if name in (d.GetPathName or d.GetTitle,)), None)
        if doc is not None:
            self.ActiveDoc = doc
        return doc, 0

    def OpenDoc6(self, path, *args):
        doc = self.GetOpenDocumentByName(path)
        if doc is None:
            doc = FakeDoc(path)
            self.documents.append(doc)
        return doc

    def CloseDoc(self, title):
        # The server passes the full path (close_name). As SolidWorks does (live probe p3 of 18.12.2026): another window becomes active after any close, also the
        # close of a document that was not active.
        doc = next(d for d in self.documents if title in (d.GetTitle, d.GetPathName))
        self.documents.remove(doc)
        self.closed.append(title)
        self.ActiveDoc = self.documents[0] if self.documents else None


class DocumentPathTargetTests(unittest.TestCase):
    """H-01: document_path of close_document, save_document, export_file and get_document_info names the document
    the call works on; it is never silently replaced by the active document."""

    def setUp(self):
        from solidworks_mcp import server
        self.server = server
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.a = FakeDoc(self.folder / 'A.SLDPRT')
        self.b = FakeDoc(self.folder / 'B.SLDPRT', dirty=True)
        self.asm = FakeDoc(self.folder / 'Asm.SLDASM', kind=2)
        for doc in (self.a, self.b, self.asm):
            Path(doc.GetPathName).write_bytes(b'fixture')
        self.app = FakeApp([self.a, self.asm, self.b], self.b)
        sw = server.sw_automation
        for name, value in (('_sw_app', self.app), ('_connected', True), ('_target_activated', None),
                            ('_previous_active', None)):
            patcher = patch.object(sw, name, value, create=True)
            patcher.start()
            self.addCleanup(patcher.stop)
        for module in ('documents', 'shape_observation'):
            for name, value in (('typed', lambda obj, interface: obj), ('resolve_solidworks_constant', lambda n: 1)):
                patcher = patch(f'solidworks_mcp.automation.{module}.{name}', side_effect=value)
                patcher.start()
                self.addCleanup(patcher.stop)
        for name in ('ui_preflight',):
            patcher = patch.object(sw, name, return_value=None)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch.object(sw, 'ui_postflight', side_effect=lambda name, result, **kw: result)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = patch.object(server, 'suppress_rebuild_dialogs', return_value=None)
        patcher.start()
        self.addCleanup(patcher.stop)

    def call(self, name, arguments):
        return self.server._execute_cad_request(name, arguments)

    def test_schema_says_document_path_works_and_is_served(self):
        tools = {tool.name: tool for tool in self.server._all_tools()}
        for name in ('close_document', 'save_document', 'export_file', 'get_document_info', 'extrude_sketch'):
            text = tools[name].inputSchema['properties']['document_path']['description']
            self.assertNotIn('not used', text, name)
        self.assertIn('not activated', tools['close_document'].inputSchema['properties']['document_path']['description'])
        self.assertNotIn('idempotency_key', tools['close_document'].inputSchema['properties'])
        for name in ('open_document', 'create_new_part', 'import_file', 'restart_solidworks'):
            self.assertNotIn('document_path', tools[name].inputSchema['properties'], name)
        self.assertTrue({'save_document', 'export_file', 'get_document_info', 'extrude_sketch'}
                        <= self.server.SERVER_TARGETED_TOOLS)
        # Tools that read document_path themselves are not served twice.
        self.assertFalse({'execute_python', 'feature_health', 'execute_model_code'} & self.server.SERVER_TARGETED_TOOLS)

    def test_close_document_closes_the_named_document_not_the_active_one(self):
        answer = self.call('close_document', {'document_path': self.a.GetPathName, 'save': False})
        self.assertTrue(answer['success'], answer)
        self.assertEqual(self.app.closed, [self.a.GetPathName])          # by its path, not its title
        self.assertIs(self.app.ActiveDoc, self.b)                    # B (unsaved) is untouched and still active
        self.assertEqual(answer['data']['active_document'], self.b.GetPathName)
        self.assertEqual(answer['data']['document'], 'A.SLDPRT')
        self.assertFalse(answer['data']['was_active'])
        self.assertFalse(answer['data']['was_dirty'])

    def test_close_document_of_a_path_that_is_not_open_closes_nothing(self):
        missing = str(self.folder / 'C.SLDPRT')
        answer = self.call('close_document', {'document_path': missing})
        self.assertFalse(answer['success'])
        self.assertEqual(answer['error_name'], 'DOCUMENT_NOT_OPEN')
        self.assertEqual(self.app.closed, [])
        self.assertIn('B.SLDPRT', [d['title'] for d in answer['data']['error']['details']['open_documents']])

    def test_close_without_path_names_the_document_and_its_discarded_changes(self):
        answer = self.call('close_document', {})
        self.assertTrue(answer['success'])
        self.assertEqual((answer['data']['document'], answer['data']['was_dirty'],
                          answer['data']['discarded_unsaved_changes']), ('B.SLDPRT', True, True))
        self.assertIn('discarded', answer['message'])

    def test_close_with_a_failed_save_keeps_the_document_open(self):
        with patch('solidworks_mcp.automation.documents.save_in_place',
                   return_value={'ok': False, 'errors': 1, 'warnings': 0, 'method': 'x'}):
            answer = self.call('close_document', {'document_path': self.b.GetPathName, 'save': True})
        self.assertEqual(answer['error_name'], 'SAVE_FAILED')
        self.assertEqual(self.app.closed, [])

    def test_save_as_of_a_part_to_an_assembly_path_is_refused(self):
        answer = self.call('save_document', {'filepath': self.asm.GetPathName})
        self.assertFalse(answer['success'])
        self.assertEqual(answer['error_name'], 'INVALID_TARGET')
        self.assertEqual(self.b.saved_as, [])
        self.assertIn('document_path', answer['message'])

    def test_save_as_over_another_open_document_is_refused(self):
        answer = self.call('save_document', {'filepath': self.a.GetPathName})
        self.assertEqual(answer['error_name'], 'INVALID_TARGET')
        self.assertEqual(self.b.saved_as, [])

    def test_save_document_of_a_path_saves_that_document_and_restores_the_active_one(self):
        saved = []

        def save(doc):
            saved.append(doc.GetTitle)
            return {'ok': True, 'errors': 0, 'warnings': 0, 'method': 'Save3'}
        with patch('solidworks_mcp.automation.documents.save_in_place', side_effect=save), \
                patch.object(self.server, '_apply_deferred_colours', return_value=None), \
                patch.object(self.server, '_warn_new_problems_on_save', return_value=None):
            answer = self.call('save_document', {'document_path': self.asm.GetPathName})
        self.assertTrue(answer['success'], answer)
        self.assertEqual(saved, ['Asm.SLDASM'])
        self.assertEqual(answer['data']['document'], 'Asm.SLDASM')
        self.assertEqual(answer['data']['active_restored'], self.b.GetPathName)
        self.assertIs(self.app.ActiveDoc, self.b)

    def test_a_document_that_does_not_become_active_is_refused(self):
        self.app.ActivateDoc3 = lambda *args: (None, 2)               # SolidWorks keeps B active
        with patch.object(self.server.sw_automation, 'export_file') as export:
            answer = self.call('export_file', {'document_path': self.a.GetPathName,
                                               'filepath': str(self.folder / 'a.step')})
        self.assertFalse(answer['success'])
        self.assertIn(answer['error_name'], {'DOCUMENT_MISMATCH', 'DOCUMENT_ACTIVATION_FAILED'})
        export.assert_not_called()

    def test_export_file_of_a_path_exports_that_document(self):
        exported = []

        def export(filepath):
            exported.append(self.app.ActiveDoc.GetTitle)
            return {'success': True, 'message': 'Exported', 'error_code': 0, 'error_name': 'swSuccess', 'data': {}}
        with patch.object(self.server.sw_automation, 'export_file', side_effect=export):
            answer = self.call('export_file', {'document_path': self.a.GetPathName,
                                               'filepath': str(self.folder / 'a.step')})
        self.assertTrue(answer['success'], answer)
        self.assertEqual(exported, ['A.SLDPRT'])
        self.assertTrue(answer['data']['activated'])
        self.assertIs(self.app.ActiveDoc, self.b)

    def test_a_relative_document_path_is_refused(self):
        answer = self.call('get_document_info', {'document_path': 'A.SLDPRT'})
        self.assertEqual(answer['error_name'], 'INVALID_PATH')


class DirtyAssemblyTests(unittest.TestCase):
    """H-02: the advice for DOCUMENT_DIRTY saves the document of the call; an assembly changed only because a part it
    uses was rebuilt is saved by execute_model_code itself; otherwise the refusal says why it is dirty."""

    PLACED = [1., 0., 0., 0., 1., 0., 0., 0., 1., .01, .02, .03, 1., 0., 0., 0.]

    def record(self, **extra):
        return {'schema': 1, 'names': {'Arms': 'Arms-1', 'Base': 'Base-1'},
                'placed': {'Arms': list(self.PLACED), 'Base': [1., 0., 0., 0., 1., 0., 0., 0., 1., 0., 0., 0.,
                                                               1., 0., 0., 0.]},
                'mates': {'hinge': {'native': 'Concentric1'}}, 'feature_count': 12, **extra}

    def state(self, arms=None, unsaved=False, mates=('Concentric1',), features=12):
        key = lambda placed, dirty=False: ('x.SLDPRT', 'Default', tuple(placed[:12]), False, 0, 1, (5, 9, dirty))
        return {'components': {'Arms-1': key(arms or self.PLACED, unsaved),
                               'Base-1': key([1., 0., 0., 0., 1., 0., 0., 0., 1., 0., 0., 0.])},
                'mates': [[name, 'MateConcentric', 0, False] for name in mates], 'feature_count': features}

    def reason(self, state, record=None):
        from solidworks_mcp.automation.assembly_build import dirty_reason
        with patch('solidworks_mcp.automation.assembly_program.read_assembly_record',
                   return_value=self.record() if record is None else record), \
                patch('solidworks_mcp.automation.assembly_reading.assembly_state', return_value=state):
            return dirty_reason(None, None, 'D:/x/Asm.SLDASM')

    def test_an_assembly_with_rebuilt_parts_only(self):
        self.assertEqual(self.reason(self.state()), ('referenced_parts_rebuilt', {}))

    def test_a_moved_component_is_a_manual_change(self):
        moved = list(self.PLACED)
        moved[9] += .018
        reason, facts = self.reason(self.state(arms=moved))
        self.assertEqual((reason, facts['components_moved']), ('manual_changes', ['Arms']))

    def test_mates_and_features_count(self):
        reason, facts = self.reason(self.state(mates=('Concentric1', 'Coincident9'), features=13))
        self.assertEqual(reason, 'manual_changes')
        self.assertEqual(facts['mates_added'], ['Coincident9'])
        self.assertEqual(facts['feature_count'], {'record': 12, 'now': 13})

    def test_an_unsaved_part_is_named(self):
        self.assertEqual(self.reason(self.state(unsaved=True)),
                         ('unsaved_parts', {'unsaved_components': ['Arms-1'], 'unsaved_documents': ['x.SLDPRT']}))

    def test_no_record(self):
        self.assertEqual(self.reason(self.state(), record={}), ('no_program_record', {}))

    def test_the_mutation_saves_an_assembly_changed_by_rebuilt_parts(self):
        from solidworks_mcp.automation import request_execution
        calls = []

        def state(automation, target):
            calls.append('state')
            if len(calls) == 1:
                raise RequestConflict('DOCUMENT_DIRTY', 'dirty', dirty_reason='referenced_parts_rebuilt',
                                      current_revision='r1')
            return 'r1', {'file': 'saved'}
        automation = SimpleNamespace(get_active_doc=lambda: ('asm', None), ui_preflight=lambda *a, **k: None)
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(request_execution, 'native_state', side_effect=state), \
                patch('solidworks_mcp.automation.documents.save_in_place',
                      return_value={'ok': True, 'errors': 0, 'warnings': 0, 'method': 'Save3'}) as save:
            target = str(Path(folder) / 'Asm.SLDASM')
            answer = execute_request(automation, 'execute_model_code',
                                     {'mode': 'edit', 'document_path': target, 'expected_revision': 'r1',
                                      'patch': [{'old': 'a', 'new': 'b'}]},
                                     lambda: {'success': True, 'message': 'edited', 'data': {}},
                                     RequestJournal(Path(folder) / 'r.sqlite3'))
        self.assertTrue(answer['success'], answer)
        save.assert_called_once_with('asm')
        self.assertEqual(answer['data']['auto_saved'], {'reason': 'referenced_parts_rebuilt', 'revision_unchanged': True})

    def test_other_reasons_refuse_with_the_reason_and_document_path_advice(self):
        from solidworks_mcp.automation import request_execution
        refusal = RequestConflict('DOCUMENT_DIRTY', 'dirty', dirty_reason='manual_changes',
                                  components_moved=['Arms'],
                                  recommended_actions=request_execution.dirty_actions('D:/x/Asm.SLDASM', True))
        automation = SimpleNamespace(ui_preflight=lambda *a, **k: None)
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(request_execution, 'native_state', side_effect=refusal):
            answer = execute_request(automation, 'execute_model_code',
                                     {'mode': 'edit', 'document_path': str(Path(folder) / 'Asm.SLDASM'),
                                      'expected_revision': 'r1', 'patch': [{'old': 'a', 'new': 'b'}]},
                                     lambda: self.fail('must not run'), RequestJournal(Path(folder) / 'r.sqlite3'))
        self.assertEqual(answer['error_name'], 'DOCUMENT_DIRTY')
        self.assertEqual(answer['data']['dirty_reason'], 'manual_changes')
        save = answer['data']['recommended_actions'][0]
        self.assertEqual(save['arguments']['name'], 'save_document')
        self.assertEqual(save['arguments']['arguments'], {'document_path': 'D:/x/Asm.SLDASM'})

    def test_generic_advice_saves_the_document_of_the_call(self):
        from solidworks_mcp.error_actions import recovery_actions
        actions = recovery_actions('DOCUMENT_DIRTY', 'execute_model_code', {'document_path': 'D:/x/Asm.SLDASM'}, {})
        self.assertEqual(actions[0]['arguments']['arguments'], {'document_path': 'D:/x/Asm.SLDASM'})
        stale = recovery_actions('STALE_REVISION', 'execute_model_code', {'document_path': 'D:/x/Asm.SLDASM'},
                                 {'document_dirty': True})
        self.assertEqual(stale[0]['arguments']['arguments'], {'document_path': 'D:/x/Asm.SLDASM'})


class FakeComponent:
    """A component for unmeasured_components: suppression state, children, solid bodies, the bodies of its part."""

    def __init__(self, name, state=2, solids=(), part_bodies=(), children=()):
        self.Name2, self.state, self.solids = name, state, list(solids)
        self.children, self.part_bodies = list(children), list(part_bodies)

    def GetSuppression2(self):
        return self.state

    def GetChildren(self):
        return list(self.children)

    def GetBodies3(self, kind, info):
        return (list(self.solids), None)

    def GetModelDoc2(self):
        bodies = [SimpleNamespace(GetType=kind) for kind in self.part_bodies]
        return SimpleNamespace(GetBodies2=lambda kind, visible: bodies)


class UnmeasuredChecksTests(unittest.TestCase):
    """H-03: a check that cannot measure a component is not passed, and every answer names such components."""

    def setUp(self):
        patcher = patch('solidworks_mcp.automation.build_assembly.typed', side_effect=lambda obj, name: obj)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_reasons(self):
        from solidworks_mcp.automation.build_assembly import unmeasured_components
        mesh = FakeComponent('mesh-1', part_bodies=[7])                 # STL imported as graphics (probe p1/p2)
        empty = FakeComponent('empty-1')
        solid = FakeComponent('block-1', solids=['body'])
        light = FakeComponent('light-1', state=1)
        off = FakeComponent('off-1', state=0)
        master = FakeComponent('master-1')
        sub = FakeComponent('sub-1', children=[FakeComponent('sub-1/part-1'), FakeComponent('sub-1/ok-1',
                                                                                             solids=['b'])])
        found = unmeasured_components(None, None, items=[mesh, empty, solid, light, off, master, sub],
                                      expected_empty={'master-1'})
        self.assertEqual(found, [{'component': 'mesh-1', 'reason': 'graphics_only'},
                                 {'component': 'empty-1', 'reason': 'no_bodies'},
                                 {'component': 'light-1', 'reason': 'lightweight'},
                                 {'component': 'off-1', 'reason': 'suppressed'},
                                 {'component': 'sub-1/part-1', 'reason': 'no_bodies'}])

    def program(self, checks):
        return {'components': [{'name': 'Base'}, {'name': 'Module'}], 'checks': checks}

    def run_checks(self, checks, unmeasured, copies=None, interference=None):
        from solidworks_mcp.automation import assembly_program, build_assembly
        names = {'Base': 'Base-1', 'Module': 'Module-1'}
        assembly = SimpleNamespace(GetComponentByName=lambda name: SimpleNamespace(Name2=name))
        found = interference or {'overlaps': [], 'too_close': [], 'unknown': []}
        calls = []

        def interfere(automation, doc, measured, *args, **options):
            calls.append(measured)
            return found
        with patch('solidworks_mcp.automation.com_utils.typed',
                   side_effect=lambda obj, name: assembly if name == 'IAssemblyDoc' else obj), \
                patch.object(build_assembly, '_placed_copies',
                             side_effect=lambda item: (copies or {}).get(item.Name2, [])), \
                patch.object(build_assembly, '_pair_evidence', return_value=(0., None, None, [])), \
                patch.object(build_assembly, 'component_interference', side_effect=interfere):
            results = assembly_program.native_checks(None, None, self.program(checks), names, unmeasured)
        return results, calls

    def test_a_clearance_that_measured_nothing_fails_and_names_the_mesh(self):
        results, _ = self.run_checks([{'kind': 'clearance', 'a': 'Base', 'b': 'Module', 'min_mm': 1.}],
                                     [{'component': 'Module-1', 'reason': 'graphics_only'}])
        check = results[0]
        self.assertIs(check['passed'], False)
        self.assertEqual(check['reason'], 'UNMEASURED')
        self.assertEqual(check['unmeasured'], [{'component': 'Module', 'reason': 'graphics_only'}])
        self.assertIsNone(check['clearance_mm'])

    def test_no_interference_with_a_mesh_fails_unless_it_is_excluded(self):
        mesh = [{'component': 'Module-1', 'reason': 'graphics_only'}]
        results, calls = self.run_checks([{'kind': 'no_interference', 'ignore': [], 'min_clearance_mm': 0.}], mesh)
        self.assertEqual((results[0]['passed'], results[0]['reason']), (False, 'UNMEASURED'))
        self.assertIsNone(calls[0])
        results, calls = self.run_checks([{'kind': 'no_interference', 'ignore': [], 'min_clearance_mm': 0.,
                                           'exclude': ['Module']}], mesh)
        self.assertIs(results[0]['passed'], True)
        self.assertEqual(calls[0], ['Base-1'])
        self.assertNotIn('unmeasured', results[0])

    def test_a_suppressed_component_fails_nothing(self):
        results, _ = self.run_checks([{'kind': 'no_interference', 'ignore': [], 'min_clearance_mm': 0.}],
                                     [{'component': 'Module-1', 'reason': 'suppressed'}])
        self.assertIs(results[0]['passed'], True)
        self.assertEqual(results[0]['unmeasured'], [{'component': 'Module', 'reason': 'suppressed'}])

    def test_the_program_takes_exclude(self):
        from solidworks_mcp.automation.assembly_program import run_assembly_program
        code = ("asm = assembly('Exclude')\n"
                "a = asm.part('Base', 'base.SLDPRT', at=(0, 0, 0))\n"
                "b = asm.part('Module', 'module.SLDPRT', at=(0, 50, 0))\n"
                "asm.check.no_interference(exclude=[b])\n")
        with tempfile.TemporaryDirectory() as folder:
            for name in ('base', 'module'):
                (Path(folder) / f'{name}.SLDPRT').write_bytes(b'x')
            program = run_assembly_program(code, folder=folder)
        self.assertEqual(program['checks'][0]['exclude'], ['Module'])


class MatesBeforeChecksTests(unittest.TestCase):
    """H-04 p. 3: the mates are measured before the checks; mates that do not hold skip the checks (MATE_NOT_HELD)."""

    def finish(self, mates):
        from solidworks_mcp.automation import assembly_build
        program = {'name': 'Flipper', 'components': [], 'checks': [{'kind': 'motion', 'joint': 'flip'}],
                   'mates': [{'name': 'flip'}]}
        written = []
        doc = SimpleNamespace(GetFeatureCount=17)
        with patch.object(assembly_build, '_save'), \
                patch.object(assembly_build, '_mates_summary', return_value=mates), \
                patch.object(assembly_build, '_placed', return_value={}), \
                patch.object(assembly_build, '_summary', return_value=[]), \
                patch.object(assembly_build, 'native_checks', return_value=[{'kind': 'motion', 'passed': True}]) \
                as checks, \
                patch.object(assembly_build, 'write_assembly_record', side_effect=lambda path, record:
                             written.append(record)), \
                patch('solidworks_mcp.automation.assembly_reading.assembly_revision', return_value='r2'), \
                patch('solidworks_mcp.automation.build_assembly.unmeasured_components', return_value=[]):
            try:
                answer = assembly_build._finish(None, doc, 'D:/x/Flipper.SLDASM', 'code', program, {}, 'UPDATED',
                                                0., extra={'history': 'D:/x/.history/1'})
            except Exception as exc:
                return exc, checks.call_count, written
        return answer, checks.call_count, written

    def test_mates_that_hold_run_the_checks(self):
        answer, calls, _ = self.finish({'count': 1, 'holding': 1, 'items': [{'name': 'flip', 'holds': True}]})
        self.assertEqual(calls, 1)
        self.assertTrue(answer['checks_passed'])
        self.assertEqual(answer['unmeasured_components'], [])

    def test_a_mate_that_does_not_hold_skips_the_checks(self):
        from solidworks_mcp.shape_program import ProgramError
        error, calls, written = self.finish({'count': 1, 'holding': 0,
                                             'items': [{'name': 'flip', 'holds': False, 'off': 'ANGLE'}]})
        self.assertIsInstance(error, ProgramError)
        self.assertEqual(error.code, 'MATE_NOT_HELD')
        self.assertIn('flip (ANGLE)', str(error))
        self.assertEqual(calls, 0)
        self.assertEqual(error.details['history'], 'D:/x/.history/1')
        # The record describes the saved state; its checks say why they were not measured.
        self.assertEqual(written[0]['checks'][0]['reason'], 'mates_not_held')
        from solidworks_mcp.error_actions import recovery_actions
        actions = recovery_actions('MATE_NOT_HELD', 'execute_model_code', {'document_path': 'D:/x/Flipper.SLDASM'},
                                   error.details)
        self.assertEqual(actions[0]['arguments']['mode'], 'revert')


class PlaneCutSizeTests(unittest.TestCase):
    """R-01: plane_cut and half_space without size cover what they cut; a size that does not warns PLANE_CUT_PARTIAL."""

    BAR = ("L = model.parameter('L', 200)\n"
           "bar = model.prism('Bar', [(-L / 2, -5), (L / 2, -5), (L / 2, 5), (-L / 2, 5)], 10, axis='Y')\n")

    def draft(self, code, parameters=None):
        from solidworks_mcp.shape_checks import program_warnings
        from solidworks_mcp.shape_draft import draft_components, item_bounds
        from solidworks_mcp.shape_program import run_program
        program = run_program(code, parameters)
        drafted = draft_components(program)
        partial = [w for w in program_warnings(program, drafted) if w['code'] == 'PLANE_CUT_PARTIAL']
        return program, drafted, item_bounds, partial

    def test_the_reproduction_is_cut_over_its_whole_length(self):
        program, drafted, bounds, partial = self.draft(
            self.BAR + "model.plane_cut('BarFlat', bar, (0, 4, 0), (0, 1, 0))\n")
        low, high = bounds(drafted['BarFlat'])
        self.assertAlmostEqual(float(high[1]), 4., places=6)            # nothing above y = 4, at any x
        self.assertEqual((float(low[0]), float(high[0])), (-100., 100.))
        self.assertEqual(partial, [])
        cut = program['plane_cuts'][0]
        self.assertEqual((cut['auto'], cut['size'], cut['targets']), (True, 212., ['Bar']))
        slab = next(node for node in program['nodes'] if node['id'] == 'BarFlat_Cut_Slab')
        self.assertEqual(slab['geometry']['depth'], 212.)                 # the native slab is the same

    def test_an_explicit_square_that_misses_the_ends_warns(self):
        _, drafted, bounds, partial = self.draft(
            self.BAR + "model.plane_cut('BarFlat', bar, (0, 4, 0), (0, 1, 0), size=60)\n")
        self.assertAlmostEqual(float(bounds(drafted['BarFlat'])[1][1]), 5., places=6)
        self.assertEqual(len(partial), 1)
        self.assertEqual((partial[0]['component'], partial[0]['needed_size_mm']), ('BarFlat', 212.))
        self.assertGreater(partial[0]['remaining_mm3'], 1000.)

    def test_the_cutter_grows_with_its_target(self):
        program, drafted, bounds, partial = self.draft(
            self.BAR + "model.plane_cut('BarFlat', bar, (0, 4, 0), (0, 1, 0))\n", {'L': 400})
        # 2 x |(0, 4, 0) - (200, -5, 5)| + 10 = 410.5, rounded up
        self.assertEqual(program['plane_cuts'][0]['size'], 411.)
        self.assertAlmostEqual(float(bounds(drafted['BarFlat'])[1][1]), 4., places=6)
        self.assertEqual(partial, [])

    def test_a_half_space_is_sized_by_the_difference_that_takes_it(self):
        program, drafted, bounds, partial = self.draft(
            "hs = model.half_space('Top', (0, 4, 0), (0, 1, 0))\n" + self.BAR.replace("'Bar'", "'Bar2'") +
            "model.combine('Flat', [bar, hs], operation='difference')\n")
        self.assertEqual(program['plane_cuts'][0]['targets'], ['Bar2'])
        self.assertAlmostEqual(float(bounds(drafted['Flat'])[1][1]), 4., places=6)
        self.assertEqual(partial, [])


class CheckProgressTests(unittest.TestCase):
    """H-07: progress per position, an early answer from a pose that already overlaps, a time budget of the checks."""

    @staticmethod
    def measure(overlap_at=None):
        calls = []

        def measure(position):
            calls.append(position)
            touching = overlap_at is not None and position >= overlap_at
            return {'overlap_mm3': 5. if touching else 0., 'clearance_mm': None if touching else 3.,
                    'pairs': [{'a': 'arm', 'b': 'base', 'overlap_mm3': 5.}] if touching else [],
                    'nearest': {'a': 'arm', 'b': 'base'}}
        return measure, calls

    def test_a_pose_that_overlaps_answers_at_once(self):
        from solidworks_mcp.automation.motion_rules import sweep
        measure, calls = self.measure(overlap_at=0.)
        found = sweep([float(v) for v in range(0, 90, 5)], measure, start_check=True)
        self.assertEqual(calls, [0.])
        self.assertEqual((found['passed'], found['aborted'], found['first_contact']['position']),
                         (False, 'start_in_contact', 0.))

    def test_progress_and_the_deadline(self):
        from solidworks_mcp.automation.motion_rules import sweep
        measure, calls = self.measure()
        seen = []
        found = sweep([0., 10., 20.], measure, progress=lambda done, total: seen.append((done, total)))
        self.assertEqual(seen, [(1, 3), (2, 3), (3, 3)])
        self.assertTrue(found['passed'])
        late = sweep([0., 10., 20.], measure, deadline=0.)            # time.monotonic() is always past 0
        self.assertEqual((late['passed'], late['partial'], late['not_measured']['count']), (False, True, 3))

    def test_the_budget_skips_the_checks_it_does_not_reach(self):
        from solidworks_mcp.automation import assembly_program, build_assembly
        program = {'components': [{'name': 'A'}, {'name': 'B'}],
                   'checks': [{'kind': 'mass'}, {'kind': 'clearance', 'a': 'A', 'b': 'B'}]}
        clock = iter([0., 0., 500., 500.])
        mass = SimpleNamespace(Mass=1.5, Volume=1e-6, CenterOfMass=[0., 0., 0.])
        recorded = []
        automation = SimpleNamespace(_runtime=SimpleNamespace(
            record_progress=lambda stage, **details: recorded.append((stage, details.get('check')))))
        with patch.object(assembly_program.time, 'monotonic', side_effect=lambda: next(clock)), \
                patch('solidworks_mcp.automation.com_utils.typed', side_effect=lambda obj, name: obj), \
                patch('solidworks_mcp.automation.com_utils.com_get',
                      side_effect=lambda obj, name, *a, **k: mass if name == 'CreateMassProperty2' else
                      getattr(obj, name, None)):
            results = assembly_program.native_checks(automation, SimpleNamespace(Extension=None), program,
                                                     {'A': 'A-1', 'B': 'B-1'}, unmeasured=[], budget_sec=180)
        self.assertTrue(results[0]['passed'])
        self.assertEqual((results[1]['skipped'], results[1]['reason'], results[1]['passed']), (True, 'BUDGET', False))
        self.assertEqual(recorded, [('checks', 'mass')])


class FreeAssemblyNodeTests(unittest.TestCase):
    """H-04 p. 1, 2, 4: the mates of a moved component are made again; free components whose mates do not hold go
    back to their start pose once; components away from their start pose are reported (placement_drift)."""

    @staticmethod
    def program(ams_at=(0., 100., 0.)):
        from solidworks_mcp.automation.assembly_transforms import matrix16
        component = lambda name, at, fixed: {'name': name, 'path': f'D:/x/{name}.SLDPRT', 'at': list(at),
                                             'rotate': [], 'fixed': fixed, 'matrix': matrix16(at)}
        side = lambda name, entity='component': {'component': name, 'entity': entity, 'name': entity}
        return {'components': [component('Printer', (0., 0., 0.), True), component('Arms', (0., 50., 0.), False),
                               component('AMS', ams_at, False)],
                'mates': [{'name': 'flip', 'kind': 'angle', 'a': side('Arms', 'plane'), 'b': side('Printer', 'plane'),
                           'value': 90., 'min': 7., 'max': 90.},
                          {'name': 'ams_on_arms', 'kind': 'lock', 'a': side('AMS'), 'b': side('Arms')}],
                'checks': []}

    def test_the_lock_of_a_moved_component_is_made_again(self):
        from solidworks_mcp.automation.assembly_program import plan_edit
        plan = plan_edit(self.program(), self.program(ams_at=(0., 100., 20.)))
        self.assertEqual(plan['move'], ['AMS'])
        self.assertEqual((plan['mates_remove'], plan['mates_add']), (['ams_on_arms'], ['ams_on_arms']))

    def test_free_components_of_a_mate_that_does_not_hold_go_back_to_start(self):
        from solidworks_mcp.automation import assembly_build
        program = self.program()
        moved, rebuilds = [], []
        summary = {'count': 2, 'holding': 1, 'items': [{'name': 'flip', 'holds': False, 'off': 'ANGLE'},
                                                       {'name': 'ams_on_arms', 'holds': True}],
                   'free_components': []}
        doc = SimpleNamespace(EditRebuild3=lambda: rebuilds.append(1) or True)
        with patch.object(assembly_build, '_mates_summary', return_value=summary), \
                patch('solidworks_mcp.automation.build_assembly.set_transform',
                      side_effect=lambda name, at, rotate, doc: moved.append((name, at)) or {'ok': True}), \
                patch.object(assembly_build, 'typed', side_effect=lambda obj, name: obj):
            reset = assembly_build._settle_free(None, doc, program, {'Printer': 'Printer-1', 'Arms': 'Arms-1',
                                                                     'AMS': 'AMS-1'}, {})
        # Printer is fixed: only the free Arms go back to their start pose; one rebuild.
        self.assertEqual(reset, ['Arms'])
        self.assertEqual(moved, [('Arms-1', [0., 50., 0.])])
        self.assertEqual(rebuilds, [1])

    def test_mates_that_hold_change_nothing(self):
        from solidworks_mcp.automation import assembly_build
        with patch.object(assembly_build, '_mates_summary',
                          return_value={'count': 1, 'holding': 1, 'items': [{'name': 'flip', 'holds': True}]}):
            self.assertEqual(assembly_build._settle_free(None, None, self.program(), {}, {}), [])

    def test_placement_drift_names_a_free_component_away_from_its_start(self):
        from solidworks_mcp.automation import assembly_build
        from solidworks_mcp.automation.assembly_transforms import matrix16
        program = self.program()
        turned = matrix16((0., 50., 0.), [['x', -83.]])
        placed = {'Arms-1': turned, 'AMS-1': program['components'][2]['matrix']}
        assembly = SimpleNamespace(GetComponentByName=lambda name: SimpleNamespace(
            Transform2=SimpleNamespace(ArrayData=placed[name])))
        with patch.object(assembly_build, 'typed', side_effect=lambda obj, name: assembly if name == 'IAssemblyDoc'
                          else obj):
            drift = assembly_build._drift(None, program, {'Printer': 'Printer-1', 'Arms': 'Arms-1', 'AMS': 'AMS-1'})
        self.assertEqual([(item['component'], round(item['angle_deg'], 3)) for item in drift], [('Arms', 83.)])


class ExtrudeVolumeJudgeTests(unittest.TestCase):
    """R-02: an extrude variant whose change of volume is the draft's is accepted although one ray disagrees."""

    JOINT = (
        "box = model.prism('Box', [(0, 0), (40, 0), (40, 20), (0, 20)], 30, center=(0, 0, 15), axis='Z')\n"
        "chan = model.prism('Chan', [(-1, 3), (41, 3), (41, 17), (-1, 17)], 27, center=(0, 0, 16.5), axis='Z')\n"
        "win = model.prism('Win', [(15, -1), (25, -1), (25, 4), (15, 4)], 10, center=(0, 0, 15), axis='Z')\n"
        "body = model.combine('Body', [box, chan, win], operation='difference')\n"
        "face = model.plane('Front', origin=(0, 0, 0), normal=(0, -1, 0), x_dir=(1, 0, 0))\n"
        "joint = model.outline('Joint', face, [('line', (1, 14.5), (39, 14.5)), ('line', (39, 14.5), (39, 15.5)),"
        " ('line', (39, 15.5), (1, 15.5)), ('line', (1, 15.5), (1, 14.5))], coords='plane')\n"
        "model.extrude('JointCut', joint, operation='cut', direction=(0, 1, 0), depth=0.5, scope=[body])\n")

    def compiler(self):
        from solidworks_mcp.shape_program import run_program
        return SimpleNamespace(program=run_program(self.JOINT), component='JointCut')

    def test_the_draft_knows_the_change_of_the_joint_cut(self):
        from solidworks_mcp.automation.shape_freeform import draft_volume_delta
        c = self.compiler()
        plan = {'end': {'type': 'blind'}, 'scope': ['Body'], 'operation': 'cut'}
        delta = draft_volume_delta(c, plan, 'JointCut')
        # 38 x 1 x 0.5 mm of wall, less the window (10 mm wide) where there is no material: -14 mm3.
        self.assertAlmostEqual(delta, -14., places=3)
        self.assertIsNone(draft_volume_delta(c, {**plan, 'end': {'type': 'up_to_next'}}, 'JointCut'))

    def attempt(self, native_delta, draft_delta):
        from solidworks_mcp.automation import shape_freeform as freeform
        c = SimpleNamespace(a=None, doc=SimpleNamespace(ClearSelection2=lambda flag: None), component='JointCut',
                            stage='native_extrude', bodies=lambda: [SimpleNamespace(Name='Body')])
        plan = {'operation': 'cut', 'end': {'type': 'blind'}, 'draft': None, 'scope': ['Body'],
                'interior': (20., 0., 15.), 'direction': (0., 1., 0.)}
        with patch('solidworks_mcp.automation.extrude_checked.build', return_value='feature'), \
                patch('solidworks_mcp.automation.script_helpers.error_code', return_value=(0, False)), \
                patch.object(freeform, 'mass', return_value=(1000. + native_delta, (20., -1., 15.))), \
                patch.object(freeform, '_measure_end', return_value=14.), \
                patch.object(freeform, 'draft_volume_delta', return_value=draft_delta):
            return freeform._attempt(c, plan, None, {}, {}, [], (1000., (20., 9., 15.)), set(), .5)

    def test_a_ray_over_the_window_no_longer_rejects_the_right_variant(self):
        _, record, _ = self.attempt(-14.05, -14.)
        self.assertTrue(record.get('ok'), record)
        self.assertEqual((record['end_check'], record['ray_reason'], record['end_mm']),
                         ('draft_volume', 'END_MISMATCH', 14.))

    def test_another_volume_is_still_a_mismatch(self):
        _, record, _ = self.attempt(-30., -14.)
        self.assertEqual(record['reason'], 'END_MISMATCH')
        self.assertEqual(record['draft_volume_delta_mm3'], -14.)


class PatchWithParametersTests(unittest.TestCase):
    """H-14: analyze with patch and parameters drafts the patched program at the requested values."""

    SOURCE = ("EXT = model.parameter('Extension', 55)\n"
              "D = EXT - 55\n"
              "arm = model.prism('Arm', [(0, 0), (EXT, 0), (EXT, 40), (0, 40)], 20, axis='Z')\n")
    PATCH = [{'old': "axis='Z')\n", 'new': "axis='Z')\nwin = model.rounded_prism('Window', D - 10.0, 30.0, 40.0, 4.0, "
                                            "center=(55 + D / 2, 20, 0), axis='Z')\n"}]

    def test_a_patch_valid_only_at_the_requested_value(self):
        from solidworks_mcp.automation.shape_service import edited_program
        from solidworks_mcp.shape_program import ProgramError, run_program
        record = {'source': self.SOURCE, 'program': run_program(self.SOURCE)}
        current = {'Extension': 55.}
        with self.assertRaises(ProgramError):
            run_program(self.SOURCE + self.PATCH[0]['new'].split('\n', 1)[1])     # at the default 55: negative
        _, program, _ = edited_program(record, None, self.PATCH, {'Extension': 100}, lambda: current)
        self.assertEqual(program['parameters']['Extension']['value'], 100.)
        window = next(node for node in program['nodes'] if node['id'] == 'Window')
        self.assertEqual(window['geometry']['width'], 35.)

    def test_the_analyze_answer_names_the_values_applied(self):
        from solidworks_mcp.automation import shape_service
        from solidworks_mcp.shape_program import run_program
        record = {'source': self.SOURCE, 'program': run_program(self.SOURCE)}
        service = SimpleNamespace(_sidecar_record=lambda path: record, _draft=lambda *a: ({}, []),
                                  _result=lambda ok, message, data=None: {'success': ok, 'data': data})
        with patch.object(shape_service, 'prepare_reconcile', return_value=({}, None, None)), \
                patch.object(shape_service, 'edit_plan', return_value={}):
            answer = shape_service.ShapeProgramOperations._plan_shape_edit(service, None, {'Extension': 100},
                                                                             'D:/x/Arm.SLDPRT', self.PATCH)
        self.assertEqual(answer['data']['parameters_applied'], {'Extension': 100.})


class EditOverheadTests(unittest.TestCase):
    """R-04: an edit repaints and checks the bodies it changed; the costliest stage around the native change is named."""

    def test_the_costliest_stage_is_named_when_it_dominates(self):
        from solidworks_mcp.automation.shape_service import overhead_hint
        timings = {'preflight': 17500, 'native_update': 5000, 'appearance': 25600, 'readback': 18400,
                   'checks': 16300, 'total': 108000}
        hint = overhead_hint(timings)
        self.assertEqual((hint['stage'], hint['native_ms']), ('appearance', 5000))
        self.assertIsNone(overhead_hint({'native_update': 90000, 'checks': 5000}))
        self.assertIsNone(overhead_hint({'delete': 30000, 'native_update': 20000, 'checks': 15000}))
        self.assertIsNone(overhead_hint({'preflight': 3000, 'native_update': 1000}))     # short edits say nothing

    def test_only_the_changed_bodies_are_repainted(self):
        from solidworks_mcp.automation.shape_service import paint_scope
        components = {f'B{i}': {'bodies': [f'B{i}']} for i in range(10)}
        before = {'nodes': [{'id': f'B{i}', 'kind': 'prism', 'geometry': {'depth': 1.}} for i in range(10)]}
        after = copy.deepcopy(before)
        after['nodes'][3]['geometry']['depth'] = 2.
        working = {'program': after, 'native': {'components': components}}
        self.assertEqual(paint_scope(before, after, working), ['B3'])
        for node in after['nodes']:
            node['geometry']['depth'] = 3.
        self.assertIsNone(paint_scope(before, after, working))                 # most of the part: every face


class SmallAnswersTests(unittest.TestCase):
    """H-22 and H-23: an assembly with a program is editable; errors name the component, the count, the parameter and
    the line, with the way around the limit."""

    def test_a_parameter_out_of_the_native_domain_is_named_with_its_line(self):
        from solidworks_mcp.shape_equations import plan_recipes
        from solidworks_mcp.shape_program import ProgramError, run_program
        program = run_program("W = model.parameter('W', 20)\nG = model.parameter('Gap', -2)\n"
                              "model.prism('A', [(0, 0), (W, 0), (W, 5), (0, 5)], 3, axis='Z')\n")
        with self.assertRaises(ProgramError) as caught:
            plan_recipes(program, {name: f'D{i}@S' for i, name in enumerate(program['parameters'])})
        self.assertEqual((caught.exception.details['parameter'], caught.exception.details['line']), ('Gap', 2))
        self.assertIn('Gap = -2', str(caught.exception))

    def test_limits_of_constructors_name_the_count_and_the_way_around(self):
        from solidworks_mcp.error_actions import recovery_actions
        from solidworks_mcp.shape_program import ProgramError, run_program
        points = ', '.join(f'({i}, 0, 0)' for i in range(70))
        with self.assertRaises(ProgramError) as caught:
            run_program(f"model.tube('Pipe', [{points}], 2)\n")
        details = caught.exception.details
        self.assertEqual((details['component'], details['points']), ('Pipe', 70))
        self.assertIn('2-64', recovery_actions('INVALID_PATH', 'execute_model_code', {}, details)[0]['why'])
        outline = ', '.join(f'({i}, {i % 2})' for i in range(70))
        with self.assertRaises(ProgramError) as caught:
            run_program(f"model.prism('Comb', [{outline}], 2, axis='Z')\n")
        why = recovery_actions('INVALID_PROFILE', 'execute_model_code', {}, caught.exception.details)[0]['why']
        self.assertIn('model.outline', why)

    def test_rays_with_a_filled_in_draft_source_are_native(self):
        from solidworks_mcp import server
        self.assertFalse(server._is_com_free('probe_model', {'mode': 'rays', 'source': 'draft',
                                                             'document_path': 'D:/x/a.SLDPRT'}))
        self.assertTrue(server._is_com_free('probe_model', {'mode': 'sections', 'source': 'draft', 'code': 'x'}))

    def test_a_revision_request_with_the_defaults_a_bridge_fills_in(self):
        """H-23: the Claude desktop bridge fills include_source=false and source_path='' (refused up to rc5x)."""
        from solidworks_mcp.tool_registry import dispatch_new_tool
        automation = SimpleNamespace(model_revision=lambda document_path=None: {'success': True, 'data': {}},
                                     _error=lambda *a, **k: {'success': False},
                                     get_model_context=lambda **k: None)
        answer = dispatch_new_tool(automation, 'get_model_context', {
            'detail': 'revision', 'document_path': 'D:/x/a.SLDPRT', 'include_source': False, 'source_path': '',
            'check_edit_compatibility': False})
        self.assertTrue(answer['success'], answer)

    def test_a_joint_away_from_its_start_pose_is_named(self):
        """H-11: a motion check names moving components that stand away from the start pose of the program."""
        from solidworks_mcp.automation.assembly_program import joint_away
        from solidworks_mcp.automation.assembly_transforms import matrix16
        program = {'components': [{'name': 'arm', 'matrix': matrix16((0., 50., 0.))}]}
        turned = SimpleNamespace(Transform2=SimpleNamespace(ArrayData=matrix16((0., 50., 0.), [['x', -83.]])))
        at_start = SimpleNamespace(Transform2=SimpleNamespace(ArrayData=matrix16((0., 50., 0.))))
        self.assertEqual(joint_away(program, {'moving': ['arm']}, {}, [at_start]), [])
        away = joint_away(program, {'moving': ['arm']}, {}, [turned])
        self.assertEqual((away[0]['component'], round(away[0]['angle_deg'], 3)), ('arm', 83.))

    def test_an_assembly_with_a_program_record_is_editable(self):
        from solidworks_mcp.automation.shape_service import assembly_editable
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'Set.SLDASM'
            self.assertEqual(assembly_editable(str(path))['document_editable'], False)
            path.with_suffix('.shape.json').write_text('{"schema": 1, "source": "asm = assembly(\'Set\')"}',
                                                       encoding='utf-8')
            with patch('solidworks_mcp.automation.assembly_program.SCHEMA', 1):
                self.assertEqual(assembly_editable(str(path)), {'document_editable': True,
                                                                'document_editable_meaning': 'assembly_program'})



def cube_triangles(size=10., at=(0., 0., 0.)):
    import numpy as np
    v = np.array([(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0), (0, 0, 1), (1, 0, 1), (1, 1, 1), (0, 1, 1)], float)
    faces = [(0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7), (0, 1, 5), (0, 5, 4), (3, 7, 6), (3, 6, 2), (0, 4, 7),
             (0, 7, 3), (1, 2, 6), (1, 6, 5)]
    return v[np.array(faces)] * size + np.asarray(at, float)


class MeshImportTests(unittest.TestCase):
    """H-09: a mesh is cleaned before SolidWorks opens it; the arguments are checked before any SolidWorks call."""

    def test_a_broken_mesh_is_cleaned(self):
        import numpy as np
        from solidworks_mcp.automation.mesh_import import clean_triangles
        tri = cube_triangles()
        broken = np.concatenate([tri, tri[:1], tri[:1, [0, 1, 0]]])
        broken[3] = broken[3][::-1]
        clean, report = clean_triangles(broken)
        self.assertEqual((report['facets_in'], report['facets_out'], report['facets_reoriented'],
                          report['duplicates_removed'], report['degenerate_removed']), (14, 12, 1, 1, 1))
        self.assertTrue(report['watertight'])
        self.assertAlmostEqual(report['volume_mm3'], 1000., places=6)
        self.assertEqual(len(clean), 12)

    def test_the_arguments(self):
        from solidworks_mcp.automation.mesh_import import check_mesh_source
        from solidworks_mcp.shape_program import ProgramError
        with tempfile.TemporaryDirectory() as folder:
            stl = Path(folder) / 'a.stl'
            stl.write_bytes(b'x' * 100)
            self.assertEqual(check_mesh_source(str(stl), 'graphics', 'mm')[1], 'stl')
            for args, code in (((str(stl), 'brep', 'mm'), 'INVALID_ARGUMENT'), ((str(stl), 'solid', 'yard'),
                                                                                  'INVALID_ARGUMENT'),
                               (('a.stl', 'graphics', 'mm'), 'INVALID_PATH'),
                               ((str(Path(folder) / 'b.stl'), 'graphics', 'mm'), 'FILE_NOT_FOUND')):
                with self.assertRaises(ProgramError) as caught:
                    check_mesh_source(*args)
                self.assertEqual(caught.exception.code, code, args)

    def test_import_file_routes_a_mesh_and_refuses_crossed_arguments(self):
        from solidworks_mcp.automation import SolidWorksAutomation
        sw = SolidWorksAutomation()
        self.assertEqual(sw.import_file('D:/x/a.stl', interconnect=True)['error_name'], 'INVALID_ARGUMENT')
        self.assertEqual(sw.import_file('D:/x/a.step', body='solid')['error_name'], 'INVALID_ARGUMENT')


class MeshChecksTests(unittest.TestCase):
    """H-08: a component imported as graphics is measured by its mesh (manifold3d), never passed unmeasured."""

    def item(self, name, triangles):
        from solidworks_mcp.automation.mesh_pairs import MeshItem
        return MeshItem(name, triangles)

    def test_overlap_and_gap_of_closed_meshes(self):
        from solidworks_mcp.automation.mesh_pairs import pair_evidence
        base = self.item('base', cube_triangles(40., (-20., -20., -20.)))
        into = self.item('into', cube_triangles(10., (15., 15., -5.)))
        near = self.item('near', cube_triangles(10., (25., 0., -5.)))
        overlap = pair_evidence(into, base)
        self.assertEqual(overlap['relation'], 'OVERLAP')
        self.assertAlmostEqual(overlap['intersection_volume_mm3'], 250., places=3)
        self.assertEqual(overlap['intersection_box_mm'], [15., 15., -5., 20., 20., 5.])
        gap = pair_evidence(near, base, 1.)
        self.assertEqual(gap['relation'], 'SEPARATED')
        self.assertAlmostEqual(gap['clearance_mm'], 5., places=4)

    def test_an_open_mesh_touching_is_unknown_never_passed(self):
        from solidworks_mcp.automation.mesh_pairs import pair_evidence
        open_mesh = self.item('shell', cube_triangles(10., (15., 15., -5.))[:-2])
        self.assertFalse(open_mesh.closed)
        touching = pair_evidence(open_mesh, self.item('base', cube_triangles(40., (-20., -20., -20.))))
        self.assertEqual(touching['relation'], 'UNKNOWN')
        apart = pair_evidence(self.item('shell', cube_triangles(10., (25., 0., -5.))[:-2]),
                              self.item('base', cube_triangles(40., (-20., -20., -20.))))
        self.assertEqual(apart['relation'], 'SEPARATED')
        self.assertAlmostEqual(apart['clearance_mm'], 5., places=4)

    def test_a_moved_item_follows_the_joint(self):
        from solidworks_mcp.automation.motion_rules import motion_array
        moved = self.item('arm', cube_triangles(10.)).moved(motion_array('slide', (0, 0, 0), (1, 0, 0), 30.))
        self.assertEqual([round(v, 6) for v in moved.box], [30., 0., 0., 40., 10., 10.])
        self.assertAlmostEqual(moved.solid.volume(), 1000., places=3)

    def test_a_graphics_component_with_a_mesh_fails_nothing(self):
        from solidworks_mcp.automation.build_assembly import failing_unmeasured, unmeasured_components
        with tempfile.TemporaryDirectory() as folder:
            part = Path(folder) / 'module.SLDPRT'
            part.write_bytes(b'x')
            part.with_suffix('.mesh.stl').write_bytes(b'x')
            mesh = FakeComponent('module-1', part_bodies=[7])
            mesh.GetPathName = lambda: str(part)
            bare = FakeComponent('bare-1', part_bodies=[7])
            bare.GetPathName = lambda: str(Path(folder) / 'bare.SLDPRT')
            with patch('solidworks_mcp.automation.build_assembly.typed', side_effect=lambda obj, name: obj):
                found = unmeasured_components(None, None, items=[mesh, bare])
        self.assertEqual(found[0]['mesh'], str(part.with_suffix('.mesh.stl')))
        self.assertNotIn('mesh', found[1])
        self.assertEqual([item['component'] for item in failing_unmeasured(found)], ['bare-1'])

    def test_the_program_binds_a_mesh(self):
        from solidworks_mcp.automation.assembly_program import program_meshes, resolve, run_assembly_program
        code = ("asm = assembly('Bound')\n"
                "a = asm.part('Base', 'base.SLDPRT', fixed=True)\n"
                "m = asm.part('Module', 'module.SLDPRT', at=(0, 50, 0), fixed=True, mesh='module.stl')\n")
        with tempfile.TemporaryDirectory() as folder:
            for name in ('base.SLDPRT', 'module.SLDPRT', 'module.stl'):
                (Path(folder) / name).write_bytes(b'x')
            program = run_assembly_program(code, folder=folder)
            resolve(program, folder)
        self.assertEqual(program_meshes(program, {'Base': 'base-1', 'Module': 'module-1'}),
                         {'module-1': str(Path(folder) / 'module.stl')})


class ReplaceCreateTests(unittest.TestCase):
    """H-10: create with replace=true over a part a shape program made; the old part waits in its edit history."""

    def setUp(self):
        import json
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.part = Path(self.temp.name) / 'block.SLDPRT'
        self.part.write_bytes(b'old part')
        self.record = {'program': {'components': {'Block': {}}}, 'revision': 'r1'}
        self.part.with_suffix('.shape.json').write_text(json.dumps(self.record), encoding='utf-8')
        self.doc = FakeDoc(self.part)
        self.app = FakeApp([self.doc], self.doc)
        self.service = SimpleNamespace(
            app=self.app, _get_doc_path=lambda doc: doc.GetPathName, _get_doc_title=lambda doc: doc.GetTitle,
            open_document_at=lambda path: self.app.GetOpenDocumentByName(path))

    def park(self):
        from solidworks_mcp.automation.shape_service import ShapeProgramOperations
        return ShapeProgramOperations._park_for_replace(self.service, self.part)

    def test_the_old_part_goes_into_its_history_and_its_document_closes(self):
        from solidworks_mcp.automation.shape_service import history_entries
        parked = self.park()
        self.assertTrue(parked['closed'])
        self.assertEqual(self.app.closed, [str(self.part)])
        self.assertFalse(self.part.exists())
        self.assertFalse(self.part.with_suffix('.shape.json').exists())
        entries = history_entries(self.part)
        self.assertEqual([str(entry) for entry in entries], [parked['history']])
        self.assertEqual(entries[0].read_bytes(), b'old part')
        self.assertNotIn('previous_revision', parked)
        self.assertEqual(len(parked['previous_sha256']), 64)

    def test_a_failed_create_puts_the_old_part_back(self):
        from solidworks_mcp.automation.shape_service import history_entries, unpark_replaced
        parked = self.park()
        self.assertTrue(unpark_replaced(self.part, parked))
        self.assertEqual(self.part.read_bytes(), b'old part')
        self.assertIn('program', self.part.with_suffix('.shape.json').read_text(encoding='utf-8'))
        self.assertEqual(history_entries(self.part), [])

    def test_unsaved_changes_or_a_part_not_made_by_a_program_are_refused(self):
        from solidworks_mcp.shape_program import ProgramError
        self.doc.GetSaveFlag = True
        with self.assertRaises(ProgramError) as caught:
            self.park()
        self.assertEqual(caught.exception.code, 'DOCUMENT_DIRTY')
        self.assertTrue(self.part.exists())
        self.part.with_suffix('.shape.json').unlink()
        with self.assertRaises(ProgramError) as caught:
            self.park()
        self.assertEqual(caught.exception.code, 'REPLACE_REFUSED')

    def test_replace_is_for_create_and_lets_the_receipt_pass(self):
        from solidworks_mcp import server
        answer = server.sw_automation.execute_model_code(code="model.dome('D', 5, 5)", mode='edit',
                                                         document_path=str(self.part), replace=True)
        self.assertFalse(answer['success'])
        self.assertEqual(answer.get('error_name'), 'INVALID_ARGUMENT')
        # An assembly program takes it too (tests/test_history_2026_12_27.py).
        assembly = server.sw_automation.execute_model_code(code="asm = assembly('A')", mode='analyze', replace=True,
                                                           output_path=str(self.part.with_suffix('.SLDASM')))
        self.assertEqual(assembly.get('error_name'), 'INVALID_ARGUMENT')
        from solidworks_mcp.error_actions import recovery_actions
        actions = recovery_actions('OUTPUT_EXISTS', 'execute_model_code', {}, {})
        self.assertIn('replace=true', actions[0]['why'])


class BodyPairsTests(unittest.TestCase):
    """R-05: an overlap of components names its pairs of bodies; internal pairs on request."""

    def test_internal_pairs_of_a_multibody_component(self):
        from solidworks_mcp.automation import build_assembly
        copies = {'crane-1': [('Base', 'base'), ('Turret', 'turret'), ('Boom', 'boom')], 'block-1': [('Block', 'b')]}
        found = {('turret', 'boom'): {'relation': 'OVERLAP', 'intersection_volume_mm3': 96.,
                                      'intersection_box_mm': [0, 16, -2, 6, 20, 2]},
                 ('base', 'turret'): {'relation': 'CONTACT_OR_NEAR', 'clearance_mm': 0.},
                 ('base', 'boom'): {'relation': 'SEPARATED', 'clearance_mm': 6.}}
        with patch.object(build_assembly, '_box', side_effect=lambda bodies: [0, 0, 0, 1, 1, 1]), \
                patch('solidworks_mcp.automation.body_relations.measure_pair',
                      side_effect=lambda doc, a, b, options: found[(a, b)]):
            inside = build_assembly._internal_pairs(None, copies, .1)
        self.assertEqual(inside['checked'], 3)
        self.assertEqual(inside['overlaps'], [{'component': 'crane-1', 'a_body': 'Turret', 'b_body': 'Boom',
                                               'volume_mm3': 96., 'box_mm': [0, 16, -2, 6, 20, 2]}])
        self.assertEqual(inside['too_close'], [{'component': 'crane-1', 'a_body': 'Base', 'b_body': 'Turret',
                                                'clearance_mm': 0., 'contact': True}])

    def test_the_program_check_and_the_inspection_take_internal(self):
        from solidworks_mcp.automation.assembly_program import run_assembly_program
        from solidworks_mcp.automation.body_relations import validate_interference
        from solidworks_mcp.shape_program import ProgramError
        program = run_assembly_program("asm = assembly('A')\na = asm.part('a', 'a.SLDPRT', fixed=True)\n"
                                       "asm.check.no_interference(internal=True)\n")
        self.assertTrue(program['checks'][0]['internal'])
        with self.assertRaises(ProgramError):
            run_assembly_program("asm = assembly('A')\nasm.check.no_interference(internal='yes')\n")
        self.assertTrue(validate_interference({'include_internal': True})['include_internal'])
        with self.assertRaises(ProgramError):
            validate_interference({'include_internal': 1})


class PartMotionTests(unittest.TestCase):
    """R-06: joints of bodies inside one part, a child riding on its parent."""

    def options(self, **extra):
        from solidworks_mcp.automation.part_motion import part_motion_options
        return part_motion_options({'joints': [
            {'name': 'yaw', 'bodies': ['Turret'], 'axis': {'port': 'Pin1'}, 'angles': [0, 90]},
            {'name': 'pitch', 'parent': 'yaw', 'bodies': 'Boom', 'axis': {'point': [0, 18, 0], 'direction': [0, 0, 2]},
             'travel' if extra.pop('slide', False) else 'angles': [0, -10]}], **extra})

    def test_joints_are_checked_before_any_read(self):
        from solidworks_mcp.automation.assembly_inspection import motion_options
        from solidworks_mcp.shape_program import ProgramError
        found = motion_options({'joints': [{'name': 'yaw', 'bodies': ['T'], 'axis': {'feature': 'Axis1'},
                                            'angles': [0, 15]}], 'pose': {'yaw': 30}})
        self.assertEqual(found['joints'][0]['axis'], ('feature', 'Axis1'))
        self.assertEqual(found['pose'], {'yaw': 30.})
        self.assertEqual(self.options()['joints'][1]['bodies'], ['Boom'])
        for wrong in ({'joints': [{'name': 'a', 'bodies': ['T'], 'axis': {'port': 'P'}, 'angles': [0],
                                   'parent': 'b'}]},
                      {'joints': [{'name': 'a', 'bodies': ['T'], 'axis': {'port': 'P'}, 'angles': [0]},
                                  {'name': 'b', 'bodies': ['T'], 'axis': {'port': 'P'}, 'angles': [0]}]},
                      {'joints': [{'name': 'a', 'bodies': ['T'], 'axis': {'port': 'P'}, 'angles': [0]}],
                       'moving': ['x']},
                      {'joints': [{'name': 'a', 'bodies': ['T'], 'axis': {'port': 'P'}}]},
                      {'joints': [{'name': 'a', 'bodies': ['T'], 'axis': {'port': 'P'}, 'angles': [0]}],
                       'pose': {'b': 1}}):
            with self.assertRaises(ProgramError, msg=str(wrong)):
                motion_options(wrong)

    def test_a_child_axis_rides_on_its_parent(self):
        from solidworks_mcp.automation.part_motion import _moved_axis, _placements, _subtree
        options = self.options()
        axes = {'yaw': ([0., 10., 0.], [0., 1., 0.]), 'pitch': ([0., 18., 0.], [0., 0., 1.])}
        placed = _placements(options['joints'], axes, {'yaw': 90.})
        point, direction = _moved_axis(placed['yaw'], *axes['pitch'])
        self.assertEqual([round(v, 9) for v in point], [0., 18., 0.])
        self.assertEqual([round(v, 9) + 0. for v in direction], [1., 0., 0.])
        self.assertEqual(_subtree(options['joints'], 'yaw'), {'yaw', 'pitch'})
        self.assertEqual(_subtree(options['joints'], 'pitch'), {'pitch'})

    def test_an_assembly_motion_on_a_part_names_the_joints(self):
        from solidworks_mcp.automation import model_inspection
        from solidworks_mcp.shape_program import ProgramError
        with patch.object(model_inspection, 'require_target', return_value=(object(), None, 'r1')), \
                patch('solidworks_mcp.automation.assembly_reading.is_assembly', return_value=False):
            with self.assertRaises(ProgramError) as caught:
                model_inspection.inspect_model(None, 'C:/a.SLDPRT', 'current', motion={
                    'moving': ['arm-1'], 'axis': {'point': [0, 0, 0], 'direction': [0, 0, 1]}, 'angles': [0]})
        self.assertEqual(caught.exception.code, 'ASSEMBLY_REQUIRED')
        self.assertIn('joints', str(caught.exception))


class CompareAssemblyTests(unittest.TestCase):
    """R-07: an assembly, or a part with documents, is compared with a reference as one model."""

    def meshes(self):
        import numpy as np
        mesh = lambda at: {'triangles': cube_triangles(10., at), 'normals': np.zeros((12, 3, 3)),
                           'faces': np.arange(12)}
        return {'crane-1:Base': mesh((0., 0., 0.)), 'crane-1:Boom': mesh((10., 0., 0.)),
                'block-1:Block': mesh((30., 0., 0.))}

    def test_labelled_bodies_make_one_model(self):
        from solidworks_mcp.automation.mesh_reference import assembled, label_boxes
        from solidworks_mcp.shape_program import ProgramError
        model = assembled(self.meshes())
        self.assertEqual(model['bodies'], ['block-1:Block', 'crane-1:Base', 'crane-1:Boom'])
        self.assertEqual(len(model['triangles']), 36)
        self.assertTrue(model['labelled'])
        boxes = label_boxes(model)
        self.assertEqual(boxes['crane-1']['box'], ([0., 0., 0.], [20., 10., 10.]))
        self.assertEqual(assembled(self.meshes(), ['crane-1:Boom'])['bodies'], ['crane-1:Boom'])
        with self.assertRaises(ProgramError) as caught:
            assembled(self.meshes(), ['Boom'])
        self.assertEqual(caught.exception.code, 'UNKNOWN_BODY')

    def test_documents_of_the_same_file_name_are_refused(self):
        from solidworks_mcp.automation.native_mesh import documents_meshes
        from solidworks_mcp.shape_program import ProgramError
        with self.assertRaises(ProgramError) as caught:
            documents_meshes(None, ['C:/a/part.SLDPRT', 'C:/b/part.SLDPRT'])
        self.assertEqual(caught.exception.code, 'INVALID_ARGUMENT')

    def test_the_tools_take_an_assembly_and_documents(self):
        from solidworks_mcp.automation.assembly_support import support
        from solidworks_mcp.shape_tools import SHAPE_TOOLS
        self.assertEqual(support('compare_mesh'), 'works')
        self.assertEqual(support('compare_reference'), 'works')
        for name in ('compare_mesh', 'compare_reference'):
            tool = next(item for item in SHAPE_TOOLS if item.name == name)
            self.assertIn('documents', tool.inputSchema['properties'])
        from solidworks_mcp import server
        answer = server.sw_automation.compare_reference(image_path='C:/ref.png', code='x', documents=['C:/b.SLDPRT'])
        self.assertFalse(answer['success'])
        self.assertIn('documents', answer['message'])


if __name__ == '__main__':
    unittest.main()
