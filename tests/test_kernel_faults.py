"""Kernel faults show at once; combine says why it cannot work."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from solidworks_mcp import server
from solidworks_mcp.automation import model_inspection, script_helpers as helpers


class Faults:
    def __init__(self, codes):
        self.codes = list(codes)
        self.Count = len(self.codes)

    def ErrorCode(self, index):
        return self.codes[index]


class Face:
    def __init__(self, box_mm, normal, point_mm, plane=True):
        self.box = [v / 1000. for v in box_mm]
        self.surface = SimpleNamespace(IsPlane=plane, PlaneParams=list(normal) + [v / 1000. for v in point_mm])

    def GetBox(self):
        return self.box

    def GetSurface(self):
        return self.surface


class Body:
    def __init__(self, name, codes=(), faces=6, box_mm=(0, 0, 0, 10, 10, 10), planar=()):
        self.Name, self.codes, self.faces, self.box_mm, self.planar = name, list(codes), faces, box_mm, list(planar)
        self.selected = []

    def Check3(self):
        return Faults(self.codes)

    def GetFaceCount(self):
        return self.faces

    def GetBodyBox(self):
        return [v / 1000. for v in self.box_mm]

    def GetFaces(self):
        return self.planar

    def Select2(self, append, data):
        self.selected.append(data.Mark)
        return True


def identity(obj, *args):
    return obj


class BriefTests(unittest.TestCase):
    def test_the_rejected_bodies_are_listed_with_their_codes(self):
        bodies = [Body('BODY', codes=(20, 20, 21)), Body('Wheel')]
        automation = SimpleNamespace(_get_solid_bodies=lambda doc, *a: bodies)
        with patch.object(model_inspection, 'typed', identity):
            found = model_inspection.kernel_fault_brief(automation, object())
        self.assertEqual(found, [{'body': 'BODY', 'count': 3, 'codes': ['swFaceBadLoops', 'swFaceSelfIntersecting']}])

    def test_a_script_that_changed_a_faulty_body_says_so(self):
        changes = {'bodies_changed': ['BODY'], 'bodies_added': ['New']}
        health = {'healthy': True}
        seen = {}

        def brief(automation, doc, names, unreadable=None):
            seen['names'] = names
            return [{'body': 'BODY', 'count': 2, 'codes': ['swFaceBadLoops']}]
        with patch.object(server.sw_automation, '_sw_app', SimpleNamespace(ActiveDoc=object())), \
                patch('solidworks_mcp.automation.model_inspection.kernel_fault_brief', side_effect=brief), \
                patch('solidworks_mcp.automation.com_utils.read_scope', side_effect=lambda automation: _Null()):
            server._attach_kernel_faults(changes, health)
        self.assertEqual(seen['names'], {'BODY', 'New'})
        self.assertEqual(changes['kernel_faults'][0]['body'], 'BODY')
        self.assertEqual((health['healthy'], health['kernel_faults']), (False, 1))
        self.assertIn('body_faults(body)', server._kernel_text(changes['kernel_faults']))

    def test_no_changed_body_reads_nothing(self):
        with patch('solidworks_mcp.automation.model_inspection.kernel_fault_brief',
                   side_effect=AssertionError('never')):
            self.assertIsNone(server._attach_kernel_faults({'features': {'before': 1, 'after': 2}}))


class CombineCase(unittest.TestCase):
    def setUp(self):
        self.bodies = {}
        self.doc = SimpleNamespace(ClearSelection2=lambda flag: True)
        automation = SimpleNamespace(_get_solid_bodies=lambda doc, *a: list(self.bodies.values()))
        stack = [patch.object(helpers, '_context', side_effect=lambda doc=None: (automation, self.doc)),
                 patch.object(helpers, 'create_select_data', side_effect=lambda doc, mark=0: SimpleNamespace(Mark=mark)),
                 patch.object(helpers, 'typed', side_effect=identity),
                 patch.object(helpers, 'wrap', side_effect=lambda obj: obj),
                 patch.object(helpers, 'native', side_effect=identity),
                 patch.object(helpers, 'resolve_solidworks_constant', side_effect=lambda name: name),
                 patch.object(helpers, 'error_code', return_value=(0, False))]
        for item in stack:
            item.start()
            self.addCleanup(item.stop)

    def add(self, *bodies):
        for body in bodies:
            self.bodies[body.Name] = body


class PrecheckTests(CombineCase):
    def test_a_faulty_body_makes_the_check_unavailable_not_a_refusal(self):
        # 17 NOT_JOINABLE on the car body where the native Combine worked.
        a, b = Body('BODY', codes=(20,)), Body('Emblem')
        self.add(a, b)
        refused = helpers.combine_check('add', ['BODY', 'Emblem'])
        self.assertEqual((refused['reason'], refused['cause'], refused['bodies']),
                         ('PRECHECK_UNAVAILABLE', 'BODY_KERNEL_INVALID', ['BODY']))

    def test_the_native_combine_runs_and_its_result_is_checked(self):
        a, b, other = Body('BODY', codes=(20,)), Body('Emblem'), Body('Glass')
        self.add(a, b, other)

        def insert(code, main, tools):
            self.bodies.pop('Emblem')
            return SimpleNamespace(Name='Combine7')
        self.doc.FeatureManager = SimpleNamespace(InsertCombineFeature=insert)
        answer = helpers.combine('add', ['BODY', 'Emblem'])
        self.assertTrue(answer['ok'], answer)
        self.assertEqual(answer['precheck'], 'skipped')
        self.assertEqual(answer['guard']['other_bodies_changed'], [])
        self.assertEqual((answer['guard']['kernel_faults_in'], answer['guard']['kernel_faults_out']), (1, 1))

    def test_new_kernel_faults_fail_the_guard_and_name_the_undo(self):
        a, b = Body('BODY', codes=(20,)), Body('Emblem')
        self.add(a, b)

        def insert(code, main, tools):
            self.bodies.pop('Emblem')
            a.codes = [20, 21, 21]
            return SimpleNamespace(Name='Combine7')
        self.doc.FeatureManager = SimpleNamespace(InsertCombineFeature=insert)
        answer = helpers.combine('add', ['BODY', 'Emblem'])
        self.assertEqual((answer['ok'], answer['reason'], answer['part_changed']), (False, 'GUARD_FAILED', True))
        self.assertIn('delete_features(["Combine7"])', answer['undo'])

    def test_keep_name_gives_the_result_the_first_name(self):
        self.add(Body('Main'), Body('Tool'))

        def insert(code, main, tools):
            self.bodies.pop('Main')
            self.bodies.pop('Tool')
            self.bodies['Combine2'] = Body('Combine2')
            return SimpleNamespace(Name='Combine2')
        self.doc.FeatureManager = SimpleNamespace(InsertCombineFeature=insert)
        with patch.object(helpers, 'combine_check', return_value=None), \
                patch.object(helpers, 'rename_body', side_effect=lambda body, name, doc=None: {'name': name}) as rename:
            answer = helpers.combine('subtract', ['Main', 'Tool'], keep_name=True)
        self.assertEqual(rename.call_args.args[:2], ('Combine2', 'Main'))
        self.assertEqual(answer['bodies_out'], ['Main'])


class DiagnosisTests(CombineCase):
    def test_a_failed_combine_names_the_kernel_error_and_the_faces_in_one_plane(self):
        # A tool wall on the split line of the target, kernel error 1058, found after 39 minutes.
        wall_a = Face((0, 0, 5, 10, 10, 5), (0, 0, 1), (0, 0, 5))
        wall_b = Face((2, 2, 5, 8, 8, 5), (0, 0, -1), (3, 3, 5.0004))
        far = Face((0, 0, 9, 10, 10, 9), (0, 0, 1), (0, 0, 9))
        a = Body('Target', box_mm=(0, 0, 0, 10, 10, 10), planar=[wall_a, far])
        b = Body('Tool', box_mm=(2, 2, 5, 8, 8, 7), planar=[wall_b])
        self.add(a, b)
        self.doc.FeatureManager = SimpleNamespace(InsertCombineFeature=lambda *args: None)
        with patch.object(helpers, '_temporary', return_value=([], 1058)):
            answer = helpers.combine('intersect', ['Target', 'Tool'], check=False)
        self.assertEqual((answer['reason'], answer['part_changed']), ('COMBINE_FAILED', False))
        self.assertEqual(answer['kernel_errors'], [{'bodies': ['Target', 'Tool'], 'kernel_error': 1058}])
        self.assertEqual([(item['face_a'], item['face_b'], item['normals']) for item in answer['coincident']],
                         [(0, 0, 'opposite')])
        self.assertIn('0.03 mm', answer['coincident_hint'])

    def test_bodies_apart_have_no_coincident_faces(self):
        a = Body('A', box_mm=(0, 0, 0, 1, 1, 1), planar=[Face((0, 0, 1, 1, 1, 1), (0, 0, 1), (0, 0, 1))])
        b = Body('B', box_mm=(5, 5, 5, 6, 6, 6), planar=[Face((5, 5, 5, 6, 6, 5), (0, 0, 1), (5, 5, 5))])
        self.assertEqual(helpers.coincident_faces(a, b), [])


class HealthBodiesTests(unittest.TestCase):
    def test_feature_health_bodies_lists_the_kernel_faults(self):
        from solidworks_mcp.automation import feature_health as health
        health.forget_problems()
        self.addCleanup(health.forget_problems)
        automation = SimpleNamespace(_get_doc_path=lambda d: 'C:/p.SLDPRT', _get_doc_title=lambda d: 'p')
        doc = SimpleNamespace(GetFeatureCount=lambda: 3, GetSaveFlag=lambda: False)
        with patch.object(health, 'whats_wrong', return_value=[]), \
                patch.object(health, 'read_scope', side_effect=lambda automation: _Null()), \
                patch.object(health, 'body_names', return_value=['BODY']), \
                patch('solidworks_mcp.automation.model_inspection.kernel_fault_brief',
                      return_value=[{'body': 'BODY', 'count': 2, 'codes': ['swFaceBadLoops']}]):
            report = health.feature_health(automation, doc, bodies=True)
        self.assertFalse(report['healthy'])
        self.assertEqual(report['kernel_faults'][0]['count'], 2)
        self.assertIn('kernel faults in BODY (2)', health.message(report))


class ContextKernelFaultTests(unittest.TestCase):
    """R7 p. 2 (finishing pass 2026-12): get_model_context names the faulty bodies, additive fields only."""

    def service(self, bodies):
        from solidworks_mcp.automation.shape_service import ShapeProgramOperations
        service = ShapeProgramOperations.__new__(ShapeProgramOperations)
        service._get_solid_bodies = lambda doc, *a: bodies
        return service

    def test_faulty_bodies_and_the_repair_are_in_the_context(self):
        bodies = [Body('BODY', codes=(20, 20)), Body('Wheel')]
        with patch.object(model_inspection, 'typed', identity):
            found = self.service(bodies)._context_kernel_faults(object())
        self.assertEqual(found['kernel_faults'], [{'body': 'BODY', 'count': 2, 'codes': ['swFaceBadLoops']}])
        self.assertEqual(found['kernel_check']['checked_bodies'], 2)
        self.assertIn('delete_face', found['kernel_check']['repair'])

    def test_healthy_bodies_give_an_empty_list_and_no_repair(self):
        with patch.object(model_inspection, 'typed', identity):
            found = self.service([Body('A'), Body('B')])._context_kernel_faults(object())
        self.assertEqual(found['kernel_faults'], [])
        self.assertNotIn('repair', found['kernel_check'])

    def test_an_unreadable_check_is_null_with_the_reason(self):
        with patch('solidworks_mcp.automation.model_inspection.kernel_fault_brief', side_effect=TypeError('no Check3')):
            found = self.service([Body('A')])._context_kernel_faults(object())
        self.assertIsNone(found['kernel_faults'])
        self.assertIn('no Check3', found['kernel_check']['error'])

    def test_the_summary_keeps_faults_and_hides_a_clean_check(self):
        from solidworks_mcp.shape_responses import compact_context
        base = {'mcp_version': 'x', 'document': {'title': 'p'}, 'body_state': {'bodies': []}}
        faulty = compact_context({**base, 'kernel_faults': [{'body': 'BODY', 'count': 2, 'codes': []}],
                                  'kernel_check': {'checked_bodies': 1, 'elapsed_ms': 3.0, 'repair': 'r'}})
        self.assertEqual(faulty['kernel_faults'][0]['body'], 'BODY')
        self.assertEqual(faulty['kernel_check']['repair'], 'r')
        clean = compact_context({**base, 'kernel_faults': [], 'kernel_check': {'checked_bodies': 1, 'elapsed_ms': 1}})
        self.assertNotIn('kernel_faults', clean)
        self.assertNotIn('kernel_check', clean)


class _Null:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


if __name__ == '__main__':
    unittest.main()
