"""Every tool refuses unknown arguments and renames a few aliases.

The older and expert tools have loose schemas and their handlers read only the keys they know:
save_document(path=...) dropped the path and saved the active part in place.
"""
import asyncio
import inspect
import re
import unittest
import ast

from solidworks_mcp import server
from solidworks_mcp.argument_check import ArgumentError, check, normalize
from solidworks_mcp.automation.body_relations import MAX_BODY_PAIRS, validate_pairs


def call(name, arguments):
    answer = asyncio.run(server._mcp_call_tool(name, arguments))
    return answer.structuredContent


class NormalizeTests(unittest.TestCase):
    FILE = {'properties': {'filepath': {}, 'document_path': {}}}
    SHAPE = {'properties': {'document_path': {}, 'expected_revision': {}}}

    def test_path_becomes_the_declared_name(self):
        self.assertEqual(normalize('open_document', self.FILE, {'path': 'a'}), ({'filepath': 'a'}, {'path': 'filepath'}))
        self.assertEqual(normalize('observe_model', self.SHAPE, {'path': 'a', 'revision': 'r'}),
                         ({'document_path': 'a', 'expected_revision': 'r'},
                          {'path': 'document_path', 'revision': 'expected_revision'}))

    def test_an_alias_never_overwrites_a_given_or_declared_name(self):
        # path with filepath given stays unknown: it must not turn into the unrelated document_path.
        self.assertEqual(normalize('open_document', self.FILE, {'path': 'a', 'filepath': 'b'}),
                         ({'path': 'a', 'filepath': 'b'}, {}))
        with self.assertRaises(ArgumentError):
            check('open_document', self.FILE, {'path': 'a', 'filepath': 'b'})
        declared = {'properties': {'path': {}, 'filepath': {}}}
        self.assertEqual(normalize('x', declared, {'path': 'a'}), ({'path': 'a'}, {}))

    def test_unknown_keys_name_the_close_declared_ones(self):
        with self.assertRaises(ArgumentError) as cm:
            check('save_document', {'properties': {'filepath': {}}}, {'filepth': 'a'})
        self.assertEqual(cm.exception.details['unknown'], ['filepth'])
        self.assertEqual(cm.exception.details['did_you_mean'], {'filepth': ['filepath']})


class McpEntryTests(unittest.TestCase):
    def test_a_shape_tool_refuses_an_unknown_key_with_the_allowed_list(self):
        data = call('model_api_lookup', {'topic': 'index', 'topc': 'x'})
        self.assertEqual(data['error_name'], 'INVALID_ARGUMENT')
        self.assertEqual(data['data']['unknown'], ['topc'])
        self.assertIn('topic', data['data']['allowed'])
        self.assertEqual(data['data']['did_you_mean'], {'topc': ['topic']})

    def test_a_loose_legacy_schema_refuses_it_too(self):
        data = call('list_jobs', {'verbose': True})
        self.assertEqual(data['error_name'], 'INVALID_ARGUMENT')
        self.assertEqual(data['data']['unknown'], ['verbose'])

    def test_get_model_context_and_section_reference_name_the_key(self):
        self.assertEqual(call('get_model_context', {'document_pth': 'D:/a.SLDPRT'})['data']['unknown'],
                         ['document_pth'])
        # zone is declared since D3; a misspelt one is still refused and named.
        data = call('section_reference', {'document_path': 'D:/a.SLDPRT', 'reference_mesh': 'D:/r.stl',
                                          'plane': {'axis': 'Y'}, 'zones': [[0, 0, 0], [1, 1, 1]]})
        self.assertEqual(data['data']['unknown'], ['zones'])
        self.assertEqual(data['data']['did_you_mean']['zones'][0], 'zone')

    def test_nested_expert_arguments_are_checked(self):
        data = call('expert_tools', {'action': 'call', 'name': 'save_document', 'arguments': {'filepth': 'D:/a.SLDPRT'}})
        self.assertEqual(data['error_name'], 'INVALID_ARGUMENT')
        self.assertEqual(data['data']['unknown'], ['filepth'])
        self.assertEqual(data['data']['parameter'], 'arguments.filepth')

    def test_save_document_path_is_saved_as_the_named_file(self):
        self.assertEqual(server._resolve_expert({'action': 'call', 'name': 'save_document',
                                                 'arguments': {'path': 'D:/copy.SLDPRT'}}),
                         ('save_document', {'filepath': 'D:/copy.SLDPRT'}))

    def test_the_answer_names_renamed_aliases(self):
        data = call('expert_tools', {'action': 'describe', 'tool': 'draw_circle'})
        self.assertTrue(data['success'])
        self.assertEqual(data['data']['tool']['name'], 'draw_circle')
        self.assertEqual(data['data']['normalized'], {'tool': 'name'})
        # The note belongs to that call only.
        self.assertNotIn('normalized', call('expert_tools', {'action': 'describe', 'name': 'draw_circle'})['data'])


class HandlerKeysTests(unittest.TestCase):
    def test_every_key_a_handler_reads_is_declared(self):
        """Refusing unknown keys must not refuse a key a handler of _call_tool_direct reads."""
        source = inspect.getsource(server._call_tool_direct)
        tools = {tool.name: tool for tool in server._all_tools()}
        branch = re.compile(r'^\s+(?:el)?if name (?:==|in) (.+?):\s*$')
        key = re.compile(r"""arguments(?:\s+or\s+\{\}\))?(?:\.get\(|\[)\s*["']([A-Za-z_0-9]+)["']""")
        current, undeclared = [], {}
        for line in source.splitlines():
            match = branch.match(line)
            if match:
                try:
                    value = ast.literal_eval(match.group(1).strip())
                    current = [value] if isinstance(value, str) else list(value)
                except Exception:
                    current = []
                continue
            for found in key.findall(line):
                for name in current:
                    declared = set((tools[name].inputSchema.get('properties') or {})) if name in tools else set()
                    if found not in declared:
                        undeclared.setdefault(name, set()).add(found)
        self.assertEqual(undeclared, {})


class BodyPairLimitTests(unittest.TestCase):
    def pairs(self, count):
        return [{'id': f'p{i}', 'a': {'body': 'A'}, 'b': {'body': f'B{i}'}} for i in range(count)]

    def test_twenty_pairs_are_one_call(self):
        self.assertEqual(len(validate_pairs(self.pairs(20))), 20)
        schema = next(t for t in server._all_tools() if t.name == 'inspect_model').inputSchema
        self.assertEqual(schema['properties']['body_pairs']['maxItems'], MAX_BODY_PAIRS)
        from solidworks_mcp.shape_program import ProgramError
        with self.assertRaises(ProgramError):
            validate_pairs(self.pairs(MAX_BODY_PAIRS + 1))


if __name__ == '__main__':
    unittest.main()
