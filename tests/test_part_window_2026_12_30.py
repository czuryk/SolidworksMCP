"""A part an assembly has loaded gets a window for the further tessellations of its bodies (acceptance of 6.46.0rc68)."""

import contextlib
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from solidworks_mcp.automation import assembly_delivery, mesh_health, model_delivery, part_window
from solidworks_mcp.mesh_cleanup import write_binary_stl
from solidworks_mcp.shape_program import ProgramError


def box(size=(10., 20., 30.)):
    x, y, z = size
    corner = np.array([[a, b, c] for a in (0., x) for b in (0., y) for c in (0., z)])
    quads = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
    return np.array([corner[list(t)] for a, b, c, d in quads for t in ((a, b, c), (a, c, d))])


SOUND, OPEN = box(), box()[1:]


class Body:
    def __init__(self, name, volume=6000.):
        self.Name, self.volume = name, volume

    def GetMassProperties(self, density):
        return [0., 0., 0., self.volume * 1e-9]


class Model:
    def __init__(self, path, names):
        self.path, self.bodies, self.shown = path, [Body(name) for name in names], 0

    def GetPathName(self):
        return self.path

    def GetBodies2(self, kind, visible):
        return self.bodies


class Automation:
    """SolidWorks as far as the attempts see it: an STL of faces is the active document; coarse closes at an angle of 20."""

    def __init__(self, active, coarse=True, in_3mf=True):
        self.app, self.coarse, self.in_3mf = SimpleNamespace(ActiveDoc=active), coarse, in_3mf
        self.tries, self.sessions = [], []

    def _get_solid_bodies(self, model):
        return model.bodies

    def _resolve_stl_settings(self, options, unit):
        return dict(options)

    def _load_stl_triangles(self, path, limit):
        return OPEN

    @contextlib.contextmanager
    def _stl_export_scope(self, model, settings, bodies=None, facts=None):
        self.sessions.append(model.path)
        yield SimpleNamespace(cached=lambda name, _: OPEN if bodies and self.in_3mf else None)

    def _body_stl_triangles(self, model, body, settings):
        if settings.get('selection') != 'faces' and self.in_3mf:
            return OPEN                         # the mesh object of the 3MF, active document or not
        assert self.app.ActiveDoc is model, 'the STL of the assembly would be written'
        assert body in model.bodies, 'a body of before the rebuild'
        self.tries.append((settings['deviation_mm'], settings['angle_tolerance_deg']))
        return SOUND if self.coarse and settings['angle_tolerance_deg'] >= 20 else OPEN


class Case(unittest.TestCase):
    def setUp(self):
        self.whole = Model('C:/whole.SLDASM', [])
        self.part = Model('C:/parts/side.SLDPRT', ['Side'])
        self.rebuilds = False

        @contextlib.contextmanager
        def active(automation, model):
            before, automation.app.ActiveDoc = automation.app.ActiveDoc, model
            model.shown += 1
            if self.rebuilds:
                for body in model.bodies:
                    body.Name = ''
                model.bodies = [Body('Side')]
            try:
                yield
            finally:
                automation.app.ActiveDoc = before
        mocked = patch('solidworks_mcp.automation.graphics_mesh.active_document', active)
        mocked.start()
        self.addCleanup(mocked.stop)

    def faults(self, automation):
        return mesh_health.open_bodies(automation, self.part, {body.Name: body for body in self.part.bodies})


class TheMeshCheck(Case):
    def test_a_loaded_part_is_tried_again_in_a_window_of_its_own(self):
        automation = Automation(self.whole)
        self.assertEqual(self.faults(automation), [])
        self.assertEqual((self.part.shown, automation.app.ActiveDoc), (1, self.whole))
        self.assertEqual(automation.tries, [(.02, 10), (.012, 7.), (.02, 20.)])

    def test_the_active_part_needs_no_window_and_one_session(self):
        automation = Automation(self.part)
        self.assertEqual(self.faults(automation), [])
        self.assertEqual((self.part.shown, automation.sessions), (0, [self.part.path]))

    def test_the_bodies_a_rebuild_replaced_are_read_again(self):
        self.rebuilds = True
        self.assertEqual(self.faults(Automation(self.whole)), [])

    def test_the_other_bodies_of_a_rebuilt_part_are_checked_again(self):
        self.rebuilds = True
        automation = Automation(self.whole, coarse=False)
        fault, = self.faults(automation)
        self.assertEqual((fault['body'], fault['boundary_edges']), ('Side', 3))
        self.assertEqual(automation.sessions, [self.part.path] * 2, 'the old shape, then all of the new one')

    def test_a_body_nothing_closes_is_named_with_its_first_mesh(self):
        automation = Automation(self.whole, coarse=False)
        fault, = self.faults(automation)
        self.assertEqual((fault['body'], fault['boundary_edges'], fault['place_count']), ('Side', 3, 1))
        self.assertEqual(len(automation.tries), 5)

    def test_a_body_the_3mf_does_not_hold(self):
        automation = Automation(self.whole, in_3mf=False)
        self.assertEqual(self.faults(automation), [])
        self.assertEqual(self.part.shown, 1)
        fault, = self.faults(Automation(self.whole, coarse=False, in_3mf=False))
        self.assertEqual(fault['boundary_edges'], 3)

    def test_a_lost_solidworks_is_not_an_open_mesh(self):
        automation = Automation(self.part)

        def gone(model, body, settings):
            if settings.get('selection') == 'faces':
                raise ConnectionError('the server is gone')
            return OPEN
        automation._body_stl_triangles = gone
        with patch.object(part_window, 'is_rpc_disconnect', lambda exc: isinstance(exc, ConnectionError)):
            with self.assertRaises(ConnectionError):
                self.faults(automation)


class TheExportOfAnAssembly(Case):
    """assembly_delivery.per_body_mesh: a part whose mesh is open gets the tessellations of the export of a part."""

    def setUp(self):
        super().setUp()
        self.scratch = Path(tempfile.mkdtemp(prefix='part-window-'))
        self.addCleanup(shutil.rmtree, self.scratch, True)

        class Session:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *exc_info):
                return False

            def export(self, body, path):
                write_binary_stl(path, OPEN)
                return {'ok': True}
        component = SimpleNamespace(GetModelDoc2=self.part)
        for target, value in (('solidworks_mcp.automation.native_stl.NativeStlSession', Session),
                              ('solidworks_mcp.automation.build_assembly.find_component', lambda doc, name: component),
                              ('solidworks_mcp.automation.model_inspection.robust_bbox',
                               lambda body: ({'min': [0., 0., 0.], 'max': [10., 20., 30.]}, {}))):
            mocked = patch(target, value)
            mocked.start()
            self.addCleanup(mocked.stop)

    SETTINGS = {'deviation_mm': .02, 'angle_tolerance_deg': 10, 'max_triangles': 1000000}

    def written(self, automation, files=None):
        return assembly_delivery.per_body_mesh(automation, self.whole, {'first': 'side-1', 'file': 'side.SLDPRT',
                                                                        'path': self.part.path}, self.SETTINGS,
                                               self.scratch, .02, files)

    @staticmethod
    def facets(path):
        return (Path(path).stat().st_size - 84) // 50

    def test_a_coarser_angle_closes_the_part(self):
        triangles, mesh = self.written(Automation(self.whole))
        self.assertTrue(mesh['passed'], mesh)
        self.assertEqual(len(triangles), len(SOUND))
        self.assertEqual(mesh['bodies']['Side']['retessellated'], {'deviation_mm': .02, 'angle_tolerance_deg': 20.})
        self.assertEqual(self.part.shown, 1)

    def test_a_part_that_changes_under_the_export_ends_it(self):
        self.rebuilds = True
        with self.assertRaises(ProgramError) as caught:
            self.written(Automation(self.whole))
        self.assertEqual((caught.exception.code, caught.exception.details['part']), ('EXPORT_SOURCE_CHANGED', 'side.SLDPRT'))

    def test_a_part_nothing_closes_stays_refused_with_its_first_mesh(self):
        triangles, mesh = self.written(Automation(self.whole, coarse=False))
        self.assertFalse(mesh['passed'])
        self.assertEqual((len(triangles), 'retessellated' in mesh['bodies']['Side']), (len(OPEN), False))

    def test_the_accepted_mesh_stays_for_the_print_project(self):
        files = {}
        self.written(Automation(self.whole), files)
        self.assertEqual(list(files), [self.part.path])
        self.assertEqual(self.facets(files[self.part.path]['Side']), len(SOUND))

    def for_print(self, automation, names=('Side',), known=None, bodies=None):
        self.part.bodies = [Body(name) for name in names]
        solids = {body.Name: body for body in self.part.bodies}
        return model_delivery.print_meshes(automation, self.part, solids, {'file': 'side.SLDPRT', 'bodies': bodies or len(names)},
                                           self.scratch / 'side.stl', known, self.scratch, self.SETTINGS)

    def test_the_print_project_takes_the_meshes_the_delivery_has_checked(self):
        automation = Automation(self.whole)
        self.assertEqual(self.for_print(automation, known={'Side': 'accepted.stl', 'Hidden': 'other.stl'}),
                         ({'Side': 'accepted.stl'}, {}))
        self.assertEqual(self.for_print(automation), ({'Side': self.scratch / 'side.stl'}, {}))
        self.assertEqual((self.part.shown, automation.tries), (0, []))

    def test_a_hidden_body_in_the_delivered_mesh_does_not_reach_the_print_project(self):
        files, still_open = self.for_print(Automation(self.whole), bodies=2)
        self.assertEqual((files['Side'].name, still_open), ('000.stl', {}))

    def test_bodies_written_for_the_print_project_alone_are_closed_as_well(self):
        files, still_open = self.for_print(Automation(self.whole), ('Side', 'Lid'))
        self.assertEqual((still_open, self.part.shown), ({}, 1))
        self.assertEqual([self.facets(files[name]) for name in ('Side', 'Lid')], [len(SOUND)] * 2)

    def test_the_print_project_names_a_body_nothing_closes(self):
        files, still_open = self.for_print(Automation(self.whole, coarse=False), ('Side', 'Lid'))
        self.assertEqual({name: found['boundary_edges'] for name, found in still_open.items()}, {'Side': 3, 'Lid': 3})
        told = model_delivery.print_summary({'stl': [1, 2], 'open_meshes': still_open})
        self.assertEqual((told['stl'], sorted(told['open_meshes'])), (2, ['Lid', 'Side']))


class TheWindowItself(unittest.TestCase):
    """graphics_mesh.active_document: a part without a window gets one for a while. SolidWorks marks a part another document
    holds as saved when its window closes, although its changes are still in memory (probe of 30.12.2026)."""

    class Doc:
        def __init__(self, path, visible=False, changed=False):
            self.path, self.Visible, self.changed, self.marked = path, visible, changed, 0

        def GetPathName(self):
            return self.path

        def GetSaveFlag(self):
            return self.changed

        def SetSaveFlag(self):
            self.changed, self.marked = True, self.marked + 1

    def around(self, part, inside=lambda: None):
        whole = self.Doc('C:/whole.SLDASM', visible=True)
        documents = {doc.path: doc for doc in (whole, part)}

        class App:
            ActiveDoc, closed = whole, []

            def ActivateDoc3(self, name, silent, rebuild, errors):
                self.ActiveDoc = documents[name]
                self.ActiveDoc.Visible = True

            def CloseDoc(self, path):
                self.closed.append(path)
                documents[path].Visible = documents[path].changed = False
        app = App()
        from solidworks_mcp.automation.graphics_mesh import active_document
        try:
            with active_document(SimpleNamespace(app=app), part):
                self.assertIs(app.ActiveDoc, part)
                inside()
        finally:
            self.assertIs(app.ActiveDoc, whole)
        return app

    def test_a_change_nobody_saved_stays_marked(self):
        part = self.Doc('C:/side.SLDPRT', changed=True)
        app = self.around(part)
        self.assertEqual((app.closed, part.Visible, part.changed), ([part.path], False, True))

    def test_a_rebuild_the_window_starts_is_marked_too(self):
        part = self.Doc('C:/side.SLDPRT')
        self.around(part, part.SetSaveFlag)
        self.assertEqual((part.Visible, part.changed), (False, True))

    def test_a_saved_part_gets_no_mark(self):
        part = self.Doc('C:/side.SLDPRT')
        self.around(part)
        self.assertEqual((part.Visible, part.changed, part.marked), (False, False, 0))

    def test_the_window_of_the_user_stays(self):
        part = self.Doc('C:/side.SLDPRT', visible=True, changed=True)
        app = self.around(part)
        self.assertEqual((app.closed, part.Visible, part.changed), ([], True, True))

    def test_a_failure_inside_leaves_the_same_state(self):
        part = self.Doc('C:/side.SLDPRT', changed=True)

        def fail():
            raise RuntimeError('no STL')
        with self.assertRaises(RuntimeError):
            self.around(part, fail)
        self.assertEqual((part.Visible, part.changed), (False, True))


if __name__ == '__main__':
    unittest.main()
