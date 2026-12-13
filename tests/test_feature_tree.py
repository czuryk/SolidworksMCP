"""Tree operations of execute_python (build_helpers) and the expert commands
suppress_features, set_sketch_plane, group_features, reorder_feature and rollback_to (feature_tree)."""
import contextlib
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from solidworks_mcp.automation import SolidWorksAutomation
from solidworks_mcp.automation import build_helpers as build
from solidworks_mcp.automation import feature_tree as tree


class Feature:
    def __init__(self, world, name, kind):
        self.world, self._name, self.kind = world, name, kind

    @property
    def Name(self):
        return self._name

    @Name.setter
    def Name(self, value):
        # A renamed folder keeps its end tag (read on SW2026: GroupA ... Folder1___EndTag___).
        for item in self.world.items:
            if item[0] == self._name:
                item[0] = value
        if self._name in self.world.end_tags:
            self.world.end_tags[value] = self.world.end_tags.pop(self._name)
        self._name = value

    def GetTypeName2(self):
        return self.kind

    def Select2(self, append, mark):
        if not append:
            self.world.selection.clear()
        self.world.selection.append(self.Name)
        return self.Name not in self.world.unselectable

    def GetParents(self):
        return [self.world.feature(name) for name in self.world.parents.get(self.Name, [])]

    def GetSpecificFeature2(self):
        return SimpleNamespace(GetFeatures=lambda: [self.world.feature(name) for name in self.world.members(self.Name)])


class World:
    """A feature tree [(name, type, owner)]: suppression with dependents, ReorderFeature, folders, sketch planes."""

    def __init__(self, items, dependents=None):
        self.items = [list(item) for item in items]
        self.dependents = dependents or {}
        self.off, self.selection, self.refuse, self.unselectable = set(), [], set(), set()
        self.parents, self.calls, self.folders, self.stuck = {}, [], 0, set()
        self.end_tags = {name: name + '___EndTag___' for name, kind, _ in self.items
                         if kind == 'FtrFolder' and not name.endswith('___EndTag___')}

    # -- the walk of feature_index
    def entries(self, automation, doc, members=(), include_sub=False):
        found = []
        for name, kind, owner in self.items:
            found.append(SimpleNamespace(name=name, type=kind, parent=None, values={'IsSuppressed': name in self.off}))
            if include_sub:
                top = len(found) - 1
                for sub, sub_kind, sub_owner in self.items:
                    if sub_owner == name:
                        found.append(SimpleNamespace(name=sub, type=sub_kind, parent=top, values={}))
        return found

    def names(self):
        return [name for name, _, _ in self.items]

    def feature(self, name):
        for item_name, kind, _ in self.items:
            if item_name.lower() == str(name).lower():
                return Feature(self, item_name, kind)
        return None

    def members(self, folder):
        names = self.names()
        start, stop = names.index(folder), names.index(self.end_tags[folder])
        return [name for name, _, owner in self.items[start + 1:stop] if owner is None and
                not name.endswith('___EndTag___')]

    # -- IModelDoc2
    def edit(self, state, dependents=False):
        self.calls.append(('suppress' if state else 'unsuppress', list(self.selection), dependents))
        for name in self.selection:
            (self.off.add if state else self.off.discard)(name)
            if state or dependents:
                for child in self.dependents.get(name, []):
                    (self.off.add if state else self.off.discard)(child)
        return True

    def move(self, name, target, where):
        self.calls.append(('reorder', name, target, where))
        if name in self.refuse:
            return False
        if name in self.stuck:
            return True             # SolidWorks answered True and moved nothing (probe p4)
        group = [item for item in self.items if item[0] == name or item[2] == name]
        rest = [item for item in self.items if item not in group]
        names = [item[0] for item in rest]
        if where == 1:
            index = len(rest)
        elif where == 4:
            index = 0
        elif where == 2:
            index = names.index(target) - len([i for i in rest if i[2] == target and names.index(i[0]) < names.index(target)])
        elif where == 3:
            index = names.index(target) + 1
        else:
            index = names.index(target) + 1
        self.items = rest[:index] + group + rest[index:]
        return True

    def insert_folder(self, kind):
        self.calls.append(('folder', list(self.selection), kind))
        names = self.names()
        chosen = sorted(names.index(name) for name in self.selection)
        if not chosen or chosen != list(range(chosen[0], chosen[0] + len(chosen))) and any(
                self.items[i][2] is None and self.items[i][0] not in self.selection
                for i in range(chosen[0], chosen[-1] + 1)):
            return None
        self.folders += 1
        label = f'Folder{self.folders}'
        self.end_tags[label] = label + '___EndTag___'
        first = chosen[0] - len([i for i in self.items if i[2] == self.items[chosen[0]][0]])
        self.items.insert(chosen[-1] + 1, [label + '___EndTag___', 'FtrFolder', None])
        self.items.insert(first, [label, 'FtrFolder', None])
        return Feature(self, label, 'FtrFolder')


class TreeCase(unittest.TestCase):
    def world(self, items, dependents=None):
        world = World(items, dependents)
        doc = SimpleNamespace(
            GetType=lambda: 1, FeatureByName=world.feature, ClearSelection2=lambda flag: world.selection.clear(),
            EditSuppress2=lambda: world.edit(True), EditUnsuppress2=lambda: world.edit(False),
            EditUnsuppressDependent2=lambda: world.edit(False, True),
            Extension=SimpleNamespace(ReorderFeature=world.move,
                                      ChangeSketchPlane=lambda opt, names: world.calls.append(
                                          ('plane', list(world.selection))) or True),
            FeatureManager=SimpleNamespace(InsertFeatureTreeFolder2=world.insert_folder,
                                           EditRollback=lambda where, name: world.calls.append(
                                               ('rollback', where, name)) or True))
        automation = SimpleNamespace(_get_doc_path=lambda d: 'C:/parts/p.SLDPRT', _get_doc_title=lambda d: 'p')
        self.states = []
        stack = [patch.object(build, '_context', side_effect=lambda d=None: (automation, doc)),
                 patch.object(build, 'typed', side_effect=lambda obj, name: obj),
                 patch.object(build, 'native', side_effect=lambda obj, name: obj),
                 patch.object(build, 'error_code', return_value=(0, False)),
                 patch.object(build, '_tree', side_effect=world.entries),
                 patch.object(build, '_body_states', side_effect=lambda a, d: self.states.pop(0) if self.states
                              else {})]
        for item in stack:
            item.start()
            self.addCleanup(item.stop)
        build._GONE_WITH_SUPPRESSION.clear()
        return world, doc


def state(volume, faces=6, box=(0, 0, 0, 10, 10, 10)):
    return {'volume_mm3': volume, 'faces': faces, 'box': list(box)}


class SuppressTests(TreeCase):
    ITEMS = [('SK_A', 'ProfileFeature', 'BossA'), ('BossA', 'Extrusion', None), ('SK_C', 'ProfileFeature', 'CutA'),
             ('CutA', 'Cut', None), ('E1', 'Extrusion', None)]

    def test_one_call_for_every_feature_and_the_dependents_named(self):
        world, _ = self.world(self.ITEMS, dependents={'BossA': ['CutA']})
        self.states = [{'BlockA': state(15600.), 'Pad': state(500.)}, {'Pad': state(500.)}]
        answer = build.suppress(['BossA', 'E1', 'Nope'])
        self.assertEqual(world.calls, [('suppress', ['BossA', 'E1'], False)])
        self.assertEqual((answer['changed'], answer['also_changed'], answer['not_found']),
                         (['BossA', 'E1'], ['CutA'], ['Nope']))
        self.assertFalse(answer['ok'])
        self.assertEqual(answer['bodies'], {'removed': ['BlockA']})

    def test_a_feature_already_in_the_state_is_left_alone(self):
        world, _ = self.world(self.ITEMS)
        world.off.add('E1')
        answer = build.suppress(['E1'])
        self.assertEqual((answer['ok'], answer['unchanged'], world.calls), (True, ['E1'], []))

    def test_a_body_back_from_a_suppression_gets_its_name(self):
        # Measured on SW2026: BlockA suppressed with BossA came back as CutA (named after the last feature).
        world, _ = self.world(self.ITEMS, dependents={'BossA': ['CutA']})
        self.states = [{'BlockA': state(15600., 11)}, {}]
        build.suppress(['BossA'])
        self.states = [{}, {'CutA': state(15600., 11)}]
        with patch.object(build, 'rename_body', side_effect=lambda body, name, doc=None: {'name': name}) as rename:
            answer = build.suppress(['BossA'], state=False, dependents=True)
        self.assertEqual(world.calls[-1], ('unsuppress', ['BossA'], True))
        self.assertEqual(answer['names_kept'], [{'from': 'CutA', 'to': 'BlockA'}])
        self.assertEqual(rename.call_args.args[:2], ('CutA', 'BlockA'))
        self.assertEqual(answer['also_changed'], ['CutA'])


class NameTests(unittest.TestCase):
    def test_names_given_back_by_geometry(self):
        with patch.object(build, 'rename_body', side_effect=lambda body, name, doc=None: {'name': name}):
            renamed = build.restore_body_names({'BlockA': state(1.), 'BlockB': state(2.)},
                                               {'CutA': state(1.), 'BlockB': state(2.)})
            self.assertEqual(renamed, [{'from': 'CutA', 'to': 'BlockA'}])
            remembered = build.restore_body_names({}, {'BossA': state(16000.)}, {'BlockA': state(15600., 11)})
            self.assertEqual(remembered, [{'from': 'BossA', 'to': 'BlockA'}])
            self.assertEqual(build.restore_body_names({'A': state(1.)}, {'A': state(1.)}), [])


class ReorderTests(TreeCase):
    ITEMS = [('S1', 'ProfileFeature', 'E1'), ('E1', 'Extrusion', None), ('S2', 'ProfileFeature', 'E2'),
             ('E2', 'Extrusion', None), ('F1', 'FtrFolder', None), ('F1___EndTag___', 'FtrFolder', None)]

    def test_a_move_with_names_and_its_positions(self):
        world, _ = self.world(self.ITEMS)
        answer = build.reorder_feature('E2', 'E1', 'before')
        self.assertEqual(world.calls, [('reorder', 'E2', 'E1', 2)])
        self.assertTrue(answer['ok'], answer)
        self.assertEqual(answer['position'], [3, 1])
        self.assertEqual(world.names()[:4], ['S2', 'E2', 'S1', 'E1'])

    def test_a_refused_move_and_a_move_that_moved_nothing(self):
        world, _ = self.world(self.ITEMS)
        world.refuse.add('E2')
        self.assertEqual(build.reorder_feature('E2', 'E1', 'before')['reason'], 'REFUSED')
        world.refuse.clear()
        world.stuck.add('E2')
        self.assertEqual(build.reorder_feature('E2', '', 'end')['reason'], 'NOT_MOVED')

    def test_a_folder_target_must_be_a_folder(self):
        world, _ = self.world(self.ITEMS)
        self.assertEqual(build.reorder_feature('E1', 'E2', 'folder')['reason'], 'NOT_A_FOLDER')
        self.assertTrue(build.reorder_feature('E1', 'F1', 'folder')['ok'])
        self.assertEqual(world.members('F1'), ['E1'])
        with self.assertRaises(ValueError):
            build.reorder_feature('E1', None, 'before')
        with self.assertRaises(ValueError):
            build.reorder_feature('E1', 'E2', 'sideways')
        self.assertEqual(build.reorder_feature('Nope', 'E2')['not_found'], ['Nope'])


class GroupTests(TreeCase):
    ITEMS = [('S1', 'ProfileFeature', 'E1'), ('E1', 'Extrusion', None), ('S2', 'ProfileFeature', 'E2'),
             ('E2', 'Extrusion', None), ('S3', 'ProfileFeature', 'E3'), ('E3', 'Extrusion', None),
             ('S4', 'ProfileFeature', 'E4'), ('E4', 'Extrusion', None)]

    def test_features_that_follow_one_another_get_one_folder(self):
        world, _ = self.world(self.ITEMS)
        answer = build.group_features(['E2', 'S3', 'E3'], 'Pads')
        self.assertTrue(answer['ok'], answer)
        self.assertEqual(world.calls[0], ('folder', ['E2', 'E3'], 2))
        self.assertEqual((answer['folder'], answer['created'], answer['moved']), ('Pads', True, []))
        self.assertEqual(answer['members'], ['E2', 'E3'])

    def test_others_are_moved_in_keeping_their_order(self):
        world, _ = self.world(self.ITEMS)
        answer = build.group_features(['E1', 'E3', 'E4'], 'Pads')
        self.assertTrue(answer['ok'], answer)
        self.assertEqual(world.calls[0], ('folder', ['E1'], 2))
        self.assertEqual(world.calls[1:], [('reorder', 'E3', 'E1', 3), ('reorder', 'E4', 'E3', 3)])
        self.assertEqual(answer['members'], ['E1', 'E3', 'E4'])
        self.assertEqual(answer['moved'], ['E3', 'E4'])

    def test_a_refused_move_is_named(self):
        world, _ = self.world(self.ITEMS)
        world.refuse.add('E4')
        answer = build.group_features(['E1', 'E4'], 'Pads')
        self.assertFalse(answer['ok'])
        self.assertEqual((answer['reason'], answer['not_moved']), ('NOT_ALL_GROUPED', [{'feature': 'E4',
                                                                                       'reason': 'REFUSED'}]))
        self.assertTrue(answer['part_changed'])

    def test_an_existing_folder_is_filled_and_a_feature_name_refused(self):
        world, _ = self.world(self.ITEMS + [('Pads', 'FtrFolder', None), ('Pads___EndTag___', 'FtrFolder', None)])
        answer = build.group_features(['E2'], 'Pads')
        self.assertEqual((answer['ok'], answer['created']), (True, False))
        self.assertEqual(world.calls, [('reorder', 'E2', 'Pads', 5)])
        self.assertEqual(build.group_features(['E1'], 'E3')['reason'], 'NAME_TAKEN')
        self.assertEqual(build.group_features(['Nope'], 'X')['not_found'], ['Nope'])


class SketchPlaneTests(TreeCase):
    def test_the_previous_plane_is_named(self):
        world, _ = self.world([('PL_TMP', 'RefPlane', None), ('PL_COPY', 'RefPlane', None),
                               ('SK_B', 'ProfileFeature', 'BossB'), ('BossB', 'Extrusion', None)])
        world.parents['SK_B'] = ['PL_TMP']
        answer = build.set_sketch_plane('SK_B', 'PL_COPY')
        self.assertTrue(answer['ok'], answer)
        self.assertEqual((answer['previous'], answer['plane']), (['PL_TMP'], 'PL_COPY'))
        self.assertEqual(world.calls, [('plane', ['SK_B', 'PL_COPY'])])
        self.assertEqual(build.set_sketch_plane('SK_B', 'Nope')['not_found'], ['Nope'])

    def test_rollback_end(self):
        world, _ = self.world([('E1', 'Extrusion', None)])
        self.assertEqual(build.rollback_to('end'), {'ok': True, 'at': 'end'})
        self.assertEqual(build.rollback_to('E1'), {'ok': True, 'at': 'before E1'})
        self.assertEqual(world.calls, [('rollback', 1, ''), ('rollback', 3, 'E1')])


class CommandCase(unittest.TestCase):
    def run_command(self, method, helper, states, revert_states=None, checkpoint_error=None, **arguments):
        automation = SolidWorksAutomation()
        doc = SimpleNamespace(GetType=lambda: 1)
        automation.get_active_doc = lambda: (doc, None)
        automation._sw_app = SimpleNamespace(ActiveDoc=doc)
        queue = list(states)
        restored = []
        health = {'healthy': True, 'error_count': 0, 'warning_count': 0, 'new_count': 0, 'errors': [],
                  'missing_refs': []}

        def checkpoint(automation_, label=None):
            if checkpoint_error:
                raise checkpoint_error
            return {'checkpoint_id': '20261213-000000-abcdef', 'method': 'saved_native_bytes', 'elapsed_ms': 5}
        server = SimpleNamespace(_tree_state=lambda: ('p', 1), _tree_changes=lambda a, b: {'features': {}})
        stack = [patch.object(tree, '_server', return_value=server),
                 patch.object(tree, '_states', side_effect=lambda a, d: queue.pop(0)),
                 patch('solidworks_mcp.automation.feature_health.seed_problems', return_value=True),
                 patch('solidworks_mcp.automation.feature_health.feature_health', return_value=dict(health)),
                 patch('solidworks_mcp.automation.checkpoints.make_checkpoint', side_effect=checkpoint),
                 patch('solidworks_mcp.automation.feature_graph.restore_after',
                       side_effect=lambda a, cid: restored.append(cid) or True),
                 patch('solidworks_mcp.automation.rebuild_dialogs.rebuild_dialogs_suppressed',
                       side_effect=lambda a: contextlib.nullcontext()),
                 patch('solidworks_mcp.automation.build_helpers.restore_body_names', return_value=[])]
        stack += [patch(f'solidworks_mcp.automation.build_helpers.{name}', side_effect=function)
                  for name, function in helper.items()]
        with contextlib.ExitStack() as exits:
            for item in stack:
                exits.enter_context(item)
            result = getattr(automation, method)(**arguments)
        return result, restored


A = {'BlockA': state(15600., 11, (-20, 0, -20, 20, 10, 20))}
UP = {'BlockA': state(15600., 12, (-20, 5, -20, 20, 15, 20))}


class CommandTests(CommandCase):
    def test_suppress_features_answers_with_bodies_health_and_undo(self):
        helper = {'suppress': lambda names, state=True, doc=None, dependents=False: {
            'ok': True, 'state': 'suppressed', 'changed': names, 'unchanged': [], 'also_changed': ['CutA'],
            'not_found': [], 'failed': [], 'part_changed': True}}
        result, _ = self.run_command('suppress_features', helper, [A, {}], names=['BossA'])
        self.assertTrue(result['success'], result)
        data = result['data']
        self.assertEqual(data['bodies'], {'removed': ['BlockA']})
        self.assertEqual(data['undo']['arguments']['name'], 'restore_checkpoint')
        self.assertEqual(data['checkpoint']['checkpoint_id'], '20261213-000000-abcdef')
        self.assertIn('Suppressed 1 feature(s) and 1 dependent(s)', result['message'])
        self.assertTrue(data['health']['healthy'])

    def test_a_sketch_plane_that_moves_a_body_is_put_back(self):
        calls = []

        def change(sketch, plane, doc=None):
            calls.append(plane)
            return {'ok': True, 'sketch': sketch, 'changed': True, 'plane': plane, 'previous': ['PL_COPY'],
                    'error_code': 0, 'part_changed': True}
        result, restored = self.run_command('set_sketch_plane', {'set_sketch_plane': change}, [A, UP, A],
                                            sketch='SK_A', plane='PL_UP')
        self.assertFalse(result['success'])
        self.assertEqual(result['data']['error']['code'], 'GEOMETRY_CHANGED')
        data = result['data']
        self.assertEqual((data['reverted'], data['part_changed'], restored), ('the sketch is on PL_COPY again', False,
                                                                             []))
        self.assertEqual(calls, ['PL_UP', 'PL_COPY'])
        self.assertEqual(data['geometry_changed']['changed'][0]['box_shift_mm'], 5.0)
        # Put back by the previous plane, not from the checkpoint.
        self.assertIsNone(data['error']['document_restored'])

    def test_without_a_previous_plane_the_checkpoint_puts_it_back(self):
        def change(sketch, plane, doc=None):
            return {'ok': True, 'sketch': sketch, 'changed': True, 'plane': plane, 'previous': [], 'error_code': 0,
                    'part_changed': True}
        result, restored = self.run_command('set_sketch_plane', {'set_sketch_plane': change}, [A, UP],
                                            sketch='SK_B', plane='PL_UP')
        self.assertEqual(result['data']['error']['code'], 'GEOMETRY_CHANGED')
        self.assertEqual((restored, result['data']['document_restored']), (['20261213-000000-abcdef'], True))
        # The error envelope says so too (through MCP on 6.46.0rc19 it read null).
        self.assertIs(result['data']['error']['document_restored'], True)

    def test_keep_geometry_false_keeps_the_move(self):
        def change(sketch, plane, doc=None):
            return {'ok': True, 'sketch': sketch, 'changed': True, 'plane': plane, 'previous': ['PL_COPY'],
                    'error_code': 0, 'part_changed': True}
        result, _ = self.run_command('set_sketch_plane', {'set_sketch_plane': change}, [A, UP], sketch='SK_A',
                                     plane='PL_UP', keep_geometry=False)
        self.assertTrue(result['success'], result)
        self.assertEqual(result['data']['bodies']['changed'][0]['body'], 'BlockA')

    def test_rollback_undo_is_the_bar_back_at_the_end(self):
        result, _ = self.run_command('rollback_to', {'rollback_to': lambda before=None, doc=None: {
            'ok': True, 'at': 'before CutA'}}, [A, {'BlockA': state(16000.)}], feature='CutA')
        self.assertTrue(result['success'], result)
        self.assertEqual(result['data']['undo']['arguments'], {'action': 'call', 'name': 'rollback_to',
                                                               'arguments': {'feature': 'end'}})

    def test_a_refused_reorder_is_an_error_with_its_hint(self):
        result, _ = self.run_command('reorder_feature', {'reorder_feature': lambda name, target, where, doc=None: {
            'ok': False, 'reason': 'REFUSED', 'feature': name, 'where': where, 'position': [5, 5],
            'part_changed': False, 'hint': 'SolidWorks does not move a feature before one it depends on'}},
            [A, A], name='CutA', target='PL_HIGH', where='before')
        self.assertFalse(result['success'])
        self.assertEqual(result['data']['error']['code'], 'REFUSED')
        self.assertIn('does not move a feature before', result['message'])
        self.assertNotIn('undo', result['data'])

    def test_arguments_and_the_checkpoint(self):
        result, _ = self.run_command('suppress_features', {}, [], names=[])
        self.assertEqual(result['data']['error']['code'], 'INVALID_ARGUMENT')
        result, _ = self.run_command('reorder_feature', {}, [], name='E1', where='before')
        self.assertEqual(result['data']['error']['code'], 'INVALID_ARGUMENT')
        result, _ = self.run_command('suppress_features', {}, [], names=['E1'], state='off')
        self.assertEqual(result['data']['error']['code'], 'INVALID_ARGUMENT')
        from solidworks_mcp.shape_program import ProgramError
        result, _ = self.run_command('group_features', {}, [A], names=['E1'], folder='F',
                                     checkpoint_error=ProgramError('DOCUMENT_UNSAVED', 'save first'))
        self.assertEqual(result['data']['error']['code'], 'CHECKPOINT_FAILED')

    def test_a_com_failure_keeps_the_way_back(self):
        def broken(names, folder, doc=None):
            raise RuntimeError('(-2147417848, The object invoked has disconnected from its clients)')
        result, _ = self.run_command('group_features', {'group_features': broken}, [A], names=['E1'], folder='F')
        error = result['data']['error']
        self.assertEqual(error['code'], 'TREE_COMMAND_FAILED')
        self.assertEqual(error['details']['checkpoint_id'], '20261213-000000-abcdef')
        self.assertEqual(error['recommended_actions'][0]['arguments']['name'], 'restore_checkpoint')

    def test_an_assembly_is_refused(self):
        automation = SolidWorksAutomation()
        automation.get_active_doc = lambda: (SimpleNamespace(GetType=lambda: 2), None)
        result = automation.rollback_to(feature='end')
        self.assertEqual(result['data']['error']['code'], 'PART_REQUIRED')


if __name__ == '__main__':
    unittest.main()
