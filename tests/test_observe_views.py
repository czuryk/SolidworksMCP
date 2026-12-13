"""observe_model with cameras and an empty views list."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from solidworks_mcp.automation import SolidWorksAutomation
from solidworks_mcp.shape_tools import SHAPE_TOOLS

CAMERA = {'name': 'cam1', 'direction': [0.5, -0.3, -1]}


class ObserveViewsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.part = str(Path(self.temp.name) / 'part.SLDPRT')
        self.automation = SolidWorksAutomation()

    def observe(self, **kwargs):
        with patch('solidworks_mcp.automation.shape_observation.observe',
                   return_value={'images': []}) as observe:
            answer = self.automation.observe_model(document_path=self.part, expected_revision='r', **kwargs)
        return answer, observe

    def test_empty_views_with_cameras_renders_the_cameras_alone(self):
        # Refused 6 times in three periods of the car body sessions ("[] should be non-empty").
        answer, observe = self.observe(views=[], cameras=[CAMERA])
        self.assertTrue(answer['success'], answer)
        self.assertEqual(observe.call_args.args[5], [CAMERA])

    def test_cameras_without_views_render_the_cameras_alone(self):
        answer, observe = self.observe(cameras=[CAMERA])
        self.assertTrue(answer['success'], answer)
        self.assertEqual(observe.call_args.args[5], [CAMERA])

    def test_no_views_and_no_cameras_keep_the_default(self):
        answer, observe = self.observe()
        self.assertTrue(answer['success'], answer)
        self.assertIsNone(observe.call_args.args[5])

    def test_empty_views_alone_is_refused_with_a_reason(self):
        answer, observe = self.observe(views=[])
        self.assertFalse(answer['success'])
        self.assertEqual(answer['data']['error']['code'], 'INVALID_VIEWS')
        self.assertIn('no cameras', answer['message'])
        observe.assert_not_called()

    def test_more_than_six_frames_is_refused_with_the_count(self):
        cameras = [dict(CAMERA, name=f'cam{i}') for i in range(5)]
        answer, observe = self.observe(views=['front', 'right'], cameras=cameras)
        self.assertFalse(answer['success'])
        self.assertIn('7 given', answer['message'])
        observe.assert_not_called()

    def test_schema_takes_an_empty_views_list(self):
        schema = {tool.name: tool for tool in SHAPE_TOOLS}['observe_model'].inputSchema['properties']['views']
        self.assertNotIn('minItems', schema)
        self.assertIn('cameras alone', schema['description'])


if __name__ == '__main__':
    unittest.main()
