"""Fixes of the MCP check of 6.46.0rc21-rc29 (13.12.2026), released in 6.46.0rc30."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from solidworks_mcp.automation import neutral_import as ni
from solidworks_mcp.automation import script_helpers as sh
from solidworks_mcp.automation.runtime import structured_error
from solidworks_mcp.error_actions import recovery_actions
from solidworks_mcp.shape_responses import COMPACT_FILES, COMPACT_NAMES, compact_export


class Body:
    def __init__(self, name):
        self.Name = name


def rename(body, name, answers=None):
    """rename_body on a fake body; answers maps a requested name to the name SolidWorks keeps instead."""
    written = []
    answers = answers or {}

    def set_name(target, requested):
        written.append(requested)
        target.Name = answers.get(requested, requested)
        return target.Name, None

    with patch.object(sh, '_context', return_value=(None, None)), \
            patch.object(sh, 'as_body', side_effect=lambda item, doc: item), \
            patch.object(sh, 'com_get', side_effect=lambda obj, name, *args, **kwargs: getattr(obj, name)), \
            patch.object(sh, '_set_body_name', side_effect=set_name), \
            patch.object(sh, 'body_names', return_value=[body.Name]):
        return sh.rename_body(body, name), written


class RenameBodyPinTests(unittest.TestCase):
    def test_the_same_name_is_pinned_through_a_temporary_one(self):
        body = Body('Blk')
        answer, written = rename(body, 'Blk')
        self.assertEqual((answer['name'], answer['refused'], answer['pinned']), ('Blk', False, True))
        self.assertEqual(len(written), 2)
        self.assertTrue(written[0].startswith('Blk__'))
        self.assertEqual((written[1], answer['via'], body.Name), ('Blk', written[0], 'Blk'))

    def test_a_name_not_taken_back_is_reported(self):
        body = Body('Blk')
        answer, written = rename(body, 'Blk', answers={'Blk': None})
        # SolidWorks kept the temporary name: the answer says so instead of claiming the old name.
        self.assertTrue(answer['refused'])
        self.assertFalse(answer['pinned'])
        self.assertEqual(answer['via'], written[0])
        self.assertIn('temporary', answer['reason'])

    def test_a_new_name_is_unchanged_by_the_pin(self):
        body = Body('Boss-Extrude1')
        answer, written = rename(body, 'Host')
        self.assertEqual((answer['name'], answer['refused'], written), ('Host', False, ['Host']))
        self.assertNotIn('pinned', answer)


class RecoveryActionTests(unittest.TestCase):
    def test_export_with_current_reads_the_revision(self):
        arguments = {'document_path': 'C:/p.SLDPRT', 'expected_revision': 'current', 'directory': 'C:/out'}
        # 6.46.0rc39: the refusal of "current" is marked in its details (require_target).
        actions = recovery_actions('INVALID_ARGUMENT', 'export_model', arguments,
                                   {'argument': 'expected_revision', 'refused': 'current'})
        self.assertEqual(actions[0]['tool'], 'get_model_context')
        self.assertEqual(actions[0]['arguments'], {'detail': 'revision', 'document_path': 'C:/p.SLDPRT'})
        self.assertEqual(recovery_actions('INVALID_ARGUMENT', 'export_model', {'expected_revision': 'abc'}, {}), [])

    def test_a_body_limit_names_the_call_with_max_bodies(self):
        arguments = {'document_path': 'C:/p.SLDPRT', 'expected_revision': 'abc', 'directory': 'C:/out'}
        actions = recovery_actions('INVALID_BODY_SET', 'export_model', arguments,
                                   {'bodies': 70, 'max_bodies': 64, 'unique_names': True})
        self.assertEqual(actions[0]['tool'], 'export_model')
        self.assertEqual(actions[0]['arguments'], {**arguments, 'max_bodies': 70})
        # Duplicate names or more than the tool allows: no call that would fail again.
        self.assertEqual(recovery_actions('INVALID_BODY_SET', 'export_model', arguments,
                                          {'bodies': 70, 'max_bodies': 64, 'unique_names': False}), [])
        self.assertEqual(recovery_actions('INVALID_BODY_SET', 'export_model', arguments,
                                          {'bodies': 1200, 'max_bodies': 64, 'unique_names': True}), [])

    def test_a_mesh_for_import_is_measured_instead(self):
        actions = recovery_actions('MESH_IMPORT_NOT_SUPPORTED', 'import_file', {}, {'path': 'C:/ref.stl'})
        self.assertEqual(actions[0]['tool'], 'probe_reference')
        self.assertEqual(actions[0]['arguments'], {'reference_mesh': 'C:/ref.stl', 'mode': 'render'})

    def test_argument_errors_are_preflight(self):
        for code in ('FILE_NOT_FOUND', 'FORMAT_NOT_SUPPORTED', 'MESH_IMPORT_NOT_SUPPORTED', 'UNKNOWN_BODY'):
            error = structured_error(code, 'x')
            self.assertEqual((error['stage'], error['recoverable']), ('preflight', True), code)


class CompactExportTests(unittest.TestCase):
    def delivery(self, bodies):
        files = [{'path': 'model.SLDPRT', 'kind': 'sldprt', 'size_bytes': 1},
                 {'path': 'model.step', 'kind': 'step', 'size_bytes': 1}]
        files += [{'path': f'stl/B_{i}.stl', 'kind': 'stl', 'body': f'B[{i}]', 'size_bytes': 684}
                  for i in range(bodies)]
        names = [f'B[{i}]' for i in range(bodies)]
        return {'status': 'EXPORT_VALIDATED', 'files': files,
                'preflight_cache': {'cache': 'miss', 'elapsed_ms': 5, 'kernel_checked': names, 'kernel_reused': []}}

    def test_many_bodies_list_the_first_files_and_count_the_rest(self):
        answer = compact_export(self.delivery(70))
        self.assertEqual(len(answer['files']), COMPACT_FILES)
        self.assertEqual(answer['files_count'], {'total': 72, 'listed': COMPACT_FILES, 'stl': 70})
        self.assertEqual([item['kind'] for item in answer['files'][:2]], ['sldprt', 'step'])
        cache = answer['preflight_cache']
        self.assertEqual((len(cache['kernel_checked']), cache['kernel_checked_count']), (COMPACT_NAMES, 70))
        self.assertEqual(cache['kernel_reused'], [])

    def test_a_retried_mesh_is_always_listed(self):
        data = self.delivery(70)
        data['files'][-1]['inspection'] = {'retessellated': {'selection': 'fine', 'deviation_mm': .01}}
        answer = compact_export(data)
        self.assertIn('stl/B_69.stl', [item['path'] for item in answer['files']])

    def test_a_small_delivery_is_unchanged(self):
        answer = compact_export(self.delivery(3))
        self.assertEqual(len(answer['files']), 5)
        self.assertNotIn('files_count', answer)
        self.assertNotIn('kernel_checked_count', answer['preflight_cache'])


class ImportSaveAsTests(unittest.TestCase):
    def test_the_saved_document_has_its_new_title(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        source = Path(folder.name) / 'a.step'
        source.write_bytes(b'ISO-10303-21;')
        target = str(Path(folder.name) / 'saved.SLDPRT')

        class Scope:
            def __init__(self, app, purpose):
                pass

            def apply(self, preferences):
                return preferences

            def restore(self):
                return {'restored': [], 'kept_user_change': [], 'failed': []}

        doc = SimpleNamespace(GetTitle='a.SLDPRT', GetPathName='')

        def save_document(path):
            doc.GetTitle, doc.GetPathName = 'saved.SLDPRT', path
            return {'success': True}

        app = SimpleNamespace(GetImportFileData=lambda path: object(), LoadFile4=lambda *args: (doc, 0))
        automation = SimpleNamespace(app=app, save_document=save_document)
        with patch('solidworks_mcp.automation.export_options.PreferenceScope', Scope), \
                patch.object(ni, 'typed', side_effect=lambda obj, name: obj), \
                patch.object(ni, 'DialogWatch') as watch, \
                patch.object(ni, 'describe_bodies', return_value=([{'name': 'Box[1]', 'faults': 0}], [], [])), \
                patch.object(ni, 'tree_tail', return_value=[['Imported1', 'BaseBody']]):
            watch.return_value.__enter__.return_value = SimpleNamespace(seen=[], closed=[])
            answer = ni.import_neutral(automation, str(source), save_as=target)
        self.assertEqual(answer['document'], {'title': 'saved.SLDPRT', 'path': target})
        self.assertTrue(answer['saved']['success'])


if __name__ == '__main__':
    unittest.main()
