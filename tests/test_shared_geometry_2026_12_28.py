"""One geometry in several parts: model.include, only, grow, piece, asm.part_from_program(from_part=) and threads with several
starts, play and lead-in cones. No SolidWorks."""
import hashlib
import json
import math
import tempfile
import unittest
from pathlib import Path

from solidworks_mcp import program_include as pi
from solidworks_mcp import shape_clearance as sc
from solidworks_mcp.shape_draft import draft_components
from solidworks_mcp.shape_program import ProgramError, run_program

HULL = """width = model.parameter('width', 80)
model.folder('Hull')
raw = model.prism('Raw', [(0, 0), (width, 0), (width, 40), (0, 40)], 60)
way = model.extrude('Way', model.outline('Way_Sketch', 'Front', [
    ('line', (20, 10), (60, 10)), ('line', (60, 10), (60, 26)), ('arc', (60, 26), (58.8284271, 28.8284271), (56, 30)),
    ('line', (56, 30), (24, 30)), ('arc', (24, 30), (21.1715729, 28.8284271), (20, 26)), ('line', (20, 26), (20, 10))]), depth=60)
side = model.prism('Side', [(0, 0), (50, 0), (50, 40), (0, 40)], 200, axis='X')
opening = model.combine('Opening', [way, side], operation='intersection')
model.folder(None)
"""
BODY = HULL + "model.combine('Body', [raw, opening, model.tube('Hole', [(5, -1, 0), (5, 50, 0)], 1.5)], operation='difference')\n"


def drafted(code, parameters=None):
    return draft_components(run_program(code, parameters))


def bodies(parts):
    return sorted(name for name, item in parts.items() if item.get('solid') is not None and not item.get('consumed_by')
                  and not item.get('helper') and item.get('output') != 'sheet')


def refused(test, code, function, *args, **kwargs):
    with test.assertRaises(ProgramError) as raised:
        function(*args, **kwargs)
    test.assertEqual(raised.exception.code, code, str(raised.exception))
    return raised.exception


class Folder(unittest.TestCase):
    def setUp(self):
        self._folder = tempfile.TemporaryDirectory()
        self.addCleanup(self._folder.cleanup)
        self.folder = Path(self._folder.name)

    def write(self, name, text):
        path = self.folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8', newline='\n')
        return path

    def program(self, text):
        return pi.ProgramText(text, folder=self.folder)


class IncludeTests(Folder):
    WINDOW = """SIZE = model.parameter('size', 6)
def window(name, host, x):
    return model.combine(name, [host, model.prism('Cut_' + name, [(x, -1), (x + SIZE, -1), (x + SIZE, 9), (x, 9)], 3)],
                         operation='difference')
plate = model.prism('Plate', [(0, 0), (60, 0), (60, 20), (0, 20)], 2)
left = window('Left', 'Plate', 5)
"""

    def test_the_file_becomes_part_of_the_program(self):
        self.write('common/window.py', self.WINDOW)
        text = self.program("one = model.include('common/window.py', prefix='A_')\n"
                            "two = one.window('Right', one.left, 40)\nmodel.fillet('Round', two, 0.2)\n")
        program = run_program(text)
        self.assertEqual([node['id'] for node in program['nodes']],
                         ['A_Plate', 'A_Cut_Left', 'A_Left', 'A_Cut_Right', 'A_Right', 'Round'])
        self.assertEqual(list(program['parameters']), ['A_size'])
        entry, = program['includes']
        self.assertEqual((entry['path'], entry['text']), ('common/window.py', self.WINDOW))
        self.assertEqual(entry['sha256'], hashlib.sha256(self.WINDOW.encode()).hexdigest())
        solid = draft_components(program)['A_Right']['solid']
        self.assertAlmostEqual(solid.volume(), 60 * 20 * 2 - 2 * 6 * 9 * 2, places=3)
        # The lines of the components are lines of the program itself.
        self.assertEqual((program['component_lines']['A_Plate'], program['component_lines']['A_Right']), (1, 2))
        self.assertAlmostEqual(draft_components(run_program(text, {'A_size': 4}))['A_Right']['solid'].volume(),
                               60 * 20 * 2 - 2 * 4 * 9 * 2, places=3)

    def test_twice_with_values_of_its_own(self):
        self.write('window.py', self.WINDOW)
        program = run_program(self.program(
            "w = model.parameter('w', 8)\n"
            "model.include('window.py', prefix='A_', parameters={'size': w})\n"
            "b = model.include('window.py', 'B_', parameters={'size': w / 2})\n"
            "model.place('Far', [b.left], frame=model.frame(origin=(0, 40, 0)))\n"))
        self.assertEqual(list(program['parameters']), ['w'])
        self.assertEqual(len(program['includes']), 1)
        parts = draft_components(program)
        self.assertAlmostEqual(parts['A_Left']['solid'].volume(), 2400 - 8 * 9 * 2, places=3)
        self.assertAlmostEqual(parts['Far']['solid'].volume(), 2400 - 4 * 9 * 2, places=3)
        refused(self, 'UNKNOWN_PARAMETER', run_program,
                self.program("model.include('window.py', 'A_', parameters={'sise': 3})"))
        refused(self, 'DUPLICATE_PARAMETER', run_program,
                self.program("model.include('window.py')\nmodel.include('window.py')"))

    def test_words_and_planes_stay_what_they_are(self):
        self.write('words.py', "model.prism('Top', [(0, 0), (9, 0), (9, 9), (0, 9)], 4)\n"
                               "model.prism('union', [(0, 0), (9, 0), (9, 9), (0, 9)], 4, center=(5, 0, 0))\n"
                               "both = model.combine('Both', ['Top', 'union'], operation='union') if False else None\n"
                               "o = model.outline('O', 'Top', [('circle', (0, 0), 3)])\n"
                               "model.extrude('Pin', 'O', depth=20)\n")
        program = run_program(self.program("model.include('words.py', prefix='W_')"))
        outline = next(node for node in program['nodes'] if node['id'] == 'W_O')
        self.assertEqual(outline['geometry']['plane'], 'Top')
        self.assertIn('W_Pin', bodies(draft_components(program)))

    def test_only_what_is_asked_for(self):
        self.write('hull.py', BODY)
        text = self.program("hull = model.include('hull.py', only=['Opening'])\nmodel.fillet('Soft', hull.opening, 0.5)\n")
        program = run_program(text)
        self.assertEqual([node['id'] for node in program['nodes']], ['Way_Sketch', 'Way', 'Side', 'Opening', 'Soft'])
        self.assertEqual(program['folders']['components'].get('Way'), ['Hull'])
        refused(self, 'UNKNOWN_COMPONENT', run_program, self.program("model.include('hull.py', only=['Nope'])"))
        # model.only does the same inside one program, and frees what the dropped components consumed.
        parts = drafted(BODY + "model.only([opening, raw])\n")
        self.assertEqual(bodies(parts), ['Opening', 'Raw'])

    def test_files_that_include_files(self):
        self.write('a/outer.py', "inner = model.include('b/inner.py', 'In_')\nmodel.combine('Pair', [inner.one, "
                                 "model.prism('Two', [(0, 0), (9, 0), (9, 9), (0, 9)], 6, center=(5, 0, 0))])\n")
        self.write('a/b/inner.py', "one = model.prism('One', [(0, 0), (9, 0), (9, 9), (0, 9)], 4)\nmodel.fillet('Rest', "
                                   "model.prism('Aside', [(30, 0), (39, 0), (39, 9)], 4), 0.3)\n")
        program = run_program(self.program("model.include('a/outer.py', 'Out_')"))
        self.assertEqual([node['id'] for node in program['nodes']],
                         ['Out_In_One', 'Out_In_Aside', 'Out_In_Rest', 'Out_Two', 'Out_Pair'])
        self.assertEqual(sorted(item['path'] for item in program['includes']), ['a/outer.py', 'b/inner.py'])
        self.write('loop.py', "model.include('loop.py')")
        refused(self, 'INCLUDE_LOOP', run_program, self.program("model.include('loop.py')"))

    def test_refusals_name_the_file_and_the_line(self):
        self.write('bad.py', "x = 1\ny = [1, 2][5]\n")
        error = refused(self, 'PROGRAM_EXCEPTION', run_program, self.program("a = 1\nmodel.include('bad.py')"))
        self.assertEqual((error.details['line'], error.details['include'], error.details['include_line']), (2, 'bad.py', 2))
        self.write('bad.py', "x = 1\nimport os\n")
        error = refused(self, 'PROGRAM_SYNTAX', run_program, self.program("model.include('bad.py')"))
        self.assertEqual((error.details['include'], error.details['include_line'], error.details['line']), ('bad.py', 2, 1))
        self.write('bad.py', "for i in range(9999):\n    for k in range(99):\n        x = i\n")
        error = refused(self, 'PROGRAM_LIMIT', run_program, self.program("model.include('bad.py')"))
        self.assertEqual(error.details['include'], 'bad.py')
        self.write('good.py', "a = 1\n")
        error = refused(self, 'INCLUDE_NAME', run_program, self.program("print(model.include('good.py').b)"))
        self.assertIn('it has: a', str(error))
        refused(self, 'INCLUDE_NOT_FOUND', run_program, self.program("model.include('nowhere.py')"))
        refused(self, 'INCLUDE_PATH', run_program, "model.include('good.py')")
        refused(self, 'PROGRAM_SYNTAX', run_program, self.program("p = 'good.py'\nmodel.include(p)"))
        refused(self, 'PROGRAM_SYNTAX', run_program, self.program("model.include('good.py')._names"))

    def test_the_fingerprint_follows_the_files(self):
        plain = "model.prism('A', [(0, 0), (9, 0), (9, 9)], 4)"
        self.assertEqual(pi.fingerprint(plain), hashlib.sha256(plain.encode()).hexdigest())
        self.write('window.py', self.WINDOW)
        text = self.program("model.include('window.py')")
        before = pi.fingerprint(text)
        self.assertEqual(before, pi.fingerprint(self.program("model.include('window.py')")))
        self.write('window.py', self.WINDOW.replace("'size', 6", "'size', 7"))
        self.assertNotEqual(before, pi.fingerprint(text))


class RecordTests(Folder):
    """The part keeps the text of the shared file."""

    def record(self, text, name='a.SLDPRT'):
        program = run_program(text)
        native = {'parameter_bindings': {key: {'unit': 'mm', 'dimension': f'D{i + 1}@ShapeParameters'}
                                         for i, key in enumerate(program['parameters'])},
                  'ownership': {'Plate': ['Plate']}, 'feature_inventory': [['Plate', 'Extrusion']]}
        record = {'source': str(text), 'program': json.loads(json.dumps(program, default=str)), 'native': native}
        part = self.folder / name
        part.write_bytes(b'part')
        record['native_file_sha256'] = hashlib.sha256(b'part').hexdigest()
        part.with_suffix('.shape.json').write_text(json.dumps(record), encoding='utf-8')
        return record, part

    def test_a_changed_file_is_named_and_an_edit_takes_it(self):
        from solidworks_mcp.automation.shape_service import edited_program
        from solidworks_mcp.shape_responses import compact_context
        path = self.write('window.py', IncludeTests.WINDOW)
        record, _ = self.record(self.program("model.include('window.py')"))
        self.assertEqual(pi.changed_includes(record), [])
        path.write_text(IncludeTests.WINDOW.replace("'Left', 'Plate', 5", "'Left', 'Plate', 25"), encoding='utf-8')
        found, = pi.changed_includes(record)
        self.assertEqual((found['path'], found['change']), ('window.py', 'changed'))
        at = lambda program: draft_components(program)['Cut_Left']['solid'].bounding_box()[0]
        values = {key: item['value'] for key, item in record['program']['parameters'].items()}
        # The part as it stands is drafted with the text it was built from, an edit with the file as it is now.
        self.assertEqual(at(edited_program(record, None, None, None, lambda: values)[1]), 5.)
        _, program, changed = edited_program(record, None, None, {}, lambda: values)
        self.assertEqual((at(program), changed), (25., 0))
        # A default the file changed holds; a value somebody set stays while its default does.
        size = lambda values, given: edited_program(record, None, None, given, lambda: values)[1]['parameters']['size']['value']
        self.assertEqual((size({'size': 6.}, {}), size({'size': 6.5}, {}), size({'size': 6.5}, {'size': 5})), (6., 6.5, 5.))
        text = path.read_text(encoding='utf-8')
        path.write_text(text.replace("'size', 6", "'size', 8"), encoding='utf-8')
        self.assertEqual((size({'size': 6.}, {}), size({'size': 6.}, {'size': 5})), (8., 5.))
        path.write_text(text, encoding='utf-8')
        _, patched, _ = edited_program(record, None, [{'old': "model.include('window.py')",
                                                       'new': "model.include('window.py', 'B_')"}], None, lambda: {})
        self.assertIn('B_Left', [node['id'] for node in patched['nodes']])
        self.assertEqual(compact_context({'warnings': [1], 'includes_changed': [found]})['includes_changed'], [found])
        path.unlink()
        self.assertEqual(pi.changed_includes(record)[0]['change'], 'missing')
        _, kept, _ = edited_program(record, None, None, {}, lambda: values)
        self.assertEqual(at(kept), 5.)
        warning, = pi.warnings(kept)
        self.assertEqual(warning['code'], 'INCLUDE_KEPT')
        from solidworks_mcp.shape_checks import program_warnings
        self.assertIn('INCLUDE_KEPT', [item['code'] for item in program_warnings(kept)])

    def test_the_plan_of_an_edit_and_its_answers(self):
        from solidworks_mcp.automation import SolidWorksAutomation
        from solidworks_mcp.shape_responses import compact_analysis
        path = self.write('window.py', IncludeTests.WINDOW)
        main = self.write('main.py', "model.include('window.py')\n")
        service = SolidWorksAutomation()
        answer = service.execute_model_code(mode='analyze', code_path=str(main))
        self.assertTrue(answer['success'], answer)
        self.assertNotIn('def window', json.dumps(answer, default=str))              # the texts stay out of the answers
        item, = answer['data']['includes']
        self.assertEqual((item['path'], item['characters']), ('window.py', len(IncludeTests.WINDOW)))
        self.assertEqual(compact_analysis(answer['data'])['includes'], ['window.py'])
        _, part = self.record(self.program("model.include('window.py')\n"))
        path.write_text(IncludeTests.WINDOW.replace("'Left', 'Plate', 5", "'Left', 'Plate', 25"), encoding='utf-8')
        plan = service.execute_model_code(mode='analyze', document_path=str(part), parameters={})
        self.assertTrue(plan['success'], plan)
        self.assertEqual(plan['data']['changed_components'], ['Cut_Left', 'Left'])
        self.assertEqual(plan['data']['changed_source_lines'], 0)
        self.assertNotIn('def window', json.dumps(plan, default=str))

    def test_a_request_is_another_one_after_a_change_of_the_file(self):
        from solidworks_mcp.automation.request_execution import request_spec
        path = self.write('window.py', IncludeTests.WINDOW)
        main = self.write('main.py', "model.include('window.py')\n")
        _, part = self.record(self.program("model.include('window.py')\n"))
        assembly = self.folder / 'Case.SLDASM'
        assembly.write_bytes(b'assembly')
        self.write('b.py', "model.include('window.py', 'B_')\n")
        program = {'parts': [{'component': 'b', 'source_path': str(self.folder / 'b.py')}]}
        assembly.with_suffix('.shape.json').write_text(json.dumps({'program': program}), encoding='utf-8')
        edit = {'mode': 'edit', 'expected_revision': 'r', 'parameters': {}}
        calls = {'create': {'mode': 'create', 'code_path': str(main), 'output_path': str(self.folder / 'new.SLDPRT')},
                 'edit': {**edit, 'document_path': str(part)},
                 'patch': {**edit, 'document_path': str(self.folder / 'plain.SLDPRT'),
                           'patch': [{'old': 'x = 1', 'new': "skin = model.include('window.py')"}]},
                 'assembly': {**edit, 'document_path': str(assembly)}}
        keys = lambda: {name: request_spec('execute_model_code', call)['key'] for name, call in calls.items()}
        before = keys()
        self.assertEqual(before, keys())
        path.write_text(IncludeTests.WINDOW + '# another line', encoding='utf-8')
        after = keys()
        for name in calls:
            self.assertNotEqual(before[name], after[name], name)
        plain = {'mode': 'edit', 'document_path': str(self.folder / 'p.SLDPRT'), 'expected_revision': 'r', 'code': 'a = 1'}
        self.assertNotIn('files_sha256', request_spec('execute_model_code', plain)['request']['arguments'])

    def test_a_kept_state_of_another_file_is_another_program(self):
        record, _ = self.record(self.program("model.prism('A', [(0, 0), (9, 0), (9, 9)], 4)"))
        self.assertTrue(pi.same_source(record, json.loads(json.dumps(record))))
        path = self.write('window.py', IncludeTests.WINDOW)
        text = "model.include('window.py')"
        first, _ = self.record(self.program(text))
        path.write_text(IncludeTests.WINDOW + '# another line', encoding='utf-8')
        second, _ = self.record(self.program(text))
        self.assertEqual(first['source'], second['source'])
        self.assertFalse(pi.same_source(first, second))


class AssemblyTests(Folder):
    CODE = """asm = assembly('Case')
a = asm.part_from_program('a', 'a.py', 'a.SLDPRT')
b = asm.part_from_program('b', 'b.py', 'b.SLDPRT', at=(0, 50, 0))
"""

    def resolved(self, code):
        from solidworks_mcp.automation import assembly_program as programs
        return programs.resolve(programs.run_assembly_program(code, folder=str(self.folder)), str(self.folder))

    def test_a_change_of_the_common_file_rebuilds_both_parts(self):
        """The test of the report: two parts of one common file; its edit rebuilds both."""
        from solidworks_mcp.automation import assembly_program as programs
        path = self.write('window.py', IncludeTests.WINDOW)
        for name in 'ab':
            self.write(name + '.py', f"model.include('window.py', prefix='{name.upper()}_')\n")
        before = programs.stored_program(self.resolved(self.CODE))
        for part in before['parts']:
            Path(part['path']).write_bytes(b'x')
            Path(part['path']).with_suffix('.shape.json').write_text(json.dumps({
                'program': {'program_hash': programs.part_program_hash({**part, 'text': pi.ProgramText(
                    f"model.include('window.py', prefix='{part['component'].upper()}_')\n", folder=self.folder)})}}),
                encoding='utf-8')
        same = programs.part_actions(self.resolved(self.CODE), before, 'edit')
        self.assertEqual([item['action'] for item in same], ['keep', 'keep'])
        path.write_text(IncludeTests.WINDOW.replace("'size', 6", "'size', 7"), encoding='utf-8')
        after = programs.part_actions(self.resolved(self.CODE), before, 'edit')
        self.assertEqual([item['action'] for item in after], ['rebuild', 'rebuild'])

    def test_a_piece_of_another_part(self):
        """The test of the report: the joint has 0.2 mm on all sides."""
        from solidworks_mcp.automation import assembly_program as programs
        self.write('body.py', BODY)
        code = """asm = assembly('Case')
body = asm.part_from_program('body', 'body.py', 'body.SLDPRT', parameters={'width': 90}, at=(5, 0, 0),
                             rotate=[('x', 20), ('z', 30)])
hatch = asm.part_from_program('hatch', from_part=body, keep='Opening', clearance=0.2, output_path='hatch.SLDPRT',
                              code="model.fillet('Edge', 'hatch', 0.2)")
"""
        program = self.resolved(code)
        body, hatch = program['parts']
        self.assertEqual(hatch['parameters'], {'width': 90})
        placed = {item['name']: item['matrix'] for item in program['components']}
        self.assertNotEqual(placed['body'][1], 0.)
        for first, second in zip(placed['body'], placed['hatch']):
            self.assertAlmostEqual(first, second, places=9)
        self.assertEqual([node['id'] for node in run_program(hatch['text'], hatch['parameters'])['nodes']][-2:],
                         ['hatch', 'Edge'])
        first = programs._drafted(body['text'], body['parameters'])['solid']
        parts = drafted(hatch['text'].replace("model.fillet('Edge', 'hatch', 0.2)", ''), hatch['parameters'])
        self.assertEqual(bodies(parts), ['hatch'])
        second = parts['hatch']['solid']
        self.assertAlmostEqual((first ^ second).volume(), 0., places=6)
        self.assertAlmostEqual(first.min_gap(second, 3.), .2, delta=.002)
        # Every side of the joint: the hatch moved by 0.19 mm any way stays clear, by 0.21 mm it does not.
        for way in ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, -1)):
            touch = lambda size: (first ^ second.translate([size * v for v in way])).volume()
            self.assertLess(touch(.19), 1e-3, way)
            self.assertGreater(touch(.25), 1e-2, way)
        before = hatch['sha256']
        self.write('body.py', BODY.replace('(5, -1, 0), (5, 50, 0)', '(6, -1, 0), (6, 50, 0)'))
        self.assertNotEqual(self.resolved(code)['parts'][1]['sha256'], before)

    def test_refusals(self):
        from solidworks_mcp.automation import assembly_program as programs
        self.write('body.py', BODY)
        start = "asm = assembly('C')\nbody = asm.part_from_program('body', 'body.py', 'body.SLDPRT')\n"
        for text in ("asm.part_from_program('h', from_part='nope', keep='Opening', output_path='h.SLDPRT')",
                     "asm.part_from_program('h', from_part=body, output_path='h.SLDPRT')",
                     "asm.part_from_program('h', keep='Opening', output_path='h.SLDPRT', code='x = 1')",
                     "asm.part_from_program('h', from_part=body, keep='Opening', clearance=-1, output_path='h.SLDPRT')"):
            with self.subTest(text=text):
                refused(self, 'INVALID_PART_PROGRAM', programs.run_assembly_program, start + text, folder=str(self.folder))


class GrowTests(unittest.TestCase):
    def volume(self, text, name='B'):
        return drafted(text)[name]['solid'].volume()

    def test_every_face_moves_by_the_same_distance(self):
        angle = "a = model.prism('A', [(0, 0), (20, 0), (20, 10), (10, 10), (10, 20), (0, 20)], 8)\n"
        self.assertAlmostEqual(self.volume(angle + "model.grow('B', a, 1)"), 384. * 10, places=3)
        self.assertAlmostEqual(self.volume(angle + "model.grow('B', a, -1)"), 224. * 6, places=3)
        turned = "a = model.prism('A', [(0, 20), (10, 20), (10, 10), (20, 10), (20, 0), (0, 0)], 8)\n"
        self.assertAlmostEqual(self.volume(turned + "model.grow('B', a, 1)"), 384. * 10, places=3)
        ring = "a = model.revolve('A', [(0, 4), (10, 4), (10, 6), (0, 6)], closed=True)\nmodel.grow('B', a, 1)"
        self.assertAlmostEqual(self.volume(ring), math.pi * (49 - 9) * 12, delta=4.)
        cone = "a = model.revolve('A', [(0, 0), (10, 10)])\nmodel.grow('B', a, 1)"
        self.assertAlmostEqual(self.volume(cone), math.pi * (11 + math.sqrt(2)) ** 3 / 3, delta=4.)
        rod = "a = model.tube('A', [(0, 0, 0), (0, 10, 0)], 3)\nmodel.grow('B', a, 0.5)"
        self.assertAlmostEqual(self.volume(rod), math.pi * 3.5 ** 2 * 11, delta=1.)
        box = "a = model.rounded_prism('A', 20, 10, 6, 2)\nmodel.grow('B', a, 1)"
        self.assertAlmostEqual(self.volume(box), (22 * 12 - (4 - math.pi) * 9) * 8, delta=.5)

    def test_outlines_with_arcs_and_holes(self):
        plate = "a = model.extrude('A', model.outline('S', 'Front', [('circle', (0, 0), 10), ('circle', (3, 0), 2), " \
                "('circle', (-5, 0), 0.5)]), depth=5, direction=(0, 0, -1))\nmodel.grow('B', a, 1)"
        part = drafted(plate)['B']['solid']
        self.assertAlmostEqual(part.volume(), math.pi * (121 - 1) * 7, delta=5.)       # the smallest hole closes
        self.assertEqual([round(part.bounding_box()[k], 4) for k in (2, 5)], [-6., 1.])
        loop = [('line', (0, 0), (10, 0)), ('arc', (10, 0), (15, 5), (10, 10)), ('line', (10, 10), (0, 10)),
                ('arc', (0, 10), (-5, 5), (0, 0))]
        grown = sc.offset_outline(loop, 1.)
        self.assertEqual([segment[0] for segment in grown], ['line', 'arc', 'line', 'arc'])
        self.assertAlmostEqual(math.dist(grown[1][2], (10, 5)), 6., places=9)
        bitten = [('line', (0, 0), (20, 0)), ('line', (20, 0), (20, 10)), ('line', (20, 10), (14, 10)),
                  ('arc', (14, 10), (10, 6), (6, 10)), ('line', (6, 10), (0, 10)), ('line', (0, 10), (0, 0))]
        shrunk = sc.offset_outline(bitten, -1.)
        arc = next(segment for segment in shrunk if segment[0] == 'arc')
        self.assertAlmostEqual(math.dist(arc[2], (10, 10)), 5., places=9)
        self.assertAlmostEqual(arc[1][1], 9., places=9)
        rounded = sc.offset_loop([('line', (0, 0), (20, 0)), ('line', (20, 0), (20, 9.5)), ('arc', (20, 9.5), (
            20 - .5 + .5 * math.sqrt(.5), 9.5 + .5 * math.sqrt(.5)), (19.5, 10)), ('line', (19.5, 10), (0, 10)),
            ('line', (0, 10), (0, 0))], -1.)
        self.assertEqual([segment[0] for segment in rounded], ['line'] * 4)          # a small rounding becomes a corner
        self.assertAlmostEqual(math.dist(rounded[2][1], (19, 9)), 0., places=9)

    def test_combined_bodies_and_copies(self):
        text = "a = model.prism('A', [(0, 0), (20, 0), (20, 10), (0, 10)], 8)\n" \
               "b = model.tube('T', [(5, 5, -9), (5, 5, 9)], 2)\nc = model.mirror('M', [b])\n" \
               "d = model.combine('D', [a, b, c], operation='difference')\nmodel.grow('E', d, 0.5)"
        parts = drafted(text)
        self.assertEqual(bodies(parts), ['D', 'E'])
        self.assertAlmostEqual(parts['E']['solid'].volume(), 21 * 11 * 9 - math.pi * 1.5 ** 2 * 9, delta=.3)
        refused(self, 'GROW_UNSUPPORTED', run_program, "b = model.tube('T', [(5, 5, -9), (5, 5, 9)], 2)\n"
                "c = model.mirror('M', [b])\nmodel.grow('E', c, 0.5)")

    def test_refusals(self):
        for text, code in (("a = model.ellipsoid('A', (5, 6, 7))\nmodel.grow('B', a, 1)", 'GROW_UNSUPPORTED'),
                           ("a = model.tube('A', [(0, 0, 0), (0, 9, 0), (9, 9, 0)], 1)\nmodel.grow('B', a, 1)", 'GROW_UNSUPPORTED'),
                           ("a = model.prism('A', [(0, 0), (9, 0), (9, 9)], 1)\nmodel.grow('B', a, -1)", 'GROW_TOO_FAR'),
                           ("model.prism('A', [(0, 0), (9, 0), (9, 9)], 1)\nmodel.grow('B', 'C', 1)", 'UNKNOWN_COMPONENT'),
                           (BODY + "model.piece('H', 'Raw')", 'INVALID_PIECE'),
                           (BODY + "model.piece('H', 'Opening', clearance=20)", 'INVALID_CLEARANCE')):
            with self.subTest(code=code, text=text[-40:]):
                refused(self, code, run_program, text)

    def test_the_piece_of_an_extruded_cut(self):
        text = "a = model.prism('A', [(0, 0), (40, 0), (40, 30), (0, 30)], 10)\n" \
               "model.extrude('Cut', model.outline('S', 'Front', [('circle', (20, 15), 8)]), operation='cut', depth=9, " \
               "direction=(0, 0, 1), scope=[a])\n"
        parts = drafted(text + "model.piece('Lid', 'Cut', clearance=0.5)")
        self.assertEqual(bodies(parts), ['Lid'])
        self.assertAlmostEqual(parts['Lid']['solid'].volume(), math.pi * 7.5 ** 2 * 4.5, delta=2.)


class ThreadTests(unittest.TestCase):
    ROD = "rod = model.revolve('Rod', [(-5, 3.6), (12, 3.6)])\n"
    BLOCK = "block = model.prism('Block', [(-7, -7), (7, -7), (7, 7), (-7, 7)], 6, center=(0, 5, 0), axis='Y')\n" \
            "bore = model.revolve('Bore', [(1, 3.85), (9, 3.85)])\n" \
            "bored = model.combine('Bored', [block, bore], operation='difference')\n"
    NUMBERS = "radius=3.6, pitch=4, length=10"

    def solid(self, text, name):
        return drafted(text)[name]['solid'].simplify(.01)

    def test_the_gap_of_a_pair_is_the_play(self):
        for profile, depth in (('round', 1.2), ('v60', 1.4)):
            with self.subTest(profile=profile):
                tail = f"{self.NUMBERS}, depth={depth}, profile='{profile}', starts=2"
                screw = self.solid(self.ROD + f"model.thread('Screw', rod, {tail})", 'Screw')
                nut = self.solid(self.BLOCK + f"model.thread('Nut', bored, {tail}, internal=True, play=0.25)", 'Nut')
                self.assertLess((screw ^ nut).volume(), 1e-3)
                cut = lambda part: part.trim_by_plane((0, 1, 0), 4.).trim_by_plane((0, -1, 0), -6.)
                self.assertAlmostEqual(cut(screw).min_gap(cut(nut), .5), .25, delta=.02)
                turned = nut.rotate([0, 180, 0])                    # two starts: half a turn is the same thread
                self.assertAlmostEqual((turned ^ nut).volume() / nut.volume(), 1., delta=2e-3)

    def test_lead_in_cones(self):
        tail = f"{self.NUMBERS}, depth=1.2, starts=2"
        plain = self.solid(self.ROD + f"model.thread('T', rod, {tail})", 'T')
        cones = self.solid(self.ROD + f"model.thread('T', rod, {tail}, lead_in=(1.5, 2))", 'T')
        def wide(part, y):
            layer = part.trim_by_plane((0, 1, 0), y - .05).trim_by_plane((0, -1, 0), -y - .05)
            return max(math.hypot(x, z) for x, _, z in layer.to_mesh().vert_properties[:, :3])
        self.assertAlmostEqual(wide(cones, 5.), 4.8, delta=.02)
        self.assertLess(wide(cones, .5), 4.8 - .6)
        self.assertLess(wide(cones, 9.5), 4.8 - .6)
        self.assertLess(cones.volume(), plain.volume())
        self.assertAlmostEqual(cones.bounding_box()[1], -5., places=3)          # the plain rod below stays
        nut = self.solid(self.BLOCK + "model.thread('N', bored, radius=3.6, pitch=4, length=6, center=(0, 2, 0), depth=1.2, "
                         "starts=2, internal=True, play=0.2, lead_in=1.4)", 'N')
        self.assertGreater(self.solid(self.BLOCK, 'Bored').volume(), nut.volume() + 50.)

    def test_a_plain_thread_stays_what_it_was(self):
        text = self.ROD + f"model.thread('T', rod, {self.NUMBERS}, depth=1.2)"
        self.assertEqual(run_program(text)['program_hash'], run_program(text[:-1] + ', starts=1, play=0, lead_in=0)')['program_hash'])

    def test_refusals(self):
        for extra, code in (('depth=2.1, starts=2', 'COIL_TURNS_TOUCH'), ('depth=1, starts=9', 'INVALID_THREAD'),
                            ('depth=0.5, play=0.5', 'INVALID_THREAD'), ('depth=1, lead_in=6', 'INVALID_THREAD'),
                            ("depth=1, starts=2, profile='cosmetic'", 'INVALID_THREAD'),
                            ("depth=1, play=0.4, profile='v60'", 'INVALID_THREAD')):
            with self.subTest(extra=extra):
                refused(self, code, run_program, self.ROD + f"model.thread('T', rod, {self.NUMBERS}, {extra})")


if __name__ == '__main__':
    unittest.main()
