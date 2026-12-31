"""Kept states, replace over open documents and rebuild_references (27.12.2026), COM-free.

The live counterpart is
tests/live_history.py.
"""
import hashlib
import json
import os
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ['SOLIDWORKS_MCP_AUTO_RESTART_ABOVE_GB'] = 'off'

import jsonschema  # noqa: E402

from solidworks_mcp import server  # noqa: E402
from solidworks_mcp.automation import (SolidWorksAutomation, assembly_build, assembly_mates, assembly_replace,  # noqa: E402
                                       held_replacement, reference_rebuild, state_history)
from solidworks_mcp.automation import assembly_program as programs  # noqa: E402
from solidworks_mcp.automation.shape_service import (HISTORY_DEPTH, ShapeProgramOperations, history_entries,  # noqa: E402
                                                     keep_history, unpark_replaced)
from solidworks_mcp.error_actions import recovery_actions  # noqa: E402
from solidworks_mcp.shape_program import ProgramError, run_program  # noqa: E402

MODULE = 'solidworks_mcp.automation.shape_service.'


def sha(data):
    return hashlib.sha256(data).hexdigest()


class Folder(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.sw = SolidWorksAutomation()

    def part(self, name='part', content=b'state 0', radius=4, **record):
        path = self.folder / f'{name}.SLDPRT'
        path.write_bytes(content)
        code = f'r = model.parameter("R", {radius})\nmodel.dome("Cap", r, 2)'
        path.with_suffix('.shape.json').write_text(json.dumps({
            'source': code, 'program': run_program(code), 'revision': f'r-{content.decode()}', **record}),
            encoding='utf-8')
        return path

    def edit(self, path, content, radius):
        """What a committed edit does to the files: the old state into the history, the new one in place."""
        checkpoint = self.folder / 'checkpoint.SLDPRT'
        checkpoint.write_bytes(path.read_bytes())
        record = json.loads(path.with_suffix('.shape.json').read_text(encoding='utf-8'))
        keep_history(path, checkpoint, record, sha(path.read_bytes()))
        self.part(path.stem, content, radius)


class PinnedStateTests(Folder):
    def test_the_first_of_five_edits_is_still_there_when_pinned(self):
        path = self.part()
        answer = self.sw.history(str(path), pin='before RC')
        self.assertTrue(answer['success'], answer)
        self.assertEqual(answer['data']['pinned'], {'label': 'before RC', 'id': 'pin-00000001'})
        for index in range(1, 6):
            self.edit(path, f'state {index}'.encode(), 4 + index)
        listed = self.sw.history(str(path))['data']['states']
        self.assertEqual(len(listed), HISTORY_DEPTH + 1)
        pinned = listed[-1]
        self.assertEqual((pinned['label'], pinned['parameters'], pinned['same_program']),
                         ('before RC', {'R': 4.0}, False))
        self.assertRegex(pinned['saved_at'], r'^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d$')
        entry = state_history.find_state(path, 'Before rc')
        self.assertEqual(entry.read_bytes(), b'state 0')
        record = json.loads(entry.with_suffix('.shape.json').read_text(encoding='utf-8'))
        self.assertEqual(record['native_file_sha256'], sha(b'state 0'))

    def test_ids_name_kept_and_pinned_states(self):
        path = self.part()
        self.edit(path, b'state 1', 5)
        self.sw.history(str(path), pin='now')
        self.assertEqual(state_history.find_state(path, '1').read_bytes(), b'state 0')
        self.assertEqual(state_history.find_state(path, '00000001').read_bytes(), b'state 0')
        self.assertEqual(state_history.find_state(path, 'pin-1').read_bytes(), b'state 1')
        with self.assertRaises(ProgramError) as caught:
            state_history.find_state(path, 'before RC')
        self.assertEqual(caught.exception.code, 'NO_HISTORY')
        self.assertEqual([item['id'] for item in caught.exception.details['states']], ['00000001', 'pin-00000001'])

    def test_an_older_state_can_be_pinned(self):
        path = self.part()
        self.edit(path, b'state 1', 5)
        self.assertTrue(self.sw.history(str(path), pin='first', state='1')['success'])
        self.assertEqual(state_history.find_state(path, 'first').read_bytes(), b'state 0')

    def test_a_label_is_taken_once_and_can_be_given_back(self):
        path = self.part()
        self.sw.history(str(path), pin='A')
        again = self.sw.history(str(path), pin='a')
        self.assertEqual(again['error_name'], 'INVALID_ARGUMENT')
        self.assertTrue(self.sw.history(str(path), unpin='A')['success'])
        self.assertEqual(list((state_history.history_of(path) / 'pinned').iterdir()), [])
        self.assertTrue(self.sw.history(str(path), pin='a')['success'])
        self.assertEqual(self.sw.history(str(path), unpin='other')['error_name'], 'NO_HISTORY')

    def test_only_documents_of_programs_have_states(self):
        path = self.folder / 'bought.SLDPRT'
        path.write_bytes(b'x')
        answer = self.sw.history(str(path), pin='A')
        self.assertEqual(answer['error_name'], 'NATIVE_MAPPING_MISSING')
        self.assertIn('create_checkpoint', answer['message'])
        self.assertEqual(self.sw.history('relative.SLDPRT')['error_name'], 'INVALID_PATH')

    def test_the_tool_needs_no_solidworks_and_its_schema_takes_the_arguments(self):
        schema = server._full_tool('history').inputSchema
        for call in ({'document_path': 'C:/p.SLDPRT'}, {'document_path': 'C:/p.SLDPRT', 'pin': 'A', 'state': '3'},
                     {'document_path': 'C:/p.SLDPRT', 'unpin': 'A'}):
            jsonschema.validate(call, schema)
        self.assertTrue(server._is_com_free('history', {}))
        jsonschema.validate({'mode': 'revert', 'document_path': 'C:/p.SLDPRT', 'expected_revision': 'r', 'to': 'A'},
                            server._full_tool('execute_model_code').inputSchema)

    def test_an_assembly_is_pinned_with_its_parts(self):
        part = self.part('Wheel', b'wheel 0')
        assembly = self.folder / 'top.SLDASM'
        assembly.write_bytes(b'top 0')
        programs.write_assembly_record(assembly, {
            'schema': programs.SCHEMA, 'source': 'x', 'names': {}, 'program': {
                'parts': [{'component': 'Wheel', 'path': str(part)}], 'components': []}})
        self.assertTrue(self.sw.history(str(assembly), pin='start')['success'])
        entry = state_history.find_state(assembly, 'start')
        part.write_bytes(b'wheel 1')
        from solidworks_mcp.automation.assembly_parts import read_manifest
        kept = read_manifest(entry)['rebuilt'][0]
        self.assertEqual((kept['path'], Path(kept['copy']).read_bytes()), (str(part), b'wheel 0'))
        state_history.drop_state(entry)
        self.assertFalse(Path(kept['copy']).exists())


class RevertToTests(Folder):
    """revert(to=...) puts a kept state back, keeps it, and leaves the way back open."""

    def setUp(self):
        super().setUp()
        self.path = self.part()
        self.sw.history(str(self.path), pin='before RC')
        for index in range(1, 6):
            self.edit(self.path, f'state {index}'.encode(), 4 + index)
        self.doc = SimpleNamespace(GetSaveFlag=False)
        self.sw._sw_app = SimpleNamespace(ActiveDoc=self.doc, CloseDoc=Mock(), GetOpenDocumentByName=lambda path: None)
        stack = ExitStack()
        self.addCleanup(stack.close)

        def record(doc):
            return json.loads(self.path.with_suffix('.shape.json').read_text(encoding='utf-8'))
        for name, value in (('get_active_doc', (self.doc, None)), ('_get_doc_path', str(self.path)),
                            ('_get_doc_title', 'part'), ('ui_preflight', None), ('open_document', {'success': True}),
                            ('_shape_body_state', {'bodies': [], 'count': 0})):
            stack.enter_context(patch.object(self.sw, name, return_value=value))
        native = {'native': {'components': {}, 'status': 'NATIVE_GEOMETRY_CREATED'}}
        stack.enter_context(patch(MODULE + 'read_record', side_effect=lambda doc: {**native, **record(doc)}))
        stack.enter_context(patch(MODULE + 'observed_revision', side_effect=lambda doc, item: item['revision']))
        stack.enter_context(patch(MODULE + 'global_values', return_value={}))
        for file in [*state_history.history_of(self.path).rglob('*.shape.json')]:
            kept = json.loads(file.read_text(encoding='utf-8'))
            file.write_text(json.dumps({**kept, **native}), encoding='utf-8')

    def revert(self, to=None):
        revision = json.loads(self.path.with_suffix('.shape.json').read_text(encoding='utf-8'))['revision']
        return self.sw.execute_model_code(mode='revert', document_path=str(self.path), expected_revision=revision,
                                          observe=False, **({'to': to} if to else {}))

    def test_a_pinned_state_comes_back_and_stays_pinned(self):
        answer = self.revert('before RC')
        self.assertTrue(answer['success'], answer)
        self.assertEqual(self.path.read_bytes(), b'state 0')
        self.assertEqual(answer['data']['restored_state'], 'before RC')
        self.assertEqual(state_history.find_state(self.path, 'before RC').read_bytes(), b'state 0')
        # What was there is one revert away.
        self.assertEqual(history_entries(self.path)[-1].read_bytes(), b'state 5')
        self.assertTrue(self.revert()['success'])
        self.assertEqual(self.path.read_bytes(), b'state 5')

    def test_a_plain_revert_uses_the_last_edit_up_and_never_a_pin(self):
        for wanted in (b'state 4', b'state 3', b'state 2'):
            self.assertTrue(self.revert()['success'])
            self.assertEqual(self.path.read_bytes(), wanted)
        answer = self.revert()
        self.assertEqual(answer['error_name'], 'NO_HISTORY')
        self.assertIn('history', answer['message'])
        self.assertEqual(self.path.read_bytes(), b'state 2')

    def test_to_belongs_to_revert(self):
        answer = self.sw.execute_model_code('model.dome("D", 5, 5)', mode='analyze', to='x')
        self.assertEqual(answer['error_name'], 'INVALID_ARGUMENT')
        self.assertEqual(recovery_actions('NO_HISTORY', 'execute_model_code', {'document_path': str(self.path)}, {})[0]
                         ['arguments']['name'], 'history')


class Document:
    def __init__(self, path, uses=(), kind=1, visible=True, dirty=False):
        self.GetPathName, self.GetTitle, self.GetType = str(path), Path(path).name, kind
        self.Visible, self.GetSaveFlag, self.uses = visible, dirty, [str(item) for item in uses]

    def GetComponents(self, top):
        return [SimpleNamespace(GetPathName=item) for item in self.uses]

    def GetDependencies2(self, *_):
        return [value for item in self.uses for value in (Path(item).stem, item)]


class HeldReplaceTests(Folder):
    """replace=true while an open assembly holds the part."""

    def setUp(self):
        super().setUp()
        self.path = self.part('cube', b'old part')
        self.held = Document(self.path)
        self.assembly = Document(self.folder / 'viz.SLDASM', [self.path], kind=2)
        self.documents = [self.held, self.assembly, Document(self.folder / 'other.SLDPRT')]
        self.sw._sw_app = SimpleNamespace(CloseDoc=Mock(), GetDocuments=self.documents, ActiveDoc=None)
        self.service = SimpleNamespace(app=self.sw._sw_app, _get_doc_path=lambda doc: doc.GetPathName,
                                       _get_doc_title=lambda doc: doc.GetTitle, open_document_at=self.sw.open_document_at)

    def test_the_holders_are_named_and_the_file_stays_until_the_new_part_is_built(self):
        parked = ShapeProgramOperations._park_for_replace(self.service, self.path)
        self.assertEqual(parked['held_by'], [str(self.folder / 'viz.SLDASM')])
        self.assertEqual(self.path.read_bytes(), b'old part')
        self.assertTrue(self.path.with_suffix('.shape.json').is_file())
        self.assertEqual(history_entries(self.path)[0].read_bytes(), b'old part')

    def test_a_drawing_that_shows_the_part_holds_it_too(self):
        self.documents[1] = Document(self.folder / 'sheet.SLDDRW', [self.path], kind=3)
        self.assertEqual(held_replacement.holders_of(self.service, self.path), [str(self.folder / 'sheet.SLDDRW')])

    def test_a_failed_build_leaves_the_held_part_alone(self):
        parked = ShapeProgramOperations._park_for_replace(self.service, self.path)
        with patch('solidworks_mcp.automation.held_parts.put_back') as put:
            self.assertTrue(unpark_replaced(self.path, parked, self.service))
        put.assert_not_called()
        self.assertEqual(self.path.read_bytes(), b'old part')
        self.assertEqual(history_entries(self.path), [])

    def test_a_failed_exchange_puts_the_old_file_back(self):
        parked = ShapeProgramOperations._park_for_replace(self.service, self.path)
        self.path.write_bytes(b'half of the new one')

        def put(automation, path, source):
            Path(path).write_bytes(Path(source).read_bytes())
        with patch('solidworks_mcp.automation.held_parts.put_back', side_effect=put):
            self.assertTrue(unpark_replaced(self.path, parked, self.service))
        self.assertEqual(self.path.read_bytes(), b'old part')

    def test_the_new_part_is_saved_under_another_name_first(self):
        name = held_replacement.temporary_path(self.path).name
        self.assertNotEqual(name.lower(), 'cube.sldprt')
        self.assertTrue(name.lower().endswith('.sldprt'))

    def test_an_exchange_that_does_not_show_the_new_part_is_an_error_with_advice(self):
        built = self.folder / 'built.SLDPRT'
        built.write_bytes(b'new')
        self.service.open_document = lambda path: {'success': True}
        self.service.app.ActiveDoc = self.held
        with patch('solidworks_mcp.automation.held_parts.put_back', return_value='reloaded'), \
                patch('solidworks_mcp.automation.shape_parametric.read_record', return_value={'revision': 'old'}), \
                self.assertRaises(ProgramError) as caught:
            held_replacement.put_in_place(self.service, self.path, built, 'new')
        self.assertEqual(caught.exception.code, 'REPLACE_REFUSED')
        # The built part is not open here: nothing is closed, above all not the document that happens to be active.
        self.service.app.CloseDoc.assert_not_called()
        actions = recovery_actions('REPLACE_REFUSED', 'execute_model_code', {}, caught.exception.details)
        self.assertEqual(actions[0]['arguments']['arguments'],
                         {'document_path': str(self.folder / 'viz.SLDASM'), 'save': True})


    def test_the_built_part_is_closed_whatever_is_active(self):
        """The user may click another document while a part is built; CloseDoc asks nothing and loses its changes."""
        built = self.folder / 'built.SLDPRT'
        built.write_bytes(b'new')
        self.documents.append(Document(built))
        self.service.app.ActiveDoc = self.documents[2]
        self.service.open_document = lambda path: {'success': True}
        with patch('solidworks_mcp.automation.held_parts.put_back', return_value='reloaded'), \
                patch('solidworks_mcp.automation.shape_parametric.read_record', side_effect=lambda doc: {
                    'revision': 'new' if doc is self.held else 'other'}):
            self.assertIs(held_replacement.put_in_place(self.service, self.path, built, 'new'), self.held)
        self.service.app.CloseDoc.assert_called_once_with(str(built))
        self.assertFalse(built.exists())


class MendHoldersTests(Folder):
    """The mates of the assemblies that hold an exchanged part, on fakes: which are made again, which stay broken, which are
    named as lost, and when the assembly is saved."""

    def setUp(self):
        super().setUp()
        self.path, self.top = self.folder / 'cube.SLDPRT', self.folder / 'viz.SLDASM'
        self.rebuilt, self.saved, self.deleted = [], [], []
        place = {'matrix': [1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0], 'fixed': True}
        self.program = {'components': [{'name': 'Cube', 'path': str(self.path), **place}, {'name': 'Base', 'path': 'base', **place}],
                        'mates': [{'name': name, 'kind': 'coincident', 'a': {'component': 'Cube'}, 'b': {'component': 'Base'}}
                                  for name in ('seat', 'pin', 'face')]}
        self.record = {'program': self.program, 'names': {},
                       'mates': {name: {'native': name.title()} for name in ('seat', 'pin', 'face')}}
        doc = SimpleNamespace(EditRebuild3=lambda: self.rebuilt.append(self.top.name))
        self.service = SimpleNamespace(open_document_at=lambda path: doc)
        self.off, self.fails, self.no_entity, self.errors = {'seat', 'pin'}, set(), set(), []

    def mend(self, clean=True, paths=None):
        def sides(automation, doc, kind, spec):
            if spec['name'] in self.no_entity:
                raise assembly_mates.MateError('ENTITY_NOT_FOUND', 'no such port')

        def make(automation, doc, program, names, wanted, made, history=None):
            if wanted & self.fails:
                raise ProgramError('MATE_FAILED', 'over defined')
            made.update({name: {'native': name.title()} for name in wanted})
        where, native = 'solidworks_mcp.automation.', {name.title(): name for name in ('seat', 'pin', 'face')}
        holds = lambda automation, doc, entry, errors, cache: (native[entry['native']] not in self.off, None, None, None)
        with patch(where + 'assembly_build._make_mates', make), \
                patch(where + 'assembly_build._mate_spec', lambda mate, names: mate), \
                patch(where + 'assembly_mates._errors', lambda automation, doc: {}), \
                patch(where + 'assembly_mates.check_made', holds), \
                patch(where + 'assembly_mates._resolved_sides', sides), \
                patch(where + 'assembly_mates.delete_mate', lambda doc, name: self.deleted.append(name) or True), \
                patch(where + 'assembly_mates.tree_order', lambda automation, doc: ([], self.errors)), \
                patch(where + 'assembly_program.read_assembly_record', lambda path: self.record), \
                patch(where + 'assembly_program.write_assembly_record', lambda path, record: None), \
                patch.object(held_replacement, '_save_mended', lambda automation, doc, path: self.saved.append(path)):
            return held_replacement.mend_holders(self.service, self.path, paths or [str(self.top)],
                                                 {os.path.normcase(str(self.top))} if clean else ())

    def test_the_mates_on_the_exchanged_part_are_made_again_and_a_clean_assembly_is_saved(self):
        self.assertEqual(self.mend(), {'mates_made_again': {str(self.top): ['seat', 'pin']}})
        self.assertEqual((self.deleted, self.rebuilt), (['Seat', 'Pin'], ['viz.SLDASM']))
        self.assertEqual(sorted(self.record['mates']), ['face', 'pin', 'seat'])
        self.assertEqual(self.saved, [str(self.top)])

    def test_an_assembly_with_changes_of_its_own_is_not_saved(self):
        self.mend(clean=False)
        self.assertEqual(self.saved, [])

    def test_a_mate_whose_port_the_new_part_lacks_stays_and_is_named_as_broken(self):
        self.no_entity, self.errors = {'pin'}, [('Pin', 'Coincident', (48, False)), ('Face', 'Coincident', (0, False))]
        self.assertEqual(self.mend(), {'mates_made_again': {str(self.top): ['seat']},
                                       'mates_with_errors': {str(self.top): ['Pin']}})
        self.assertEqual(self.deleted, ['Seat'])

    def test_a_mate_that_does_not_hold_on_the_new_part_is_named_and_the_file_on_disk_keeps_it(self):
        self.fails = {'pin'}
        self.assertEqual(self.mend(), {'mates_made_again': {str(self.top): ['seat']}, 'mates_lost': {str(self.top): ['pin']}})
        self.assertEqual((sorted(self.record['mates']), self.saved), (['face', 'seat'], []))

    def test_a_lost_mate_comes_back_when_the_part_is_exchanged_again(self):
        self.off = self.fails = {'pin'}
        self.mend()
        self.off, self.fails, self.deleted[:] = set(), set(), []
        self.assertEqual(self.mend(), {'mates_made_again': {str(self.top): ['pin']}})
        self.assertEqual((self.deleted, sorted(self.record['mates'])), ([], ['face', 'pin', 'seat']))
        # Even the only mate of an assembly, and without its port it is still named.
        self.record.update(mates={})
        self.no_entity = {'pin'}
        self.assertEqual(self.mend(), {'mates_made_again': {str(self.top): ['seat', 'face']},
                                       'mates_lost': {str(self.top): ['pin']}})

    def test_an_edit_of_the_assembly_makes_a_lost_mate(self):
        for made, expected in (({'seat': {'native': 'Seat'}, 'face': {'native': 'Face'}}, ['pin']), ({}, ['seat', 'pin', 'face'])):
            plan = programs.plan_edit(self.program, self.program)
            self.assertEqual(plan['mates_add'], [])
            with patch('solidworks_mcp.automation.assembly_mates._errors', lambda automation, doc: {'Seat': (0, False),
                                                                                                    'Face': (0, False)}), \
                    patch('solidworks_mcp.automation.assembly_mates.check_made', lambda *_: (True, None, None, None)):
                assembly_build._recheck_mates(None, None, self.program, plan, made, set())
            self.assertEqual((plan['mates_add'], plan['mates_remove'], plan['mates_made_again']), (expected, [], expected))

    def test_a_drawing_and_an_assembly_without_a_program_are_left_alone(self):
        self.record = None
        self.assertEqual(self.mend(paths=[str(self.folder / 'sheet.SLDDRW')]), {})
        self.assertEqual(self.rebuilt, [])
        self.assertEqual(self.mend(), {})
        self.assertEqual((self.deleted, self.saved), ([], []))


class AssemblyReplaceTests(Folder):
    """An assembly made by a program is replaced like a part."""

    def setUp(self):
        super().setUp()
        self.top = self.folder / 'top.SLDASM'
        self.top.write_bytes(b'old assembly')
        programs.write_assembly_record(self.top, {'schema': programs.SCHEMA, 'source': 'old', 'names': {},
                                                  'program': {'name': 'Top', 'components': []}})
        self.sw._sw_app = SimpleNamespace(CloseDoc=Mock(), GetDocuments=[], ActiveDoc=None)
        self.program = {'name': 'Top', 'components': []}

    def replace(self, create):
        with patch('solidworks_mcp.automation.assembly_build._create_assembly', side_effect=create):
            return assembly_replace.replace_assembly(self.sw, 'new', self.program, str(self.top), 0.,
                                                     SimpleNamespace(lap=lambda name: None))

    def test_the_old_one_waits_in_the_history(self):
        def create(automation, code, program, path, *_, **__):
            self.assertFalse(Path(path).exists())
            Path(path).write_bytes(b'new assembly')
            return {'status': 'NATIVE_GEOMETRY_CREATED'}
        answer = self.replace(create)
        entry = Path(answer['replaced']['history'])
        self.assertEqual((entry.read_bytes(), self.top.read_bytes()), (b'old assembly', b'new assembly'))
        self.assertEqual(json.loads(entry.with_suffix('.shape.json').read_text(encoding='utf-8'))['source'], 'old')
        self.assertEqual(programs.history_folder(self.top), state_history.history_of(self.top))

    def test_a_failed_create_puts_it_back(self):
        def create(automation, code, program, path, *_, **__):
            raise ProgramError('ASSEMBLY_FAILED', 'The components were not placed')
        with self.assertRaises(ProgramError) as caught:
            self.replace(create)
        self.assertTrue(caught.exception.details['replaced']['put_back'])
        self.assertEqual(self.top.read_bytes(), b'old assembly')
        self.assertEqual(programs.read_assembly_record(self.top)['source'], 'old')
        self.assertEqual(state_history.kept_entries(self.top), [])

    def test_an_open_assembly_is_opened_again_when_a_part_does_not_build(self):
        opened = []
        with patch.object(assembly_replace, '_close_old', return_value=True), \
                patch.object(self.sw, 'open_document', side_effect=lambda path: opened.append(path) or {'success': True}), \
                patch('solidworks_mcp.automation.assembly_program.part_actions', return_value=[{'component': 'a'}]), \
                patch('solidworks_mcp.automation.assembly_parts.refuse_conflicts'), \
                patch('solidworks_mcp.automation.assembly_parts.update_parts',
                      side_effect=ProgramError('PART_FAILED', 'the part')), self.assertRaises(ProgramError):
            self.program = {'name': 'Top', 'components': [], 'parts': [{'component': 'a', 'path': str(self.folder / 'a.SLDPRT')}]}
            self.replace(None)
        self.assertEqual((opened, self.top.read_bytes()), ([str(self.top)], b'old assembly'))

    def test_a_foreign_or_unsaved_assembly_is_not_replaced(self):
        self.top.with_suffix('.shape.json').unlink()
        with self.assertRaises(ProgramError) as caught:
            self.replace(None)
        self.assertEqual(caught.exception.code, 'REPLACE_REFUSED')
        self.assertEqual(self.top.read_bytes(), b'old assembly')

    def test_create_over_a_file_names_replace(self):
        part = self.part('Base')
        code = f"asm = assembly('A')\nasm.part('Base', r'{part}')"
        with patch.object(self.sw, 'connect', return_value={'success': True}), \
                patch('solidworks_mcp.automation.assembly_replace.replace_assembly',
                      return_value={'status': 'NATIVE_GEOMETRY_CREATED'}) as replaced:
            answer = self.sw.execute_model_code(code=code, mode='create', output_path=str(self.top))
            self.assertEqual(answer['error_name'], 'OUTPUT_EXISTS', answer)
            self.assertIn('replace=true', answer['message'])
            again = self.sw.execute_model_code(code=code, mode='create', output_path=str(self.top), replace=True)
        self.assertTrue(again['success'], again)
        replaced.assert_called_once()


class ReferenceRebuildTests(Folder):
    """rebuild_references: found without opening, parts before the assemblies that use them."""

    def setUp(self):
        super().setUp()
        self.source = self.part('Left')
        for name in ('Right.SLDPRT', 'Inner.SLDASM', 'Outer.SLDASM', 'Other.SLDASM', '~$Outer.SLDASM'):
            (self.folder / name).write_bytes(b'x')
        kept = self.folder / '.solidworks-mcp-history' / 'Outer'
        kept.mkdir(parents=True)
        (kept / '00000001-a.SLDASM').write_bytes(b'x')
        uses = {'Right.SLDPRT': ['Left.SLDPRT'], 'Outer.SLDASM': ['Inner.SLDASM', 'Right.SLDPRT', 'Left.SLDPRT'],
                'Inner.SLDASM': ['Right.SLDPRT', 'Left.SLDPRT'], 'Other.SLDASM': []}
        self.asked = []

        def dependencies(path, *_):
            self.asked.append(Path(path).name)
            return [value for name in uses[Path(path).name] for value in (name, str(self.folder / name))]
        self.sw._sw_app = SimpleNamespace(GetDocumentDependencies2=dependencies, GetDocuments=[])
        self.sw._connected = True

    def test_the_order_and_what_is_left_alone(self):
        with patch.object(type(self.sw), 'is_connected', True, create=True):
            answer = self.sw.rebuild_references(str(self.source), dry_run=True)
        self.assertTrue(answer['success'], answer)
        self.assertEqual([Path(item).name for item in answer['data']['documents']],
                         ['Right.SLDPRT', 'Inner.SLDASM', 'Outer.SLDASM'])
        self.assertEqual(sorted(self.asked), ['Inner.SLDASM', 'Other.SLDASM', 'Outer.SLDASM', 'Right.SLDPRT'])

    def test_every_document_is_rebuilt_saved_and_closed(self):
        opened, done = [], []

        def open_document(path):
            opened.append(Path(path).name)
            doc = Document(path)
            doc.EditRebuild3 = lambda: setattr(doc, 'GetSaveFlag', True) or done.append(Path(path).name) or True
            self.sw._sw_app.GetDocuments.append(doc)
            return {'success': True}

        def close_document(document_path):
            self.sw._sw_app.GetDocuments[:] = [doc for doc in self.sw._sw_app.GetDocuments
                                               if doc.GetPathName != document_path]
            return {'success': True}
        with patch.object(type(self.sw), 'is_connected', True, create=True), \
                patch.object(self.sw, 'open_document', side_effect=open_document), \
                patch.object(self.sw, 'close_document', side_effect=close_document), \
                patch('solidworks_mcp.automation.documents.save_in_place', return_value={'ok': True}) as saved, \
                patch('solidworks_mcp.automation.document_refresh.keep_assembly_identity'):
            answer = self.sw.rebuild_references(str(self.source))
        self.assertTrue(answer['data']['complete'], answer)
        self.assertEqual(done, ['Right.SLDPRT', 'Inner.SLDASM', 'Outer.SLDASM'])
        self.assertEqual(saved.call_count, 3)
        self.assertEqual(self.sw._sw_app.GetDocuments, [])

    def test_a_document_with_unsaved_changes_is_skipped(self):
        self.sw._sw_app.GetDocuments.append(Document(self.folder / 'Right.SLDPRT', dirty=True))
        report = reference_rebuild._rebuild_one(self.sw, str(self.folder / 'Right.SLDPRT'))
        self.assertEqual((report['action'], report['reason']), ('skipped', 'open with unsaved changes'))

    def test_a_circle_of_references_ends(self):
        uses = {'C:/a.SLDASM': ['C:/b.SLDASM'], 'C:/b.SLDASM': ['C:/a.SLDASM']}
        self.assertEqual(sorted(reference_rebuild.in_order(uses)), sorted(uses))


if __name__ == '__main__':
    unittest.main()
