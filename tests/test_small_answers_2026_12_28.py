"""Small answers and refusals: one
test for every row that cost a call. No SolidWorks."""
import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from solidworks_mcp import argument_check, server
from solidworks_mcp.automation import appearance, assembly_build, assembly_mates, assembly_program as programs
from solidworks_mcp.automation import parameter_edits, preview_facts, subassembly_draft
from solidworks_mcp.automation.assembly_transforms import matrix16
from solidworks_mcp.automation.motion_rules import compose
from solidworks_mcp.automation.shape_reconcile import prepare_reconcile, without_parameters

from solidworks_mcp.shape_program import ProgramError, run_program
from tests.test_positions_2026_12_27 import analysed, box

BLOCK = "model.prism('Body', [(0, 0), (20, 0), (20, 10), (0, 10)], 5, center=(0, 0, 2.5))\n"


def answered(tool, arguments):
    """The structured answer of an MCP call that never reaches SolidWorks."""
    return asyncio.run(server._mcp_call_tool(tool, arguments)).structuredContent


def cube(size=10., at=(0., 0., 0.)):
    """(12, 3, 3) triangles of a box, seen from outside."""
    from manifold3d import Manifold
    mesh = Manifold.cube([size] * 3).translate(list(at)).to_mesh()
    return np.asarray(mesh.vert_properties)[:, :3][np.asarray(mesh.tri_verts)]


def write_stl(path, triangles):
    from solidworks_mcp.mesh_cleanup import write_binary_stl
    write_binary_stl(path, np.asarray(triangles, float))


class ProgramTextTests(unittest.TestCase):
    def test_an_assembly_program_has_the_functions_of_a_shape_program(self):
        program, _ = analysed("print('placed at', hypot(3, 4))\n",
                              a=(box(5, 5, 5), '(hypot(3, 4), degrees(atan2(1, 1)), tan(0) + asin(0) + acos(1))'))
        self.assertEqual([round(v, 6) for v in program['components'][0]['at']], [5., 45., 0.])
        self.assertEqual(program['stdout'], 'placed at 5.0\n')
        self.assertNotIn('stdout', programs.stored_program(program))
        # Every function of a shape program has its answer in an assembly program too.
        from solidworks_mcp.program_limits import assembly_names
        from solidworks_mcp.shape_program import math_functions
        self.assertLessEqual(set(math_functions(None)), set(assembly_names()[0]))

    def test_a_program_that_runs_too_long_names_its_loop(self):
        text = ("n = 0\nfor i in range(300):\n    for j in range(300):\n        n = n + 1\n" + BLOCK)
        with self.assertRaises(ProgramError) as raised:
            run_program(text)
        self.assertEqual(raised.exception.code, 'PROGRAM_LIMIT')
        self.assertIn(raised.exception.details['line'], (3, 4))
        self.assertGreater(raised.exception.details['passes'], 20000)
        self.assertRegex(str(raised.exception), r'line [34] ran \d+ times')
        with self.assertRaises(ProgramError) as raised:
            programs.run_assembly_program("asm = assembly('T')\nn = 0\nfor i in range(9000):\n    n += 1\n    n -= 1\n"
                                          "for i in range(9000):\n    n += 1\n    n -= 1\n    n += 2\n")
        self.assertEqual(raised.exception.code, 'PROGRAM_LIMIT')
        self.assertIn('source_line', raised.exception.details)
        with self.assertRaises(ProgramError) as raised:
            programs.run_assembly_program("asm = assembly('T')\n\nasm.check.clearance('a', 'b', min_mm=1)\n")
        self.assertEqual((raised.exception.code, raised.exception.details['line']), ('PROGRAM_EXCEPTION', 3))

    def test_no_program_names_the_argument_that_holds_it(self):
        found = answered('execute_model_code', {'mode': 'analyze'})
        self.assertEqual(found['error_name'], 'EMPTY_PROGRAM')
        self.assertIn('code_path', found['message'])


class ArgumentTests(unittest.TestCase):
    def test_names_of_other_tools_are_taken(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'part.py'
            path.write_text(BLOCK, encoding='utf-8')
            found = answered('execute_model_code', {'mode': 'analyze', 'source_path': str(path)})
            self.assertTrue(found['success'], found)
            self.assertEqual(found['data']['normalized'], {'source_path': 'code_path'})
            for tool, arguments in (('probe_model', {'mode': 'sections', 'source': 'draft', 'plane': {'axis': 'Z',
                                                     'offset_mm': 2.}, 'image': False, 'directory': folder}),):
                answer = answered(tool, {**arguments, 'code_path': str(path)})
                self.assertTrue(answer['success'], answer)
        schema = server._full_tool('close_document').inputSchema
        self.assertEqual(argument_check.normalize('close_document', schema, {'filepath': 'C:/a.SLDPRT'}),
                         ({'document_path': 'C:/a.SLDPRT'}, {'filepath': 'document_path'}))
        # A tool that has the name keeps it.
        schema = server._full_tool('open_document').inputSchema
        self.assertEqual(argument_check.normalize('open_document', schema, {'filepath': 'C:/a.SLDPRT'})[1], {})

    def test_code_and_code_path_are_one_program(self):
        found = answered('probe_model', {'mode': 'sections', 'source': 'draft', 'code': BLOCK, 'code_path': 'C:/a.py'})
        self.assertEqual(found['error_name'], 'INVALID_ARGUMENT')

    def test_a_value_that_is_too_long_names_the_limit_and_is_not_repeated(self):
        found = answered('expert_tools', {'action': 'call', 'name': 'session_lease',
                                          'arguments': {'action': 'acquire', 'label': 'x' * 81}})
        self.assertFalse(found['success'])
        self.assertIn('81 characters, at most 80', found['message'])
        found = answered('execute_model_code', {'mode': 'analyze', 'code': '#' * 150001})
        self.assertIn('150001 characters, at most 150000', found['message'])
        self.assertLess(len(found['message']), 300)


class MateAndColourTests(unittest.TestCase):
    def test_a_mate_without_an_error_says_zero(self):
        records = [{'name': 'a'}, {'name': 'b', 'error': 47, 'error_name': 'over defined'}]
        with patch.object(assembly_mates, 'read_mates', return_value=records), \
                patch.object(assembly_mates, '_assembly', return_value=(None, None)):
            self.assertEqual([item['error'] for item in assembly_mates.mates()], [0, 47])

    def test_a_colour_read_and_written_again_keeps_its_step(self):
        kept = lambda value: int(value * 255.)                      # SolidWorks cuts to a step
        for step in range(256):
            with self.subTest(step=step):
                self.assertEqual(kept(appearance.whole_step(round(step / 255., 4))), step)
                self.assertEqual(kept(appearance.material_values([step] * 3)[0] if step > 1 else step / 255.), step)

    def test_a_script_assignment_writes_whole_steps(self):
        class Part:
            @property
            def MaterialPropertyValues(self):
                return self.kept

            @MaterialPropertyValues.setter
            def MaterialPropertyValues(self, value):
                self.kept = [int(v * 255.) / 255. for v in list(value.value)[:3]] + list(value.value)[3:]
        part, read = Part(), [round(v / 255., 4) for v in (126, 125, 11)] + [1., 1., .5, .4, 0., 0.]
        for _ in range(3):
            read = appearance.set_material_values(part, read)
        self.assertEqual([round(v * 255) for v in read[:3]], [126, 125, 11])


class Equations:
    """IEquationMgr of a part: the texts in order."""

    def __init__(self, *texts):
        self.texts = list(texts)

    def GetCount(self):
        return len(self.texts)

    def Equation(self, index):
        return self.texts[index]

    def Delete(self, index):
        del self.texts[index]
        return 1


class ParameterTests(unittest.TestCase):
    OLD = "H = model.parameter('H', 100)\nW = model.parameter('W', 20)\n"

    def record(self):
        return {'program': run_program(self.OLD + "model.dome('A', W / 5, 2)"), 'native': {
            'parameter_bindings': {name: {'dimension': f'D{index + 1}@ShapeParameters', 'unit': 'mm', 'native_name': name,
                                          'global_index': index * 2} for index, name in enumerate('HW')},
            'dimension_equations': {f'D{index + 1}@ShapeParameters': {'index': index * 2 + 1, 'expression': f'"{name}"'}
                                    for index, name in enumerate('HW')},
            'ownership': {'A': {}}, 'feature_inventory': {'A': 'Revolve', 'ShapeParameters': 'ProfileFeature'}}}

    def equations(self, *more):
        return Equations('"H" = 100mm', '"D1@ShapeParameters" = "H"', '"W" = 20mm', '"D2@ShapeParameters" = "W"', *more)

    def test_the_plan_names_what_goes(self):
        plan, _, after = prepare_reconcile(self.record(), run_program("W = model.parameter('W', 20)\n"
                                                                      "model.dome('A', W / 5, 2)"))
        self.assertEqual((plan['removed_parameters'], plan['added_parameters'], plan['remove'], plan['build']),
                         (['H'], [], [], []))
        from solidworks_mcp.automation.shape_service import edit_plan
        self.assertEqual(edit_plan(plan)['removed_parameters'], ['H'])

    def test_a_unit_cannot_change(self):
        with self.assertRaises(ProgramError) as raised:
            prepare_reconcile(self.record(), run_program("W = model.parameter('W', 20, unit='ratio')\n"
                                                         "model.dome('A', W / 5, 2)"))
        self.assertEqual((raised.exception.code, raised.exception.details['parameters']), ('PARAMETER_SCHEMA_CHANGE', ['W']))

    def test_its_equations_go_and_the_others_are_found_again(self):
        native, manager = self.record()['native'], self.equations()
        with patch.object(parameter_edits, 'typed', side_effect=lambda value, _: value), \
                patch('solidworks_mcp.automation.shape_reconcile.typed', side_effect=lambda value, _: value):
            found = without_parameters(SimpleNamespace(GetEquationMgr=lambda: manager), native, ['H'])
        self.assertEqual(found, {'removed_parameters': ['H']})
        self.assertEqual(manager.texts, ['"W" = 20mm', '"D2@ShapeParameters" = "W"'])
        self.assertEqual(native['parameter_bindings']['W']['global_index'], 0)
        self.assertEqual(native['dimension_equations'], {'D2@ShapeParameters': {'index': 1, 'expression': '"W"'}})

    def test_a_variable_an_equation_made_by_hand_uses_stays(self):
        manager = self.equations('"D1@Sketch9" = "h" * 2')           # SolidWorks does not tell H from h
        with patch.object(parameter_edits, 'typed', side_effect=lambda value, _: value), \
                self.assertRaises(ProgramError) as raised:
            parameter_edits.drop_parameters(SimpleNamespace(GetEquationMgr=lambda: manager), self.record()['native'], ['H'])
        self.assertEqual(raised.exception.code, 'PARAMETER_IN_USE')
        self.assertEqual(manager.GetCount(), 5)

    def test_a_parameter_that_comes_back_gets_a_sketch_of_its_own(self):
        self.assertEqual(parameter_edits.block_name({'feature_inventory': {'shapeparameters_h': 'ProfileFeature'}}, ['H']),
                         'ShapeParameters_H_2')
        self.assertEqual(parameter_edits.block_name({}, ['H']), 'ShapeParameters_H')
        self.assertIsNone(parameter_edits.block_name({}, []))


class SmoothnessTests(unittest.TestCase):
    def test_more_than_200_faces_are_measured_in_one_call(self):
        from solidworks_mcp.automation import surface_checks
        automation = SimpleNamespace(_runtime=SimpleNamespace(record_progress=lambda *a, **k: seen.append(k['completed'])))
        seen, faces = [], [('Body', index, SimpleNamespace(GetArea=lambda: 1e-6)) for index in range(450)]
        with patch.object(surface_checks.helpers, '_context', return_value=(automation, None)), \
                patch.object(surface_checks, '_faces_of', return_value=faces), \
                patch('solidworks_mcp.automation.com_helpers.surface_kind', return_value='bspline'), \
                patch.object(surface_checks, 'surface_grid', return_value={'samples': [[None]]}):
            found = surface_checks.smoothness('Body', edges=False)
        self.assertEqual(found['summary']['curved_faces'], 450)
        self.assertEqual((seen[0], seen[-1]), (0, 440))
        self.assertLess(len(json.dumps(surface_checks.compact_smoothness(found))), 3000)


class PreviewTests(unittest.TestCase):
    def test_a_preview_shows_its_bodies_and_counts_their_faces(self):
        with tempfile.TemporaryDirectory() as folder:
            found = preview_facts.pictures({'A': cube(), 'B': cube(5., (20., 0., 0.))}, folder)
            self.assertEqual([item['view'] for item in found], ['isometric', 'front'])
            from PIL import Image
            with Image.open(found[1]['path']) as picture:
                colours = {tuple(pixel) for pixel in np.asarray(picture.convert('RGB')).reshape(-1, 3)[::7].tolist()}
            self.assertGreater(len(colours), 2)
        self.assertEqual(preview_facts.face_counts({'A': SimpleNamespace(GetFaceCount=lambda: 6), 'B': None}), {'A': 6})

    def test_a_preview_leaves_the_kept_drafts_alone(self):
        # The notes: "empties the draft cache". A reduced program drafts from the same nodes.
        from solidworks_mcp import shape_draft
        from solidworks_mcp.automation.shape_reconcile import reduced_program
        text = ''.join(f"p{i} = model.prism('P{i}', [(0, 0), (9, 0), (9, 9), (0, 9)], 5, center=({i * 20}, 0, 0))\n"
                       for i in range(5))
        program = run_program(text)
        shape_draft.draft_components(program)
        reduced = reduced_program(program, {'P1'})
        shape_draft.draft_components(reduced)
        self.assertTrue(shape_draft.draft_components(program).meta.get('cached'))


class AssemblyFilesTests(unittest.TestCase):
    """What an analyze of an assembly program needs."""

    def folder(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        root = Path(holder.name)
        (root / 'Programs' / 'Assemblies').mkdir(parents=True)
        (root / 'parts').mkdir()
        return root

    def test_relative_files_are_found_beside_the_program_and_above_it(self):
        root = self.folder()
        (root / 'Programs' / 'block.py').write_text(BLOCK, encoding='utf-8')
        code = ("asm = assembly('Case')\nasm.part_from_program('a', code_path='Programs/block.py', "
                "output_path='parts/a.SLDPRT')\nprint(floor(2.5))\n")
        text = root / 'Programs' / 'Assemblies' / 'case.py'
        text.write_text(code, encoding='utf-8')
        found = answered('execute_model_code', {'mode': 'analyze', 'code_path': str(text)})
        self.assertTrue(found['success'], found)
        self.assertEqual(os.path.normcase(found['data']['files_relative_to']), os.path.normcase(str(root)))
        self.assertEqual(found['data']['stdout'], '2\n')

    def test_a_program_whose_files_are_nowhere_gets_the_call_that_works(self):
        root = self.folder()
        text = root / 'Programs' / 'Assemblies' / 'case.py'
        text.write_text("asm = assembly('Case')\nasm.part('a', 'parts/none.SLDPRT')\n", encoding='utf-8')
        found = answered('execute_model_code', {'mode': 'analyze', 'code_path': str(text)})
        self.assertEqual(found['error_name'], 'INVALID_PATH')
        call = found['data']['error']['recommended_actions'][0]
        self.assertEqual((call['tool'], call['arguments']['mode']), ('execute_model_code', 'analyze'))
        self.assertTrue(call['arguments']['output_path'].lower().endswith('.sldasm'))
        self.assertEqual(call['arguments']['code_path'], str(text))

    def test_a_mate_with_a_default_plane_of_a_mesh_part_is_checked(self):
        root = self.folder()
        for name in 'ab':
            (root / f'{name}.SLDPRT').write_bytes(b'part')
            write_stl(root / f'{name}.stl', cube())
        text = ("asm = assembly('Case')\na = asm.part('a', 'a.SLDPRT', mesh='a.stl', fixed=True)\n"
                "b = asm.part('b', 'b.SLDPRT', mesh='b.stl', at=(0, 0, 25))\n"
                "asm.mate.distance(a.plane('Front'), b.plane('Front'), 25)\n"
                "asm.mate.coincident(b.port('pin'), a.port('hole'))\n")
        program = programs.resolve(programs.run_assembly_program(text, None, str(root)), str(root))
        drafted = programs.draft(program)
        codes = [(item['code'], item.get('name')) for item in drafted['warnings'] if item['code'].startswith('MATE')]
        self.assertEqual(sorted(codes), [('MATE_ENTITY_NOT_IN_DRAFT', 'hole'), ('MATE_ENTITY_NOT_IN_DRAFT', 'pin')])
        self.assertIs(drafted['mates'][0]['satisfied'], True)

    def test_the_clearance_to_an_open_mesh_is_not_that_of_the_boxes(self):
        """A bought part imported as graphics is often open: analyze gave the distance of the boxes alone, 0 for a pin in it."""
        root = self.folder()
        for name in ('pin', 'case', 'half'):
            (root / f'{name}.SLDPRT').write_bytes(b'part')

        def walls(low, high):
            """Four sheets round the pin, open at both ends."""
            ring = [(low, low), (high, low), (high, high), (low, high)]
            sides = [((*p, 0.), (*q, 0.), (*q, 10.), (*p, 10.)) for p, q in zip(ring, ring[1:] + ring[:1])]
            return np.array([[c[i] for i in pick] for c in sides for pick in ((0, 1, 2), (0, 2, 3))], float)
        write_stl(root / 'pin.stl', cube())
        write_stl(root / 'case.stl', walls(-2., 12.))
        write_stl(root / 'half.stl', walls(-2., 5.))
        text = ("asm = assembly('Case')\npin = asm.part('pin', 'pin.SLDPRT', mesh='pin.stl', fixed=True)\n"
                "case = asm.part('case', 'case.SLDPRT', mesh='case.stl')\n"
                "half = asm.part('half', 'half.SLDPRT', mesh='half.stl')\n"
                "far = asm.part('far', 'case.SLDPRT', mesh='case.stl', at=(30, 30, 0))\n"
                "asm.check.clearance(pin, case, min=1.5)\nasm.check.clearance(half, pin, min=1)\n"
                "asm.check.clearance(case, far)\nasm.check.no_interference()\nasm.check.no_interference(ignore=[(half, pin)])\n")
        drafted = programs.draft(programs.resolve(programs.run_assembly_program(text, None, str(root)), str(root)))
        near, crossing, apart, every, rest = drafted['checks']
        self.assertEqual((near['box_gap_mm'], near['draft_clearance_mm'], near['open_mesh']), (0., 2., ['case']))
        self.assertNotIn('unknown', near)
        self.assertEqual((crossing['draft_clearance_mm'], crossing['open_mesh']), (0., ['half']))
        self.assertIn('crosses or touches', crossing['unknown'])
        self.assertAlmostEqual(apart['draft_clearance_mm'], 16. * 2 ** .5, places=3)
        self.assertEqual(apart['open_mesh'], ['case', 'far'])
        # The boxes of three pairs overlap: the pin stands free in the case, the half case cuts it and the case.
        self.assertEqual(every['boxes_overlap'], [['case', 'half'], ['case', 'pin'], ['half', 'pin']])
        self.assertEqual((every['draft_overlaps'], [(item['a'], item['b'], item['open_mesh']) for item in every['draft_unknown']]),
                         ([], [('case', 'half', ['case', 'half']), ('half', 'pin', ['half'])]))
        self.assertEqual([(item['a'], item['b']) for item in rest['draft_unknown']], [('case', 'half')])
        self.assertNotIn('only_boxes', every)

    def test_a_subassembly_without_a_program_is_drawn_by_its_parts(self):
        root = self.folder()
        unit, frame = root / 'unit.SLDASM', root / 'frame.SLDPRT'
        for path in (unit, frame):
            path.write_bytes(b'native')
        write_stl(root / 'frame.mesh.stl', cube())
        # Two frames in the unit, the second one 30 mm along X; the unit stands at (100, 0, 0) turned by 90 deg about Y.
        place = matrix16((100, 0, 0), ('Y', 90))
        items = [('unit-1', str(unit), place), ('unit-1/frame-1', str(frame), compose(place, matrix16((0, 0, 0)))),
                 ('unit-1/frame-2', str(frame), compose(place, matrix16((30, 0, 0)))), ('top-1', str(frame), place)]
        inner = subassembly_draft.inside(items)
        self.assertEqual([item['name'] for item in inner[str(unit)]], ['frame-1', 'frame-2'])
        self.assertAlmostEqual(inner[str(unit)][1]['matrix'][9], .03)
        with tempfile.TemporaryDirectory() as store, patch.dict(os.environ, {'LOCALAPPDATA': store}):
            self.assertIsNone(programs.component_draft(str(unit)))
            stat, target = unit.stat(), subassembly_draft.placements_file(str(unit))
            target.parent.mkdir(parents=True)
            target.write_text(json.dumps({'path': str(unit), 'size': stat.st_size, 'mtime_ns': stat.st_mtime_ns,
                                          'components': inner[str(unit)]}), encoding='utf-8')
            found = programs.component_draft(str(unit))
            self.assertEqual([round(v, 6) for v in found['box']], [0., 0., 0., 40., 10., 10.])
            self.assertAlmostEqual(found['solid'].volume(), 2000., places=3)
            text = ("asm = assembly('Case')\nasm.part('unit', 'unit.SLDASM', fixed=True)\n"
                    "asm.part('near', 'frame.SLDPRT', at=(42, 0, 0))\nasm.check.clearance('unit', 'near', 1)\n")
            drafted = programs.draft(programs.resolve(programs.run_assembly_program(text, None, str(root)), str(root)))
            self.assertAlmostEqual(drafted['checks'][0]['draft_clearance_mm'], 2., places=3)
            unit.write_bytes(b'changed file')
            self.assertIsNone(programs.component_draft(str(unit)))       # its placements are not known any more
            told = next(item['message'] for item in programs.draft(programs.resolve(programs.run_assembly_program(
                text), str(root)))['warnings'] if item['code'] == 'COMPONENT_GEOMETRY_UNKNOWN')
            self.assertIn('subassembly', told)
            self.assertNotIn('bind_mesh', told)                 # no mesh to bind: an assembly holds parts

    def test_the_clearance_to_a_subassembly_with_an_open_mesh(self):
        """A bought unit of closed and open meshes: analyze said only that the boxes overlap."""
        root = self.folder()
        unit = root / 'unit.SLDASM'
        for path in (unit, root / 'frame.SLDPRT', root / 'sheet.SLDPRT', root / 'ghost.SLDPRT', root / 'pin.SLDPRT'):
            path.write_bytes(b'native')
        write_stl(root / 'frame.mesh.stl', cube())
        write_stl(root / 'sheet.mesh.stl', np.array([[(0, 0, 0), (10, 0, 0), (10, 10, 0)], [(0, 0, 0), (10, 10, 0), (0, 10, 0)]], float))
        write_stl(root / 'pin.mesh.stl', cube(4.))
        place = matrix16((100, 0, 0), ('Y', 90))
        items = [('unit-1', str(unit), place), ('unit-1/frame-1', str(root / 'frame.SLDPRT'), compose(place, matrix16((0, 0, 0)))),
                 ('unit-1/sheet-1', str(root / 'sheet.SLDPRT'), compose(place, matrix16((0, 0, 30))))]

        def drafted(parts, *places):
            inner = subassembly_draft.inside(parts)[str(unit)]
            stat, target = unit.stat(), subassembly_draft.placements_file(str(unit))
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps({'path': str(unit), 'size': stat.st_size, 'mtime_ns': stat.st_mtime_ns, 'components': inner}),
                              encoding='utf-8')
            text = "asm = assembly('Case')\nunit = asm.part('unit', 'unit.SLDASM', at=(100, 0, 0), rotate=('y', 90), fixed=True)\n" + ''.join(
                f"asm.check.clearance(asm.part('pin{n}', 'pin.SLDPRT', at={at}), unit, min=1)\n" for n, at in enumerate(places))
            return programs.draft(programs.resolve(programs.run_assembly_program(text + 'asm.check.no_interference()\n', None,
                                                                                 str(root)), str(root)))
        with tempfile.TemporaryDirectory() as store, patch.dict(os.environ, {'LOCALAPPDATA': store}):
            # The unit stands turned: its frame fills x 100-110, z -10-0, its sheet is the plane x = 130.
            answer = drafted(items, (113, 3, -7), (123, 3, -7), (103, 3, -7), (128, 3, -7))
            checks, every = answer['checks'][:4], answer['checks'][4]
            self.assertEqual([item['draft_clearance_mm'] for item in checks], [3., 3., 0., 0.])
            self.assertEqual({tuple(item['open_mesh']) for item in checks}, {('unit',)})
            self.assertEqual([('draft_overlap_mm3' in item, 'unknown' in item) for item in checks],
                             [(False, False), (False, False), (True, False), (False, True)])
            self.assertAlmostEqual(checks[2]['draft_overlap_mm3'], 64., places=2)      # inside the closed frame, touching no facet
            self.assertEqual([(item['a'], item['b'], item['volume_mm3']) for item in every['draft_overlaps']], [('pin2', 'unit', 64.)])
            self.assertEqual([(item['a'], item['b'], item['open_mesh']) for item in every['draft_unknown']], [('pin3', 'unit', ['unit'])])
            self.assertEqual((answer['warnings'], answer['components'][0]['open_meshes']), ([], 1))
            hidden = drafted([*items, ('unit-1/ghost-1', str(root / 'ghost.SLDPRT'), place)], (113, 3, -7), (115, 3, -7))
            self.assertNotIn('draft_clearance_mm', hidden['checks'][0])       # a part the draft cannot draw may be nearer
            self.assertEqual(hidden['checks'][2]['only_boxes'], [['pin0', 'unit'], ['pin1', 'unit']])
            self.assertEqual([(item['a'], item['b'], item['volume_mm3']) for item in hidden['checks'][2]['draft_overlaps']],
                             [('pin0', 'pin1', 32.)])
            self.assertEqual([item['code'] for item in hidden['warnings']], ['COMPONENT_GEOMETRY_PARTIAL'])

    def test_the_answer_of_a_revision_writes_the_program(self):
        """get_model_context(detail='revision', include_source, source_path)."""
        from solidworks_mcp.tool_registry import dispatch_new_tool
        seen = {}
        automation = SimpleNamespace(model_revision=lambda **given: seen.update(given) or {'success': True},
                                     get_model_context=lambda document_path=None: None)
        dispatch_new_tool(automation, 'get_model_context', {'detail': 'revision', 'include_source': True,
                                                            'source_path': 'C:/program.py', 'document_path': 'C:/a.SLDPRT'})
        self.assertEqual((seen['include_source'], seen['source_path']), (True, 'C:/program.py'))
        self.assertTrue(callable(server.sw_automation.model_revision))
        self.assertTrue(callable(assembly_build.keep_part_meshes))


if __name__ == '__main__':
    unittest.main()
