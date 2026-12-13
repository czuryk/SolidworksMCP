"""Fewer waits for a long operation; what images cost."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from solidworks_mcp import server


class WaitPlanTests(unittest.TestCase):
    def test_an_estimate_gives_the_number_of_waits(self):
        result = {'success': True, 'data': {'status': 'RUNNING', 'progress': {'eta_sec': 600}}}
        data = server._with_wait_plan(result, 45)['data']
        self.assertEqual(data['suggested_wait_calls'], 14)
        self.assertIn('get_executor_status', data['next_hint'])

    def test_a_script_with_progress_is_estimated_from_its_rate(self):
        # 6.45.0rc8 through MCP: 8 of 10 steps after 45 s.
        result = {'success': True, 'data': {'status': 'RUNNING', 'elapsed_sec': 45,
                                            'progress': {'completed': 8, 'total': 10}}}
        data = server._with_wait_plan(result, 45)['data']
        self.assertEqual((data['eta_sec'], data['suggested_wait_calls']), (11, 1))

    def test_without_an_estimate_only_the_hint(self):
        data = server._with_wait_plan({'success': True, 'data': {'status': 'RUNNING'}}, 45)['data']
        self.assertNotIn('suggested_wait_calls', data)

    def test_a_finished_result_is_untouched(self):
        result = {'success': True, 'data': {'status': 'NATIVE_GEOMETRY_CREATED'}}
        self.assertEqual(server._with_wait_plan(result, 45), result)

    def test_a_dialog_hint_is_kept(self):
        result = {'success': True, 'data': {'status': 'RUNNING', 'next_hint': 'A SolidWorks dialog holds it'}}
        self.assertEqual(server._with_wait_plan(result, 45)['data']['next_hint'], 'A SolidWorks dialog holds it')


class ImageBytesTests(unittest.TestCase):
    def test_inline_images_say_their_size_and_warn_when_large(self):
        from PIL import Image
        import numpy
        # tool_result_content works on a copy: the text it renders shows the fields.
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'view.png'
            Image.fromarray(numpy.random.default_rng(1).integers(0, 255, (900, 900, 3), dtype=numpy.uint8)).save(path)
            result = {'success': True, 'message': 'ok', 'data': {'images': [{'path': str(path)}]}}
            with patch.object(server, '_image_mode', return_value='inline'), \
                    patch.object(server, 'format_result', side_effect=lambda r: str(r.get('data', {}).get('image_bytes'))
                                 + '|' + str(r.get('data', {}).get('image_warning'))):
                content = server.tool_result_content('take_screenshot', result)
        text = content[0].text
        size, warning = text.split('|', 1)
        self.assertGreater(int(size), server.INLINE_WARN_BYTES)
        self.assertIn('thumbnails', warning)


if __name__ == '__main__':
    unittest.main()
