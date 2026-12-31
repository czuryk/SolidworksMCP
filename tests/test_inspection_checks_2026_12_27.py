"""The checks of inspect_model on an assembly, what components sit on and the way of a wire (27.12.2026)."""
import math
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import jsonschema
import numpy as np
from manifold3d import Manifold

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from solidworks_mcp import server  # noqa: E402
from solidworks_mcp.argument_check import ArgumentError, check  # noqa: E402
from solidworks_mcp.automation import live_checks  # noqa: E402
from solidworks_mcp.automation.assembly_program import (DraftSolid, compare_checks, run_assembly_program,  # noqa: E402
                                                        run_restricted)
from solidworks_mcp.automation.motion_rules import MotionError  # noqa: E402
from solidworks_mcp.automation.passage import find_passage  # noqa: E402
from solidworks_mcp.automation.seating import empty_holes, seating  # noqa: E402
from solidworks_mcp.mesh_gap import solid_triangles  # noqa: E402
from solidworks_mcp.shape_program import ProgramError  # noqa: E402
from tests.test_positions_2026_12_27 import analysed  # noqa: E402


def block(x0, y0, z0, x1, y1, z1):
    return Manifold.cube((x1 - x0, y1 - y0, z1 - z0)).translate((x0, y0, z0))


def bore(x, y, radius, low, high):
    return Manifold.cylinder(high - low, radius, radius, 64).translate((x, y, low))


class Seating(unittest.TestCase):
    def setUp(self):
        self.items = {
            'base': DraftSolid(block(-40, -40, 0, 40, 40, 5) - bore(20, 20, 2, -1, 6) - bore(-20, 20, 2, -1, 6)),
            'cube': DraftSolid(block(-10, -10, 5, 10, 10, 15)),
            'lifted': DraftSolid(block(-10, -10, 15.4, 10, 10, 20)),
            'away': DraftSolid(block(-10, -10, 30, 10, 10, 40)),
            'pin': DraftSolid(bore(20, 20, 1.9, -2, 8))}
        self.holes = {'base': [{'at': [x, 20, 0], 'axis': [0, 0, 1], 'diameter_mm': 4., 'depth_mm': 5.}
                               for x in (20, -20)]}

    def test_neighbours_gap_and_area(self):
        found = seating(self.items)
        rows = {row['component']: {item['component']: item for item in row['neighbours']} for row in found['components']}
        self.assertAlmostEqual(rows['base']['cube']['gap_mm'], 0., places=4)
        self.assertAlmostEqual(rows['base']['cube']['contact_mm2'] / 400., 1., delta=.03)
        self.assertEqual(rows['base']['cube'], {**rows['cube']['base'], 'component': 'cube'})
        # 0.4 mm above its seat: a neighbour that does not touch.
        self.assertAlmostEqual(rows['lifted']['cube']['gap_mm'], .4, places=3)
        self.assertEqual(rows['lifted']['cube']['contact_mm2'], 0.)
        self.assertAlmostEqual(rows['pin']['base']['gap_mm'], .1, delta=.003)

    def test_a_component_nothing_holds_is_named(self):
        found = seating(self.items)
        self.assertEqual(found['alone'], [{'component': 'away', 'nearest': 'lifted', 'gap_mm': 10.}])
        self.assertEqual(found['groups'], [['base', 'cube'], ['away'], ['lifted'], ['pin']])

    def test_the_hole_without_a_screw_is_named(self):
        self.assertEqual([hole['at'] for hole in empty_holes(self.items, self.holes)], [[-20, 20, 0]])

    def test_overlapping_parts_are_neighbours_with_a_volume(self):
        found = seating({'a': DraftSolid(block(0, 0, 0, 10, 10, 10)), 'b': DraftSolid(block(9, 0, 0, 20, 10, 10))})
        self.assertAlmostEqual(found['components'][0]['neighbours'][0]['overlap_mm3'], 100., places=2)
        self.assertEqual(found['alone'], [])

    def test_a_cancelled_run_says_so(self):
        found = seating(self.items, stop=lambda: 'CANCELLED')
        self.assertEqual(found['stopped'], 'CANCELLED')


class Passage(unittest.TestCase):
    wall = block(-30, -30, 0, 30, 30, 4) - bore(12, 5, 1.6, -1, 5)

    def test_a_wire_goes_through_the_hole(self):
        found = find_passage({'wall': solid_triangles(self.wall)}, (0, 0, -20), (0, 0, 24), 2., margin=20)
        self.assertTrue(found['passed'])
        self.assertAlmostEqual(found['widest_mm'], 3.2, delta=.08)
        self.assertEqual(found['narrowest']['beside'], 'wall')
        at = found['narrowest']['at']
        self.assertLess(math.dist(at[:2], (12, 5)), .1)
        self.assertTrue(-1 < at[2] < 5)
        # The route keeps the wire clear of the wall all the way.
        points = np.asarray(found['points'])
        self.assertEqual(points[0].tolist(), [0, 0, -20])
        self.assertEqual(points[-1].tolist(), [0, 0, 24])
        wire = Manifold.batch_boolean([Manifold.batch_hull([Manifold.sphere(.95, 24).translate(tuple(point)) for point in
                                                            pair]) for pair in zip(points[:-1], points[1:])],
                                      __import__('manifold3d').OpType.Add)
        self.assertLess((wire ^ self.wall).volume(), 1e-6)

    def test_a_thicker_wire_does_not_and_says_what_would(self):
        found = find_passage({'wall': solid_triangles(self.wall)}, (0, 0, -20), (0, 0, 24), 4., margin=15)
        self.assertFalse(found['passed'])
        self.assertAlmostEqual(found['widest_mm'], 3.2, delta=.12)

    def test_a_closed_wall_has_no_way(self):
        found = find_passage({'wall': solid_triangles(block(-60, -60, 0, 60, 60, 4))}, (0, 0, -20), (0, 0, 24), 2., margin=20)
        self.assertFalse(found['passed'])
        self.assertEqual(found['widest_mm'], 0.)
        self.assertLess(found['reached'][2], 0.)

    def test_nothing_in_the_way(self):
        found = find_passage({}, (0, 0, 0), (0, 0, 30), 2.)
        self.assertTrue(found['passed'])
        self.assertEqual(found['length_mm'], 30.)

    def test_a_way_too_long_for_the_grid_is_refused(self):
        with self.assertRaises(MotionError) as caught:
            find_passage({}, (0, 0, 0), (2000, 2000, 2000), 1.)
        self.assertEqual(caught.exception.code, 'PATH_TOO_LONG')


BASE = "model.prism('Base', [(-40, -40), (40, -40), (40, 40), (-40, 40)], 5, center=(0, 0, 2.5))\nmodel.port('hole', (0, 0, 5), (0, 0, 1))"
CUBE = "model.prism('Cube', [(-10, -10), (10, -10), (10, 10), (-10, 10)], 10, center=(0, 0, 5))"


def program(checks):
    return run_assembly_program(f"""asm = assembly('Seats')
base = asm.part_from_program('base', code={BASE!r}, output_path='C:/none/Base.SLDPRT')
cube = asm.part_from_program('cube', code={CUBE!r}, output_path='C:/none/Cube.SLDPRT', at=(0, 0, 5))
{checks}
""")


class InPrograms(unittest.TestCase):
    def test_analyze_measures_the_seats_and_the_wire(self):
        _, found = analysed("asm.check.seating()\nasm.check.passage(base.port('hole'), (30, 0, 40), diameter=2)",
                            base=(BASE, (0, 0, 0)), cube=(CUBE, (0, 0, 5)))
        seats, wire = found['checks']
        self.assertTrue(seats['passed'], seats)
        self.assertEqual(seats['components'][0]['neighbours'][0]['component'], 'cube')
        # The port lies under the cube: a wire that starts there is stopped by it.
        self.assertEqual(wire['kind'], 'passage')
        self.assertFalse(wire['passed'], wire)

    def test_a_floating_part_fails(self):
        _, found = analysed('asm.check.seating()', base=(BASE, (0, 0, 0)), cube=(CUBE, (0, 0, 5)),
                            top=(CUBE, (0, 0, 40)))
        seats = found['checks'][0]
        self.assertFalse(seats['passed'])
        self.assertEqual([item['component'] for item in seats['alone']], ['top'])

    def test_wrong_values_are_refused(self):
        for text in ("asm.check.seating(near=0)", "asm.check.seating(near=.1, touch=.2)", "asm.check.seating(holes=1)",
                     "asm.check.passage((0, 0), (1, 2, 3), 2)", "asm.check.passage((0, 0, 0), (1, 2, 3), 0)",
                     "asm.check.passage(base, (1, 2, 3), 2)"):
            with self.subTest(text), self.assertRaises(ProgramError) as caught:
                program(text)
            self.assertEqual(caught.exception.code, 'INVALID_CHECK')

    def test_a_run_names_what_lost_its_seat(self):
        before = [{'kind': 'seating', 'name': 'seating', 'passed': True, 'alone': []},
                  {'kind': 'passage', 'name': 'wire', 'passed': True, 'widest_mm': 3.}]
        after = [{'kind': 'seating', 'name': 'seating', 'passed': False, 'alone': [{'component': 'lid'}]},
                 {'kind': 'passage', 'name': 'wire', 'passed': True, 'widest_mm': 2.5}]
        changed = {row['check']: row for row in compare_checks(before, after)['changed']}
        self.assertEqual(changed['seating seating']['alone'], [[], ['lid']])
        self.assertEqual(changed['passage wire']['widest_mm'], [3., 2.5])


class ChecksOfInspectModel(unittest.TestCase):
    components = {name: {'name': name, 'path': f'C:/none/{name}.SLDPRT', 'matrix': [1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1, 0,
                                                                                   0, 0], 'at': [0, 0, 0], 'rotate': None,
                         'fixed': True} for name in ('box-1', 'lid-1')}

    def record(self):
        compiled = program("asm.joint('turn', cube, axis=((0, 0, 0), (0, 0, 1)))\nasm.pose('open', {'turn': 40})\n"
                           "asm.check.no_interference()")
        return {'program': compiled, 'names': {'base': 'Base-1', 'cube': 'Cube-1'}}

    def test_the_components_joints_and_poses_of_the_record(self):
        found, names = live_checks.program_for("asm.check.path(['open'])\ncheck.insertion(cube, direction=(0, 0, -1), "
                                               "distance=20)\nasm.check.clearance('base', 'cube', max=1)",
                                               self.record(), {})
        self.assertEqual([item['kind'] for item in found['checks']], ['path', 'insertion', 'clearance'])
        self.assertEqual(names, {'base': 'Base-1', 'cube': 'Cube-1'})
        self.assertEqual(found['joints'][0]['name'], 'turn')

    def test_an_assembly_with_a_program_takes_solidworks_names_too(self):
        """Through MCP on 29.12.2026: the answers name the component pin-1, and a check of pin-1 was refused."""
        text = ("asm.joint('swing', 'Cube-1', axis=((0, 0, 0), (0, 0, 1)))\n"
                "asm.check.motion('swing', angles=[0, 90], ignore=[('Base-1', cube)])\n"
                "check.insertion('Cube-1', direction=(0, 0, -1), distance=20, against=[component('Base-1')])\n"
                "asm.check.clearance('base', 'Cube-1', max=1)")
        found, names = live_checks.program_for(text, self.record(), {})
        self.assertEqual(next(item for item in found['joints'] if item['name'] == 'swing')['moving'], ['cube'])
        motion, insertion, clearance = found['checks']
        self.assertEqual((motion['ignore'], insertion['components'], insertion['against'], clearance['b']),
                         ([['base', 'cube']], ['cube'], ['base'], 'cube'))
        self.assertEqual(names, {'base': 'Base-1', 'cube': 'Cube-1'})
        with self.assertRaises(ProgramError) as caught:
            live_checks.program_for("asm.check.clearance('base', 'Cube-2', max=1)", self.record(), {})
        self.assertEqual((caught.exception.code, caught.exception.details['known']), ('UNKNOWN_COMPONENT', ['base', 'cube']))

    def test_the_name_of_the_program_goes_first(self):
        record = self.record()
        record['names'] = {'base': 'cube', 'cube': 'base'}          # SolidWorks calls each by the name of the other
        found, _ = live_checks.program_for("asm.check.insertion('cube', direction=(0, 0, -1), distance=2)", record, {})
        self.assertEqual(found['checks'][0]['components'], ['cube'])

    def test_an_assembly_without_a_program_uses_solidworks_names(self):
        text = ("asm.joint('open', component('lid-1'), axis=((0, 0, 0), (0, 1, 0)))\n"
                "asm.joint('slide', 'lid-1', axis=((0, 0, 0), (0, 1, 0)), kind='slide')\n"
                "asm.check.motion('open', angles=[0, 90])\nasm.check.insertion('lid-1', direction=(0, 0, -1), distance=9)")
        found, names = live_checks.program_for(text, None, self.components)
        self.assertEqual(found['joints'][1]['moving'], ['lid-1'])
        self.assertEqual(found['checks'][1]['components'], ['lid-1'])
        self.assertEqual(names, {'box-1': 'box-1', 'lid-1': 'lid-1'})

    def test_it_changes_nothing(self):
        for text, code in (("asm.part('new', 'C:/none/new.SLDPRT')\nasm.check.seating()", 'INVALID_ARGUMENT'),
                           ("asm.mate.lock(base, cube)\nasm.check.seating()", 'INVALID_ARGUMENT'),
                           ('pass', 'INVALID_ARGUMENT'), (' ', 'INVALID_ARGUMENT'),
                           ('import os', 'PROGRAM_SYNTAX'), ("component('no-1')", 'UNKNOWN_COMPONENT'),
                           ("asm.check.insertion('no-1', direction=(0, 0, 1), distance=2)", 'UNKNOWN_COMPONENT')):
            with self.subTest(text), self.assertRaises(ProgramError) as caught:
                live_checks.program_for(text, self.record(), {})
            self.assertEqual(caught.exception.code, code)
        record = self.record()
        kept = [dict(item) for item in record['program']['checks']]
        live_checks.program_for('asm.check.seating()', record, {})
        self.assertEqual(record['program']['checks'], kept)

    def test_missing_components_are_named(self):
        with patch.object(live_checks, '_native_names', return_value={'Base-1'}), \
                patch('solidworks_mcp.automation.assembly_program.read_assembly_record', return_value=self.record()), \
                self.assertRaises(ProgramError) as caught:
            live_checks.run_checks(MagicMock(), MagicMock(), 'C:/none/a.SLDASM', 'asm.check.seating()')
        self.assertEqual(caught.exception.code, 'ASSEMBLY_DRIFT')
        self.assertEqual(caught.exception.details['missing'], ['cube'])

    def test_the_answer_says_whether_all_passed(self):
        with patch.object(live_checks, '_native_names', return_value={'Base-1', 'Cube-1'}), \
                patch('solidworks_mcp.automation.assembly_program.read_assembly_record', return_value=self.record()), \
                patch('solidworks_mcp.automation.assembly_program.native_checks',
                      return_value=[{'kind': 'seating', 'passed': True}, {'kind': 'mass', 'passed': None}]) as measured:
            found = live_checks.run_checks(MagicMock(), MagicMock(), 'C:/none/a.SLDASM', 'asm.check.seating()')
        self.assertFalse(found['checks_passed'])
        self.assertEqual(measured.call_args.args[2]['checks'][0]['kind'], 'seating')

    def test_the_schema_takes_checks_and_names_it_for_seating(self):
        schema = server._full_tool('inspect_model').inputSchema
        call = {'document_path': 'C:/none/a.SLDASM', 'expected_revision': 'current', 'checks': 'asm.check.seating()'}
        jsonschema.validate(call, schema)
        with self.assertRaises(ArgumentError) as caught:
            check('inspect_model', schema, {'document_path': 'x', 'seating': {}})
        self.assertIn('seating -> checks', str(caught.exception))

    def test_the_text_runs_under_the_rules_of_a_program(self):
        for text in ('class A: pass', 'while True: pass', "().__class__", 'open("x")'):
            with self.subTest(text), self.assertRaises(ProgramError):
                run_restricted(text, {})


if __name__ == '__main__':
    unittest.main()
