"""The part record, edits of large parts, kept failed builds and the stable revision (27.12.2026), COM-free.

The native checks are tests/live_records.py.
"""
import base64
import copy
import hashlib
import json
import os
import tempfile
import unittest
import zlib
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

os.environ['SOLIDWORKS_MCP_AUTO_RESTART_ABOVE_GB'] = 'off'

from solidworks_mcp import record_codec  # noqa: E402
from solidworks_mcp.automation import SolidWorksAutomation  # noqa: E402
from solidworks_mcp.automation import failed_build, revision_state, shape_parametric  # noqa: E402
from solidworks_mcp.automation.tree_state import TreeState  # noqa: E402
from solidworks_mcp.error_actions import attach_recovery  # noqa: E402
from solidworks_mcp.shape_equations import topology  # noqa: E402
from solidworks_mcp.shape_freeform import spline_array, spline_samples  # noqa: E402
from solidworks_mcp.shape_program import ProgramError, run_program  # noqa: E402

CODE = '''H = model.parameter("H", 40)
plate = model.prism("Plate", [(-30, -3), (30, -3), (30, 3), (-30, 3)], H)
pins = []
for i in range(6):
    pins.append(model.tube("Pin" + str(i), [(i * 8 - 20, 0, 0), (i * 8 - 20, H / 2, 0)], 1.5))
model.combine("Body", [plate] + pins)
'''


class Properties:
    """ICustomPropertyManager of a part: Add3, Get6 (value at [1]) and Delete2."""

    def __init__(self):
        self.values = {}

    def Add3(self, name, kind, value, overwrite):
        self.values[name] = value
        return 0

    def Get6(self, name, cached):
        return 0, self.values.get(name, ''), '', False, False

    def Delete2(self, name):
        self.values.pop(name, None)
        return 0


def record_of(code=CODE, parameters=None):
    program = run_program(code, parameters)
    specs = record_codec.planned(program)
    return {'schema_version': 2, 'model_id': 'm', 'revision': 'r', 'program': program, 'source': code,
            'native': {'recipe_topology': topology(specs), 'components': {n['id']: {} for n in program['nodes']}}}


class RecordTests(unittest.TestCase):
    """Version 3 of the record, version 2 still read, the size told before the build."""

    def store(self, record, manager=None):
        manager = manager or Properties()
        doc = SimpleNamespace(GetPathName='C:/part.SLDPRT')
        with patch.object(shape_parametric, 'property_manager', return_value=manager):
            use = shape_parametric.write_record(doc, record)
            shape_parametric._record_cache.clear()
            back = shape_parametric.read_record(doc, use_cache=False)
        return manager, use, back

    def test_a_record_comes_back_to_the_byte(self):
        record = record_of()
        manager, use, back = self.store(record)
        self.assertEqual(record_codec.dumps(back), record_codec.dumps(record))
        header = json.loads(manager.values['ShapeProgramRecord'])
        self.assertEqual(header['version'], 3)
        self.assertEqual(header['chunks'], len(manager.values) - 1)
        self.assertEqual(use['used'], sum(len(v) for k, v in manager.values.items() if k.startswith('ShapeProgramData')))

    def test_the_numbers_of_literals_and_expressions_are_kept(self):
        # 1 and 1.0, a value that is a literal in the source, and an expression: each must come back as it was.
        program = {'nodes': [{'id': 'A', 'kind': 'box', 'geometry': {'w': 1, 'h': 1.0, 'd': 2.5}},
                             {'id': 'B', 'kind': 'box', 'geometry': {'w': 3.0}}],
                   'source_graph': {'nodes': [
                       {'id': 'A', 'kind': 'box', 'geometry': {'w': {'op': 'literal', 'args': [1]},
                                                              'h': {'op': 'literal', 'args': [1.0]},
                                                              'd': {'op': 'literal', 'args': [2.5]}}},
                       {'id': 'B', 'kind': 'box', 'geometry': {'w': {'op': 'mul', 'args': [
                           {'op': 'parameter', 'args': ['H']}, {'op': 'literal', 'args': [2]}]}}}]}}
        record = {'program': program, 'native': {}, 'source': ''}
        packed = record_codec.pack(record)
        self.assertEqual(packed['program']['nodes'][0], 'A')          # equal to its source: only its name is kept
        self.assertEqual(packed['program']['nodes'][1], program['nodes'][1])
        text, checksum, raw = record_codec.encode(record)
        self.assertEqual(record_codec.decode(text, 3, checksum), raw)
        self.assertIn(b'"w":1,"h":1.0', raw)

    def test_a_version_2_record_is_read_and_becomes_version_3(self):
        record = record_of(CODE.replace('range(6)', 'range(60)'))
        raw = record_codec.dumps(record).encode()
        text = base64.b64encode(zlib.compress(raw)).decode()
        manager = Properties()
        chunks = [text[i:i + 1000] for i in range(0, len(text), 1000)]
        for i, chunk in enumerate(chunks):
            manager.Add3(f'ShapeProgramData{i:03d}', 30, chunk, 2)
        manager.Add3('ShapeProgramRecord', 30, json.dumps(
            {'version': 2, 'chunks': len(chunks), 'sha256': hashlib.sha256(raw).hexdigest()}), 2)
        doc = SimpleNamespace(GetPathName='C:/old.SLDPRT')
        with patch.object(shape_parametric, 'property_manager', return_value=manager):
            shape_parametric._record_cache.clear()
            old = shape_parametric.read_record(doc, use_cache=False)
        self.assertEqual(record_codec.dumps(old), record_codec.dumps(record))
        self.store(old, manager)
        header = json.loads(manager.values['ShapeProgramRecord'])
        self.assertEqual(header['version'], 3)
        # Version 3 is shorter: the last properties of the version 2 record are gone.
        self.assertLess(header['chunks'], len(chunks))
        self.assertEqual(len(manager.values), header['chunks'] + 1)

    def test_a_damaged_record_is_not_read(self):
        manager, _, _ = self.store(record_of())
        manager.values['ShapeProgramData000'] = manager.values['ShapeProgramData000'][:-8] + 'AAAAAAAA'
        with patch.object(shape_parametric, 'property_manager', return_value=manager):
            shape_parametric._record_cache.clear()
            with self.assertRaises(ProgramError) as caught:
                shape_parametric.read_record(SimpleNamespace(GetPathName='C:/bad.SLDPRT'), use_cache=False)
        self.assertEqual(caught.exception.code, 'NATIVE_RECORD_INVALID')

    def test_the_size_is_told_before_the_build(self):
        program = run_program(CODE)
        use = record_codec.forecast(program, CODE)
        self.assertTrue(use['estimated'])
        self.assertEqual(use['limit'], 1_024_000)
        record = record_of()
        real = len(record_codec.encode(record)[0])
        corrected = record_codec.forecast(run_program(CODE, {'H': 50}), CODE, before=record)
        # The real size of the part before an edit corrects the estimate: a new parameter value changes little.
        self.assertAlmostEqual(corrected['used'] / real, 1, delta=.03)

    def test_a_record_that_cannot_fit_stops_the_build_before_solidworks(self):
        service = SolidWorksAutomation()
        nothing = AssertionError('SolidWorks was asked')
        with tempfile.TemporaryDirectory() as folder, patch.object(record_codec, 'MAX_CHUNKS', 1), \
                patch.object(service, 'connect', side_effect=nothing), \
                patch.object(service, 'create_new_part', side_effect=nothing):
            answer = service.execute_model_code(CODE, mode='create', output_path=str(Path(folder) / 'Big.SLDPRT'))
            self.assertEqual(os.listdir(folder), [])
        error = answer['data']['error']
        self.assertEqual(error['code'], 'RECORD_LIMIT')
        self.assertFalse(error['details']['native_mutation_started'])
        self.assertGreater(error['details']['share'], 1)

    def test_a_nearly_full_record_is_a_warning_of_the_draft(self):
        service = SolidWorksAutomation()
        use = record_codec.forecast(run_program(CODE), CODE)
        with patch.object(record_codec, 'CHUNK_CHARS', 1), \
                patch.object(record_codec, 'MAX_CHUNKS', round(use['used'] / .9)):
            answer = service.execute_model_code(CODE)
        self.assertIn('RECORD_NEARLY_FULL', [w['code'] for w in answer['data']['warnings']])
        self.assertAlmostEqual(answer['data']['record']['share'], .9, delta=.01)
        self.assertNotIn('RECORD_NEARLY_FULL', [w['code'] for w in service.execute_model_code(CODE)['data']['warnings']])


class Feature:
    """A feature of a fake tree that counts how often it is asked."""

    def __init__(self, log, name, kind='ProfileFeature', error=0, visible=1):
        self.log, self.Name, self.GetTypeName2, self.error, self._visible = log, name, kind, error, visible
        self.GetFirstSubFeature = None

    @property
    def Visible(self):
        return self._visible

    def GetErrorCode2(self):
        self.log.append(('error', self.Name))
        return self.error, False

    def Select2(self, append, mark):
        self.log.append(('select', self.Name))
        self.doc.selected = (self.doc.selected if append else []) + [self]
        return True


class Doc:
    def __init__(self, features):
        self.features, self.selected, self.blanked = features, [], []
        for feature in features:
            feature.doc = self

    def ClearSelection2(self, _):
        self.selected = []

    def BlankSketch(self):
        self.blanked.append(('sketch', [f.Name for f in self.selected]))
        for f in self.selected:
            f._visible = 1

    def BlankRefGeom(self):
        self.blanked.append(('geometry', [f.Name for f in self.selected]))
        for f in self.selected:
            f._visible = 1


class TreeStateTests(unittest.TestCase):
    """A tree of 500 features read once; only what is shown is hidden."""

    def setUp(self):
        self.log = []
        self.features = [Feature(self.log, f'Sketch{i}', 'ProfileFeature') for i in range(300)] + \
                        [Feature(self.log, f'Plane{i}', 'RefPlane') for i in range(100)] + \
                        [Feature(self.log, f'Cut{i}', 'ICE') for i in range(100)]
        self.doc = Doc(self.features)
        self.automation = SimpleNamespace(
            app=SimpleNamespace(CommandInProgress=False), _walk_features=lambda doc, include_sub: iter(doc.features),
            _find_feature=lambda doc, name: next((f for f in doc.features if f.Name == name), None))

    def test_every_error_is_read_once_and_nothing_hidden_is_selected(self):
        state = TreeState(self.automation, self.doc)
        state.health([f.Name for f in self.features])
        state.hide([f.Name for f in self.features[:400]])
        self.assertEqual(len([entry for entry in self.log if entry[0] == 'error']), 500)
        self.assertEqual([entry for entry in self.log if entry[0] == 'select'], [])
        self.assertEqual(self.doc.blanked, [])
        self.assertEqual(state.types['Plane3'], 'RefPlane')

    def test_a_sketch_and_a_plane_someone_shows_are_hidden(self):
        self.features[7]._visible = 2
        self.features[8]._visible = 2
        self.features[305]._visible = 2
        state = TreeState(self.automation, self.doc)
        hidden = state.hide([f.Name for f in self.features[:400]])
        self.assertEqual(sorted(hidden), ['Plane5', 'Sketch7', 'Sketch8'])
        self.assertEqual({f._visible for f in self.features}, {1})
        self.assertEqual({kind for kind, _ in self.doc.blanked}, {'sketch', 'geometry'})

    def test_an_error_and_a_missing_feature_stop_the_edit(self):
        self.features[450].error = 34
        state = TreeState(self.automation, self.doc)
        with self.assertRaises(ProgramError) as caught:
            state.health(['Sketch1', 'Cut50', 'Gone'])
        self.assertEqual(caught.exception.code, 'NATIVE_REBUILD_FAILED')
        self.assertEqual([(item['feature'], item['code']) for item in caught.exception.details['features']],
                         [('Cut50', 34), ('Gone', 'MISSING')])


class SplineTests(unittest.TestCase):
    """One spline is computed once, for all its points together."""

    def test_the_curve_passes_through_its_points_and_is_remembered(self):
        points = [(-6, 25), (6, 25), (6, 35), (-6, 35)]
        ring = spline_array(points, closed=True, steps=256)
        self.assertIs(ring, spline_array(points, closed=True, steps=256))
        np.testing.assert_allclose(ring[::256], points, atol=1e-12)
        x, y = ring.T
        self.assertAlmostEqual(abs((x * np.roll(y, -1) - np.roll(x, -1) * y).sum()) / 2, 184.555, places=2)
        with self.assertRaises(ValueError):
            ring[0] = 0                              # shared by everyone who asks for this curve
        line = spline_samples([(0, 0, 0), (3, 0, 4)], steps=4)
        self.assertEqual(line[-1], (3.0, 0.0, 4.0))
        self.assertEqual(len(line), 5)


class RevisionTests(unittest.TestCase):
    """The noise of a rebuild is no change, a tenth of a micron more is."""

    def setUp(self):
        revision_state._states.clear()
        self.folder = tempfile.TemporaryDirectory()
        self.path = str(Path(self.folder.name) / 'Part.SLDPRT')
        self.state = {'path': self.path, 'configuration': 'Default', 'feature_count': 12, 'revision': 'r',
                      'parameters': {'H': 10.0},
                      'bodies': {'Body': [6, [0.0, 0.0, 0.0, 10.0, 20.0, 30.0], 6000.0, 2200.0, [5.0, 10.0, 15.0]]}}

    def tearDown(self):
        self.folder.cleanup()

    def moved(self, **change):
        state = copy.deepcopy(self.state)
        body = state['bodies']['Body']
        body[1][3] += change.pop('extent', 0)
        body[2] += change.pop('volume', 0)
        state.update(change)
        return state

    def test_a_rebuild_keeps_the_revision(self):
        first = revision_state.stable_revision(self.state)
        self.assertEqual(first, revision_state.digest(self.state))
        # A coordinate on a rounding step falls to the other side of it: 0.0001 mm.
        for change in ({'extent': 1e-4}, {'extent': -1e-4}, {'volume': .001}):
            self.assertEqual(revision_state.stable_revision(self.moved(**change)), first, change)

    def test_a_real_change_changes_it(self):
        first = revision_state.stable_revision(self.state)
        for change in ({'extent': 1e-3}, {'volume': 1.}, {'feature_count': 13}, {'parameters': {'H': 10.001}},
                       {'configuration': 'Other'}):
            revision_state._states.clear()
            revision_state.stable_revision(self.state)
            self.assertNotEqual(revision_state.stable_revision(self.moved(**change)), first, change)

    def test_slow_drift_does_not_hide_a_change(self):
        # Every step is noise against the last one remembered: the state remembered is the first, not the latest.
        first = revision_state.stable_revision(self.state)
        self.assertEqual(revision_state.stable_revision(self.moved(extent=1.5e-4)), first)
        self.assertNotEqual(revision_state.stable_revision(self.moved(extent=3e-4)), first)

    def test_the_sidecar_carries_the_state_to_another_process(self):
        entry = revision_state.observed_entry(self.state)
        Path(self.path).with_suffix('.shape.json').write_bytes(json.dumps({'observed': entry}).encode())
        revision_state._states.clear()
        self.assertEqual(revision_state.stable_revision(self.moved(extent=1e-4)), entry['revision'])
        report = revision_state.explain(self.path, self.moved(extent=.5, volume=100.))
        self.assertEqual(report['changed'], {'bodies': {'Body': ['extents', 'volume']}})
        self.assertEqual(report['committed_revision'], entry['revision'])

    def test_the_file_of_the_last_commit_is_recognised(self):
        path = Path(self.path)
        path.write_bytes(b'part')
        self.assertFalse(revision_state.committed_bytes(path))
        path.with_suffix('.shape.json').write_bytes(json.dumps(
            {'native_file_sha256': hashlib.sha256(b'part').hexdigest()}).encode())
        self.assertTrue(revision_state.committed_bytes(path))
        path.write_bytes(b'changed by hand')
        self.assertFalse(revision_state.committed_bytes(path))


class HandEditTests(unittest.TestCase):
    """A part saved by somebody else is compared whole with its program before a delivery."""

    RECORD = {'program': {'parameters': {'size': {'value': 20., 'unit': 'mm'}, 'share': {'value': .5, 'unit': 'ratio'}}},
              'native': {'feature_inventory': {'Box': 'Extrusion', 'Box_Sketch': 'ProfileFeature', 'Cut': 'Cut'},
                         'curves': [{'sketch': 'Vase_1', 'persistent_id': 'a', 'mode': '2d', 'xyz': ['t', 't^2', '']},
                                    {'sketch': 'Vase_2', 'persistent_id': 'b', 'mode': '2d', 'xyz': ['t', 't^3', '']}],
                         'feature_refs': {'Box': 'x', 'Cut': 'y'},
                         'parameter_bindings': {'size': {'global_index': 0}, 'share': {'global_index': 1}}}}

    def changes(self, inventory=None, curves=None, lost=(), equations=('"size" = 20mm', '"share" = 0.5')):
        from solidworks_mcp.automation import hand_edits, shape_parametric
        curves = {'a': ('t', 't^2'), 'b': ('t', 't^3'), **(curves or {})}

        def restore(doc, reference):
            if reference in lost:
                raise ProgramError('NATIVE_MAPPING_STALE', 'gone')
            return SimpleNamespace(GetEquationParameters2=lambda: (True, *curves.get(reference, ('', '')), '', 0., 1.))
        manager = SimpleNamespace(GetCount=len(equations), Equation=lambda index: equations[index])
        doc = SimpleNamespace(GetEquationMgr=manager)
        with patch.object(shape_parametric, 'feature_inventory',
                          return_value=inventory or self.RECORD['native']['feature_inventory']), \
             patch.object(shape_parametric, 'restore', side_effect=restore), \
             patch('solidworks_mcp.automation.com_utils.typed', side_effect=lambda value, interface: value):
            return hand_edits.compared(None, doc, self.RECORD)

    def test_an_untouched_part_differs_in_nothing(self):
        self.assertEqual(self.changes(), {})
        self.assertEqual(self.changes({**self.RECORD['native']['feature_inventory'], 'Wheels': 'FtrFolder'}), {})

    def test_every_kind_of_change_is_named(self):
        inventory = {'Box': 'Extrusion', 'Box_Sketch': 'ProfileFeature', 'Fillet1': 'Fillet'}
        found = self.changes(inventory, {'b': ('t', 't^4')}, lost={'x'},
                             equations=('"size" = 25mm', '"share" = "size" / 40'))
        self.assertEqual(found, {
            'added': ['Fillet1'], 'removed': ['Cut'], 'curves': ['Vase_2'], 'lost': ['Box'],
            'parameters': ['share: 0.5 in the program, "size" / 40 in the part', 'size: 20 in the program, 25 in the part']})
        from solidworks_mcp.automation.hand_edits import warning_of
        told = warning_of(found)
        self.assertEqual(told['code'], 'PART_CHANGED_BY_HAND')
        self.assertIn('1 feature added (Fillet1)', told['message'])
        self.assertIn('2 parameters changed (share: ', told['message'])
        self.assertEqual(told['parameters'], found['parameters'])
        self.assertIsNone(warning_of({}))

    def test_a_committed_file_is_not_read(self):
        from solidworks_mcp.automation import hand_edits, revision_state
        sw = SimpleNamespace(app=None)
        with patch.object(revision_state, 'committed_bytes', return_value=True), \
             patch.object(hand_edits, 'compared', side_effect=AssertionError('the tree was read')):
            self.assertEqual(hand_edits.before_delivery(sw, None, 'p.SLDPRT', 'sha', self.RECORD), [])
        self.assertEqual(hand_edits.before_delivery(sw, None, 'p.SLDPRT', 'sha', None), [])     # no program
        with patch.object(revision_state, 'committed_bytes', return_value=False), \
             patch('solidworks_mcp.automation.com_utils.read_scope', side_effect=lambda sw: nullcontext()):
            with patch.object(hand_edits, 'compared', return_value={'added': ['Fillet1']}):
                told = hand_edits.before_delivery(sw, None, 'p.SLDPRT', 'sha', self.RECORD)
            self.assertEqual([item['code'] for item in told], ['PART_CHANGED_BY_HAND'])
            with patch.object(hand_edits, 'compared', side_effect=RuntimeError('busy')):
                self.assertEqual(hand_edits.before_delivery(sw, None, 'p.SLDPRT', 'sha', self.RECORD), [])


class FailedBuildTests(unittest.TestCase):
    """What a failed create built stays."""

    def test_only_what_the_failed_component_left_is_cleared(self):
        entry = lambda name, kind: SimpleNamespace(name=name, type=kind)
        tree = [entry('Front Plane', 'RefPlane'), entry('Origin', 'OriginProfileFeature'),
                entry('Solid Bodies', 'SolidBodyFolder'), entry('Lights and Cameras', 'EnvFolder'),
                entry('ShapeParameters', 'ProfileFeature'), entry('Plate_Profile', 'ProfileFeature'),
                entry('Plate', 'ICE'), entry('Plate_Profile<2>', 'ProfileFeature'), entry('Cut_Profile', 'ProfileFeature'),
                entry('Boss-Extrude7', 'ICE')]
        base = {'Front Plane', 'Origin', 'Solid Bodies', 'ShapeParameters'}
        self.assertEqual(failed_build.leftovers(tree, base, {'Plate', 'Plate_Profile'}),
                         ['Boss-Extrude7', 'Cut_Profile'])

    def test_the_record_of_a_failed_build_describes_what_is_there(self):
        program = run_program(CODE)
        done = {'Plate', 'Pin0', 'Pin1'}
        reduced = failed_build.finished_program(program, done)
        self.assertEqual([n['id'] for n in reduced['nodes']], ['Plate', 'Pin0', 'Pin1'])
        self.assertNotEqual(reduced['program_hash'], program['program_hash'])
        self.assertEqual(len(program['nodes']), 8)
        record_codec.planned(reduced)                # its native recipes can be planned: an edit can start from it

    def test_the_answer_says_how_to_go_on(self):
        details = {'failed_build': {'kept': True, 'path': 'C:/x/Big.failed.SLDPRT', 'components_built': 41}}
        result = {'success': False, 'data': {'error': {'code': 'NATIVE_RECIPE_FAILED', 'details': details}}}
        attach_recovery('execute_model_code', {'mode': 'create', 'output_path': 'C:/x/Big.SLDPRT'}, result)
        last = result['data']['error']['recommended_actions'][-1]
        self.assertEqual(last['arguments'], {'mode': 'create', 'output_path': 'C:/x/Big.SLDPRT', 'resume': True})
        self.assertIn('41 components', last['why'])

    def test_resume_without_a_failed_build_is_refused_before_solidworks(self):
        service = SolidWorksAutomation()
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(service, 'connect', side_effect=AssertionError('SolidWorks was asked')):
            answer = service.execute_model_code(CODE, mode='create', resume=True,
                                                output_path=str(Path(folder) / 'New.SLDPRT'))
            self.assertEqual(answer['data']['error']['code'], 'NO_FAILED_BUILD')
            answer = service.execute_model_code(CODE, resume=True)
            self.assertEqual(answer['data']['error']['code'], 'INVALID_ARGUMENT')

    def test_the_tool_takes_resume(self):
        import jsonschema
        from solidworks_mcp import server
        jsonschema.validate({'mode': 'create', 'output_path': 'C:/a.SLDPRT', 'code': 'x', 'resume': True},
                            server._full_tool('execute_model_code').inputSchema)


class PlaneTests(unittest.TestCase):
    """A point given to half a micron lies on the plane and is drawn on it."""

    def test_a_point_a_hair_off_the_plane_is_projected(self):
        program = run_program("model.outline('O', 'Top', [('line', (0, 0.0006, 0), (10, 0, 0)), "
                              "('line', (10, 0, 0), (0, 0, 10)), ('line', (0, 0, 10), (0, 0.0006, 0))], coords='model')")
        spec = record_codec.planned(program)[0]
        points = [p for loop in spec['freeform']['loops'] for item in loop for p in item['points']]
        self.assertEqual({p[1] for p in points}, {0.0})


if __name__ == '__main__':
    unittest.main()
