"""Texts that tell a client how the server really behaves (T1-T6)."""
import asyncio
import re
import time
import unittest

from solidworks_mcp import server
from solidworks_mcp.automation.shape_service import API, SHAPE_INSTRUCTIONS
from solidworks_mcp.automation.sta_executor import Operation, describe_busy


def tools():
    found = {tool.name: tool for tool in server._all_tools()}
    found['expert_tools'] = server._expert_tool()
    return found


class InstructionsTests(unittest.TestCase):
    def test_instructions_name_the_script_path_and_the_short_reference(self):
        # T1: the work on a part without a program went through execute_python, which the instructions never named,
        # and step 2 sent every client to the 93 KB reference.
        self.assertIn('execute_python', SHAPE_INSTRUCTIONS)
        self.assertIn('model_api_lookup("python")', SHAPE_INSTRUCTIONS)
        self.assertIn('model_api_lookup("cheatsheet")', SHAPE_INSTRUCTIONS)
        self.assertIn('document_editable false', SHAPE_INSTRUCTIONS)
        self.assertNotIn('topic="all"', SHAPE_INSTRUCTIONS)
        self.assertLessEqual(len(SHAPE_INSTRUCTIONS), 1500)

    def test_the_reference_sends_to_cheatsheet_and_pitfalls_not_to_all(self):
        # 6.46.0rc54: 18 calls of topic='all' in 14 sessions followed the
        # advice of the workflow topic; the whole reference is about 135 KB.
        workflow = API['workflow']
        self.assertNotIn("model_api_lookup('all')", workflow)
        self.assertIn("(2) model_api_lookup('cheatsheet') and 'pitfalls'; single topics when needed.", workflow)
        # R2: the print orientation, also for a client that reads no skill.
        self.assertIn('assume FDM with a 0.4 mm nozzle', workflow)
        hint = server.sw_automation.model_api_lookup('index')['data']['hint']
        self.assertLess(hint.index("'pitfalls'"), hint.index("topic='all'"))
        self.assertIn('about 135 KB', hint)
        description = tools()['model_api_lookup'].description
        self.assertIn("Read 'cheatsheet' (3 KB) and 'pitfalls' first, then single topics", description)
        self.assertNotIn('in one call', description)
        self.assertLessEqual(len(description), 1024)

    def test_python_topic_names_the_failure_answers_and_the_raw_calls(self):
        # T3: five failed runs and 13 reads of the helper sources in one session were about these answers.
        text = API['python']
        for word in ('{ok: false, reason, part_changed}', 'NO_VARIANT_MATCHED', 'ROLLBACK_INCOMPLETE', 'NOT_JOINABLE',
                     'Check3', 'FEATURE_NOT_FOUND', '({min, max}, report)', 'json.dumps', 'select_by_ray',
                     'InsertDeleteFace', 'InsertMoveCopyBody2', 'ChangeSketchPlane', 'IFeature.Select2',
                     'InsertPart3(path, 1 | 512 | 1048576, "")', 'OpenDoc6(path, 1, 1, "", 0, 0)',
                     'BreakAllExternalFileReferences2(False)', '0.03 mm'):
            self.assertIn(word, text)
        # Kept by tests/test_feature_index.py and promised by the instructions.
        self.assertIn('feature_index()', text)
        self.assertIn('insert_at(before=name)', text)

    def test_revision_topic_says_which_errors_carry_the_current_revision(self):
        self.assertIn('STALE_REVISION of an edit or revert carries current_revision', API['revision'])
        self.assertIn('carries document_dirty only', API['revision'])


class DescriptionTests(unittest.TestCase):
    def test_descriptions_name_the_traps_of_the_car_body_sessions(self):
        found = tools()
        expected = {'execute_python': ('ACTIVE one', 'document_path part', 'str(result)', 'after a failure too'),
                    'observe_model': ('the cameras alone', 'inline', 'thumbnails'),
                    'get_model_context': ('about a minute', 'repeated call is fast'),
                    'set_face_colors': ('a minute or more', 'take the colours of their seed at every rebuild',
                                        'keep_instance_colours=true'),
                    'create_checkpoint': ('save_document first',),
                    'restart_solidworks': ('CAD_SESSION_BUSY', 'force=true', 'NOT_STUCK'),
                    'register_helpers': ('server process', 'script.helpers'),
                    'feature_health': ('warning_count',),
                    'expert_tools': ('go inside arguments', 'model_api_lookup("python")')}
        for name, words in expected.items():
            for word in words:
                self.assertIn(word, found[name].description, name)
            self.assertLessEqual(len(found[name].description), 1024, name)
        # The declared document_path of other mutating tools (execute_python has its own since R4). It always works
        # now ("without them it is not used" sent agents astray).
        document_path = found['save_document'].inputSchema['properties']['document_path']['description']
        self.assertIn('activates it first', document_path)
        self.assertIn('refuses the call (DOCUMENT_MISMATCH',
                      found['extrude_sketch'].inputSchema['properties']['document_path']['description'])
        self.assertIn('activated', found['execute_python'].inputSchema['properties']['document_path']['description'])

    def test_every_catalog_summary_is_a_whole_sentence(self):
        # The catalog shows the text up to the first full stop: "Helper ", "... in one call (0" and "e" were cut.
        for entry in server._resolve_expert({'action': 'list'})['data']['tools']:
            summary = entry['description']
            self.assertGreaterEqual(len(summary), 15, entry['name'])
            self.assertIsNone(re.search(r'(\(|\b\w{1,2}|\s)$', summary), (entry['name'], summary))

    def test_main_profile_stays_small(self):
        import json
        import os
        from unittest.mock import patch
        with patch.dict(os.environ, {'SOLIDWORKS_MCP_TOOL_PROFILE': 'shape'}):
            compact = asyncio.run(server.list_tools())
        with patch.dict(os.environ, {'SOLIDWORKS_MCP_TOOL_PROFILE': 'expert'}):
            full = asyncio.run(server.list_tools())
        size = lambda listed: len(json.dumps([tool.model_dump() for tool in listed]))
        self.assertLess(size(compact), size(full) * .2)


class ErrorTextTests(unittest.TestCase):
    def test_unknown_expert_tool_names_the_nearest_ones(self):
        with self.assertRaises(ValueError) as caught:
            server._resolve_expert({'action': 'describe', 'name': 'feature_helth'})
        self.assertIn('did you mean feature_health', str(caught.exception))
        self.assertIn('expert_tools(action="list", query=...)', str(caught.exception))

    def test_a_main_tool_through_expert_tools_is_called_directly(self):
        for name in ('observe_model', 'wait_operation'):
            with self.assertRaises(ValueError) as caught:
                server._resolve_expert({'action': 'call', 'name': name, 'arguments': {}})
            self.assertIn('is a main tool: call it directly', str(caught.exception))

    def test_busy_text_names_the_operation_in_the_way(self):
        now = time.time()
        op = Operation('execute_python', {}, lambda: None, 60)
        op.created_at, op.stage = now - 1065, 'post'
        op.progress = {'phase': 'post', 'started_at': now - 1065, 'last_advance_at': now - 900, 'updated_at': now,
                       'completed': None, 'total': None}
        self.assertEqual(describe_busy(op), ' (execute_python, running 1065 s, stage post, no progress for 900 s)')
        op.stage, op.progress = 'running', {}
        self.assertEqual(describe_busy(op), ' (execute_python, running 1065 s)')
        self.assertEqual(describe_busy(None), '')


if __name__ == '__main__':
    unittest.main()
