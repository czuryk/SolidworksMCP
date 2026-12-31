"""Parts that are meshes: their mesh read from SolidWorks, bind_mesh, the hints and the views (27.12.2026), COM-free.

The live counterpart is tests/live_graphics_parts.py.
"""
import json
import os
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ['SOLIDWORKS_MCP_AUTO_RESTART_ABOVE_GB'] = 'off'

import jsonschema  # noqa: E402
import numpy as np  # noqa: E402

from solidworks_mcp import server  # noqa: E402
from solidworks_mcp.automation import (SolidWorksAutomation, assembly_program, build_assembly,  # noqa: E402
                                       graphics_mesh, mesh_import, mesh_pairs, shape_observation)
from solidworks_mcp.automation.assembly_program import draft, resolve, run_assembly_program  # noqa: E402
from solidworks_mcp.mesh_cleanup import write_binary_stl  # noqa: E402


def box_mesh(low=(0, 0, 0), high=(10, 20, 5)):
    import trimesh
    size = np.subtract(high, low)
    mesh = trimesh.creation.box(size)
    mesh.apply_translation(np.add(low, size / 2))
    return np.asarray(mesh.triangles, float)


class Folder(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        stack = ExitStack()
        self.addCleanup(stack.close)
        # The kept meshes go into a folder of the test, never into the real one.
        stack.enter_context(patch.dict(os.environ, {'LOCALAPPDATA': str(self.folder / 'local')}))
        self.part = self.folder / 'module.SLDPRT'
        self.part.write_bytes(b'graphics')


class Component:
    """A graphics component of an assembly."""

    def __init__(self, path, name='module-1', box=(0, 0, 0, .01, .02, .005), state=3, children=()):
        self.Name2, self.GetPathName, self.GetSuppression2 = name, str(path), state
        self.GetChildren, self.Visible = list(children), 1
        self.GetModelDoc2 = SimpleNamespace(GetPartBox=lambda exact: box)
        self._box = box

    def GetBox(self, *_):
        return self._box


class NativeMeshTests(Folder):
    """SolidWorks writes the mesh of a graphics part, read once and kept."""

    def test_a_graphics_component_without_a_file_is_measured_by_the_mesh_of_solidworks(self):
        item = Component(self.part)
        with patch.object(build_assembly, '_bodies', return_value=[]), \
                patch.object(build_assembly, '_graphics_only', return_value=True), \
                patch.object(graphics_mesh, 'exported_mesh', return_value=box_mesh()) as export:
            first = build_assembly.unmeasured_components(None, None, items=[item])
            second = build_assembly.unmeasured_components(None, None, items=[item])
            self.assertEqual(export.call_count, 1)
            self.assertEqual(first, second)
            self.assertEqual((first[0]['reason'], build_assembly.failing_unmeasured(first)), ('graphics_only', []))
            self.assertEqual(mesh_pairs.part_triangles(first[0]['mesh']).shape, (12, 3, 3))
            self.assertEqual(mesh_pairs.mesh_source(str(self.part)), Path(first[0]['mesh']))
            # Another file under the same name is read again.
            self.part.write_bytes(b'graphics of another import')
            build_assembly.unmeasured_components(None, None, items=[item])
            self.assertEqual(export.call_count, 2)

    def test_a_part_solidworks_gives_no_mesh_of_still_fails_the_check(self):
        with patch.object(build_assembly, '_bodies', return_value=[]), \
                patch.object(build_assembly, '_graphics_only', return_value=True), \
                patch.object(graphics_mesh, 'exported_mesh', return_value=None):
            found = build_assembly.unmeasured_components(None, None, items=[Component(self.part)])
        self.assertEqual(found, [{'component': 'module-1', 'reason': 'graphics_only'}])

    def test_the_next_analyze_draws_the_part(self):
        with patch.object(graphics_mesh, 'exported_mesh', return_value=box_mesh()):
            graphics_mesh.graphics_mesh(None, Component(self.part))
        program = run_assembly_program("asm = assembly('A')\nasm.part('Module', 'module.SLDPRT')", folder=str(self.folder))
        resolve(program, str(self.folder))
        answer = draft(program)
        self.assertEqual(answer.get('warnings') or [], [])
        self.assertEqual(answer['components'][0]['box_mm'] if 'box_mm' in answer['components'][0] else
                         answer['boxes']['Module'], [0, 0, 0, 10, 20, 5])

    def exported(self, triangles, part_box=(0, 0, 0, .01, .02, .005), written=True, three_mf=True):
        """exported_mesh of a part loaded by an active assembly; three_mf: SolidWorks writes the 3MF."""
        def save_3mf(path, *_):
            if three_mf:
                Path(path).write_bytes(b'3mf')
            return three_mf

        def save_as(path, *_):
            if written:
                write_binary_stl(Path(path).with_suffix('.STL'), triangles)
            return (written, 0, 0)
        model = SimpleNamespace(Extension=SimpleNamespace(SaveAs=save_3mf, SaveAs3=save_as),
                                GetPartBox=lambda exact: part_box, GetTitle='module.SLDPRT',
                                GetPathName=str(self.part), Visible=False)
        assembly = SimpleNamespace(GetTitle='a.SLDASM')
        self.app = SimpleNamespace(ActiveDoc=assembly, steps=[])

        def activate(name, *_):
            self.app.steps.append(name)
            self.app.ActiveDoc = model if name == str(self.part) else assembly
        self.app.ActivateDoc3 = activate
        self.app.CloseDoc = lambda path: self.app.steps.append('close')
        with patch('solidworks_mcp.automation.export_options.PreferenceScope') as scope, \
                patch('solidworks_mcp.automation.native_stl.parse_3mf', return_value=([('module', triangles)], {})), \
                patch.object(graphics_mesh, 'typed', side_effect=lambda item, name: item):
            found = graphics_mesh.exported_mesh(SimpleNamespace(app=self.app), model)
        self.assertEqual(scope.return_value.restore.call_count, 1)
        return found

    def test_the_mesh_is_read_without_touching_the_active_document(self):
        np.testing.assert_allclose(graphics_mesh.bounds(self.exported(box_mesh())), [0, 0, 0, 10, 20, 5], atol=1e-4)
        self.assertEqual(self.app.steps, [])

    def test_without_a_3mf_the_stl_is_written_from_the_active_part(self):
        # The STL translator writes the active document: the part is active meanwhile, the assembly again afterwards.
        found = self.exported(box_mesh(), three_mf=False)
        np.testing.assert_allclose(graphics_mesh.bounds(found), [0, 0, 0, 10, 20, 5], atol=1e-4)
        # By its path: another open part may have the same file name.
        self.assertEqual(self.app.steps, [str(self.part), 'close', 'a.SLDASM'])

    def test_an_export_moved_to_positive_space_goes_back(self):
        found = self.exported(box_mesh(), (-.005, 0, 0, .005, .02, .005), three_mf=False)
        np.testing.assert_allclose(graphics_mesh.bounds(found), [-5, 0, 0, 5, 20, 5], atol=1e-4)

    def test_an_export_of_another_size_or_none_at_all_is_no_mesh(self):
        self.assertIsNone(self.exported(box_mesh(), (0, 0, 0, .1, .2, .05)))
        self.assertIsNone(self.exported(box_mesh(), written=False, three_mf=False))


class BindMeshTests(Folder):
    def setUp(self):
        super().setUp()
        self.sw = SolidWorksAutomation()
        self.doc = SimpleNamespace(GetPartBox=lambda exact: (0, 0, 0, .01, .02, .005))
        self.stl = self.folder / 'ref_stl.stl'
        write_binary_stl(self.stl, box_mesh())
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(type(self.sw), 'is_connected', True, create=True))
        stack.enter_context(patch.object(self.sw, 'open_document_at', return_value=self.doc))
        stack.enter_context(patch.object(graphics_mesh, 'typed', side_effect=lambda item, name: item))

    def test_the_mesh_goes_beside_the_part(self):
        answer = self.sw.bind_mesh(str(self.part), str(self.stl))
        self.assertTrue(answer['success'], answer)
        self.assertEqual(mesh_pairs.mesh_source(str(self.part)), mesh_import.mesh_sidecar(self.part))
        self.assertEqual(json.loads(mesh_import.mesh_record(self.part).read_text())['source'], str(self.stl))
        self.assertTrue(answer['data']['watertight'])

    def test_a_mesh_of_another_place_or_unit_is_refused_with_the_reason(self):
        write_binary_stl(self.stl, box_mesh((3, 0, 0), (13, 20, 5)))
        shifted = self.sw.bind_mesh(str(self.part), str(self.stl))
        self.assertEqual(shifted['error_name'], 'MESH_EXTENTS_DIFFER')
        self.assertIn('[-3.0, 0.0, 0.0]', shifted['message'])
        write_binary_stl(self.stl, box_mesh() / 25.4)
        inches = self.sw.bind_mesh(str(self.part), str(self.stl))
        self.assertIn('scale 25.4', inches['message'])
        self.assertFalse(mesh_import.mesh_sidecar(self.part).exists())
        self.assertTrue(self.sw.bind_mesh(str(self.part), str(self.stl), units='inch')['success'])

    def test_without_a_file_the_mesh_comes_from_solidworks(self):
        with patch.object(graphics_mesh, 'exported_mesh', return_value=box_mesh()):
            answer = self.sw.bind_mesh(str(self.part))
        self.assertTrue(answer['success'], answer)
        self.assertIn('SolidWorks', answer['data']['source'])

    def test_the_schema(self):
        schema = server._full_tool('bind_mesh').inputSchema
        jsonschema.validate({'document_path': 'C:/p.SLDPRT', 'stl': 'C:/p.stl', 'units': 'inch'}, schema)
        self.assertEqual(self.sw.bind_mesh('p.SLDPRT')['error_name'], 'INVALID_PATH')


class HintTests(Folder):
    """One text in both hints, and the message names what was not measured."""

    def test_both_hints_name_the_mesh_argument(self):
        program = run_assembly_program("asm = assembly('A')\nasm.part('Module', 'module.SLDPRT')", folder=str(self.folder))
        resolve(program, str(self.folder))
        warning = next(item for item in draft(program)['warnings'] if item['code'] == 'COMPONENT_GEOMETRY_UNKNOWN')
        failed = assembly_program.unmeasured_failure({}, [{'component': 'module-1', 'reason': 'graphics_only'}])
        for text in (warning['message'], failed['hint']):
            self.assertIn(graphics_mesh.BIND_HINT, text)
            self.assertIn("mesh='ref_stl/part.stl'", text)
        self.assertNotIn('keep its tessellation', warning['message'])

    def test_the_message_names_what_was_not_measured(self):
        entries = [{'component': f'Part{i}', 'reason': 'graphics_only'} for i in range(7)]
        words = graphics_mesh.unmeasured_words(entries)
        self.assertIn('Part0 (graphics_only)', words)
        self.assertIn('and 2 more', words)
        self.assertEqual(graphics_mesh.unmeasured_words([]), '')
        data = {'interference': {'unmeasured_components': entries[:1]}, 'motion': {'unmeasured_components': entries[:2]}}
        self.assertEqual(graphics_mesh.inspection_message(data),
                         'Native model inspection; not measured by any check: Part0 (graphics_only), Part1 '
                         '(graphics_only)')
        self.assertEqual(graphics_mesh.inspection_message({'bodies': []}), 'Native model inspection')


class ViewTests(Folder):
    """A component that is a mesh is in the frame and in the list."""

    def facts(self, items, bodies=(), components=None):
        without = []
        with patch('solidworks_mcp.automation.assembly_reading.components', return_value=items), \
                patch.object(build_assembly, '_bodies', side_effect=lambda item, kind: item.Name2 in bodies), \
                patch.object(build_assembly, '_placed_copies',
                             side_effect=lambda item, kind=None: [('B', None)] if item.Name2 in bodies else []), \
                patch.object(build_assembly, '_box', return_value=[0, 0, 0, 20, 20, 20]), \
                patch.object(build_assembly, '_graphics_only', side_effect=lambda item: 'frame' in item.Name2), \
                patch.object(shape_observation, 'assembly_signature', return_value=()):
            facts, bbox, _ = shape_observation.assembly_view_facts(None, None, components, without)
        return facts, bbox, without

    def test_the_frame_is_shown_and_named(self):
        cube, frame = Component('C:/cube.SLDPRT', 'cube-1'), Component('C:/frame.SLDPRT', 'frame-1',
                                                                       (-.1, -.1, 0, .1, .1, .02))
        empty = Component('C:/empty.SLDPRT', 'empty-1', None)
        facts, bbox, without = self.facts([cube, frame, empty], bodies=('cube-1',))
        self.assertEqual([item['name'] for item in facts], ['cube-1', 'frame-1'])
        self.assertEqual(bbox, {'min': [-100, -100, 0], 'max': [100, 100, 20]})
        self.assertEqual(facts[1]['shown_by_box'], [{'component': 'frame-1', 'reason': 'graphics_only'}])
        self.assertNotIn('shown_by_box', facts[0])
        self.assertEqual(without, [{'component': 'empty-1', 'reason': 'no_bodies'}])

    def test_a_mesh_inside_a_subassembly_counts(self):
        frame = Component('C:/frame.SLDPRT', 'sub-1/frame-1', (-.1, -.1, 0, .1, .1, .02))
        sub = Component('C:/sub.SLDASM', 'sub-1', None, children=[Component('C:/cube.SLDPRT', 'sub-1/cube-1'), frame])
        facts, bbox, _ = self.facts([sub], bodies=('sub-1', 'sub-1/cube-1'))
        self.assertEqual(bbox['min'], [-100, -100, 0])
        self.assertEqual(facts[0]['shown_by_box'], [{'component': 'sub-1/frame-1', 'reason': 'graphics_only'}])

    def test_a_close_up_of_the_mesh_works(self):
        frame = Component('C:/frame.SLDPRT', 'frame-1', (-.1, -.1, 0, .1, .1, .02))
        facts, _, _ = self.facts([frame], components=['frame-1'])
        self.assertEqual(facts[0]['bodies'], 0)


if __name__ == '__main__':
    unittest.main()
