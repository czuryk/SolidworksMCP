"""Print files of a set of parts, the versions in a slicer project and a copy with all files; no SolidWorks."""
import contextlib
import json
import os
import shutil
import tempfile
import unittest
import zipfile
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import jsonschema
import numpy as np
import trimesh

from solidworks_mcp import print_identity as pid
from solidworks_mcp.automation import pack_go, print_set
from solidworks_mcp.mesh_cleanup import write_binary_stl
from solidworks_mcp.shape_program import ProgramError


def box(size, at=(0, 0, 0)):
    mesh = trimesh.creation.box(size)
    mesh.apply_translation(at)
    return np.asarray(mesh.triangles, float)


def wedge(size=(30, 20, 10), hand=1):
    """A part that is not its own mirror image: a block with a pin off every middle."""
    block, pin = trimesh.creation.box(size), trimesh.creation.cylinder(3, 12)
    pin.apply_translation([9 * hand, 4, size[2] / 2 + 6])
    knob = trimesh.creation.box((4, 3, 2))
    knob.apply_translation([-11 * hand, -6, size[2] / 2 + 1])
    triangles = np.concatenate([np.asarray(item.triangles, float) for item in (block, pin, knob)])
    return triangles


class Body:
    Visible = True

    def __init__(self, name, triangles):
        self.Name, self.triangles = name, np.asarray(triangles, float)

    def GetMassProperties(self, density):
        shape = pid.Shape(self.triangles)
        return [0, 0, 0, shape.volume * 1e-9, 0, 0, 0, 0, 0, 0, 0, 0]


class Part:
    def __init__(self, path, bodies, revision, record=None):
        self.path, self.bodies, self.revision, self.record, self.dirty = str(path), bodies, revision, record, False

    def GetPathName(self):
        return self.path

    def GetSaveFlag(self):
        return self.dirty


class Automation:
    """What export_print_set asks of SolidWorks; exported counts the parts whose meshes were made."""

    def __init__(self, *parts):
        self.parts, self.exported, self.opened, self.bad = {part.path.lower(): part for part in parts}, [], [], set()
        self.slow = set()                       # bodies only a file of their own gives a mesh of
        self.app, self.front = SimpleNamespace(ActiveDoc=None), None

    def open_document_at(self, path):
        return self.parts[str(path).lower()] if str(path).lower() in self.opened else None

    def open_document(self, path):
        self.opened.append(str(path).lower())
        return {'success': True}

    def close_document(self, document_path):
        self.opened.remove(str(document_path).lower())
        return {'success': True}

    def _get_solid_bodies(self, model):
        return model.bodies

    def _resolve_stl_settings(self, options, unit):
        return dict(options)

    @contextmanager
    def _stl_export_scope(self, model, settings, bodies=None, facts=None):
        self.exported.append(Path(model.path).stem)
        yield SimpleNamespace(cached=lambda name, _: None if name in self.bad else bodies[name].triangles)

    def _export_body_stl(self, model, body, path, settings):
        # SolidWorks writes the active document; a facet is missing unless the body is one of the slow ones.
        assert self.front is model, 'another document is active'
        write_binary_stl(path, body.triangles if body.Name in self.slow else body.triangles[1:])

    def _load_stl_triangles(self, path, limit):
        return trimesh.load(path, process=False).triangles


def bounds(body):
    points = body.triangles.reshape(-1, 3)
    return {'min': points.min(axis=0).tolist(), 'max': points.max(axis=0).tolist()}, {}


class Case(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix='print-set-'))
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.in_front = []

        @contextmanager
        def active(automation, model):
            self.in_front.append(Path(model.path).stem)
            automation.front = automation.app.ActiveDoc = model
            if getattr(model, 'at_window', None):
                for body in model.bodies:
                    body.Name, body.triangles = '', body.triangles[:0]
                model.bodies, model.at_window = model.at_window, None
            yield
            automation.front = automation.app.ActiveDoc = None
        for target, value in (('solidworks_mcp.automation.model_inspection.robust_bbox', bounds),
                              ('solidworks_mcp.automation.shape_parametric.read_record', lambda model: model.record),
                              ('solidworks_mcp.automation.shape_observation.document_revision', lambda model, record=None: model.revision),
                              ('solidworks_mcp.automation.graphics_mesh.active_document', active)):
            patch = mock.patch(target, value)
            patch.start()
            self.addCleanup(patch.stop)
        scope = mock.patch.object(print_set, 'read_scope', lambda automation: mock.MagicMock())
        scope.start()
        self.addCleanup(scope.stop)

    def part(self, name, bodies, revision='r1', record=None):
        path = self.folder / f'{name}.SLDPRT'
        path.write_bytes(f'{name} {revision}'.encode())
        return Part(path, bodies, revision, record)

    def change(self, part, bodies, revision):
        part.bodies, part.revision = bodies, revision
        Path(part.path).write_bytes(f'{Path(part.path).stem} {revision}'.encode())


class ThePrintSet(Case):
    def setUp(self):
        super().setUp()
        self.arm = self.part('Arm', [Body('Arm_Body', wedge())])
        self.lid = self.part('Lid', [Body('Lid_Body', box((40, 3, 25)))])
        self.sw = Automation(self.arm, self.lid)
        self.out = self.folder / 'Print_set'
        self.items = [{'document_path': self.arm.path, 'up': 'Z', 'quantity': 2}, {'document_path': self.lid.path}]

    def export(self, **more):
        return print_set.export_print_set(self.sw, str(self.out), **{'items': self.items, 'table': [250, 250, 250], **more})

    def test_the_folder_of_the_user(self):
        """The report's test: two parts, one is changed, the call repeated: the new version is there, the old one in Obsolete,
        the second file untouched, the user's own file in its place."""
        first, message = self.export()
        self.assertEqual(message, '2 new, 0 replaced, 0 unchanged in Print_set')
        self.assertEqual({row['name']: row['status'] for row in first['files']}, {'Arm': 'new', 'Lid': 'new'})
        self.assertEqual(first['set'], {'files': 2, 'pieces': 3})
        (self.out / 'print_set.3mf').write_bytes(b'of the slicer')
        old = pid.file_sha(self.out / 'Arm.stl')
        lid = (self.out / 'Lid.stl').stat().st_mtime_ns
        self.change(self.arm, [Body('Arm_Body', wedge((32, 20, 10)))], 'r2')
        self.sw.exported.clear()
        second, message = self.export()
        self.assertEqual(message, '0 new, 1 replaced, 1 unchanged in Print_set')
        self.assertEqual(self.sw.exported, ['Arm'], 'the part that did not change is not exported again')
        self.assertEqual((self.out / 'Lid.stl').stat().st_mtime_ns, lid)
        self.assertEqual((self.out / 'print_set.3mf').read_bytes(), b'of the slicer')
        self.assertEqual(second['foreign_files'], {'count': 1, 'names': ['print_set.3mf']})
        kept = list((self.out / 'Obsolete').iterdir())
        self.assertEqual([pid.file_sha(path) for path in kept], [old])
        self.assertRegex(kept[0].name, r'^Arm_\d{4}-\d\d-\d\d_\d{4}\.stl$')
        self.assertEqual(second['retired'][0]['why'], 'replaced')
        row = second['files'][0]
        self.assertEqual((row['before']['size_mm'][0], row['size_mm'][0]), (30., 32.))
        written = pid.read_set(self.out)
        self.assertEqual([(entry['name'], entry['revision'], entry['quantity']) for entry in written['files']],
                         [('Arm', 'r2', 2), ('Lid', 'r1', 1)])
        self.assertEqual([entry['revision'] for entry in written['retired']], ['r1'])
        self.assertFalse([item for item in self.out.iterdir() if item.name.startswith('.')], 'nothing of the work stays')
        self.assertEqual(self.sw.opened, [], 'parts that were closed are closed again')

    def test_a_file_stands_on_the_table(self):
        self.export()
        arm = trimesh.load(self.out / 'Arm.stl', process=False)
        low, high = arm.bounds
        np.testing.assert_allclose([low[2], low[0] + high[0], low[1] + high[1]], 0, atol=1e-4)
        entry = pid.read_set(self.out)['files'][0]
        self.assertEqual((entry['up'], entry['up_from'], entry['contact_mm2'], entry['fits_table']), ([0., 0., 1.], 'given', 600., True))
        lid = pid.read_set(self.out)['files'][1]
        self.assertEqual((lid['up_from'], lid['contact_mm2']), ('auto', 1000.), 'the large face lies down by itself')

    def test_what_changed_since_the_last_print(self):
        data, message = self.export(dry_run=True)
        self.assertEqual((message, self.out.exists()), ('2 part(s) to write, 0 file(s) as they are now; nothing was written', False))
        self.export()
        self.change(self.lid, [Body('Lid_Body', box((41, 3, 25)))], 'r2')
        data, _ = self.export(dry_run=True)
        self.assertEqual((data['to_write'], data['unchanged']),
                         ([{'part': 'Lid', 'reason': 'the part changed', 'quantity': 1}], ['Arm']))
        self.items[0]['up'] = 'X'
        data, _ = self.export(dry_run=True)
        self.assertEqual([item['reason'] for item in data['to_write']], ['asked for in another way', 'the part changed'])

    def test_a_save_without_a_change_keeps_the_file(self):
        self.export()
        stamp = (self.out / 'Arm.stl').stat().st_mtime_ns
        self.change(self.arm, [Body('Arm_Body', wedge())], 'r2')          # another revision, the same shape
        data, message = self.export()
        self.assertEqual(message, '0 new, 0 replaced, 2 unchanged in Print_set')
        self.assertEqual((self.out / 'Arm.stl').stat().st_mtime_ns, stamp)
        self.assertFalse((self.out / 'Obsolete').exists())
        self.assertEqual(pid.read_set(self.out)['files'][0]['revision'], 'r2')

    def test_an_unchanged_part_of_an_earlier_version_is_not_read_again(self):
        """Its side record has the checksum of the file but no revision (that is written since 6.46.0rc68)."""
        from solidworks_mcp.automation import revision_state
        side = {'native_file_sha256': print_set.file_sha(self.arm.path), 'program': {}}
        read = mock.Mock(side_effect=lambda model, record=None: model.revision)
        with mock.patch.object(revision_state, 'sidecar_of', lambda path: side if 'Arm' in str(path) else None), \
                mock.patch('solidworks_mcp.automation.shape_observation.document_revision', read):
            self.export()
            self.assertEqual(sorted(call.args[0] is self.arm for call in read.call_args_list), [False, True])
            read.reset_mock()
            self.assertEqual(self.export()[0]['counts'], {'unchanged': 2})
            self.assertEqual([call.args[0] for call in read.call_args_list], [self.lid])          # no record beside it
            # Saved again: the set does not know this file, so the part is read.
            self.change(self.arm, self.arm.bodies, 'r2')
            side['native_file_sha256'] = print_set.file_sha(self.arm.path)
            read.reset_mock()
            self.export()
            self.assertIn(self.arm, [call.args[0] for call in read.call_args_list])

    def test_files_of_others(self):
        self.out.mkdir()
        write_binary_stl(self.out / 'Arm.stl', box((1, 1, 1)))
        with self.assertRaises(ProgramError) as refused:
            self.export()
        self.assertEqual(refused.exception.code, 'FOREIGN_FILE')
        self.assertEqual([item.name for item in self.out.iterdir()], ['Arm.stl'])
        self.assertEqual(self.sw.exported, [], 'refused before the first mesh is made')
        data, _ = self.export(adopt=True)
        self.assertEqual([(item['name'], item['why']) for item in data['retired']], [('Arm', 'adopted')])
        self.assertEqual(len(list((self.out / 'Obsolete').iterdir())), 1)

    def test_a_mesh_that_is_not_closed(self):
        self.sw.bad.add('Lid_Body')
        with self.assertRaises(ProgramError) as refused:
            self.export()
        self.assertEqual(refused.exception.code, 'STL_VALIDATION_FAILED')
        self.assertEqual([(item['part'], item['body'], item['inspection']['boundary_edges']) for item in refused.exception.details['failed']],
                         [('Lid.SLDPRT', 'Lid_Body', 3)])
        self.assertEqual(list(self.out.iterdir()), [], 'the folder is as it was')
        data, message = self.export(skip_failed=True)
        self.assertEqual(message, '1 new, 0 replaced, 0 unchanged in Print_set, 1 not written')
        self.assertEqual(data['warnings'][0]['code'], 'NOT_WRITTEN')

    def test_a_second_try_has_the_part_in_front_for_that_time(self):
        """The window of a part of an assembly stayed open after it: about 450 MB each."""
        self.sw.bad.add('Lid_Body')
        self.sw.slow.add('Lid_Body')
        data, _ = print_set.export_print_set(self.sw, str(self.folder / 'Other'), self.items, table=[250, 250])
        self.assertEqual({row['name']: row['status'] for row in data['files']}['Lid'], 'new')
        self.assertEqual((self.in_front, self.sw.front), (['Lid'], None))

    def test_a_part_its_window_rebuilds_is_read_again(self):
        """A mirrored part whose source has changed: SolidWorks rebuilds it when its window opens, the bodies read before
        answer nothing then (acceptance of 6.46.0rc68: two panels of 98 were not written)."""
        new = [Body('Lid_Body', box((44, 3, 25))), Body('Lid_Knob', box((5, 5, 5), (0, 9, 0)))]
        self.lid.bodies = [Body('Lid_Body', box((40, 3, 25))), Body('Lid_Knob', box((4, 4, 4), (0, 9, 0)))]
        self.lid.at_window = new
        self.sw.bad.add('Lid_Body')
        self.sw.slow.add('Lid_Body')
        data, _ = print_set.export_print_set(self.sw, str(self.folder / 'Other'), [{'document_path': self.lid.path, 'body': 'Lid_Body'},
                                             {'document_path': self.lid.path, 'body': 'Lid_Knob'}], table=[250, 250])
        self.assertEqual({row['name']: sorted(row['size_mm']) for row in data['files']},
                         {'Lid_Lid_Body': [3., 25., 44.], 'Lid_Lid_Knob': [5., 5., 5.]}, 'one shape, not one of each')
        self.assertEqual([(row['code'], row['part']) for row in data['warnings'] if row['code'] == 'PART_REBUILT'],
                         [('PART_REBUILT', 'Lid.SLDPRT')])

    def test_an_older_version_is_marked_when_its_new_one_fails(self):
        self.export()
        self.change(self.lid, [Body('Lid_Body', box((41, 3, 25)))], 'r2')
        self.sw.bad.add('Lid_Body')
        data, _ = self.export(skip_failed=True)
        self.assertEqual(data['also_in_the_set'], [{'name': 'Lid', 'outdated': True}])
        self.assertTrue((self.out / 'Lid.stl').is_file())

    def test_names_and_others(self):
        self.export()
        self.items = [{'document_path': self.arm.path, 'up': 'Z', 'name': 'Arm_v2'}]
        data, _ = self.export()
        self.assertEqual([(item['name'], item['why']) for item in data['retired']], [('Arm', 'the same bodies under another name')])
        self.assertEqual(data['also_in_the_set'], [{'name': 'Lid'}])
        data, _ = self.export(retire_others=True)
        self.assertEqual([(item['name'], item['why']) for item in data['retired']], [('Lid', 'not in this call')])
        self.assertEqual(sorted(path.name for path in self.out.glob('*.stl')), ['Arm_v2.stl'])
        self.items = [{'document_path': self.arm.path, 'name': 'One'}, {'document_path': self.lid.path, 'name': 'one'}]
        with self.assertRaises(ProgramError) as refused:
            self.export()
        self.assertEqual(refused.exception.code, 'DUPLICATE_NAME')

    def test_unsaved_parts(self):
        self.sw.open_document(self.lid.path)
        self.lid.dirty = True
        with self.assertRaises(ProgramError) as refused:
            self.export()
        self.assertEqual(refused.exception.code, 'DOCUMENT_DIRTY')
        self.assertEqual(refused.exception.details['documents'], [self.lid.path])

    def test_a_busy_file_leaves_the_folder_as_it_was(self):
        self.export()
        before = {path.name: pid.file_sha(path) for path in self.out.glob('*.*')}
        self.change(self.arm, [Body('Arm_Body', wedge((32, 20, 10)))], 'r2')
        self.change(self.lid, [Body('Lid_Body', box((41, 3, 25)))], 'r2')
        from solidworks_mcp.automation import publish
        real, held = publish.rename, []

        def rename(source, target, **options):
            if Path(target).name == 'Lid.stl' and not held:
                held.append(1)
                raise PermissionError(13, 'held by the slicer')
            return real(source, target, **options)
        with mock.patch.object(publish, 'rename', rename), self.assertRaises(ProgramError) as refused:
            self.export()
        self.assertEqual(refused.exception.code, 'PUBLISH_BLOCKED')
        self.assertEqual({path.name: pid.file_sha(path) for path in self.out.glob('*.*')}, before)

    def test_print_rules_of_the_program(self):
        """A print group is one file, settings say how it stands and what the user asked for."""
        self.arm.bodies = [Body('Frame', box((20, 20, 4))), Body('Inlay', box((8, 8, 4), (0, 30, 0))), Body('Pin', box((4, 4, 20), (0, 60, 0)))]
        self.arm.record = {'program': {'print': {
            'settings': {'Pin': {'down': [1, 0, 0], 'supports': 'tree', 'brim_mm': 4}},
            'groups': [{'name': 'Face', 'components': ['Frame', 'Inlay']}]}},
            'native': {'components': {name: {'bodies': [name]} for name in ('Frame', 'Inlay', 'Pin')}}}
        self.items = [{'document_path': self.arm.path}]
        data, _ = self.export()
        self.assertEqual({row['name'] for row in data['files']}, {'Arm_Face', 'Arm_Pin'})
        entries = {entry['name']: entry for entry in pid.read_set(self.out)['files']}
        self.assertEqual(entries['Arm_Face']['bodies'], ['Frame', 'Inlay'])
        self.assertEqual((entries['Arm_Pin']['up'], entries['Arm_Pin']['print']), ([-1., 0., 0.], {'supports': 'tree', 'brim_mm': 4}))
        self.assertEqual(entries['Arm_Pin']['size_mm'], [20., 4., 4.])
        self.items = [{'document_path': self.arm.path, 'body': 'Pin', 'name': 'Pin', 'quantity': 6}]
        data, _ = self.export()
        self.assertEqual(data['retired'], [{'name': 'Arm_Pin', 'file': data['retired'][0]['file'], 'why': 'the same bodies under another name'}])
        with self.assertRaises(ProgramError) as refused:
            self.items = [{'document_path': self.arm.path, 'body': 'Nail'}]
            self.export()
        self.assertEqual((refused.exception.code, refused.exception.details['unknown']), ('UNKNOWN_BODY', ['Nail']))

    def test_warnings_name_the_files(self):
        table = np.concatenate([box((60, 60, 4), (0, 0, 40)), box((4, 4, 38), (0, 0, 19))])      # a mushroom on a thin stem
        self.arm.bodies = [Body('Arm_Body', table)]
        self.items = [{'document_path': self.arm.path, 'up': 'Z'}]
        data, _ = self.export(table=[50, 50, 30])
        found = {item['code']: item['files'] for item in data['warnings']}
        self.assertEqual(set(found), {'SMALL_CONTACT', 'NEEDS_SUPPORT', 'LARGER_THAN_TABLE'})
        self.assertEqual(found['SMALL_CONTACT'], [{'name': 'Arm', 'contact_mm2': 16.}])

    def test_a_large_set_is_told_briefly(self):
        # 29.12.2026: 98 files of a real project answered with 24 KB, most of it the same in every row.
        pins = [Body(f'Pin{i:02d}', box((3., 3., 5. + i / 10.))) for i in range(30)]
        many = self.part('Pins', pins)
        self.sw = Automation(many, self.lid)
        self.items = [{'document_path': many.path, 'bodies': [pin.Name], 'name': pin.Name} for pin in pins]
        self.items.append({'document_path': self.lid.path, 'quantity': 3})
        data, message = self.export()
        self.assertIn('31 new', message)
        self.assertEqual(len(data['files']), 31)
        rows = {row['name']: row for row in data['files']}
        pin = next(row for name, row in rows.items() if name.endswith('Pin00'))
        self.assertEqual(pin['part'], 'Pins')
        self.assertFalse({'quantity', 'fits_table'} & set(pin))
        self.assertEqual((rows['Lid']['quantity'], 'part' in rows['Lid']), (3, False))
        self.assertIn('quantity 1', data['left_out_of_files'])
        small = next(item for item in data['warnings'] if item['code'] == 'SMALL_CONTACT')
        self.assertEqual((len(small['files']), small['count']), (12, 30))
        few, _ = self.export(items=self.items[-1:])
        self.assertNotIn('left_out_of_files', few)

    def test_parts_changed_besides_their_programs_are_named(self):
        """As export_model does; a part as its last edit left it is not read for it."""
        asked = []

        def before(automation, doc, path, checksum, record):
            asked.append((Path(path).stem, checksum == pid.file_sha(path)))
            return [{'code': 'PART_CHANGED_BY_HAND', 'message': 'The part differs', 'added': ['Hand_Chamfer']}] \
                if Path(path).stem == 'Lid' else []
        with mock.patch('solidworks_mcp.automation.hand_edits.before_delivery', before):
            data, _ = self.export(items=[{'document_path': self.arm.path}, {'document_path': self.lid.path}])
        self.assertEqual(sorted(asked), [('Arm', True), ('Lid', True)])
        named = [item for item in data['warnings'] if item['code'] == 'PART_CHANGED_BY_HAND']
        self.assertEqual([item['parts'] for item in named], [[{'part': 'Lid', 'added': ['Hand_Chamfer']}]])
        self.assertIn('Lid', [row['name'] for row in data['files']])

    def test_a_part_as_it_is(self):
        data, _ = self.export(frame='part')
        low, high = trimesh.load(self.out / 'Lid.stl', process=False).bounds
        np.testing.assert_allclose([low, high], [[-20, -1.5, -12.5], [20, 1.5, 12.5]])

    def test_the_parts_of_an_assembly(self):
        """The STL of three parts of an assembly, without STEP."""
        assembly = self.folder / 'Show.SLDASM'
        assembly.write_bytes(b'assembly')
        scan = self.part('Scan', [])
        self.sw.parts[scan.path.lower()] = scan
        with mock.patch('solidworks_mcp.automation.part_color._open', lambda automation, path, opened: 'top'), \
                mock.patch('solidworks_mcp.automation.assembly_parts_state.part_documents', lambda automation, doc: [
                    (self.arm.path, self.arm, ['Arm-1', 'Arm-2', 'Arm-3']), (self.lid.path, self.lid, ['Lid-1']), (scan.path, scan, ['Scan-1'])]), \
                mock.patch('solidworks_mcp.automation.assembly_reading.program_names', lambda doc: {'left_arm': 'Arm-1'}):
            data, _ = self.export(items=None, assembly=str(assembly))
            self.assertEqual({row['name']: row['quantity'] for row in data['files']}, {'Arm': 3, 'Lid': 1})
            self.assertEqual(data['left_out'], [{'part': 'Scan', 'reason': 'no solid body'}])
            data, _ = self.export(items=None, assembly=str(assembly), parts=['left_arm'])
            self.assertEqual((data['unchanged'], data['also_in_the_set']), (['Arm'], [{'name': 'Lid'}]))
            with self.assertRaises(ProgramError) as refused:
                self.export(items=None, assembly=str(assembly), exclude=['Nose'])
            self.assertEqual(refused.exception.code, 'UNKNOWN_COMPONENT')

    def test_arguments(self):
        for more, code in (({'items': [{'document_path': 'Arm.SLDPRT'}]}, 'INVALID_PATH'), ({'items': None}, 'INVALID_ARGUMENT'),
                           ({'items': [{'document_path': self.arm.path, 'up': 'Up'}]}, 'INVALID_ARGUMENT'),
                           ({'items': [{'document_path': self.arm.path, 'name': 'a/b'}]}, 'INVALID_ARGUMENT'),
                           ({'retire': '../old'}, 'INVALID_ARGUMENT'), ({'frame': 'world'}, 'INVALID_ARGUMENT'),
                           ({'parts': ['Arm']}, 'INVALID_ARGUMENT'), ({'table': [1]}, 'INVALID_ARGUMENT')):
            with self.subTest(more), self.assertRaises(ProgramError) as refused:
                self.export(**more)
            self.assertEqual(refused.exception.code, code)


def project(path, objects, names=None, plates=None):
    """A slicer project as Bambu Studio writes one: every mesh in a model part of its own. objects: [(name, triangles,
    transform or None, number of copies)]."""
    head = ('<?xml version="1.0" encoding="UTF-8"?><model unit="millimeter" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" '
            'xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06">')
    resources, build, settings = [], [], ['<config>']
    with zipfile.ZipFile(path, 'w') as archive:
        for number, (name, triangles, transform, copies) in enumerate(objects):
            corners, faces = np.unique(np.round(triangles.reshape(-1, 3).astype(np.float32), 6), axis=0, return_inverse=True)
            sub, top = 2 * number + 1, 2 * number + 2
            archive.writestr(f'3D/Objects/object_{number}.model', head + f'<resources><object id="{sub}" type="model"><mesh><vertices>' + ''.join(
                f'<vertex x="{x:.9g}" y="{y:.9g}" z="{z:.9g}"/>' for x, y, z in corners) + '</vertices><triangles>' + ''.join(
                f'<triangle v1="{a}" v2="{b}" v3="{c}"' + (' paint_supports="4"' if index == 1 else '') + '/>'
                for index, (a, b, c) in enumerate(faces.reshape(-1, 3))) + '</triangles></mesh></object></resources></model>')
            resources.append(f'<object id="{top}" type="model"><components><component p:path="/3D/Objects/object_{number}.model" '
                             f'objectid="{sub}" transform="1 0 0 0 1 0 0 0 1 0 0 0"/></components></object>')
            place = transform or '1 0 0 0 1 0 0 0 1 128 128 5'
            build += [f'<item objectid="{top}" transform="{place}" printable="1"/>'] * copies
            settings.append(f'<object id="{top}"><metadata key="name" value="{name}"/><part id="{sub}" subtype="normal_part">'
                            f'<metadata key="name" value="{name}"/></part></object>')
        settings.append('<plate><metadata key="plater_id" value="1"/>' + ''.join(
            f'<model_instance><metadata key="object_id" value="{2 * n + 2}"/></model_instance>' for n in range(len(objects))) + '</plate></config>')
        archive.writestr('Metadata/model_settings.config', ''.join(settings))
        archive.writestr('3D/3dmodel.model', head + '<resources>' + ''.join(resources) + '</resources><build>' + ''.join(build) + '</build></model>')


TURN = np.array([[0., -1., 0.], [1., 0., 0.], [0., 0., 1.]]) @ np.array([[1., 0., 0.], [0., .6, -.8], [0., .8, .6]])


class ShapesOfMeshes(unittest.TestCase):
    def test_moments_against_a_solid_box(self):
        """Second moments of a box about its centre: V·a²/12; a box has no third ones, two boxes have."""
        shape = pid.Shape(box((10, 20, 30), (5, 7, 9)))
        second, third = shape.moments
        np.testing.assert_allclose(np.diag(second), [6000 * v * v / 12 for v in (10, 20, 30)])
        np.testing.assert_allclose(third, 0, atol=1e-6)
        apart = pid.Shape(np.concatenate([box((2, 2, 2)), box((1, 1, 1), (10, 0, 0))]))
        # Two cubes of 8 and 1 mm3 at 0 and 10: the centre at 10/9, x³ about it as two points and their own spread.
        middle, points = 10 / 9, ((8., 0., 2.), (1., 10., 1.))
        expected = sum(m * ((x - middle) ** 3 + 3 * (x - middle) * size ** 2 / 12) for m, x, size in points)
        self.assertAlmostEqual(apart.moments[1][0, 0, 0], expected, places=6)

    def test_a_mirrored_part_is_another_part(self):
        """Volume, surface and extents of a left and a right part are the same."""
        left, right = pid.Shape(wedge()), pid.Shape(wedge(hand=-1))
        self.assertAlmostEqual(left.volume, right.volume)
        self.assertAlmostEqual(left.area, right.area)
        self.assertEqual(pid.compare(right, left)[0], 'mirrored')
        self.assertEqual(pid.compare(pid.Shape(wedge() @ TURN.T + [3, 4, 5]), left)[0], 'turned')
        self.assertEqual(pid.compare(pid.Shape(wedge(hand=-1) @ TURN.T), left)[0], 'mirrored')
        self.assertEqual(pid.compare(pid.Shape(wedge() + [100, 20, 3]), left)[0], 'same')
        self.assertEqual(pid.compare(pid.Shape(wedge((30.1, 20, 10))), left)[0], 'near')
        self.assertIsNone(pid.compare(pid.Shape(wedge((60, 20, 10))), left)[0])
        rod = lambda: np.asarray(trimesh.creation.cylinder(5, 40, sections=48).triangles, float)
        self.assertEqual(pid.compare(pid.Shape(rod() @ TURN.T), pid.Shape(rod()))[0], 'turned', 'round: no main axes of its own')

    def test_a_record_is_enough(self):
        shape = pid.Shape(wedge())
        again = pid.Shape.recorded(json.loads(json.dumps(shape.record())))
        self.assertEqual(pid.compare(again, shape)[0], 'same')

    def test_a_file_written_with_other_digits(self):
        self.assertEqual(pid.compare(pid.Shape(np.round(wedge() * 1.0000001, 5)), pid.Shape(wedge()))[0], 'same')


class WhatLiesInAPrintFile(Case):
    def setUp(self):
        super().setUp()
        self.arm = self.part('Arm', [Body('Arm_Body', wedge())])
        self.right = self.part('ArmR', [Body('ArmR_Body', wedge(hand=-1))])
        self.lid = self.part('Lid', [Body('Lid_Body', box((40, 3, 25)))])
        self.sw = Automation(self.arm, self.right, self.lid)
        self.out = self.folder / 'set'
        self.items = [{'document_path': self.arm.path, 'up': 'Z', 'quantity': 2}, {'document_path': self.right.path, 'up': 'Z'},
                      {'document_path': self.lid.path}]
        print_set.export_print_set(self.sw, str(self.out), self.items, table=[250, 250])

    def stl(self, name):
        return np.asarray(trimesh.load(self.out / name, process=False).triangles, float)

    def test_versions(self):
        """The night of 19.12: the project was made before the last change; which version is printed?"""
        project(self.out / 'plates.3mf', [('Arm.stl', self.stl('Arm.stl'), None, 1), ('ArmR.stl', self.stl('ArmR.stl'), None, 1)])
        self.change(self.arm, [Body('Arm_Body', wedge((31, 20, 10)))], 'r2')
        print_set.export_print_set(self.sw, str(self.out), self.items, table=[250, 250])
        data, message = pid.identify_print(str(self.out / 'plates.3mf'))
        rows = {row['object']: row for row in data['objects']}
        self.assertEqual((rows['Arm.stl']['state'], rows['Arm.stl']['revision']), ('retired', 'r1'))
        self.assertIn('Obsolete', rows['Arm.stl']['file'])
        self.assertEqual((rows['ArmR.stl']['state'], rows['ArmR.stl']['name'], rows['ArmR.stl']['plates']), ('current', 'ArmR', [1]))
        self.assertRegex(message, r'^2 mesh\(es\): 1 as they are now, 1 old version\(s\): Arm of \d{4}-')
        self.assertEqual(data['print_sets'][0]['not_in_file'], ['Arm', 'Lid'])
        shutil.rmtree(self.out / 'Obsolete')
        data, _ = pid.identify_print(str(self.out / 'plates.3mf'))
        row = next(row for row in data['objects'] if row['object'] == 'Arm.stl')
        self.assertEqual((row['state'], row['file_gone']), ('retired', True), 'the numbers are written down')

    def test_copies_scale_and_mirror(self):
        project(self.out / 'plates.3mf', [('Arm.stl', self.stl('Arm.stl'), None, 1), ('big', self.stl('Lid.stl'), '2 0 0 0 2 0 0 0 2 0 0 0', 1),
                                          ('flip', self.stl('ArmR.stl'), '-1 0 0 0 1 0 0 0 1 0 0 0', 3)])
        data, _ = pid.identify_print(str(self.out / 'plates.3mf'))
        rows = {row['object']: row for row in data['objects']}
        self.assertEqual((rows['big']['scale'], rows['big']['state']), ([2., 2., 2.], 'current'))
        self.assertEqual((rows['flip']['mirrored'], rows['flip']['copies']), (True, 3))
        self.assertEqual(data['print_sets'][0]['quantity_differs'], [{'name': 'Arm', 'in_file': 1, 'wanted': 2},
                                                                     {'name': 'ArmR', 'in_file': 3, 'wanted': 1}])

    def test_what_is_not_known(self):
        project(self.out / 'plates.3mf', [('own', wedge((30.3, 20, 10)), None, 1), ('other', box((5, 6, 70)), None, 1)])
        data, message = pid.identify_print(str(self.out / 'plates.3mf'))
        rows = {row['object']: row for row in data['objects']}
        self.assertEqual((rows['own']['state'], rows['own']['nearest']), ('unknown', 'Arm'))
        self.assertAlmostEqual(rows['own']['differs_by']['size_mm'][0], .3, places=3)
        self.assertNotIn('nearest', rows['other'])
        self.assertEqual(message, '2 mesh(es): 2 not known')

    def test_a_folder_without_a_set(self):
        """The user's own folder of 19.12: STL files with names of their own."""
        plain = self.folder / 'plain'
        plain.mkdir()
        for name in ('Arm.stl', 'ArmR.stl', 'Lid.stl'):
            shutil.copy(self.out / name, plain / name)
        project(plain / 'plates.3mf', [('one', self.stl('ArmR.stl'), None, 1)])
        data, message = pid.identify_print(str(plain / 'plates.3mf'))
        self.assertEqual((data['objects'][0]['state'], data['objects'][0]['name']), ('file', 'ArmR'))
        self.assertEqual(data['other_stl_files'], ['Arm.stl', 'Lid.stl'])
        one, _ = pid.identify_print(str(plain / 'Arm.stl'), [str(self.out)])
        self.assertEqual((one['objects'][0]['state'], one['objects'][0]['name']), ('current', 'Arm'))

    def test_a_file_of_the_set_itself(self):
        """Through MCP on 29.12.2026: a file of a print set was left out of the comparison and answered 'not known'."""
        data, message = pid.identify_print(str(self.out / 'Arm.stl'))
        row = data['objects'][0]
        self.assertEqual((row['state'], row['name'], row['revision'], row['document_path']), ('current', 'Arm', 'r1', self.arm.path))
        self.assertEqual(message, '1 mesh(es): 1 as they are now')
        # One part is no set with parts missing.
        self.assertFalse({'print_sets', 'other_stl_files'} & set(data))
        self.change(self.arm, [Body('Arm_Body', wedge((31, 20, 10)))], 'r2')
        print_set.export_print_set(self.sw, str(self.out), self.items, table=[250, 250])
        old = next((self.out / 'Obsolete').glob('Arm_*.stl'))
        data, message = pid.identify_print(str(old))
        self.assertEqual((data['objects'][0]['state'], data['objects'][0]['revision']), ('retired', 'r1'))
        self.assertEqual(data['directories'], [str(self.out)], 'the set the old version was moved aside from')
        self.assertIn('1 old version(s): Arm of', message)

    def test_a_file_another_program_changed(self):
        """What the set wrote about it says nothing any more, and the file itself is no answer."""
        file = self.out / 'Lid.stl'
        write_binary_stl(file, box((40, 3, 25.2)))
        data, _ = pid.identify_print(str(file))
        self.assertEqual((data['objects'][0]['state'], data['objects'][0].get('nearest')), ('unknown', None))
        # A folder below something that is no print set of this server is looked at as it is.
        (self.folder / pid.MANIFEST).write_text('{}', encoding='utf-8')
        plain = self.folder / 'plain'
        plain.mkdir()
        shutil.copy(self.out / 'Arm.stl', plain / 'Arm.stl')
        data, _ = pid.identify_print(str(plain / 'Arm.stl'))
        self.assertEqual((data['objects'][0]['state'], data['directories']), ('unknown', [str(plain)]))

    def test_refusals(self):
        sliced = self.out / 'plate.gcode.3mf'
        with zipfile.ZipFile(sliced, 'w') as archive:
            archive.writestr('3D/3dmodel.model', '<model unit="millimeter"><resources/><build/></model>')
        for file, code in ((str(sliced), 'MESH_EMPTY'), ('plates.3mf', 'INVALID_PATH'), (self.arm.path, 'INVALID_ARGUMENT')):
            with self.subTest(file), self.assertRaises(ProgramError) as refused:
                pid.identify_print(file)
            self.assertEqual(refused.exception.code, code)
        (self.out / pid.MANIFEST).write_text('{}', encoding='utf-8')
        with self.assertRaises(ProgramError) as refused:
            print_set.export_print_set(self.sw, str(self.out), self.items)
        self.assertEqual(refused.exception.code, 'PRINT_SET_UNREADABLE')


class PackAndGo(unittest.TestCase):
    ROOT = r'D:\Work\SW'

    def test_where_the_copies_go(self):
        names = [self.ROOT + r'\Top.SLDASM', self.ROOT + r'\Parts\A.SLDPRT', self.ROOT + r'\Units\Parts\A2.SLDPRT']
        found, root = pack_go.targets(names, r'D:\Work\SW\Archive\one')
        self.assertEqual(root, self.ROOT)
        self.assertEqual(found[names[2]], r'D:\Work\SW\Archive\one\Units\Parts\A2.SLDPRT')
        flat, _ = pack_go.targets(names, r'D:\x', keep_folders=False)
        self.assertEqual(flat[names[1]], r'D:\x\A.SLDPRT')
        with self.assertRaises(ProgramError) as refused:
            pack_go.targets([*names, self.ROOT + r'\Other\a.sldprt'], r'D:\x', keep_folders=False)
        self.assertEqual(refused.exception.code, 'DUPLICATE_NAME')
        away, _ = pack_go.targets([*names, r'E:\Bought\Screw.SLDPRT'], r'D:\x', root=self.ROOT)
        self.assertEqual(away[r'E:\Bought\Screw.SLDPRT'], r'D:\x\_outside\Screw.SLDPRT')

    def test_paths_of_a_record_follow_the_copy(self):
        """An edit of the copy worked on the originals: the record of an assembly names its parts by absolute paths."""
        folder = Path(tempfile.mkdtemp(prefix='pack-'))
        self.addCleanup(shutil.rmtree, folder, True)
        root, copy = folder / 'SW', folder / 'copy'
        for base in (root, copy):
            (base / 'Programs').mkdir(parents=True)
            (base / 'Programs' / 'a.py').write_text('x', encoding='utf-8')
        mapping = {pack_go._same(root / 'Parts' / 'A.SLDPRT'): str(copy / 'Parts' / 'A.SLDPRT')}
        record = {'program': {'components': [{'name': 'a', 'path': str(root / 'Parts' / 'A.SLDPRT').upper(), 'at': [1, 2, 3]}],
                              'parts': [{'source_path': str(root / 'Programs' / 'a.py')}]},
                  'source': "asm.part('a', 'Parts/A.SLDPRT')\n", 'elsewhere': r'E:\Bought\Screw.SLDPRT', 'gone': str(root / 'no.py')}
        turned = pack_go.turned(record, mapping, [(str(root), str(copy))])
        self.assertEqual(turned['program']['components'][0]['path'], str(copy / 'Parts' / 'A.SLDPRT'))
        self.assertEqual(turned['program']['parts'][0]['source_path'], str(copy / 'Programs' / 'a.py'))
        self.assertEqual((turned['source'], turned['elsewhere'], turned['gone']), (record['source'], record['elsewhere'], record['gone']))

    def test_references_with_the_originals_open(self):
        """SolidWorks answers with an open document of the same name: then nothing is claimed."""
        copy = r'D:\copy\Top.SLDASM'
        app = SimpleNamespace(GetDocuments=[SimpleNamespace(GetPathName=self.ROOT + r'\A.SLDPRT')],
                              GetDocumentDependencies2=lambda path, *flags: ['A', r'D:\copy\A.SLDPRT', 'B', self.ROOT + r'\B.SLDPRT'])
        automation = SimpleNamespace(app=app)
        names = [self.ROOT + r'\Top.SLDASM', self.ROOT + r'\A.SLDPRT']
        found = pack_go.references(automation, [copy], r'D:\copy', names)
        self.assertIn('not_checked', found)
        self.assertEqual(found['open'], [self.ROOT + r'\A.SLDPRT'])
        app.GetDocuments = []
        self.assertEqual(pack_go.references(automation, [copy], r'D:\copy', names),
                         {'checked': 1, 'outside': {'Top.SLDASM': [self.ROOT + r'\B.SLDPRT']}})

    def packing(self, folder, refused=(), another=None):
        """(automation, patches) of a Pack and Go that writes the copies itself; refused: names it does not copy; another:
        a document in front, which SolidWorks packs whichever one it is asked for."""
        from solidworks_mcp.automation import document_refresh, part_color
        root = folder / 'SW'
        names = [str(root / 'Top.SLDASM'), str(root / 'Parts' / 'A.SLDPRT')]
        for name in names:
            Path(name).parent.mkdir(parents=True, exist_ok=True)
            Path(name).write_bytes(name.encode())
        Path(names[1]).with_suffix('.mesh.stl').write_bytes(b'mesh')
        (root / 'Programs').mkdir()
        (root / 'Programs' / 'a.py').write_text('x', encoding='utf-8')
        (root / 'Programs' / '~$a.SLDPRT').write_bytes(b'locked')
        asked = []
        top = SimpleNamespace(GetPathName=names[0], Visible=True)
        front = SimpleNamespace(GetPathName=another, Visible=True) if another else top

        def activate(name, *how):
            app.ActiveDoc = next(doc for doc in (top, front) if doc.GetPathName == name)
        app = SimpleNamespace(ActiveDoc=front, GetDocuments=[], GetDocumentDependencies2=lambda *a: [], ActivateDoc3=activate)

        def packed():
            return names if app.ActiveDoc is top else [app.ActiveDoc.GetPathName]

        def name_them(wanted):
            asked[:] = wanted.value
            return True

        def save(pack):
            for name, copy in zip(names, asked):
                if os.path.basename(name) not in refused:
                    shutil.copy2(name, copy)
            return [4 if os.path.basename(name) in refused else 0 for name in names]
        pack = SimpleNamespace(GetDocumentSaveToNames=lambda: (True, packed(), [0] * len(packed())),
                               GetDocumentNames=lambda: (True, packed()), SetDocumentSaveToNames=name_them)
        automation = SimpleNamespace(app=app, open_document_at=lambda name: None, close_document=lambda **given: None,
                                     _get_doc_path=lambda doc: '')
        return automation, names, (mock.patch.object(pack_go, 'pack_object', lambda doc: (SimpleNamespace(SavePackAndGo=save), pack)),
                                   mock.patch.object(pack_go, 'read_scope', lambda automation: contextlib.nullcontext()),
                                   mock.patch.object(part_color, '_open', lambda automation, path, opened: top),
                                   mock.patch.object(document_refresh, 'refuse_unsaved', lambda *given: None))

    def test_a_refused_pack_leaves_no_files_in_an_empty_folder_that_was_there(self):
        folder = Path(tempfile.mkdtemp(prefix='pack-'))
        self.addCleanup(shutil.rmtree, folder, True)
        automation, names, patches = self.packing(folder, refused=('A.SLDPRT',))
        there, new = folder / 'there', folder / 'new'
        there.mkdir()
        with patches[0], patches[1], patches[2], patches[3]:
            for target in (there, new):
                with self.assertRaises(ProgramError) as refused:
                    pack_go.pack_and_go(automation, names[0], str(target), also=['Programs'])
                self.assertEqual(refused.exception.code, 'PACK_FAILED')
            self.assertEqual(list(there.iterdir()), [])
            self.assertFalse(new.exists())
            # What goes along is checked before SolidWorks writes anything, and in a dry run too.
            for given in ({}, {'dry_run': True}):
                with self.assertRaises(ProgramError) as refused:
                    pack_go.pack_and_go(automation, names[0], str(new), also=['Programs', 'Nothing'], **given)
                self.assertEqual((refused.exception.code, new.exists()), ('INVALID_PATH', False))

    def test_the_document_named_and_not_the_one_in_front(self):
        """Through MCP on 29.12.2026: with a part in front its copy was made instead of the assembly's, and the answer said
        1 document(s) copied."""
        folder = Path(tempfile.mkdtemp(prefix='pack-'))
        self.addCleanup(shutil.rmtree, folder, True)
        automation, names, patches = self.packing(folder, another=str(folder / 'Piece.SLDPRT'))
        front = automation.app.ActiveDoc
        with patches[0], patches[1], patches[2], patches[3]:
            for number, given in enumerate(({'dry_run': True}, {})):
                data, message = pack_go.pack_and_go(automation, names[0], str(folder / f'new{number}'), **given)
                self.assertEqual((data['count'], os.path.basename(data['copy'])), (2, 'Top.SLDASM'), message)
                self.assertIs(automation.app.ActiveDoc, front, 'the document in front is in front again')
            # SolidWorks keeps the other one in front: nothing is written, and it says so.
            keep = automation.app.ActivateDoc3
            automation.app.ActivateDoc3 = lambda name, *how: None
            with self.assertRaises(ProgramError) as refused:
                pack_go.pack_and_go(automation, names[0], str(folder / 'none'))
            self.assertEqual((refused.exception.code, (folder / 'none').exists()), ('DOCUMENT_CHANGED', False))
            automation.app.ActivateDoc3 = keep
            with mock.patch('solidworks_mcp.automation.graphics_mesh.active_document', lambda *given: contextlib.nullcontext()), \
                    self.assertRaises(ProgramError) as refused:
                pack_go.pack_and_go(automation, names[0], str(folder / 'none'))
        self.assertEqual((refused.exception.code, (folder / 'none').exists()), ('PACK_FAILED', False))
        self.assertIn('Piece.SLDPRT instead of Top.SLDASM', str(refused.exception))

    def test_what_goes_along(self):
        folder = Path(tempfile.mkdtemp(prefix='pack-'))
        self.addCleanup(shutil.rmtree, folder, True)
        automation, names, patches = self.packing(folder)
        new = folder / 'new'
        with patches[0], patches[1], patches[2], patches[3]:
            planned, _ = pack_go.pack_and_go(automation, names[0], str(new), also=['Programs', 'Parts'], dry_run=True)
            self.assertFalse(new.exists())
            made, _ = pack_go.pack_and_go(automation, names[0], str(new), also=['Programs', 'Parts'])
        self.assertEqual(sorted(path.relative_to(new).as_posix() for path in new.rglob('*') if path.is_file()),
                         ['Parts/A.SLDPRT', 'Parts/A.mesh.stl', 'Programs/a.py', 'Top.SLDASM'])
        # The mesh lies beside its part already.
        self.assertEqual((planned['also'], made['also'], made['meshes']), (2, 1, 1))

    def test_the_folder_must_be_new(self):
        folder = Path(tempfile.mkdtemp(prefix='pack-'))
        self.addCleanup(shutil.rmtree, folder, True)
        source = folder / 'Top.SLDASM'
        source.write_bytes(b'x')
        for target, code in ((folder, 'OUTPUT_EXISTS'), ('copy', 'INVALID_PATH')):
            with self.assertRaises(ProgramError) as refused:
                pack_go.pack_and_go(SimpleNamespace(app=None), str(source), str(target))
            self.assertEqual(refused.exception.code, code)


class Schemas(unittest.TestCase):
    def test_calls_of_the_report(self):
        from solidworks_mcp import server
        calls = {'export_print_set': [
            {'directory': r'D:\set', 'items': [{'document_path': r'D:\a.SLDPRT', 'body': 'A', 'up': 'Y', 'name': 'a', 'quantity': 2},
                                               {'document_path': r'D:\b.SLDPRT', 'up': [0, 1, 1]}], 'retire': 'Obsolete'},
            {'directory': r'D:\set', 'assembly': r'D:\a.SLDASM', 'parts': ['A'], 'frame': 'part', 'dry_run': True}],
            'identify_print': [{'file': r'D:\set\print_set.3mf', 'directories': [r'D:\set']}],
            'pack_and_go': [{'document_path': r'D:\a.SLDASM', 'directory': r'D:\copy', 'keep_folders': True, 'also': ['Programs']}]}
        for name, given in calls.items():
            tool = server._full_tool(name)
            self.assertLessEqual(len(tool.description), 1024)
            for arguments in given:
                jsonschema.validate(arguments, tool.inputSchema)
        self.assertTrue(server._is_com_free('identify_print', {}))
        self.assertFalse(server._is_com_free('export_print_set', {}))

    def test_methods_take_what_the_schemas_name(self):
        import inspect
        from solidworks_mcp import server
        from solidworks_mcp.automation.workshop import WorkshopOperations
        shared = {'execution_timeout_sec', 'idempotency_key', 'expected_revision', 'allow_unsaved_document', 'save_path', 'budget',
                  'ui_guard', 'recovery'}
        for name in ('export_print_set', 'identify_print', 'pack_and_go', 'set_part_color'):
            taken = set(inspect.signature(getattr(WorkshopOperations, name)).parameters) - {'self'}
            self.assertEqual(taken, set(server._full_tool(name).inputSchema['properties']) - shared, name)


if __name__ == '__main__':
    unittest.main()
