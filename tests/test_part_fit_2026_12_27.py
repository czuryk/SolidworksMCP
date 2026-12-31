"""A changed part tried in its assembly before it is built: no SolidWorks."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import jsonschema

from solidworks_mcp import server
from solidworks_mcp.automation import assembly_build, assembly_program as programs
from solidworks_mcp.shape_program import ProgramError, run_program
from tests.test_positions_2026_12_27 import box, prism


class Folder(unittest.TestCase):
    """An assembly as create leaves it: parts with their records, and the record of the assembly."""

    def setUp(self):
        self._folder = tempfile.TemporaryDirectory()
        self.addCleanup(self._folder.cleanup)
        self.folder = Path(self._folder.name)

    def part(self, name, code, parameters=None):
        program = run_program(code, parameters)
        (self.folder / f'{name}.SLDPRT').write_bytes(b'part')
        (self.folder / f'{name}.shape.json').write_text(json.dumps({'source': code, 'program': program}, default=str),
                                                        encoding='utf-8')

    def program_file(self, name, code):
        path = self.folder / f'{name}.py'
        path.write_text(code, encoding='utf-8')
        return str(path)

    def assembly(self, code, placed=None):
        path = self.folder / 'Car.SLDASM'
        path.write_bytes(b'assembly')
        program = programs.resolve(programs.run_assembly_program(code, None, str(self.folder)), str(self.folder))
        programs.write_assembly_record(path, {
            'schema': programs.SCHEMA, 'source': code, 'program': programs.stored_program(program),
            'names': {item['name']: item['name'] + '-1' for item in program['components']},
            'placed': placed or {item['name']: item['matrix'] for item in program['components']}})
        return str(path)

    def fit(self, path, part_programs, poses=None):
        automation = SimpleNamespace(is_connected=False, _runtime=None)
        return assembly_build.execute_assembly_program(automation, None, 'analyze', None, path,
                                                       part_programs=part_programs, poses=poses)['fit']


class TwoBarsTests(Folder):
    """Two bars end to end with 0.31 mm between them."""

    CODE = ("asm = assembly('Car')\na = asm.part('left', 'left.SLDPRT')\n"
            "b = asm.part('right', 'right.SLDPRT', at=(40.31, 0, 0))\n"
            "c = asm.part('far', 'far.SLDPRT', at=(200, 0, 0))\nasm.check.no_interference()\n")

    def setUp(self):
        super().setUp()
        self.part('left', box(40, 10, 10, 'Left'))
        self.part('right', box(40, 10, 10, 'Right'))
        self.part('far', box(5, 5, 5, 'Far'))
        self.path = self.assembly(self.CODE)

    def test_a_longer_bar_overlaps_by_its_volume(self):
        found = self.fit(self.path, {'left': self.program_file('left_new', box(41, 10, 10, 'Left'))})
        self.assertFalse(found['fits'])
        overlap = found['overlaps'][0]
        self.assertEqual((overlap['a'], overlap['b'], overlap['change']), ('left', 'right', 'new'))
        self.assertAlmostEqual(overlap['overlap_mm3'], .69 * 100, places=2)
        self.assertAlmostEqual(overlap['at_mm'][0], 40.31 + .69 / 2, places=2)
        self.assertAlmostEqual(overlap['was_clearance_mm'], .31, places=3)
        self.assertEqual(found['pairs_measured'], 2)          # right with far is not measured
        self.assertEqual((found['parts'][0]['extents_mm'][0], found['parts'][0]['was_extents_mm'][0]), (41., 40.))

    def test_a_smaller_clearance_says_what_it_was(self):
        found = self.fit(self.path, {'left': self.program_file('left_new', box(40.19, 10, 10, 'Left'))})
        self.assertTrue(found['fits'])
        self.assertEqual(found['clearances'], [{'a': 'left', 'b': 'right', 'clearance_mm': .12, 'was_clearance_mm': .31}])

    def test_the_file_name_names_the_part_and_paths_are_taken_from_the_folder(self):
        self.program_file('next', box(41, 10, 10, 'Left'))
        self.assertFalse(self.fit(self.path, {'left.SLDPRT': 'next.py'})['fits'])

    def test_the_standing_place_counts_and_not_that_of_the_program(self):
        from solidworks_mcp.automation.assembly_transforms import matrix16
        path = self.assembly(self.CODE, {'left': matrix16((0, 0, 0)), 'right': matrix16((42, 0, 0)),
                                         'far': matrix16((200, 0, 0))})
        self.assertTrue(self.fit(path, {'left': self.program_file('n', box(41, 10, 10, 'Left'))})['fits'])

    def test_an_overlap_that_is_gone_is_said(self):
        path = self.assembly(self.CODE.replace('40.31', '39'))
        found = self.fit(path, {'left': self.program_file('n', box(38.8, 10, 10, 'Left'))})
        self.assertTrue(found['fits'])
        self.assertEqual(found['gone'], [{'a': 'left', 'b': 'right', 'was_overlap_mm3': 100., 'clearance_mm': .2}])

    def test_analyze_without_new_parts_answers_as_before(self):
        automation = SimpleNamespace(is_connected=False, _runtime=None)
        answer = assembly_build.execute_assembly_program(automation, None, 'analyze', None, self.path)
        self.assertNotIn('fit', answer)
        self.assertEqual(answer['checks'][0]['boxes_overlap'], [])

    def test_what_cannot_be_tried_is_refused(self):
        new = self.program_file('n', box(38.8, 10, 10, 'Left'))
        for part_programs, poses, code in (({'middle': new}, None, 'UNKNOWN_COMPONENT'),
                                           ({'left': 'none.py'}, None, 'CODE_FILE_NOT_FOUND'),
                                           ({}, None, 'INVALID_ARGUMENT'), (None, [{}], 'INVALID_ARGUMENT'),
                                           ({'left': new}, [{'hinge': 3}], 'UNKNOWN_JOINT'),
                                           ({'left': self.program_file('bad', 'model.prism(1)')}, None, None)):
            with self.subTest(part_programs=part_programs):
                with self.assertRaises(ProgramError) as caught:
                    self.fit(self.path, part_programs, poses)
                if code:
                    self.assertEqual(caught.exception.code, code)


class MovedTests(Folder):
    """Parameters, instances, ports and poses."""

    def test_the_values_the_part_was_built_with_go_to_its_new_program(self):
        code = "length = model.parameter('length', 40)\nb = model.prism('Bar', [(0, 0), (length, 0), (length, 10), (0, 10)], 10)\n"
        self.part('left', code, {'length': 50})
        self.part('right', box(40, 10, 10, 'Right'))
        path = self.assembly("asm = assembly('Car')\na = asm.part('left', 'left.SLDPRT')\n"
                             "b = asm.part('right', 'right.SLDPRT', at=(51, 0, 0))\n")
        found = self.fit(path, {'left': self.program_file('n', code.replace("(length, 0)", "(length + 2, 0)").replace(
            "(length, 10)", "(length + 2, 10)"))})
        self.assertEqual(found['parts'][0]['parameters'], {'length': 50})
        self.assertAlmostEqual(found['parts'][0]['extents_mm'][0], 52.)
        self.assertFalse(found['fits'])

    def test_every_instance_of_the_part_gets_the_new_program(self):
        self.part('pin', box(5, 5, 5, 'Pin'))
        self.part('base', box(100, 5, 5, 'Base', (0, -5.2, 0)))
        path = self.assembly("asm = assembly('Car')\nbase = asm.part('base', 'base.SLDPRT')\n"
                             "p = asm.define('pin', 'pin.SLDPRT')\n"
                             "asm.place(p, 'one', at=(10, 0, 0))\nasm.place(p, 'two', at=(50, 0, 0))\n")
        found = self.fit(path, {'one': self.program_file('n', box(5, 5.5, 5, 'Pin', (0, -.5, 0)))})
        self.assertEqual(found['parts'][0]['instances'], ['one', 'two'])
        self.assertEqual({row['b'] for row in found['overlaps']} | {row['a'] for row in found['overlaps']},
                         {'base', 'one', 'two'})

    def test_a_pose_of_the_mechanism_is_measured_too(self):
        self.part('arm', prism('Arm', [(-5, -5), (100, -5), (100, 5), (-5, 5)], 0, 10))
        self.part('stop', box(10, 10, 10, 'Stop'))
        path = self.assembly("asm = assembly('Car')\narm = asm.part('arm', 'arm.SLDPRT')\n"
                             "stop = asm.part('stop', 'stop.SLDPRT', at=(-5, 101, 0))\n"
                             "asm.joint('swing', arm, axis=((0, 0, 0), (0, 0, 1)))\nasm.pose('up', {'swing': 90})\n")
        longer = self.program_file('n', prism('Arm', [(-5, -5), (103, -5), (103, 5), (-5, 5)], 0, 10))
        self.assertTrue(self.fit(path, {'arm': longer})['fits'])
        found = self.fit(path, {'arm': longer}, [{'swing': 0}, {'pose': 'up'}, {'pose': 'up', 'swing': 60}])
        self.assertFalse(found['fits'])
        self.assertEqual([pose['fits'] for pose in found['poses']], [True, False, True])
        self.assertEqual(found['poses'][1]['pose'], 'up')
        self.assertAlmostEqual(found['poses'][1]['overlaps'][0]['overlap_mm3'], 2 * 10 * 10, places=2)
        self.assertAlmostEqual(found['poses'][1]['overlaps'][0]['was_clearance_mm'], 1., places=3)

    def test_a_moved_port_that_mates_use_is_named(self):
        self.part('left', box(40, 10, 10, 'Left') + "model.port('end', (40, 5, 5), (1, 0, 0))\n")
        self.part('right', box(40, 10, 10, 'Right') + "model.port('start', (0, 5, 5), (-1, 0, 0))\n")
        path = self.assembly("asm = assembly('Car')\na = asm.part('left', 'left.SLDPRT')\n"
                             "b = asm.part('right', 'right.SLDPRT', at=(41, 0, 0))\n"
                             "asm.mate.coincident(b.port('start'), a.port('end'))\n")
        found = self.fit(path, {'left': self.program_file('n', box(42, 10, 10, 'Left') +
                                                          "model.port('end', (42, 5, 5), (1, 0, 0))\n")})
        warning = found['warnings'][0]
        self.assertEqual((warning['code'], warning['name'], warning['moved_mm']), ('MATED_GEOMETRY_MOVED', 'end', 2.))
        lost = self.fit(path, {'left': self.program_file('m', box(42, 10, 10, 'Left'))})
        self.assertEqual(lost['warnings'][0]['code'], 'MATE_ENTITY_MISSING')

    def test_a_part_inside_a_subassembly_is_tried_with_it(self):
        self.part('axle', box(40, 10, 10, 'Axle'))
        self.part('stop', box(5, 10, 10, 'Stop'))
        inner = ("asm = assembly('Unit')\na = asm.part('axle', 'axle.SLDPRT', at=(10, 0, 0))\n")
        unit = self.assembly(inner)
        for suffix in ('.SLDASM', '.shape.json'):
            os.replace(Path(unit).with_suffix(suffix), self.folder / ('Unit' + suffix))
        path = self.assembly("asm = assembly('Car')\nu = asm.subassembly('unit', 'Unit.SLDASM')\n"
                             "s = asm.part('stop', 'stop.SLDPRT', at=(50.4, 0, 0))\n")
        found = self.fit(path, {'axle': self.program_file('n', box(41, 10, 10, 'Axle'))})
        overlap = found['overlaps'][0]
        self.assertEqual((overlap['a'], overlap['b']), ('unit', 'stop'))
        self.assertAlmostEqual(overlap['overlap_mm3'], 60., places=2)
        self.assertAlmostEqual(overlap['was_clearance_mm'], .4, places=3)
        self.assertEqual(found['parts'][0]['component'], 'unit/axle')
        self.assertEqual(found['warnings'][0]['subassemblies'], ['unit'])

    def test_a_part_without_a_draft_is_named(self):
        self.part('left', box(40, 10, 10, 'Left'))
        (self.folder / 'bought.SLDPRT').write_bytes(b'x')
        path = self.assembly("asm = assembly('Car')\na = asm.part('left', 'left.SLDPRT')\n"
                             "b = asm.part('bought', 'bought.SLDPRT', at=(41, 0, 0))\n")
        self.assertEqual(self.fit(path, {'left': self.program_file('n', box(41, 10, 10, 'L'))})['not_measured'], ['bought'])


class SchemaTests(unittest.TestCase):
    def test_the_call_passes_the_schema(self):
        schema = server._full_tool('execute_model_code').inputSchema
        jsonschema.validate({'mode': 'analyze', 'document_path': 'C:/a.SLDASM', 'part_programs': {'nose': 'C:/n.py'},
                             'poses': [{'swing': 90}, {'pose': 'folded'}]}, schema)
        with self.assertRaises(jsonschema.ValidationError):
            jsonschema.validate({'part_programs': {'nose': 3}}, schema)

    def test_a_part_does_not_take_part_programs(self):
        from solidworks_mcp.automation import SolidWorksAutomation
        answer = SolidWorksAutomation().execute_model_code(code=box(1, 1, 1), part_programs={'a': 'b.py'})
        self.assertFalse(answer['success'])
        self.assertIn('INVALID_ARGUMENT', json.dumps(answer))


class PlannedPartTests(unittest.TestCase):
    """A part program SolidWorks would refuse is refused by analyze and create before anything is built."""
    SCREW = """model.tube('Shank', [(0, 0, -12), (0, 0, 0.5)], 1.5)
model.tube('Head', [(0, 0, 0), (0, 0, 2)], 3)
model.combine('Screw', ['Shank', 'Head'], operation='union')
model.port('{port}', (0, 0, 2), (0, 0, 1))
"""

    def analysed(self, port, folder):
        from solidworks_mcp.automation.assembly_build import execute_assembly_program
        code = ("asm = assembly('One')\nasm.part_from_program('screw', code=" + repr(self.SCREW.format(port=port)) +
                ", output_path='Screw.SLDPRT')\n")
        return execute_assembly_program(None, code, 'analyze', output_path=str(Path(folder) / 'One.SLDASM'))

    def test_two_names_that_differ_in_capitals_only(self):
        import tempfile
        from solidworks_mcp.shape_program import ProgramError
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(ProgramError) as caught:
                self.analysed('head', folder)
            self.assertEqual(caught.exception.code, 'PART_BUILD_FAILED')
            self.assertEqual(caught.exception.details['part_error'], 'NATIVE_NAME_COLLISION')
            self.assertIn('Head and head', str(caught.exception))
            self.assertEqual(self.analysed('drive', folder)['parts'][0]['action'], 'build')


if __name__ == '__main__':
    unittest.main()
