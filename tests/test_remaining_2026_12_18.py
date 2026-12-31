"""The improvements of 6.46.0rc58 and the fixes its check through MCP found (6.46.0rc59)."""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np


def box(low, high):
    (x0, y0, z0), (x1, y1, z1) = low, high
    v = np.array([(x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0),
                  (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1)], float)
    faces = [(0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7), (0, 1, 5), (0, 5, 4), (3, 7, 6), (3, 6, 2), (0, 4, 7),
             (0, 7, 3), (1, 2, 6), (1, 6, 5)]
    return v[np.array(faces)]


def solid(*boxes, cut=()):
    import trimesh
    result = trimesh.boolean.union([trimesh.creation.box(bounds=b) for b in boxes], engine='manifold') \
        if len(boxes) > 1 else trimesh.creation.box(bounds=boxes[0])
    if cut:
        result = trimesh.boolean.difference([result] + [trimesh.creation.box(bounds=b) for b in cut],
                                            engine='manifold')
    return np.asarray(result.triangles)


class PrintabilityTests(unittest.TestCase):
    """H-13: up with a sign, a direction or per body; bridges are not overhangs that need support."""

    def test_a_short_ceiling_held_on_both_sides_is_a_bridge(self):
        from solidworks_mcp.mesh_checks import printability
        arch = solid([[0, 0, 0], [30, 10, 10]], cut=[[[12, -1, -1], [18, 6, 11]]])
        found = printability({'Arch': arch}, up='Y')['overhangs'][0]
        self.assertFalse(found['needs_support'])
        self.assertEqual(found['bridges'][0]['span_mm'], 6.)
        shelf = solid([[0, 0, 0], [10, 20, 10]], [[10, 15, 0], [25, 20, 10]])
        self.assertTrue(printability({'Shelf': shelf}, up='Y')['overhangs'][0]['needs_support'])
        wide = solid([[0, 0, 0], [40, 10, 10]], cut=[[[5, -1, -1], [35, 6, 11]]])
        self.assertTrue(printability({'Wide': wide}, up='Y')['overhangs'][0]['needs_support'])

    def test_up_with_a_sign_a_direction_and_per_body(self):
        from solidworks_mcp.mesh_checks import printability
        arch = solid([[0, 0, 0], [30, 10, 10]], cut=[[[12, -1, -1], [18, 6, 11]]])
        upside = printability({'Arch': arch}, up='-Y')
        self.assertFalse(upside['overhangs'][0]['needs_support'])
        self.assertEqual(upside['up'], '-Y')
        self.assertAlmostEqual(upside['support']['center_of_mass_mm'][0], 15., places=1)
        tilted = printability({'Arch': arch}, up=[0, 2, 0])
        self.assertEqual(tilted['up'], [0., 2., 0.])
        both = printability({'Arch': arch, 'Bar': box((40, 0, 0), (50, 40, 10))}, up={'Bar': 'X'})
        self.assertEqual(set(both['support_by_body']), {'Arch', 'Bar'})
        self.assertEqual(both['support_by_body']['Bar']['up'], 'X')

    def test_options_check_up_and_bridges(self):
        from solidworks_mcp.automation.model_inspection import printability_options
        from solidworks_mcp.shape_program import ProgramError
        self.assertEqual(printability_options({'up': '-X'})['up'], '-X')
        self.assertEqual(printability_options(True)['bridge_max_mm'], 10.)
        for wrong in ({'up': 'W'}, {'up': [0, 0, 0]}, {'bridge_max_mm': -1}):
            with self.assertRaises(ProgramError):
                printability_options(wrong)

    def test_the_tool_schema_takes_every_form_of_up(self):
        # MCP check of 6.46.0rc58: the served schema still allowed only X, Y, Z and no bridge_max_mm, and the
        # server validates every call against it, so H-13 was out of reach through MCP.
        import jsonschema
        from solidworks_mcp import server
        from solidworks_mcp.automation.model_inspection import printability_options
        from solidworks_mcp.shape_program import ProgramError
        schema = server._full_tool('inspect_model').inputSchema
        call = {'document_path': 'C:/a.SLDPRT', 'expected_revision': 'current'}
        for options in ({'up': '-Z', 'bridge_max_mm': 5}, {'up_direction': [0, 1, 1]},
                        {'up': 'X', 'up_by_body': {'Bar': '-Y', 'Arch': [0, 0, 1]}}):
            jsonschema.validate({**call, 'printability': options}, schema)
        with self.assertRaises(jsonschema.ValidationError):
            jsonschema.validate({**call, 'printability': {'up': [0, 1, 0]}}, schema)
        self.assertEqual(printability_options({'up_direction': [0, 2, 0]})['up'], [0., 2., 0.])
        mixed = printability_options({'up': '-X', 'up_by_body': {'Bar': 'Z'}})
        self.assertEqual((mixed['up'], mixed['up_others']), ({'Bar': 'Z'}, '-X'))
        for wrong in ({'up': 'X', 'up_direction': [0, 1, 0]}, {'up_by_body': {}}, {'up_by_body': {'Bar': 'W'}},
                      {'up_direction': [0, 0, 0]}):
            with self.assertRaises(ProgramError):
                printability_options(wrong)

    def test_bodies_left_out_of_up_by_body_print_with_up_and_the_answer_keeps_them(self):
        from solidworks_mcp.mesh_checks import printability
        from solidworks_mcp.shape_responses import compact_printability
        arch = solid([[0, 0, 0], [30, 10, 10]], cut=[[[12, -1, -1], [18, 6, 11]]])
        both = printability({'Arch': arch, 'Bar': box((40, 0, 0), (50, 40, 10))}, up={'Bar': 'X'}, up_others='-Y')
        self.assertEqual(both['support_by_body']['Arch']['up'], '-Y')
        self.assertEqual(both['up_others'], '-Y')
        compact = compact_printability(both)
        self.assertEqual(set(compact['support_by_body']), {'Arch', 'Bar'})
        self.assertNotIn('support', compact)                  # MCP check of rc59: it came as {}
        self.assertEqual((compact['up'], compact['up_others']), ({'Bar': 'X'}, '-Y'))


class MeshListingTests(unittest.TestCase):
    """MCP check of 6.46.0rc58: a graphics component its mesh measured is listed apart, not as unmeasured."""

    def test_a_check_names_the_mesh_it_measured_by_and_keeps_unmeasured_for_the_rest(self):
        from solidworks_mcp.automation.assembly_program import unmeasured_failure
        from solidworks_mcp.automation.build_assembly import split_unmeasured
        entries = [{'component': 'motor', 'reason': 'graphics_only', 'mesh': 'C:/p/motor.mesh.stl'},
                   {'component': 'cover', 'reason': 'suppressed'}]
        self.assertEqual(split_unmeasured(entries),
                         ([{'component': 'cover', 'reason': 'suppressed'}],
                          [{'component': 'motor', 'mesh': 'C:/p/motor.mesh.stl'}]))
        check = unmeasured_failure({'kind': 'no_interference', 'passed': True}, entries)
        self.assertIs(check['passed'], True)
        self.assertEqual(check['unmeasured'], [{'component': 'cover', 'reason': 'suppressed'}])
        self.assertEqual(check['measured_by_mesh'], [{'component': 'motor', 'mesh': 'C:/p/motor.mesh.stl'}])
        only_mesh = unmeasured_failure({'kind': 'no_interference', 'passed': True}, entries[:1])
        self.assertNotIn('unmeasured', only_mesh)
        swept = unmeasured_failure({'kind': 'motion', 'passed': True, 'mesh_components': ['motor']}, entries[:1])
        self.assertNotIn('measured_by_mesh', swept)


class ContextSummaryTests(unittest.TestCase):
    def test_the_summary_keeps_a_changed_footprint_source(self):
        # MCP check of 6.46.0rc58: compact_context dropped the warning of R-10.
        from solidworks_mcp.shape_responses import compact_context
        changed = [{'component': 'MountFP', 'part': 'C:/p/mount.SLDPRT', 'built_with': 'a', 'now': 'b'}]
        data = {'revision': 'r', 'document_editable': True, 'footprint_sources_changed': changed,
                'warnings': [{'code': 'FOOTPRINT_SOURCE_CHANGED', 'parts': ['C:/p/mount.SLDPRT']}]}
        summary = compact_context(data)
        self.assertEqual(summary['warnings'][0]['code'], 'FOOTPRINT_SOURCE_CHANGED')
        self.assertEqual(summary['footprint_sources_changed'], changed)
        self.assertNotIn('warnings', compact_context({'revision': 'r'}))


class BranchWarningIdTests(unittest.TestCase):
    def test_branches_on_other_parameters_get_other_ids(self):
        from solidworks_mcp.shape_warnings import warning_id
        first = warning_id({'code': 'BRANCH_FIXED_AT_BUILD', 'line': 2, 'parameters': ['L']})
        moved = warning_id({'code': 'BRANCH_FIXED_AT_BUILD', 'line': 7, 'parameters': ['L']})
        other = warning_id({'code': 'BRANCH_FIXED_AT_BUILD', 'line': 9, 'parameters': ['W', 'H']})
        self.assertEqual(first, moved)
        self.assertEqual(first, 'BRANCH_FIXED_AT_BUILD::L')
        self.assertEqual(other, 'BRANCH_FIXED_AT_BUILD::H+W')


class EdgeContactTests(unittest.TestCase):
    """H-16: union inputs that touch only along an edge, and their STL."""

    def test_an_edge_contact_is_not_also_called_a_disconnection(self):
        # MCP check of 6.46.0rc58: the same union got both warnings with contradicting advice.
        from solidworks_mcp.automation.shape_service import draft_for_checks
        from solidworks_mcp.shape_checks import program_warnings
        from solidworks_mcp.shape_program import run_program
        touching = ("a = model.rounded_prism('A', 10, 10, 10, 0, center=(5, 5, 5), axis='Z')\n"
                    "b = model.rounded_prism('B', 10, 10, 10, 0, center=(15, 15, 5), axis='Z')\n")
        program = run_program(touching + "model.combine('AB', [a, b])\n", None)
        codes = [w['code'] for w in program_warnings(program, draft_for_checks(program))]
        self.assertIn('NON_MANIFOLD_EDGE_PREDICTED', codes)
        self.assertNotIn('UNION_DISCONNECTED_PREDICTED', codes)
        apart = run_program(touching + "c = model.rounded_prism('C', 4, 4, 4, 0, center=(60, 0, 0), axis='Z')\n"
                                       "model.combine('ABC', [a, b, c])\n", None)
        codes = [w['code'] for w in program_warnings(apart, draft_for_checks(apart))]
        self.assertIn('UNION_DISCONNECTED_PREDICTED', codes)

    def test_the_draft_names_an_edge_contact(self):
        from solidworks_mcp.automation.shape_service import draft_for_checks
        from solidworks_mcp.shape_checks import program_warnings
        from solidworks_mcp.shape_program import run_program
        code = ("a = model.prism('A', [(0, 0), (10, 0), (10, 10), (0, 10)], 10, center=(0, 0, 5), axis='Z')\n"
                "b = model.prism('B', [(10, 10), (20, 10), (20, 20), (10, 20)], 10, center=(0, 0, 5), axis='Z')\n"
                "model.combine('U', [a, b], operation='union')\n"
                "c = model.prism('C', [(30, 0), (40, 0), (40, 10), (30, 10)], 10, center=(0, 0, 5), axis='Z')\n"
                "d = model.prism('D', [(40, 0), (50, 0), (50, 10), (40, 10)], 10, center=(0, 0, 5), axis='Z')\n"
                "model.combine('V', [c, d], operation='union')\n")
        program = run_program(code, None)
        found = [w for w in program_warnings(program, draft_for_checks(program))
                 if w['code'] == 'NON_MANIFOLD_EDGE_PREDICTED']
        self.assertEqual([w['component'] for w in found], ['U'])
        self.assertEqual(found[0]['at_mm'], [10., 10., 5.])

    def test_a_split_edge_passes_with_the_bounded_cleanup(self):
        from solidworks_mcp.mesh_acceptance import inspect_mesh
        from solidworks_mcp.mesh_cleanup import bounded_cleanup
        triangles = np.vstack([box((0, 0, 0), (10, 10, 10)), box((10, 10, 0), (20, 20, 10))])
        native = {'min': np.array([0., 0., 0.]), 'max': np.array([20., 20., 10.])}
        raw = inspect_mesh(triangles, 2000., native, .02)
        self.assertFalse(raw['passed'])
        self.assertEqual(raw['split_edges'], 1)
        cleaned, audit = bounded_cleanup(triangles, 2000., native, .02)
        self.assertEqual(audit['policy'], 'split_nonmanifold_edges')
        self.assertTrue(inspect_mesh(cleaned, 2000., native, .02, allow_split_edges=True)['passed'])


class AssemblyPairsTests(unittest.TestCase):
    """H-18: body_pairs of an assembly address parts inside subassemblies and measure zones."""

    def test_nested_names_and_zones(self):
        from solidworks_mcp.automation import assembly_inspection
        meshes = {'a': {'triangles': box((0, 0, 0), (10, 10, 10)), 'normals': None},
                  'b': {'triangles': box((10.5, 0, 0), (20, 10, 10)), 'normals': None}}
        top, nested = object(), object()
        with patch('solidworks_mcp.automation.assembly_reading.components', return_value=[top]), \
                patch.object(assembly_inspection, 'com_get', return_value='a-1'), \
                patch('solidworks_mcp.automation.build_assembly.find_component',
                      side_effect=lambda doc, name: nested if name == 'sub-1/b-1' else None), \
                patch('solidworks_mcp.automation.build_assembly._placed_copies',
                      side_effect=lambda item: [('Body', 'a' if item is top else 'b')]), \
                patch('solidworks_mcp.automation.build_assembly._pair_evidence', return_value=(0., .5, None, [])), \
                patch.object(assembly_inspection, '_joined', side_effect=lambda copies: meshes[copies[0][1]]):
            found = assembly_inspection._pairs(None, None, [
                {'id': 'p', 'a': {'component': 'a-1'}, 'b': {'component': 'sub-1/b-1'},
                 'zone': [[8, 0, 0], [12, 10, 10]], 'min_clearance_mm': .2}])
            with self.assertRaises(Exception) as caught:
                assembly_inspection._pairs(None, None, [{'id': 'q', 'a': {'component': 'a-1'},
                                                          'b': {'component': 'sub-1/none-1'}}])
        self.assertEqual(getattr(caught.exception, 'code', None), 'UNKNOWN_COMPONENT')
        self.assertEqual(found[0]['relation'], 'SEPARATED')
        self.assertAlmostEqual(found[0]['zone_check']['min_distance_mm'], .5, places=2)
        self.assertTrue(found[0]['zone_check']['passed'])


class ExtrudeEndTests(unittest.TestCase):
    """R-02 p. 2-3: the end of an extrude from several interior rays; the draft names an end check in doubt."""

    BASE = ("blk = model.prism('Blk', [(0, 0), (20, 0), (20, 20), (0, 20)], 20, center=(0, 0, 10), axis='Z')\n"
            "top = model.prism('Top', [(-5, -5), (25, -5), (25, 25), (-5, 25)], 4, center=(0, 0, 22), axis='Z')\n"
            "u = model.combine('U', [blk, top], operation='union')\n"
            "under = model.plane('Under', origin=(0, 0, 20), normal=(0, 0, -1), x_dir=(1, 0, 0))\n")

    def outline(self, low, high):
        corners = [(low, low), (high, low), (high, high), (low, high)]
        segments = ', '.join(f"('line', ({a[0]}, {a[1]}, 20), ({b[0]}, {b[1]}, 20))"
                             for a, b in zip(corners, corners[1:] + corners[:1]))
        return (f"ol = model.outline('Bev', under, [{segments}], coords='model')\n"
                "model.extrude('Bevel', ol, operation='join', direction=(0, 0, -1), depth=4, scope=[u])\n")

    def warnings(self, code, estimated=()):
        from solidworks_mcp.automation.shape_service import draft_for_checks
        from solidworks_mcp.shape_checks import program_warnings
        from solidworks_mcp.shape_program import run_program
        program = run_program(code, None)
        drafted = draft_for_checks(program)
        for name in estimated:
            drafted[name]['estimated'] = True
        return [w for w in program_warnings(program, drafted) if w['code'] == 'EXTRUDE_END_CHECK_AMBIGUOUS']

    def test_the_draft_names_a_join_whose_rays_all_run_into_merged_material(self):
        inside = self.warnings(self.BASE + self.outline(2, 18), estimated=['U', 'Bevel'])
        self.assertEqual([w['component'] for w in inside], ['Bevel'])
        self.assertAlmostEqual(inside[0]['ray_end_mm'], 20., places=2)
        self.assertEqual(self.warnings(self.BASE + self.outline(-5, 25), estimated=['U', 'Bevel']), [])

    def test_an_exact_draft_settles_the_end_by_its_volume(self):
        # The warning came with every right cut across an opening.
        self.assertEqual(self.warnings(self.BASE + self.outline(2, 18)), [])

    def test_interior_points_spread_and_the_median_decides(self):
        from solidworks_mcp.automation import shape_freeform
        from solidworks_mcp.shape_freeform import interior_points
        square = [{'polygon': [(0., 0.), (30., 0.), (30., 30.), (0., 30.)], 'depth': 0, 'area': 900.}]
        points = interior_points(square)
        self.assertEqual(len(points), 5)
        self.assertEqual(points[0], (15., 15.))
        plan = {'operation': 'join', 'direction': (0., 0., -1.), 'interior': (15., 15., 20.),
                'interiors': [(15., 15., 20.), (1, 1, 20), (29, 1, 20), (1, 29, 20), (29, 29, 20)]}
        exits = iter([20., 4., 4., 4., 4.])
        with patch.object(shape_freeform, 'ray_hits', side_effect=lambda doc, bodies, start, direction: [
                [{'exit': True, 'distance': next(exits) + 1e-3}]]):
            self.assertAlmostEqual(shape_freeform._measure_end(SimpleNamespace(doc=None), plan, ['body']), 4., 5)
        plan = {**plan, 'operation': 'cut'}
        floors = iter([17., .5, .5, None, .5])
        with patch.object(shape_freeform, 'ray_hits', side_effect=lambda doc, bodies, start, direction: [
                [] if (value := next(floors)) is None else [{'distance': value}]]):
            self.assertAlmostEqual(shape_freeform._measure_end(SimpleNamespace(doc=None), plan, ['body'], .5), .5)


class DraftCacheTests(unittest.TestCase):
    """R-04 p. 3: the draft of a program already drafted is reused."""

    def test_the_same_program_is_drafted_once(self):
        from solidworks_mcp.shape_draft import draft_components
        from solidworks_mcp.shape_program import run_program
        code = "w = model.parameter('W', 10)\nmodel.prism('A', [(0, 0), (w, 0), (w, 10), (0, 10)], 5, axis='Z')\n"
        first = draft_components(run_program(code, None))
        again = draft_components(run_program(code, None))
        other = draft_components(run_program(code, {'W': 20}))
        self.assertTrue(again.meta.get('cached'))
        self.assertIs(first['A']['solid'], again['A']['solid'])
        self.assertFalse(other.meta.get('cached'))
        again['A']['note'] = 'changed'
        self.assertNotIn('note', draft_components(run_program(code, None))['A'])


class AssemblyMeshDraftTests(unittest.TestCase):
    """H-17: a part without a program is drafted by its mesh."""

    def test_a_part_with_a_mesh_or_a_kept_tessellation_has_a_draft(self):
        import json
        import os
        import tempfile
        from pathlib import Path
        from solidworks_mcp.automation import assembly_program
        from solidworks_mcp.mesh_cleanup import write_binary_stl
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {'LOCALAPPDATA': folder}):
            part = Path(folder) / 'module.SLDPRT'
            part.write_bytes(b'part')
            self.assertIsNone(assembly_program.component_draft(str(part)))
            stl, facts = assembly_program.part_mesh_cache(str(part))
            stl.parent.mkdir(parents=True)
            write_binary_stl(stl, box((0, 0, 0), (10, 20, 30)))
            stat = part.stat()
            facts.write_text(json.dumps({'size': stat.st_size, 'mtime_ns': stat.st_mtime_ns}), encoding='utf-8')
            found = assembly_program.component_draft(str(part))
            self.assertEqual(found['box'], [0., 0., 0., 10., 20., 30.])
            self.assertAlmostEqual(found['solid'].volume(), 6000., places=2)
            part.write_bytes(b'part changed')
            self.assertIsNone(assembly_program.cached_part_mesh(str(part)))
            write_binary_stl(part.with_suffix('.mesh.stl'), box((0, 0, 0), (5, 5, 5)))
            self.assertEqual(assembly_program.component_draft(str(part))['box'], [0., 0., 0., 5., 5., 5.])
            # The analyze answer says the component is drawn by its mesh (MCP check of 6.46.0rc58).
            code = "asm = assembly('A')\nm = asm.part('module', 'module.SLDPRT', fixed=True)\n"
            program = assembly_program.run_assembly_program(code, folder=folder)
            assembly_program.resolve(program, folder)
            listed = assembly_program.draft(program)['components'][0]
            self.assertEqual((listed['draft'], Path(listed['mesh']).name), ('mesh', 'module.mesh.stl'))


class JointStartTests(unittest.TestCase):
    """H-11: the positions of a motion check count from the start pose of the program."""

    def test_the_offset_on_a_joint_is_signed(self):
        from solidworks_mcp.automation.assembly_program import joint_offset
        from solidworks_mcp.automation.motion_rules import compose, motion_array
        start = [1, 0, 0, 0, 1, 0, 0, 0, 1, .01, 0, 0, 1, 0, 0, 0]
        turned = compose(motion_array('turn', (0, 0, 0), (0, 0, 1), 83.), start)
        self.assertAlmostEqual(joint_offset(start, turned, 'turn', (0, 0, 1)), 83., places=6)
        self.assertAlmostEqual(joint_offset(start, turned, 'turn', (0, 0, -1)), -83., places=6)
        slid = compose(motion_array('slide', (0, 0, 0), (1, 0, 0), 12.5), start)
        self.assertAlmostEqual(joint_offset(start, slid, 'slide', (1, 0, 0)), 12.5, places=6)

    def test_the_sweep_starts_where_the_component_stands(self):
        from solidworks_mcp.automation import assembly_motion
        moves = []

        class Utility:
            def CreateTransform(self, array):
                moves.append(list(getattr(array, 'value', array)))
                return 'transform'
        app = SimpleNamespace(GetMathUtility=Utility())
        automation = SimpleNamespace(app=app, _runtime=None)
        copy = SimpleNamespace(ApplyTransform=lambda transform: None)
        with patch.object(assembly_motion, '_placed_copies', return_value=[('Body', copy)]), \
                patch.object(assembly_motion, 'unmeasured_components', return_value=[]), \
                patch.object(assembly_motion, 'typed', side_effect=lambda obj, name: obj), \
                patch.object(assembly_motion, 'com_get', side_effect=lambda obj, name, *a, **k: getattr(obj, name)), \
                patch.object(assembly_motion, '_name', return_value='arm-1'), \
                patch.object(assembly_motion, 'measure_copies', return_value=(0., 5., {'a': 'arm-1', 'b': 'x'})):
            found = assembly_motion.native_sweep(automation, None, [object()], (0, 0, 0), (0, 0, 1), 'turn',
                                                 [0., 10.], static=[], start_position=83.)
        from solidworks_mcp.automation.motion_rules import motion_array
        self.assertEqual([round(v, 9) for v in moves[0]], [round(v, 9) for v in motion_array('turn', (0, 0, 0),
                                                                                             (0, 0, 1), -83.)])
        self.assertTrue(found['passed'])


class OpenAndSessionTests(unittest.TestCase):
    """H-19: a failed open names the missing references; H-25: changes by another client are reported."""

    def test_missing_references_are_listed(self):
        import os
        import tempfile
        from solidworks_mcp.automation.documents import load_error_name, missing_references
        with tempfile.TemporaryDirectory() as folder:
            there = os.path.join(folder, 'a.SLDPRT')
            open(there, 'wb').close()
            gone = os.path.join(folder, 'b.SLDPRT')
            app = SimpleNamespace(GetDocumentDependencies2=lambda path, traverse, search, readonly: (
                'a', there, 'b', gone, 'b', gone))
            self.assertEqual(missing_references(app, 'kit.SLDASM'), [{'name': 'b', 'path': gone}])
        self.assertEqual(load_error_name(2), 'file not found')
        self.assertEqual(load_error_name(65538), 'file not found, a document of the same name is already open')

    def test_an_assembly_solidworks_opens_without_a_part_is_opened_with_its_load_errors(self):
        # MCP check of 6.46.0rc58: OpenDoc6 answered error 2 for a missing part file, open_document answered a
        # failure, and the assembly stood open (changed) in SolidWorks all the same.
        import os
        import tempfile
        from unittest.mock import PropertyMock
        from solidworks_mcp.automation import SolidWorksAutomation
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, 'kit.SLDASM')
            open(path, 'wb').close()
            gone = os.path.join(folder, 'motor.SLDPRT')
            doc = SimpleNamespace(GetPathName=path, GetTitle='kit.SLDASM')

            def open_doc(filepath, kind, options, configuration, errors, warnings):
                errors.value = 2
                return None
            app = SimpleNamespace(OpenDoc6=open_doc, GetDocuments=[doc], ActiveDoc=doc,
                                  GetDocumentDependencies2=lambda p, t, s, r: ('motor', gone))
            automation = SolidWorksAutomation.__new__(SolidWorksAutomation)
            automation._sw_app = app
            with patch.object(SolidWorksAutomation, 'is_connected', new_callable=PropertyMock, return_value=True):
                answer = automation.open_document(path)
        self.assertTrue(answer['success'], answer)
        self.assertIn('motor.SLDPRT', answer['message'])
        self.assertEqual(answer['data']['load_errors']['error_code'], 2)
        self.assertEqual(answer['data']['load_errors']['missing_references'], [{'name': 'motor', 'path': gone}])
        app.GetDocuments = []
        app.GetOpenDocumentByName = lambda name: None
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, 'kit.SLDASM')
            open(path, 'wb').close()
            with patch.object(SolidWorksAutomation, 'is_connected', new_callable=PropertyMock, return_value=True), \
                    patch('solidworks_mcp.automation.documents.typed', side_effect=lambda obj, name: obj):
                failed = automation.open_document(path)
        self.assertFalse(failed['success'])
        self.assertIn('referenced file(s) not found: motor.SLDPRT', failed['message'])

    def test_an_unsaved_document_is_closed_by_a_title_no_other_document_has(self):
        # MCP check of 6.46.0rc58: CloseDoc('r05.SLDASM') of an unsaved import closed the saved r05.SLDASM.
        from solidworks_mcp.automation import com_utils

        class Doc:
            def __init__(self, title, path=''):
                self.GetTitle, self.GetPathName = title, path

            def SetTitle2(self, title):
                self.GetTitle = title + '.SLDASM'
                return True
        unsaved = Doc('r05.SLDASM')
        with patch.object(com_utils, 'typed', side_effect=lambda obj, name: obj):
            name = com_utils.close_name(unsaved)
            self.assertTrue(name.startswith('mcp-close-'), name)
            self.assertEqual(name, unsaved.GetTitle)
            self.assertEqual(com_utils.close_name(Doc('r05.SLDASM', 'C:/a/r05.SLDASM')), 'C:/a/r05.SLDASM')

    def test_foreign_activity(self):
        from solidworks_mcp.server import foreign_activity
        before = {'pids': [10], 'documents': ['C:/a.SLDPRT', 'C:/b.SLDPRT'], 'stamps': {'C:/a.SLDPRT': 1}}
        self.assertIsNone(foreign_activity(before, dict(before)))
        now = {'pids': [10], 'documents': ['C:/a.SLDPRT', 'C:/c.SLDASM'], 'stamps': {'C:/a.SLDPRT': 2}}
        found = foreign_activity(before, now)
        self.assertEqual(found['documents_opened'], ['C:/c.SLDASM'])
        self.assertEqual(found['documents_closed'], ['C:/b.SLDPRT'])
        self.assertEqual(found['files_saved'], ['C:/a.SLDPRT'])
        restarted = foreign_activity(before, {**now, 'pids': [11]})
        self.assertTrue(restarted['solidworks_restarted'])
        self.assertNotIn('documents_closed', restarted)
        self.assertIsNone(foreign_activity(None, now))



class PipeTests(unittest.TestCase):
    """R-08: a pipe of straight runs and tangent bends of one radius."""

    POINTS = [(0, 0, 0), (0, 40, 0), (30, 40, 0), (30, 40, 25)]

    def test_the_path_is_runs_and_tangent_arcs(self):
        import math
        from solidworks_mcp.shape_pipe import along, arc_point, length, pipe_segments
        segments = pipe_segments(self.POINTS, 5.5)
        self.assertEqual([s[0] for s in segments], ['line', 'arc', 'line', 'arc', 'line'])
        first_arc = segments[1]
        self.assertEqual([round(v, 9) for v in arc_point(first_arc, 0)], [0., 34.5, 0.])
        self.assertEqual([round(v, 9) + 0. for v in arc_point(first_arc, first_arc[5])], [5.5, 40., 0.])
        self.assertAlmostEqual(length(segments), 34.5 + 19 + 19.5 + 2 * 5.5 * math.pi / 2, places=9)
        point, direction = along(segments, 1.)
        self.assertEqual([round(v, 9) for v in point], [30., 40., 25.])
        self.assertEqual([round(v, 9) for v in direction], [0., 0., 1.])

    def test_the_program_checks_the_bends(self):
        from solidworks_mcp.shape_program import ProgramError, run_program
        program = run_program("model.pipe('P', %r, 3.44, 5.5)\n" % (self.POINTS,), None)
        node = next(n for n in program['nodes'] if n['id'] == 'P')
        self.assertEqual((node['kind'], float(node['geometry']['bend_radius'])), ('tube', 5.5))
        for code, call in (('BEND_RADIUS_TOO_SMALL', "model.pipe('P', [(0,0,0),(0,10,0),(9,10,0)], 3.44, 3)"),
                           ('PIPE_BEND_TOO_LONG', "model.pipe('P', [(0,0,0),(0,4,0),(30,4,0)], 3.44, 5.5)")):
            with self.assertRaises(ProgramError) as caught:
                run_program(call + "\n", None)
            self.assertEqual(caught.exception.code, code)

    def test_draft_and_native_path(self):
        import math
        from solidworks_mcp.shape_draft import draft_components
        from solidworks_mcp.shape_equations import plan_recipes
        from solidworks_mcp.shape_pipe import length, pipe_segments
        from solidworks_mcp.shape_program import run_program
        program = run_program("model.pipe('P', %r, 3.44, 5.5)\n" % (self.POINTS,), None)
        solid = draft_components(program)['P']['solid']
        exact = math.pi * 3.44 ** 2 * length(pipe_segments(self.POINTS, 5.5))
        self.assertLess(abs(solid.volume() - exact) / exact, .01)
        # Since 6.46.0rc68 one 3D sketch of real lines and arcs; a part saved before keeps its equation curves.
        spec = plan_recipes(program, {})[0]
        self.assertIn('pipe_lines_v2', spec['variant'])
        self.assertEqual([s.get('role') for s in spec['sketches']], ['path', None])
        self.assertEqual([piece['kind'] for piece in spec['sketches'][0]['segments_model']],
                         ['line', 'arc', 'line', 'arc', 'line'])
        kept = run_program("model.pipe('P', %r, 3.44, 5.5)\n" % (self.POINTS,), None,
                           recipe_versions={'P': 'pipe_path_chord_v2'})
        spec = plan_recipes(kept, {})[0]
        self.assertIn('pipe_v1', spec['variant'])
        self.assertEqual([s.get('role') for s in spec['sketches']], ['path'] * 5 + [None])


class HelixThreadTests(unittest.TestCase):
    """H-20: a coil along an exact helix, and a thread made of one."""

    def test_coil_and_thread(self):
        import math
        from solidworks_mcp.shape_draft import draft_components
        from solidworks_mcp.shape_equations import plan_recipes
        from solidworks_mcp.shape_pipe import helix_point
        from solidworks_mcp.shape_program import ProgramError, run_program
        code = ("rod = model.revolve('Rod', [(0, 0), (0, 4), (20, 4), (20, 0)], axis='Y')\n"
                "model.thread('Th', rod, radius=4, pitch=1.5, length=15, depth=0.5, center=(0, 2, 0))\n"
                "model.helix('Spring', 6, 3, 4, 0.8, center=(30, 0, 0))\n")
        program = run_program(code, None)
        drafted = draft_components(program)
        exact = math.pi * .8 ** 2 * 4 * math.hypot(2 * math.pi * 6, 3)
        self.assertLess(abs(drafted['Spring']['solid'].volume() - exact) / exact, .01)
        self.assertEqual(len(drafted['Th']['solid'].decompose()), 1)
        geometry = next(n for n in program['nodes'] if n['id'] == 'Spring')['geometry']['helix']
        self.assertEqual([round(v, 9) + 0. for v in helix_point(geometry, 1.)], [30., 12., 6.])
        variants = {spec['id']: spec.get('variant') for spec in plan_recipes(program, {})}
        self.assertIn('helix_v1', variants['Spring'])
        with self.assertRaises(ProgramError) as caught:
            run_program("model.helix('S', 6, 1.5, 4, 0.8)\n", None)
        self.assertEqual(caught.exception.code, 'COIL_TURNS_TOUCH')


class PatternTests(unittest.TestCase):
    """R-09 relief, R-11 pattern inlay, R-10 footprint."""

    def test_a_brick_wall_is_a_few_cuts(self):
        from solidworks_mcp.automation.shape_service import draft_for_checks
        from solidworks_mcp.shape_checks import program_warnings
        from solidworks_mcp.shape_program import run_program
        code = ("wall = model.prism('Wall', [(0, 0), (80, 0), (80, 60), (0, 60)], 10, center=(0, 0, 5), axis='Z')\n"
                "face = model.plane('Face', origin=(0, 0, 10), normal=(0, 0, 1), x_dir=(1, 0, 0))\n"
                "model.relief('Bricks', wall, face, pattern={'kind': 'brick', 'course': 2.4, 'brick': 6.0, "
                "'bed_joint': 0.5, 'head_joint': 0.8}, region=(0, 0, 80, 60), "
                "exclude=[[(30, 0), (50, 0), (50, 30), (30, 30)]], depth=0.5)\n")
        program = run_program(code, None)
        cuts = [n for n in program['nodes'] if n['kind'] == 'extrude']
        self.assertLessEqual(len(cuts), 10)
        self.assertEqual(cuts[-1]['id'], 'Bricks')
        drafted = draft_for_checks(program)
        removed = 80 * 60 * 10 - drafted['Bricks']['solid'].volume()
        self.assertTrue(300 < removed < 1000, removed)
        thin = run_program(code.replace("'course': 2.4", "'course': 0.7"), None)
        self.assertIn('RELIEF_SLIVER', [w['code'] for w in program_warnings(thin, None)])

    def test_stripes_fill_their_pocket(self):
        from solidworks_mcp.automation.shape_service import draft_for_checks
        from solidworks_mcp.shape_program import run_program
        code = ("tray = model.prism('Tray', [(0, 0), (60, 0), (60, 30), (0, 30)], 6, center=(0, 0, 3), axis='Z')\n"
                "face = model.plane('TopFace', origin=(0, 0, 6), normal=(0, 0, 1), x_dir=(1, 0, 0))\n"
                "model.pattern_inlay('Hazard', tray, face, [(5, 5), (55, 5), (55, 25), (5, 25)], 1.0, "
                "pattern={'kind': 'stripes', 'pitch': 6.4, 'width': 3.2, 'angle': 45}, "
                "colors=['#F0BC12', '#1E1E20'])\n")
        program = run_program(code, None)
        drafted = draft_for_checks(program)
        pieces = [n['id'] for n in program['nodes'] if n['kind'] == 'extrude' and n['id'] != 'Hazard']
        self.assertTrue(any(name.startswith('Hazard_A') for name in pieces))
        self.assertTrue(any(name.startswith('Hazard_B') for name in pieces))
        filled = sum(drafted[name]['solid'].volume() for name in pieces)
        self.assertAlmostEqual(filled, 50 * 20 * 1., places=1)
        self.assertEqual(len(program['appearances']), len(pieces))

    def test_a_footprint_follows_its_source(self):
        import json
        import tempfile
        from pathlib import Path as P
        from solidworks_mcp.automation.shape_service import draft_for_checks, stale_footprints
        from solidworks_mcp.shape_program import run_program
        source = ("w = model.parameter('W', 30)\n"
                  "model.prism('Platform', [(0, 0), (w, 0), (w, 20), (0, 20)], 8, center=(0, 0, 4), axis='Y')\n")
        with tempfile.TemporaryDirectory() as folder:
            part = P(folder) / 'tower.SLDPRT'
            part.write_bytes(b'x')

            def publish(values):
                built = run_program(source, values)
                part.with_suffix('.shape.json').write_text(json.dumps({'source': source, 'program': {
                    'parameters': built['parameters'], 'program_hash': built['program_hash']}}), encoding='utf-8')
            publish(None)
            code = ("base = model.prism('Base', [(-10, -10), (60, -10), (60, 40), (-10, 40)], 5, center=(0, 2.5, 0), "
                    "axis='Y')\ntop = model.plane('BaseTop', origin=(0, 5, 0), normal=(0, 1, 0), x_dir=(1, 0, 0))\n"
                    f"fp = model.footprint('Seat', r'{part}', top, offset=0.25)\n"
                    "model.extrude('Pocketed', fp, operation='cut', direction=(0, -1, 0), depth=0.8, scope=[base])\n")
            program = run_program(code, None)
            removed = 70 * 50 * 5 - draft_for_checks(program)['Pocketed']['solid'].volume()
            self.assertAlmostEqual(removed, 30.5 * 20.5 * .8, delta=1.)
            self.assertEqual(stale_footprints({'program': program}), [])
            publish({'W': 35})
            self.assertEqual([item['component'] for item in stale_footprints({'program': program})], ['Seat'])


class BranchTests(unittest.TestCase):
    """H-21: comparisons of parameters decide branches when the program runs."""

    def test_a_branch_follows_the_parameter_and_is_named(self):
        from solidworks_mcp.shape_checks import program_warnings
        from solidworks_mcp.shape_program import ProgramError, run_program
        code = ("L = model.parameter('L', 55)\n"
                "arm = model.prism('Arm', [(0, 0), (L, 0), (L, 10), (0, 10)], 4, axis='Z')\n"
                "if L >= 60:\n"
                "    win = model.prism('Win', [(20, 3), (L - 10, 3), (L - 10, 7), (20, 7)], 6, axis='Z')\n"
                "    model.combine('ArmW', [arm, win], operation='difference')\n"
                "n = int(L / 10)\n")
        short, long = run_program(code, None), run_program(code, {'L': 100})
        self.assertEqual([n['id'] for n in short['nodes']], ['Arm'])
        self.assertEqual([n['id'] for n in long['nodes']], ['Arm', 'Win', 'ArmW'])
        self.assertEqual([b['line'] for b in short['branches']], [3, 6])
        self.assertEqual([w['code'] for w in program_warnings(short, None)].count('BRANCH_FIXED_AT_BUILD'), 2)
        self.assertEqual(short['program_hash'] != long['program_hash'], True)
        with self.assertRaises(ProgramError) as caught:
            run_program("L = model.parameter('L', 5)\nif L:\n    pass\n", None)
        self.assertEqual(caught.exception.code, 'SYMBOLIC_CONDITION')


class ReferenceSceneTests(unittest.TestCase):
    """R-12: a GLB scene as a reference: nodes, a node by name, fit_size_mm, planes, centerline, outline."""

    def test_scene_modes(self):
        import os
        import tempfile
        import trimesh
        from solidworks_mcp.reference_probe import probe_reference
        with tempfile.TemporaryDirectory() as folder:
            scene = trimesh.Scene()
            scene.add_geometry(trimesh.creation.box(extents=(20, 10, 10)), node_name='Body', geom_name='body')
            scene.add_geometry(trimesh.creation.cylinder(radius=3., height=40., sections=48), node_name='Pipe',
                               geom_name='pipe', transform=trimesh.transformations.translation_matrix([30, 0, 0]))
            path = os.path.join(folder, 'scene.glb')
            scene.export(path)
            nodes = probe_reference(path, 'nodes')
            self.assertEqual(sorted(item['node'] for item in nodes['nodes']), ['Body', 'Pipe'])
            self.assertNotIn('hint', nodes)             # 43 units across: millimetres, likely
            small = trimesh.Scene()
            small.add_geometry(trimesh.creation.box(extents=(0.6, 0.2, 0.4)), node_name='Tank', geom_name='tank')
            metres = os.path.join(folder, 'metres.glb')
            small.export(metres)
            self.assertIn('fit_size_mm', probe_reference(metres, 'nodes')['hint'])
            planes = probe_reference(path, 'planes', fit_size_mm=100., limit=3)
            self.assertAlmostEqual(planes['reference']['fitted_scale']['scale'], 100. / 43., places=6)   # x -10..33
            line = probe_reference(path, 'centerline', meshes=[{'path': path, 'node': 'Pipe', 'label': 'pipe'}],
                                   zone=[[25, -5, -15], [35, 5, 15]])
            self.assertAlmostEqual(line['centerline']['radius_mm'], 3., delta=.05)
            outline = probe_reference(path, 'outline', frame={'plane': 'Front'}, zone=[[-15, -10, -10], [15, 10, 10]])
            self.assertAlmostEqual(outline['polygons'][0]['area_mm2'], 200., delta=.5)


class HingeAngleTests(unittest.TestCase):
    """H-12: a signed hinge range becomes an angle limit mate with a plane of b on one side of 0 and 180."""

    def setUp(self):
        import json
        import math
        import tempfile
        from pathlib import Path as P
        from solidworks_mcp.shape_program import run_program
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = P(self.temp.name)
        turn = math.radians(50)
        codes = {'top': "model.prism('Top', [(0,0),(40,0),(40,4),(0,4)], 20, axis='Z')\n"
                        "model.port('Hinge', (40, 0, 0), (0, 0, 1))\n",
                 'flipper': "model.prism('Flip', [(0,0),(30,0),(30,3),(0,3)], 18, axis='Z')\n"
                            f"model.port('Stop', (0, 0, 0), ({-math.sin(turn):.9f}, {math.cos(turn):.9f}, 0))\n"}
        for name, code in codes.items():
            built = run_program(code, None)
            (self.folder / f'{name}.SLDPRT').write_bytes(b'x')
            (self.folder / f'{name}.shape.json').write_text(json.dumps({'source': code, 'program': {
                'parameters': built['parameters'], 'program_hash': built['program_hash']}}), encoding='utf-8')

    def hinge(self, value, low, high):
        from solidworks_mcp.automation.assembly_program import resolve, run_assembly_program
        code = ("asm = assembly('Hinge')\ntop = asm.part('top', 'top.SLDPRT', fixed=True)\n"
                "flip = asm.part('flipper', 'flipper.SLDPRT', at=(40, 0, 0))\n"
                f"asm.mate.hinge_angle(top.plane('Top'), flip.plane('Top'), {value}, {low}, {high}, "
                "about=top.port('Hinge'))\n")
        program = run_assembly_program(code, folder=str(self.folder))
        resolve(program, str(self.folder))
        return next(mate for mate in program['mates'] if mate.get('hinge'))

    def test_the_plane_keeps_the_range_on_one_side(self):
        mate = self.hinge(0, -20, 60)
        self.assertEqual((mate['b']['name'], mate['value'], mate['min'], mate['max']), ('Right', 90., 30., 110.))
        mate = self.hinge(0, -20, 95)
        self.assertEqual(mate['b'], {'component': 'flipper', 'entity': 'plane', 'name': 'Stop_Plane'})
        # The angle mate takes two planes (as a port, Stop gave its axis: INVALID_MATE in the MCP check of rc58).
        from solidworks_mcp.automation.mate_rules import roles
        self.assertEqual(roles('angle', mate['a']['entity'], mate['b']['entity']), ('plane', 'plane'))
        self.assertAlmostEqual(mate['min'], 30., places=5)
        self.assertAlmostEqual(mate['max'], 145., places=5)

    def test_no_plane_for_a_wide_range(self):
        from solidworks_mcp.shape_program import ProgramError
        (self.folder / 'flipper.shape.json').write_text((self.folder / 'flipper.shape.json').read_text(
            encoding='utf-8').replace("model.port('Stop'", "#"), encoding='utf-8')
        with self.assertRaises(ProgramError) as caught:
            self.hinge(0, -40, 120)
        self.assertIn(caught.exception.code, ('HINGE_RANGE', 'INVALID_MATE'))
        # MCP check of 6.46.0rc58: the answer names the planes tried and the port turn that works.
        self.assertEqual(caught.exception.details['port_turn_deg'], 50.)
        self.assertIn('Top', [item['plane'] for item in caught.exception.details['tried']])
        self.assertIn('measures 10..170', str(caught.exception))
        self.assertNotIn('normal to the hinge axis', str(caught.exception))

if __name__ == '__main__':
    unittest.main()
