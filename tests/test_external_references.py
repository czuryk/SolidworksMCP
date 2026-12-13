"""Silent opening by default; list and break external references."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from solidworks_mcp.automation import SolidWorksAutomation, external_refs
from solidworks_mcp.automation.documents import load_warnings


class SilentOpenTests(unittest.TestCase):
    def open(self, **kwargs):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'part.SLDPRT'
            path.write_bytes(b'fixture')
            doc = SimpleNamespace(path=str(path))
            sw = SolidWorksAutomation()
            sw._connected = True
            spec = SimpleNamespace(Error=0, Warning=0)
            app = SimpleNamespace(RevisionNumber='34.2.1', ActiveDoc=doc, OpenDoc6=Mock(return_value=doc),
                                  GetOpenDocSpec=Mock(return_value=spec), OpenDoc7=Mock(return_value=doc))
            sw._sw_app = app
            with patch.object(sw, '_get_doc_path', side_effect=lambda d: d.path), \
                    patch.object(sw, '_get_doc_title', return_value=path.name), \
                    patch('solidworks_mcp.automation.documents.typed', side_effect=lambda obj, name: obj):
                result = sw.open_document(str(path), **kwargs)
            return result, app, spec

    def test_a_part_opens_silently_by_default(self):
        # Car body: open_document waited 66 s and restore_checkpoint 866 s for the external references dialog.
        result, app, _ = self.open()
        self.assertTrue(result['success'], result)
        self.assertEqual(app.OpenDoc6.call_args.args[2], 1)
        self.assertEqual(result['data']['external_references'], 'skip')

    def test_ask_shows_the_dialogs_as_before(self):
        result, app, _ = self.open(external_references='ask')
        self.assertEqual(app.OpenDoc6.call_args.args[2], 0)

    def test_load_opens_silently_with_the_references_in_memory(self):
        result, app, spec = self.open(external_references='load')
        self.assertTrue(result['success'], result)
        app.OpenDoc6.assert_not_called()
        self.assertTrue(spec.Silent and spec.LoadExternalReferencesInMemory)

    def test_an_unknown_mode_is_refused(self):
        result, app, _ = self.open(external_references='never')
        self.assertEqual(result['data']['error']['code'], 'INVALID_ARGUMENT')

    def test_load_warnings_are_named(self):
        with patch('solidworks_mcp.automation.documents.load_warning_names', return_value={2: 'ReadOnly',
                                                                                            32: 'NeedsRegen'}):
            self.assertEqual(load_warnings(32 | 2 | 4096), ['ReadOnly', 'NeedsRegen', '4096'])
            self.assertEqual(load_warnings(0), [])


def listing(statuses):
    count = len(statuses)
    return (tuple(['C:/src.SLDPRT'] * count), tuple(['C:/src.SLDPRT'] * count), tuple(['Stock'] * count),
            tuple(['Body'] * count), tuple(statuses), tuple(['Body of src'] * count), tuple([''] * count),
            tuple([2] * count), tuple(['Default'] * count))


class FakeBody:
    def __init__(self, name, faces=6, box=(0, 0, 0, .01, .01, .01), volume=1e-6):
        self.Name, self.faces, self.box, self.volume = name, faces, box, volume

    def GetFaceCount(self):
        return self.faces

    def GetBodyBox(self):
        return self.box

    def GetMassProperties(self, density):
        return (0, 0, 0, self.volume, 0, 0)


class ReferenceToolTests(unittest.TestCase):
    def setUp(self):
        self.statuses = [4, 4]
        self.bodies = [FakeBody('Body'), FakeBody('Wheel')]
        self.broken_with = []

        def break_all(insert):
            self.broken_with.append(insert)
            self.statuses = [0, 0]
        extension = SimpleNamespace(ListExternalFileReferences2=lambda *args: listing(self.statuses),
                                    BreakAllExternalFileReferences2=break_all)
        self.doc = SimpleNamespace(Extension=extension, EditRebuild3=lambda: True)
        self.sw = SolidWorksAutomation()
        stack = [patch.object(self.sw, 'get_active_doc', return_value=(self.doc, None)),
                 patch.object(self.sw, '_get_doc_path', return_value='C:/body.SLDPRT'),
                 patch.object(self.sw, '_get_solid_bodies', side_effect=lambda doc, *a: list(self.bodies)),
                 patch.object(external_refs, 'typed', side_effect=lambda obj, name: obj),
                 patch.object(external_refs, 'read_scope', side_effect=lambda automation: _Null()),
                 patch('solidworks_mcp.automation.checkpoints.make_checkpoint',
                       return_value={'checkpoint_id': 'cp1', 'method': 'saved_native_bytes', 'elapsed_ms': 5})]
        for item in stack:
            item.start()
            self.addCleanup(item.stop)

    def test_the_references_are_listed_with_their_status(self):
        answer = self.sw.list_external_references()
        self.assertTrue(answer['success'], answer)
        self.assertEqual(answer['data']['count'], 2)
        self.assertEqual(answer['data']['by_status'], {'out_of_context': 2})
        self.assertEqual(answer['data']['references'][0]['feature'], 'Stock')
        self.assertIn('note', answer['data'])

    def test_a_break_without_feature_insertion_keeps_the_bodies(self):
        answer = self.sw.break_external_references()
        self.assertTrue(answer['success'], answer)
        self.assertEqual(self.broken_with, [False])
        self.assertEqual((answer['data']['broken'], answer['data']['bodies_changed']), (2, []))
        self.assertEqual(answer['data']['checkpoint']['checkpoint_id'], 'cp1')

    def test_inserting_the_source_features_needs_a_confirmation(self):
        answer = self.sw.break_external_references(insert_features=True)
        self.assertEqual(answer['data']['error']['code'], 'INVALID_ARGUMENT')
        self.assertEqual(self.broken_with, [])

    def test_a_break_that_changes_a_body_is_refused_with_the_restore(self):
        def break_all(insert):
            self.bodies[1] = FakeBody('Wheel', faces=4)
        self.doc.Extension.BreakAllExternalFileReferences2 = break_all
        answer = self.sw.break_external_references()
        self.assertEqual(answer['data']['error']['code'], 'BREAK_CHANGED_GEOMETRY')
        self.assertEqual(answer['data']['error']['details']['bodies_changed'][0]['body'], 'Wheel')


class _Null:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


if __name__ == '__main__':
    unittest.main()
