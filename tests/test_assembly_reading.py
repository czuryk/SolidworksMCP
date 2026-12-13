"""Reading an assembly (component records, revision, the changes of a
script, the get_model_context summary), the observe and export paths of an assembly, without SolidWorks."""
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from solidworks_mcp import server
from solidworks_mcp.automation import assembly_reading as reading
from solidworks_mcp.automation.assembly_transforms import apply, matrix16
from solidworks_mcp.automation.feature_index import TreeEntry


def component(name, path, array=None, fixed=False, suppression=2, visible=1, stamp=(10, 5, False)):
    model = SimpleNamespace(GetUpdateStamp=lambda: stamp[0], GetFeatureCount=lambda: stamp[1],
                            GetSaveFlag=lambda: stamp[2])
    return SimpleNamespace(Name2=name, GetPathName=lambda: path, ReferencedConfiguration='Default',
                           Transform2=SimpleNamespace(ArrayData=list(array or matrix16())), IsFixed=lambda: fixed,
                           GetSuppression2=lambda: suppression, Visible=visible, GetConstrainedStatus=lambda: 2,
                           GetModelDoc2=lambda: model)


class FakeAssembly:
    def __init__(self, items, mates=()):
        self.items, self.mates = items, list(mates)
        configuration = SimpleNamespace(Name='Default')
        self.ConfigurationManager = SimpleNamespace(ActiveConfiguration=configuration)

    def GetType(self):
        return 2

    def GetPathName(self):
        return r'C:\work\asm.SLDASM'

    def GetFeatureCount(self):
        return 20

    def GetComponents(self, top):
        return list(self.items)

    def FeatureByName(self, name):
        return None


TREE = [TreeEntry('block-1', 'Reference'), TreeEntry('pin-1', 'Reference'), TreeEntry('Mates', 'MateGroup'),
        TreeEntry('Coincident1', 'MateCoincident', parent=2, error=(0, False)),
        TreeEntry('Coincident2', 'MateCoincident', parent=2, error=(47, False))]


class ReadingCase(unittest.TestCase):
    def setUp(self):
        self.block = component('block-1', r'C:\parts\block.SLDPRT', fixed=True)
        self.pin = component('pin-1', r'C:\parts\pin.SLDPRT', matrix16((0, 5, 0), ('y', 30)))
        self.doc = FakeAssembly([self.pin, self.block])
        self.automation = SimpleNamespace(app=None)
        tree = patch('solidworks_mcp.automation.feature_index.tree_entries', return_value=TREE)
        tree.start()
        self.addCleanup(tree.stop)


class RecordTests(ReadingCase):
    def test_records_in_tree_order_with_placement(self):
        context = reading.assembly_context(self.automation, self.doc, full=True)
        self.assertEqual([item['name'] for item in context['components']], ['block-1', 'pin-1'])
        pin = context['components'][1]
        self.assertEqual((pin['file'], pin['at'], pin['rotate'], pin['fixed'], pin['configuration']),
                         ('pin.SLDPRT', [0.0, 5.0, 0.0], [['y', 30.0]], False, 'Default'))
        self.assertEqual(context['mates'][0], {'name': 'Coincident1', 'type': 'MateCoincident', 'components': []})
        self.assertEqual((context['mates'][1]['error'], context['mates'][1]['code_name']),
                         (47, 'swFeatureErrorMateIlldefined'))
        self.assertEqual(context['files'], ['block.SLDPRT', 'pin.SLDPRT'])
        self.assertEqual(context['component_count'], 2)

    def test_summary_flags_only_what_is_unusual(self):
        hidden = component('hidden-1', r'C:\parts\h.SLDPRT', suppression=1, visible=0)
        record = reading.component_record(hidden)
        self.assertEqual((record['suppression'], record['visible']), ('lightweight', False))
        self.assertNotIn('suppression', reading.component_record(self.pin))

    def test_the_revision_follows_placement_part_and_mates(self):
        first = reading.assembly_revision(self.automation, self.doc)
        self.assertEqual(first, reading.assembly_revision(self.automation, self.doc))
        moved = FakeAssembly([component('pin-1', r'C:\parts\pin.SLDPRT', matrix16((0, 5.001, 0), ('y', 30))),
                              self.block])
        rebuilt = FakeAssembly([component('pin-1', r'C:\parts\pin.SLDPRT', matrix16((0, 5, 0), ('y', 30)),
                                          stamp=(11, 5, False)), self.block])
        self.assertNotEqual(first, reading.assembly_revision(self.automation, moved))
        self.assertNotEqual(first, reading.assembly_revision(self.automation, rebuilt))
        with patch('solidworks_mcp.automation.feature_index.tree_entries', return_value=TREE[:4]):
            self.assertNotEqual(first, reading.assembly_revision(self.automation, self.doc))


class FileRevisionTests(ReadingCase):
    """6.46.0rc12: the update stamp of a part is saved with it, so two different edits from one saved state ended on
    the same stamp and the same assembly revision (through MCP on 6.46.0rc11); the revision now also hashes the
    content of every component file."""

    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.wheel = self.folder / 'wheel.SLDPRT'
        self.save(b'bore 4.8', 1)
        self.doc = FakeAssembly([component('wheel-1', str(self.wheel)), self.block])

    def save(self, content, second):
        # A save of SolidWorks takes longer than the step of the file clock (about 15 ms): every save its own time.
        self.wheel.write_bytes(content)
        os.utime(self.wheel, ns=(second * 10 ** 9, second * 10 ** 9))

    def test_another_content_with_the_same_stamp_is_another_revision(self):
        first = reading.assembly_revision(self.automation, self.doc)
        self.assertEqual(first, reading.assembly_revision(self.automation, self.doc))
        self.save(b'bore 5.2', 2)                           # the same update stamp, another part
        changed = reading.assembly_revision(self.automation, self.doc)
        self.assertNotEqual(first, changed)
        os.utime(self.wheel, ns=(3 * 10 ** 9, 3 * 10 ** 9))  # touched, same bytes: same content, same revision
        self.assertEqual(changed, reading.assembly_revision(self.automation, self.doc))
        self.save(b'bore 4.8', 4)                           # the content of a revert: the revision of that content
        self.assertEqual(first, reading.assembly_revision(self.automation, self.doc))

    def test_fingerprints_are_cached_and_a_missing_file_is_none(self):
        value = reading.file_fingerprint(str(self.wheel))
        with patch('builtins.open', side_effect=AssertionError('read again')):
            self.assertEqual(reading.file_fingerprint(str(self.wheel)), value)
        self.assertIsNone(reading.file_fingerprint(str(self.folder / 'gone.SLDPRT')))
        state = reading.assembly_state(self.automation, self.doc)
        self.assertEqual(sorted(Path(path).name for path, _ in state['files']), ['block.SLDPRT', 'wheel.SLDPRT'])

    def test_a_state_without_files_keeps_the_former_revision(self):
        import hashlib
        import json
        state = {'configuration': 'Default', 'feature_count': 3, 'components': {}, 'mates': []}
        former = hashlib.sha256(json.dumps({'path': 'c:\\a.sldasm', 'configuration': 'Default', 'feature_count': 3,
                                            'components': [], 'mates': []}, sort_keys=True,
                                           default=str).encode()).hexdigest()
        self.assertEqual(reading.state_revision('C:\\a.SLDASM', state), former)

    def test_a_saved_part_counts_as_changed_by_a_script(self):
        before = reading.assembly_state(self.automation, self.doc)
        self.save(b'bore 5.2', 2)
        after = reading.assembly_state(self.automation, self.doc)
        self.assertEqual(reading.assembly_changes(before, after)['parts_changed'], ['wheel.SLDPRT'])


class ChangeTests(ReadingCase):
    def state(self, *items, mates=()):
        return {'components': {item.Name2: reading.component_key(item) for item in items},
                'mates': [list(mate) for mate in mates]}

    def test_what_a_script_changed(self):
        before = self.state(self.block, self.pin, mates=[('Coincident1', 'MateCoincident', 0, False)])
        moved = component('pin-1', r'C:\parts\pin.SLDPRT', matrix16((0, -12, 0), ('y', 45)), fixed=True,
                          stamp=(12, 5, False))
        lid = component('lid-1', r'C:\parts\lid.SLDPRT')
        after = self.state(moved, lid, mates=[('Coincident1', 'MateCoincident', 46, True),
                                              ('Coincident2', 'MateCoincident', 47, False)])
        changes = reading.assembly_changes(before, after)
        self.assertEqual(changes['components_added'], ['lid-1'])
        self.assertEqual(changes['components_removed'], ['block-1'])
        self.assertEqual(changes['components_moved'], [{'component': 'pin-1', 'moved_mm': 17.0,
                                                        'turned_deg': 15.0}])
        self.assertEqual(changes['components_fixed'], ['pin-1'])
        self.assertEqual(changes['parts_changed'], ['pin.SLDPRT'])
        self.assertEqual(changes['mates_added'], ['Coincident2'])
        self.assertEqual([item['mate'] for item in changes['mates_failing']], ['Coincident1', 'Coincident2'])
        self.assertEqual(changes['components'], {'before': 2, 'after': 2})
        text = reading.changes_text(changes)
        self.assertIn('moved: pin-1 (17 mm, 15 deg)', text)
        self.assertIn('mates failing: Coincident1 (46), Coincident2 (47)', text)

    def test_nothing_changed(self):
        state = self.state(self.block, self.pin)
        self.assertEqual(reading.assembly_changes(state, state), {})

    def test_the_server_reports_components_of_a_script(self):
        before = (r'C:\work\asm.SLDASM', 20, {}, 7, ('Mates',), {}, self.state(self.block, self.pin))
        moved = component('pin-1', r'C:\parts\pin.SLDPRT', matrix16((0, -12, 0), ('y', 30)))
        after = (r'C:\work\asm.SLDASM', 20, {}, 8, ('Mates',), {}, self.state(self.block, moved))
        changes = server._tree_changes(before, after)
        self.assertEqual(changes['components_moved'][0]['component'], 'pin-1')
        self.assertNotIn('bodies', changes)
        self.assertIsNone(server._tree_changes(before, before))
        # A part keeps its body changes; older six-element states have no components.
        part = (r'C:\work\p.SLDPRT', 3, {'B': (6, (0, 0, 0, 1, 1, 1))}, 1, ('B',), {})
        self.assertIsNone(server._tree_changes(part, part))


class SummaryTests(unittest.TestCase):
    def test_compact_context_of_an_assembly(self):
        from solidworks_mcp.shape_responses import compact_context
        records = [{'name': f'p-{i}', 'file': 'p.SLDPRT', 'at': [i, 0, 0], 'rotate': [], 'fixed': False,
                    'path': 'C:/p.SLDPRT', 'configuration': 'Default', 'suppression': 'resolved', 'visible': True,
                    'constrained': 'under_defined', 'axes': []} for i in range(70)]
        records[3].update(suppression='suppressed', visible=False, constrained='over_defined')
        data = {'mcp_version': 'x', 'document': {'type': 2}, 'revision': 'r',
                'assembly': {'revision': 'r', 'component_count': 70, 'nested_components': 0, 'files': ['p.SLDPRT'],
                             'components': records, 'mates': [{'name': 'M', 'type': 'MateCoincident',
                                                                'components': ['p-0', 'p-1']}]}}
        result = compact_context(data, ['p-3', 'nope'])
        self.assertNotIn('bodies', result)
        assembly = result['assembly']
        self.assertEqual(len(assembly['components']), 64)
        self.assertEqual(assembly['components_not_listed'], 6)
        self.assertEqual(assembly['components'][0], {'name': 'p-0', 'file': 'p.SLDPRT', 'at': [0, 0, 0],
                                                     'rotate': [], 'fixed': False})
        self.assertEqual(assembly['components'][3]['suppression'], 'suppressed')
        self.assertEqual(assembly['components'][3]['constrained'], 'over_defined')
        self.assertEqual(assembly['mates'], [{'name': 'M', 'type': 'MateCoincident'}])
        self.assertEqual(assembly['component_records']['p-3']['path'], 'C:/p.SLDPRT')
        self.assertEqual(assembly['unknown_components'], ['nope'])


class TargetTests(unittest.TestCase):
    def test_observe_and_export_take_an_assembly_with_its_revision(self):
        from solidworks_mcp.automation import shape_observation
        from solidworks_mcp.shape_program import ProgramError
        automation = SimpleNamespace(app=None)
        doc = SimpleNamespace(GetType=lambda: 2, GetSaveFlag=lambda: False)
        automation.get_active_doc = lambda: (doc, None)
        automation._get_doc_path = lambda d: r'C:\work\asm.SLDASM'
        with patch.object(shape_observation, 'activate_target', return_value=False), \
                patch('solidworks_mcp.automation.assembly_reading.assembly_revision', return_value='rev-a'):
            self.assertEqual(shape_observation.require_target(automation, r'C:\work\asm.SLDASM', 'current',
                                                              assembly=True), (doc, None, 'rev-a'))
            with self.assertRaises(ProgramError) as stale:
                shape_observation.require_target(automation, r'C:\work\asm.SLDASM', 'rev-b', allow_current=False,
                                                 assembly=True)
            with self.assertRaises(ProgramError) as part_only:
                shape_observation.require_target(automation, r'C:\work\asm.SLDASM', 'rev-a')
        self.assertEqual(stale.exception.code, 'STALE_REVISION')
        self.assertEqual(stale.exception.details['current_revision'], 'rev-a')
        self.assertEqual(part_only.exception.code, 'PART_REQUIRED')


class DeliveryTests(unittest.TestCase):
    def test_part_coordinates_undo_the_component_transform(self):
        from solidworks_mcp.automation.assembly_delivery import _part_coordinates
        array = matrix16((0, -12, 0), ('y', 45))
        triangle = ((0., 0., 2.9), (0., 30., 2.9), (2.9, 0., 0.))
        placed = [tuple(tuple(apply(array, point)) for point in triangle)]
        back = _part_coordinates(placed, array)
        for got, want in zip(back[0], triangle):
            self.assertLess(max(abs(a - b) for a, b in zip(got, want)), 1e-9)

    def test_instances_of_a_step(self):
        from solidworks_mcp.automation.assembly_delivery import _leaf, step_instances
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'a.step'
            path.write_bytes(b"#903 = NEXT_ASSEMBLY_USAGE_OCCURRENCE ( 'NAUO1', ' ', ' ', #246, #523, $ ) ;\n"
                             b"#904 = NEXT_ASSEMBLY_USAGE_OCCURRENCE('NAUO2', ' ', ' ', #246, #707, $ ) ;\n")
            self.assertEqual(step_instances(path), 2)
        used = set()
        self.assertEqual([_leaf(stem, used) for stem in ('pin', 'Pin', 'a b')], ['pin', 'Pin_2', 'a_b'])


class OpenTests(unittest.TestCase):
    def test_an_assembly_opens_with_every_component_resolved(self):
        from solidworks_mcp.automation import SolidWorksAutomation
        with tempfile.TemporaryDirectory() as folder:
            for name in ('a.SLDASM', 'p.SLDPRT'):
                path = Path(folder) / name
                path.write_bytes(b'fixture')
                doc = SimpleNamespace(path=str(path))
                automation = SolidWorksAutomation()
                automation._connected = True
                app = SimpleNamespace(RevisionNumber='34.2.1', ActiveDoc=doc, OpenDoc6=Mock(return_value=doc))
                automation._sw_app = app
                with patch.object(automation, '_get_doc_path', side_effect=lambda d: d.path), \
                        patch.object(automation, '_get_doc_title', return_value=name), \
                        patch('solidworks_mcp.automation.documents.typed', side_effect=lambda obj, name: obj):
                    result = automation.open_document(str(path))
                self.assertTrue(result['success'], result)
                options = app.OpenDoc6.call_args[0][2]
                self.assertEqual(options, 1 | 64 if name.endswith('SLDASM') else 1)


if __name__ == '__main__':
    unittest.main()
