"""feature_index and insert_at on fake COM objects: the walk through
IDispatch.Invoke (GetFeatures and the ordinary walk as fallbacks), the index kept until GetFeatureCount changes, and
work inserted before a feature with the new features named by their ids. tree_entries (6.44.0rc5) and the server's
walks that read through it: sub-features, errors and members read during the walk, an absorbed sketch once. The
native timings (819 features) are tests/live_feature_index.py and tests/live_tree_walks.py."""
import unittest
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock, patch

from solidworks_mcp.automation import feature_index as module
from solidworks_mcp.shape_program import ProgramError


class FakeFeature:
    def __init__(self, name, kind, ident):
        self.Name, self.kind, self.ident = name, kind, ident

    def GetTypeName2(self):
        return self.kind

    def GetID(self):
        return self.ident


class FakeManager:
    def __init__(self, features):
        self.features = features
        self.calls = []
        self.bar = None
        self.next_id = 1000

    def GetFeatures(self, top_level):
        return tuple(self.features)

    def EditRollback(self, where, name):
        self.calls.append((where, name))
        self.bar = name if where == module.ROLLBACK_BEFORE else None
        return name != 'Refuse'

    def add(self, name, kind='ProfileFeature'):
        """A feature made while the bar is rolled back lands before that feature."""
        self.next_id += 1
        place = [f.Name for f in self.features].index(self.bar) if self.bar else len(self.features)
        self.features.insert(place, FakeFeature(name, kind, self.next_id))


class PyIDispatch:
    """A raw IDispatch as IDispatch.Invoke answers it (the walk takes only objects of this type name)."""
    DISPIDS = {'FirstFeature': 9, 'Name': 1, 'GetTypeName2': 103, 'GetID': 116, 'GetNextFeature': 3,
               'GetFirstSubFeature': 40, 'GetNextSubFeature': 41, 'GetErrorCode2': 104, 'IsSuppressed': 26}

    def __init__(self, name=None, kind=None, ident=None):
        self.values = {1: name, 103: kind, 116: ident, 3: None, 40: None, 41: None, 9: None, 104: (0, False),
                       26: False}
        self.lookups = self.invokes = 0
        self.typed_calls = []

    def GetIDsOfNames(self, name):
        self.lookups += 1
        return self.DISPIDS[name]

    def Invoke(self, dispid, lcid, flags, result):
        self.invokes += 1
        value = self.values[dispid]
        if isinstance(value, Exception):
            raise value
        return value

    def InvokeTypes(self, dispid, lcid, flags, result_type, arg_types, *args):
        self.typed_calls.append((dispid, result_type, arg_types))
        return self.values[dispid]


def raw_tree(spec):
    """(document double, [top-level nodes]) of [(name, type, id, [(sub name, sub type, sub id), ...])]."""
    nodes = [PyIDispatch(name, kind, ident) for name, kind, ident, _ in spec]
    for node, following in zip(nodes, nodes[1:]):
        node.values[3] = following
    for node, (_, _, _, subs) in zip(nodes, spec):
        made = [PyIDispatch(*sub) for sub in subs]
        for sub, following in zip(made, made[1:]):
            sub.values[41] = following
        node.values[40] = made[0] if made else None
        node.subs = made
    root = PyIDispatch()
    root.values[9] = nodes[0] if nodes else None
    return root, nodes


def walked_feature(name, kind, subs=(), code=0, warning=False, ident=None):
    """A feature of the fallback walk: attributes read by com_get; sub-features chained like SolidWorks does."""
    feature = SimpleNamespace(Name=name, GetTypeName2=kind, GetID=ident, GetFirstSubFeature=None,
                              GetNextSubFeature=None, GetErrorCode2=lambda: (code, warning))
    subs = list(subs)
    for sub, following in zip(subs, subs[1:]):
        sub.GetNextSubFeature = following
    feature.GetFirstSubFeature = subs[0] if subs else None
    return feature


class FeatureIndexTests(unittest.TestCase):
    def setUp(self):
        self.features = [FakeFeature('Origin', 'OriginProfileFeature', 1), FakeFeature('Boss1', 'Extrusion', 2),
                         FakeFeature('Cut1', 'ICE', 3), FakeFeature('Fillet1', 'Fillet', 4)]
        self.manager = FakeManager(self.features)
        self.doc = SimpleNamespace(FeatureManager=self.manager, GetPathName='C:\\work\\part.SLDPRT')
        self.doc.GetFeatureCount = lambda: len(self.manager.features)
        self.automation = SimpleNamespace(_get_doc_path=lambda doc: doc.GetPathName, _walk_features=None)
        module._INDEXES.clear()
        for target, value in (('_context', lambda doc=None: (self.automation, self.doc)),
                              ('read_scope', lambda automation: nullcontext())):
            patcher = patch.object(module, target, side_effect=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        for target in ('solidworks_mcp.automation.feature_health.native',):
            patcher = patch(target, side_effect=lambda obj, interface: obj)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch('solidworks_mcp.automation.rebuild_dialogs.rebuild_dialogs_suppressed',
                        side_effect=lambda automation: nullcontext())
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_invoke_walk_reads_every_feature_once(self):
        # Raw IDispatch objects: one Invoke per read with the DISPIDs looked up once on the first feature.
        root, nodes = raw_tree([('Origin', 'OriginProfileFeature', 1, []), ('Boss1', 'Extrusion', 2, []),
                                ('Cut1', 'ICE', 3, [])])
        self.doc._oleobj_ = root
        index = module.feature_index(refresh=True)
        self.assertEqual(index.method, module.INVOKE_WALK)
        self.assertEqual(index.names, ['Origin', 'Boss1', 'Cut1'])
        self.assertEqual(index.ids(), {1, 2, 3})
        self.assertEqual([node.lookups for node in nodes], [4, 0, 0])

    def test_one_call_reads_the_tree_and_the_index_is_kept(self):
        index = module.feature_index()
        self.assertEqual(index.names, ['Origin', 'Boss1', 'Cut1', 'Fillet1'])
        self.assertEqual(index.method, 'IFeatureManager.GetFeatures')
        self.assertEqual(index.position('Cut1'), 2)
        self.assertEqual(index.find(type='Extrusion'), [{'name': 'Boss1', 'type': 'Extrusion', 'id': 2, 'position': 1}])
        self.assertEqual(index.find(prefix='F')[0]['name'], 'Fillet1')
        self.assertIs(module.feature_index(), index)                 # same count: kept
        self.manager.add('Sketch9')
        self.assertTrue(index.stale())
        fresh = module.feature_index()
        self.assertIsNot(fresh, index)
        self.assertEqual(fresh.names[-1], 'Sketch9')
        with self.assertRaises(ProgramError) as missing:
            fresh.position('Nope')
        self.assertEqual(missing.exception.code, 'FEATURE_NOT_FOUND')

    def test_without_getfeatures_the_tree_is_walked(self):
        del FakeManager.GetFeatures
        try:
            self.automation._walk_features = lambda doc, include_sub=False: list(self.manager.features)
            index = module.feature_index()
        finally:
            FakeManager.GetFeatures = lambda self, top_level: tuple(self.features)
        self.assertEqual(index.method, 'GetNextFeature walk')
        self.assertEqual(len(index), 4)

    def test_work_lands_before_the_feature_and_is_named_by_id(self):
        with module.insert_at(before='Cut1') as made:
            self.manager.add('SketchA', 'ProfileFeature')
            self.manager.add('CutA', 'ICE')
        self.assertEqual(self.manager.calls, [(module.ROLLBACK_BEFORE, 'Cut1'), (module.ROLLBACK_END, '')])
        self.assertEqual(made.names, ['SketchA', 'CutA'])
        self.assertEqual([item['position'] for item in made.features], [2, 3])
        self.assertTrue(made.rolled_forward)
        self.assertEqual(set(made.timings_ms), {'rollback', 'work', 'roll_forward', 'total'})

    def test_the_bar_returns_after_an_error(self):
        with self.assertRaises(RuntimeError):
            with module.insert_at(before='Fillet1') as made:
                self.manager.add('SketchB')
                raise RuntimeError('the script failed')
        self.assertEqual(self.manager.calls[-1], (module.ROLLBACK_END, ''))
        self.assertEqual(made.names, ['SketchB'])

    def test_refusals(self):
        with self.assertRaises(ProgramError) as unknown:
            with module.insert_at(before='Nope'):
                pass
        self.assertEqual(unknown.exception.code, 'FEATURE_NOT_FOUND')
        self.manager.features.append(FakeFeature('Refuse', 'Extrusion', 77))
        with self.assertRaises(ProgramError) as refused:
            with module.insert_at(before='Refuse'):
                pass
        self.assertEqual(refused.exception.code, 'ROLLBACK_FAILED')
        self.assertEqual(self.manager.calls, [(module.ROLLBACK_BEFORE, 'Refuse')])

    def test_helpers_are_in_the_namespace_and_documented(self):
        from solidworks_mcp.automation.script_helpers import HELPERS
        from solidworks_mcp.automation.shape_service import API
        self.assertIs(HELPERS['feature_index'], module.feature_index)
        self.assertIs(HELPERS['insert_at'], module.insert_at)
        self.assertIn('feature_index()', API['python'])
        self.assertIn('insert_at(before=name)', API['python'])


class TreeEntriesTests(unittest.TestCase):
    """tree_entries (6.44.0rc5): the server's own walks of the whole tree, sub-features included."""

    def test_the_invoke_walk_lists_sub_features_under_their_feature(self):
        root, nodes = raw_tree([('Origin', 'OriginProfileFeature', 1, []), ('Sketch1', 'ProfileFeature', 2, []),
                                ('Boss1', 'Extrusion', 3, [('Sketch1', 'ProfileFeature', 2)]),
                                ('Lights', 'LightsFolder', 4, [('Ambient', 'AmbientLight', 5),
                                                               ('Directional1', 'DirectionLight', 6)])])
        automation = SimpleNamespace(_walk_features=Mock(side_effect=AssertionError('walked with ordinary reads')))
        entries = module.tree_entries(automation, SimpleNamespace(_oleobj_=root))
        self.assertEqual(entries.method, module.INVOKE_WALK)
        self.assertEqual([(entry.name, entry.type, entry.parent) for entry in entries],
                         [('Origin', 'OriginProfileFeature', None), ('Sketch1', 'ProfileFeature', None),
                          ('Boss1', 'Extrusion', None), ('Sketch1', 'ProfileFeature', 2),
                          ('Lights', 'LightsFolder', None), ('Ambient', 'AmbientLight', 4),
                          ('Directional1', 'DirectionLight', 4)])
        # Without keep no COM object outlives the walk (released inside its command scope).
        self.assertEqual({entry.feature for entry in entries}, {None})
        # Without ids no GetID is read: name, type, first sub-feature and next feature of a top-level feature.
        self.assertEqual(nodes[1].invokes, 4)
        self.assertEqual({entry.id for entry in entries}, {None})
        kept = module.tree_entries(automation, SimpleNamespace(_oleobj_=root), keep=True)
        self.assertIs(kept[3].feature, nodes[2].subs[0])
        top = module.tree_entries(automation, SimpleNamespace(_oleobj_=root), include_sub=False, ids=True)
        self.assertEqual([(entry.name, entry.id) for entry in top],
                         [('Origin', 1), ('Sketch1', 2), ('Boss1', 3), ('Lights', 4)])

    def test_without_a_com_document_the_old_walk_is_read_the_same_way(self):
        calls = []
        tree = [walked_feature('Origin', 'OriginProfileFeature'), walked_feature('Sketch1', 'ProfileFeature'),
                walked_feature('Boss1', 'Extrusion', [walked_feature('Sketch1', 'ProfileFeature')], ident=3)]

        def walk(doc, include_sub=True):
            calls.append(include_sub)
            return list(tree)
        automation = SimpleNamespace(_walk_features=walk)
        entries = module.tree_entries(automation, SimpleNamespace())
        self.assertEqual(entries.method, module.WALK)
        self.assertEqual(calls, [False])        # the top level from the walk, the sub-features read under each
        self.assertEqual([(entry.name, entry.parent) for entry in entries],
                         [('Origin', None), ('Sketch1', None), ('Boss1', None), ('Sketch1', 2)])
        self.assertEqual(module.tree_entries(automation, SimpleNamespace(), include_sub=False, ids=True)[2].id, 3)

    def test_a_disconnect_is_raised_not_walked_again(self):
        import pythoncom
        root = PyIDispatch()

        def gone(*args):
            raise pythoncom.com_error(-2147023174, 'The RPC server is unavailable.', None, None)
        root.Invoke = gone
        automation = SimpleNamespace(_walk_features=Mock(side_effect=AssertionError('walked again')))
        with self.assertRaises(pythoncom.com_error):
            module.tree_entries(automation, SimpleNamespace(_oleobj_=root))

    def test_a_walk_that_does_not_end_is_an_error_not_a_hang(self):
        root, nodes = raw_tree([('Loop', 'Extrusion', 1, [])])
        nodes[0].values[3] = nodes[0]           # GetNextFeature answers the same feature again
        automation = SimpleNamespace(_walk_features=lambda doc, include_sub=True: [])
        with patch.object(module, 'MAX_ENTRIES', 50):
            entries = module.tree_entries(automation, SimpleNamespace(_oleobj_=root))
        self.assertEqual((entries.method, list(entries)), (module.WALK, []))

    def test_errors_and_members_are_read_during_the_walk_without_a_typed_wrapper(self):
        # A typed wrapper costs a QueryInterface per feature; the raw IDispatch answers through InvokeTypes and Invoke
        # with the DISPIDs looked up once, and an absorbed sketch has its error read once.
        root, nodes = raw_tree([('Sketch1', 'ProfileFeature', 1, []),
                                ('Boss1', 'Extrusion', 2, [('Sketch1', 'ProfileFeature', 1)]),
                                ('Cut1', 'ICE', 3, [])])
        nodes[0].values[104] = (1, True)
        nodes[2].values[104] = (2, False)
        nodes[2].values[26] = True
        automation = SimpleNamespace(_walk_features=Mock(side_effect=AssertionError('walked with ordinary reads')))
        with patch.object(module, 'typed', side_effect=AssertionError('a typed wrapper')):
            entries = module.tree_entries(automation, SimpleNamespace(_oleobj_=root), errors=True,
                                          members=('IsSuppressed',))
        self.assertEqual([(entry.name, entry.error, entry.values) for entry in entries],
                         [('Sketch1', (1, True), {'IsSuppressed': False}), ('Boss1', (0, False), {'IsSuppressed': False}),
                          ('Sketch1', (1, True), {'IsSuppressed': False}), ('Cut1', (2, False), {'IsSuppressed': True})])
        self.assertEqual(nodes[2].typed_calls, [(104, *module.GET_ERROR_CODE2)])
        self.assertEqual(nodes[1].subs[0].typed_calls, [])           # the sketch again: not asked twice
        # Name, type, next, first and next sub-feature, GetErrorCode2, IsSuppressed: looked up on the first feature.
        self.assertEqual([node.lookups for node in nodes], [7, 0, 0])
        self.assertEqual([entry.name for entry in module.first_of_each(entries)], ['Sketch1', 'Boss1', 'Cut1'])

    def test_typed_takes_a_raw_idispatch(self):
        from solidworks_mcp.automation.com_utils import get_typed_module, typed
        if get_typed_module() is None:
            self.skipTest('No SolidWorks type library on this machine')
        raw = PyIDispatch('Boss1', 'Extrusion', 3)
        self.assertIs(typed(raw, 'IFeature')._oleobj_, raw)
        self.assertIsNone(typed(SimpleNamespace(), 'IFeature'))


class TreeCallersTests(unittest.TestCase):
    """The server's walks read through tree_entries: the same answers, an absorbed sketch once."""

    def setUp(self):
        self.tree = [walked_feature('Origin', 'OriginProfileFeature'),
                     walked_feature('Sketch1', 'ProfileFeature', code=1),
                     walked_feature('Boss1', 'Extrusion', [walked_feature('Sketch1', 'ProfileFeature', code=1)]),
                     walked_feature('Sketch2', 'ProfileFeature'),
                     walked_feature('Cut1', 'ICE', code=2)]
        self.automation = SimpleNamespace(_walk_features=lambda doc, include_sub=True: list(self.tree))
        self.doc = SimpleNamespace(GetSaveFlag=False, GetFeatureCount=5)

    def test_inventory_and_names(self):
        from solidworks_mcp.automation.feature_graph import all_names
        from solidworks_mcp.automation.shape_parametric import feature_inventory
        self.assertEqual(feature_inventory(self.automation, self.doc),
                         {'Origin': 'OriginProfileFeature', 'Sketch1': 'ProfileFeature', 'Boss1': 'Extrusion',
                          'Sketch2': 'ProfileFeature', 'Cut1': 'ICE'})
        self.assertEqual(all_names(self.automation, self.doc), ['Origin', 'Sketch1', 'Boss1', 'Sketch2', 'Cut1'])

    def test_feature_errors_name_an_absorbed_sketch_once(self):
        from solidworks_mcp.automation import delivery_check, feature_health, shape_parametric
        issues = delivery_check.feature_issues(self.automation, self.doc)
        self.assertEqual(issues, [{'feature': 'Sketch1', 'code': 1, 'warning': False},
                                  {'feature': 'Cut1', 'code': 2, 'warning': False}])
        failures = shape_parametric.rebuild_failures(self.automation, self.doc)
        self.assertEqual([(item['feature'], item['type']) for item in failures],
                         [('Sketch1', 'ProfileFeature'), ('Cut1', 'ICE')])
        self.assertEqual(len(shape_parametric.rebuild_failures(self.automation, self.doc, limit=1)), 1)
        found = feature_health.whats_wrong(self.automation, self.doc)     # no Extension: every feature is asked
        self.assertEqual([(item['feature'], item['type']) for item in found],
                         [('Sketch1', 'ProfileFeature'), ('Cut1', 'ICE')])

    def test_the_rolled_back_check_reads_the_last_feature_only(self):
        from solidworks_mcp.automation import feature_graph
        last = SimpleNamespace(IsRolledBack=lambda: True)
        doc = SimpleNamespace(FeatureByPositionReverse=lambda position: last if position == 0 else None)
        walking = SimpleNamespace(_walk_features=Mock(side_effect=AssertionError('walked')))
        with patch.object(feature_graph, 'native', side_effect=lambda obj, name: obj):
            self.assertTrue(feature_graph.tree_rolled_back(walking, doc))
            # Without FeatureByPositionReverse the last feature of the walk.
            self.tree[-1].IsRolledBack = lambda: False
            self.assertFalse(feature_graph.tree_rolled_back(self.automation, SimpleNamespace()))
            self.tree[-1].IsRolledBack = lambda: True
            self.assertTrue(feature_graph.tree_rolled_back(self.automation, SimpleNamespace()))

    def test_health_reads_an_absorbed_sketch_once_and_scopes_it_with_its_feature(self):
        from solidworks_mcp.automation import feature_health
        problems = [{'feature': 'Sketch1', 'code': 1, 'warning': False}, {'feature': 'Cut1', 'code': 2, 'warning': False}]
        counted = []
        with patch.object(feature_health, 'whats_wrong', return_value=problems), \
                patch.object(feature_health, 'body_names', return_value=['Body']), \
                patch.object(feature_health, 'dangling_relations',
                             side_effect=lambda sketch: counted.append(sketch.Name) or (2 if sketch.Name == 'Sketch1' else 0)):
            report = feature_health.feature_health(self.automation, self.doc, sketch_relations=True)
            scoped = feature_health.feature_health(self.automation, self.doc, scope={'names': ['Boss1']})
        self.assertEqual(counted, ['Sketch1', 'Sketch2'])
        self.assertEqual(report['missing_refs'], [{'feature': 'Sketch1', 'kind': 'dangling_relations', 'count': 2}])
        self.assertEqual([item['feature'] for item in scoped['errors']], ['Sketch1'])
        self.assertEqual(scoped['scope'], {'features': 1})

    def test_legacy_sketch_lookups(self):
        from solidworks_mcp.automation.features import FeatureOperations
        from solidworks_mcp.automation.parametric import ParametricSketchOperations
        from solidworks_mcp.automation.transactions import TransactionOperations
        self.assertEqual(FeatureOperations._find_last_sketch(self.automation, self.doc), 'Sketch2')
        info = FeatureOperations._get_sketch_info(self.automation, SimpleNamespace())
        self.assertEqual((info['feature_count'], info['sketch_count'], info['sketch_names']),
                         (5, 2, ['Sketch1', 'Sketch2']))
        sketches = ParametricSketchOperations.__new__(ParametricSketchOperations)
        sketches._walk_features = self.automation._walk_features      # no _find_feature: the walk keeps objects
        self.assertIs(sketches._find_new_sketch_feature(self.doc, {'Origin', 'Sketch1'}), self.tree[3])
        self.assertIsNone(sketches._find_sketch_feature(self.doc, 'Nope'))
        self.assertEqual(sketches._snapshot_feature_names_parametric(self.doc),
                         {'Origin', 'Sketch1', 'Boss1', 'Sketch2', 'Cut1'})
        self.assertEqual([(name, kind) for name, kind, _ in TransactionOperations._walk_features_tx(self.automation,
                                                                                                     self.doc)],
                         [('Origin', 'OriginProfileFeature'), ('Sketch1', 'ProfileFeature'), ('Boss1', 'Extrusion'),
                          ('Sketch2', 'ProfileFeature'), ('Cut1', 'ICE')])


if __name__ == '__main__':
    unittest.main()
