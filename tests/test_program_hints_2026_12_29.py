"""A misspelt name or argument in a program is answered with the right one (solidworks_mcp/program_hints.py)."""
import unittest

from solidworks_mcp.automation import live_checks
from solidworks_mcp.automation.assembly_program import run_assembly_program
from solidworks_mcp.error_actions import recovery_actions
from solidworks_mcp.program_hints import names_of
from solidworks_mcp.shape_program import ProgramError, ShapeProgram, run_program

PLATE = "p = model.prism('P', [(0, 0), (10, 0), (10, 10)], 2)\n"


def refused(run, code):
    try:
        run(code)
    except ProgramError as exc:
        return exc
    raise AssertionError('not refused: ' + code)


class ShapeNames(unittest.TestCase):
    def test_what_the_wrong_name_should_have_been(self):
        rows = {"model.cube('A', 1)\n": ['model.prism'], "model.cylinder('A', 1)\n": ['model.tube'],
                PLATE + "model.union('U', [p])\n": ['model.combine'], "model.chamfre('C', 'P', 1)\n": ['model.chamfer'],
                "prism('A', [(0, 0), (1, 0), (1, 1)], 1)\n": ['model.prism'], "sphere('A', 1)\n": ['model.ellipsoid'],
                "arm = 1\nx = arms\n": ['arm'], PLATE + "p.fillet(1)\n": ['model.fillet'],
                PLATE + "p.translate(1)\n": ['model.place']}
        for code, meant in rows.items():
            with self.subTest(code):
                found = refused(run_program, code)
                self.assertEqual(found.code, 'PROGRAM_EXCEPTION')
                self.assertEqual(found.details['did_you_mean'][:1], meant)
                self.assertIn(meant[0], str(found))

    def test_arguments(self):
        found = refused(run_program, "model.prism('A', [(0, 0), (1, 0), (1, 1)], 1, centre=(0, 0, 0))\n")
        self.assertEqual(found.details['did_you_mean'], ['center'])
        self.assertTrue(found.details['signature'].startswith('prism(name, points, depth, *, center='))
        self.assertEqual(found.details['call'], 'model.prism')
        for code in ("model.prism('A', [(0, 0), (1, 0), (1, 1)])\n", "model.prism('A', [(0, 0), (1, 0), (1, 1)], 1, 2, 3)\n"):
            found = refused(run_program, code)
            self.assertIn('prism(name, points, depth', str(found))
            self.assertNotIn('did_you_mean', found.details)

    def test_an_argument_of_a_kind_the_constructor_does_not_take(self):
        """The name left out is the usual case: the error came from the middle of the constructor and named neither it nor
        its arguments."""
        rows = {PLATE + "model.plane_cut(p, (0, 0, 0), (0, 0, 1), 5)\n": 'plane_cut(name, component, point, normal',
                "model.torus('T', (0, 0, 0), 5)\n": 'torus(name, radius, tube_radius',
                "def rod(at):\n    return model.tube('R', at, 2)\nrod(5)\n": 'tube(name, points, radius',
                "model.knit('K', 5)\n": 'knit(name, sheets'}
        for code, signature in rows.items():
            with self.subTest(code):
                found = refused(run_program, code)
                self.assertTrue(found.details['signature'].startswith(signature), found.details['signature'])
                self.assertIn('; in model.' + signature, str(found))
                self.assertEqual(found.details['call'], 'model.' + signature.split('(')[0])

    def test_a_parameter_made_of_others_and_a_thread_without_pitch(self):
        found = refused(run_program, "s = model.parameter('s', 4)\nh = model.parameter('h', s / 2)\n")
        self.assertEqual((found.code, found.details['parameter'], found.details['line']), ('INVALID_PARAMETER', 'h', 2))
        self.assertIn("parameter 's'", str(found))
        rod = "model.tube('R', [(0, 0, 0), (0, 20, 0)], 5)\n"
        found = refused(run_program, rod + "model.thread('T', 'R', radius=5, pitch=0, length=10, depth=.5)\n")
        self.assertEqual(found.code, 'INVALID_THREAD')

    def test_a_pattern_that_lacks_a_size(self):
        rows = (("model.relief('R', p, 'Front', pattern={'kind': 'brick', 'size': 3}, region=(0, 0, 5, 5))\n",
                 'INVALID_PATTERN', ('needs course and brick', 'bed_joint', 'size says nothing')),
                ("model.relief('R', p, 'Front', pattern={'kind': 'lines', 'pitch': (3, 3)}, region=(0, 0, 5, 5))\n",
                 'INVALID_NUMBER', ("'R': pitch of the pattern",)),
                ("model.pattern_inlay('R', p, 'Front', (0, 0, 5, 5), 1, pattern={'kind': 'stripes', 'width': 1}, "
                 "colors=['#fff', '#000'])\n", 'INVALID_PATTERN', ('needs pitch',)))
        for line, code, parts in rows:
            with self.subTest(line):
                found = refused(run_program, PLATE + line)
                self.assertEqual((found.code, found.details['component'], found.details['line']), (code, 'R', 2))
                for part in parts:
                    self.assertIn(part, str(found))

    def test_errors_nothing_can_be_said_about(self):
        for code in ("x = 1 / 0\n", "x = [1]\nx.push(2)\n", "def f(a):\n    return a\nf(b=1)\n", "x = {}['a']\n",
                     "x = 'text'.shorter()\n", "x = 1 + 'a'\n"):
            with self.subTest(code):
                found = refused(run_program, code)
                self.assertEqual(set(found.details) & {'did_you_mean', 'signature', 'allowed'}, set())
                self.assertTrue(str(found).endswith(f"(line {found.details['line']})"), str(found))
        found = refused(run_program, "model.frobnicate(1)\n")
        self.assertIn("model_api_lookup('cheatsheet')", str(found))

    def test_every_other_name_points_at_one_that_exists(self):
        from solidworks_mcp import program_hints
        from solidworks_mcp.automation import assembly_program
        for kind, called in program_hints.CALLED.items():
            owner = ShapeProgram if kind == 'ShapeProgram' else getattr(assembly_program, kind)
            for wrong, right in called.items():
                self.assertTrue(callable(getattr(owner, right, None)), f'{kind}.{right}')
                self.assertFalse(hasattr(owner, wrong), f'{kind}.{wrong} exists')
                self.assertNotIn(right, program_hints.INTERNAL)


class AssemblyNames(unittest.TestCase):
    TOP = "asm = assembly('Top')\n"

    def test_checks_and_mates(self):
        rows = {'asm.check.seated()\n': ['asm.check.seating'], 'asm.check.interference()\n': ['asm.check.no_interference'],
                "asm.component('a', 'a.SLDPRT')\n": ['asm.part'], 'asm.mate.gearing(1, 2)\n': ['asm.mate.gear'],
                'asm.check.no_interference(min_clearance_mm=.1)\n': ['min_clearance']}
        for code, meant in rows.items():
            with self.subTest(code):
                found = refused(run_assembly_program, self.TOP + code)
                self.assertEqual((found.details['line'], found.details['did_you_mean']), (2, meant))
        found = refused(run_assembly_program, self.TOP + 'asm.check.frob()\n')
        self.assertIn('no_interference', found.details['allowed'])
        self.assertIn('seating', str(found))

    def test_checks_asked_of_an_open_assembly(self):
        found = refused(lambda text: live_checks.program_for(text, None, {'a-1': {'name': 'a-1', 'path': r'D:\a.SLDPRT'}}),
                        'check.clearence(1, 2)')
        self.assertEqual(found.details['did_you_mean'], ['asm.check.clearance'])

    def test_every_constructor_has_a_text_the_advice_can_point_at(self):
        from solidworks_mcp.automation.shape_service import API
        self.assertEqual([name for name in names_of(ShapeProgram({}, None)) if f'model.{name}' not in API['constructors']], [])

    def test_what_programs_do_not_see(self):
        program = ShapeProgram({}, None)
        self.assertNotIn('compile', names_of(program))
        self.assertIn('prism', names_of(program))


class NextCall(unittest.TestCase):
    def test_topic_of_the_advice(self):
        shape = recovery_actions('PROGRAM_EXCEPTION', 'execute_model_code', {'output_path': r'D:\a.SLDPRT'},
                                 {'line': 3, 'did_you_mean': ['model.tube']})
        self.assertEqual(shape[0]['arguments']['topic'], 'model.tube')
        plain = recovery_actions('PROGRAM_EXCEPTION', 'execute_model_code', {'output_path': r'D:\a.SLDPRT'},
                                 {'line': 3, 'did_you_mean': ['center']})
        self.assertEqual(plain[0]['arguments']['topic'], 'index')
        assembly = recovery_actions('PROGRAM_EXCEPTION', 'execute_model_code', {'document_path': r'D:\a.SLDASM'}, {'line': 3})
        self.assertEqual(assembly[0]['arguments']['topic'], 'assembly')
        # The argument is wrong and the constructor is known: its text is the answer, not the list of all.
        wrong = refused(run_program, "model.prism('A', [(0, 0), (1, 0), (1, 1)], 1, centre=(0, 0, 0))\n")
        for target in ({}, {'output_path': r'D:\a.SLDPRT'}):
            found = recovery_actions('PROGRAM_EXCEPTION', 'execute_model_code', target, wrong.details)
            self.assertEqual(found[0]['arguments']['topic'], 'model.prism')
            self.assertIn('model.prism is described here', found[0]['why'])
        for code in ('asm.check.seated()\n', 'asm.check.no_interference(min_clearance_mm=.1)\n'):
            wrong = refused(run_assembly_program, AssemblyNames.TOP + code)
            found = recovery_actions('PROGRAM_EXCEPTION', 'execute_model_code', {}, wrong.details)
            self.assertEqual(found[0]['arguments']['topic'], 'assembly')


if __name__ == '__main__':
    unittest.main()
