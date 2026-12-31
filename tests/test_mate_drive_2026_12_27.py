"""A mechanism driven by one of its mates and the gear mate; no SolidWorks."""
import math
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from solidworks_mcp.automation import assembly_program as programs  # noqa: E402
from solidworks_mcp.automation import mate_drive as drives  # noqa: E402
from solidworks_mcp.automation import mate_rules  # noqa: E402
from solidworks_mcp.automation.assembly_transforms import matrix16  # noqa: E402
from solidworks_mcp.automation.motion_rules import MotionError  # noqa: E402
from solidworks_mcp.shape_program import ProgramError  # noqa: E402

GROUND, CRANK, COUPLER, ROCKER = 100., 40., 90., 60.


def at(x, y, degrees):
    return matrix16((x, y, 0), [('z', degrees)])


class FourBar:
    """A four-bar linkage as SolidWorks solves it: from where it stands to the nearest of its two branches."""

    def __init__(self, start=60., flips_at=None, sticks_at=None):
        self.value, self.upper = start, True
        self.flips_at, self.sticks_at = flips_at, sticks_at
        self.calls = []

    def places(self):
        a = math.radians(self.value)
        ax, ay = CRANK * math.cos(a), CRANK * math.sin(a)
        d = math.hypot(GROUND - ax, -ay)
        along = (COUPLER**2 - ROCKER**2 + d * d) / (2 * d)
        off = math.sqrt(COUPLER**2 - along**2) * (1. if self.upper else -1.)
        ux, uy = (GROUND - ax) / d, -ay / d
        bx, by = ax + along * ux - off * uy, ay + along * uy + off * ux
        return {'ground': at(0, 0, 0), 'crank': at(0, 0, self.value),
                'coupler': at(ax, ay, math.degrees(math.atan2(by - ay, bx - ax))),
                'rocker': at(GROUND, 0, math.degrees(math.atan2(by, bx - GROUND)))}

    def go(self, value):
        self.calls.append(round(value, 6))
        if self.sticks_at is not None and value > self.sticks_at:
            return 'mate error 47'
        if self.flips_at is not None and (self.value - self.flips_at) * (value - self.flips_at) < 0:
            self.upper = not self.upper
        self.value = value
        return None

    def put(self, places, value):
        self.value = value
        for upper in (True, False):
            self.upper = upper
            if drives.farthest(self.places(), places)[0] < 1e-6:
                return


class DriveTests(unittest.TestCase):
    def test_a_four_bar_linkage_goes_through_ten_positions_without_a_jump(self):
        found = drives.drive(FourBar(), [60 + 11 * k for k in range(1, 11)], 2.)
        self.assertIsNone(found['jump'])
        self.assertIsNone(found['failed'])
        self.assertEqual(len(found['marks']), 10)
        self.assertEqual(found['path'][found['marks'][3]]['value'], 104.)
        self.assertAlmostEqual(found['path'][-1]['value'], 170.)
        # No step is longer than asked.
        values = [row['value'] for row in found['path']]
        self.assertLessEqual(max(b - a for a, b in zip(values, values[1:])), 2.0001)

    def test_a_swapped_branch_is_a_branch_jump(self):
        found = drives.drive(FourBar(flips_at=101.3), [170], 2.)
        self.assertIsNotNone(found['jump'])
        low, high = found['jump']['between']
        self.assertLess(low, 101.3)
        self.assertGreater(high, 101.3)
        self.assertLess(high - low, .1)
        self.assertGreater(found['jump']['moved_mm'], 50.)
        self.assertIn(found['jump']['component'], ('rocker', 'coupler'))
        # The path ends where the chain still was on its branch.
        self.assertLess(found['path'][-1]['value'], 101.3)

    def test_a_jump_in_the_first_step_is_found_too(self):
        found = drives.drive(FourBar(flips_at=61.3), [90], 2.)
        self.assertIsNotNone(found['jump'])
        self.assertEqual(len(found['path']), 1)

    def test_a_quick_but_smooth_stretch_is_no_jump(self):
        class Quick(FourBar):
            """A link that runs through 60 degrees within four degrees of the drive."""

            def places(self):
                turned = 60. / (1. + math.exp(-(self.value - 100.) * 2.))
                return {'a': at(0, 0, self.value), 'b': at(50, 0, turned)}

            def put(self, places, value):
                self.value = value
        found = drives.drive(Quick(start=60.), [140], 2.)
        self.assertIsNone(found['jump'])
        self.assertAlmostEqual(found['path'][-1]['value'], 140.)

    def test_a_value_the_solver_refuses_ends_the_path(self):
        found = drives.drive(FourBar(sticks_at=80.), [70, 100], 2.)
        self.assertEqual(found['failed']['error'], 'mate error 47')
        self.assertEqual(len(found['marks']), 1)
        self.assertLessEqual(found['path'][-1]['value'], 80.)

    def test_the_budget_stops_between_two_steps(self):
        answers = iter([None] * 5 + ['BUDGET'] * 100)
        found = drives.drive(FourBar(), [170], 2., stop=lambda: next(answers))
        self.assertEqual(found['stopped'], 'BUDGET')
        self.assertEqual(len(found['path']), 6)

    def test_too_many_steps_are_refused_before_anything_moves(self):
        solver = FourBar()
        with self.assertRaises(MotionError) as caught:
            drives.drive(solver, [170], .01)
        self.assertEqual(caught.exception.code, 'PATH_TOO_LONG')
        self.assertEqual(solver.calls, [])


class SolvedPathTests(unittest.TestCase):
    def path(self, values, **options):
        solver = FourBar(**options)
        return drives.drive(solver, values, 2.)['path']

    def test_between_two_solved_positions_the_turn_goes_on(self):
        path = self.path([64])
        places_at, value_at = drives.interpolated(path)
        self.assertAlmostEqual(value_at(.5), 61.)
        self.assertAlmostEqual(drives.moved_mm(places_at(.5)['crank'], at(0, 0, 61.)), 0., places=6)
        self.assertEqual(places_at(2.)['rocker'], path[2]['places']['rocker'])
        self.assertEqual(places_at(0.)['rocker'], path[0]['places']['rocker'])

    def test_what_moves_as_one_body_is_one_group(self):
        path = self.path([80])
        noise = 0.
        for row in path:                    # a cap on the crank, with the noise of a solver
            noise = 1e-6 - noise
            row['places']['cap'] = [v + noise * 1e-3 for v in row['places']['crank']]
            row['places']['stand'] = [v + noise * 1e-3 for v in row['places']['ground']]
        found = drives.groups(path)
        self.assertEqual(found['ground'], frozenset())
        self.assertEqual(found['stand'], frozenset())
        self.assertEqual(found['cap'], found['crank'])
        self.assertEqual(len({found['crank'], found['coupler'], found['rocker']}), 3)

    def test_the_drive_says_how_fast_the_mechanism_runs(self):
        facts = drives.drive_facts(self.path([170]), ['coupler', 'crank', 'rocker'])
        self.assertEqual((facts['from'], facts['to']), (60., 170.))
        self.assertGreater(facts['fastest']['mm_per_unit'], .5)

    def test_the_torque_of_a_lever_and_its_dead_point(self):
        # A weight of 1 kg 100 mm out on a lever turned from 30 to 150 degrees, gravity along -Y.
        path = [{'value': float(value), 'places': {'lever': at(0, 0, value)}} for value in range(30, 151, 2)]
        load = drives.drive_load(path, {'lever': (1., [100., 0., 0.])}, [0., -1., 0.], 'angle')
        at_first, first = load['torque_nmm'][0]
        self.assertAlmostEqual(first, 9.80665 * 100. * math.cos(math.radians(at_first)), delta=1.)
        self.assertEqual(load['dead_points'], [90.0])
        self.assertAlmostEqual(abs(load['largest_torque_nmm']['value']), 9.80665 * 100 * math.cos(math.radians(31)),
                               delta=1.)
        path = [{'value': float(value), 'places': {'plate': matrix16((0, value, 0), None)}} for value in range(5)]
        load = drives.drive_load(path, {'plate': (2., [0., 0., 0.])}, [0., -1., 0.], 'distance')
        self.assertAlmostEqual(load['force_n'][0][1], 2 * 9.80665, places=3)
        self.assertNotIn('dead_points', load)

    def test_a_gear_is_measured_from_the_line_between_its_axes(self):
        side = lambda name: {'component': name, 'point': [0., 0., 0.], 'direction': [0., 0., 1.]}
        gear = {'name': 'pair', 'ratio': .5, 'reverse': False, 'a': side('small'), 'b': side('large')}
        path = [{'value': float(v), 'places': {'small': at(0, 0, v), 'large': at(60, 0, -v / 2.)}} for v in range(0, 30, 2)]
        row = drives.gear_ratios(path, [gear])[0]
        self.assertTrue(row['holds'])
        self.assertAlmostEqual(row['measured'], -.5, places=6)
        # The same turns with the mate told to turn both the same way, and a mate that does nothing.
        self.assertFalse(drives.gear_ratios(path, [{**gear, 'reverse': True}])[0]['holds'])
        idle = [{**row, 'places': {**row['places'], 'large': at(60, 0, 0)}} for row in path]
        self.assertFalse(drives.gear_ratios(idle, [gear])[0]['holds'])
        # Neither side turns: nothing can be told.
        still = [{**row, 'places': {'small': at(0, 0, 0), 'large': at(60, 0, 0)}} for row in path]
        self.assertIsNone(drives.gear_ratios(still, [gear])[0]['holds'])
        # A planet on an arm: both turn with the arm by v, the planet by -v / 2 more.
        carried = [{'value': float(v), 'places': {'small': at(0, 0, 2 * v), 'large': at(
            60 * math.cos(math.radians(v)), 60 * math.sin(math.radians(v)), v - v / 2.)}} for v in range(0, 30, 2)]
        self.assertTrue(drives.gear_ratios(carried, [gear])[0]['holds'])


class NativeValueTests(unittest.TestCase):
    def test_a_hinge_is_driven_by_its_signed_angle(self):
        mate = {'kind': 'angle', 'value': 100., 'min': 5., 'max': 120.,
                'hinge': {'value': 10., 'min': -85., 'max': 30.}, 'resolved_hinge': {'offset_deg': 90.}}
        self.assertAlmostEqual(drives.native_value(mate, -85.), 5.)
        self.assertAlmostEqual(drives.native_value(mate, 30.), 120.)
        self.assertEqual(drives.drive_range(mate), (-85., 30.))

    def test_a_distance_keeps_its_side(self):
        self.assertEqual(drives.native_value({'kind': 'distance', 'value': -8.}, -8.), 8.)
        self.assertEqual(drives.drive_range({'kind': 'distance', 'value': -8., 'min': 2., 'max': 20.}), (-20., -2.))
        self.assertEqual(drives.drive_range({'kind': 'distance', 'value': 8.}), (0., math.inf))
        self.assertEqual(drives.drive_range({'kind': 'angle', 'value': 30.}), (0., 180.))

    def solver(self, mate, native):
        solver = drives.MateSolver.__new__(drives.MateSolver)
        solver.program_mate = mate
        return solver._program_value(native)

    def test_the_value_read_back_is_the_one_of_the_program(self):
        hinge = {'kind': 'angle', 'hinge': {'value': -20., 'min': -85., 'max': 30.},
                 'resolved_hinge': {'offset_deg': 90., 'signed': [-85., 30.]}}
        self.assertAlmostEqual(self.solver(hinge, 70.), -20.)
        self.assertAlmostEqual(self.solver({'kind': 'distance', 'value': -8.}, 8.), -8.)
        self.assertAlmostEqual(self.solver({'kind': 'angle', 'value': 40.}, 40.), 40.)


PROGRAM = """asm = assembly('Tower')
a = asm.part('a', 'A.SLDPRT', fixed=True)
b = asm.part('b', 'B.SLDPRT', at=(0, 0, 5))
c = asm.part('c', 'C.SLDPRT', at=(60, 0, 5))
asm.mate.concentric(a.port('p'), b.port('p'))
asm.mate.angle(a.plane('Top'), b.plane('Top'), 30, name='swing', min=5, max=170)
asm.mate.distance(a.plane('Front'), c.plane('Front'), 5, name='lift')
{extra}
"""


class StatementTests(unittest.TestCase):
    def compiled(self, extra):
        with patch('os.path.isfile', return_value=True), patch.object(programs, 'draft_of', return_value=None):
            return programs.run_assembly_program(PROGRAM.format(extra=extra), folder='C:/x')

    def refused(self, extra, code):
        with self.assertRaises(ProgramError) as caught:
            self.compiled(extra)
        self.assertEqual(caught.exception.code, code)
        return str(caught.exception)

    def test_a_motion_of_a_mate(self):
        check = self.compiled("asm.check.motion(mate='swing', values=[30, 90, 170], gravity=(0, -2, 0))")['checks'][0]
        self.assertEqual((check['kind'], check['mate'], check['values']), ('mate_motion', 'swing', [30., 90., 170.]))
        self.assertEqual((check['step'], check['gravity']), (2., [0., -1., 0.]))
        self.assertEqual(programs.check_label(check), 'motion swing')

    def test_refusals_name_the_mates_and_the_range(self):
        self.assertIn("'swung'", self.refused("asm.check.motion(mate='swung', values=[30])", 'UNKNOWN_MATE'))
        self.assertIn('5 to 170', self.refused("asm.check.motion(mate='swing', values=[1])", 'INVALID_CHECK'))
        self.assertIn('concentric', self.refused("asm.check.motion(mate='concentric_a_b', values=[1])", 'INVALID_CHECK'))
        self.refused("asm.check.motion(mate='swing')", 'INVALID_CHECK')
        self.refused("asm.check.motion(mate='swing', values=[30], angles=[1])", 'INVALID_CHECK')
        self.refused("asm.check.motion('j', values=[30])", 'INVALID_CHECK')

    def test_a_gear_takes_a_number_or_the_teeth(self):
        found = self.compiled("asm.mate.gear(b.port('p'), c.port('p'), ratio=(20, 40), reverse=True, name='pair')")
        mate = found['mates'][-1]
        self.assertEqual((mate['kind'], mate['value'], mate['reverse'], mate['name']), ('gear', .5, True, 'pair'))
        self.refused("asm.mate.gear(b.port('p'), c.port('p'), ratio=0)", 'INVALID_MATE')
        self.refused("asm.mate.gear(b.port('p'), c.port('p'), ratio=(0, 3))", 'INVALID_MATE')
        self.refused("asm.mate.gear(b.plane('Top'), c.port('p'), ratio=2)", 'INVALID_MATE')

    def test_the_draft_says_who_measures_it(self):
        program = self.compiled("asm.check.motion(mate='swing', values=[90])")
        for component in program['components']:
            component['path'] = component['name']
        with patch.object(programs, 'draft_of', return_value=None):
            answer = programs.draft(program)
        self.assertIn('SolidWorks', answer['checks'][0]['method'])

    def test_a_change_of_the_margin_is_in_the_baseline(self):
        before = [{'kind': 'mate_motion', 'mate': 'swing', 'passed': True, 'margin_mm': 3.}]
        after = [{'kind': 'mate_motion', 'mate': 'swing', 'passed': False, 'margin_mm': 1.}]
        changed = programs.compare_checks(before, after)['changed'][0]
        self.assertEqual((changed['check'], changed['margin_mm']), ('motion swing', [3., 1.]))


class GearRuleTests(unittest.TestCase):
    def test_a_gear_ties_two_axes_and_any_placement_meets_it(self):
        self.assertEqual(mate_rules.roles('gear', 'port', 'axis'), ('axis', 'axis'))
        with self.assertRaises(mate_rules.MateError):
            mate_rules.roles('gear', 'plane', 'axis')
        self.assertEqual(mate_rules.check_value('gear', 3), 3.)
        axis = {'kind': 'axis', 'point': [0, 0, 0], 'direction': [0, 0, 1]}
        measured = mate_rules.measure('gear', axis, {**axis, 'point': [60, 0, 0], 'direction': [1, 0, 0]}, 2.)
        self.assertEqual(mate_rules.meets('gear', measured), (True, None))

    def test_the_ratio_goes_in_as_a_fraction(self):
        from types import SimpleNamespace
        from solidworks_mcp.automation.assembly_mates import set_gear
        for same_way in (False, True):
            data = SimpleNamespace()
            set_gear(data, 1 / 3, same_way)
            self.assertEqual((data.GearRatioNumerator, data.GearRatioDenominator, data.Reverse), (1., 3., same_way))


if __name__ == '__main__':
    unittest.main()
