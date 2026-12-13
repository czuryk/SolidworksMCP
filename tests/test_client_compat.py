"""Compatibility with MCP clients and models other than Claude.

Some model APIs reject a tool list with a description over 1024 characters, union schemas
(oneOf/anyOf), or keywords outside an OpenAPI-like subset; some clients send objects as JSON
text or cannot take images. The server must work for all of them without a client-specific skill.
"""

import asyncio
import base64
import io
import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import trimesh

from solidworks_mcp import server
from solidworks_mcp.schema_portability import PORTABLE_KEYS, portable_schema, schema_profile
from solidworks_mcp.shape_program import ProgramError

UNIONS = {'oneOf', 'anyOf', 'allOf', '$ref', 'not', 'if', 'then', 'else', 'definitions', '$defs'}


def all_tools():
    with patch.dict(os.environ, {'SOLIDWORKS_MCP_TOOL_PROFILE': 'expert'}):
        return asyncio.run(server.list_tools())


def walk(node, path=''):
    """(path, schema node) for every schema node below a tool's input schema."""
    if not isinstance(node, dict):
        return
    yield path, node
    for name, sub in (node.get('properties') or {}).items():
        yield from walk(sub, f'{path}.{name}')
    for key in ('items', 'additionalProperties'):
        if isinstance(node.get(key), dict):
            yield from walk(node[key], f'{path}[{key}]')


class ToolList(unittest.TestCase):
    def test_every_tool_fits_strict_function_apis(self):
        for tool in all_tools():
            with self.subTest(tool=tool.name):
                self.assertRegex(tool.name, r'^[A-Za-z0-9_-]{1,64}$')
                self.assertLessEqual(len(tool.description or ''), 1024)
                schema = tool.inputSchema
                self.assertEqual(schema['type'], 'object')
                self.assertTrue(set(schema.get('required') or []) <= set(schema.get('properties') or {}))
                for path, node in walk(schema):
                    self.assertFalse(UNIONS & set(node), (path, sorted(UNIONS & set(node))))
                    self.assertNotIsInstance(node.get('type'), list, path)
                    self.assertLessEqual(len(str(node.get('description', ''))), 1024, path)

    def test_server_instructions_assume_no_particular_client(self):
        from solidworks_mcp.automation.shape_service import SHAPE_INSTRUCTIONS
        self.assertNotIn('Claude', SHAPE_INSTRUCTIONS)
        self.assertIn('get_executor_status', SHAPE_INSTRUCTIONS)

    def test_reference_mesh_and_colour_guidance_is_in_the_server_docs(self):
        # A model without the Claude skill learns the 6.32 tools from model_api_lookup.
        from solidworks_mcp.automation.shape_service import API
        for word in ('ORIENTATION', 'CREASE_SHIFT', 'probe_reference', 'accept', 'baseline', 'detail_scale_mm'):
            self.assertIn(word, API['mesh_reference'])
        for word in ('model.appearance', 'set_face_colors', 'export_model(appearance=true)'):
            self.assertIn(word, API['appearance'])
        self.assertIn('probe_reference', API['workflow'])


class PortableProfile(unittest.TestCase):
    def test_profile_choice(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop('SOLIDWORKS_MCP_SCHEMA_PROFILE', None)
            os.environ.pop('SOLIDWORKS_MCP_PORTABLE_CLIENTS', None)
            self.assertEqual(schema_profile('gemini-cli-mcp-client'), 'portable')
            self.assertEqual(schema_profile('claude-code'), 'full')
            self.assertEqual(schema_profile(''), 'full')
        with patch.dict(os.environ, {'SOLIDWORKS_MCP_SCHEMA_PROFILE': 'portable'}):
            self.assertEqual(schema_profile('claude-code'), 'portable')
        with patch.dict(os.environ, {'SOLIDWORKS_MCP_PORTABLE_CLIENTS': 'codex'}):
            self.assertEqual(schema_profile('codex-mcp-client'), 'portable')
            self.assertEqual(schema_profile('gemini-cli'), 'full')

    def test_portable_schemas_keep_to_the_subset(self):
        with patch.dict(os.environ, {'SOLIDWORKS_MCP_SCHEMA_PROFILE': 'portable', 'SOLIDWORKS_MCP_TOOL_PROFILE': 'expert'}):
            tools = asyncio.run(server.list_tools())
        self.assertGreater(len(tools), 60)
        for tool in tools:
            for path, node in walk(tool.inputSchema):
                with self.subTest(tool=tool.name, path=path):
                    self.assertLessEqual(set(node), PORTABLE_KEYS)
                    if path:
                        self.assertIn('type', node)
                    if path and node.get('type') == 'object':
                        self.assertTrue(node.get('properties'))
                    if node.get('type') == 'array':
                        self.assertIn('items', node)
                    self.assertTrue(all(isinstance(v, str) for v in node.get('enum', [])))

    def test_free_objects_become_json_text_and_bounds_inclusive(self):
        schema = {'type': 'object', 'additionalProperties': False, 'required': ['a'],
                  'properties': {'a': {'type': 'number', 'exclusiveMinimum': 0},
                                 'b': {'type': 'object', 'description': 'Station table'},
                                 'c': {'type': 'array', 'uniqueItems': True, 'items': {'type': 'object'}}}}
        portable = portable_schema(schema)
        self.assertEqual(portable['properties']['a'], {'type': 'number', 'minimum': 0})
        self.assertEqual(portable['properties']['b']['type'], 'string')
        self.assertIn('JSON', portable['properties']['b']['description'])
        self.assertEqual(portable['properties']['c'], {'type': 'array', 'items': {'type': 'string', 'description': 'JSON object as text'}})
        self.assertNotIn('additionalProperties', portable)

    def test_portable_call_is_decoded_and_checked_against_the_full_schema(self):
        mesh = trimesh.creation.box(extents=[20, 20, 20])
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / 'box.stl')
            mesh.export(path)
            # A portable client sends the sections object as JSON text.
            answer = asyncio.run(server._mcp_call_tool('probe_reference', {
                'reference_mesh': path, 'mode': 'sections',
                'sections': json.dumps({'axis': 'Y', 'from': -5, 'to': 5, 'step': 5})}))
            self.assertFalse(answer.isError, answer.content[0].text[:300])
            self.assertEqual(len(answer.structuredContent['data']['stations']), 3)
            # The portable copy shows size >= 256 only loosely; the full schema still refuses 100.
            refused = asyncio.run(server._mcp_call_tool('probe_reference', {
                'reference_mesh': path, 'mode': 'render', 'size': 100}))
            self.assertTrue(refused.isError)
            self.assertIn('INVALID_ARGUMENT', refused.content[0].text)


def bridge_arguments(schema, arguments):
    """The arguments as the Claude desktop app bridge sends them (measured 30.11.2026 through MCP): undeclared
    top-level keys dropped, every declared default filled in, nested ones too; nested objects keep their keys."""
    def fill(spec, value):
        if isinstance(value, dict) and spec.get('properties'):
            value = dict(value)
            for key, inner in spec['properties'].items():
                if key not in value and 'default' in inner:
                    value[key] = inner['default']
                if key in value:
                    value[key] = fill(inner, value[key])
        elif isinstance(value, list) and isinstance(spec.get('items'), dict):
            value = [fill(spec['items'], item) for item in value]
        return value
    declared = schema.get('properties') or {}
    return fill(schema, {key: value for key, value in arguments.items() if key in declared})


class DefaultFillingClients(unittest.TestCase):
    """6.42.0rc2 through the Claude desktop app: probe_model refused every mode but diff_reference ('tolerance_mm do not
    apply'), and section_reference refused a plane {origin, normal}: the bridge had filled in tolerance_mm 0.1 and
    plane.offset_mm 0. A declared default the caller did not choose must not change the answer."""

    def call(self, name, arguments):
        schema = server._full_tool(name).inputSchema
        answer = asyncio.run(server._mcp_call_tool(name, bridge_arguments(schema, arguments)))
        self.assertFalse(answer.isError, answer.content[0].text[:400])
        return answer.structuredContent['data']

    def test_the_bridge_model_matches_the_measurement(self):
        schema = server._full_tool('probe_model').inputSchema
        sent = bridge_arguments(schema, {'mode': 'sections', 'zone': [[0, 0, 0], [1, 1, 1]],
                                         'plane': {'origin': [0, 2, 0], 'normal': [0, 1, 0]}})
        self.assertNotIn('zone', sent)
        self.assertEqual(sent['tolerance_mm'], 0.1)
        self.assertEqual(sent['plane'], {'origin': [0, 2, 0], 'normal': [0, 1, 0], 'offset_mm': 0})

    def test_every_draft_mode_of_probe_model(self):
        from tests.test_probe_model import BOX, DOWN, POCKET
        code = POCKET.format(depth=3)
        with tempfile.TemporaryDirectory() as directory:
            mesh = trimesh.creation.box(extents=[40, 20, 30])
            mesh.apply_translation([0, 10, 0])
            stl = str(Path(directory) / 'box.stl')
            mesh.export(stl)
            height = self.call('probe_model', {'mode': 'height_map', 'source': 'draft', 'code': code, 'frame': DOWN,
                                               'box': BOX, 'step_mm': 1, 'directory': directory, 'image': False})
            self.assertEqual(height['depth_mm']['max'], 13.0)
            for plane in ({'axis': 'Z'}, {'origin': [0, 0, 0], 'normal': [0, 0, 1]}):
                section = self.call('probe_model', {'mode': 'sections', 'source': 'draft', 'code': code,
                                                    'plane': plane, 'directory': directory})
                self.assertAlmostEqual(section['bodies'][0]['polylines'][0]['area_mm2'], 40 * 20 - 16 * 3, delta=1e-3)
            difference = self.call('probe_model', {'mode': 'diff_reference', 'source': 'draft', 'code': code,
                                                   'frame': DOWN, 'box': BOX, 'step_mm': 1, 'reference_mesh': stl,
                                                   'directory': directory, 'image': False})
            self.assertEqual(difference['tolerance_mm'], 0.1)
            self.assertEqual([region['kind'] for region in difference['regions']], ['MODEL_BELOW'])

    def test_a_chosen_argument_of_another_mode_is_still_refused(self):
        from tests.test_probe_model import DOWN, POCKET
        schema = server._full_tool('probe_model').inputSchema
        code = POCKET.format(depth=3)
        height = {'mode': 'height_map', 'source': 'draft', 'code': code, 'frame': DOWN, 'box': [0, 1, 0, 1]}
        rays = {'mode': 'rays', 'source': 'draft', 'code': code,
                'rays': [{'origin': [0, 30, 0], 'direction': [0, -1, 0]}]}
        for arguments in ({**height, 'tolerance_mm': 0.05}, {**height, 'hits': 'all'}, {**rays, 'image': False}):
            answer = asyncio.run(server._mcp_call_tool('probe_model', bridge_arguments(schema, arguments)))
            self.assertTrue(answer.isError, arguments)
            self.assertIn('do not apply to mode', answer.content[0].text)

    def test_plane_with_the_default_offset(self):
        from solidworks_mcp.mesh_compare import section_compare
        from solidworks_mcp.model_probe import parse_plane
        origin, normal, _, _ = parse_plane({'origin': [1, 2, 3], 'normal': [0, 0, 2], 'offset_mm': 0})
        np.testing.assert_allclose(origin, [1, 2, 3])
        np.testing.assert_allclose(normal, [0, 0, 1])
        box = trimesh.creation.box(extents=[10, 10, 10]).triangles
        result = section_compare(box, box, {'origin': [0, 0, 0], 'normal': [0, 0, 1], 'offset_mm': 0})
        self.assertEqual(result['model_to_reference']['max_mm'], 0)
        self.assertEqual(result['bounds_uv_mm'], [[-5, -5], [5, 5]])
        for plane in ({'origin': [0, 0, 0], 'normal': [0, 0, 1], 'offset_mm': 5},
                      {'origin': [0, 0, 0], 'normal': [0, 0, 1], 'offset_mm': True}):
            with self.assertRaises(ProgramError):
                parse_plane(plane)
            with self.assertRaises(ProgramError):
                section_compare(box, box, plane)

    def test_declared_defaults_of_the_main_tools_mean_what_their_handlers_do(self):
        # A filled-in default is harmless only when the handler treats it like an absent argument.
        import inspect
        from solidworks_mcp.automation.model_probe import DEFAULTS
        from solidworks_mcp.automation.shape_service import ShapeProgramOperations
        from solidworks_mcp.shape_tools import SHAPE_TOOLS
        # Handlers whose None stands for the declared default (checked by hand, 6.42.0rc3).
        equivalent = {('compare_mesh', 'max_clusters'), ('probe_reference', 'direction'), ('probe_model', 'tolerance_mm')}
        for tool in SHAPE_TOOLS:
            handler = getattr(ShapeProgramOperations, tool.name)
            parameters = inspect.signature(handler).parameters
            for name, spec in tool.inputSchema['properties'].items():
                if 'default' not in spec or name not in parameters or (tool.name, name) in equivalent:
                    continue
                with self.subTest(tool=tool.name, argument=name):
                    self.assertEqual(parameters[name].default, spec['default'])
        schema = server._full_tool('probe_model').inputSchema['properties']
        self.assertEqual(DEFAULTS, {key: schema[key]['default'] for key in DEFAULTS})


class Answers(unittest.TestCase):
    def test_views_can_travel_as_file_paths_only(self):
        from PIL import Image
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / 'front.png')
            Image.new('RGB', (40, 30), 'white').save(path)
            result = {'success': True, 'message': 'ok', 'data': {'images': [{'view': 'front', 'path': path}]}}
            inline = server.tool_result_content('compare_mesh', result)
            self.assertTrue(any(getattr(item, 'type', '') == 'image' for item in inline.content))
            with patch.dict(os.environ, {'SOLIDWORKS_MCP_INLINE_IMAGES': '0'}):
                plain = server.tool_result_content('compare_mesh', result)
            self.assertFalse(any(getattr(item, 'type', '') == 'image' for item in plain.content))
            self.assertIn(Path(path).name, plain.content[0].text)

    def test_colours_may_be_lists_or_hex_text(self):
        import jsonschema
        tools = {tool.name: tool for tool in server._all_tools()}
        jsonschema.validate({'colors': {'Torso': [46, 48, 52], 'Plate': '#4e7db6'}}, tools['set_body_color'].inputSchema)
        jsonschema.validate({'name': 'Pin', 'rgb': '#c83c28'}, tools['set_body_color'].inputSchema)
        jsonschema.validate({'rules': [{'rgb': '#e6c828', 'component': 'Slot'}]}, tools['set_face_colors'].inputSchema)

    def test_legacy_pixel_anchor_maps_to_the_flat_schema(self):
        mapped = server._legacy_shapes('image_to_sketch', {'placement': {'image_anchor': [12, 34]}})
        self.assertEqual(mapped['placement'], {'image_anchor': 'pixel_point', 'pixel_point': [12, 34]})


if __name__ == '__main__':
    unittest.main()
