"""Folders of the feature tree (6.46.0rc55), on fakes: no SolidWorks.

The live probe of 14.12.2026 (%TEMP%\\sw-mcp-leftovers\\folders\\probes\\probe_folders.py) found get_feature_status
calling a folder and its end tag 'DEAD (0 faces)', delete_features putting the part back after deleting a folder
(its end tag read as an unexpected loss) and suppress_features counting a folder's contents as dependents.
"""
import os
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from solidworks_mcp.automation import SolidWorksAutomation, build_helpers, checkpoints, feature_tree
from solidworks_mcp.automation.feature_folders import folder_of_tag, is_end_tag, is_folder_type, members, spans
from tests.feature_tree_fakes import FakePart

TAG = 'Folder1___EndTag___'


def folder_part(path):
    """Planes, the Equations folder, the folder Detail A (renamed: its end tag keeps the first name Folder1) around a
    box with its sketch and a cut, then a box B outside every folder."""
    part = FakePart(path)
    for name in ('Front Plane', 'Top Plane', 'Right Plane'):
        part.add(name, 'RefPlane')
    part.add('Equations', 'EqnFolder')
    part.add('Detail A', 'FtrFolder')
    part.add('A_BOX', 'Extrusion', parents=['Top Plane'], body=True)
    part.add('A_SK', 'ProfileFeature', parents=['Top Plane'], sub_of='A_BOX')
    part.by_name('A_BOX').parent_names.append('A_SK')
    part.add('A_CUT', 'ICE', parents=['A_BOX'])
    part.add(TAG, 'FtrFolder')
    part.add('B_BOX', 'Extrusion', parents=['Top Plane'], body=True)
    part.add('B_DEAD', 'Extrusion', parents=['Top Plane'])
    held = SimpleNamespace(GetFeatures=lambda: [f for f in (part.by_name('A_BOX'), part.by_name('A_CUT')) if f.alive])
    part.by_name('Detail A').specific = held
    part.by_name(TAG).specific = held
    for name, faces in (('A_BOX', 6), ('A_CUT', 5), ('B_BOX', 6)):
        part.by_name(name).GetFaces = [object()] * faces
    Path(path).write_bytes(part.memory())
    return part


class FolderCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.dict(os.environ, {'LOCALAPPDATA': str(root / 'local')}))
        self.part = folder_part(root / 'Folders.SLDPRT')
        self.automation = SolidWorksAutomation()
        self.automation._sw_app = SimpleNamespace(ActiveDoc=self.part, GetDocuments=lambda: [self.part],
                                                  RevisionNumber='34.2.1')
        self.automation._connected = True
        self.automation._config = SimpleNamespace(keep_last_n_checkpoints=10)
        stack.enter_context(patch.object(self.automation, 'connect',
                                         side_effect=AssertionError('unit tests never connect')))


class SpanTests(unittest.TestCase):
    TREE = [('Origin', 'OriginProfileFeature'), ('Detail A', 'FtrFolder'), ('A_SK', 'ProfileFeature'),
            ('A_BOX', 'Extrusion'), ('A_PLANE', 'RefPlane'), (TAG, 'FtrFolder'), ('Detail B', 'FtrFolder'),
            ('B_BOX', 'ICE'), ('Folder2___EndTag___', 'FtrFolder'), ('C_BOX', 'Extrusion')]

    def test_a_folder_pairs_with_its_end_tag_whatever_its_name(self):
        found = spans(self.TREE)
        self.assertEqual(found['Detail A'], {'end_tag': TAG, 'start': 1, 'end': 5,
                                             'contents': ['A_SK', 'A_BOX', 'A_PLANE']})
        self.assertEqual(found['Detail B']['contents'], ['B_BOX'])
        self.assertEqual(folder_of_tag(self.TREE, 'Folder2___EndTag___'), 'Detail B')
        self.assertIsNone(folder_of_tag(self.TREE, 'Folder9___EndTag___'))

    def test_nested_folders_pair_inside_out(self):
        tree = [('Outer', 'FtrFolder'), ('X', 'Extrusion'), ('Inner', 'FtrFolder'), ('Y', 'ICE'),
                ('Folder2___EndTag___', 'FtrFolder'), ('Z', 'Extrusion'), ('Folder1___EndTag___', 'FtrFolder')]
        found = spans(tree)
        self.assertEqual(found['Inner']['contents'], ['Y'])
        self.assertEqual(found['Inner']['end_tag'], 'Folder2___EndTag___')
        self.assertEqual(found['Outer']['contents'], ['X', 'Inner', 'Y', 'Folder2___EndTag___', 'Z'])

    def test_sub_features_of_a_walk_are_skipped(self):
        entries = [SimpleNamespace(name='Detail A', type='FtrFolder', parent=None),
                   SimpleNamespace(name='A_BOX', type='Extrusion', parent=None),
                   SimpleNamespace(name='A_SK', type='ProfileFeature', parent=1),
                   SimpleNamespace(name=TAG, type='FtrFolder', parent=None)]
        self.assertEqual(spans(entries)['Detail A']['contents'], ['A_BOX'])

    def test_every_folder_of_the_probe_is_a_folder_and_no_geometry_is(self):
        # The types the probe read from a new part of SW2026 SP2.1.
        for kind in ('FtrFolder', 'CommentsFolder', 'FavoriteFolder', 'HistoryFolder', 'SelectionSetFolder',
                     'SensorFolder', 'DocsFolder', 'SurfaceBodyFolder', 'SolidBodyFolder', 'EnvFolder',
                     'InkMarkupFolder', 'EqnFolder', 'MaterialFolder', 'DetailCabinet'):
            self.assertTrue(is_folder_type(kind), kind)
        for kind in ('Extrusion', 'ICE', 'RefPlane', 'ProfileFeature', '3DProfileFeature', '', None):
            self.assertFalse(is_folder_type(kind), kind)
        self.assertTrue(is_end_tag(TAG))
        self.assertFalse(is_end_tag('Detail A'))
        self.assertFalse(is_end_tag(TAG, 'ProfileFeature'))

    def test_members_read_the_folder_and_an_unreadable_one_has_none(self):
        held = SimpleNamespace(GetFeatures=lambda: [SimpleNamespace(Name='A'), SimpleNamespace(Name='B')])
        self.assertEqual(members(SimpleNamespace(GetSpecificFeature2=lambda: held)), ['A', 'B'])
        self.assertEqual(members(SimpleNamespace(GetSpecificFeature2=lambda: None)), [])
        broken = SimpleNamespace(GetFeatures=lambda: (_ for _ in ()).throw(RuntimeError('gone')))
        self.assertEqual(members(SimpleNamespace(GetSpecificFeature2=lambda: broken)), [])


class FeatureStatusTests(FolderCase):
    def status(self, name):
        return self.automation.get_feature_status(name)

    def test_a_folder_is_a_folder_with_its_features_never_dead(self):
        answer = self.status('Detail A')
        self.assertTrue(answer['success'], answer)
        self.assertNotIn('DEAD', answer['message'])
        self.assertIn('FOLDER with 2 feature(s)', answer['message'])
        data = answer['data']
        self.assertEqual((data['kind'], data['alive'], data['geometry']), ('folder', True, False))
        self.assertEqual((data['member_count'], data['members']), (2, ['A_BOX', 'A_CUT']))

    def test_the_end_tag_names_the_folder_it_closes(self):
        answer = self.status(TAG)
        self.assertTrue(answer['success'], answer)
        self.assertNotIn('DEAD', answer['message'])
        self.assertIn("the end tag of folder 'Detail A'", answer['message'])
        self.assertEqual((answer['data']['kind'], answer['data']['folder']), ('folder_end_tag', 'Detail A'))

    def test_a_system_folder_holds_no_geometry(self):
        answer = self.status('Equations')
        self.assertIn('FOLDER (no geometry)', answer['message'])
        self.assertEqual((answer['data']['alive'], answer['data']['kind'], answer['data']['geometry']),
                         (True, 'folder', False))

    def test_geometry_still_reads_dead_without_faces(self):
        self.assertIn('OK, 6 face(s)', self.status('B_BOX')['message'])
        dead = self.status('B_DEAD')
        self.assertIn('DEAD (0 faces)', dead['message'])
        self.assertFalse(dead['data']['alive'])


class DeleteFolderTests(FolderCase):
    def test_a_folder_goes_with_its_end_tag_and_its_features_stay(self):
        # SW2026 deletes the end tag with the folder (probe): the fake does the same.
        self.part.extra_loss = [TAG]
        answer = self.automation.delete_features(['Detail A'])
        self.assertTrue(answer['success'], answer)
        alive = [f.Name for f in self.part.features if f.alive]
        self.assertNotIn('Detail A', alive)
        self.assertNotIn(TAG, alive)
        self.assertIn('A_BOX', alive)
        self.assertIn('A_CUT', alive)
        data = answer['data']
        self.assertEqual(data['deleted'], ['Detail A'])
        self.assertEqual(data['folders'], [{'folder': 'Detail A', 'end_tag': TAG, 'members_kept': ['A_BOX', 'A_CUT']}])
        self.assertIn('folder Detail A goes with its end tag, its 2 feature(s) stay', answer['message'])

    def test_the_dry_run_says_what_the_folder_leaves(self):
        answer = self.automation.delete_features(['Detail A'], dry_run=True)
        self.assertTrue(answer['success'], answer)
        self.assertEqual(answer['data']['would_break'], [])
        self.assertEqual(answer['data']['folders'][0]['members_kept'], ['A_BOX', 'A_CUT'])
        self.assertEqual(self.part.Extension.deletions, [])

    def test_a_folder_with_its_features_goes_whole(self):
        self.part.extra_loss = [TAG]
        answer = self.automation.delete_features(['Detail A', 'A_BOX', 'A_CUT'])
        self.assertTrue(answer['success'], answer)
        self.assertEqual(answer['data']['folders'][0]['members_kept'], [])

    def test_an_end_tag_alone_is_refused_before_anything(self):
        answer = self.automation.delete_features([TAG])
        self.assertFalse(answer['success'])
        self.assertEqual(answer['error_name'], 'FOLDER_END_TAG')
        self.assertIn('name the folder to delete it', answer['message'])
        self.assertIn('Detail A', answer['message'])
        self.assertEqual(self.part.Extension.deletions, [])
        self.assertFalse(checkpoints.checkpoint_root().exists(), 'no checkpoint for a refused call')

    def test_a_loss_beyond_the_folder_still_restores_the_part(self):
        self.part.extra_loss = [TAG, 'B_BOX']
        with patch('solidworks_mcp.automation.feature_graph.restore_after', return_value=True) as restore:
            answer = self.automation.delete_features(['Detail A'])
        self.assertEqual(answer['error_name'], 'DELETE_UNEXPECTED_LOSS')
        self.assertIn('B_BOX', answer['message'])
        self.assertNotIn(TAG, answer['message'])
        restore.assert_called_once()


class SuppressFolderTests(unittest.TestCase):
    def test_what_a_suppressed_folder_holds_is_no_dependent(self):
        entries = [SimpleNamespace(name=name, type=kind, parent=None) for name, kind in (
            ('Detail A', 'FtrFolder'), ('A_SK', 'ProfileFeature'), ('A_BOX', 'Extrusion'), (TAG, 'FtrFolder'),
            ('Detail B', 'FtrFolder'), ('B_BOX', 'ICE'), ('Folder2___EndTag___', 'FtrFolder'),
            ('C_FILLET', 'Fillet'))]
        # The walk with sub-features: the sketch absorbed by A_BOX comes again under it.
        entries.insert(3, SimpleNamespace(name='A_SK', type='ProfileFeature', parent=2))
        with patch.object(build_helpers, '_tree', return_value=entries):
            held, features = build_helpers._held_by_folders(None, None, ['Detail A'],
                                                            ['A_SK', 'A_BOX', TAG, 'C_FILLET', 'Detail B'])
        # C_FILLET depends on a suppressed feature; Detail B is a folder whose state followed its feature.
        self.assertEqual(held, ['A_SK', 'A_BOX', TAG, 'Detail B'])
        self.assertEqual(features, ['A_BOX', 'Detail B'])

    def test_the_message_counts_the_folder_contents_apart(self):
        automation = SolidWorksAutomation()
        data = {'ok': True, 'state': 'suppressed', 'changed': ['Detail A'], 'unchanged': [], 'failed': [],
                'not_found': [], 'in_folders': ['A_SK', 'A_BOX', 'A_CUT', TAG], 'folder_features': ['A_BOX', 'A_CUT'],
                'also_changed': ['C_FILLET'], 'part_changed': True}
        with patch.object(feature_tree, 'run', return_value=data):
            answer = automation.suppress_features(['Detail A'])
        self.assertTrue(answer['success'], answer)
        self.assertIn('Suppressed 1 feature(s) with the 2 feature(s) of the folder(s) and 1 dependent(s)',
                      answer['message'])


if __name__ == '__main__':
    unittest.main()
