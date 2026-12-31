"""Edits that failed or doubled folders (27.12.2026): numbered end tags of tree folders, one selection
for a whole folder, the first extrude of a part built again. The fake tree does what SolidWorks was
measured to do: features land at the rollback bar, a folder whose end tag name is taken gets a number."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from solidworks_mcp import shape_folders as program_folders
from solidworks_mcp.automation import feature_folders, feature_index, shape_folders, tree_edits
from solidworks_mcp.automation.feature_folders import folder_of_tag, is_end_tag, spans
from solidworks_mcp.error_actions import recovery_actions
from solidworks_mcp.shape_program import ProgramError, run_program

FOLDER = 'FtrFolder'


class Feature:
    def __init__(self, tree, name):
        self.tree, self._name = tree, name

    @property
    def Name(self):
        return self._name

    @Name.setter
    def Name(self, value):
        if value != self._name and value in self.tree.names():
            return                          # SolidWorks keeps the old name
        self.tree.items[self.tree.names().index(self._name)][0] = value
        if self._name in self.tree.solids:
            self.tree.solids = self.tree.solids - {self._name} | {value}
        self._name = value

    def GetTypeName2(self):
        return dict((name, kind) for name, kind in self.tree.items)[self._name]

    def Select2(self, append, mark):
        self.tree.single_selections += 1
        self.tree.selection = (self.tree.selection if append else []) + [self._name]
        return True


class Tree:
    """The FeatureManager tree of a part: top-level entries [name, type], the rollback bar, folders, solid bodies."""

    def __init__(self, items=(), solids=()):
        self.items = [list(item) for item in items]
        self.solids = set(solids)           # features that are a solid body
        self.bar, self.selection, self.calls = None, [], []
        self.single_selections = self.multi_selections = 0
        self.last = None
        self.multi_select = True            # MultiSelect2 selects everything it is given
        self.immovable = set()
        self.extrude_needs_solid = True
        self.Extension = SimpleNamespace(DeleteSelection2=self.delete, MultiSelect2=self.select_all,
                                         ReorderFeature=self.reorder, GetLastFeatureAdded=lambda: self.feature(self.last))
        self.FeatureManager = SimpleNamespace(EditRollback=self.rollback, InsertFeatureTreeFolder2=self.folder,
                                              EnableFeatureTree=True, EnableFeatureTreeWindow=True)
        self.SelectionManager = SimpleNamespace(CreateSelectData=lambda: SimpleNamespace(Mark=0))

    # -- reads
    def names(self):
        return [name for name, _ in self.items]

    def feature(self, name):
        return Feature(self, name) if name in self.names() else None

    def entries(self, automation=None, doc=None, include_sub=True, **more):
        return [SimpleNamespace(name=name, type=kind, parent=None) for name, kind in self.items]

    def solid_bodies(self, doc=None):
        reach = len(self.items) if self.bar is None else self.bar
        return [name for name in self.names()[:reach] if name in self.solids]

    def GetType(self):
        return 1

    def ClearSelection2(self, everything):
        self.selection = []

    # -- changes
    def rollback(self, code, name):
        self.calls.append(('rollback', code, name))
        self.bar = None if code == 1 else self.names().index(name) + (1 if code == 4 else 0)
        return True

    def add(self, name, kind, solid=False):
        place = len(self.items) if self.bar is None else self.bar
        self.items.insert(place, [name, kind])
        if self.bar is not None:
            self.bar += 1
        if solid:
            self.solids.add(name)
        self.last = name
        return self.feature(name)

    def select_all(self, array, append, data):
        self.multi_selections += 1
        names = [item.Name for item in getattr(array, 'value', array)]
        self.selection = names if self.multi_select else names[:1]
        return len(self.selection)

    def delete(self, option):
        gone = set(self.selection)
        for name in self.selection:
            if dict(self.items)[name] == FOLDER:
                gone.add(spans(self.entries())[name]['end_tag'])
        self.calls.append(('delete', sorted(self.selection)))
        self.items = [item for item in self.items if item[0] not in gone]
        if self.bar is not None:
            self.bar = min(self.bar, len(self.items))
        return bool(gone)

    def folder(self, kind):
        names = self.names()
        places = sorted(names.index(name) for name in self.selection)
        if not places:
            return None
        label = next(f'Folder{n}' for n in range(1, 99) if f'Folder{n}' not in names)
        tag, number = label + '___EndTag___', None
        while tag + ('' if number is None else str(number)) in names:
            number = 0 if number is None else number + 1
        found = spans(self.entries())
        high = max(found[name]['end'] if name in found else place for name, place in
                   ((names[place], place) for place in places))
        self.items.insert(high + 1, [tag + ('' if number is None else str(number)), FOLDER])
        self.items.insert(places[0], [label, FOLDER])
        return self.feature(label)

    def reorder(self, name, target, where):
        self.calls.append(('reorder', name, target, where))
        if name in self.immovable:
            return False
        item = self.items.pop(self.names().index(name))
        self.items.insert(self.names().index(target) + (1 if where == 3 else 0), item)
        return True


class TreeCase(unittest.TestCase):
    def setUp(self):
        self.tree = Tree()
        self.automation = SimpleNamespace(_find_feature=lambda doc, name: self.tree.feature(name),
                                          _get_solid_bodies=lambda doc: self.tree.solid_bodies(), app=None)
        identity = lambda obj, name: obj                                                        # noqa: E731
        for item in (patch.object(shape_folders, 'typed', side_effect=identity),
                     patch.object(tree_edits, 'typed', side_effect=identity),
                     patch.object(feature_index, 'tree_entries',
                                  side_effect=lambda automation, doc, *a, **k: self.tree.entries()),
                     patch.object(feature_index, '_manager', side_effect=lambda doc: self.tree.FeatureManager)):
            item.start()
            self.addCleanup(item.stop)

    def native(self, components, folders=()):
        return {'ownership': {name: {'features': [name], 'support': []} for name in components},
                'folders': [{'name': name, 'parent': None, 'components': []} for name in folders]}

    def sync(self, program, native):
        return shape_folders.sync_folders(self.automation, self.tree, program, native)

    def edit(self, program, native, new):
        """What an edit does with the tree: the new components in place, then the folders."""
        order = [node['id'] for node in program['nodes']]
        compiler = SimpleNamespace(ownership=dict(native['ownership']), inserting=False)
        placer = shape_folders.InPlaceBuild(self.automation, self.tree, compiler, program, order)
        placer.start()
        for name in new:
            placer.before({'id': name})
            self.tree.add(name, 'Sweep', solid=True)
            compiler.ownership[name] = {'features': [name], 'support': []}
            placer.after({'id': name})
        placer.finish()
        native['ownership'] = compiler.ownership
        return self.sync(program, native)


def boxes(*lines):
    """A program of boxes and folders: 'Hull/' opens a folder, 'Hull_Body' makes a box."""
    text = ["def box(name, x):\n    return model.prism(name, [(-5, -5), (5, -5), (5, 5), (-5, 5)], 10, "
            "center=(x, 0, 0), axis='Z')"]
    for index, line in enumerate(lines):
        text.append(f"model.folder('{line[:-1]}')" if line.endswith('/') else f"box('{line}', {20 * index})")
    return run_program('\n'.join(text) + '\n', None)


class EndTagTests(unittest.TestCase):
    def test_a_numbered_tag_closes_its_folder(self):
        for tag in ('Folder1___EndTag___', 'Folder1___EndTag___0', 'Folder1___EndTag___12'):
            with self.subTest(tag=tag):
                self.assertTrue(is_end_tag(tag))
                found = spans([('Hull', FOLDER), ('Body', 'Extrusion'), (tag, FOLDER)])
                self.assertEqual(found, {'Hull': {'end_tag': tag, 'start': 0, 'end': 2, 'contents': ['Body']}})
                self.assertEqual(folder_of_tag([('Hull', FOLDER), (tag, FOLDER)], tag), 'Hull')
        self.assertFalse(is_end_tag('Folder1___EndTag___0', 'Extrusion'))
        self.assertFalse(is_end_tag('Folder1___EndTag___0x'))

    def test_nested_and_neighbouring_folders(self):
        tree = [('Hull', FOLDER), ('A', 'Extrusion'), ('Folder1___EndTag___', FOLDER),
                ('Wheels', FOLDER), ('B', 'Extrusion'), ('Front', FOLDER), ('C', 'Extrusion'),
                ('Folder2___EndTag___', FOLDER), ('Folder1___EndTag___0', FOLDER)]
        self.assertEqual({name: item['contents'] for name, item in spans(tree).items()},
                         {'Hull': ['A'], 'Front': ['C'], 'Wheels': ['B', 'Front', 'C', 'Folder2___EndTag___']})

    def test_the_tree_model_reads_the_numbered_tag_as_an_end(self):
        names = ['Hull', 'A', 'Folder1___EndTag___', 'Wheels', 'B', 'Folder1___EndTag___0', 'C']
        rows = {'Hull', 'Folder1___EndTag___', 'Wheels', 'Folder1___EndTag___0'}
        model = shape_folders.TreeModel(names, rows, (), {name: name for name in 'ABC'})
        self.assertEqual(model.path_before(6), [])
        gap = model.gap_for('B2', ['A', 'B', 'B2', 'C'], ('Wheels',))
        self.assertEqual(model.rollback_for(gap), (shape_folders.ROLLBACK_BEFORE, 'Folder1___EndTag___0'))

    def test_a_program_folder_cannot_take_the_name_of_a_tag(self):
        for name in ('X___EndTag___', 'X___EndTag___3'):
            with self.assertRaises(ProgramError):
                program_folders.parse_path(name)
        self.assertEqual(program_folders.END_TAG_NAME.pattern, feature_folders.END_TAG_NAME.pattern)


class SyncTests(TreeCase):
    def test_a_folder_made_after_a_reopen_takes_the_next_component(self):
        # Three steps: Hull; Wheels in a second edit (its end tag gets the number 0); one more wheel.
        native = self.native([])
        self.edit(boxes('Hull/', 'Hull_Body'), native, ['Hull_Body'])
        self.edit(boxes('Hull/', 'Hull_Body', 'Wheels/', 'Wheel_L'), native, ['Wheel_L'])
        self.assertEqual(self.tree.names(), ['Hull', 'Hull_Body', 'Folder1___EndTag___', 'Wheels', 'Wheel_L',
                                             'Folder1___EndTag___0'])
        answer = self.edit(boxes('Hull/', 'Hull_Body', 'Wheels/', 'Wheel_L', 'Wheel_R'), native, ['Wheel_R'])
        self.assertNotIn('warnings', answer)
        self.assertEqual((answer['kept'], answer['made'], answer['deleted']), (['Hull', 'Wheels'], [], []))
        self.assertEqual(self.tree.names()[3:], ['Wheels', 'Wheel_L', 'Wheel_R', 'Folder1___EndTag___0'])

    def test_a_folder_the_program_drops_goes(self):
        native = self.native([])
        self.edit(boxes('Hull/', 'Hull_Body'), native, ['Hull_Body'])
        self.edit(boxes('Hull/', 'Hull_Body', 'Pivots/', 'Pin'), native, ['Pin'])
        self.tree.items = [item for item in self.tree.items if item[0] != 'Pin']      # its component was deleted
        native['ownership'].pop('Pin')
        answer = self.sync(boxes('Hull/', 'Hull_Body'), native)
        self.assertEqual(answer['deleted'], ['Pivots'])
        self.assertEqual(self.tree.names(), ['Hull', 'Hull_Body', 'Folder1___EndTag___'])

    def test_an_edit_that_rebuilds_keeps_the_list_of_its_folders(self):
        # Measured live: the record of a rebuilt part lost it, so the next sync did not know the dropped folder.
        from solidworks_mcp.automation.shape_reconcile import carried
        old = {'document': 'p', 'program_hash': 'h', 'folders': [{'name': 'Lamps', 'parent': None, 'components': []}]}
        self.assertEqual(carried(old, {'components': {}}), {**old, 'components': {}})
        self.assertEqual(carried({'document': 'p', 'program_hash': 'h'}, {}), {'document': 'p', 'program_hash': 'h'})

    def test_an_empty_folder_of_an_older_edit_is_named(self):
        self.tree = Tree([('Hull', FOLDER), ('Hull_Body', 'Sweep'), ('Folder1___EndTag___', FOLDER),
                          ('Level channels', FOLDER), ('Folder1___EndTag___0', FOLDER)])
        answer = self.sync(boxes('Hull/', 'Hull_Body'), self.native(['Hull_Body'], ['Hull']))
        self.assertEqual(answer['empty_folders']['folders'], ['Level channels'])
        self.assertIn('Level channels', self.tree.names())

    def test_a_folder_takes_in_what_was_built_at_the_end_of_the_tree(self):
        # A tree that is not in program order: the edit built Wheel_R at the end, behind the lamp.
        self.tree = Tree([('Wheels', FOLDER), ('Wheel_L', 'Sweep'), ('Folder1___EndTag___', FOLDER),
                          ('Lamp', 'Sweep'), ('Wheel_R', 'Sweep')])
        program = boxes('Wheels/', 'Wheel_L', 'Wheel_R', 'Lamps/', 'Lamp')
        native = self.native(['Wheel_L', 'Wheel_R', 'Lamp'], ['Wheels'])
        answer = self.sync(program, native)
        self.assertEqual((answer['kept'], answer['grown']), (['Wheels'], ['Wheels']))
        self.assertNotIn('warnings', answer)
        self.assertEqual(self.tree.names()[:4], ['Wheels', 'Wheel_L', 'Wheel_R', 'Folder1___EndTag___'])
        # SolidWorks refuses the move: the folder stays with what it holds, the answer names what is outside.
        self.tree = Tree([('Wheels', FOLDER), ('Wheel_L', 'Sweep'), ('Folder1___EndTag___', FOLDER),
                          ('Lamp', 'Sweep'), ('Wheel_R', 'Sweep')])
        self.tree.immovable = {'Wheel_R'}
        answer = self.sync(program, self.native(['Wheel_L', 'Wheel_R', 'Lamp'], ['Wheels']))
        self.assertEqual([(item['code'], item['outside']) for item in answer['warnings']],
                         [('FOLDER_INCOMPLETE', ['Wheel_R'])])
        self.assertEqual(self.tree.names()[:3], ['Wheels', 'Wheel_L', 'Folder1___EndTag___'])

    def test_a_folder_is_selected_in_one_call(self):
        # 63 ms per Select2 with the tree on, a minute for the features of a large body.
        names = [f'B{n:03d}' for n in range(60)]
        self.tree = Tree([(name, 'Sweep') for name in names])
        answer = self.sync(boxes('Hull/', *names[:40], 'Roof/', *names[40:]), self.native(names))
        self.assertEqual(answer['made'], ['Hull', 'Roof'])
        self.assertEqual((self.tree.multi_selections, self.tree.single_selections), (2, 0))
        self.assertEqual(self.tree.names().index('Roof'), 42)

    def test_one_by_one_when_solidworks_selects_fewer(self):
        self.tree = Tree([('A', 'Sweep'), ('B', 'Sweep')])
        self.tree.multi_select = False
        answer = self.sync(boxes('Hull/', 'A', 'B'), self.native(['A', 'B']))
        self.assertEqual(answer['made'], ['Hull'])
        self.assertEqual(self.tree.single_selections, 2)

    def test_nested_folders_of_one_sync(self):
        self.tree = Tree([(name, 'Sweep') for name in ('Hub', 'FL', 'FR', 'Lamp')])
        program = boxes('Wheels/', 'Hub', 'Wheels/Front/', 'FL', 'FR', 'Lamps/', 'Lamp')
        answer = self.sync(program, self.native(['Hub', 'FL', 'FR', 'Lamp']))
        self.assertEqual(answer['made'], ['Wheels', 'Lamps', 'Front'])
        self.assertNotIn('warnings', answer)
        found = spans(self.tree.entries())
        self.assertEqual(found['Front']['contents'], ['FL', 'FR'])
        self.assertTrue(found['Wheels']['start'] < found['Front']['start'] < found['Front']['end']
                        < found['Wheels']['end'] < found['Lamps']['start'])

    def test_wrong_contents_are_read_back(self):
        # The walk after the folders: a component of the piece is not in it (SolidWorks took fewer entries).
        self.tree = Tree([('A', 'Sweep'), ('B', 'Sweep')])
        real = self.tree.folder

        def cut_short(kind):
            self.tree.selection = self.tree.selection[:1]
            return real(kind)
        self.tree.FeatureManager.InsertFeatureTreeFolder2 = cut_short
        answer = self.sync(boxes('Hull/', 'A', 'B'), self.native(['A', 'B']))
        self.assertEqual([(item['code'], item['missing']) for item in answer['warnings']],
                         [('FOLDER_CONTENTS_DIFFER', ['B'])])


class DeleteTogetherTests(TreeCase):
    """SolidWorks rebuilds the part after every deletion; 17 one by one took 74 s of an edit."""

    def setUp(self):
        super().setUp()
        self.tree = Tree([(name, 'Boss') for name in ('A', 'B', 'C', 'D')])
        self.automation = SimpleNamespace(_find_feature=lambda doc, name: doc.feature(name))

    def deleted(self, *names):
        return tree_edits.delete_together(self.automation, self.tree, list(names), self.tree.names())

    def test_one_call_for_all_with_the_bar_before_the_first(self):
        self.assertEqual(self.deleted('D', 'B', 'gone', 'B'), [])
        self.assertEqual(self.tree.names(), ['A', 'C'])
        self.assertEqual(self.tree.calls, [('rollback', 3, 'B'), ('delete', ['B', 'D']), ('rollback', 1, '')])
        self.assertEqual((self.tree.bar, self.tree.selection), (None, []))

    def test_a_sketch_that_stays_behind_its_feature_goes_in_the_second_pass(self):
        whole = self.tree.delete

        def keeps_sketch(option):
            if len(self.tree.selection) > 1:
                self.tree.selection.remove('C')             # absorbed by D: a sketch of its own now
            return whole(option)
        with patch.object(self.tree.Extension, 'DeleteSelection2', side_effect=keeps_sketch):
            self.assertEqual(self.deleted('D', 'C'), [])
        self.assertEqual([call[1] for call in self.tree.calls if call[0] == 'delete'], [['D'], ['C']])

    def test_one_alone_needs_no_bar(self):
        self.assertEqual(self.deleted('D'), [])
        self.assertEqual(self.tree.calls, [('delete', ['D'])])

    def test_a_refused_bar_deletes_without_it(self):
        with patch.object(self.tree.FeatureManager, 'EditRollback', return_value=False):
            self.assertEqual(self.deleted('D', 'C'), [])
        with patch.object(self.tree.FeatureManager, 'EditRollback', side_effect=lambda code, name: code == 3):
            with self.assertRaises(ProgramError) as caught:
                self.deleted('A', 'B')                      # moved, and it does not go back
        self.assertEqual(caught.exception.code, 'NATIVE_DELETE_FAILED')

    def test_what_stays_is_named(self):
        with patch.object(self.tree.Extension, 'DeleteSelection2', return_value=False):
            self.assertEqual(self.deleted('D', 'C'), ['D', 'C'])
        self.assertEqual((len(self.tree.names()), self.tree.bar), (4, None))


class FolderNameTests(unittest.TestCase):
    INVENTORY = {'Origin': 'OriginProfileFeature', 'Bolt': 'Fillet', 'A': 'Sweep', 'A_Path1': '3DProfileFeature',
                 'Old': FOLDER}
    OWNERSHIP = {'A': {'features': ['A'], 'support': ['A_Path1']}}

    def test_a_name_a_feature_has_is_refused_before_the_build(self):
        with self.assertRaises(ProgramError) as caught:
            tree_edits.refuse_folder_conflicts(boxes('A'), boxes('bolt/', 'A'), self.INVENTORY, self.OWNERSHIP)
        self.assertEqual(caught.exception.code, 'FOLDER_NAME_TAKEN')
        self.assertEqual(caught.exception.details['conflicts'], [{'folder': 'bolt', 'feature': 'Bolt', 'type': 'Fillet'}])
        self.assertIn('nothing was changed', str(caught.exception))

    def test_a_support_feature_of_a_component_counts_until_the_component_goes(self):
        conflicts = tree_edits.new_folder_conflicts
        self.assertEqual(conflicts(boxes('A'), boxes('A_Path1/', 'A'), self.INVENTORY, self.OWNERSHIP),
                         [{'folder': 'A_Path1', 'feature': 'A_Path1', 'type': '3DProfileFeature', 'component': 'A'}])
        self.assertEqual(conflicts(boxes('A'), boxes('A_Path1/', 'B'), self.INVENTORY, self.OWNERSHIP, ['A']), [])

    def test_only_folders_the_edit_brings_are_checked(self):
        # A folder in the tree is no conflict, and an old conflict does not stop an unrelated edit.
        conflicts = tree_edits.new_folder_conflicts
        self.assertEqual(conflicts(boxes('A'), boxes('Old/', 'A'), self.INVENTORY, self.OWNERSHIP), [])
        reads = []
        self.assertEqual(conflicts(boxes('Bolt/', 'A'), boxes('Bolt/', 'A', 'B'), lambda: reads.append(1) or {},
                                   self.OWNERSHIP), [])
        self.assertEqual(reads, [], 'the tree is read only when the edit brings a folder')


class FirstBodyTests(TreeCase):
    """FeatureExtrusion3 answers None when no solid stands before the rollback bar."""
    ORDER = ['Outline', 'Plate', 'Ball']

    def setUp(self):
        super().setUp()
        self.tree = Tree([('Origin', 'OriginProfileFeature'), ('Outline', 'ProfileFeature'), ('Ball', 'Revolution')],
                         solids=['Ball'])
        modeler = SimpleNamespace(CreateBodyFromBox3=lambda array: 'box')
        self.tree.CreateFeatureFromBody3 = self.add_helper
        self.boxes, self.helper_works = [], True
        patcher = patch('solidworks_mcp.automation.com_utils.get_modeler', side_effect=lambda app: modeler)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.built = []

    def add_helper(self, body, refs, options):
        if not self.helper_works:
            return None
        self.boxes.append(body)
        return self.tree.add('Imported1', 'BaseBody', solid=True)

    def spec(self, end='blind', kind='extrude', operation='new'):
        return {'id': 'Plate', 'kind': kind, 'sketches': [],
                'freeform': {'operation': operation, 'end': {'type': end}, 'profile': 'Outline'}}

    def placer(self, spec):
        self.compiler = SimpleNamespace(ownership={'Outline': {'features': ['Outline'], 'support': []},
                                                   'Ball': {'features': ['Ball'], 'support': []}}, inserting=False)

        def build(specs, index, total):
            name = specs[index]['id']
            self.built.append((name, self.tree.bar is None))
            if specs[index]['kind'] == 'extrude' and self.refuses():
                raise ProgramError('EXTRUDE_FAILED', 'no variant built', component=name,
                                   attempts=[{'reason': 'NO_FEATURE'}, {'reason': 'NO_FEATURE'}])
            self.tree.add(name, 'Extrusion', solid=True)
            self.compiler.ownership[name] = {'features': [name], 'support': []}
        self.compiler.build_counted = build
        placer = shape_folders.InPlaceBuild(self.automation, self.tree, self.compiler, {'nodes': []}, self.ORDER)
        placer.start()
        return placer

    def refuses(self):
        return not self.tree.solid_bodies()

    def build(self, spec):
        placer = self.placer(spec)
        tree_edits.build_component(placer, self.compiler, [spec], 0, 1)
        placer.finish()
        return placer

    def test_a_solid_far_away_lets_the_extrude_build_at_its_place(self):
        placer = self.build(self.spec())
        self.assertEqual(self.tree.names(), ['Origin', 'Outline', 'Plate', 'Ball'])
        self.assertEqual((self.boxes, self.built), (['box'], [('Plate', False)]))
        self.assertEqual((placer.summary()['mode'], placer.summary()['helper_bodies']), ('in_place', 1))
        self.assertEqual(placer.model.names, self.tree.names(), 'the helper is not left in the model of the tree')

    def test_no_helper_when_a_solid_stands_before_the_bar(self):
        self.tree.items.insert(1, ['Base', 'Sweep'])
        self.tree.solids.add('Base')
        self.build(self.spec())
        self.assertEqual(self.boxes, [])

    def test_no_helper_for_other_constructors(self):
        self.build(self.spec(kind='prism'))
        self.assertEqual(self.boxes, [])

    def test_a_recipe_that_ends_in_an_extrude_gets_the_helper_too(self):
        # Found by case A2 of live_changes_acceptance.py (31.12.2026): a slot as the first solid of the part.
        spec = {**self.spec(kind='rounded_prism'), 'extrusion': {'value': 10., 'expression': '10'}}
        placer = self.build(spec)
        self.assertEqual((self.boxes, placer.summary()['helper_bodies']), (['box'], 1))
        self.assertEqual(self.tree.names(), ['Origin', 'Outline', 'Plate', 'Ball'])

    def test_which_recipes_end_in_an_extrude(self):
        from solidworks_mcp.shape_equations import plan_recipes
        code = ("model.rounded_prism('Slot', 28, 12, 10, 6)\nmodel.rounded_prism('Pad', 12, 12, 10, 6)\n"
                "model.rounded_prism('Box', 28, 12, 10, 0)\nmodel.rounded_prism('Round', 28, 12, 10, 2)\n"
                "model.prism('Prism', [(0, 0), (9, 0), (0, 9)], 5)\nmodel.tube('Rod', [(0, 0, 0), (0, 0, 30)], 4)\n"
                "model.dome('Dome', 9, 5)\n")
        found = {spec['id'] for spec in plan_recipes(run_program(code), {}) if spec.get('extrusion')}
        self.assertEqual(found, {'Slot', 'Pad'})

    def test_a_refused_extrude_is_built_at_the_end_and_moved(self):
        self.helper_works = False
        placer = self.build(self.spec('mid_plane'))
        self.assertEqual(self.built, [('Plate', False), ('Plate', True)])
        self.assertIn(('reorder', 'Plate', 'Ball', 2), self.tree.calls)
        self.assertEqual(self.tree.names(), ['Origin', 'Outline', 'Plate', 'Ball'])
        self.assertEqual((placer.mode, placer.summary()['moved_into_place']), ('in_place', ['Plate']))

    def test_an_extrude_that_does_not_move_stays_at_the_end_and_says_so(self):
        self.helper_works = False
        self.tree.immovable = {'Plate'}
        placer = self.build(self.spec())
        self.assertEqual(self.tree.names(), ['Origin', 'Outline', 'Ball', 'Plate'])
        self.assertEqual(placer.mode, 'end_of_tree')
        self.assertIn('replace=true', placer.reason)

    def test_an_end_that_depends_on_bodies_is_not_built_at_the_end(self):
        # Up to next would end at a body that comes later in the program.
        self.helper_works = False
        with self.assertRaises(ProgramError) as caught:
            self.build(self.spec('up_to_next'))
        self.assertEqual(self.built, [('Plate', False)])
        self.assertEqual(caught.exception.code, 'EXTRUDE_FAILED')

    def test_the_first_error_stands_when_it_is_refused_everywhere(self):
        with patch.object(self, 'refuses', return_value=True), self.assertRaises(ProgramError) as caught:
            self.build(self.spec())
        self.assertEqual((caught.exception.code, caught.exception.details['at_the_end_of_the_tree']),
                         ('EXTRUDE_FAILED', 'EXTRUDE_FAILED'))
        self.assertNotIn(tree_edits.HELPER, self.tree.names())

    def test_a_helper_that_stays_stops_the_edit(self):
        with patch.object(self.tree.Extension, 'DeleteSelection2', return_value=False), \
                self.assertRaises(ProgramError) as caught:
            self.build(self.spec())
        self.assertEqual(caught.exception.code, 'HELPER_BODY_LEFT')

    def test_the_failure_offers_create_with_replace(self):
        details = {'component': 'Plate', 'attempts': [{'reason': 'NO_FEATURE'}]}
        actions = recovery_actions('EXTRUDE_FAILED', 'execute_model_code',
                                   {'mode': 'edit', 'document_path': 'C:/p.SLDPRT'}, details)
        self.assertEqual(actions[1]['arguments'], {'mode': 'create', 'output_path': 'C:/p.SLDPRT', 'replace': True})
        self.assertEqual(actions[0]['arguments'], {'document_path': 'C:/p.SLDPRT', 'include_source': True})
        wrong = {**details, 'attempts': [{'reason': 'NO_FEATURE'}, {'reason': 'WRONG_SIDE'}]}
        self.assertEqual(recovery_actions('EXTRUDE_FAILED', 'execute_model_code',
                                          {'mode': 'edit', 'document_path': 'C:/p.SLDPRT'}, wrong), [])


if __name__ == '__main__':
    unittest.main()
