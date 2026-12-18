"""Math of shape programs: sin, cos and sqrt of plain numbers are plain numbers (6.44), as tan, hypot, radians and
degrees always were; with a parameter they stay expressions that follow it into native equations."""
import json
import math
import unittest

from solidworks_mcp.automation.shape_working_view import changed_components
from solidworks_mcp.shape_equations import plan_recipes
from solidworks_mcp.shape_program import ProgramError, run_program
from solidworks_mcp.shape_reconcile import reconcile_plan

DIMS = {'H': 'D1@ShapeParameters'}
# A program as it compiled before 6.44, when sin, cos and sqrt of numbers gave expressions (model.sin still does).
BEFORE = ("H = model.parameter('H', 30)\n"
          "model.tube('T', [(0, 0, 0), (H * model.sin(0.5), 3 * model.cos(0.2), model.sqrt(2.0))], 2)\n"
          "model.plane('P', origin=(10 * model.sin(0.5), 0, 0), normal=(0, 1, 0))\n"
          "model.rounded_prism('B', 4 * model.sqrt(2.0), 6, 4, 0, center=(0, 20 * model.cos(0.3), 0))\n"
          "model.sectioned_solid('L', [(0, 10 * model.sin(1.0), 8), (30, 12, 10 * model.cos(0.4))], axis='X', "
          "origin=(0, 40, 0))\n")
AFTER = BEFORE.replace('model.sin', 'sin').replace('model.cos', 'cos').replace('model.sqrt', 'sqrt')


class NumbersTests(unittest.TestCase):
    def test_numbers_give_numbers_a_helper_can_compare(self):
        # Found writing car-body-lite: each of these raised TypeError on an expression.
        program = run_program(
            "s = sin(0.5)\n"
            "assert isinstance(s, float) and s > 0\n"
            "assert abs(sqrt(4.0)) == 2 and abs(sqrt(4) ** 0.5 - 2 ** 0.5) < 1e-12\n"
            "assert cos(0) == 1 and abs(sin(radians(30)) - 0.5) < 1e-12 and isinstance(cos(pi / 3), float)\n"
            "corner = max([(cos(radians(a)), a) for a in range(0, 360, 45)])\n"
            "print(round(sin(radians(90)), 9), corner[1])\n"
            "model.dome('D', 5 * sqrt(4), 4)\n")
        self.assertEqual(program['stdout'].split(), ['1.0', '0'])
        self.assertEqual(program['nodes'][0]['geometry']['radius'], 10.0)

    def test_a_parameter_stays_an_expression_in_the_native_equation(self):
        program = run_program("H = model.parameter('H', 30)\n"
                              "x = sin(H / 100)\n"
                              "assert not isinstance(x, float)\n"
                              "model.tube('T', [(0, 0, 0), (10 * sin(H / 100), 10 * cos(H / 100), sqrt(H))], 2)\n")
        path = next(s for s in plan_recipes(program, DIMS)[0]['sketches'] if s['name'] == 'T_Path1')
        xyz = path['curves'][0]['xyz']
        self.assertIn('sin(', xyz[0])
        self.assertIn('cos(', xyz[1])
        self.assertIn('sqr(', xyz[2])
        self.assertTrue(all('"D1@ShapeParameters"' in text for text in xyz), xyz)
        end = program['nodes'][0]['geometry']['points'][1]
        for value, expected in zip(end, (10 * math.sin(.3), 10 * math.cos(.3), math.sqrt(30))):
            self.assertAlmostEqual(value, expected, places=12)
        # A comparison is decided at the parameter values and named.
        branched = run_program("H = model.parameter('H', 30)\nflag = sin(H) > 0\nmodel.dome('D', 5, 4)\n")
        self.assertEqual([item['line'] for item in branched['branches']], [2])

    def test_the_square_root_of_a_negative_number_names_its_line(self):
        with self.assertRaises(ProgramError) as raised:
            run_program("model.dome('D', 5, 4)\nx = sqrt(-1)\n")
        self.assertEqual((raised.exception.code, raised.exception.details.get('line')), ('PROGRAM_EXCEPTION', 2))


class SavedPartTests(unittest.TestCase):
    def test_a_part_saved_before_keeps_every_component_on_its_next_edit(self):
        # An edit plans from the program stored in the part (compiled by the older code) and the new one.
        before, after = run_program(BEFORE), run_program(AFTER)
        self.assertEqual(before['nodes'], after['nodes'])               # the evaluated geometry, to the bit
        self.assertEqual(changed_components(before, after), [])
        plan = reconcile_plan(plan_recipes(before, DIMS), plan_recipes(after, DIMS))
        self.assertEqual((plan['build'], plan['remove']), ([], []))
        # program_hash is taken from the expression graph, which no longer holds sin(0.5) as an expression.
        self.assertNotEqual(before['program_hash'], after['program_hash'])
        self.assertIn('"sin"', json.dumps(before['source_graph']))
        self.assertNotIn('"sin"', json.dumps(after['source_graph']))


if __name__ == '__main__':
    unittest.main()
