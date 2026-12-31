"""STL from SolidWorks' own tessellation: one 3MF of all bodies, faces of a body as the fallback.

The fake SolidWorks reproduces what SW2026 SP2.1 did live (29.11.2026):
- a write of swSTLQuality=Custom is ignored; a tolerance write switches the quality to Custom, and
  Fine recomputes deviation and angle from the model;
- the deviation is kept on SolidWorks' own grid and rounded up to it (2e-5 reads 2.0015e-5);
- a 3MF of the part holds one mesh object per visible body, in model coordinates, referenced by
  a components object of the build item;
- an STL of selected faces holds exactly those faces, written with an upper-case .STL extension.
"""
import bisect
import json
import os
import struct
import tempfile
import unittest
import zipfile
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from solidworks_mcp.automation import SolidWorksAutomation
from solidworks_mcp.automation import com_utils, export_options, model_inspection, native_stl
from solidworks_mcp.mesh_acceptance import inspect_mesh
from solidworks_mcp.shape_program import ProgramError

FINE = (2.368735608533112e-05, 0.17453292519943336)
COARSE = (6.147432888812125e-05, 0.5235987755983)
GRID = [1e-6 * 1.0015 ** k for k in range(4000)]
VERTICES = np.array([[0., 0, 0], [1., 0, 0], [0, 1., 0], [0, 0, 1.]])
FACES = np.array([[0, 2, 1], [0, 1, 3], [0, 3, 2], [1, 2, 3]])
TETRA = VERTICES[FACES]


def snap(value):
    return GRID[min(bisect.bisect_left(GRID, float(value) * (1 - 1e-12)), len(GRID) - 1)]


class App:
    def __init__(self, quality=2):
        self.CommandInProgress = False
        self.toggles = {69: True, 70: True, 71: False, 73: False, 191: False,
                        636: True, 637: False, 638: False, 643: False}
        self.ints = {78: quality, 211: 0}
        self.doubles = {2: FINE[0], 3: FINE[1]} if quality != 3 else {2: snap(5e-5), 3: .2}
        self.stuck = set()

    def GetUserPreferenceToggle(self, ident):
        return self.toggles[ident]

    def SetUserPreferenceToggle(self, ident, value):
        if ident not in self.stuck:
            self.toggles[ident] = bool(value)
        return True

    def GetUserPreferenceIntegerValue(self, ident):
        return self.ints[ident]

    def SetUserPreferenceIntegerValue(self, ident, value):
        if ident == 78:
            if int(value) == 3:
                return True             # ignored, as on SW2026
            self.ints[78] = int(value)
            self.doubles[2], self.doubles[3] = FINE if int(value) == 2 else COARSE
            return True
        self.ints[ident] = int(value)
        return True

    def GetUserPreferenceDoubleValue(self, ident):
        return self.doubles[ident]

    def SetUserPreferenceDoubleValue(self, ident, value):
        self.doubles[ident] = snap(value) if ident == 2 else float(value)
        self.ints[78] = 3
        return True

    def prefs(self):
        return dict(self.toggles), dict(self.ints), {k: round(v, 15) for k, v in self.doubles.items()}


class Face:
    def __init__(self, body, triangle):
        self.body, self.triangle = body, triangle


class Body:
    def __init__(self, doc, name, offset, in_3mf=True, local=False):
        self.doc, self.Name, self.offset = doc, name, np.asarray(offset, float)
        self.in_3mf, self.local = in_3mf, local
        self.faces = [Face(self, TETRA[i] + self.offset) for i in range(4)]

    def GetFaces(self):
        return list(self.faces)

    def GetExtremePoint(self, x, y, z):
        points = VERTICES + self.offset
        direction = np.array([x, y, z])
        best = points[int(np.argmax(points @ direction))]
        return (True, *(best * .001))

    def GetMassProperties(self, density):
        return [0., 0., 0., (1 / 6) * 1e-9, 0., 0.]


class Manager:
    def __init__(self, doc):
        self.doc = doc

    def CreateSelectData(self):
        return SimpleNamespace(Mark=0)

    def GetSelectedObjectCount2(self, mark):
        return len(self.doc.selection)

    def GetSelectedObjectType3(self, index, mark):
        return self.doc.selection[index - 1][1]

    def GetSelectedObject6(self, index, mark):
        return self.doc.selection[index - 1][0]

    def GetSelectedObjectMark(self, index):
        return self.doc.selection[index - 1][2]

    def AddSelectionListObjects(self, array, data):
        items = list(getattr(array, 'value', array))
        for item in items:
            self.doc.selection.append((item, 2 if isinstance(item, Face) else 76, getattr(data, 'Mark', 0)))
        return len(items)


def three_mf(path, bodies, unit='millimeter'):
    """The 3MF SolidWorks writes: one mesh object per body, a components object, one build item."""
    objects, components = [], []
    for index, body in enumerate(bodies):
        ident = index + 2
        vertices = VERTICES + (0 if body.local else body.offset)
        text = ''.join(f'<vertex x="{x:e}" y="{y:e}" z="{z:e}"/>' for x, y, z in vertices)
        tris = ''.join(f'<triangle v1="{a}" v2="{b}" v3="{c}"/>' for a, b, c in FACES)
        objects.append(f'<object id="{ident}" name="body{1000 + index}" type="model"><mesh><vertices>{text}'
                       f'</vertices><triangles>{tris}</triangles></mesh></object>')
        move = ' transform="1 0 0 0 1 0 0 0 1 {} {} {}"'.format(*body.offset) if body.local else ''
        components.append(f'<component objectid="{ident}"{move}/>')
    model = (f'<?xml version="1.0"?><model xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" '
             f'unit="{unit}"><resources>{"".join(objects)}<object id="1" name="whole" type="model"><components>'
             f'{"".join(components)}</components></object></resources><build><item objectid="1" '
             f'transform="1.000000 0.000000 0.000000 0.000000 1.000000 0.000000 0.000000 0.000000 1.000000 '
             f'0.000000 0.000000 0.000000"/></build></model>')
    with zipfile.ZipFile(path, 'w') as archive:
        archive.writestr('3D/3dmodel.model', model)
        archive.writestr('[Content_Types].xml', '<Types/>')


class Extension:
    def __init__(self, doc):
        self.doc = doc

    def SaveAs(self, path, version, options, data, errors, warnings):
        doc, app = self.doc, self.doc.app
        assert app.CommandInProgress, 'SaveAs outside the command scope'
        assert app.toggles[70] is False and app.toggles[191] is False, 'an STL dialog option is on'
        assert app.ints[78] == 3, 'the STL quality is not Custom'
        assert options == 1 and version == 0
        if str(path).lower().endswith('.3mf'):
            assert app.toggles[643] is False and app.toggles[636] is False, '3MF options not set'
            assert not doc.selection, 'a 3MF of the whole part is written without a selection'
            doc.saves.append(('3mf', None, app.doubles[2]))
            if doc.fail_3mf:
                return False
            three_mf(path, [body for body in doc.bodies if body.in_3mf])
            return True
        faces = [item for item, kind, _ in doc.selection]
        assert faces and all(isinstance(face, Face) for face in faces), 'bodies are never selected'
        doc.saves.append(('stl', faces[0].body.Name, app.doubles[2]))
        written = str(path)[:-4] + '.STL'
        with open(written, 'wb') as handle:
            handle.write(b'solid fake'.ljust(80, b'\0'))
            handle.write(struct.pack('<I', len(faces)))
            for face in faces:
                tri = face.triangle
                normal = np.cross(tri[1] - tri[0], tri[2] - tri[0])
                normal = normal / np.linalg.norm(normal)
                handle.write(struct.pack('<12fH', *normal, *tri[0], *tri[1], *tri[2], 0))
        return True


class Doc:
    def __init__(self, app):
        self.app, self.selection, self.saves, self.bodies, self.fail_3mf = app, [], [], [], False
        self.SelectionManager = Manager(self)
        self.Extension = Extension(self)

    def ClearSelection2(self, everything):
        self.selection = []


class NativeStlTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.dict(os.environ, {'LOCALAPPDATA': str(self.root / 'local')}))
        identity = lambda value, interface: value
        for module in (com_utils, export_options, native_stl, model_inspection):
            stack.enter_context(patch.object(module, 'typed', identity))
        self.automation = SolidWorksAutomation()

    def session(self, quality=2, bodies=(('A', 0., {}), ('B', 5., {}))):
        app = App(quality)
        self.automation._sw_app = app
        doc = Doc(app)
        doc.bodies = [Body(doc, name, [offset] * 3, **options) for name, offset, options in bodies]
        settings = self.automation._resolve_stl_settings({'quality': 'custom', 'deviation_mm': .02,
                                                          'angle_tolerance_deg': 10, 'max_triangles': 100}, 'mm')
        return app, doc, settings

    @staticmethod
    def facts(doc):
        return {body.Name: {'bbox': {'min': list(body.offset), 'max': list(body.offset + 1)}, 'volume': 1 / 6}
                for body in doc.bodies}

    def journal(self):
        directory = self.root / 'local' / 'SolidworksMCP' / 'preference-journal'
        return sorted(directory.glob('*.json')) if directory.is_dir() else []

    def scope(self, doc, settings, facts=True):
        return self.automation._stl_export_scope(doc, settings, bodies={b.Name: b for b in doc.bodies},
                                                 facts=self.facts(doc) if facts else None)

    def test_one_3mf_gives_every_body(self):
        app, doc, settings = self.session()
        original = app.prefs()
        with self.scope(doc, settings) as session:
            self.assertEqual(session.batch_report['matched'], 2)
            for body in doc.bodies:
                path = self.root / f'{body.Name}.stl'
                result = self.automation._export_body_stl(doc, body, path, settings)
                self.assertEqual(result['tessellation']['selection'], 'batch')
                self.assertEqual(result['triangles'], 4)
                written = self.automation._load_stl_triangles(str(path))
                np.testing.assert_allclose(written, TETRA + body.offset, atol=1e-6)
                box = {'min': list(body.offset), 'max': list(body.offset + 1)}
                self.assertTrue(inspect_mesh(written, 1 / 6, box, .02)['passed'])
        self.assertEqual([save[0] for save in doc.saves], ['3mf'])
        self.assertEqual(app.prefs(), original)
        self.assertEqual(session.restore_report['failed'], [])
        self.assertEqual(self.journal(), [])

    def test_component_transforms_are_applied(self):
        app, doc, settings = self.session(bodies=(('A', 0., {}), ('B', 5., {'local': True})))
        with self.scope(doc, settings) as session:
            path = self.root / 'B.stl'
            self.automation._export_body_stl(doc, doc.bodies[1], path, settings)
        np.testing.assert_allclose(self.automation._load_stl_triangles(str(path)), TETRA + 5., atol=1e-6)
        self.assertEqual(session.batch_report['matched'], 2)

    def test_the_session_measures_bodies_it_was_not_told_about(self):
        app, doc, settings = self.session()
        with self.scope(doc, settings, facts=False) as session:
            self.assertEqual(session.batch_report['matched'], 2)
            result = self.automation._export_body_stl(doc, doc.bodies[1], self.root / 'B.stl', settings)
        self.assertEqual(result['tessellation']['selection'], 'batch')

    def test_a_body_missing_from_the_3mf_is_written_from_its_faces(self):
        app, doc, settings = self.session(bodies=(('A', 0., {}), ('B', 5., {'in_3mf': False})))
        with self.scope(doc, settings) as session:
            self.assertEqual(session.batch_report['unmatched'], ['B'])
            result = self.automation._export_body_stl(doc, doc.bodies[1], self.root / 'B.stl', settings)
        self.assertEqual(result['tessellation']['selection'], 'faces')
        self.assertEqual(result['tessellation']['reason'], 'not in the 3MF of all bodies')
        self.assertEqual([save[:2] for save in doc.saves], [('3mf', None), ('stl', 'B')])
        # SolidWorks wrote .STL; the requested spelling is kept.
        self.assertEqual(sorted(p.name for p in self.root.iterdir() if p.suffix.lower() == '.stl'), ['B.stl'])

    def test_identical_bodies_in_one_place_are_not_guessed(self):
        app, doc, settings = self.session(bodies=(('A', 0., {}), ('A2', 0., {}), ('B', 5., {})))
        with self.scope(doc, settings) as session:
            self.assertEqual(session.batch_report['ambiguous'], ['A', 'A2'])
            first = self.automation._export_body_stl(doc, doc.bodies[0], self.root / 'A.stl', settings)
            third = self.automation._export_body_stl(doc, doc.bodies[2], self.root / 'B.stl', settings)
        self.assertEqual(first['tessellation']['selection'], 'faces')
        self.assertEqual(third['tessellation']['selection'], 'batch')

    def test_without_the_3mf_options_every_body_is_written_alone(self):
        app, doc, settings = self.session()
        app.stuck.add(643)
        app.toggles[643] = True
        with self.scope(doc, settings) as session:
            self.assertIn('sw3MFShowInfoOnSave', session.batch_report['skipped'])
            result = self.automation._export_body_stl(doc, doc.bodies[0], self.root / 'A.stl', settings)
        self.assertEqual(result['tessellation']['selection'], 'faces')
        self.assertEqual([save[0] for save in doc.saves], ['stl'])

    def test_a_failed_3mf_leaves_the_faces(self):
        app, doc, settings = self.session()
        doc.fail_3mf = True
        with self.scope(doc, settings) as session:
            self.assertIn('skipped', session.batch_report)
            result = self.automation._export_body_stl(doc, doc.bodies[0], self.root / 'A.stl', settings)
        self.assertEqual(result['tessellation']['selection'], 'faces')

    def test_a_retry_uses_the_faces_with_its_own_tolerances(self):
        app, doc, settings = self.session()
        with self.scope(doc, settings):
            trial = native_stl.retry_settings(settings)[1]
            result = self.automation._export_body_stl(doc, doc.bodies[0], self.root / 'A.stl', trial)
        self.assertEqual(result['tessellation']['selection'], 'faces')
        self.assertAlmostEqual(doc.saves[-1][2], snap(.012e-3))

    def test_the_inspection_reads_the_3mf_mesh_without_a_file(self):
        app, doc, settings = self.session()
        with self.scope(doc, settings):
            triangles = self.automation._body_stl_triangles(doc, doc.bodies[1], settings)
        np.testing.assert_allclose(triangles, TETRA + 5., atol=1e-6)
        self.assertEqual([save[0] for save in doc.saves], ['3mf'])

    def test_preserve_origin_false_moves_each_body_to_zero(self):
        app, doc, settings = self.session()
        moved = {**settings, 'preserve_origin': False}
        with self.automation._stl_export_scope(doc, moved, bodies={b.Name: b for b in doc.bodies},
                                               facts=self.facts(doc)):
            self.automation._export_body_stl(doc, doc.bodies[1], self.root / 'B.stl', moved)
        np.testing.assert_allclose(self.automation._load_stl_triangles(str(self.root / 'B.stl')), TETRA, atol=1e-6)

    def test_quality_follows_the_tolerances_and_fine_comes_back(self):
        app, doc, settings = self.session(quality=2)
        original = app.prefs()
        with self.scope(doc, settings) as session:
            self.assertEqual(app.ints[78], 3)
            entries = json.loads(self.journal()[0].read_text())['entries']
            # The quality is journaled first, so it is restored last (after the tolerances).
            self.assertEqual(entries[0]['name'], 'swSTLQuality')
            derived = {entry['name']: entry.get('derived_from') for entry in entries}
            self.assertEqual(derived['swSTLDeviation'], 'swSTLQuality')
            result = self.automation._export_body_stl(doc, doc.bodies[0], self.root / 'A.stl', settings)
            # The tolerance read back is reported, not the requested one.
            self.assertAlmostEqual(result['tessellation']['applied_options']['swSTLDeviation'], snap(2e-5))
        self.assertEqual(app.prefs(), original)
        self.assertIn('swSTLDeviation', session.restore_report['restored'])
        self.assertIn('sw3MFShowInfoOnSave', json.dumps(entries) + 'sw3MFShowInfoOnSave')
        self.assertEqual(self.journal(), [])

    def test_custom_quality_keeps_the_users_tolerances_exactly(self):
        app, doc, settings = self.session(quality=3)
        original = app.prefs()
        with self.scope(doc, settings):
            self.automation._export_body_stl(doc, doc.bodies[0], self.root / 'a.stl', settings)
        self.assertEqual(app.prefs(), original)

    def test_equal_tolerances_still_switch_the_quality_to_custom(self):
        app, doc, settings = self.session(quality=2)
        # The user's Fine already holds exactly the requested tolerances: nothing would be written.
        app.doubles[2], app.doubles[3] = 2e-5, settings['angle_tolerance_deg'] * np.pi / 180
        with patch.object(App, 'SetUserPreferenceDoubleValue',
                          lambda self, ident, value: (self.doubles.__setitem__(ident, float(value)),
                                                      self.ints.__setitem__(78, 3))[-1] or True):
            with self.scope(doc, settings):
                self.assertEqual(app.ints[78], 3)
                self.automation._export_body_stl(doc, doc.bodies[0], self.root / 'a.stl', settings)
        self.assertEqual(app.ints[78], 2)

    def test_the_users_selection_comes_back_with_its_mark(self):
        app, doc, settings = self.session()
        face = doc.bodies[1].faces[2]
        doc.selection = [(face, 2, 4)]
        with self.scope(doc, settings):
            self.automation._export_body_stl(doc, doc.bodies[0], self.root / 'a.stl', settings)
        self.assertEqual(doc.selection, [(face, 2, 4)])

    def test_a_dialog_option_that_does_not_stick_refuses_before_saveas(self):
        app, doc, settings = self.session()
        original = app.prefs()
        app.stuck.add(70)
        with self.assertRaises(ProgramError) as caught:
            with self.scope(doc, settings):
                pass
        self.assertEqual(caught.exception.code, 'STL_SETTINGS_NOT_APPLIED')
        self.assertEqual(doc.saves, [])
        self.assertEqual(app.prefs(), original)
        self.assertEqual(self.journal(), [])

    def test_a_journal_of_a_dead_process_restores_fine_after_the_tolerances(self):
        app, doc, settings = self.session(quality=2)
        directory = self.root / 'local' / 'SolidworksMCP' / 'preference-journal'
        directory.mkdir(parents=True)
        # Left by a process that died inside an export: Custom tolerances and the info dialog off.
        app.ints[78], app.doubles[2], app.doubles[3], app.toggles[70] = 3, 2.0015e-5, .1745, False
        (directory / '999999-dead.json').write_text(json.dumps({
            'schema': export_options.JOURNAL_SCHEMA, 'owner': {'pid': 999999, 'created_at': 1.}, 'entries': [
                {'name': 'swSTLQuality', 'ident': 78, 'kind': 'int', 'original': 2, 'ours': [3]},
                {'name': 'swSTLShowInfoOnSave', 'ident': 70, 'kind': 'toggle', 'original': True, 'ours': [False]},
                {'name': 'swSTLDeviation', 'ident': 2, 'kind': 'double', 'original': 2.2e-5, 'ours': [2.0015e-5],
                 'derived_from': 'swSTLQuality'}]}))
        replayed = self.automation._recover_preferences()
        self.assertEqual(app.ints[78], 2)
        self.assertEqual((app.doubles[2], app.doubles[3]), FINE)    # recomputed by Fine, not 2.2e-5
        self.assertTrue(app.toggles[70])
        self.assertEqual(sorted(replayed[0]['restored']), ['swSTLDeviation', 'swSTLQuality', 'swSTLShowInfoOnSave'])
        self.assertEqual(replayed[0]['failed'], [])
        self.assertEqual(self.journal(), [])

    def test_retries_and_repeats(self):
        settings = {'deviation_mm': .02, 'angle_tolerance_deg': 10.}
        trials = native_stl.retry_settings(settings)
        self.assertEqual([(t['selection'], round(t['deviation_mm'], 4), t['angle_tolerance_deg']) for t in trials],
                         [('faces', .02, 10.), ('faces', .012, 7.), ('faces', .02, 20.), ('faces', .032, 12.),
                          ('faces', .02, 30.)])
        self.assertTrue(native_stl.same_attempt(trials[0], {'selection': 'faces', 'deviation_mm': .02,
                                                            'angle_tolerance_deg': 10}))
        self.assertFalse(native_stl.same_attempt(trials[0], {'selection': 'batch', 'deviation_mm': .02,
                                                             'angle_tolerance_deg': 10}))


class ThreeMfTests(unittest.TestCase):
    def write(self, model):
        handle, name = tempfile.mkstemp(suffix='.3mf')
        os.close(handle)
        self.addCleanup(os.unlink, name)
        with zipfile.ZipFile(name, 'w') as archive:
            archive.writestr('3D/3dmodel.model', model)
        return name

    def model(self, transform='', unit='millimeter', extra=''):
        vertices = ''.join(f'<vertex x="{x}" y="{y}" z="{z}"/>' for x, y, z in VERTICES)
        tris = ''.join(f'<triangle v1="{a}" v2="{b}" v3="{c}"/>' for a, b, c in FACES)
        return (f'<model unit="{unit}"><resources><object id="2" name="body1"><mesh><vertices>{vertices}{extra}'
                f'</vertices><triangles>{tris}</triangles></mesh></object><object id="1"><components>'
                f'<component objectid="2"{transform}/></components></object></resources>'
                f'<build><item objectid="1"/></build></model>')

    def test_units_and_mirrors(self):
        instances, facts = native_stl.parse_3mf(self.write(self.model(unit='inch')))
        np.testing.assert_allclose(instances[0][1], TETRA * 25.4)
        self.assertEqual(facts, {'unit': 'inch', 'objects': 1, 'instances': 1})
        mirrored, _ = native_stl.parse_3mf(self.write(self.model(' transform="-1 0 0 0 1 0 0 0 1 0 0 0"')))
        self.assertGreater(native_stl.signed_volume(mirrored[0][1]), 0)

    def test_unexpected_contents_are_refused(self):
        with self.assertRaises(ValueError):
            native_stl.parse_3mf(self.write(self.model(unit='parsec')))
        with self.assertRaises(ValueError):
            native_stl.parse_3mf(self.write(self.model(extra='<vertex y="1" x="0" z="0"/>')))


if __name__ == '__main__':
    unittest.main()
