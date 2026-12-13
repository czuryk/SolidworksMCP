"""Small mismatches of arguments and answers."""
import unittest
from unittest.mock import patch

from solidworks_mcp import server
from solidworks_mcp.automation import SolidWorksAutomation


class BodyChangeNoiseTests(unittest.TestCase):
    def state(self, faces=26, shift=0.0, count=10):
        return ('part', count, {'BODY': (faces, (0.0, 0.0, 0.0, 10.0 + shift, 5.0, 2.0))}, 1)

    def test_round_off_of_a_box_is_no_change(self):
        # bodies_changed after breaking external references, the box 0.0004 mm off.
        self.assertIsNone(server._tree_changes(self.state(), self.state(shift=0.0004)))

    def test_a_real_change_says_what_moved(self):
        changes = server._tree_changes(self.state(), self.state(faces=28, shift=0.5))
        self.assertEqual(changes['bodies_changed'], ['BODY'])
        self.assertEqual(changes['bodies_changed_detail']['BODY'], {'faces': [26, 28], 'box_moved_mm': 0.5})

    def test_a_new_feature_is_still_reported_without_body_changes(self):
        changes = server._tree_changes(self.state(), self.state(count=11, shift=0.0004))
        self.assertEqual(changes['features'], {'before': 10, 'after': 11})
        self.assertNotIn('bodies_changed', changes)


class CompareReferenceMeshNameTests(unittest.TestCase):
    def test_reference_mesh_is_the_image_path_of_a_mesh(self):
        automation = SolidWorksAutomation()
        with patch('solidworks_mcp.mesh_compare.is_mesh_path', side_effect=AssertionError('reached')) as probe:
            answer = automation.compare_reference(reference_mesh='C:/ref.stl', code='model.dome("D", 5, 3)')
        self.assertIn('reached', answer['message'])
        self.assertEqual(probe.call_args.args[0], 'C:/ref.stl')

    def test_two_different_references_are_refused(self):
        answer = SolidWorksAutomation().compare_reference(image_path='C:/a.png', reference_mesh='C:/b.stl', code='x')
        self.assertEqual(answer['data']['error']['code'], 'INVALID_ARGUMENT')
        answer = SolidWorksAutomation().compare_reference(code='x')
        self.assertIn('reference_mesh', answer['message'])


class ExecutePythonSchemaTests(unittest.TestCase):
    def test_execute_python_declares_only_what_it_reads(self):
        properties = {t.name: t for t in server._all_tools()}['execute_python'].inputSchema['properties']
        for name in ('save_path', 'allow_unsaved_document', 'budget'):
            self.assertNotIn(name, properties)
        for name in ('code', 'script_path', 'args', 'namespace', 'checkpoint', 'helpers', 'ui_guard'):
            self.assertIn(name, properties)


if __name__ == '__main__':
    unittest.main()
