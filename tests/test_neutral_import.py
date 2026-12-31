"""import_file (STEP, IGES, Parasolid) with the kernel diagnosis (6.46.0rc28)."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from solidworks_mcp.automation import neutral_import as ni
from solidworks_mcp.shape_program import ProgramError


class SourceTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def file(self, name, data=b'ISO-10303-21;'):
        path = self.root / name
        path.write_bytes(data)
        return str(path)

    def test_the_formats_and_the_refusals(self):
        self.assertEqual(ni.check_source(self.file('a.STEP'))[1], 'step')
        self.assertEqual(ni.check_source(self.file('a.stp'))[1], 'step')
        self.assertEqual(ni.check_source(self.file('a.igs'))[1], 'iges')
        self.assertEqual(ni.check_source(self.file('a.x_b'))[1], 'parasolid')
        cases = {'MESH_IMPORT_NOT_SUPPORTED': self.file('m.stl'), 'FORMAT_NOT_SUPPORTED': self.file('a.dwg'),
                 'FILE_NOT_FOUND': str(self.root / 'missing.step'), 'INVALID_PATH': 'relative.step'}
        for code, path in cases.items():
            with self.assertRaises(ProgramError) as caught:
                ni.check_source(path)
            self.assertEqual(caught.exception.code, code, path)
        # An empty file is no import either (LoadFile4 of a missing .stl never returned on SW2026).
        with self.assertRaises(ProgramError) as caught:
            ni.check_source(self.file('empty.x_t', b''))
        self.assertEqual(caught.exception.code, 'FILE_NOT_FOUND')


class Faults:
    def __init__(self, codes):
        self.codes = codes
        self.Count = len(codes)

    def ErrorCode(self, index):
        return self.codes[index]


class Body:
    def __init__(self, name, volume_m3, faces, codes=()):
        self.Name, self.volume, self.faces, self.Check3 = name, volume_m3, faces, Faults(list(codes))

    def GetMassProperties(self, density):
        return [0., 0., 0., self.volume]

    def GetFaceCount(self):
        return self.faces


class Feature:
    def __init__(self, name, kind, following=None):
        self.Name, self.kind, self.following = name, kind, following

    def GetTypeName2(self):
        return self.kind

    def GetNextFeature(self):
        return self.following


class ReadTests(unittest.TestCase):
    def setUp(self):
        item = patch.object(ni, 'typed', side_effect=lambda obj, name: obj)
        item.start()
        self.addCleanup(item.stop)

    def test_bodies_with_their_faults_and_the_features_after_the_origin(self):
        solids = [Body('Box[1]', 1.6e-6, 6), Body('Pin[1]', 6.031858e-7, 4, codes=(20, 20, 21))]
        part = SimpleNamespace(GetBodies2=lambda kind, visible: solids if kind == 0 else [Body('Skin', 0., 1)])
        with patch.object(ni, 'typed', side_effect=lambda obj, name: part if name == 'IPartDoc' else obj):
            found, sheets, faults = ni.describe_bodies(None, object())
        self.assertEqual([item['name'] for item in found], ['Box[1]', 'Pin[1]'])
        self.assertEqual((found[0]['volume_mm3'], found[0]['faces'], found[0]['faults']), (1600., 6, 0))
        self.assertEqual(faults, [{'body': 'Pin[1]', 'count': 3, 'codes': ['swFaceBadLoops', 'swFaceSelfIntersecting']}])
        self.assertEqual(sheets, ['Skin'])
        chain = Feature('Imported2', 'BaseBody')
        chain = Feature('Imported1', 'BaseBody', chain)
        chain = Feature('Origin', 'OriginProfileFeature', chain)
        chain = Feature('Front Plane', 'RefPlane', chain)
        doc = SimpleNamespace(FirstFeature=lambda: chain)
        self.assertEqual(ni.tree_tail(doc), [['Imported1', 'BaseBody'], ['Imported2', 'BaseBody']])


class ImportTests(unittest.TestCase):
    def test_options_go_back_and_a_save_as_must_be_new(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        source = Path(folder.name) / 'a.step'
        source.write_bytes(b'ISO-10303-21;')
        applied, restored = [], []

        class Scope:
            def __init__(self, app, purpose):
                pass

            def apply(self, preferences):
                applied.append(dict(preferences))
                return preferences

            def restore(self):
                restored.append(True)
                return {'restored': list(applied[-1]), 'kept_user_change': [], 'failed': []}

        doc = SimpleNamespace(GetTitle='a.SLDPRT', GetPathName='')
        app = SimpleNamespace(GetImportFileData=lambda path: object(), LoadFile4=lambda *args: (doc, 0))
        automation = SimpleNamespace(app=app)
        with patch('solidworks_mcp.automation.export_options.PreferenceScope', Scope), \
                patch.object(ni, 'typed', side_effect=lambda obj, name: obj), \
                patch.object(ni, 'DialogWatch') as watch, \
                patch.object(ni, 'describe_bodies', return_value=([{'name': 'Box[1]', 'faults': 0}], [], [])), \
                patch.object(ni, 'tree_tail', return_value=[['Imported1', 'BaseBody']]):
            watch.return_value.__enter__.return_value = SimpleNamespace(seen=[], closed=[])
            answer = ni.import_neutral(automation, str(source))
        self.assertEqual(applied, [{ni.INTERCONNECT: False, ni.DIAGNOSTICS: False}])
        self.assertEqual((restored, answer['options_restored'], answer['format']), ([True], True, 'step'))
        self.assertEqual(answer['bodies'][0]['name'], 'Box[1]')
        self.assertNotIn('kernel_faults', answer)
        with self.assertRaises(ProgramError) as caught:
            ni.import_neutral(automation, str(source), save_as=str(source))
        self.assertEqual(caught.exception.code, 'INVALID_PATH')
        existing = Path(folder.name) / 'b.SLDPRT'
        existing.write_bytes(b'x')
        with self.assertRaises(ProgramError) as caught:
            ni.import_neutral(automation, str(source), save_as=str(existing))
        self.assertEqual(caught.exception.code, 'OUTPUT_EXISTS')

    def test_a_solid_made_of_a_mesh_is_checked_by_the_kernel(self):
        # 29.12.2026: a closed mesh that crosses itself came in as "1 solid body" and nothing more.
        from solidworks_mcp.automation import mesh_import, model_inspection
        sound, crossing = Body('Imported1', 1e-6, 12), Body('Imported2', 1e-6, 28, codes=(24,) * 6)
        for body in (sound, crossing):
            body.GetType = lambda: 0

        def describe(bodies, kind='solid'):
            doc = SimpleNamespace(GetTitle='a.SLDPRT', GetPathName='', GetBodies2=lambda kind, visible: bodies)
            automation = SimpleNamespace(_get_solid_bodies=lambda doc: bodies)
            with patch.object(mesh_import, 'typed', side_effect=lambda obj, name: obj), \
                    patch.object(model_inspection, 'typed', side_effect=lambda obj, name: obj):
                return mesh_import._describe(automation, doc, 'a.stl', 'stl', kind, 'mm', {'watertight': True,
                                             'facets_out': 40}, 0., 0., 0, {}, SimpleNamespace(seen=[], closed=[]),
                                             None, None)

        answer = describe([sound, crossing])
        self.assertEqual(answer['kernel_faults'], [{'body': 'Imported2', 'count': 6, 'codes': ['swFaceFaceInconsistency']}])
        self.assertIn('repair the mesh', answer['repair'])
        self.assertNotIn('kernel_faults', describe([sound]))
        broken = SimpleNamespace(Name='Imported3', GetType=lambda: 0)            # no Check3 at all
        self.assertEqual(describe([broken])['kernel_unchecked'], ['Imported3'])

        def message(bodies):
            data = describe(bodies)
            with patch.object(mesh_import, 'import_mesh', return_value=data):
                automation = SimpleNamespace(is_connected=True, _result=lambda ok, text, data=None: text)
                return ni.NeutralImportOperations.import_file(automation, 'a.stl', body='solid')

        self.assertTrue(message([sound, crossing]).endswith('40 facets, kernel faults in 1 body'))
        self.assertTrue(message([sound]).endswith('40 facets, no kernel faults'))
        self.assertTrue(message([broken]).endswith('the kernel check could not be read'))

    def test_the_command_is_registered(self):
        import inspect
        from solidworks_mcp import server
        tool = server._full_tool('import_file')
        self.assertLessEqual(len(tool.description), 1024)
        # Body and units of a mesh.
        self.assertEqual(sorted(inspect.signature(server.sw_automation.import_file).parameters),
                         ['body', 'interconnect', 'path', 'save_as', 'units'])
        self.assertEqual(server._expert_category('import_file'), 'document')


if __name__ == '__main__':
    unittest.main()
