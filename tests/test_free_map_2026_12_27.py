"""The map of free positions of two joints and drive_mate (27.12.2026):
no SolidWorks; tests/live_pictures.py drives a real mechanism."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import jsonschema

from solidworks_mcp import server
from solidworks_mcp.automation import drive_tool, free_map
from solidworks_mcp.automation.workshop import WorkshopOperations
from solidworks_mcp.shape_program import ProgramError
from tests.test_positions_2026_12_27 import analysed, box

# A bar between two walls 10 mm high: it turns only above them.
WALLS = (box(60, 4, 10, 'Left', (-30, 5, 0)) + box(60, 4, 10, 'Right', (-30, -9, 0)) + box(60, 18, 2, 'Floor', (-30, -9, -2)) +
         "Hull = model.combine('Hull', [Left, Right, Floor], operation='union')\n", (0, 0, 0))
BAR = (box(60, 6, 6, 'Bar', (-30, -3, .5)), (0, 0, 0))
JOINTS = """asm.joint('lift', bar, axis=((0, 0, 0), (0, 0, 1)), kind='slide')
asm.joint('turn', bar, axis=((0, 0, 0), (0, 0, 1)))
asm.pose('across', {'lift': 14, 'turn': 90})
"""


def mapped(statement):
    program, drafted = analysed(JOINTS + statement, hull=WALLS, bar=BAR)
    return drafted['checks'][0]


class MapTests(unittest.TestCase):
    def test_the_map_shows_that_the_bar_is_lifted_before_it_turns(self):
        found = mapped("asm.check.free_map({'lift': (0, 14), 'turn': (0, 90)}, step=2, goal='across')\n")
        self.assertTrue(found['passed'], found)
        self.assertEqual((found['rows'], found['columns'], found['positions']), ('lift', 'turn', 8 * 46))
        # 2 mm of room beside a bar 30 mm long on each side: 2 degrees go, 4 do not.
        self.assertEqual(found['map'][0], '0: ..' + '#' * 44)
        self.assertEqual(found['map'][5], '10: ' + '.' * 46)                # on the walls and above
        self.assertEqual(found['blocked_by'][0]['positions'] + found['free'], found['positions'])
        self.assertEqual({found['blocked_by'][0]['a'], found['blocked_by'][0]['b']}, {'hull', 'bar'})
        self.assertEqual(found['way'][0], {'lift': 0., 'turn': 0.})
        self.assertEqual(found['way'][-1], {'lift': 14., 'turn': 90.})
        self.assertGreaterEqual(found['way'][1]['lift'], 10.)               # up first
        self.assertEqual(found['way'][1]['turn'], 0.)
        self.assertLessEqual(len(found['way']), 4)

    def test_a_goal_behind_a_wall_has_no_way(self):
        found = mapped("asm.check.free_map({'lift': (0, 8), 'turn': (0, 90)}, step=4, goal={'lift': 8, 'turn': 90})\n")
        self.assertFalse(found['passed'])
        self.assertEqual((found['reason'], found['way']), ('NO_FREE_WAY', None))
        self.assertLess(found['reachable'], found['positions'])

    def test_a_clearance_closes_more_of_the_map(self):
        free = lambda more: mapped("asm.check.free_map({'lift': [0, 5, 9, 10.5, 12]" + "}" + more + ")\n")
        self.assertEqual(free(''  )['free'], 5)
        near = free(', min_clearance=.8')
        self.assertEqual(near['map'], ['0: #', '5: .', '9: .', '10.5: .', '12: .'])
        self.assertEqual((near['passed'], near['reason']), (False, 'START_BLOCKED'))

    def test_the_way_is_a_path_the_other_check_takes(self):
        found = mapped("asm.check.free_map({'lift': (0, 14), 'turn': (0, 90)}, step=2, goal='across')\n")
        path = mapped(f"asm.check.path({found['way']!r})\n")
        self.assertTrue(path['passed'], path)

    def test_wrong_statements_are_refused(self):
        for statement, code in (("asm.check.free_map({'lift': (0, 9), 'spin': (0, 9)})", 'UNKNOWN_JOINT'),
                                ("asm.check.free_map({})", 'INVALID_CHECK'),
                                ("asm.check.free_map({'lift': (0, 900), 'turn': (0, 360)}, step=1)", 'INVALID_CHECK'),
                                ("asm.check.free_map({'lift': (0, 9)}, goal={'turn': 5})", 'INVALID_CHECK'),
                                ("asm.check.free_map({'lift': [0, 1, 1]})", 'INVALID_CHECK'),
                                ("asm.check.free_map({'lift': 'up'})", 'INVALID_CHECK')):
            with self.subTest(statement=statement), self.assertRaises(ProgramError) as raised:
                mapped(statement + '\n')
            self.assertEqual(raised.exception.code, code)

    def test_one_joint_alone_and_values_of_a_list(self):
        self.assertEqual(free_map.axis_values('x', (0, 90), 30), [0., 30., 60., 90.])
        self.assertEqual(free_map.axis_values('x', (0, -10), 4), [0., -3.333333, -6.666667, -10.])
        self.assertEqual(free_map.axis_values('x', [0, 5, 20], 3), [0., 5., 20.])

    def test_ways_turn_as_little_as_they_can(self):
        rows = ['....', '.##.', '....']
        free = [[mark == '.' for mark in row] for row in rows]
        turns = free_map.corners(free_map.find_way(free, (0, 0), (2, 3)))[1:-1]
        self.assertIn(turns, ([(0, 3)], [(2, 0)]))
        self.assertEqual(free_map.reachable(free, (0, 0)), 10)
        self.assertIsNone(free_map.find_way([[True, False, True]], (0, 0), (0, 2)))
        self.assertEqual(free_map.find_way([[True]], (0, 0), (0, 0)), [(0, 0)])

    def test_a_cancelled_map_says_so(self):
        from solidworks_mcp.automation import cancellation
        with patch.object(cancellation, 'stopper', return_value=lambda: 'CANCELLED'):
            found = mapped("asm.check.free_map({'lift': (0, 14), 'turn': (0, 90)}, step=10)\n")
        self.assertFalse(found['passed'])
        self.assertEqual(found['reason'], 'CANCELLED')
        self.assertIn('?', found['map'][0])


def place(x=0., y=0., z=0.):
    return [1., 0., 0., 0., 1., 0., 0., 0., 1., x / 1000., y / 1000., z / 1000., 1., 0., 0., 0.]


class DriveTests(unittest.TestCase):
    def test_values_and_ranges_are_checked_before_anything_moves(self):
        self.assertEqual(drive_tool.asked_values(30), [30.])
        for wrong in ([], ['a'], [float('nan')], [1.] * 25, None, True):
            with self.subTest(wrong=wrong), self.assertRaises(ProgramError):
                drive_tool.asked_values(wrong)
        hinge = {'kind': 'angle', 'value': 60., 'hinge': {'value': 60., 'min': 10., 'max': 170.}}
        drive_tool.check_range(hinge, {}, [10., 170.], 'swing')
        for mate, record, value in ((hinge, {}, 171.), (None, {'kind': 'angle'}, 190.), (None, {'limits_mm': [2., 8.]}, 9.)):
            with self.subTest(value=value), self.assertRaises(ProgramError) as raised:
                drive_tool.check_range(mate, record, [value], 'swing')
            self.assertEqual(raised.exception.code, 'OUT_OF_RANGE')

    def test_what_moved_is_named_the_farthest_first(self):
        from solidworks_mcp.automation.motion_rules import motion_array
        start = {'A-1': place(), 'B-1': place(10), 'C-1': place(0, 5)}
        after = {'A-1': motion_array('turn', [0., 0., 0.], [0., 0., 1.], 90.), 'B-1': place(10, 3), 'C-1': place(0, 5.001)}
        self.assertEqual(drive_tool.movements(start, after, {'A-1': 'arm'}), [
            {'component': 'arm', 'mm': 0., 'deg': 90.}, {'component': 'B-1', 'mm': 3., 'deg': 0.}])

    def test_the_sheet_shows_every_value_beside_the_others(self):
        from PIL import Image, ImageDraw
        with tempfile.TemporaryDirectory() as folder:
            files = []
            for index in range(7):
                image = Image.new('RGB', (400, 300), (250, 250, 250))
                ImageDraw.Draw(image).rectangle([100 + 10 * index, 100, 140 + 10 * index, 140], fill=(0, 0, 0))
                files.append((float(index), str(Path(folder) / f'{index}.png')))
                image.save(files[-1][1])
            found = drive_tool.sheet([('front', files)], Path(folder) / 'sheet.png', 'deg')
            with Image.open(found['path']) as picture:
                self.assertEqual(list(picture.size), found['size_px'])
                self.assertEqual(picture.width, 5 * 428 - 8)                # five in a row, the rest below
        self.assertEqual(found['view'], 'sheet')

    def test_the_schema_and_the_answer(self):
        schema = server._full_tool('drive_mate').inputSchema
        jsonschema.validate({'document_path': 'C:/a.SLDASM', 'mate': 'swing', 'values': [0, 30], 'views': ['front'],
                             'keep': True, 'step': 1.5, 'hide': ['lid']}, schema)
        with self.assertRaises(jsonschema.ValidationError):
            jsonschema.validate({'document_path': 'C:/a.SLDASM', 'mate': 'swing', 'values': []}, schema)
        self.assertEqual(server._expert_category('drive_mate') if hasattr(server, '_expert_category') else 'mechanism',
                         'mechanism')

    def test_a_refusal_keeps_its_code(self):
        class Tool(WorkshopOperations):
            is_connected = True

            def _error(self, code, message, details=None, **more):
                return {'success': False, 'error_name': code, 'message': message, 'details': details}

            def _result(self, success, message, data=None):
                return {'success': success, 'message': message, 'data': data}
        self.assertEqual(Tool().drive_mate('C:/a.SLDASM', 'swing', [])['error_name'], 'INVALID_ARGUMENT')
        self.assertEqual(Tool().drive_mate('C:/a.SLDASM', '', [1])['error_name'], 'INVALID_ARGUMENT')
        self.assertEqual(Tool().drive_mate('C:/a.SLDASM', 'swing', [1], step=0)['error_name'], 'INVALID_ARGUMENT')


class AnalysedAgain(unittest.TestCase):
    def test_the_same_check_runs_on_an_open_assembly(self):
        # inspect_model(checks=...) takes the statement as an assembly program does.
        from solidworks_mcp.automation.live_checks import program_for
        from solidworks_mcp.automation.pose_program import measured_components
        program, _ = analysed(JOINTS + "asm.check.no_interference()\n", hull=WALLS, bar=BAR)
        found, names = program_for("asm.check.free_map({'lift': (0, 14), 'turn': (0, 90)}, step=7)", {
            'program': program, 'names': {'hull': 'hull-1', 'bar': 'bar-1'}}, {})
        self.assertEqual([check['kind'] for check in found['checks']], ['free_map'])
        self.assertEqual(measured_components(found['checks'][0], names, found['joints']), {'hull', 'bar'})
        self.assertEqual(SimpleNamespace(**names).hull, 'hull-1')


if __name__ == '__main__':
    unittest.main()
