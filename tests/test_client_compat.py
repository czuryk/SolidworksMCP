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
