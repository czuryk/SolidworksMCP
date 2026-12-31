"""What is refused because of the program says so: fix 'code', recoverable and, where one is known, the line.

The topic errors promises it. Until 31.12.2026 only run_program kept the promise: the native planner, the refusals
before a build (a folding tube, a record too long, a draft too large, a folder name the part holds) and every error of
an assembly program answered recoverable false, as if nothing could be done."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from solidworks_mcp import record_codec, shape_draft
from solidworks_mcp.automation import SolidWorksAutomation, live_checks, shape_parametric, tree_edits
from solidworks_mcp.shape_program import ProgramError, run_program

PLATE = "model.prism('Plate', [(0, 0), (9, 0), (9, 9)], 3)\n"


def refused(code, mode='analyze', **arguments):
    answer = SolidWorksAutomation().execute_model_code(code=code, mode=mode, **arguments)
    assert not answer['success'], answer
    return (answer.get('data') or {}).get('error') or answer['error']


class ProgramRefusalTests(unittest.TestCase):
    def told(self, error, code, line=None, component=None):
        self.assertEqual((error['code'], error.get('fix'), error['recoverable']), (code, 'code', True), error)
        self.assertEqual(error['details'].get('line'), line, error)
        self.assertEqual(error['details'].get('component'), component, error)

    def test_the_native_planner(self):
        self.told(refused("t = model.parameter('t', 5)\nmodel.prism('A', [(0, 0), (9, 0), (9, t)], 3)"),
                  'NATIVE_PARAMETER_DOMAIN', line=1)
        self.told(refused("lift = model.parameter('Lift', 0)\n"
                          "model.prism('A', [(0, lift), (9, lift), (9, lift + 5)], 3)"),
                  'NATIVE_PARAMETER_DOMAIN', line=1)

    def test_a_component_brings_its_line(self):
        from solidworks_mcp import shape_equations
        program = run_program('x = 1\n' + PLATE)
        with mock.patch.object(shape_equations, '_plan_recipes',
                               side_effect=ProgramError('UNSUPPORTED_SHAPE', 'prism', component='Plate')):
            with self.assertRaises(ProgramError) as caught:
                shape_equations.plan_recipes(program, {})
        self.assertEqual((caught.exception.fix, caught.exception.details['line']), ('code', 2))

    def test_what_is_refused_before_a_build(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'Never.SLDPRT'
            self.told(refused("model.tube('T', [(0, 0, 0), (10, 0, 0), (.5, .5, 0), (10, 1, 0)], 3)", 'create',
                              output_path=str(path)), 'TUBE_BEND_TOO_TIGHT', line=1, component='T')
            self.assertFalse(path.exists())
        with mock.patch.object(record_codec, 'REFUSE_SHARE', 0.):
            with self.assertRaises(ProgramError) as caught:
                record_codec.refuse_oversized(run_program(PLATE), PLATE)
        self.assertEqual((caught.exception.code, caught.exception.fix), ('RECORD_LIMIT', 'code'))
        with mock.patch.multiple(record_codec, CHUNK_CHARS=8, MAX_CHUNKS=1):
            with self.assertRaises(ProgramError) as caught:
                shape_parametric.write_record(None, {'program': {}})
        self.assertEqual((caught.exception.code, caught.exception.fix), ('RECORD_LIMIT', 'code'))
        with mock.patch.object(tree_edits, 'new_folder_conflicts', return_value=[
                {'folder': 'Wheels', 'feature': 'Wheels', 'type': 'Boss'}]):
            with self.assertRaises(ProgramError) as caught:
                tree_edits.refuse_folder_conflicts({}, {}, [], {})
        self.assertEqual((caught.exception.code, caught.exception.fix), ('FOLDER_NAME_TAKEN', 'code'))

    def test_a_draft_that_is_too_large(self):
        with mock.patch.object(shape_draft, 'MAX_DRAFT_POINTS', 3):
            self.told(refused('x = 1\n' + PLATE.replace('Plate', 'Large')), 'DRAFT_COMPLEXITY_LIMIT', line=2,
                      component='Large')

    def test_the_programs_of_assemblies(self):
        part = ("asm = assembly('A')\n"
                "p = asm.part_from_program('p', output_path='p.SLDPRT', code='''{}''')\n")
        with tempfile.TemporaryDirectory() as folder:
            for code, error, line, component in (
                    ("asm = assembly('A')\nasm.prat('p', 'p.SLDPRT')", 'PROGRAM_EXCEPTION', 2, None),
                    ("asm = assembly('A'\n", 'PROGRAM_SYNTAX', 1, None),
                    ("asm = assembly('A')", 'INVALID_PROGRAM', None, None),
                    ("asm = assembly('A')\nasm.part('p', 'p.SLDPRT')", 'COMPONENT_FILE_NOT_FOUND', None, None),
                    ("asm = assembly('A')\nasm.check.clearance('a', 'b', min=1)", 'UNKNOWN_COMPONENT', 2, 'a'),
                    (part.format("model.box('B', 1, 1, 1)"), 'PROGRAM_EXCEPTION', None, 'p'),
                    # The planner refuses the part: told by the analyze of its assembly.
                    (part.format("t = model.parameter('t', 5)\nmodel.prism('B', [(0, 0), (9, 0), (9, t)], 3)"),
                     'PART_BUILD_FAILED', None, 'p')):
                found = refused(code, output_path=str(Path(folder) / 'A.SLDASM'))
                self.assertEqual((found['code'], found.get('fix'), found['recoverable']), (error, 'code', True), found)
                self.assertEqual(found['details'].get('component'), component, found)
                if line:
                    self.assertEqual(found['details'].get('line'), line, found)

    def test_the_other_tools_that_take_a_program(self):
        wrong = "model.box('B', 1, 1, 1)"
        service = SolidWorksAutomation()
        for answer in (service.print_check('thickness', code=wrong),
                       service.probe_model('sections', source='draft', code=wrong, plane={'axis': 'Y', 'offset_mm': 1}),
                       service.compare_reference('C:/none.png', 'front', code=wrong)):
            self.told(answer['data']['error'], 'PROGRAM_EXCEPTION', line=1)

    def test_the_text_of_checks(self):
        """inspect_model(checks=...) runs a text too; what it refuses reaches the answer with its mark."""
        with self.assertRaises(ProgramError) as caught:
            live_checks.program_for("asm.check.clearence('a', 'b')", None, {'a': {'name': 'a'}, 'b': {'name': 'b'}})
        self.assertEqual((caught.exception.code, caught.exception.fix), ('PROGRAM_EXCEPTION', 'code'))
        service = SolidWorksAutomation()
        with mock.patch('solidworks_mcp.automation.model_inspection.inspect_model', side_effect=caught.exception):
            self.told(service.inspect_model('C:/a.SLDASM', 'current')['data']['error'], 'PROGRAM_EXCEPTION', line=1)

    def test_a_missing_argument_is_not_the_program(self):
        """A relative file without output_path: the program is right, an argument is missing."""
        found = refused("asm = assembly('A')\nasm.part('p', 'parts/p.SLDPRT')")
        self.assertEqual((found['code'], found.get('fix')), ('INVALID_PATH', None))


if __name__ == '__main__':
    unittest.main()
