"""model.folder and in-place edits (6.46.0rc66): the parts that run without SolidWorks.

The tree model reproduces what SolidWorks did in the probes of 20.12.2026:
the rollback bar after an end tag lands after the folder, after a head at the start of the folder, before an end tag at
its end."""
import unittest
from unittest.mock import patch

from solidworks_mcp.automation.shape_folders import (ROLLBACK_AFTER, ROLLBACK_BEFORE, ROLLBACK_END, TreeModel,
                                                     grow_run, owners, tree_inventory)
from solidworks_mcp.shape_checks import program_warnings
from solidworks_mcp.shape_equations import plan_recipes
from solidworks_mcp.shape_folders import folder_warnings, order_moves, parse_path, piece_paths
from solidworks_mcp.shape_program import ProgramError, run_program
from solidworks_mcp.shape_reconcile import reconcile_plan

PROGRAM = """w = model.parameter('w', 60)
model.folder('Hull')
model.rounded_prism('Body_Block', w, 30, 20, 0, center=(0, 20, 0), axis='Y')
model.rounded_prism('Body_Window', 20, 40, 8, 0, center=(0, 27, 0), axis='Y')
model.combine('Body', ['Body_Block', 'Body_Window'], operation='difference')
model.folder('Wheels')
model.rounded_prism('Wheel_FL', 8, 12, 12, 2, center=(-20, 4, 18), axis='Y')
model.rounded_prism('Wheel_FR', 8, 12, 12, 2, center=(20, 4, 18), axis='Y')
model.folder('Lamp')
model.rounded_prism('Lamp_Lens', 10, 4, 6, 0, center=(0, 20, 30), axis='Y')
"""
FL = "model.rounded_prism('Wheel_FL', 8, 12, 12, 2, center=(-20, 4, 18), axis='Y')\n"
FR = "model.rounded_prism('Wheel_FR', 8, 12, 12, 2, center=(20, 4, 18), axis='Y')\n"


def error(code):
    try:
        run_program(code, None)
    except ProgramError as exc:
        return exc
    raise AssertionError('no ProgramError')


class FolderProgramTests(unittest.TestCase):
    def test_sections_give_each_component_its_folder_in_program_order(self):
        program = run_program(PROGRAM, None)
        pieces = program['folders']['pieces']
        self.assertEqual([(p['name'], p['parent'], p['components']) for p in pieces],
                         [('Hull', None, ['Body_Block', 'Body_Window', 'Body']),
                          ('Wheels', None, ['Wheel_FL', 'Wheel_FR']), ('Lamp', None, ['Lamp_Lens'])])
        self.assertEqual(program['folders']['components']['Lamp_Lens'], ['Lamp'])

    def test_folders_change_no_hash(self):
        plain = '\n'.join(line for line in PROGRAM.splitlines() if not line.startswith('model.folder')) + '\n'
        self.assertEqual(run_program(plain, None)['program_hash'], run_program(PROGRAM, None)['program_hash'])
        self.assertNotIn('folders', run_program(plain, None))

    def test_subfolder_list_and_none(self):
        program = run_program("model.folder('Wheels/Front')\n" + FL + "model.folder(None)\n" + FR +
                              "model.folder('Wheels/Front', ['Wheel_FR'])\n", None)
        self.assertEqual(piece_paths(program), {'Wheel_FL': ('Wheels', 'Front'), 'Wheel_FR': ('Wheels', 'Front')})
        self.assertEqual([(p['name'], p['parent']) for p in program['folders']['pieces']],
                         [('Wheels', None), ('Front', 'Wheels')])

    def test_a_list_wins_over_a_section(self):
        program = run_program("model.folder('Wheels')\n" + FL + FR + "model.folder('Spare', ['Wheel_FR'])\n", None)
        self.assertEqual(program['folders']['components'], {'Wheel_FL': ['Wheels'], 'Wheel_FR': ['Spare']})

    def test_inputs_follow_the_components_that_use_them(self):
        program = run_program("pl = model.plane('L_Pl', origin=(0, 0, 40), normal=(0, 0, 1))\n"
                              "ol = model.outline('L_Ol', pl, [('circle', (0, 10), 3)])\n"
                              "ex = model.extrude('L_Ex', ol, depth=2)\n"
                              "model.folder('Lamps', [ex])\n", None)
        self.assertEqual(program['folders']['components'], {'L_Pl': ['Lamps'], 'L_Ol': ['Lamps'], 'L_Ex': ['Lamps']})

    def test_split_folder_gets_pieces_and_a_warning(self):
        program = run_program("model.folder('Wheels')\n" + FL + "model.folder(None)\n"
                              "model.rounded_prism('Axle', 30, 2, 2, 0, center=(0, 4, 0), axis='Y')\n"
                              "model.folder('Wheels')\n" + FR, None)
        self.assertEqual([p['name'] for p in program['folders']['pieces']], ['Wheels', 'Wheels (2)'])
        warning = folder_warnings(program)[0]
        self.assertEqual((warning['code'], warning['pieces'], warning['components'], warning['line']),
                         ('FOLDER_SPLIT', ['Wheels', 'Wheels (2)'], ['Wheel_FL', 'Wheel_FR'], 6))
        self.assertIn('FOLDER_SPLIT', [w['code'] for w in program_warnings(program)])

    def test_names_that_cannot_be_folders(self):
        self.assertEqual(error("model.folder('Body')\nmodel.rounded_prism('Body', 4, 4, 4, 0)\n").code,
                         'FOLDER_NAME_TAKEN')
        taken = error("model.folder('A/X')\nmodel.rounded_prism('P', 4, 4, 4, 0)\nmodel.folder('B/X')\n"
                      "model.rounded_prism('Q', 4, 4, 4, 0)\n")
        self.assertEqual((taken.code, taken.details['folder'], taken.details['line']), ('FOLDER_NAME_TAKEN', 'X', 1))
        self.assertEqual(error("model.folder('Solid Bodies')\nmodel.rounded_prism('P', 4, 4, 4, 0)\n").code,
                         'FOLDER_NAME_TAKEN')
        self.assertEqual(error("model.folder('Body (2)')\nmodel.rounded_prism('P', 4, 4, 4, 0)\n").code,
                         'INVALID_FOLDER')
        self.assertEqual(error("model.folder('A@B')\nmodel.rounded_prism('P', 4, 4, 4, 0)\n").code, 'INVALID_FOLDER')
        self.assertEqual(error("model.folder(None, ['P'])\nmodel.rounded_prism('P', 4, 4, 4, 0)\n").code,
                         'INVALID_FOLDER')
        unknown = error("model.rounded_prism('P', 4, 4, 4, 0)\nmodel.folder('L', ['Nope'])\n")
        self.assertEqual((unknown.code, unknown.details['line']), ('UNKNOWN_COMPONENT', 2))
        self.assertEqual(error("model.rounded_prism('P', 4, 4, 4, 0)\nmodel.folder('A', ['P'])\n"
                               "model.folder('B', ['P'])\n").code, 'FOLDER_CONFLICT')

    def test_parse_path(self):
        self.assertEqual(parse_path(' Wheels / Front '), ('Wheels', 'Front'))
        self.assertIsNone(parse_path(None))
        with self.assertRaises(ProgramError):
            parse_path('A/B/C/D/E/F/G')
        with self.assertRaises(ProgramError):
            parse_path('A//B')


class OrderTests(unittest.TestCase):
    def test_order_moves(self):
        self.assertEqual(order_moves(list('abcd'), list('abcd')), set())
        self.assertEqual(order_moves(list('abcd'), list('abxcd')), set())       # an added component moves nothing
        self.assertEqual(order_moves(list('abcd'), list('acd')), set())
        self.assertEqual(order_moves(list('abcd'), list('abdc')), {'d'})
        self.assertEqual(len(order_moves(list('abcdef'), list('fabcde'))), 1)

    def test_a_swapped_line_is_built_again_only_with_keep_order(self):
        old = run_program(PROGRAM, None)
        new = run_program(PROGRAM.replace(FL + FR, FR + FL), None)
        dims = {'w': 'D1@ShapeParameters'}
        before, after = plan_recipes(old, dims), plan_recipes(new, dims)
        plan = reconcile_plan(before, after, keep_order=True)
        self.assertEqual((plan['build'], plan['moved']), (['Wheel_FR'], ['Wheel_FR']))
        self.assertEqual(reconcile_plan(before, after)['build'], [])


TREE = ['Origin', 'ShapeParameters', 'Hull', 'Body_Block_Profile', 'Body_Block', 'Body_Window', 'Body',
        'Folder1___EndTag___', 'Wheels', 'Wheel_FL', 'Wheel_FR', 'Folder2___EndTag___', 'Lamp', 'Folder3___EndTag___']
ROWS = {'Hull', 'Folder1___EndTag___', 'Wheels', 'Folder2___EndTag___', 'Lamp', 'Folder3___EndTag___'}
OWNER = {'Body_Block_Profile': 'Body_Block', 'Body_Block': 'Body_Block', 'Body_Window': 'Body_Window', 'Body': 'Body',
         'Wheel_FL': 'Wheel_FL', 'Wheel_FR': 'Wheel_FR'}
ORDER = ['Body_Block', 'Body_Window', 'Body', 'Wheel_Hub', 'Wheel_FL', 'Wheel_FR', 'Wheel_RL', 'Lamp_Lens', 'Tail']


class TreeModelTests(unittest.TestCase):
    def model(self, names=TREE, absorbed=('Body_Block_Profile',)):
        return TreeModel(names, ROWS, absorbed, OWNER)

    def place(self, component, path, names=TREE):
        model = self.model(names)
        return model.rollback_for(model.gap_for(component, ORDER, path))

    def test_after_the_component_before_it_in_its_folder(self):
        self.assertEqual(self.place('Wheel_RL', ('Wheels',)), (ROLLBACK_BEFORE, 'Folder2___EndTag___'))

    def test_first_of_a_folder_goes_after_its_head(self):
        self.assertEqual(self.place('Wheel_Hub', ('Wheels',)), (ROLLBACK_BEFORE, 'Wheel_FL'))

    def test_out_of_a_folder_that_ends_there(self):
        self.assertEqual(self.place('Wheel_Hub', ()), (ROLLBACK_BEFORE, 'Wheels'))

    def test_into_an_empty_folder(self):
        self.assertEqual(self.place('Lamp_Lens', ('Lamp',)), (ROLLBACK_BEFORE, 'Folder3___EndTag___'))

    def test_a_folder_that_does_not_exist_yet_stays_outside(self):
        self.assertEqual(self.place('Lamp_Lens', ('Lamps',)), (ROLLBACK_BEFORE, 'Lamp'))

    def test_the_end_of_the_tree(self):
        # An empty folder after the last one: the component goes before it (it is not in it).
        self.assertEqual(self.place('Tail', ()), (ROLLBACK_BEFORE, 'Lamp'))
        names = [name for name in TREE if name not in ('Lamp', 'Folder3___EndTag___')]
        self.assertEqual(self.place('Tail', (), names), (ROLLBACK_END, ''))

    def test_inside_a_folder_before_later_members(self):
        # Body_Window goes back between Body_Block and Body: the order wins over the folder rows.
        names = [name for name in TREE if name != 'Body_Window']
        self.assertEqual(self.place('Body_Window', ('Hull',), names), (ROLLBACK_BEFORE, 'Body'))

    def test_the_first_component_goes_before_the_folder_it_is_not_in(self):
        names = [name for name in TREE if name not in ('Body_Block_Profile', 'Body_Block')]
        self.assertEqual(self.place('Body_Block', (), names), (ROLLBACK_BEFORE, 'Hull'))
        self.assertEqual(self.place('Body_Block', ('Hull',), names), (ROLLBACK_BEFORE, 'Body_Window'))

    def test_the_fallback_is_after_the_entry_before_the_gap(self):
        model = TreeModel(['Origin', 'L_Ol', 'L_Ex'], set(), {'L_Ol'}, {'L_Ol': 'L_Ol', 'L_Ex': 'L_Ex'})
        gap = model.gap_for('N', ['L_Ol', 'N', 'L_Ex'], ())
        self.assertEqual(model.rollback_for(gap), (ROLLBACK_BEFORE, 'L_Ex'))
        self.assertIsNone(model.fallback_for(gap))          # never after an absorbed sketch
        self.assertEqual(model.fallback_for(1), (ROLLBACK_AFTER, 'Origin'))

    def test_program_order_check_and_insert(self):
        model = self.model()
        self.assertTrue(model.in_program_order(ORDER))
        self.assertFalse(model.in_program_order(['Wheel_FL', 'Body_Block']))
        gap = model.gap_for('Wheel_RL', ORDER, ('Wheels',))
        end = model.insert(gap, 'Wheel_RL', ['Wheel_RL_Profile', 'Wheel_RL'], 'Wheel_RL')
        self.assertEqual(model.names[gap:end], ['Wheel_RL_Profile', 'Wheel_RL'])
        self.assertEqual(model.names[end], 'Folder2___EndTag___')
        self.assertEqual(model.rollback_for(model.gap_for('Lamp_Lens', ORDER, ('Lamp',))),
                         (ROLLBACK_BEFORE, 'Folder3___EndTag___'))


class GrowRunTests(unittest.TestCase):
    NAMES = ['Hull', 'A', 'Folder1___EndTag___', 'Front', 'Hub', 'FL', 'Folder2___EndTag___', 'RL', 'Lamp_Lens']
    ROWS = {'Hull', 'Folder1___EndTag___', 'Front', 'Folder2___EndTag___'}
    SPANS = {'Hull': (0, 2), 'Front': (3, 6)}

    def test_the_run_takes_a_kept_subfolder_whole(self):
        # Wheels made again around Front (kept) and the entries after it (MCP check of 6.46.0rc66).
        mine = {'Hub', 'FL', 'RL', 'Lamp_Lens'}
        self.assertEqual(grow_run(4, 8, self.SPANS, self.NAMES, set(), self.ROWS, mine.__contains__), (3, 8))

    def test_a_folder_with_a_foreign_entry_stays_cut(self):
        mine = {'FL', 'RL', 'Lamp_Lens'}
        self.assertEqual(grow_run(5, 8, self.SPANS, self.NAMES, set(), self.ROWS, mine.__contains__), (5, 8))

    def test_absorbed_sketches_do_not_count(self):
        names = ['Front', 'Hub_Path1', 'Hub', 'Folder2___EndTag___', 'RL']
        rows = {'Front', 'Folder2___EndTag___'}
        mine = {'Hub', 'RL'}
        self.assertEqual(grow_run(2, 4, {'Front': (0, 3)}, names, {'Hub_Path1'}, rows, mine.__contains__), (0, 4))


class InventoryTests(unittest.TestCase):
    def test_folder_rows_do_not_count(self):
        self.assertEqual(tree_inventory({'Hull': 'FtrFolder', 'Folder1___EndTag___': 'FtrFolder', 'B': 'Extrusion'}),
                         {'B': 'Extrusion'})
        self.assertEqual(owners({'A': {'features': ['A'], 'support': ['A_Profile']}}), {'A': 'A', 'A_Profile': 'A'})

    def test_edit_compatibility_ignores_folders(self):
        from solidworks_mcp.automation import shape_edit_compatibility as module
        record = {'native': {'ownership': {'A': {}}, 'feature_inventory': {'A': 'Extrusion'}}}
        with patch.object(module, 'feature_inventory', return_value={'A': 'Extrusion', 'Hull': 'FtrFolder'}):
            result = module.edit_compatibility(None, None, record, check=True)
        self.assertEqual((result['status'], result['topology_edit'], result['folders_changed']),
                         ('INVENTORY_MATCH', 'CONDITIONAL', ['Hull']))


class ResponseTests(unittest.TestCase):
    def test_analyze_lists_the_folders(self):
        from solidworks_mcp.shape_responses import compact_analysis
        program = run_program(PROGRAM, None)
        folders = compact_analysis({**program, 'status': 'PROGRAM_VALIDATED'})['folders']
        self.assertEqual(folders[1], {'name': 'Wheels', 'components': 2, 'first': 'Wheel_FL', 'last': 'Wheel_FR'})


if __name__ == '__main__':
    unittest.main()
