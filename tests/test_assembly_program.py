"""Without SolidWorks: the assembly program (sandbox, placements, checks), its
draft from the shape programs of the parts, and the edit plan (moving one component changes only its transform)."""
import json
import tempfile
import unittest
from pathlib import Path

from solidworks_mcp.automation import assembly_build as build
from solidworks_mcp.automation import assembly_program as programs
from solidworks_mcp.shape_program import ProgramError

PROGRAM = """asm = assembly('C4')
asm.part('block', 'parts/block.SLDPRT')
asm.part('lid', 'parts/lid.SLDPRT', at=(0, 20, 0))
pin = asm.define('pin', 'parts/pin.SLDPRT')
for i, x in enumerate((0, 12)):
    asm.place(pin, 'pin_%d' % i, at=(x, -12, 0), fixed=False)
asm.check.no_interference(ignore=[('lid', 'pin_0')])
asm.check.clearance('pin_0', 'block', min=0.08, max=0.15)
asm.check.mass(max_kg=1)
"""
PARTS = {'block': "model.prism('Block', [(-20, -20), (20, -20), (20, 20), (-20, 20)], 20, center=(0, 10, 0), axis='Y')",
         'lid': "model.prism('Lid', [(-20, -20), (20, -20), (20, 20), (-20, 20)], 5, center=(0, 2.5, 0), axis='Y')",
         'pin': "model.revolve('Pin', [(0, 2.9), (30, 2.9)])"}


class ProgramTests(unittest.TestCase):
    def test_components_placements_and_checks(self):
        program = programs.run_assembly_program(PROGRAM)
        self.assertEqual(program['name'], 'C4')
        self.assertEqual([item['name'] for item in program['components']], ['block', 'lid', 'pin_0', 'pin_1'])
        self.assertEqual([item['fixed'] for item in program['components']], [True, True, False, False])
        self.assertEqual(program['components'][3]['at'], [12.0, -12.0, 0.0])
        self.assertEqual(program['components'][2]['file'], 'parts/pin.SLDPRT')
        self.assertEqual([check['kind'] for check in program['checks']], ['no_interference', 'clearance', 'mass'])
        self.assertEqual(program['checks'][0]['ignore'], [['lid', 'pin_0']])

    def test_refusals(self):
        for code, error in (("import os", 'PROGRAM_SYNTAX'), ("asm = assembly('a')\nasm._x = 1", 'PROGRAM_SYNTAX'),
                            ("while True:\n    pass", 'PROGRAM_SYNTAX'), ("x = 1", 'INVALID_PROGRAM'),
                            ("asm = assembly('a')", 'INVALID_PROGRAM'),
                            ("asm = assembly('a')\nasm.part('a', 'a.SLDPRT')\nasm.part('a', 'b.SLDPRT')",
                             'DUPLICATE_COMPONENT'),
                            ("asm = assembly('a')\nasm.part('a', 'a.step')", 'INVALID_COMPONENT'),
                            ("asm = assembly('a')\nasm.part('a', 'a.SLDPRT', at=(0, 0))", 'INVALID_PLACEMENT'),
                            ("asm = assembly('a')\nasm.part('a', 'a.SLDPRT')\nasm.check.clearance('a', 'b')",
                             'UNKNOWN_COMPONENT'),
                            ("asm = assembly('a')\nasm.part('a', 'a.SLDPRT')\nx = 1 / 0", 'PROGRAM_EXCEPTION')):
            with self.subTest(code=code), self.assertRaises(ProgramError) as caught:
                programs.run_assembly_program(code)
            self.assertEqual(caught.exception.code, error)

    def test_what_counts_as_an_assembly_request(self):
        self.assertTrue(programs.is_assembly_request('x', output_path='C:/a/b.SLDASM'))
        self.assertTrue(programs.is_assembly_request(PROGRAM))
        self.assertFalse(programs.is_assembly_request("model.prism('a', [], 1)", output_path='C:/a/b.SLDPRT'))


class DraftTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        (self.folder / 'parts').mkdir()
        for name, source in PARTS.items():
            (self.folder / 'parts' / f'{name}.SLDPRT').write_bytes(b'fixture')
            (self.folder / 'parts' / f'{name}.shape.json').write_text(json.dumps({'source': source, 'program': {}}),
                                                                      encoding='utf-8')

    def test_boxes_in_assembly_coordinates_and_possible_overlaps(self):
        program = programs.resolve(programs.run_assembly_program(PROGRAM), str(self.folder))
        draft = programs.draft(program)
        boxes = {item['name']: item['box_mm'] for item in draft['components']}
        self.assertEqual(boxes['lid'], [-20.0, 20.0, -20.0, 20.0, 25.0, 20.0])
        self.assertEqual(boxes['pin_1'], [9.1, -12.0, -2.9, 14.9, 18.0, 2.9])
        overlaps = draft['checks'][0]['boxes_overlap']
        self.assertIn(['block', 'pin_1'], overlaps)
        self.assertNotIn(['block', 'lid'], overlaps)          # faces that touch are no overlap of boxes
        self.assertEqual(draft['checks'][1]['box_gap_mm'], 0.0)
        self.assertEqual(draft['warnings'], [])

    def test_a_part_without_a_program_and_a_missing_file(self):
        (self.folder / 'parts' / 'lid.shape.json').unlink()
        program = programs.resolve(programs.run_assembly_program(PROGRAM), str(self.folder))
        warnings = programs.draft(program)['warnings']
        self.assertEqual([(item['code'], item['component']) for item in warnings],
                         [('COMPONENT_GEOMETRY_UNKNOWN', 'lid')])
        (self.folder / 'parts' / 'pin.SLDPRT').unlink()
        with self.assertRaises(ProgramError) as caught:
            programs.resolve(programs.run_assembly_program(PROGRAM), str(self.folder))
        self.assertEqual(caught.exception.code, 'COMPONENT_FILE_NOT_FOUND')
        self.assertEqual([item['component'] for item in caught.exception.details['missing']], ['pin_0', 'pin_1'])

    def test_analyze_through_the_service_entry(self):
        answer = build.execute_assembly_program(None, PROGRAM, 'analyze', output_path=str(self.folder / 'c4.SLDASM'))
        self.assertEqual((answer['status'], answer['kind'], len(answer['components'])),
                         ('PROGRAM_VALIDATED', 'assembly', 4))


class ConnectionTests(unittest.TestCase):
    def test_a_mutation_connects_first(self):
        # 6.46.0rc4 through MCP: a fresh server resolved no assembly template before it had connected.
        from types import SimpleNamespace
        calls = []
        automation = SimpleNamespace(is_connected=False, connect=lambda: calls.append('connect') or
                                     {'success': False, 'message': 'SolidWorks is not running'})
        with self.assertRaises(ProgramError) as caught:
            build.execute_assembly_program(automation, PROGRAM, 'create', output_path='C:/work/c4.SLDASM')
        self.assertEqual((caught.exception.code, calls), ('SOLIDWORKS_UNAVAILABLE', ['connect']))


class EditPlanTests(unittest.TestCase):
    def plan(self, old, new, folder='C:/work'):
        return programs.plan_edit(self.paths(programs.run_assembly_program(old), folder),
                                  self.paths(programs.run_assembly_program(new), folder))

    @staticmethod
    def paths(program, folder):
        for item in program['components']:
            item['path'] = folder + '/' + item['file']
        return program

    def test_moving_one_component_changes_only_its_transform(self):
        plan = self.plan(PROGRAM, PROGRAM.replace("at=(0, 20, 0)", "at=(0, 21, 0)"))
        self.assertEqual(plan, {'remove': [], 'add': [], 'move': ['lid'], 'fix': [], 'release': []})

    def test_added_removed_refiled_and_fixed(self):
        new = (PROGRAM.replace("asm.part('lid', 'parts/lid.SLDPRT', at=(0, 20, 0))",
                               "asm.part('lid', 'parts/lid2.SLDPRT', at=(0, 20, 0))")
               .replace("for i, x in enumerate((0, 12)):", "for i, x in enumerate((0, 12, 24)):")
               .replace("asm.part('block', 'parts/block.SLDPRT')", "asm.part('block', 'parts/block.SLDPRT', fixed=False)"))
        plan = self.plan(PROGRAM, new)
        self.assertEqual(plan, {'remove': ['lid'], 'add': ['lid', 'pin_2'], 'move': [], 'fix': [],
                                'release': ['block']})
        self.assertEqual(self.plan(PROGRAM, PROGRAM), {'remove': [], 'add': [], 'move': [], 'fix': [], 'release': []})

    def test_patches(self):
        self.assertEqual(build._patched('a = 1\nb = 2', [{'old': 'b = 2', 'new': 'b = 3'}]), 'a = 1\nb = 3')
        for patch, code in (([{'old': 'c', 'new': 'd'}], 'PATCH_NOT_FOUND'), ([{'old': '=', 'new': ':'}],
                                                                               'PATCH_AMBIGUOUS'),
                            ([{'old': 'a'}], 'INVALID_ARGUMENT'), ([], 'INVALID_ARGUMENT')):
            with self.subTest(patch=patch), self.assertRaises(ProgramError) as caught:
                build._patched('a = 1\nb = 2', patch)
            self.assertEqual(caught.exception.code, code)


class HistoryTests(unittest.TestCase):
    def test_history_keeps_the_last_three_states_with_their_records(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'c4.SLDASM'
            for index in range(5):
                path.write_text(str(index))
                programs.write_assembly_record(path, {'schema': programs.SCHEMA, 'index': index})
                programs.keep_history(path)
            entries = sorted(programs.history_folder(path).glob('*.SLDASM'))
            self.assertEqual([entry.read_text() for entry in entries], ['2', '3', '4'])
            self.assertTrue(all(entry.with_suffix('.shape.json').is_file() for entry in entries))
            self.assertEqual(programs.read_assembly_record(path)['index'], 4)


if __name__ == '__main__':
    unittest.main()
