"""Files of the same name in two folders (28.12.2026; automation/same_name.py), COM-free.

The live counterpart is tests/live_same_name.py.
"""
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ['SOLIDWORKS_MCP_AUTO_RESTART_ABOVE_GB'] = 'off'

from solidworks_mcp.automation import SolidWorksAutomation, assembly_build, assembly_program, assembly_replace  # noqa: E402
from solidworks_mcp.automation import assembly_reading, build_assembly, same_name  # noqa: E402
from solidworks_mcp.error_actions import recovery_actions  # noqa: E402
from solidworks_mcp.shape_program import ProgramError  # noqa: E402

CODE = "asm = assembly('Unit')\na = asm.part('body', '{file}', fixed=True)\n"


class Doc:
    """An open document as dynamic COM shows it; an assembly has the components that hold its parts."""

    def __init__(self, path, visible=True, dirty=False, parts=()):
        self.GetPathName, self.GetTitle, self.Visible, self.GetSaveFlag = str(path), Path(path).name, visible, dirty
        self.GetType = 2 if str(path).lower().endswith('.sldasm') else 1
        self.parts = [SimpleNamespace(GetPathName=part.GetPathName, GetModelDoc2=part) for part in parts]

    def GetComponents(self, top):
        return self.parts


class Case(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name).resolve()
        self.app = SimpleNamespace(documents=[], opened=[], closed=[], RevisionNumber='34.2.1', ActiveDoc=None)
        self.sw = SolidWorksAutomation()
        self.sw._connected, self.sw._sw_app = True, self.app
        self.app.GetOpenDocumentByName = lambda path: next((doc for doc in self.app.documents
                                                            if doc.GetPathName.lower() == path.lower()), None)
        self.open()
        plain = lambda obj, interface: obj
        for module in ('documents', 'same_name', 'held_replacement', 'shape_observation'):
            started = patch(f'solidworks_mcp.automation.{module}.typed', side_effect=plain)
            started.start()
            self.addCleanup(started.stop)

    def open(self, *docs):
        self.app.documents = list(docs)
        self.app.GetDocuments = self.app.documents
        self.app.ActiveDoc = docs[0] if docs else None
        return docs

    def file(self, *names):
        path = self.folder.joinpath(*names)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'fixture')
        return path

    def assembly(self, folder, *files, name='Unit'):
        """A saved assembly with the record of its program: components of files, relative to it."""
        path = self.file(folder, f'{name}.SLDASM')
        components = [{'name': f'c{k}', 'file': file, 'path': str((path.parent / file).resolve())}
                      for k, file in enumerate(files)]
        path.with_suffix('.shape.json').write_text(json.dumps({
            'schema': assembly_program.SCHEMA, 'source': CODE.format(file=files[0]), 'names': {'body': 'Part-1'},
            'program': {'name': name, 'components': components}}), encoding='utf-8')
        return path

    def refused(self, code, call, *args, **kwargs):
        with self.assertRaises(ProgramError) as caught:
            call(*args, **kwargs)
        self.assertEqual(caught.exception.code, code, caught.exception)
        return caught.exception


class RulesTests(Case):
    def test_an_open_document_of_another_folder_takes_the_name(self):
        own, other = self.file('B', 'Part.SLDPRT'), self.file('A', 'Part.SLDPRT')
        self.open(Doc(other), Doc(''), Doc(self.file('A', 'Else.SLDPRT')))
        self.assertEqual(same_name.taken(self.sw, [str(own)]), [{'file': 'Part.SLDPRT', 'wanted': str(own), 'open': str(other)}])
        self.assertEqual(same_name.taken(self.sw, [str(other)]), [])
        self.assertEqual(same_name.taken(self.sw, [str(other).upper()]), [])                # one file, spelled otherwise
        self.assertEqual(same_name.taken(self.sw, []), [])

    def test_a_file_that_is_in_memory_itself_is_found(self):
        own, other = self.file('B', 'Part.SLDPRT'), self.file('A', 'Part.SLDPRT')
        self.open(Doc(other), Doc(own, visible=False))
        self.assertEqual(same_name.taken(self.sw, [str(own)]), [])
        # An edit that closes the assembly unloads it, and what leaves with the assembly takes no name.
        self.assertEqual(len(same_name.taken(self.sw, [str(own)], reopened=True)), 1)
        self.assertEqual(same_name.taken(self.sw, [str(own)], reopened=True, leaving=[str(other)]), [])

    def test_the_files_an_assembly_needs(self):
        for name in ('Parts/Arm.SLDPRT', 'Sub/Pin.SLDPRT'):
            self.file('B', *name.split('/'))
        sub = self.assembly('B/Sub', 'Pin.SLDPRT', name='Inner')
        path = self.assembly('B', 'Parts/Arm.SLDPRT', 'Sub/Inner.SLDASM', 'Parts/Gone.SLDPRT')
        needed = [str(self.folder / 'B' / 'Parts' / 'Arm.SLDPRT'), str(sub), str(self.folder / 'B' / 'Sub' / 'Pin.SLDPRT')]
        self.assertEqual(same_name.needed(path), needed)
        # A project that moved: the files beside the assembly, not those of the stored paths.
        moved = self.folder / 'Moved'
        (self.folder / 'B').rename(moved)
        self.assertEqual(same_name.needed(moved / 'Unit.SLDASM'), [name.replace(f'{os.sep}B{os.sep}', f'{os.sep}Moved{os.sep}')
                                                                    for name in needed])
        self.assertEqual(same_name.needed(self.file('Hand.SLDASM')), [])
        # An earlier state is read for the folder of the assembly.
        state = self.assembly('Moved/.solidworks-mcp-history/Unit', 'Sub/Pin.SLDPRT', name='00000001')
        self.assertEqual(same_name.needed(moved / 'Unit.SLDASM', state=state), [str(moved / 'Sub' / 'Pin.SLDPRT')])

    def test_two_files_of_one_name_cannot_stand_in_one_assembly(self):
        first, second = self.file('B', 'v1', 'Part.SLDPRT'), self.file('B', 'v2', 'Part.SLDPRT')
        same_name.refuse_twins([str(first), str(first).upper(), str(self.file('B', 'Else.SLDPRT'))])
        found = self.refused('FILE_NAME_TWICE', same_name.refuse_twins, [str(first), str(second)])
        self.assertEqual(found.details['files'], [str(first), str(second)])
        code = CODE.format(file='v1/Part.SLDPRT') + "b = asm.part('other', 'v2/Part.SLDPRT', at=(50, 0, 0))\n"
        self.refused('FILE_NAME_TWICE', assembly_build.execute_assembly_program, self.sw, code, 'analyze',
                     output_path=str(self.folder / 'B' / 'Unit.SLDASM'))

    def test_the_documents_to_close(self):
        other = Doc(self.file('A', 'Part.SLDPRT'), visible=False)
        whole = Doc(self.file('A', 'Whole.SLDASM'), dirty=True, parts=[other])
        self.open(whole, other)
        found = [{'file': 'Part.SLDPRT', 'wanted': 'B', 'open': other.GetPathName}]
        # A part without a window is closed with the assembly that holds it.
        self.assertEqual(same_name.to_close(self.sw, found), [{'document_path': whole.GetPathName, 'unsaved': True}])
        other.Visible = True
        self.assertEqual([item['document_path'] for item in same_name.to_close(self.sw, found)],
                         [other.GetPathName, whole.GetPathName])


class AssemblyTests(Case):
    def test_create_is_refused_before_anything_is_written(self):
        own, other = self.file('B', 'Part.SLDPRT'), self.file('A', 'Part.SLDPRT')
        self.open(Doc(other))
        for file, target in (('Part.SLDPRT', self.folder / 'B' / 'Unit.SLDASM'),
                             ('../B/Part.SLDPRT', self.folder / 'New' / 'Unit.SLDASM')):
            found = self.refused('DOCUMENT_NAME_TAKEN', assembly_build.execute_assembly_program, self.sw,
                                 CODE.format(file=file), 'create', output_path=str(target))
            self.assertEqual(found.details['documents'], [{'file': 'Part.SLDPRT', 'wanted': str(own), 'open': str(other)}])
            self.assertEqual(found.details['close'], [{'document_path': str(other), 'unsaved': False}])
            self.assertFalse(target.exists())
        self.assertFalse((self.folder / 'New').exists())

    def test_a_failure_says_whether_the_native_work_began(self):
        target = str(self.folder / 'B' / 'Unit.SLDASM')
        other = self.file('A', 'Part.SLDPRT')
        self.file('B', 'Part.SLDPRT')
        begun = []
        with patch.object(assembly_build, '_create_assembly', side_effect=ProgramError('MATE_FAILED', 'x')):
            for docs in ((Doc(other),), ()):
                self.open(*docs)
                answer = self.sw.execute_model_code(mode='create', code=CODE.format(file='Part.SLDPRT'), output_path=target)
                error = answer['data']['error']
                begun.append((error['code'], error['details']['native_mutation_started'], error['details']['phase']))
        self.assertEqual(begun, [('DOCUMENT_NAME_TAKEN', False, 'preflight'), ('MATE_FAILED', True, 'create')])

    def edit(self, **options):
        path = self.assembly('B', 'Part.SLDPRT')
        doc = next(item for item in self.app.documents if item.GetPathName == str(path))
        with patch.object(assembly_build, '_active_assembly', return_value=doc), \
                patch('solidworks_mcp.automation.document_refresh.refuse_unsaved'), \
                patch.object(assembly_reading, 'assembly_revision', return_value='r1'), \
                patch.object(assembly_build, 'typed', side_effect=lambda obj, name: SimpleNamespace(
                    GetComponentByName=lambda name: True)), \
                patch.object(assembly_build, 'keep_history', side_effect=AssertionError('the edit began')):
            return self.refused(options.pop('code_of_error'), assembly_build.execute_assembly_program, self.sw, mode='edit',
                                document_path=str(path), expected_revision='r1', **options)

    def test_an_edit_of_an_assembly_that_shows_files_of_another_folder(self):
        own, other = self.file('B', 'Part.SLDPRT'), Doc(self.file('A', 'Part.SLDPRT'), visible=False)
        self.open(Doc(self.folder / 'B' / 'Unit.SLDASM', parts=[other]), other)
        found = self.edit(patch=[{'old': 'fixed=True', 'new': 'at=(5, 0, 0), fixed=True'}], code_of_error='COMPONENT_OTHER_FILE')
        self.assertEqual(found.details['documents'], [{'file': 'Part.SLDPRT', 'wanted': str(own), 'loaded': other.GetPathName}])

    def test_a_component_is_not_exchanged_for_a_file_of_its_name(self):
        own, new = Doc(self.file('B', 'Part.SLDPRT'), visible=False), self.file('B', 'v2', 'Part.SLDPRT')
        self.open(Doc(self.folder / 'B' / 'Unit.SLDASM', parts=[own]), own)
        found = self.edit(patch=[{'old': 'Part.SLDPRT', 'new': 'v2/Part.SLDPRT'}], code_of_error='DOCUMENT_NAME_TAKEN')
        self.assertTrue(found.details['held_by_assembly'])
        self.assertIn(str(new), str(found))
        action, = recovery_actions('DOCUMENT_NAME_TAKEN', 'execute_model_code',
                                   {'mode': 'edit', 'document_path': 'D:\\B\\Unit.SLDASM'}, found.details)
        self.assertEqual({key: action['arguments'][key] for key in ('mode', 'output_path', 'replace')},
                         {'mode': 'create', 'output_path': 'D:\\B\\Unit.SLDASM', 'replace': True})

    def test_a_revert_is_refused_before_the_assembly_is_closed(self):
        own, other = Doc(self.file('B', 'Part.SLDPRT'), visible=False), Doc(self.file('A', 'Part.SLDPRT'))
        path = self.assembly('B', 'Part.SLDPRT')
        self.assembly('B/.solidworks-mcp-history/Unit', 'Part.SLDPRT', name='00000001')
        unit = Doc(path, parts=[own])
        self.app.CloseDoc = Mock(side_effect=AssertionError('closed'))
        for docs, code in (((unit, own, other), 'DOCUMENT_NAME_TAKEN'), ((unit, own), None)):
            self.open(*docs)
            with patch.object(assembly_build, '_active_assembly', return_value=unit), \
                    patch('solidworks_mcp.automation.assembly_parts.refuse_dirty_parts', side_effect=ProgramError('GOES_ON', 'x')):
                self.refused(code or 'GOES_ON', assembly_build.execute_assembly_program, self.sw, mode='revert',
                             document_path=str(path))

    def test_replace_forgets_the_files_that_go_with_the_old_assembly(self):
        self.file('B', 'Part.SLDPRT')
        other = Doc(self.file('A', 'Part.SLDPRT'), visible=False)
        path = self.assembly('B', 'Part.SLDPRT')
        unit = Doc(path, parts=[other])
        closed = Mock(side_effect=lambda automation, target: self.open() or True)
        begin = patch.object(assembly_program, 'keep_history', side_effect=ProgramError('GOES_ON', 'x'))
        with patch.object(assembly_replace, '_close_old', closed), begin:
            # The assembly shows the part of A by mistake: it is closed with it, and the new one takes its own.
            self.open(unit, other)
            self.refused('GOES_ON', assembly_build.execute_assembly_program, self.sw, CODE.format(file='Part.SLDPRT'),
                         'create', output_path=str(path), replace=True)
            self.assertEqual(closed.call_count, 1)
            # With a window of its own it stays: refused while the old assembly is still open.
            other.Visible = True
            self.open(unit, other)
            self.refused('DOCUMENT_NAME_TAKEN', assembly_build.execute_assembly_program, self.sw,
                         CODE.format(file='Part.SLDPRT'), 'create', output_path=str(path), replace=True)
            self.assertEqual(closed.call_count, 1)

    def test_the_inserted_file_is_read_back(self):
        own, other = self.file('B', 'Part.SLDPRT'), self.file('A', 'Part.SLDPRT')
        array = [1., 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0]
        put_in = []

        def insert(names, *_):
            put_in.append(names)
            return [SimpleNamespace(GetPathName=str(other), Name2='Part-1', IsFixed=True)]
        doc = SimpleNamespace(AddComponents3=insert)
        with patch.object(build_assembly, '_assembly', return_value=(self.sw, doc)), \
                patch.object(build_assembly, '_resolve_file', side_effect=lambda doc, path: path), \
                patch.object(build_assembly, 'typed', side_effect=lambda obj, name: obj), \
                patch.object(build_assembly, '_fix'), patch.object(build_assembly, 'transform_array', return_value=array):
            self.open(Doc(other))
            before = build_assembly.add_components([{'path': str(own)}])
            self.assertEqual((before['ok'], before['reason'], before['part_changed'], put_in),
                             (False, 'DOCUMENT_NAME_TAKEN', False, []))
            self.assertEqual(before['close'], [{'document_path': str(other), 'unsaved': False}])
            self.open()
            after = build_assembly.add_components([{'path': str(own)}])
        self.assertEqual((after['ok'], after['reason'], after['documents']),
                         (False, 'COMPONENT_OTHER_FILE', [{'file': 'Part.SLDPRT', 'wanted': str(own), 'loaded': str(other)}]))
        with self.assertRaises(ProgramError) as caught:
            assembly_build._require_added(after, 'The components were not placed')
        self.assertEqual((caught.exception.code, len(caught.exception.details['documents'])), ('COMPONENT_OTHER_FILE', 1))

    def test_the_context_names_the_files_of_another_folder(self):
        own, other = self.file('B', 'Part.SLDPRT'), self.file('A', 'Part.SLDPRT')
        path = self.assembly('B', 'Part.SLDPRT')
        for loaded, expected in ((other, [{'file': 'Part.SLDPRT', 'wanted': str(own), 'loaded': str(other)}]), (own, None)):
            state = {'mates': [], 'nested_components': 0, 'records': [], 'files': [[str(loaded), 'f']]}
            with patch.object(assembly_reading, 'assembly_state', return_value=state), \
                    patch.object(assembly_reading, 'assembly_revision', return_value='r'):
                self.assertEqual(assembly_reading.assembly_context(self.sw, Doc(path)).get('other_files'), expected)


class OpenTests(Case):
    def opening(self, path, errors=0, parts=()):
        def open_doc(name, kind, options, configuration, error, warning):
            self.app.opened.append(name)
            error.value = errors
            if errors:
                return None
            self.app.ActiveDoc = Doc(name, parts=parts)
            return self.app.ActiveDoc
        self.app.OpenDoc6 = open_doc
        return self.sw.open_document(str(path))

    def test_an_assembly_is_not_opened_beside_a_part_of_the_same_name(self):
        self.file('B', 'Part.SLDPRT')
        other = self.file('A', 'Part.SLDPRT')
        path = self.assembly('B', 'Part.SLDPRT')
        self.open(Doc(other, dirty=True))
        answer = self.opening(path)
        error = answer['data']['error']
        self.assertEqual((answer['success'], error['code'], self.app.opened), (False, 'DOCUMENT_NAME_TAKEN', []))
        self.assertEqual(error['details']['close'], [{'document_path': str(other), 'unsaved': True}])
        action, = recovery_actions('DOCUMENT_NAME_TAKEN', 'open_document', {'filepath': str(path)}, error['details'])
        self.assertEqual(action['arguments'], {'action': 'call', 'name': 'close_document',
                                               'arguments': {'document_path': str(other), 'save': True}})
        self.assertIn('ask the user', action['why'])
        # The tools that take document_path keep the code and the documents.
        from solidworks_mcp.automation.shape_observation import activate_target
        found = self.refused('DOCUMENT_NAME_TAKEN', activate_target, self.sw, str(path))
        self.assertEqual(found.details['close'], [{'document_path': str(other), 'unsaved': True}])
        self.open()
        self.assertTrue(self.opening(path)['success'])
        self.assertEqual(self.app.opened, [str(path)])

    def test_a_part_whose_name_is_open(self):
        own, other = self.file('B', 'Part.SLDPRT'), self.file('A', 'Part.SLDPRT')
        self.open(Doc(other))
        error = self.opening(own, errors=65536)['data']['error']
        self.assertEqual((error['code'], error['details']['error_code']), ('DOCUMENT_NAME_TAKEN', 65536))
        self.assertIn(str(other), error['message'])
        self.open()
        answer = self.opening(own, errors=65536)            # nothing to name: the message of before
        self.assertIn('same name is already open', answer['message'])

    def test_a_copied_assembly_shows_the_parts_of_the_original(self):
        self.file('Copy', 'Part.SLDPRT')
        path, original = self.assembly('Copy', 'Part.SLDPRT'), Doc(self.file('B', 'Part.SLDPRT'), visible=False)
        answer = self.opening(path, parts=[original])
        self.assertTrue(answer['success'])
        self.assertEqual([item['code'] for item in answer['data']['warnings']], ['COMPONENT_OTHER_FILE'])
        self.assertIn(original.GetPathName, answer['message'])
        names = [item['arguments'].get('name') or item['arguments']['mode'] for item in recovery_actions(
            'COMPONENT_OTHER_FILE', 'execute_model_code', {'document_path': str(path)}, {})]
        self.assertEqual(names, ['close_document', 'open_document', 'create'])

    def test_a_check_that_fails_keeps_no_file_closed(self):
        path = self.assembly('B', 'Part.SLDPRT')
        self.open(Doc(self.file('A', 'Part.SLDPRT')))
        with patch.object(same_name, 'needed', side_effect=RuntimeError('unreadable')):
            self.assertEqual(same_name.taken_by_open(self.sw, str(path)), [])


if __name__ == '__main__':
    unittest.main()
