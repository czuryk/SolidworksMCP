"""Booleans built in steps (27.12.2026), without SolidWorks."""
import unittest
from unittest import mock

import numpy as np

from solidworks_mcp.automation import boolean_steps as steps
from solidworks_mcp.shape_draft import draft_components
from solidworks_mcp.shape_equations import topology
from solidworks_mcp.shape_program import ProgramError, run_program

BOX = ("def box(name, sx, sy, sz, x=0, y=0, z=0):\n    corners = [(-sx/2, -sy/2), (sx/2, -sy/2), (sx/2, sy/2), "
       "(-sx/2, sy/2)]\n    return model.prism(name, corners, sz, center=(x, y, z), axis='Z')\n")


class Solid:
    """A body that is a set of unit cells: Booleans on it are exact, and cells that share only an edge do not join."""

    def __init__(self, cells):
        self.cells = set(cells)

    def box(self):
        points = np.array(sorted(self.cells), float)
        return tuple((points.min(0) / 1000.).tolist() + ((points.max(0) + 1) / 1000.).tolist())


def block(x, y, sx, sy, z=0, sz=1):
    return Solid((i, j, k) for i in range(x, x + sx) for j in range(y, y + sy) for k in range(z, z + sz))


def joined(a, b):
    """The union of two solids when they share cells or a face of one, else None: what union_copy answers."""
    if a.cells & b.cells:
        return Solid(a.cells | b.cells), []
    near = {(x + dx, y + dy, z + dz) for x, y, z in a.cells
            for dx, dy, dz in ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1))}
    return (Solid(a.cells | b.cells), []) if near & b.cells else (None, [])


class Fake:
    """Patches of the module for bodies that are Solid."""

    def __enter__(self):
        class Body:
            def __init__(self, solid):
                self.solid = solid

            def Copy2(self, _):
                return self.solid
        self.patches = [mock.patch.object(steps, 'bounds', lambda body: body.box()),
                        mock.patch.object(steps, 'union_copy', joined),
                        mock.patch.object(steps, 'typed', lambda body, _: Body(body)),
                        mock.patch.object(steps, 'operate', self.operate)]
        for patch in self.patches:
            patch.start()
        return self

    def __exit__(self, *_):
        for patch in self.patches:
            patch.stop()

    @staticmethod
    def operate(kind, a, b):
        """A cut that would leave two cells joined only by an edge fails, as in SolidWorks (error 547)."""
        left = a.cells - b.cells
        for x, y, z in left:
            for dx, dy in ((1, 1), (1, -1)):
                if (x + dx, y + dy, z) in left and (x + dx, y, z) not in left and (x, y + dy, z) not in left:
                    return [], 547
        return ([Solid(left)] if left else []), 0


class StepTests(unittest.TestCase):
    def test_only_what_one_combine_cannot_do_takes_steps(self):
        one, two = ['A'], ['B', 'C']
        self.assertFalse(steps.needs_steps('intersection', [one, ['B']], 1))
        self.assertTrue(steps.needs_steps('intersection', [one, two], 2))
        self.assertFalse(steps.needs_steps('union', [one, two], 1))
        self.assertTrue(steps.needs_steps('union', [one, two], 2))
        # A cut that splits its one target into two is one Combine; two targets are not.
        self.assertFalse(steps.needs_steps('difference', [one, two], 2))
        self.assertTrue(steps.needs_steps('difference', [two, one], 2))
        self.assertTrue(steps.needs_steps('difference', [one, ['B'], ['C']], 2, targets=2))

    def test_bodies_that_stay_keep_the_order_of_the_inputs(self):
        places = [[0, 0, 0, 10, 10, 10], [30, 0, 0, 40, 10, 10]]
        self.assertEqual(steps.in_order(places, {'S_1': [30, 0, 0, 40, 10, 10], 'S_2': [0, 0, 0, 10, 10, 10]}),
                         ['S_2', 'S_1'])

    def test_union_inputs_fall_into_connected_groups(self):
        with Fake():
            bodies = {'A': block(0, 0, 4, 4), 'B': block(20, 0, 4, 4), 'C': block(4, 0, 4, 4),
                      'D': block(24, 0, 4, 4), 'E': block(28, 4, 4, 4)}
            groups = steps.connected_groups(bodies)
        # E touches D only along an edge: that joins nothing.
        self.assertEqual([sorted(group) for group in groups], [['A', 'C'], ['B', 'D'], ['E']])

    def test_a_group_is_found_through_a_later_bridge(self):
        with Fake():
            groups = steps.connected_groups({'A': block(0, 0, 2, 2), 'B': block(6, 0, 2, 2), 'C': block(2, 0, 4, 2)})
        self.assertEqual([sorted(group) for group in groups], [['A', 'B', 'C']])

    def test_the_two_cutters_that_touch_along_an_edge_are_named(self):
        bodies = {'Block': block(-20, -20, 40, 40), 'Slot': block(-10, -10, 10, 10), 'Pocket': block(0, 0, 10, 10),
                  'Hole': block(-18, 14, 2, 2)}
        with Fake():
            found = steps.failing_cut(bodies.get, 'Block', ['Hole', 'Slot', 'Pocket'])
            fine = steps.failing_cut(bodies.get, 'Block', ['Hole', 'Slot'])
        self.assertEqual(found['failing_pair'], ['Slot', 'Pocket'])
        self.assertEqual(found['at_mm'][:2], [0, 0])
        self.assertEqual(found['native_error'], 547)
        self.assertIsNone(fine)

    def test_a_union_in_pieces_names_the_nearest_inputs_of_two_of_them(self):
        bodies = {'A': block(0, 0, 4, 4), 'B': block(4, 0, 4, 4), 'C': block(9, 0, 4, 4)}
        with Fake():
            found = steps.failing_union(bodies.get, ['A', 'B', 'C'])
        self.assertEqual((found['failing_pair'], found['pieces'], found['box_gap_mm']), (['B', 'C'], 2, 1.))

    def test_the_error_names_components_not_bodies(self):
        compiler = mock.Mock(components={'Row': {'bodies': ['Row_1', 'Row_2']}, 'Slot': {'bodies': ['Slot']}})
        finding = steps.named(compiler, {'failing_pair': ['Slot', 'Row_2'], 'at_mm': [0, 0, 5]})
        self.assertEqual((finding['failing_pair'], finding['failing_bodies']), (['Slot', 'Row'], ['Slot', 'Row_2']))
        self.assertIn('Slot and Row near (0, 0, 5)', steps.refusal_text(finding))
        self.assertIn('inspect input order', steps.refusal_text({}))


class TargetTests(unittest.TestCase):
    CODE = BOX + ("model.combine('Halves', [box('L', 20, 10, 10, -15), box('R', 20, 10, 10, 15), box('Rod', 60, 4, 4), "
                  "box('Notch', 4, 20, 4, 20)], operation='difference', targets=2)\n")

    def test_every_target_is_cut_by_all_the_others(self):
        program = run_program(self.CODE)
        node = program['nodes'][-1]['geometry']
        self.assertEqual((node['targets'], node['expected_bodies']), (2, 2))
        solid = draft_components(program)['Halves']['solid']
        self.assertAlmostEqual(solid.volume(), 1584 + 1680, places=3)
        self.assertEqual(len(solid.decompose()), 2)

    def test_the_definition_changes_only_for_programs_that_use_it(self):
        def key(code):
            program = run_program(code)
            from solidworks_mcp.record_codec import planned
            specs = planned(program)
            return next(item for item in topology(specs) if item['id'] == 'Halves')
        self.assertEqual(key(self.CODE)['targets'], 2)
        self.assertNotIn('targets', key(self.CODE.replace(', targets=2', '')))

    def test_wrong_targets_are_refused(self):
        for text in (", operation='difference', targets=4", ", operation='difference', targets=0",
                     ", operation='union', targets=2", ", operation='difference', targets=True"):
            with self.assertRaises(ProgramError) as caught:
                run_program(self.CODE.replace(", operation='difference', targets=2", text))
            self.assertEqual(caught.exception.code, 'INVALID_TARGETS', text)

    def test_a_component_of_several_bodies_is_a_target_when_all_of_them_are_expected(self):
        code = BOX + ("p = box('P', 10, 10, 10)\nrow = model.pattern('Row', [p], count=3, step=(20, 0, 0))\n"
                      "model.combine('Cut', [row, box('Rod', 100, 4, 4)], operation='difference'%s)\n")
        with self.assertRaises(ProgramError) as caught:
            run_program(code % '')
        self.assertEqual(caught.exception.code, 'INVALID_BOOLEAN_TARGET')
        self.assertIn('set expected_bodies to 2', str(caught.exception))
        program = run_program(code % ', expected_bodies=2')
        self.assertAlmostEqual(draft_components(program)['Cut']['solid'].volume(), 1680, places=3)


if __name__ == '__main__':
    unittest.main()
