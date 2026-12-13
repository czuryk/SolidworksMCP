"""On a fake assembly, without SolidWorks: every catalog tool either works
on an active assembly or is refused with a named code, and feature_health has an assembly section."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from solidworks_mcp import server
from solidworks_mcp.automation import SolidWorksAutomation
from solidworks_mcp.automation import assembly_reading, assembly_support
from solidworks_mcp.automation import feature_health as health
from solidworks_mcp.automation.feature_index import TreeEntry


class Recorder:
    """Records the members read or called on it; any member not in members fails the test."""

    def __init__(self, name, members):
        self._name, self._members, self.calls = name, dict(members), []

    def __getattr__(self, member):
        if member.startswith('_'):
            raise AttributeError(member)
        if member not in self._members:
            raise AssertionError(f'{self._name}.{member} was used')
        value = self._members[member]
        self.calls.append(member)
        return value


def component(name, path, suppression=2, fixed=False, constrained=2):
    return SimpleNamespace(Name2=name, GetPathName=lambda: path, GetSuppression2=lambda: suppression,
                           IsFixed=lambda: fixed, GetConstrainedStatus=lambda: constrained)


def fake_assembly(components=(), mates=None):
    return Recorder('assembly', {
        'GetType': lambda: 2, 'GetTitle': lambda: 'asm1.SLDASM', 'GetPathName': lambda: r'C:\work\asm1.SLDASM',
        'GetComponents': lambda top: list(components), 'FirstFeature': lambda: None,
        'FeatureByName': lambda name: (mates or {}).get(name)})


class FakeLease:
    def acquire(self):
        return self

    def close(self):
        pass


class Classification(unittest.TestCase):
    def test_every_catalog_tool_is_classified_once(self):
        names = {tool.name for tool in server._all_tools()}
        works, own, part = assembly_support.WORKS, set(assembly_support.OWN_CODE), assembly_support.PART_ONLY
        self.assertFalse(works & own or works & part or own & part)
        self.assertEqual(sorted(names - (works | own | part)), [], 'a new tool needs a class for assemblies')
        self.assertEqual(sorted((works | own | part) - names), [], 'a class names a tool that does not exist')

    def test_support_names_the_class(self):
        self.assertEqual(assembly_support.support('create_sketch'), 'part_only')
        self.assertEqual(assembly_support.support('create_checkpoint'), 'own_code')
        self.assertEqual(assembly_support.support('get_model_context'), 'works')
        self.assertIsNone(assembly_support.support('no_such_tool'))

    def test_arguments_decide_for_zoom_to_and_image_to_sketch(self):
        self.assertFalse(assembly_support.refused('zoom_to', {'bbox': {'min': [0, 0, 0], 'max': [1, 1, 1]}}))
        self.assertTrue(assembly_support.refused('zoom_to', {'bodies': ['Pin']}))
        self.assertTrue(assembly_support.refused('zoom_to', {'feature': 'Boss1'}))
        self.assertTrue(assembly_support.refused('image_to_sketch', {}))
        self.assertFalse(assembly_support.refused('image_to_sketch', {'commit': {'mode': 'analyze_only'}}))
        self.assertFalse(assembly_support.refused('image_to_sketch', {'commit': {'mode': 'preview'}}))


class GateTests(unittest.TestCase):
    def setUp(self):
        self.doc = fake_assembly([component('block-1', r'C:\work\block.SLDPRT')])
        self.app = SimpleNamespace(ActiveDoc=self.doc, RevisionNumber='34.2.1')
        for target, member, value in ((server.sw_automation, '_sw_app', self.app),
                                      (server.sw_automation, '_connected', True)):
            patcher = patch.object(target, member, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        for patcher in (patch.object(server.sw_automation, 'ui_preflight', return_value=None),
                        patch.object(server, 'SessionLease', FakeLease),
                        patch.object(server.sw_automation, 'connect',
                                     side_effect=AssertionError('unit tests never connect'))):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_every_part_only_tool_is_refused_before_it_reads_anything(self):
        for name in sorted(assembly_support.PART_ONLY):
            with self.subTest(tool=name):
                self.doc.calls.clear()
                result = server._call_tool_direct(name, {})
                self.assertFalse(result['success'], result)
                self.assertEqual(result['error_name'], 'ASSEMBLY_NOT_SUPPORTED')
                error = result['data']['error']
                self.assertEqual(error['details']['tool'], name)
                self.assertEqual(error['details']['components'],
                                 [{'component': 'block-1', 'path': r'C:\work\block.SLDPRT'}])
                self.assertEqual(error['recommended_actions'][0]['arguments']['arguments'],
                                 {'filepath': r'C:\work\block.SLDPRT'})
                self.assertEqual(error['recommended_actions'][-1]['tool'], 'get_model_context')
                self.assertIn('asm1.SLDASM', result['message'])
                # Only the document type, its name and the component list were read.
                self.assertLessEqual(set(self.doc.calls),
                                     {'GetType', 'GetTitle', 'GetPathName', 'GetComponents', 'FirstFeature'})

    def test_tools_that_work_pass_the_gate_without_reading(self):
        for name in sorted(assembly_support.WORKS | set(assembly_support.OWN_CODE)):
            with self.subTest(tool=name):
                self.doc.calls.clear()
                self.assertIsNone(assembly_support.assembly_gate(server.sw_automation, name, {}))
                self.assertEqual(self.doc.calls, [])

    def test_a_part_passes_the_gate(self):
        self.app.ActiveDoc = SimpleNamespace(GetType=lambda: 1)
        self.assertIsNone(assembly_support.assembly_gate(server.sw_automation, 'create_sketch', {}))

    def test_no_document_and_unreadable_type_pass_the_gate(self):
        self.app.ActiveDoc = None
        self.assertIsNone(assembly_support.assembly_gate(server.sw_automation, 'list_bodies', {}))

        class Broken:
            def GetType(self):
                raise RuntimeError('RPC server unavailable')
        self.app.ActiveDoc = Broken()
        self.assertIsNone(assembly_support.assembly_gate(server.sw_automation, 'list_bodies', {}))


class OwnCodeTests(unittest.TestCase):
    def test_observation_tools_refuse_an_assembly_with_part_required(self):
        from solidworks_mcp.automation import shape_observation
        from solidworks_mcp.shape_program import ProgramError
        automation = SolidWorksAutomation()
        doc = SimpleNamespace(GetType=lambda: 2)
        with patch.object(shape_observation, 'activate_target', return_value=False), \
                patch.object(automation, 'get_active_doc', return_value=(doc, None)), \
                patch.object(automation, '_get_doc_path', return_value=r'C:\work\asm1.SLDASM'):
            with self.assertRaises(ProgramError) as caught:
                shape_observation.require_target(automation, r'C:\work\asm1.SLDASM', 'abc', allow_current=False)
        self.assertEqual(caught.exception.code, assembly_support.OWN_CODE['probe_model'])


def mate(*names):
    entities = [SimpleNamespace(ReferenceComponent=SimpleNamespace(Name2=name)) for name in names]
    specific = SimpleNamespace(GetMateEntityCount=lambda: len(entities), MateEntity=lambda index: entities[index])
    return SimpleNamespace(GetSpecificFeature2=lambda: specific)


TREE = [TreeEntry('Front Plane', 'RefPlane'), TreeEntry('lid-1', 'Reference'), TreeEntry('block-1', 'Reference'),
        TreeEntry('pin-1', 'Reference'), TreeEntry('Mates', 'MateGroup', error=(1, True)),
        TreeEntry('LidOnBlock', 'MateCoincident', parent=4, error=(46, True)),
        TreeEntry('Coincident2', 'MateCoincident', parent=4, error=(47, False)),
        TreeEntry('Distance1', 'MateDistanceDim', parent=4, error=(0, False))]


class AssemblySectionTests(unittest.TestCase):
    def setUp(self):
        self.components = [component('pin-1', __file__), component('block-1', __file__, fixed=True, constrained=3),
                           component('lid-1', __file__, constrained=4),
                           component('lid-1/screw-1', r'C:\gone\screw.SLDPRT', suppression=0)]
        self.doc = fake_assembly(self.components, {'LidOnBlock': mate('block-1', 'lid-1'),
                                                   'Coincident2': mate('block-1', 'lid-1')})
        self.automation = SolidWorksAutomation()
        self.automation._sw_app = SimpleNamespace(ActiveDoc=self.doc)
        self.automation._connected = True
        tree = patch('solidworks_mcp.automation.feature_index.tree_entries', return_value=TREE)
        tree.start()
        self.addCleanup(tree.stop)
        health.forget_problems()
        self.addCleanup(health.forget_problems)

    def test_components_in_tree_order(self):
        order, mates = assembly_reading.tree_order(self.automation, self.doc)
        self.assertEqual(order, {'lid-1': 1, 'block-1': 2, 'pin-1': 3})
        self.assertEqual([name for name, _, _ in mates], ['LidOnBlock', 'Coincident2', 'Distance1'])
        listed = assembly_reading.components(self.automation, self.doc, recursive=True)
        self.assertEqual([item.Name2 for item in listed], ['lid-1', 'lid-1/screw-1', 'block-1', 'pin-1'])

    def test_the_section_names_what_is_wrong(self):
        section = assembly_reading.assembly_health(self.automation, self.doc)
        self.assertEqual(section['components'], 3)
        self.assertEqual(section['nested_components'], 1)
        self.assertEqual(section['fixed'], ['block-1'])
        self.assertEqual(section['mates'], 3)
        self.assertEqual(section['over_defined'], ['lid-1'])
        self.assertEqual(section['suppressed'], ['lid-1/screw-1'])
        self.assertEqual(section['missing_files'], [{'component': 'lid-1/screw-1', 'path': r'C:\gone\screw.SLDPRT'}])
        self.assertEqual([(item['mate'], item['code'], item['warning'], item['components'])
                          for item in section['mates_with_errors']],
                         [('LidOnBlock', 46, True, ['block-1', 'lid-1']),
                          ('Coincident2', 47, False, ['block-1', 'lid-1'])])
        self.assertEqual(section['mates_with_errors'][1]['code_name'], 'swFeatureErrorMateIlldefined')
        self.assertFalse(section['healthy'])

    def test_feature_health_reports_the_assembly_instead_of_bodies(self):
        problems = [{'feature': 'Coincident2', 'code': 47, 'warning': False, 'type': 'MateCoincident'}]
        with patch.object(health, 'whats_wrong', return_value=problems):
            report = health.feature_health(self.automation, self.doc, bodies=True)
        self.assertNotIn('bodies', report)
        self.assertNotIn('kernel_faults', report)
        self.assertIn('kernel_check', report['assembly'])
        self.assertFalse(report['healthy'])
        self.assertIn('assembly_ms', report['timings_ms'])
        text = health.message(report)
        self.assertTrue(text.startswith('Assembly not healthy: '), text)
        self.assertIn('1 component(s) over defined (lid-1)', text)
        self.assertIn('2 mate(s) with errors (LidOnBlock, Coincident2)', text)
        brief = health.summary(report)
        self.assertEqual(brief['assembly']['over_defined'], ['lid-1'])
        self.assertEqual(brief['assembly']['missing_files'][0]['component'], 'lid-1/screw-1')

    def test_a_healthy_assembly(self):
        self.components[:] = [component('block-1', __file__, fixed=True, constrained=3)]
        with patch.object(health, 'whats_wrong', return_value=[]), \
                patch('solidworks_mcp.automation.feature_index.tree_entries', return_value=TREE[:3]):
            report = health.feature_health(self.automation, self.doc)
        self.assertTrue(report['healthy'])
        self.assertEqual(health.message(report), 'Assembly healthy: 1 component (1 fixed), 0 mates')
        self.assertNotIn('assembly', health.summary(report))

    def test_a_part_keeps_its_bodies(self):
        part = SimpleNamespace(GetType=lambda: 1, GetSaveFlag=False, GetFeatureCount=lambda: 3)
        with patch.object(health, 'whats_wrong', return_value=[]), \
                patch.object(health, 'body_names', return_value=['Body']):
            report = health.feature_health(self.automation, part)
        self.assertEqual(report['bodies'], {'count': 1, 'names': ['Body']})
        self.assertNotIn('assembly', report)


if __name__ == '__main__':
    unittest.main()
