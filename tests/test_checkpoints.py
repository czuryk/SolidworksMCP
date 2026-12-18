"""Checkpoints of a part for raw-API work, on a fake SolidWorks.

A checkpoint is the saved bytes of the part, or a silent SaveAs copy when it has unsaved
changes; restore closes the part, copies the checkpoint over the file and opens it again, after
keeping the state it replaces as a checkpoint of its own.
"""
import os
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from solidworks_mcp import server
from solidworks_mcp.automation import SolidWorksAutomation
from solidworks_mcp.automation import checkpoints


class FakeExtension:
    def __init__(self, doc):
        self.doc = doc

    def SaveAs(self, path, version, options, data, errors, warnings):
        assert options == 3, 'a checkpoint copy is silent and keeps the document path'
        Path(path).write_bytes(self.doc.memory)
        return True


class FakeDoc:
    def __init__(self, path, memory=None, dirty=False, bodies=('A', 'B')):
        self.GetPathName = str(path)
        self.GetTitle = Path(path).name
        self.memory = Path(path).read_bytes() if memory is None else memory
        self.GetSaveFlag = dirty
        self.GetType = 1
        self.GetFeatureCount = 12
        self.Extension = FakeExtension(self)
        self._bodies = [SimpleNamespace(Name=name, GetFaceCount=6) for name in bodies]

    def GetBodies2(self, kind, visible_only):
        return list(self._bodies)


class FakeApp:
    RevisionNumber = '34.2.1'

    def __init__(self):
        self.docs, self.ActiveDoc, self.closed = [], None, []

    def GetDocuments(self):
        return list(self.docs)

    def CloseDoc(self, title):
        # The server closes a document by its full path (live 18.12.2026: by title it closed another document of
        # the same file name); a title still works for one never saved.
        self.closed.append(title)
        named = lambda doc: title in (doc.GetTitle, doc.GetPathName)
        self.docs = [doc for doc in self.docs if not named(doc)]
        if self.ActiveDoc is not None and named(self.ActiveDoc):
            self.ActiveDoc = self.docs[-1] if self.docs else None


class CheckpointCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.dict(os.environ, {'LOCALAPPDATA': str(self.root / 'local')}))
        stack.enter_context(patch('solidworks_mcp.automation.shape_parametric.read_record', return_value=None))
        stack.enter_context(patch('solidworks_mcp.automation.shape_observation.document_revision',
                                  side_effect=lambda doc, record=None: 'rev-' + doc.memory.decode()))
        self.part = self.root / 'Body.SLDPRT'
        self.part.write_bytes(b'v1')
        self.app = FakeApp()
        self.automation = SolidWorksAutomation()
        self.automation._sw_app = self.app
        self.automation._connected = True
        self.automation._config = SimpleNamespace(keep_last_n_checkpoints=10)
        self.open_failures = 0
        stack.enter_context(patch.object(self.automation, 'open_document', side_effect=self.fake_open))
        self.open(self.part)

    def fake_open(self, filepath):
        if self.open_failures:
            self.open_failures -= 1
            return {'success': False, 'message': 'Failed to open (error 2)'}
        return self.open(filepath)

    def open(self, path, **options):
        doc = next((d for d in self.app.docs if d.GetPathName == str(path)), None) or FakeDoc(path, **options)
        if doc not in self.app.docs:
            self.app.docs.append(doc)
        self.app.ActiveDoc = doc
        return {'success': True, 'name': doc.GetTitle}

    def create(self, **arguments):
        answer = self.automation.create_checkpoint(**arguments)
        self.assertTrue(answer['success'], answer)
        return answer['data']


class CheckpointTests(CheckpointCase):
    def test_a_saved_part_is_copied_byte_for_byte(self):
        data = self.create(label='before trims')
        self.assertEqual(data['method'], 'saved_native_bytes')
        self.assertFalse(data['unsaved_changes_included'])
        self.assertEqual(Path(data['path']).read_bytes(), b'v1')
        self.assertEqual(data['bodies'], ['A', 'B'])
        self.assertEqual(data['features'], {'count': 12})
        self.assertEqual(data['restore']['arguments']['arguments'], {'checkpoint_id': data['checkpoint_id']})
        listed = self.automation.list_checkpoints()['data']
        self.assertEqual([item['checkpoint_id'] for item in listed['checkpoints']], [data['checkpoint_id']])
        self.assertEqual(listed['checkpoints'][0]['label'], 'before trims')

    def test_unsaved_changes_go_into_a_silent_copy(self):
        self.app.ActiveDoc.GetSaveFlag = True
        self.app.ActiveDoc.memory = b'v1+unsaved'
        data = self.create()
        self.assertEqual(data['method'], 'save_as_copy')
        self.assertTrue(data['unsaved_changes_included'])
        self.assertEqual(Path(data['path']).read_bytes(), b'v1+unsaved')
        self.assertEqual(self.part.read_bytes(), b'v1')

    def test_the_last_n_of_a_part_are_kept(self):
        self.automation._config.keep_last_n_checkpoints = 3
        made = [self.create(label=str(i))['checkpoint_id'] for i in range(5)]
        listed = self.automation.list_checkpoints(document_path=str(self.part))['data']['checkpoints']
        self.assertEqual([item['checkpoint_id'] for item in listed], list(reversed(made[2:])))
        self.assertEqual(len(list(checkpoints.document_directory(self.part).glob('*.SLDPRT'))), 3)

    def test_restore_puts_the_part_back_and_keeps_the_replaced_state(self):
        first = self.create()['checkpoint_id']
        # A script changed and saved the part.
        self.part.write_bytes(b'v2')
        self.app.ActiveDoc.memory = b'v2'
        answer = self.automation.restore_checkpoint(first)
        self.assertTrue(answer['success'], answer)
        data = answer['data']
        self.assertEqual(self.part.read_bytes(), b'v1')
        self.assertEqual(self.app.closed, [str(self.part)])           # by its path (close_name)
        self.assertEqual(self.app.ActiveDoc.GetPathName, str(self.part))
        self.assertEqual(data['revision'], 'rev-v1')
        replaced, stored = checkpoints.find_checkpoint(data['replaced_state_checkpoint_id'])
        self.assertEqual(stored.read_bytes(), b'v2')
        self.assertEqual(replaced['label'], f'before restore of {first}')
        # The restore can be undone with the checkpoint it made.
        self.assertTrue(self.automation.restore_checkpoint(data['replaced_state_checkpoint_id'])['success'])
        self.assertEqual(self.part.read_bytes(), b'v2')

    def test_unsaved_changes_are_never_dropped_silently(self):
        first = self.create()['checkpoint_id']
        self.app.ActiveDoc.GetSaveFlag = True
        refused = self.automation.restore_checkpoint(first)
        self.assertEqual(refused['error_name'], 'DOCUMENT_DIRTY')
        actions = refused['data']['error']['recommended_actions']
        self.assertEqual(actions[1]['arguments']['arguments'], {'checkpoint_id': first, 'discard_unsaved': True})
        self.assertEqual(self.app.closed, [])
        self.part.write_bytes(b'v2')
        answer = self.automation.restore_checkpoint(first, discard_unsaved=True)
        self.assertTrue(answer['data']['discarded_unsaved_changes'])
        self.assertEqual(self.part.read_bytes(), b'v1')

    def test_a_corrupt_checkpoint_changes_nothing(self):
        data = self.create()
        Path(data['path']).write_bytes(b'tampered')
        self.part.write_bytes(b'v2')
        refused = self.automation.restore_checkpoint(data['checkpoint_id'])
        self.assertEqual(refused['error_name'], 'CHECKPOINT_CORRUPT')
        self.assertEqual(self.part.read_bytes(), b'v2')
        self.assertEqual(self.app.closed, [])

    def test_a_failed_restore_puts_the_replaced_state_back(self):
        first = self.create()['checkpoint_id']
        self.part.write_bytes(b'v2')
        self.app.ActiveDoc.memory = b'v2'
        self.open_failures = 1
        failed = self.automation.restore_checkpoint(first)
        self.assertEqual(failed['error_name'], 'RESTORE_FAILED')
        self.assertTrue(failed['data']['error']['document_restored'])
        self.assertEqual(self.part.read_bytes(), b'v2')
        self.assertEqual(self.app.ActiveDoc.GetPathName, str(self.part))

    def test_ids_are_checked_before_any_file_is_touched(self):
        self.assertEqual(self.automation.restore_checkpoint('../../x')['error_name'], 'INVALID_ARGUMENT')
        self.assertEqual(self.automation.restore_checkpoint('20261129-201500-abcdef')['error_name'],
                         'CHECKPOINT_NOT_FOUND')

    def test_an_unsaved_document_has_no_checkpoint(self):
        self.app.ActiveDoc.GetPathName = ''
        self.assertEqual(self.automation.create_checkpoint()['error_name'], 'DOCUMENT_UNSAVED')


class PythonCheckpointTests(CheckpointCase):
    def run_script(self, code):
        with patch.object(server, 'sw_automation', self.automation):
            return server._execute_python_fixed(code, None, True)

    def test_a_failed_script_names_the_restore_first(self):
        answer = self.run_script('raise ValueError("broken trims")')
        self.assertFalse(answer['success'])
        checkpoint_id = answer['data']['checkpoint']['checkpoint_id']
        first = answer['data']['error']['recommended_actions'][0]
        self.assertEqual(first['arguments'], {'action': 'call', 'name': 'restore_checkpoint',
                                              'arguments': {'checkpoint_id': checkpoint_id,
                                                            'discard_unsaved': True}})
        self.assertEqual(checkpoints.find_checkpoint(checkpoint_id)[1].read_bytes(), b'v1')

    def test_a_script_that_succeeds_reports_its_checkpoint(self):
        answer = self.run_script('print("ok")')
        self.assertTrue(answer['success'])
        self.assertEqual(answer['data']['checkpoint']['method'], 'saved_native_bytes')

    def test_without_a_checkpoint_the_script_does_not_run(self):
        self.app.ActiveDoc.GetPathName = ''
        marker = self.root / 'ran.txt'
        answer = self.run_script(f'open(r"{marker}", "w").write("x")')
        self.assertEqual(answer['error_name'], 'DOCUMENT_UNSAVED')
        self.assertIn('did not run', answer['message'])
        self.assertFalse(marker.exists())


if __name__ == '__main__':
    unittest.main()
