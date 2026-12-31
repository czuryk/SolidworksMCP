"""Documents changed only by this server itself, and stable revisions of assemblies (27.12.2026), COM-free.

The native checks are tests/live_document_state.py.
"""
import hashlib
import json
import os
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ['SOLIDWORKS_MCP_AUTO_RESTART_ABOVE_GB'] = 'off'

import jsonschema  # noqa: E402

from solidworks_mcp import server  # noqa: E402
from solidworks_mcp.automation import assembly_identity as identity  # noqa: E402
from solidworks_mcp.automation import assembly_parts_state as parts_state  # noqa: E402
from solidworks_mcp.automation import assembly_reading as reading  # noqa: E402
from solidworks_mcp.automation import document_refresh as refresh  # noqa: E402
from solidworks_mcp.automation import revision_state, shape_observation  # noqa: E402
from solidworks_mcp.automation.assembly_transforms import matrix16  # noqa: E402
from solidworks_mcp.automation.build_assembly import find_component  # noqa: E402
from solidworks_mcp.automation.request_execution import dirty_actions  # noqa: E402
from solidworks_mcp.automation.runtime import atomic_json_write  # noqa: E402
from solidworks_mcp.error_actions import attach_recovery, recovery_actions  # noqa: E402
from solidworks_mcp.reference_set import matching  # noqa: E402
from solidworks_mcp.shape_program import ProgramError  # noqa: E402
from tests.test_assembly_reading import TREE, FakeAssembly  # noqa: E402
from tests.test_shape_observation import MODULE, ObservationTests  # noqa: E402


class Solid:
    """A solid body: name, faces, volume in mm3 and centre in mm."""

    def __init__(self, name='Body', faces=6, volume=1000., area=600., centre=(0., 0., 0.)):
        self.Name, self.faces, self.volume, self.area, self.centre = name, faces, volume, area, centre

    def GetFaceCount(self):
        return self.faces

    def GetMassProperties(self, density):
        return (*[v / 1000. for v in self.centre], self.volume * 1e-9, self.area * 1e-6, 1., 0., 0., 0., 0., 0., 0.)


class Model:
    """The document of a component."""

    def __init__(self, path, stamp=10, unsaved=False, solids=None, kind=1):
        self.path, self.stamp, self.unsaved, self.kind = str(path), stamp, unsaved, kind
        self.solids = [Solid()] if solids is None else solids
        self.rebuilt = 0
        self.on_rebuild = lambda: None

    def GetPathName(self):
        return self.path

    def GetUpdateStamp(self):
        return self.stamp

    def GetFeatureCount(self):
        return 5

    def GetSaveFlag(self):
        return self.unsaved

    def GetType(self):
        return self.kind

    def GetBodies2(self, kind, visible):
        return list(self.solids)

    def ForceRebuild3(self, top_only):
        self.rebuilt += 1
        self.unsaved = True
        self.on_rebuild()
        return True


def component(name, model, array=None, fixed=False):
    return SimpleNamespace(Name2=name, GetPathName=lambda: model.path, ReferencedConfiguration='Default',
                           Transform2=SimpleNamespace(ArrayData=list(array or matrix16())), IsFixed=lambda: fixed,
                           GetSuppression2=lambda: 2, Visible=1, GetConstrainedStatus=lambda: 2,
                           GetModelDoc2=lambda: model)


class AssemblyCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.block, self.pin = self.folder / 'block.SLDPRT', self.folder / 'pin.SLDPRT'
        self.block.write_bytes(b'block 1')
        self.pin.write_bytes(b'pin 1')
        self.models = {'block': Model(self.block), 'pin': Model(self.pin)}
        self.asm = self.folder / 'asm.SLDASM'
        self.automation = SimpleNamespace(app=None)
        tree = patch('solidworks_mcp.automation.feature_index.tree_entries', return_value=TREE[:4])
        tree.start()
        self.addCleanup(tree.stop)

    def assembly(self, pin=(0., 5., 0.)):
        doc = FakeAssembly([component('pin-1', self.models['pin'], matrix16(pin, ('y', 30))),
                            component('block-1', self.models['block'], fixed=True)])
        doc.GetPathName = lambda: str(self.asm)
        return doc

    def revision(self, **changes):
        return reading.assembly_revision(self.automation, self.assembly(**changes))


class StableAssemblyRevisionTests(AssemblyCase):
    """A rebuild that changes nothing gave another revision and STALE_REVISION on the next call."""

    def test_a_rebuild_that_changes_nothing_keeps_the_revision(self):
        first = self.revision()
        self.assertEqual(first, self.revision(pin=(3e-6, 5.000004, 0.)))
        # The rebuild also raises the update stamps of the parts; their files are the same.
        self.models['pin'].stamp += 7
        self.models['block'].stamp += 2
        self.assertEqual(first, self.revision())

    def test_three_rebuilds_at_a_rounding_step_keep_the_revision(self):
        # 5.00005 rounds to either side of the fourth digit from one rebuild to the next.
        first = self.revision(pin=(0., 5.00005, 0.))
        for noise in (3e-6, -4e-6, 2e-6):
            self.assertEqual(first, self.revision(pin=(0., 5.00005 + noise, 0.)))

    def test_a_component_moved_by_a_micrometre_is_another_revision_and_named(self):
        first = self.revision()
        moved = self.revision(pin=(0., 5.001, 0.))
        self.assertNotEqual(first, moved)
        self.assertEqual(identity.changes_since(first, moved), {'components_moved': ['pin-1']})
        self.assertIn('components moved: pin-1', refresh.stale_details(first, moved)[0])

    def test_a_changed_part_is_named(self):
        """"The requested starting revision changed" did not say that the caller's own edit of a part did it."""
        first = self.revision()
        self.pin.write_bytes(b'pin 2, longer')
        changed = self.revision()
        words, details = refresh.stale_details(first, changed)
        self.assertEqual(details['changed_since'], {'files_changed': ['pin.SLDPRT']})
        self.assertEqual(words, 'parts changed: pin.SLDPRT')

    def test_an_unknown_earlier_revision_says_nothing(self):
        self.assertEqual(refresh.stale_details('0' * 64, self.revision()), ('', {}))

    def test_a_part_saved_again_without_a_change_keeps_the_revision(self):
        sidecar = self.pin.with_suffix('.shape.json')

        def commit(content):
            self.pin.write_bytes(content)
            atomic_json_write(str(sidecar), {'native_file_sha256': hashlib.sha256(content).hexdigest(),
                                             'observed': {'revision': 'r1', 'state': {}}})
        commit(b'pin 1')
        first = self.revision()
        commit(b'pin 1 saved again, same solids')
        self.assertEqual(first, self.revision())
        # Another program writes the file: its bytes are what counts again.
        self.pin.write_bytes(b'pin changed by hand')
        self.assertNotEqual(first, self.revision())

    def test_an_unsaved_part_counts_by_its_solids(self):
        """The rebuild of a part without a change marks it unsaved and raises its stamp."""
        self.models['pin'] = Model(self.pin, stamp=20, unsaved=True)
        first = self.revision()
        self.models['pin'] = Model(self.pin, stamp=31, unsaved=True, solids=[Solid(volume=1000.0000001)])
        self.assertEqual(first, self.revision())
        self.models['pin'] = Model(self.pin, stamp=32, unsaved=True, solids=[Solid(volume=1001.)])
        self.assertNotEqual(first, self.revision())

    def test_a_part_that_was_only_rebuilt_is_what_its_commit_says(self):
        # Live 27.12.2026: feature_health(parts=true, rebuild=true) marks every part as changed; the assembly the
        # caller knows still is the same one.
        self.block.with_suffix('.shape.json').write_text(json.dumps({
            'native_file_sha256': hashlib.sha256(b'block 1').hexdigest(), 'observed': {'revision': 'r1'}}))
        before = self.revision()
        self.models['block'].unsaved, self.models['block'].stamp = True, 99
        for now, same in (('r1', True), ('r2', False)):
            with self.subTest(now=now), \
                    patch('solidworks_mcp.automation.shape_parametric.read_record', return_value={}), \
                    patch('solidworks_mcp.automation.shape_observation.document_revision', return_value=now):
                identity._solids.clear()
                self.assertEqual(self.revision() == before, same)

    def test_mates_count(self):
        first = self.revision()
        with patch('solidworks_mcp.automation.feature_index.tree_entries', return_value=TREE):
            other = self.revision()
        self.assertEqual(identity.changes_since(first, other), {'mates_changed': True})

    def test_the_record_of_a_commit_gives_its_revision_to_another_process(self):
        doc = self.assembly()
        entry = identity.observed_entry(str(self.asm), reading.assembly_state(self.automation, doc))
        self.asm.with_suffix('.shape.json').write_text(json.dumps({'observed': entry}), encoding='utf-8')
        revision_state._states.clear()
        self.addCleanup(revision_state._states.clear)
        # Noise only: the revision named by the commit, although this process has not seen the assembly before.
        self.assertEqual(entry['revision'], self.revision(pin=(2e-6, 5., 0.)))


class Clock:
    def __init__(self):
        self.now, self.slept = 0., 0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds
        self.slept += 1


class SettleTests(unittest.TestCase):
    def test_waits_until_the_stamp_stands_still(self):
        stamps = iter([10, 11, 11, 12, 12, 12, 12, 12])
        doc = SimpleNamespace(GetUpdateStamp=lambda: next(stamps), GraphicsRedraw2=Mock())
        clock = Clock()
        self.assertEqual(refresh.settle(doc, clock.sleep, clock), 2)
        doc.GraphicsRedraw2.assert_called_once()

    def test_a_document_that_never_rests_does_not_hang(self):
        count = iter(range(10 ** 6))
        doc = SimpleNamespace(GetUpdateStamp=lambda: next(count), GraphicsRedraw2=Mock())
        clock = Clock()
        refresh.settle(doc, clock.sleep, clock)
        self.assertLess(clock.now, refresh.SETTLE_LIMIT_SEC + 1)


class RefreshTests(unittest.TestCase):
    """An assembly changed only by rebuilt parts is rebuilt and saved, its own changes never are."""

    def run_refresh(self, reasons, saved=True, dirty=True, waits=0):
        flags = iter([dirty] + [True] * 9)
        self.doc = SimpleNamespace(GetSaveFlag=lambda: next(flags), EditRebuild3=Mock(),
                                   Extension=SimpleNamespace(NeedsRebuild2=waits))
        self.automation = SimpleNamespace()
        with patch('solidworks_mcp.automation.assembly_build.dirty_reason', side_effect=[(r, {}) for r in reasons]), \
                patch('solidworks_mcp.automation.documents.save_in_place',
                      return_value={'ok': saved}) as self.save, \
                patch.object(refresh, 'keep_assembly_identity') as self.keep:
            return refresh.refresh_assembly(self.automation, self.doc, 'D:/x/a.SLDASM')

    def test_rebuilt_parts_only(self):
        note = self.run_refresh(['referenced_parts_rebuilt', 'referenced_parts_rebuilt'])
        self.assertEqual(note, {'reason': 'referenced_parts_rebuilt', 'document': 'D:/x/a.SLDASM'})
        self.save.assert_called_once()
        self.doc.EditRebuild3.assert_called_once()
        self.assertEqual(refresh.take_note(self.automation), {'auto_saved': note})
        self.assertEqual(refresh.take_note(self.automation), {})

    def test_changes_made_by_hand_are_not_saved(self):
        for reason in ('manual_changes', 'unsaved_parts', 'no_program_record'):
            with self.subTest(reason=reason):
                self.assertIsNone(self.run_refresh([reason]))
                self.save.assert_not_called()
                self.doc.EditRebuild3.assert_not_called()

    def test_a_component_the_rebuild_moved_is_not_saved_silently(self):
        self.assertIsNone(self.run_refresh(['referenced_parts_rebuilt', 'manual_changes']))
        self.save.assert_not_called()

    def test_a_clean_assembly_is_left_alone(self):
        self.assertIsNone(self.run_refresh([], dirty=False))

    def test_an_assembly_that_only_waits_for_its_rebuild_is_rebuilt(self):
        # Live 27.12.2026: an edited part leaves the assembly unmarked, and its export answered REBUILD_REQUIRED.
        self.assertIsNotNone(self.run_refresh(['referenced_parts_rebuilt'] * 2, dirty=False, waits=1))
        self.doc.EditRebuild3.assert_called_once()
        self.save.assert_called_once()

    def test_the_refusal_names_the_calls_that_rebuild(self):
        calls = recovery_actions('REBUILD_REQUIRED', 'export_model', {'document_path': 'D:/x/a.SLDASM'})
        self.assertEqual([call['arguments'].get('name', call['tool']) for call in calls],
                         ['feature_health', 'save_document', 'get_model_context'])

    def refused(self, flags, reason='manual_changes', facts=None):
        """refuse_unsaved with the save flag before and after the refresh; the refusal or None."""
        flags = iter(flags)
        doc = SimpleNamespace(GetSaveFlag=lambda: next(flags))
        with patch.object(refresh, 'refresh_assembly') as refreshed, \
                patch('solidworks_mcp.automation.assembly_build.dirty_reason', return_value=(reason, facts or {})):
            try:
                refresh.refuse_unsaved(None, doc, 'D:/x/a.SLDASM', 'Save the assembly before exporting it')
            except ProgramError as exc:
                return exc
            finally:
                self.refreshed = refreshed.call_count

    def test_an_export_or_an_edit_goes_on_after_rebuilt_parts_only(self):
        self.assertIsNone(self.refused([False]))
        self.assertEqual(self.refreshed, 0)
        self.assertIsNone(self.refused([True, False]))
        self.assertEqual(self.refreshed, 1)

    def test_a_refusal_says_what_changed_and_how_to_keep_it(self):
        refusal = self.refused([True, True], facts={'components_moved': ['Pin']})
        self.assertEqual((refusal.code, refusal.details['dirty_reason'], refusal.details['components_moved']),
                         ('DOCUMENT_DIRTY', 'manual_changes', ['Pin']))
        self.assertIn('its components, placements', str(refusal))
        calls = refusal.details['recommended_actions']
        self.assertEqual([(call['tool'], call['arguments'].get('name')) for call in calls],
                         [('expert_tools', 'save_document'), ('get_model_context', None)])
        refusal = self.refused([True, True], 'unsaved_parts', {'unsaved_documents': ['D:/x/pin.SLDPRT']})
        self.assertEqual(refusal.details['recommended_actions'][0]['arguments']['arguments'],
                         {'document_path': 'D:/x/pin.SLDPRT'})


class SaveTests(unittest.TestCase):
    """save_document of an unchanged part made its .shape.json foreign (PLAN_SOURCE_STALE)."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.part = Path(folder.name) / 'Plate.SLDPRT'
        self.part.write_bytes(b'as committed')
        self.sidecar = self.part.with_suffix('.shape.json')
        self.doc = Model(self.part)
        self.doc.ConfigurationManager = SimpleNamespace(ActiveConfiguration=SimpleNamespace(Name='Default'))
        for target, value in (('solidworks_mcp.automation.shape_parametric.read_record', {'revision': 'p'}),):
            started = patch(target, return_value=value)
            started.start()
            self.addCleanup(started.stop)
        self.revision = 'r1'
        started = patch('solidworks_mcp.automation.shape_observation.document_revision',
                        side_effect=lambda doc, record: self.revision)
        started.start()
        self.addCleanup(started.stop)

    def write(self, **extra):
        self.sidecar.write_text(json.dumps({'source': 'code', 'native_file_sha256': hashlib.sha256(
            self.part.read_bytes()).hexdigest(), **extra}), encoding='utf-8')

    def save(self, dirty=False):
        self.doc.unsaved = dirty
        before = refresh.before_save(self.doc)
        self.part.write_bytes(b'saved again')
        self.doc.unsaved = False
        return refresh.after_save(self.doc, before)

    def test_an_unchanged_part_keeps_its_record(self):
        self.write(observed={'revision': 'r1', 'state': {}})
        self.assertTrue(self.save(dirty=True))
        record = json.loads(self.sidecar.read_text(encoding='utf-8'))
        self.assertEqual(record['native_file_sha256'], hashlib.sha256(b'saved again').hexdigest())
        self.assertEqual(record['source'], 'code')
        self.assertTrue(revision_state.committed_bytes(self.part))

    def test_a_part_changed_by_hand_stays_foreign(self):
        self.write(observed={'revision': 'r1', 'state': {}})
        self.revision = 'r2'
        self.assertFalse(self.save(dirty=True))
        self.assertFalse(revision_state.committed_bytes(self.part))

    def test_a_part_without_a_kept_state_only_when_it_was_clean(self):
        self.write()
        self.assertTrue(self.save(dirty=False))
        self.part.write_bytes(b'as committed')
        self.write()
        self.assertFalse(self.save(dirty=True))

    def test_other_documents_are_not_touched(self):
        self.assertIsNone(refresh.before_save(self.doc))                       # no record beside it
        self.assertFalse(refresh.after_save(self.doc, None))

    def test_the_measured_solids_survive_the_save(self):
        """The exact extents of a large part cost a minute: a save that rebuilt nothing keeps them."""
        self.write(observed={'revision': 'r1', 'state': {}})
        key = shape_observation.fingerprint_key(self.doc)
        shape_observation._fingerprints[key] = {'Body': [6, [], 1., 1., []]}
        self.addCleanup(shape_observation._fingerprints.clear)
        self.save()
        self.assertIn(shape_observation.fingerprint_key(self.doc), shape_observation._fingerprints)
        self.doc.stamp += 1                                                    # a rebuild: measured again
        self.assertNotIn(shape_observation.fingerprint_key(self.doc), shape_observation._fingerprints)


class RepeatedCaptureTests(ObservationTests):
    """The first observe_model after an edit failed with OBSERVATION_STATE_CHANGED three times in a session."""

    def setUp(self):
        super().setUp()
        # The content is the same whatever the update stamp says.
        self.content = '1'
        self.stack.enter_context(patch(MODULE + 'document_revision', side_effect=lambda doc, record=None: self.content))
        self.shots = 0

    def moving(self, times, change=None):
        original = self.sw.take_screenshot.side_effect

        def capture(*args, **kwargs):
            result = original(*args, **kwargs)
            self.shots += 1
            if self.shots <= times:
                self.doc.GetUpdateStamp += 1
                if change:
                    change()
            return result
        self.sw.take_screenshot.side_effect = capture

    # The base class cases are run by their own module.
    test_native_change_mid_capture_discards_all_frames = None
    test_missing_wrong_and_stale_target_no_capture = None

    def test_a_rebuild_during_the_first_capture_repeats_it(self):
        self.moving(1)
        data = self.run_observe()
        self.assertEqual((data['retried']['count'], data['retried']['reason']), (1, 'OBSERVATION_STATE_CHANGED'))
        self.assertEqual([frame['view'] for frame in data['images']], ['front', 'right'])
        self.assertEqual(data['revision'], '1')
        self.assertEqual(len(list(Path(self.temp.name).rglob('*.png'))), 2)

    def test_another_content_is_refused_with_its_revision(self):
        self.moving(1, change=lambda: setattr(self, 'content', '2'))
        with self.assertRaises(ProgramError) as caught:
            self.run_observe()
        self.assertEqual(caught.exception.code, 'OBSERVATION_STATE_CHANGED')
        self.assertEqual(caught.exception.details['current_revision'], '2')
        self.assertEqual(self.shots, 1)

    def test_a_document_that_keeps_changing_is_refused(self):
        self.moving(99)
        self.assert_code('OBSERVATION_STATE_CHANGED')
        self.assertEqual(self.shots, 2)
        self.assertFalse(list(Path(self.temp.name).rglob('*.png')))

    def test_a_camera_that_moved_repeats_one_view(self):
        original = self.sw.take_screenshot.side_effect

        def capture(*args, **kwargs):
            result = original(*args, **kwargs)
            self.shots += 1
            if self.shots == 2:
                self.view.Scale2 *= 1.5
            return result
        self.sw.take_screenshot.side_effect = capture
        data = self.run_observe()
        self.assertEqual(data['retried'], {'count': 1, 'reason': 'CAMERA_CHANGED', 'views': ['right']})
        self.assertEqual(self.shots, 3)
        self.assertEqual([frame['view'] for frame in data['images']], ['front', 'right'])


class AdviceTests(unittest.TestCase):
    def test_a_stale_plan_source_names_the_save_that_renews_it(self):
        actions = recovery_actions('PLAN_SOURCE_STALE', 'execute_model_code',
                                   {'document_path': 'D:/x/a.SLDPRT', 'mode': 'analyze'}, {})
        self.assertEqual(actions[0]['tool'], 'expert_tools')
        self.assertEqual(actions[0]['arguments']['name'], 'save_document')
        self.assertEqual(actions[0]['arguments']['arguments'], {'document_path': 'D:/x/a.SLDPRT'})
        self.assertEqual(actions[1]['arguments']['explain'], True)
        jsonschema.validate(actions[1]['arguments'], server._full_tool('get_model_context').inputSchema)

    def test_a_view_that_changed_twice_is_asked_again_for_the_current_state(self):
        actions = recovery_actions('OBSERVATION_STATE_CHANGED', 'observe_model',
                                   {'document_path': 'D:/x/a.SLDASM', 'expected_revision': 'old',
                                    'directory': 'D:/x/v', 'views': ['front']}, {'current_revision': 'new'})
        self.assertEqual(actions[0]['tool'], 'observe_model')
        self.assertEqual(actions[0]['arguments']['expected_revision'], 'current')
        self.assertEqual(actions[0]['arguments']['views'], ['front'])

    def test_every_unsaved_part_is_named_with_its_save(self):
        actions = dirty_actions('D:/x/a.SLDASM', assembly=True, unsaved=['D:/x/p.SLDPRT', 'D:/x/q.SLDPRT'])
        self.assertEqual([item['arguments']['arguments']['document_path'] for item in actions[:3]],
                         ['D:/x/p.SLDPRT', 'D:/x/q.SLDPRT', 'D:/x/a.SLDASM'])


    def test_the_calls_a_refusal_names_stand_in_one_place(self):
        # Live 27.12.2026: an export of an assembly changed by hand answered recommended_actions [] beside the calls.
        calls = dirty_actions('D:/x/a.SLDASM', assembly=True)
        result = {'success': False, 'error_name': 'DOCUMENT_DIRTY', 'data': {'error': {
            'code': 'DOCUMENT_DIRTY', 'recommended_actions': [], 'details': {'dirty_reason': 'manual_changes',
                                                                              'recommended_actions': list(calls)}}}}
        error = attach_recovery('export_model', {'document_path': 'D:/x/a.SLDASM'}, result)['data']['error']
        self.assertEqual(error['recommended_actions'], calls)
        self.assertEqual(error['details'], {'dirty_reason': 'manual_changes'})


class AffectedAssemblyTests(AssemblyCase):
    def test_open_assemblies_with_the_part_and_their_revision(self):
        doc = self.assembly()
        doc.Visible = True
        doc.GetType = lambda: 2
        other = Model(self.folder / 'alone.SLDPRT')
        other.Visible = True
        automation = SimpleNamespace(app=SimpleNamespace(GetDocuments=lambda: [other, doc]))
        found = refresh.affected_assemblies(automation, str(self.pin))
        self.assertEqual([item['document_path'] for item in found], [str(self.asm)])
        self.assertEqual(found[0]['revision'], self.revision())
        self.assertEqual(refresh.affected_assemblies(automation, str(self.folder / 'none.SLDPRT')), [])

    def test_the_answer_of_an_edit_names_them(self):
        result = {'success': True, 'data': {'status': 'NATIVE_GEOMETRY_UPDATED', 'document': str(self.pin)}}
        found = [{'document_path': str(self.asm), 'revision': 'r'}]
        with patch.object(server, 'sw_automation', SimpleNamespace(_sw_app=object(), _auto_saved=None)), \
                patch.object(refresh, 'affected_assemblies', return_value=found):
            server._note_other_documents('execute_model_code', {}, result)
        self.assertEqual(result['data']['affected_assemblies'], found)

    def test_an_analyze_or_a_failure_asks_nothing(self):
        for result in ({'success': True, 'data': {'status': 'ANALYZED', 'document': str(self.pin)}},
                       {'success': False, 'data': {'status': 'NATIVE_GEOMETRY_UPDATED', 'document': str(self.pin)}}):
            with patch.object(server, 'sw_automation', SimpleNamespace(_sw_app=object(), _auto_saved=None)), \
                    patch.object(refresh, 'affected_assemblies', side_effect=AssertionError('not needed')):
                server._note_other_documents('execute_model_code', {}, result)


class PartsTests(AssemblyCase):
    """34 parts of an assembly in one answer."""

    def setUp(self):
        super().setUp()
        self.wrong = {}
        started = patch('solidworks_mcp.automation.feature_health.whats_wrong',
                        side_effect=lambda automation, model: self.wrong.get(model.path, []))
        started.start()
        self.addCleanup(started.stop)
        for name in ('read_scope',):
            started = patch.object(parts_state, name, side_effect=lambda automation: nullcontext())
            started.start()
            self.addCleanup(started.stop)
        started = patch('solidworks_mcp.automation.rebuild_dialogs.rebuild_dialogs_suppressed',
                        side_effect=lambda automation: nullcontext())
        started.start()
        self.addCleanup(started.stop)

    def test_the_part_with_an_error_is_named(self):
        self.wrong[str(self.pin)] = [{'feature': 'Cut1', 'code': 31, 'warning': False, 'type': 'Cut'}]
        section = parts_state.parts_health(self.automation, self.assembly())
        self.assertFalse(section['healthy'])
        self.assertEqual(section['with_errors'], ['pin.SLDPRT'])
        pin = next(item for item in section['items'] if item['file'] == 'pin.SLDPRT')
        self.assertEqual((pin['errors'], pin['bodies'], pin['faces'], pin['volume_mm3']),
                         ([{'feature': 'Cut1', 'code': 31}], 1, 6, 1000.))
        self.assertIn('1 with errors (pin.SLDPRT)', parts_state.parts_message(section))

    def test_a_rebuild_that_changes_a_part_is_named(self):
        model = self.models['pin']
        model.on_rebuild = lambda: setattr(model, 'solids', [Solid(volume=990.)])
        section = parts_state.parts_health(self.automation, self.assembly(), rebuild=True)
        self.assertEqual(section['changed_by_rebuild'], ['pin.SLDPRT'])
        pin = next(item for item in section['items'] if item['file'] == 'pin.SLDPRT')
        self.assertEqual((pin['before_rebuild']['volume_mm3'], pin['volume_mm3']), (1000., 990.))
        self.assertEqual(sorted(section['unsaved_now']), sorted([str(self.pin), str(self.block)]))
        self.assertEqual((model.rebuilt, self.models['block'].rebuilt), (1, 1))

    def test_two_components_of_one_file_are_one_part(self):
        doc = self.assembly()
        doc.items.append(component('pin-2', self.models['pin'], matrix16((9., 0., 0.))))
        section = parts_state.parts_health(self.automation, doc)
        self.assertEqual(section['count'], 2)
        self.assertEqual(next(item for item in section['items'] if item['file'] == 'pin.SLDPRT')['components'], 2)

    def test_revisions_of_every_part(self):
        self.pin.with_suffix('.shape.json').write_text(json.dumps({
            'native_file_sha256': hashlib.sha256(self.pin.read_bytes()).hexdigest(),
            'observed': {'revision': 'committed', 'state': {}}}), encoding='utf-8')
        with patch.object(shape_observation, 'document_revision', return_value='measured'), \
                patch('solidworks_mcp.automation.shape_parametric.read_record', return_value=None):
            found = {item['file']: item for item in parts_state.part_revisions(self.automation, self.assembly())}
        self.assertEqual((found['pin.SLDPRT']['revision'], found['pin.SLDPRT']['editable']), ('committed', True))
        self.assertEqual((found['block.SLDPRT']['revision'], found['block.SLDPRT']['editable']), ('measured', False))


class ProgramNameTests(AssemblyCase):
    """A caller names a component as the assembly program does (live 27.12.2026: compare_mesh knew no "Free", its
    component is NF_Free-1)."""

    def setUp(self):
        super().setUp()
        self.asm.with_suffix('.shape.json').write_text(json.dumps({
            'schema': 'solidworks-mcp/assembly-program/v1', 'names': {'Pin': 'pin-1', 'Block': 'block-1'}}))

    def test_both_names_find_the_component(self):
        doc = self.assembly()
        items = {str(item.Name2): item for item in doc.GetComponents(False)}
        doc.GetComponentByName = items.get
        for name in ('Pin', 'pin-1'):
            self.assertIs(find_component(doc, name), items['pin-1'])
        self.assertIsNone(find_component(doc, 'Bolt'))
        self.assertEqual(reading.known_names(doc, ['Pin', 'block-1', 'Bolt', 'pin-1'], items),
                         ['pin-1', 'block-1', 'Bolt'])

    def test_an_assembly_without_a_program_knows_its_own_names_only(self):
        self.asm.with_suffix('.shape.json').unlink()
        self.assertEqual(reading.known_names(self.assembly(), ['Pin'], ['pin-1']), ['Pin'])

    def test_a_reference_mesh_goes_to_the_component_of_that_name(self):
        places = {'pin-1': {'part': 'pin', 'matrix': None, 'name': 'Axle'}, 'pin-2': {'part': 'pin', 'matrix': None}}
        self.assertEqual(matching('Axle', places), ['pin-1'])
        self.assertEqual(matching('pin', places), ['pin-1', 'pin-2'])


class SchemaTests(unittest.TestCase):
    def test_the_calls_pass_the_schemas(self):
        for name, call in (
                ('get_model_context', {'detail': 'revision', 'explain': True}),
                ('get_model_context', {'detail': 'revision', 'parts': True, 'document_path': 'D:/x/a.SLDASM'}),
                ('get_model_context', {'detail': 'revision', 'include_source': True}),
                ('feature_health', {'document_path': 'D:/x/a.SLDASM', 'parts': True, 'rebuild': True})):
            with self.subTest(name=name, call=call):
                jsonschema.validate(call, server._full_tool(name).inputSchema)

    def test_explain_and_parts_need_the_revision_detail(self):
        from solidworks_mcp.tool_registry import dispatch_new_tool
        automation = SimpleNamespace(_error=lambda code, message, **kw: {'success': False, 'error_name': code})
        automation.get_model_context = lambda include_source=False, document_path=None: self.fail('not called')
        for key in ('explain', 'parts'):
            answer = dispatch_new_tool(automation, 'get_model_context', {key: True})
            self.assertEqual(answer['error_name'], 'INVALID_ARGUMENT')

    def test_the_revision_call_passes_the_source_on(self):
        """include_source and source_path go with detail=revision."""
        from solidworks_mcp.tool_registry import dispatch_new_tool
        automation = Mock()
        automation.model_revision.return_value = {'success': True, 'data': {}}
        dispatch_new_tool(automation, 'get_model_context', {
            'detail': 'revision', 'document_path': 'D:/x/a.SLDPRT', 'source_path': 'D:/x/a.py',
            'include_source': False, 'check_edit_compatibility': False})
        automation.model_revision.assert_called_once_with(document_path='D:/x/a.SLDPRT', source_path='D:/x/a.py')


if __name__ == '__main__':
    unittest.main()
