"""Positions of a mechanism, a way in and room for a tool in assembly programs: no SolidWorks."""

import math
import tempfile
import unittest

from solidworks_mcp.automation import assembly_program as programs
from solidworks_mcp.automation import pose_checks as poses
from solidworks_mcp.automation.assembly_transforms import apply, matrix16
from solidworks_mcp.automation.motion_rules import MotionError, compose
from solidworks_mcp.shape_program import ProgramError


def prism(name, points, low, high):
    """The text of a prism over points (x, y) from z = low to high."""
    return f"{name} = model.prism('{name}', {points}, {high - low}, center=(0, 0, {(low + high) / 2}))\n"


def rod(name, radius, low, high):
    """The text of a cylinder about the Y axis from y = low to high."""
    return f"{name} = model.tube('{name}', [(0, {low}, 0), (0, {high}, 0)], {radius})\n"


def box(width, height, depth, name='Body', at=(0., 0., 0.)):
    """The text of a shape program: a block with its low corner at at."""
    x, y, z = at
    return prism(name, [(x, y), (x + width, y), (x + width, y + height), (x, y + height)], z, z + depth)


def combine(name, operation, first, *others):
    return f"{name} = model.combine('{name}', [{', '.join((first,) + others)}], operation='{operation}')\n"


def analysed(body, **parts):
    """The draft of an assembly program whose parts are built by the shape programs parts."""
    lines = ["asm = assembly('T')"]
    for name, (code, at) in parts.items():
        lines.append(f"{name} = asm.part_from_program({name!r}, code={code!r}, output_path='{name}.SLDPRT', at={at})")
    with tempfile.TemporaryDirectory() as folder:
        program = programs.run_assembly_program('\n'.join(lines) + '\n' + body, None, folder)
        programs.resolve(program, folder)
        return program, programs.draft(program)


class MechanismTests(unittest.TestCase):
    """Joints that move together."""

    JOINTS = [{'name': 'swing', 'moving': ['arm', 'tower'], 'kind': 'turn', 'point': [0., 0., 0.],
               'direction': [0., 0., 1.]},
              {'name': 'tilt', 'moving': ['tower'], 'kind': 'turn', 'entity': {'component': 'arm'},
               'point': [100., 0., 0.], 'direction': [0., 0., 1.]}]

    def mechanism(self, joints=None):
        return poses.Mechanism(joints or self.JOINTS, lambda joint: (joint['point'], joint['direction']))

    def test_a_joint_on_a_moved_component_goes_with_it(self):
        found = self.mechanism().deltas({'swing': 90, 'tilt': -90})
        # The tip of the arm goes to (0, 100); the tower turns back about it and stays upright.
        self.assertEqual([round(v, 6) for v in apply(found['arm'], (100., 0., 0.))], [0., 100., 0.])
        self.assertEqual([round(v, 6) for v in apply(found['tower'], (100., 10., 0.))], [0., 110., 0.])

    def test_components_of_one_group_do_not_move_against_each_other(self):
        mechanism = self.mechanism()
        self.assertNotEqual(mechanism.group('arm'), mechanism.group('tower'))
        self.assertEqual(mechanism.group('hull'), frozenset())

    def test_a_screw_rises_by_its_lead(self):
        joint = {'name': 'lock', 'moving': ['knob'], 'kind': 'screw', 'lead': 8., 'point': [0., 0., 0.],
                 'direction': [0., 1., 0.]}
        found = self.mechanism([joint]).deltas({'lock': 90})['knob']
        self.assertAlmostEqual(apply(found, (0., 0., 0.))[1], 2.)

    def test_two_joints_of_the_same_components_act_in_the_order_of_the_program(self):
        lift = {'name': 'lift', 'moving': ['lid'], 'kind': 'slide', 'point': [0., 0., 0.], 'direction': [0., 1., 0.]}
        turn = {'name': 'turn', 'moving': ['lid'], 'kind': 'turn', 'point': [0., 0., 0.], 'direction': [0., 0., 1.]}
        found = self.mechanism([lift, turn]).deltas({'lift': 10, 'turn': 90})['lid']
        # Turned about its own axis, then lifted along the axis of the first joint.
        self.assertEqual([round(v, 6) for v in apply(found, (5., 0., 0.))], [0., 15., 0.])

    def test_joints_that_ride_on_each_other_are_refused(self):
        joints = [{**self.JOINTS[0], 'entity': {'component': 'tower'}, 'moving': ['arm']}, self.JOINTS[1]]
        with self.assertRaises(MotionError) as caught:
            self.mechanism(joints)
        self.assertEqual(caught.exception.code, 'INVALID_JOINT')

    def test_the_values_of_a_standing_mechanism_are_found(self):
        start = {'arm': matrix16((0, 0, 0)), 'tower': matrix16((100, 0, 0), ('y', 30))}
        wanted = {'swing': 100., 'tilt': -35.}
        moved = self.mechanism().deltas(wanted)
        now = {name: compose(moved[name], start[name]) for name in start}
        # The axis of tilt is read where it stands now: on the arm that swing has turned.
        read = [dict(self.JOINTS[0]), {**self.JOINTS[1], 'point': apply(moved['arm'], (100., 0., 0.))}]
        mechanism = self.mechanism(read)
        found = mechanism.settle(start, now)
        self.assertAlmostEqual(found['swing'], 100., places=3)
        self.assertAlmostEqual(found['tilt'], -35., places=3)
        self.assertEqual([round(v, 4) for v in mechanism.joints['tilt']['point']], [100., 0., 0.])

    def test_a_mechanism_at_its_start_stands_at_zero(self):
        start = {'arm': matrix16((0, 0, 0)), 'tower': matrix16((100, 0, 0))}
        self.assertEqual(self.mechanism().settle(start, start), {'swing': 0., 'tilt': 0.})


class PathTests(unittest.TestCase):
    """The positions between the poses."""

    def test_the_steps_are_no_larger_than_asked_and_every_pose_is_met(self):
        mechanism = MechanismTests().mechanism()
        positions, deltas, facts = poses.joint_path(mechanism, [{}, {'swing': 30}, {'tilt': 5}], step=10)
        self.assertEqual(len(positions), 1 + 3 + 1)
        self.assertEqual(facts(1.)['pose'], {'swing': 30., 'tilt': 0.})
        self.assertEqual(facts(2.)['pose'], {'swing': 30., 'tilt': 5.})     # a joint left out stays where it was
        self.assertEqual(facts(.5)['pose']['swing'], 15.)

    def test_a_pose_of_no_joint_is_refused(self):
        with self.assertRaises(MotionError) as caught:
            poses.joint_path(MechanismTests().mechanism(), [{'swin': 3}])
        self.assertEqual(caught.exception.code, 'UNKNOWN_JOINT')

    def test_a_component_goes_from_placement_to_placement(self):
        start = matrix16((0, 0, 0))
        positions, deltas, facts = poses.placement_path(['hook'], start, [
            {'at': (0, 30, 0), 'rotate': ('x', 20)}, {'at': (0, 0, 0), 'rotate': ('x', 20)}, {}], step=5)
        self.assertEqual(len(positions), 1 + 6 + 4)
        self.assertEqual(facts(.5)['at'], [0., 15., 0.])
        self.assertEqual([round(v, 6) for v in deltas(2.)['hook'][:12]], [round(v, 6) for v in start[:12]])

    def test_a_path_of_too_many_positions_is_refused(self):
        with self.assertRaises(MotionError) as caught:
            poses.placement_path(['a'], matrix16(), [{'at': (0, 5000, 0)}, {}], step=1)
        self.assertEqual(caught.exception.code, 'PATH_TOO_LONG')

    def test_a_half_turn_is_split_about_one_axis(self):
        _, deltas, facts = poses.placement_path(['a'], matrix16(), [{}, {'rotate': ('y', 180)}], step=30)
        half = deltas(.5)['a']
        self.assertAlmostEqual(abs(apply(half, (1., 0., 0.))[2]), 1.)
        self.assertAlmostEqual(apply(half, (0., 1., 0.))[1], 1.)


class ProgramTests(unittest.TestCase):
    """The checks of an assembly program on the drafts of its parts."""

    # A foot 12 mm long under a stem, and a window 11.8 mm wide in a plate 2 mm thick.
    HOOK = prism('Hook', [(0, 0), (12, 0), (12, 1), (2, 1), (2, 30), (0, 30)], 0, 10)
    PLATE = (prism('Slab', [(-40, -2), (40, -2), (40, 0), (-40, 0)], -15, 25) +
             prism('Window', [(-.1, -6), (11.7, -6), (11.7, 2), (-.1, 2)], -1, 11) +
             combine('Plate', 'difference', 'Slab', 'Window'))

    def test_a_hook_goes_in_tilted_and_not_straight(self):
        parts = {'plate': (self.PLATE, (0, 0, 0)), 'hook': (self.HOOK, (0, -8, 0))}
        _, straight = analysed("asm.check.path(hook, poses=[{'at': (0, 3, 0)}, {}], step=1)", **parts)
        found = straight['checks'][0]
        self.assertFalse(found['passed'])
        self.assertEqual({found['first_contact']['pairs'][0][key] for key in ('a', 'b')}, {'hook', 'plate'})
        self.assertAlmostEqual(found['first_contact']['at'][1], 0., delta=.02)       # the foot on the plate
        _, tilted = analysed("asm.check.path(hook, poses=[{'at': (0, 8, 0), 'rotate': ('z', -20)}, "
                             "{'at': (0, -8, 0), 'rotate': ('z', -20)}, {}], step=.5)", **parts)
        found = tilted['checks'][0]
        self.assertTrue(found['passed'], found)
        self.assertAlmostEqual(found['margin_mm'], .08, delta=.02)       # 11.7 - (12 cos 20 + sin 20)

    def test_poses_by_name_and_by_values(self):
        arm = prism('Arm', [(-5, -5), (105, -5), (105, 5), (-5, 5)], 0, 10)
        wall = box(10, 40, 10)
        body = ("asm.joint('swing', arm, axis=((0, 0, 0), (0, 0, 1)))\n"
                "asm.pose('up', {'swing': 0})\nasm.pose('folded', {'swing': 90})\n"
                "asm.check.path(['up', 'folded'], step=5)\n"
                "asm.check.path([{'swing': 0}, {'swing': -80}], step=5, name='down')\n")
        program, found = analysed(body, arm=(arm, (0, 0, 0)), wall=(wall, (60, 40, 0)))
        self.assertEqual(program['poses'], {'up': {'swing': 0.}, 'folded': {'swing': 90.}})
        up, down = found['checks']
        self.assertFalse(up['passed'])
        self.assertTrue(down['passed'])
        self.assertEqual(up['pose_names'], ['up', 'folded'])
        # The top edge of the arm (y = 5) meets the corner (70, 40) of the wall: atan(40 / 70) - asin(5 / 80.6).
        touch = math.degrees(math.atan2(40, 70) - math.asin(5 / math.hypot(70, 40)))
        self.assertAlmostEqual(up['first_contact']['pose']['swing'], touch, delta=.1)
        self.assertEqual(down['positions'], 17)

    def test_a_lid_goes_into_its_box_and_a_rib_stops_it(self):
        frame = (prism('Outer', [(-30, 0), (30, 0), (30, 20), (-30, 20)], -30, 30) +
                 prism('Inner', [(-25, 5), (25, 5), (25, 30), (-25, 30)], -25, 25) +
                 combine('Case', 'difference', 'Outer', 'Inner'))
        rib = frame + prism('Rib', [(-26, 16), (-22, 16), (-22, 19), (-26, 19)], -5, 5) + \
            combine('Ribbed', 'union', 'Case', 'Rib')
        lid = box(49.8, 4, 49.8, 'Lid', (-24.9, 0, -24.9))
        body = 'asm.check.insertion(lid, direction=(0, -1, 0), distance=30)\n'
        _, good = analysed(body, case=(frame, (0, 0, 0)), lid=(lid, (0, 5, 0)))
        self.assertTrue(good['checks'][0]['passed'], good['checks'][0])
        _, stopped = analysed(body, case=(rib, (0, 0, 0)), lid=(lid, (0, 5, 0)))
        found = stopped['checks'][0]
        self.assertFalse(found['passed'])
        # The bottom of the lid (y = 5 in place) meets the top of the rib (y = 19) 14 mm before the end.
        self.assertAlmostEqual(found['first_contact']['still_to_go_mm'], 14., delta=.05)

    SCREW = (rod('Head', 3.0, 0, 3) + rod('Shank', 1.5, -12, .2) + combine('Screw', 'union', 'Head', 'Shank') +
             "model.port('head', (0, 3, 0), (0, 1, 0))\n")

    def assembly(self, body, bridge=False):
        plate = (prism('Slab', [(-20, -5), (20, -5), (20, 0), (-20, 0)], -20, 20) + rod('Hole', 1.7, -6, 1) +
                 combine('Plate', 'difference', 'Slab', 'Hole'))
        base = (prism('Block', [(-20, -20), (20, -20), (20, -5), (-20, -5)], -20, 20) + rod('Pilot', 1.25, -15, -4) +
                combine('Base', 'difference', 'Block', 'Pilot'))
        parts = {'plate': (plate, (0, 0, 0)), 'base': (base, (0, 0, 0)), 'screw': (self.SCREW, (0, 0, 0))}
        if bridge:
            parts['bridge'] = (box(40, 4, 10, 'Bridge', (-20, 0, -5)), (0, 25, 0))
        return analysed(body, **parts)[1]['checks'][0]

    def test_a_screwdriver_reaches_a_screw_unless_something_is_over_it(self):
        body = 'asm.check.access(screw, diameter=6, length=80, direction=(0, 1, 0))\n'
        free = self.assembly(body)
        self.assertTrue(free['passed'], free)
        self.assertEqual(free['engagement'][0]['component'], 'base')
        self.assertAlmostEqual(free['engagement'][0]['mm'], 7., delta=.4)      # from y = -12 to y = -5
        self.assertAlmostEqual(free['shank_mm'], 3., delta=.05)
        blocked = self.assembly(body, bridge=True)
        self.assertFalse(blocked['passed'])
        self.assertEqual(blocked['blocked_by'][0]['component'], 'bridge')
        self.assertAlmostEqual(blocked['free_length_mm'], 22., delta=.05)      # the head ends at y = 3

    def test_the_tool_stands_on_a_port(self):
        found = self.assembly("asm.check.access(at=screw.port('head'), tool={'diameter': 5, 'length': 15})\n", True)
        self.assertTrue(found['passed'], found)
        self.assertEqual((found['diameter_mm'], found['length_mm'], found['screw']), (5., 15., 'screw'))

    def test_a_component_without_a_draft_is_left_to_create(self):
        with tempfile.TemporaryDirectory() as folder:
            with open(folder + '/bought.SLDPRT', 'wb') as handle:
                handle.write(b'x')
            program = programs.run_assembly_program(
                "asm = assembly('T')\na = asm.part('a', 'bought.SLDPRT')\nb = asm.part('b', 'bought.SLDPRT', at=(9, 0, 0))\n"
                "asm.check.insertion(a, (1, 0, 0), 5)\n", None, folder)
            programs.resolve(program, folder)
            found = programs.draft(program)['checks'][0]
        self.assertNotIn('passed', found)
        self.assertIn('measured by create', found['method'])


class StatementTests(unittest.TestCase):
    """What the program refuses."""

    def refused(self, body):
        with self.assertRaises(ProgramError) as caught:
            programs.run_assembly_program("asm = assembly('T')\na = asm.part('a', 'a.SLDPRT')\nb = asm.part('b', 'b.SLDPRT')\n"
                                          + body)
        return caught.exception

    def test_wrong_statements_name_what_is_wrong(self):
        joint = "asm.joint('j', a, axis=((0, 0, 0), (0, 0, 1)))\n"
        for body, code in (
                ("asm.joint('j', a, axis=((0, 0, 0), (0, 0, 1)), kind='screw')", 'INVALID_JOINT'),
                ("asm.joint('j', a, axis=((0, 0, 0), (0, 0, 1)), lead=3)", 'INVALID_JOINT'),
                (joint + "asm.pose('p', {'k': 1})", 'UNKNOWN_JOINT'),
                (joint + "asm.pose('p', {'j': 1})\nasm.pose('p', {'j': 2})", 'DUPLICATE_POSE'),
                (joint + "asm.check.path(['p'])", 'UNKNOWN_POSE'),
                (joint + "asm.check.path([{}])", 'INVALID_CHECK'),
                ("asm.check.path(a, poses=[{'to': (0, 0, 0)}])", 'INVALID_CHECK'),
                ("asm.check.insertion(a, (0, 0, 0), 5)", 'INVALID_CHECK'),
                ("asm.check.insertion(a, (0, 1, 0), 5, against=[a])", 'INVALID_CHECK'),
                ("asm.check.access(a)", 'INVALID_CHECK'),
                ("asm.check.access(a, at=b.port('head'))", 'INVALID_CHECK'),
                ("asm.check.access(a, direction=(0, 1, 0), tool={'d': 3})", 'INVALID_CHECK')):
            with self.subTest(body=body):
                self.assertEqual(self.refused(body).code, code)

    def test_a_screw_joint_turns_in_a_motion_check(self):
        knob = rod('Knob', 10, 0, 5)
        stop = box(40, 4, 40, 'Stop', (-20, 0, -20))
        body = ("asm.joint('lock', knob, axis=((0, 0, 0), (0, 1, 0)), kind='screw', lead=8)\n"
                "asm.check.motion('lock', angles=range(0, 361, 30))\n")
        _, found = analysed(body, knob=(knob, (0, 0, 0)), stop=(stop, (0, 9, 0)))
        check = found['checks'][0]
        self.assertFalse(check['passed'])
        # 4 mm of room over the knob: half a turn of a lead of 8 mm.
        self.assertAlmostEqual(check['first_contact']['position'], 180., delta=.5)

    def test_every_check_of_positions_has_a_name_of_its_own(self):
        program = programs.run_assembly_program(
            "asm = assembly('T')\na = asm.part('a', 'a.SLDPRT')\nb = asm.part('b', 'b.SLDPRT')\n"
            "asm.check.insertion(a, (0, 1, 0), 5)\nasm.check.insertion(a, (0, 1, 0), 9)\n")
        self.assertEqual([check['name'] for check in program['checks']], ['insertion_a', 'insertion_a_2'])
        self.assertEqual([programs.check_label(check) for check in program['checks']], ['insertion_a', 'insertion_a_2'])


class CompareTests(unittest.TestCase):
    def test_a_path_that_changed_is_named(self):
        before = [{'kind': 'path', 'name': 'fold', 'passed': True, 'margin_mm': .5}]
        after = [{'kind': 'path', 'name': 'fold', 'passed': False, 'margin_mm': .2,
                  'first_contact': {'position': 1.5, 'pairs': []}}]
        found = programs.compare_checks(before, after)['changed'][0]
        self.assertEqual(found['check'], 'path fold')
        self.assertEqual(found['margin_mm'], [.5, .2])
        self.assertEqual(found['first_contact'], [None, 1.5])


if __name__ == '__main__':
    unittest.main()
