"""Hidden solid bodies in the tessellation tools, COM-free.

By default compare_mesh, section_reference, probe_model, probe_reference (render beside the model) and
compare_reference(source='native') take the visible bodies, as the native rays and views do; a body named in
bodies counts even when hidden; the answer names the hidden bodies left out (hidden_bodies_left_out). Through MCP
on 6.44.0rc1 compare_mesh reported a cluster 35 mm deep and 12 extra creases on a hidden body and
section_reference cut it. The native check is tests/live_hidden_bodies.py.
"""
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from solidworks_mcp import server
from solidworks_mcp.automation import mesh_reference, native_mesh
from solidworks_mcp.automation.model_probe import probe_model
from solidworks_mcp.shape_program import ProgramError
from solidworks_mcp.shape_responses import compact_mesh_comparison
from solidworks_mcp.tool_registry import dispatch_new_tool
from tests.test_task_fixes import box, subdivided

MAIN = ([-20, 0, -10], [20, 10, 10])
GHOST = ([45, 0, -5], [55, 10, 5])


class Face:
    """IFace2 double: display tessellation in metres, no vertex normals (the facet normal stands in)."""

    def __init__(self, triangles):
        self.triangles = np.asarray(triangles, float)

    def GetTessTriangles(self, no_conversion):
        return list((self.triangles / 1000.).ravel())

    def GetTessNorms(self):
        return []


class Body:
    """IBody2 double with a visibility flag; counts how often its faces are read."""

    def __init__(self, name, corners, visible=True):
        self.Name, self.Visible = name, visible
        self.faces = [Face(box(*corners))]
        self.reads = 0

    @property
    def GetFaces(self):
        self.reads += 1
        return self.faces


class Automation:
    """The two calls the tessellation reads: _get_solid_bodies (hidden ones included by default) and the cache."""

    def __init__(self, *bodies):
        self.bodies = list(bodies)

    def _get_solid_bodies(self, doc, include_hidden=True):
        return [body for body in self.bodies if include_hidden or body.Visible]


def part():
    """Main shown, Ghost (an old body far to the side) hidden."""
    return Body('Main', MAIN), Body('Ghost', GHOST, visible=False)


class Offline(unittest.TestCase):
    def setUp(self):
        for target in (patch.object(native_mesh, 'typed', lambda obj, name: obj),
                       patch.object(native_mesh, 'mesh_cache_key', return_value=None)):
            target.start()
            self.addCleanup(target.stop)
        self.directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.directory, True)
        self.main, self.ghost = part()
        self.automation = Automation(self.main, self.ghost)

    def reference(self):
        """The reference has only the main body."""
        import trimesh
        path = str(Path(self.directory) / 'reference.stl')
        trimesh.Trimesh(**trimesh.triangles.to_kwargs(subdivided(box(*MAIN), 2))).export(path)
        return path


class DocumentMeshTests(Offline):
    def test_the_default_set_is_the_visible_bodies_and_a_named_body_counts_hidden(self):
        self.assertEqual(list(native_mesh.document_meshes(self.automation, None)), ['Main'])
        self.assertEqual(native_mesh.hidden_solid_names(self.automation, None), ['Ghost'])
        self.assertEqual(list(native_mesh.document_meshes(self.automation, None, {'Ghost'})), ['Ghost'])
        self.assertEqual(sorted(native_mesh.document_meshes(self.automation, None, {'Main', 'Ghost'})),
                         ['Ghost', 'Main'])

    def test_a_cached_hidden_body_stays_out_of_the_default_set(self):
        key = ('part.sldprt', 'r1', 'Default', 7)
        native_mesh.document_meshes(self.automation, None, {'Main', 'Ghost'}, cache_key=key)
        again = native_mesh.document_meshes(self.automation, None, detail=True, cache_key=key)
        self.assertEqual(list(again), ['Main'])
        self.assertEqual((self.main.reads, self.ghost.reads), (1, 1))      # the second call read nothing

    def test_every_body_hidden_says_so(self):
        with self.assertRaises(ProgramError) as raised:
            native_mesh.document_meshes(Automation(Body('Ghost', GHOST, visible=False)), None)
        self.assertEqual(raised.exception.code, 'MESH_EMPTY')
        self.assertIn('hidden', str(raised.exception))
        self.assertEqual(raised.exception.details['hidden_bodies'], ['Ghost'])
        with self.assertRaises(ProgramError) as empty:
            native_mesh.document_meshes(Automation(), None)
        self.assertIn('no solid body', str(empty.exception))

    def test_a_body_without_the_property_counts_as_shown(self):
        bare = SimpleNamespace(Name='Bare', GetFaces=[Face(box(*MAIN))])
        self.assertEqual(list(native_mesh.document_meshes(Automation(bare), None)), ['Bare'])

    def test_capture_names_the_hidden_bodies_left_out(self):
        model = mesh_reference.capture(self.automation, None, 'r1')
        self.assertEqual((model['bodies'], model['hidden']), (['Main'], ['Ghost']))
        self.assertEqual(mesh_reference.hidden_note(model), {'hidden_bodies_left_out': ['Ghost']})
        named = mesh_reference.capture(self.automation, None, 'r1', ['Ghost'])
        self.assertEqual((named['bodies'], named['hidden']), (['Ghost'], []))
        self.assertEqual(mesh_reference.hidden_note(named), {})

    def test_a_body_zone_may_name_a_hidden_body(self):
        model = mesh_reference.capture(self.automation, None, 'r1')

        def hidden(name):
            return native_mesh.document_meshes(self.automation, None, {name})[name]

        zone, = mesh_reference.resolve_zones([{'body': 'Ghost'}], model, None, hidden)
        self.assertEqual(zone['bbox'], [[45, 0, -5], [55, 10, 5]])
        for zones, tessellate in (([{'body': 'Nobody'}], hidden), ([{'body': 'Ghost'}], None)):
            with self.assertRaises(ProgramError) as raised:
                mesh_reference.resolve_zones(zones, model, None, tessellate)
            self.assertEqual(raised.exception.code, 'UNKNOWN_BODY')


class ToolTests(Offline):
    def target(self):
        return patch.object(mesh_reference, '_target', return_value=(object(), {}, 'r1'))

    def test_compare_mesh_leaves_the_hidden_body_out(self):
        reference = self.reference()
        with self.target():
            data = mesh_reference.compare_mesh(self.automation, str(Path(self.directory) / 'part.SLDPRT'), reference,
                                               views=[], directory=self.directory)
        self.assertEqual(data['bodies'], ['Main'])
        self.assertEqual(data['hidden_bodies_left_out'], ['Ghost'])
        self.assertLess(data['model_to_reference']['max_mm'], .05)
        self.assertFalse([c for c in data['clusters'] if c['kind'] == 'MODEL_OUTSIDE_REFERENCE'])
        self.assertEqual(compact_mesh_comparison(data)['hidden_bodies_left_out'], ['Ghost'])
        with self.target():
            named = mesh_reference.compare_mesh(self.automation, str(Path(self.directory) / 'part.SLDPRT'),
                                                reference, bodies=['Main', 'Ghost'], views=[],
                                                directory=self.directory)
        # Named, the hidden body is compared: it is the 35 mm the MCP run reported.
        self.assertGreater(named['model_to_reference']['max_mm'], 30)
        self.assertEqual(named['clusters'][0]['body'], 'Ghost')
        self.assertNotIn('hidden_bodies_left_out', named)
        # A zone may name the hidden body: its box comes from its own tessellation.
        with self.target():
            zoned = mesh_reference.compare_mesh(self.automation, str(Path(self.directory) / 'part.SLDPRT'),
                                                reference, exclude=[{'body': 'Ghost'}], views=[],
                                                directory=self.directory)
        self.assertEqual(zoned['hidden_bodies_left_out'], ['Ghost'])
        self.assertLess(zoned['model_to_reference']['max_mm'], .05)

    def test_section_reference_through_the_tool(self):
        reference = self.reference()
        plane = {'axis': 'Y', 'offset_mm': 5}
        arguments = {'document_path': str(Path(self.directory) / 'part.SLDPRT'), 'reference_mesh': reference,
                     'plane': plane, 'directory': self.directory}
        with self.target(), patch.object(server.sw_automation, '_get_solid_bodies',
                                         side_effect=self.automation._get_solid_bodies):
            result = dispatch_new_tool(server.sw_automation, 'section_reference', arguments)
            named = dispatch_new_tool(server.sw_automation, 'section_reference', {**arguments, 'bodies': ['Ghost']})
        self.assertTrue(result['success'], result)
        self.assertEqual(result['data']['bodies'], ['Main'])
        self.assertEqual(result['data']['hidden_bodies_left_out'], ['Ghost'])
        self.assertLess(result['data']['model_to_reference']['max_mm'], .05)
        self.assertTrue(named['success'], named)
        self.assertEqual(named['data']['bodies'], ['Ghost'])
        self.assertNotIn('hidden_bodies_left_out', named['data'])

    def test_probe_model_sections_of_the_built_part(self):
        document = str(Path(self.directory) / 'part.SLDPRT')
        plane = {'axis': 'Y', 'offset_mm': 5}
        with self.target():
            data = probe_model(self.automation, 'sections', document_path=document, plane=plane, image=False,
                               directory=self.directory)
            named = probe_model(self.automation, 'sections', document_path=document, plane=plane, image=False,
                                bodies=['Ghost'], directory=self.directory)
        self.assertEqual([item['body'] for item in data['bodies']], ['Main'])
        self.assertEqual(data['hidden_bodies_left_out'], ['Ghost'])
        self.assertEqual([item['body'] for item in named['bodies']], ['Ghost'])
        self.assertNotIn('hidden_bodies_left_out', named)

    def test_probe_reference_renders_the_visible_bodies_beside_the_reference(self):
        given = {}

        def render(reference_mesh, mode, **kwargs):
            given['model'] = kwargs['model_triangles']
            return {'mode': mode}

        with self.target(), patch('solidworks_mcp.reference_probe.probe_reference', side_effect=render), \
                patch.object(server.sw_automation, '_get_solid_bodies', side_effect=self.automation._get_solid_bodies):
            result = server.sw_automation.probe_reference(self.reference(), 'render',
                                                          document_path=str(Path(self.directory) / 'part.SLDPRT'),
                                                          directory=self.directory)
        self.assertTrue(result['success'], result)
        self.assertEqual(result['data']['hidden_bodies_left_out'], ['Ghost'])
        self.assertLessEqual(float(given['model'][..., 0].max()), 20 + 1e-6)     # Main only: Ghost starts at x 45

    def test_the_native_silhouette_is_the_visible_bodies(self):
        document = str(Path(self.directory) / 'part.SLDPRT')
        given = {}

        def compare(image_path, silhouette, *args):
            given['silhouette'] = silhouette
            return {'view': args[0]}

        module = 'solidworks_mcp.automation.'
        automation = server.sw_automation
        # R-07: the native silhouette reads its model through mesh_reference.compared_model.
        with patch(module + 'shape_observation.activate_target', return_value=None), \
                patch(module + 'shape_observation.document_revision', return_value='r1'), \
                patch(module + 'shape_parametric.read_record', return_value={}), \
                patch('solidworks_mcp.reference_compare.compare_reference', side_effect=compare), \
                patch.object(automation, 'get_active_doc', return_value=(object(), None)), \
                patch.object(automation, '_get_doc_path', return_value=document), \
                patch.object(automation, '_get_solid_bodies', side_effect=self.automation._get_solid_bodies):
            result = automation._compare_native('front.png', 'front', document, None, None, None, None, 'none',
                                                None, None, self.directory)
        self.assertTrue(result['success'], result)
        self.assertEqual(result['data']['bodies'], ['Main'])
        self.assertEqual(result['data']['hidden_bodies_left_out'], ['Ghost'])
        self.assertEqual(result['data']['triangles'], 12)


class OutlineTests(unittest.TestCase):
    def test_a_hidden_body_is_neither_seen_nor_hides_through_an_outline(self):
        from solidworks_mcp.automation import appearance

        class Named(str):
            """A body that is its own name (the ray double below matches faces by body name)."""
            Visible = True

            @property
            def Name(self):
                return str(self)

        box_body, plate = Named('Box'), Named('Plate')
        plate.Visible = False
        faces = [{'body': 'Box', 'index': 0, 'sample': np.array([4., 10, 0])},       # top, under the plate
                 {'body': 'Plate', 'index': 0, 'sample': np.array([4., 13, 0])}]     # the hidden plate's top
        used = []

        def cast(doc, bodies, origins, direction):
            used.append(sorted(str(body) for body in bodies))
            hits = []
            for origin in np.asarray(origins, float):
                ahead = [float((face['sample'] - origin) @ direction) for face in faces
                         if face['body'] in bodies and np.linalg.norm((face['sample'] - origin)[[0, 2]]) < .3]
                hits.append({'distance': min(ahead)} if ahead else None)
            return hits

        automation = SimpleNamespace(_get_solid_bodies=lambda doc: [box_body, plate], _find_body=lambda doc, n: n)
        rule = {'inside_outline': {'plane': {'axis': 'Y', 'offset_mm': 20},
                                   'polygon': [[-3, 20, -3], [6, 20, -3], [6, 20, 3], [-3, 20, 3]]}}
        with patch('solidworks_mcp.automation.shape_regions.cast_rays', side_effect=cast):
            members, direction = appearance.outline_zone(automation, None, faces, rule)
            self.assertEqual(members, {('Box', 0)})
            self.assertEqual(direction, [0, -1, 0])
            self.assertEqual(used[-1], ['Box'])
            # Named, the hidden body is the one looked at.
            members, _ = appearance.outline_zone(automation, None, faces, {**rule, 'body': 'Plate'})
            self.assertEqual(members, {('Plate', 0)})


if __name__ == '__main__':
    unittest.main()
