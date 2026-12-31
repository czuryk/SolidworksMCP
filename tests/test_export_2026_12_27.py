"""Exports (27.12.2026), without SolidWorks:
a folder another program holds, a part SolidWorks wrote no STL of, a right mesh beyond a short native extent."""
import os
import shutil
import tempfile
import threading
import time
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

from solidworks_mcp import error_actions, extent_excuse
from solidworks_mcp.automation import assembly_delivery as delivery, publish
from solidworks_mcp.mesh_acceptance import inspect_mesh
from solidworks_mcp.shape_program import ProgramError
from tests import test_model_delivery as parts

UNTURNED = [1., 0., 0., 0., 1., 0., 0., 0., 1., .1, 0., 0., 1., 0., 0., 0.]


def block(x, y, z, sx=10., sy=10., sz=10.):
    import trimesh
    mesh = trimesh.creation.box(extents=(sx, sy, sz))
    return np.asarray(mesh.triangles, float) + np.array([x, y, z])


class Folder(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.slept = []

    def staged(self, name='staging'):
        staging = self.root / name
        (staging / 'stl').mkdir(parents=True)
        (staging / 'manifest.json').write_text('{}', encoding='utf-8')
        (staging / 'stl' / 'A.stl').write_bytes(b'solid')
        return staging

    def failing(self, times, error=None):
        """Path.rename that another program refuses the first times."""
        real, left = Path.rename, [times]

        def rename(path, target):
            if left[0]:
                left[0] -= 1
                raise error or PermissionError(13, 'Access is denied', str(path), 5)
            return real(path, target)
        return patch.object(Path, 'rename', rename)


class PublishTests(Folder):
    def test_a_held_folder_is_renamed_at_the_third_try(self):
        staging, target = self.staged(), self.root / 'delivery'
        with self.failing(2):
            told = publish.publish(staging, target, sleep=self.slept.append)
        self.assertTrue((target / 'stl' / 'A.stl').is_file())
        self.assertFalse(staging.exists())
        self.assertEqual((len(self.slept), told), (2, {'waited_sec': round(sum(self.slept), 1)}))

    def test_a_folder_held_to_the_end_keeps_the_finished_files(self):
        staging, target = self.staged(), self.root / 'delivery'
        with self.failing(1000), self.assertRaises(ProgramError) as caught:
            publish.publish(staging, target, sleep=self.slept.append)
        error = caught.exception
        self.assertEqual((error.code, error.details['staging_directory']), ('PUBLISH_BLOCKED', str(staging)))
        self.assertTrue(14.5 <= sum(self.slept) <= 16.)
        publish.discard(staging, error)
        self.assertTrue((staging / 'stl' / 'A.stl').is_file())
        self.assertNotIn('left_behind', error.details)
        actions = error_actions.recovery_actions(error.code, 'export_model', {'document_path': 'C:/a.SLDPRT'},
                                                 error.details)
        self.assertIn(str(staging), actions[0]['why'])

    def test_any_other_error_is_not_waited_for(self):
        with self.failing(1000, OSError(28, 'No space left on device')), self.assertRaises(OSError):
            publish.publish(self.staged(), self.root / 'delivery', sleep=self.slept.append)
        self.assertEqual(self.slept, [])

    def test_a_delivery_that_appeared_is_never_replaced(self):
        target = self.staged('delivery')
        with self.assertRaises(ProgramError) as caught:
            publish.publish(self.staged(), target, sleep=self.slept.append)
        self.assertEqual(caught.exception.code, 'OUTPUT_EXISTS')

    def test_the_previous_delivery_comes_back_when_the_new_one_cannot_move(self):
        staging, target = self.staged(), self.staged('delivery')
        (target / 'old.txt').write_text('old', encoding='utf-8')
        real = Path.rename

        def rename(path, to):
            if path == staging:
                raise PermissionError(13, 'Access is denied', str(path), 32)
            return real(path, to)
        with patch.object(Path, 'rename', rename), self.assertRaises(ProgramError) as caught:
            publish.publish(staging, target, lambda folder: (True, []), sleep=self.slept.append)
        self.assertEqual(caught.exception.code, 'PUBLISH_BLOCKED')
        self.assertTrue((target / 'old.txt').is_file())
        self.assertEqual(sorted(path.name for path in self.root.iterdir()), ['delivery', 'staging'])

    def test_a_cancelled_export_still_puts_the_previous_delivery_back(self):
        from solidworks_mcp.automation import cancellation
        staging, target = self.staged(), self.staged('delivery')
        (target / 'old.txt').write_text('old', encoding='utf-8')
        real, tries = Path.rename, [2]

        def rename(path, to):
            if path == staging or (path.name.startswith('.solidworks-mcp-replaced') and tries[0]):
                tries[0] -= path != staging
                raise PermissionError(13, 'Access is denied', str(path), 32)
            return real(path, to)
        with patch.object(Path, 'rename', rename), patch.object(cancellation, 'cancelled', return_value=True), \
                self.assertRaises(ProgramError) as caught:
            publish.publish(staging, target, lambda folder: (True, []), sleep=self.slept.append)
        self.assertEqual((caught.exception.code, tries, len(self.slept)), ('OPERATION_CANCELLED', [0], 2))
        self.assertTrue((target / 'old.txt').is_file())

    def test_a_previous_delivery_that_cannot_come_back_is_named(self):
        staging, target = self.staged(), self.staged('delivery')
        real = Path.rename

        def rename(path, to):
            if path == target:
                return real(path, to)
            raise PermissionError(13, 'Access is denied', str(path), 32)
        with patch.object(Path, 'rename', rename), self.assertRaises(ProgramError) as caught:
            publish.publish(staging, target, lambda folder: (True, []), sleep=self.slept.append)
        error = caught.exception
        self.assertEqual(error.code, 'PUBLISH_BLOCKED')
        self.assertTrue((Path(error.details['earlier_delivery']) / 'stl' / 'A.stl').is_file())
        self.assertIn(error.details['earlier_delivery'], str(error))

    def test_a_replaced_delivery_goes(self):
        staging, target = self.staged(), self.staged('delivery')
        (target / 'old.txt').write_text('old', encoding='utf-8')
        self.assertEqual(publish.publish(staging, target, lambda folder: (True, []), sleep=self.slept.append), {})
        self.assertFalse((target / 'old.txt').exists())
        self.assertEqual([path.name for path in self.root.iterdir()], ['delivery'])

    @unittest.skipUnless(os.name == 'nt', 'Windows locks')
    def test_a_file_really_open_for_a_second(self):
        staging, target = self.staged(), self.root / 'delivery'
        handle = open(staging / 'manifest.json', 'rb')
        with self.assertRaises(OSError):
            staging.rename(target)
        threading.Timer(1., handle.close).start()
        started = time.monotonic()
        told = publish.publish(staging, target)
        self.assertTrue((target / 'manifest.json').is_file())
        self.assertGreater(told['waited_sec'], .5)
        self.assertLess(time.monotonic() - started, 5.)

    @unittest.skipUnless(os.name == 'nt', 'Windows locks')
    def test_what_cannot_be_deleted_is_named_and_hides_no_error(self):
        staging = self.staged()
        error = ProgramError('STL_VALIDATION_FAILED', 'the real error')
        with open(staging / 'stl' / 'A.stl', 'rb'), patch.object(publish, 'REMOVE_PAUSES_SEC', (.01,)):
            publish.discard(staging, error)
        self.assertEqual(error.details['left_behind'], [str(staging)])
        self.assertIsNone(publish.remove(staging))


class PartDeliveryTests(parts.DeliveryTests):
    """The fakes of test_model_delivery with a folder another program holds."""

    def test_the_export_survives_a_held_folder(self):
        real, left = Path.rename, [2]

        def rename(path, target):
            if left[0] and path.name.startswith('.solidworks-mcp-delivery-'):
                left[0] -= 1
                raise PermissionError(13, 'Access is denied', str(path), 5)
            return real(path, target)
        with patch.object(Path, 'rename', rename), patch.object(publish, 'FIRST_PAUSE_SEC', .01):
            data = self.export()
        self.assertEqual(data['status'], 'EXPORT_VALIDATED')
        self.assertIn('publish', data)
        self.assertEqual([path.name for path in self.root.iterdir() if path.name.startswith('.solidworks')], [])

    def test_a_folder_held_to_the_end_is_named_in_the_answer(self):
        def rename(path, target):
            raise PermissionError(13, 'Access is denied', str(path), 5)
        with patch.object(Path, 'rename', rename), patch.object(publish, 'PATIENCE_SEC', 0.), \
                patch.object(publish.rename, '__defaults__', (0., time.sleep)), \
                self.assertRaises(ProgramError) as caught:
            self.export()
        details = caught.exception.details
        self.assertEqual(caught.exception.code, 'PUBLISH_BLOCKED')
        self.assertTrue((Path(details['staging_directory']) / 'manifest.json').is_file())
        self.assertEqual(details['stage'], 'atomic_publish')

    def test_a_delivery_without_a_step(self):
        import json
        data = self.export(step=False)
        folder = Path(data['directory'])
        self.assertFalse((folder / 'model.step').exists())
        self.assertEqual(self.sw.export_file.call_count, 0)
        manifest = json.loads((folder / 'manifest.json').read_text(encoding='utf-8'))
        self.assertEqual(manifest['acceptance']['step'], 'NOT_REQUESTED')
        self.assertNotIn('model.step', [item['path'] for item in data['files']])

    def test_a_short_native_extent_does_not_refuse_a_right_mesh(self):
        # Hose_L: the STL reached 0.0426 mm beyond the extent of the spline ring, on the body.
        from solidworks_mcp.automation import model_inspection
        short = {'min': [0., 0., 0.], 'max': [1., 1., .9574]}
        facts = {'bodies': [{'name': self.body.Name, 'volume': 1 / 6, 'bbox': short,
                             'kernel_health': {'passed': True}}]}
        module = 'solidworks_mcp.automation.model_delivery.'
        with patch(module + 'inspect_model', return_value=facts), \
                patch.object(model_inspection, 'nearest_face', lambda body, point: {'distance_mm': .0004}):
            data = self.export()
        self.assertEqual([(item['code'], item['delta_mm']) for item in data['warnings']],
                         [('NATIVE_EXTENT_SUSPECT', .0426)])
        shutil.rmtree(self.root / 'delivery')
        with patch(module + 'inspect_model', return_value=facts), \
                patch.object(model_inspection, 'nearest_face', lambda body, point: {'distance_mm': .03}), \
                self.assertRaises(ProgramError) as caught:
            self.export()
        self.forget_diagnostics(caught.exception)
        self.assertEqual(caught.exception.code, 'STL_VALIDATION_FAILED')


for _name in [name for name in dir(PartDeliveryTests) if name.startswith('test_') and
              name in vars(parts.DeliveryTests)]:
    setattr(PartDeliveryTests, _name, None)         # the tests of the parent run in their own module


class ExcuseTests(unittest.TestCase):
    BOX = {'min': [-5., -5., -5.], 'max': [5., 5., 4.95]}

    def judged(self, triangles, box=None, off=0.):
        box = box or self.BOX
        found = inspect_mesh(triangles, 1000., box, .02)
        return found, extent_excuse.excuse(found, triangles, box, lambda point: off)

    def test_vertices_on_the_body_are_right(self):
        found, sides = self.judged(block(0, 0, 0))
        self.assertFalse(found['passed'])
        self.assertEqual([(side['axis'], side['side'], side['delta_mm']) for side in sides], [('Z', 'max', .05)])
        warning = extent_excuse.accept(found, sides, 'Hose')
        self.assertTrue(found['passed'])
        self.assertIn('0.0500 mm beyond', warning['message'])

    def test_a_spike_off_the_body_is_refused(self):
        self.assertIsNone(self.judged(block(0, 0, 0), off=.02)[1])
        self.assertIsNone(self.judged(block(0, 0, 0), off=None)[1])

    def test_a_mesh_shorter_than_the_body_is_refused(self):
        self.assertIsNone(self.judged(block(0, 0, 0), {'min': [-5., -5., -5.], 'max': [5., 5.2, 4.95]})[1])

    def test_an_open_mesh_or_a_wrong_volume_is_refused(self):
        self.assertIsNone(self.judged(block(0, 0, 0)[:-1])[1])
        triangles = block(0, 0, 0)
        found = inspect_mesh(triangles, 900., self.BOX, .02)
        self.assertIsNone(extent_excuse.excuse(found, triangles, self.BOX, lambda point: 0.))

    def test_a_mesh_that_passed_needs_no_excuse(self):
        self.assertIsNone(self.judged(block(0, 0, 0), {'min': [-5.] * 3, 'max': [5.] * 3})[1])


class Session:
    """NativeStlSession that writes the mesh of a body, or nothing."""
    writes = True

    def __init__(self, automation, model, settings, bodies=None):
        self.automation = automation

    def __enter__(self):
        return self

    def __exit__(self, *error):
        return False

    def export(self, body, target):
        if self.writes:
            from solidworks_mcp.mesh_cleanup import write_binary_stl
            write_binary_stl(Path(target), body.mesh)
        return {'ok': self.writes}


class AssemblyDeliveryTests(Folder):
    """export_assembly with an assembly whose SaveAs3 answers success and writes what it is told to."""

    def setUp(self):
        super().setUp()
        self.staging = self.root / 'staging'
        self.staging.mkdir()
        self.source = self.root / 'unit.SLDASM'
        self.source.write_bytes(b'assembly')
        body = SimpleNamespace(Name='Arm', mesh=block(0, 0, 0), GetMassProperties=lambda density: [0, 0, 0, 1e-6])
        model = SimpleNamespace(GetBodies2=lambda kind, visible: [body])
        self.item = SimpleNamespace(Name2='Arm_L-1', GetPathName='C:/a/Arm_L.SLDPRT', ReferencedConfiguration='Default',
                                    GetChildren=lambda: None, GetModelDoc2=model,
                                    GetBodies3=lambda kind, info: ([body], None))
        self.saved = []
        self.doc = SimpleNamespace(GetSaveFlag=False, Extension=SimpleNamespace(NeedsRebuild2=0, SaveAs3=self.save))
        self.written, self.order = False, []

    def save(self, path, *rest):
        self.saved.append(path)
        if self.written:
            from solidworks_mcp.mesh_cleanup import write_binary_stl
            write_binary_stl(Path(path).with_name('components - Arm_L-1.STL'), block(100., 0, 0))
        return True, 0, 0

    def export(self, session_writes=True, **options):
        from solidworks_mcp.automation.high_level import HighLevelOperations
        sw = Mock()
        sw._load_stl_triangles.side_effect = HighLevelOperations._load_stl_triangles
        sw._resolve_stl_settings.return_value = {}
        sw.export_file.side_effect = lambda path: (Path(path).write_text('step'), {'success': True})[1]
        sw._inspect_step.return_value = {'solid_body_count': 1}
        files = []

        def checked_file(relative, kind, inspection=None):
            files.append({'path': relative, 'kind': kind, 'inspection': inspection})
        module = 'solidworks_mcp.automation.'
        patches = [patch.object(delivery, 'components', lambda automation, doc, recursive=False: [self.item]),
                   patch.object(delivery, 'assembly_health', lambda automation, doc: {}),
                   patch.object(delivery, 'assembly_revision', lambda automation, doc: 'r1'),
                   patch.object(delivery, 'component_record', lambda item, full: {
                       'name': item.Name2, 'file': 'Arm_L.SLDPRT', 'path': item.GetPathName, 'configuration': 'Default'}),
                   patch.object(delivery, 'transform_array', lambda item: UNTURNED),
                   patch.object(delivery, 'read_scope', lambda automation: nullcontext()),
                   patch.object(delivery, 'typed', lambda obj, name: obj),
                   patch.object(delivery, 'step_instances', lambda path: 1),
                   patch(module + 'model_inspection.robust_bbox',
                         lambda body: ({'min': [-5.] * 3, 'max': [5.] * 3}, {})),
                   patch(module + 'build_assembly.find_component', lambda doc, name: self.item),
                   patch(module + 'export_options.user_preferences', lambda app, options: nullcontext()),
                   patch(module + 'native_stl.stl_preferences', lambda settings: {}),
                   patch(module + 'native_stl.NativeStlSession', type('Quiet', (Session,), {'writes': session_writes})),
                   patch(module + 'model_delivery.verify_step_units', lambda path: 'mm'),
                   patch(module + 'session_identity.solidworks_memory',
                         lambda: {'solidworks_private_gb': 8.2, 'open_documents': 45})]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        warnings = []
        manifest, table = delivery.export_assembly(
            sw, self.doc, self.source, 'r1', self.root / 'delivery', self.staging,
            lambda stage, **details: self.order.append(stage), checked_file, files, .02, False, None,
            options.get('step', True), warnings)
        return manifest, table, files

    def test_the_stl_come_before_the_step(self):
        self.written = True
        manifest, table, files = self.export()
        self.assertEqual([item['path'] for item in files], ['stl/Arm_L.stl', 'model.step'])
        self.assertLess(self.order.index('stl_components'), self.order.index('step_export'))
        self.assertEqual(table, [{'file': 'Arm_L.SLDPRT', 'stl': 'stl/Arm_L.stl', 'instances': 1}])

    def test_a_part_the_assembly_wrote_no_stl_of_is_written_alone(self):
        manifest, _, files = self.export()
        self.assertEqual(len(self.saved), 1)
        self.assertTrue(files[0]['inspection']['written_alone'])
        self.assertTrue((self.staging / 'stl' / 'Arm_L.stl').is_file())
        low = np.asarray(delivery.inspect_mesh(block(0, 0, 0), 1000., {'min': [-5.] * 3, 'max': [5.] * 3},
                                               .02)['signed_volume_mm3'])
        self.assertAlmostEqual(files[0]['inspection']['triangles'], 12)
        self.assertAlmostEqual(float(low), 1000., places=3)

    def test_nothing_written_at_all_names_the_memory_and_the_restart(self):
        with self.assertRaises(ProgramError) as caught:
            self.export(session_writes=False)
        error = caught.exception
        self.assertEqual((error.code, error.details['memory']['open_documents']), ('STL_EXPORT_FAILED', 45))
        self.assertIn('8.2 GB', str(error))
        self.assertNotIn('step_export', self.order)
        actions = error_actions.recovery_actions(error.code, 'export_model', {}, error.details)
        self.assertEqual((actions[0]['arguments']['name'], actions[0]['arguments']['arguments']),
                         ('restart_solidworks', {'save_unsaved': True}))

    def test_for_printing_no_step(self):
        self.written = True
        manifest, _, files = self.export(step=False)
        self.assertEqual([item['path'] for item in files], ['stl/Arm_L.stl'])
        self.assertEqual(manifest['acceptance']['step'], 'NOT_REQUESTED')


class SchemaTests(unittest.TestCase):
    def test_the_step_argument_is_reachable(self):
        import jsonschema
        from solidworks_mcp import server
        jsonschema.validate({'document_path': 'C:/a.SLDPRT', 'expected_revision': 'r', 'directory': 'C:/d',
                             'step': False}, server._full_tool('export_model').inputSchema)

    def test_a_short_answer_keeps_the_warnings(self):
        from solidworks_mcp.shape_responses import compact_export
        answer = compact_export({'files': [], 'warnings': [{'code': 'NATIVE_EXTENT_SUSPECT'}],
                                 'publish': {'waited_sec': 1.}})
        self.assertEqual((answer['warnings'][0]['code'], answer['publish']), ('NATIVE_EXTENT_SUSPECT',
                                                                             {'waited_sec': 1.}))


if __name__ == '__main__':
    unittest.main()
