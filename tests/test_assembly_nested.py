"""Subassemblies (6.46.0rc33): the export of an assembly with subassemblies and flexible subassembly components."""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from solidworks_mcp.automation import assembly_delivery as delivery
from solidworks_mcp.automation import build_assembly as builder


def node(name, key, children=()):
    return (name, key, list(children))


class StepInstanceTests(unittest.TestCase):
    def test_a_subassembly_used_twice_is_written_once(self):
        # Probe a1: a block and two instances of a two-part subassembly gave 5 instance records.
        sub = [node('wheelsub-1/pin-1', ('pin', '')), node('wheelsub-1/wheel-1', ('wheel', ''))]
        again = [node('wheelsub-2/pin-1', ('pin', '')), node('wheelsub-2/wheel-1', ('wheel', ''))]
        tree = [node('block-1', ('block', '')), node('wheelsub-1', ('sub', 'Default'), sub),
                node('wheelsub-2', ('sub', 'Default'), again)]
        self.assertEqual(delivery.step_instances_expected(tree), 5)

    def test_parts_only_and_two_levels(self):
        self.assertEqual(delivery.step_instances_expected([node('a-1', ('a', '')), node('b-1', ('b', ''))]), 2)
        inner = [node('s-1/t-1/q-1', ('q', '')), node('s-1/t-1/r-1', ('r', ''))]
        tree = [node('s-1', ('s', ''), [node('s-1/p-1', ('p', '')), node('s-1/t-1', ('t', ''), inner)])]
        self.assertEqual(delivery.step_instances_expected(tree), 1 + 2 + 2)
        # Another configuration of the same file is another definition.
        tree = [node('s-1', ('s', 'A'), [node('s-1/p-1', ('p', ''))]), node('s-2', ('s', 'B'), [node('s-2/p-1', ('p', ''))])]
        self.assertEqual(delivery.step_instances_expected(tree), 2 + 1 + 1)

    def test_the_stl_of_a_nested_component(self):
        self.assertEqual(delivery.stl_name('wheelsub-1/pin-1'), 'components - wheelsub-1 pin-1.stl')
        self.assertEqual(delivery.stl_name('block-1'), 'components - block-1.stl')


class CompactTests(unittest.TestCase):
    def test_a_flexible_subassembly_is_named_in_the_summary(self):
        from solidworks_mcp.shape_responses import compact_assembly
        records = [{'name': 'sub-1', 'file': 'sub.SLDASM', 'children': [{'name': 'sub-1/p-1'}], 'solving': 'flexible'},
                   {'name': 'sub-2', 'file': 'sub.SLDASM', 'children': [{'name': 'sub-2/p-1'}], 'solving': 'rigid'}]
        rows = compact_assembly({'components': records})['components']
        self.assertEqual(rows[0]['solving'], 'flexible')
        self.assertNotIn('solving', rows[1])


class Component(SimpleNamespace):
    def Select4(self, append, data, flag):
        return True


class FlexibleTests(unittest.TestCase):
    def run_flexible(self, item, flexible=True):
        calls = []

        def config(*args):
            calls.append(args)
            item.Solving = args[1]
            return True

        model = SimpleNamespace(ClearSelection2=lambda flag: True, EditRebuild3=lambda: True,
                                SelectionManager=SimpleNamespace(CreateSelectData=None))
        assembly = SimpleNamespace(CompConfigProperties6=config)
        doc = SimpleNamespace()
        with patch.object(builder, '_assembly', return_value=(SimpleNamespace(), doc)), \
                patch.object(builder, '_as_component', return_value=item), \
                patch.object(builder, 'find_component', return_value=item), \
                patch.object(builder, 'typed', side_effect=lambda obj, name: {'IModelDoc2': model,
                                                                             'IAssemblyDoc': assembly}.get(name)), \
                patch.object(builder, 'com_get', side_effect=lambda obj, name, *args, default=None: (
                    getattr(obj, name)() if callable(getattr(obj, name, None)) else getattr(obj, name, default))):
            return builder.set_flexible(item, flexible), calls

    def sub(self, solving=0):
        return Component(Name2='wheelsub-2', GetChildren=lambda: ['a', 'b'], GetPathName='C:/a/wheelsub.SLDASM',
                         Solving=solving, GetSuppression2=2, Visible=1, ReferencedConfiguration='Default',
                         UseNamedConfiguration=True, ExcludeFromBOM=False, IsEnvelope=False,
                         GetConstrainedStatus=2)

    def test_a_subassembly_turns_flexible_with_its_other_properties_kept(self):
        answer, calls = self.run_flexible(self.sub())
        self.assertEqual(answer, {'ok': True, 'component': 'wheelsub-2', 'solving': 'flexible', 'part_changed': True,
                                  'constrained': 'under_defined'})
        self.assertEqual(calls, [(2, 1, 1, True, 'Default', False, False, 0)])

    def test_nothing_to_do_and_a_part_refused(self):
        answer, calls = self.run_flexible(self.sub(solving=1))
        self.assertEqual((answer['solving'], answer['part_changed'], calls), ('flexible', False, []))
        part = Component(Name2='block-1', GetChildren=lambda: [], GetPathName='C:/a/block.SLDPRT', Solving=0)
        answer, calls = self.run_flexible(part)
        self.assertEqual((answer['ok'], answer['reason'], calls), (False, 'NOT_A_SUBASSEMBLY', []))

    def test_rigid_again(self):
        answer, calls = self.run_flexible(self.sub(solving=1), flexible=False)
        self.assertEqual((answer['solving'], calls[0][1]), ('rigid', 0))

    def test_registered(self):
        self.assertIs(builder.HELPERS['set_flexible'], builder.set_flexible)


class Node:
    """A component of a fake assembly whose constrained status the fake SolidWorks sets."""

    def __init__(self, name, status=2, children=()):
        self.Name2, self.status, self.children = name, status, list(children)

    def GetConstrainedStatus(self):
        return self.status

    def GetChildren(self):
        return self.children


class Sub(Node):
    """wheelsub-2 with its two parts; SetTransformAndSolve3 gives the whole instance solved_status."""

    def __init__(self, solving, status=2, solved_status=2, solve_raises=False):
        super().__init__('wheelsub-2', status, [Node('wheelsub-2/wheel-1', status), Node('wheelsub-2/pin-1', status)])
        self.GetPathName, self.Solving, self.GetSuppression2, self.Visible = 'C:/a/wheelsub.SLDASM', solving, 2, 1
        self.ReferencedConfiguration, self.UseNamedConfiguration = 'Default', True
        self.ExcludeFromBOM = self.IsEnvelope = False
        self.Transform2 = 'transform of wheelsub-2'
        self.solved_status, self.solve_raises, self.solves = solved_status, solve_raises, []

    def Select4(self, append, data, flag):
        return True

    def set_status(self, status):
        for node in [self] + self.children:
            node.status = status

    def SetTransformAndSolve3(self, transform, this_configuration):
        self.solves.append((transform, this_configuration))
        if self.solve_raises:
            raise RuntimeError('refused')
        self.set_status(self.solved_status)
        return True


class FlexibleStatusTests(unittest.TestCase):
    """Probe p7 (13.12.2026): an instance no mate of the assembly ties, turned flexible and rigid again, reads no
    solution (GetConstrainedStatus 5) with its parts through every rebuild and a reopen; SetTransformAndSolve3 with
    its own transform solves it again. It runs only on what the change left unsolved: a mated instance came back
    solved and that call left it without a solution."""

    def run_flexible(self, item, flexible, after_change):
        rebuilds = []

        def config(*args):
            item.Solving = args[1]
            item.set_status(after_change)
            return True
        model = SimpleNamespace(ClearSelection2=lambda flag: True, EditRebuild3=lambda: rebuilds.append(1) or True,
                                SelectionManager=SimpleNamespace(CreateSelectData=None))
        assembly = SimpleNamespace(CompConfigProperties6=config)
        with patch.object(builder, '_assembly', return_value=(SimpleNamespace(), SimpleNamespace())), \
                patch.object(builder, '_as_component', return_value=item), \
                patch.object(builder, 'find_component', return_value=item), \
                patch.object(builder, 'typed', side_effect=lambda obj, name: {'IModelDoc2': model,
                                                                             'IAssemblyDoc': assembly}.get(name)):
            return builder.set_flexible(item, flexible), len(rebuilds)

    def test_rigid_again_without_a_solution_is_solved_again_in_place(self):
        item = Sub(solving=1)
        answer, rebuilds = self.run_flexible(item, False, after_change=5)
        self.assertEqual(answer, {'ok': True, 'component': 'wheelsub-2', 'solving': 'rigid', 'part_changed': True,
                                  'solved_again': True, 'constrained': 'under_defined'})
        self.assertEqual(item.solves, [('transform of wheelsub-2', True)])
        self.assertEqual(rebuilds, 2)
        self.assertEqual(builder.constrained_states(item), {'wheelsub-2': 2, 'wheelsub-2/wheel-1': 2,
                                                            'wheelsub-2/pin-1': 2})

    def test_a_component_that_comes_back_solved_is_left_alone(self):
        # Probe p7: a mated instance came back solved (2), and SetTransformAndSolve3 left that one without a solution.
        item = Sub(solving=1, solved_status=5)
        answer, rebuilds = self.run_flexible(item, False, after_change=2)
        self.assertEqual((answer['ok'], answer['constrained'], item.solves, rebuilds), (True, 'under_defined', [], 1))
        self.assertNotIn('solved_again', answer)
        # A fixed instance reads 3 before and after.
        item = Sub(solving=0, status=3)
        answer, _ = self.run_flexible(item, True, after_change=3)
        self.assertEqual((answer['ok'], answer['solving'], answer['constrained'], item.solves),
                         (True, 'flexible', 'fully_defined', []))

    def test_a_part_left_without_a_solution_counts(self):
        item = Sub(solving=1)

        def only_the_pin(status):
            item.children[1].status = status
        item.set_status = only_the_pin
        item.SetTransformAndSolve3 = lambda transform, this: item.solves.append(transform) or only_the_pin(2) or True
        answer, _ = self.run_flexible(item, False, after_change=5)
        self.assertEqual((answer['ok'], answer['solved_again'], item.solves), (True, True, ['transform of wheelsub-2']))

    def test_no_solution_that_stays_is_reported_with_the_way_back(self):
        for raises in (False, True):
            item = Sub(solving=1, solved_status=5, solve_raises=raises)
            answer, _ = self.run_flexible(item, False, after_change=5)
            self.assertEqual((answer['ok'], answer['reason'], answer['solving'], answer['part_changed'],
                              answer['constrained'], answer['solved_again']),
                             (False, 'NO_SOLUTION', 'rigid', True, 'no_solution', not raises))
            self.assertEqual(answer['no_solution'], ['wheelsub-2', 'wheelsub-2/wheel-1', 'wheelsub-2/pin-1'])
            self.assertIn("set_flexible('wheelsub-2', True) makes it flexible again", answer['next'])
            self.assertIn('feature_health', answer['next'])

    def test_a_state_without_a_solution_before_the_change_is_not_blamed_on_it(self):
        item = Sub(solving=1, status=5)
        answer, rebuilds = self.run_flexible(item, False, after_change=5)
        self.assertEqual((answer['ok'], answer['constrained'], item.solves, rebuilds), (True, 'no_solution', [], 1))
        self.assertNotIn('reason', answer)

    def test_newly_unsolved(self):
        self.assertEqual(builder.newly_unsolved({'a': 2, 'b': 5, 'c': None}, {'a': 5, 'b': 5, 'c': 5, 'd': 2}),
                         ['a', 'c'])


if __name__ == '__main__':
    unittest.main()
