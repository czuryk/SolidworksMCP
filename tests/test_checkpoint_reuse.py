"""A SaveAs checkpoint of an unsaved part is reused while nothing changed."""
from unittest.mock import patch

from solidworks_mcp.automation import appearance, checkpoints
from tests.test_checkpoints import CheckpointCase


class CheckpointReuseTests(CheckpointCase):
    def setUp(self):
        super().setUp()
        checkpoints._last_copy.clear()
        self.addCleanup(checkpoints._last_copy.clear)
        doc = self.app.ActiveDoc
        doc.GetSaveFlag, doc.memory, doc.GetUpdateStamp = True, b'v1+unsaved', 7

    def test_an_unchanged_unsaved_part_reuses_its_copy(self):
        first = self.create()
        self.assertEqual(first['method'], 'save_as_copy')
        with patch.object(checkpoints, 'save_copy', side_effect=AssertionError('no second SaveAs')):
            second = self.create(label='again')
        self.assertTrue(second['reused'])
        self.assertEqual(second['checkpoint_id'], first['checkpoint_id'])
        self.assertEqual(second['requested_label'], 'again')

    def test_a_change_of_the_part_makes_a_new_copy(self):
        first = self.create()
        self.app.ActiveDoc.GetUpdateStamp = 8
        second = self.create()
        self.assertNotEqual(second['checkpoint_id'], first['checkpoint_id'])
        self.assertNotIn('reused', second)

    def test_a_colour_written_since_makes_a_new_copy(self):
        first = self.create()
        appearance.APPEARANCE_WRITES[0] += 1
        second = self.create()
        self.assertNotEqual(second['checkpoint_id'], first['checkpoint_id'])

    def test_a_saved_part_is_never_reused(self):
        self.app.ActiveDoc.GetSaveFlag = False
        first = self.create()
        second = self.create()
        self.assertNotEqual(second['checkpoint_id'], first['checkpoint_id'])

    def test_a_slow_copy_says_to_save_first(self):
        with patch.object(checkpoints, 'SLOW_COPY_SEC', -1):
            data = self.create()
        self.assertIn('save_document first', data['hint'])
