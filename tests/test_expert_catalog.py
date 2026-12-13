"""Categories, whole summaries, words that are no expert tool, brief describe."""
import unittest

from solidworks_mcp import server
from solidworks_mcp.tool_lifecycle import first_sentence


def listed(query=None):
    arguments = {'action': 'list'}
    if query is not None:
        arguments['query'] = query
    return server._resolve_expert(arguments)['data']


class CatalogTests(unittest.TestCase):
    def test_every_expert_tool_has_a_category(self):
        # 51 of 96 had none, all of the geometry among them.
        missing = [tool['name'] for tool in listed()['tools'] if not tool.get('category')]
        self.assertEqual(missing, [])
        self.assertTrue({'sketch', 'geometry', 'reference', 'view'} <= set(listed()['categories']))

    def test_first_sentence_keeps_decimals_and_abbreviations(self):
        self.assertEqual(first_sentence('Health in one call (0.1 s on 860 features): every feature. On request: more'),
                         'Health in one call (0.1 s on 860 features): every feature')
        self.assertEqual(first_sentence('Create an axis from entities, e.g. two planes.'),
                         'Create an axis from entities, e.g. two planes')
        long = first_sentence('word ' * 60)
        self.assertLessEqual(len(long), 163)
        self.assertTrue(long.endswith('...'))

    def test_geometry_words_find_the_geometry_tools(self):
        for query, name in (('cut', 'advanced_cut'), ('extrude', 'advanced_extrude'), ('fillet', 'fillet_edges'),
                            ('plane', 'reference_plane'), ('sweep', 'create_swept_member'), ('zoom', 'zoom_to')):
            with self.subTest(query=query):
                self.assertIn(name, [tool['name'] for tool in listed(query)['tools']])

    def test_a_word_that_is_no_expert_tool_says_where_it_lives(self):
        data = listed('boolean')
        self.assertIn('combine(op, bodies) in execute_python', data['not_an_expert_tool'])
        self.assertIn('combine', data.get('hint', '') or data['not_an_expert_tool'])
        self.assertIn('model.knit', listed('knit')['not_an_expert_tool'])

    def test_brief_describe_lists_names_and_types_only(self):
        data = server._resolve_expert({'action': 'describe', 'name': 'execute_python', 'brief': True})['data']['tool']
        self.assertEqual(data['name'], 'execute_python')
        self.assertIn('script_path', data['arguments'])
        self.assertEqual(data['arguments']['namespace'], ['fresh', 'session'])
        self.assertNotIn('execution_timeout_sec', data['arguments'])
        self.assertNotIn('.', data['description'][-1:])
        full = server._resolve_expert({'action': 'describe', 'name': 'execute_python'})['data']['tool']
        self.assertIn('inputSchema', full)
        with self.assertRaises(ValueError):
            server._resolve_expert({'action': 'list', 'brief': True})


if __name__ == '__main__':
    unittest.main()
