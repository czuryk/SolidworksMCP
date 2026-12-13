"""6.46.0rc13: the file of a part that an open assembly holds is replaced under a released lock and the part read again
(automation/held_parts.py); a revert or a failed edit of such a part no longer ends in a quarantine. Without
SolidWorks."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from solidworks_mcp.automation import held_parts
from solidworks_mcp.shape_program import ProgramError


class FakePart:
    def __init__(self, code=0):
        self.calls, self.code = [], code

    def ForceReleaseLocks(self):
        self.calls.append('release')
        return 1

    def ReloadOrReplace(self, read_only, replace, discard):
        self.calls.append(('reload', read_only, replace, discard))
        return self.code


class HeldPartTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.part, self.kept = self.folder / 'wheel.SLDPRT', self.folder / 'kept.SLDPRT'
        self.part.write_bytes(b'bore 5.0')
        self.kept.write_bytes(b'bore 4.3')
        self.automation = SimpleNamespace(app=SimpleNamespace())

    def test_a_part_not_loaded_any_more_is_copied(self):
        self.assertEqual(held_parts.put_back(self.automation, self.part, self.kept), 'copied')
        self.assertEqual(self.part.read_bytes(), b'bore 4.3')

    def test_a_held_part_is_released_copied_and_read_again(self):
        held = FakePart()
        with patch.object(held_parts, 'held_document', return_value=held):
            self.assertEqual(held_parts.put_back(self.automation, self.part, self.kept), 'reloaded')
        self.assertEqual(self.part.read_bytes(), b'bore 4.3')
        self.assertEqual(held.calls, ['release', ('reload', False, '', True)])

    def test_the_same_bytes_are_not_copied_and_the_part_is_still_read_again(self):
        # A failed edit before its save: the file holds the checkpoint already, the memory does not.
        held = FakePart()
        self.part.write_bytes(b'bore 4.3')
        with patch.object(held_parts, 'held_document', return_value=held), \
                patch.object(held_parts.shutil, 'copyfile', side_effect=AssertionError('copied')):
            self.assertEqual(held_parts.put_back(self.automation, self.part, self.kept), 'reloaded')
        self.assertEqual(held.calls, ['release', ('reload', False, '', True)])

    def test_a_failed_copy_still_reads_the_part_again(self):
        held = FakePart()
        with patch.object(held_parts, 'held_document', return_value=held), \
                patch.object(held_parts.shutil, 'copyfile', side_effect=PermissionError('locked')), \
                self.assertRaises(PermissionError):
            held_parts.put_back(self.automation, self.part, self.kept)
        self.assertEqual(held.calls[-1], ('reload', False, '', True))

    def test_a_refused_reload_is_an_error(self):
        with patch.object(held_parts, 'held_document', return_value=FakePart(code=7)), \
                self.assertRaises(ProgramError) as caught:
            held_parts.put_back(self.automation, self.part, self.kept)
        self.assertEqual((caught.exception.code, caught.exception.details['reload_error']), ('RELOAD_FAILED', 7))
        # 14 (not changed): SolidWorks kept what the part held in memory (a failed edit, probe p39).
        with patch.object(held_parts, 'held_document', return_value=FakePart(code=14)), \
                self.assertRaises(ProgramError):
            held_parts.put_back(self.automation, self.part, self.kept)

    def test_the_reload_is_forced_through_the_extension(self):
        calls = []
        extension = SimpleNamespace(ReloadOrReplace=lambda *args: calls.append(args) or 0)
        part = FakePart()
        part.Extension = extension
        with patch.object(held_parts, 'held_document', return_value=part), \
                patch.object(held_parts, 'typed', side_effect=lambda obj, name: obj):
            self.assertEqual(held_parts.put_back(self.automation, self.part, self.kept), 'reloaded')
        self.assertEqual((calls, part.calls), ([(False, '', True, True)], ['release']))

    def test_no_document_when_solidworks_cannot_say(self):
        self.assertIsNone(held_parts.held_document(self.automation, self.part))


class ServicePathTests(unittest.TestCase):
    def test_revert_and_a_failed_edit_put_the_file_back_through_held_parts(self):
        import inspect
        from solidworks_mcp.automation.shape_service import ShapeProgramOperations
        revert = inspect.getsource(ShapeProgramOperations._revert_shape_program)
        edit = inspect.getsource(ShapeProgramOperations._edit_shape_program)
        self.assertIn('put_back(self, path, entry)', revert)
        self.assertIn('put_back(self, path, safety)', revert)
        self.assertIn('put_back(self,path,checkpoint)', edit)
        for source in (revert, edit):
            self.assertNotIn('shutil.copyfile(entry, path)', source)
            self.assertNotIn('shutil.copyfile(checkpoint,path)', source)


if __name__ == '__main__':
    unittest.main()
