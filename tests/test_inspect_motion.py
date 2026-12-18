"""6.46.0rc15: inspect_model(motion=...) of an assembly turns or
slides components without moving the model and answers the summary of asm.check.motion; without SolidWorks."""
import asyncio
import inspect
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from solidworks_mcp.automation import assembly_inspection as inspection
from solidworks_mcp.shape_program import ProgramError

TURN = {'moving': ['wheel-1'], 'axis': {'component': 'wheel-1', 'feature': 'hub'}, 'angles': [0, 15, 30, 45]}
SWEPT = {'passed': True, 'margin_mm': 0.4756, 'closest': {'position': 180.0, 'clearance_mm': 0.4756, 'a': 'wheel-1',
                                                           'b': 'body-1'},
         'first_contact': None, 'contacts': None, 'moving': ['wheel-1'], 'static': ['body-1'],
         'method': 'copies of the bodies', 'elapsed_ms': 812,
         'positions': [{'position': p, 'clearance_mm': 0.5, 'overlap_mm3': 0.0, 'pairs': []} for p in (0, 15, 30, 45)]}


class OptionTests(unittest.TestCase):
    def test_a_turn_about_a_port_and_a_slide_along_a_line(self):
        found = inspection.motion_options(TURN)
        self.assertEqual((found['moving'], found['axis'], found['kind'], found['positions'], found['min_clearance_mm']),
                         (['wheel-1'], ('wheel-1', 'hub'), 'turn', [0.0, 15.0, 30.0, 45.0], 0.0))
        slide = inspection.motion_options({'moving': 'lid-1', 'axis': {'point': [0, 0, 0], 'direction': [0, 1, 0]},
                                           'travel': [0, 2.5, 5], 'min_clearance_mm': 0.1,
                                           'ignore': [['lid-1', 'block-1']]})
        self.assertEqual((slide['moving'], slide['axis'], slide['kind'], slide['ignore']),
                         (['lid-1'], ([0.0, 0.0, 0.0], [0.0, 1.0, 0.0]), 'slide', [('lid-1', 'block-1')]))
        self.assertIsNone(inspection.motion_options(None))

    def test_refusals_before_any_read(self):
        for motion in ({**TURN, 'speed': 1}, {**TURN, 'moving': []}, {**TURN, 'moving': [3]},
                       {**TURN, 'axis': {'component': 'wheel-1'}}, {**TURN, 'axis': ('wheel-1', 'hub')},
                       {**TURN, 'axis': {'point': [0, 0, 0], 'direction': [0, 0, 0]}},
                       {**TURN, 'axis': {'point': [0, 0], 'direction': [0, 0, 1]}},
                       {**TURN, 'travel': [1]}, {'moving': ['w'], 'axis': TURN['axis']},
                       {**TURN, 'min_clearance_mm': -1}, {**TURN, 'min_clearance_mm': True},
                       {**TURN, 'ignore': [['a']]}, 'turn'):
            with self.subTest(motion=motion), self.assertRaises(ProgramError) as caught:
                inspection.motion_options(motion)
            self.assertEqual(caught.exception.code, 'INVALID_ARGUMENT')


class AnswerTests(unittest.TestCase):
    def inspect(self, swept, motion=TURN):
        calls = []

        def sweep(moving, axis, angles, travel, min_clearance, ignore, doc=None):
            calls.append((moving, axis, angles, travel, min_clearance, ignore, doc))
            return swept
        automation = SimpleNamespace()
        with patch('solidworks_mcp.automation.assembly_motion.motion', side_effect=sweep), \
                patch.object(inspection, 'read_scope', side_effect=lambda automation: __import__(
                    'contextlib').nullcontext()), \
                patch.object(inspection, '_facts', side_effect=AssertionError('component facts read')):
            answer = inspection.inspect_assembly(automation, 'doc', 'C:/w/car.SLDASM', 'r1',
                                                 motion=inspection.motion_options(motion))
        return answer, calls

    def test_the_sweep_of_the_helper_answers_motion(self):
        answer, calls = self.inspect(SWEPT)
        self.assertEqual(calls, [(['wheel-1'], ('wheel-1', 'hub'), [0.0, 15.0, 30.0, 45.0], None, 0.0, [], 'doc')])
        motion = answer['motion']
        self.assertEqual((motion['motion'], motion['passed'], motion['margin_mm'], motion['closest']['b']),
                         ('turn', True, 0.4756, 'body-1'))
        self.assertEqual(len(motion['positions']), 4)
        self.assertNotIn('components', answer)

    def test_a_slide_passes_travel(self):
        _, calls = self.inspect(SWEPT, {'moving': ['lid-1'], 'axis': {'point': [0, 0, 0], 'direction': [0, 1, 0]},
                                        'travel': [0, 5]})
        self.assertEqual((calls[0][2], calls[0][3]), (None, [0.0, 5.0]))

    def test_a_sweep_that_cannot_be_made_is_the_error_of_the_call(self):
        with self.assertRaises(ProgramError) as caught:
            self.inspect({'passed': None, 'reason': 'COMPONENT_NOT_FOUND', 'message': "No component named 'x'"})
        self.assertEqual(caught.exception.code, 'COMPONENT_NOT_FOUND')

    def test_the_compact_answer_gives_the_span_of_the_positions(self):
        from solidworks_mcp.shape_responses import compact_inspection
        answer, _ = self.inspect(SWEPT)
        compact = compact_inspection(answer, {'motion': TURN})
        self.assertEqual(compact['motion']['positions'], {'count': 4, 'from': 0.0, 'to': 45.0, 'step': 15.0})
        self.assertIn('verbose', compact['motion']['note'])
        self.assertEqual(len(answer['motion']['positions']), 4)          # the full answer keeps every row

    def test_a_part_refuses_motion(self):
        from solidworks_mcp.automation import model_inspection
        with patch.object(model_inspection, 'require_target', return_value=('part', {}, 'r')), \
                patch('solidworks_mcp.automation.assembly_reading.is_assembly', return_value=False), \
                self.assertRaises(ProgramError) as caught:
            model_inspection.inspect_model(SimpleNamespace(), 'C:/w/p.SLDPRT', 'r', motion=TURN)
        self.assertEqual(caught.exception.code, 'ASSEMBLY_REQUIRED')


class SchemaTests(unittest.TestCase):
    def test_the_tool_declares_motion_within_the_budgets(self):
        from solidworks_mcp.automation.shape_service import API, ShapeProgramOperations
        from solidworks_mcp.server import list_tools
        with patch.dict(os.environ, {'SOLIDWORKS_MCP_TOOL_PROFILE': 'shape'}):
            tools = asyncio.run(list_tools())
        tool = next(item for item in tools if item.name == 'inspect_model')
        motion = tool.inputSchema['properties']['motion']
        # A part takes joints instead of moving and axis.
        self.assertNotIn('required', motion)
        self.assertIn('joints', motion['properties'])
        self.assertLessEqual(len(tool.description), 1024)
        self.assertIn('motion=', tool.description)
        self.assertIn('motion', inspect.signature(ShapeProgramOperations.inspect_model).parameters)
        self.assertIn('motion={moving', API['assembly'])


if __name__ == '__main__':
    unittest.main()
