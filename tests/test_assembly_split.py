"""Without SolidWorks: split_part_to_assembly (validation; a part of copies
the way probe P42 showed: IBody2.Copy2 + CreateFeatureFromBody3 make one body without colours and with the faces in
the source order, SolidWorks truncates a colour channel on write; link="derived" the way P12 showed: InsertPart3
names the bodies '<source>-<body>', Delete/Keep keeps the selected ones, rename_body gives the names back) and
inspect_model of an assembly."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pythoncom
from win32com.client import VARIANT

from solidworks_mcp.automation import assembly_inspection as inspection
from solidworks_mcp.automation import assembly_split as split
from solidworks_mcp.shape_program import ProgramError


class ValidationTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def check(self, code, **changes):
        arguments = {'document_path': str(self.folder / 'multi.SLDPRT'), 'groups': {'a': ['A'], 'b': ['B', 'C']},
                     'directory': str(self.folder / 'parts'), 'assembly_path': str(self.folder / 'split.SLDASM'),
                     'link': 'none', 'overwrite': False}
        arguments.update(changes)
        if code is None:
            return split._validate(*arguments.values())
        with self.assertRaises(ProgramError) as caught:
            split._validate(*arguments.values())
        self.assertEqual(caught.exception.code, code)
        return caught.exception

    def test_good_arguments_name_the_owner_of_every_body(self):
        self.assertEqual(self.check(None), {'A': 'a', 'B': 'b', 'C': 'b'})

    def test_refusals(self):
        self.check('INVALID_PATH', document_path='multi.SLDPRT')
        self.check('INVALID_PATH', document_path=str(self.folder / 'multi.SLDASM'))
        self.check('INVALID_PATH', assembly_path=str(self.folder / 'split.SLDPRT'))
        self.check('INVALID_PATH', directory='parts')
        self.check('INVALID_ARGUMENT', link='copy')
        self.check('INVALID_ARGUMENT', groups={})
        self.check('INVALID_ARGUMENT', groups={'a/b': ['A']})
        self.check('INVALID_ARGUMENT', groups={'a': ['A'], 'A': ['B']})
        self.check('INVALID_ARGUMENT', groups={'a': []})
        error = self.check('INVALID_ARGUMENT', groups={'a': ['A'], 'b': ['A']})
        self.assertIn('two groups', str(error))

    def test_existing_files_need_overwrite(self):
        (self.folder / 'split.SLDASM').write_bytes(b'x')
        error = self.check('OUTPUT_EXISTS')
        self.assertEqual(error.details['existing'], [str(self.folder / 'split.SLDASM')])
        self.check(None, overwrite=True)


def stored(value):
    """What SolidWorks keeps of written material values: 8 bits per colour channel, truncated (P42)."""
    values = [float(v) for v in (value.value if isinstance(value, VARIANT) else value)]
    return [int(v * 255) / 255. for v in values[:3]] + values[3:]


def look(rgb):
    return [c / 255. for c in rgb] + [1., 1., .45, .35, 0., 0.]


class Coloured:
    """MaterialPropertyValues (faces, parts) or MaterialPropertyValues2 (bodies) as SolidWorks keeps them."""
    _colour = None

    @property
    def MaterialPropertyValues(self):
        return self._colour

    @MaterialPropertyValues.setter
    def MaterialPropertyValues(self, value):
        self._colour = stored(value)

    MaterialPropertyValues2 = MaterialPropertyValues


class Face(Coloured):
    def __init__(self, area, box, colour=None, feature=None):
        self.area, self.box, self.feature, self.body = area, box, feature, None
        self._colour = colour

    def GetArea(self):
        return self.area

    def GetBox(self):
        return list(self.box)

    def GetFeature(self):
        return self.feature

    def GetBody(self):
        return self.body


class Feature:
    def __init__(self, name, colour=None):
        self.Name, self.colour, self.reads = name, colour, 0

    def GetMaterialPropertyValues2(self, configuration, names):
        self.reads += 1
        return self.colour or [-1.] * 9


class Body(Coloured):
    def __init__(self, name, volume, faces=(), colour=None):
        self.Name, self.volume, self.faces, self.copied = name, volume, list(faces), []
        self._colour = colour

    def GetMassProperties(self, density):
        return [0, 0, 0, self.volume / 1e9]

    def GetBodyBox(self):
        return [0, 0, 0, .001, .001, .001]

    def GetFaces(self):
        return list(self.faces)

    def Select2(self, append, data):
        self.model.selected.append(self)
        return True

    def Copy2(self, preserve_face_ids):
        """A temporary body: the same faces in the same order, without colours."""
        self.copied.append(preserve_face_ids)
        return Body(self.Name, self.volume, [Face(face.area, face.box) for face in self.faces])


def box(x):
    return [x, 0., 0., x + .01, .01, .01]


class Imported:
    """The feature CreateFeatureFromBody3 makes: its faces lead to its body."""

    def __init__(self, name, body):
        self.Name, self.body = name, body

    def GetFaces(self):
        return list(self.body.faces)


class FakePart(Coloured):
    """A new part: InsertPart3 brings every source body as '<multi>-<name>'; Delete/Keep keeps the selection;
    CreateFeatureFromBody3 makes one body Imported<n> of a copy; saved, the part is titled after its file."""

    def __init__(self, source, saved, part_colour=None):
        self.source, self.saved, self.bodies, self.selected = source, saved, [], []
        self.title, self.made = 'Part1', []
        self._colour = part_colour or look((228, 228, 228))
        self.SelectionManager = SimpleNamespace(CreateSelectData=lambda: 'data')
        self.FeatureManager = SimpleNamespace(InsertDeleteBody2=self.keep)
        self.Extension = SimpleNamespace(SaveAs3=self.save_as)

    def GetTitle(self):
        return self.title

    def CreateFeatureFromBody3(self, body, make_ref_surface, options):
        self.made.append((make_ref_surface, options))
        if not body.faces:
            return None
        body.Name = f'Imported{len(self.made)}'
        for face in body.faces:
            face.body = body
        self.bodies.append(body)
        return Imported(body.Name, body)

    def InsertPart3(self, path, flags, configuration):
        self.flags = flags
        for name, volume in self.source.items():
            body = Body(f'<multi>-<{name}>', volume)
            body.model = self
            self.bodies.append(body)
        return 'multi'

    def GetBodies2(self, kind, visible_only):
        return list(self.bodies)

    def ClearSelection2(self, all_):
        self.selected = []

    def keep(self, keep_bodies):
        self.bodies = [body for body in self.bodies if body in self.selected] if keep_bodies else self.bodies
        return 'Body-Delete/Keep1'

    def save_as(self, path, version, options, a, b, c, d):
        Path(path).write_bytes(b'part')
        self.saved.append(path)
        self.title = Path(path).name
        return (True, 0, 0)


def rename(body, name, doc=None):
    body.Name = name
    return {'name': name, 'refused': False}


class MakePartTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.saved, self.closed, self.rules = [], [], []
        for target in (patch('solidworks_mcp.automation.script_helpers.rename_body', side_effect=rename),
                       patch('solidworks_mcp.automation.colour_rules.write_rules',
                             side_effect=lambda doc, rules: self.rules.append(rules))):
            target.start()
            self.addCleanup(target.stop)

    def app(self, model):
        return SimpleNamespace(DocumentVisible=lambda visible, kind: None, NewDocument=lambda *args: model,
                               CloseDoc=self.closed.append)

    def make(self, model, members, sources, link='none', source_doc=None, rules=(), references=()):
        with patch('solidworks_mcp.automation.external_refs.references', return_value=list(references)):
            return split._make_part(None, self.app(model), 'part.prtdot', r'C:\work\multi.SLDPRT', 'multi', 'wings',
                                    members, link, self.folder / 'wings.SLDPRT', sources, source_doc, rules)

    def wings(self):
        """WingL: one face of its own colour, one coloured by its feature, one plain; WingR: a body colour."""
        mirror = Feature('Mirror1', look((10, 200, 30)))
        wing_l = Body('WingL', 288., [Face(1e-4, box(0.), look((90, 140, 200))),
                                      Face(2e-4, box(.1), feature=mirror),
                                      Face(3e-4, box(.2), feature=Feature('Boss1'))])
        wing_r = Body('WingR', 288., [Face(1e-4, box(.3), feature=mirror)], colour=look((150, 80, 200)))
        return wing_l, wing_r

    def test_a_part_of_copies_holds_its_bodies_named_and_coloured_like_the_source(self):
        wing_l, wing_r = self.wings()
        sources = {'WingL': (wing_l, 288., None), 'WingR': (wing_r, 288., None), 'Housing': (None, 46000., None)}
        model = FakePart({}, self.saved)
        source_doc = SimpleNamespace(MaterialPropertyValues=look((120, 120, 250)))
        rules = [{'body': 'WingL', 'rgb': '#ff0000'}, {'body': 'Housing', 'rgb': '#00ff00'},
                 {'normal_dir': [0, 1, 0], 'rgb': '#0000ff'}, {'feature': 'Boss1', 'rgb': '#ffff00'},
                 {'body': 'WingR', 'component': 'Wing', 'rgb': '#00ffff'}]
        record = self.make(model, ['WingL', 'WingR'], sources, source_doc=source_doc, rules=rules)
        self.assertEqual([body.Name for body in model.bodies], ['WingL', 'WingR'])
        self.assertEqual(model.made, [(False, 1), (False, 1)])
        self.assertEqual((wing_l.copied, wing_r.copied), ([True], [True]))
        channels = lambda values: None if values is None else [round(v * 255) for v in values[:3]]
        left, right = model.bodies
        self.assertEqual([channels(face.MaterialPropertyValues) for face in left.faces],
                         [[90, 140, 200], [10, 200, 30], None])
        self.assertEqual(channels(right.MaterialPropertyValues2), [150, 80, 200])
        self.assertEqual(channels(right.faces[0].MaterialPropertyValues), [10, 200, 30])
        self.assertEqual(channels(model.MaterialPropertyValues), [120, 120, 250])
        self.assertEqual(self.rules, [[{'body': 'WingL', 'rgb': '#ff0000'}, {'normal_dir': [0, 1, 0], 'rgb': '#0000ff'}]])
        self.assertEqual((record['bodies'], record['volume_mm3'], record['external_references']),
                         (['WingL', 'WingR'], 576.0, {'count': 0, 'live': 0}))
        self.assertEqual(self.saved, [str(self.folder / 'wings.SLDPRT')])
        # Saved, the part is titled after its file: closed by its first title it would stay loaded.
        self.assertEqual(self.closed, ['wings.SLDPRT'])

    def test_a_channel_read_back_is_written_as_exactly_k_over_255(self):
        # SolidWorks reads 90/255 back one ulp below; written again as read, it would keep 89/255 (P42).
        read_back = [0.3529411764705882, 0.5490196078431373, 0.7843137254901961] + look((0, 0, 0))[3:]
        self.assertEqual([round(v * 255) for v in stored(read_back)[:3]], [89, 140, 200])
        housing = Body('Housing', 46000., [Face(1e-4, box(0.), read_back)])
        model = FakePart({}, self.saved)
        self.make(model, ['Housing'], {'Housing': (housing, 46000., None)})
        self.assertEqual([round(v * 255) for v in model.bodies[0].faces[0].MaterialPropertyValues[:3]],
                         [90, 140, 200])

    def test_faces_are_read_and_written_through_invoke_with_dispids_looked_up_once(self):
        # A wrapper per face cost 4 ms on SW2026 (P42): faces, features and bodies go through IDispatch.Invoke.
        log = []

        class PyIDispatch:
            """A raw dispatch double over an object: DISPIDs are the member names."""

            def __init__(self, target):
                self.target = target

            def GetIDsOfNames(self, name):
                log.append(name)
                return name

            def Invoke(self, dispid, lcid, flags, result, *args):
                if flags == pythoncom.DISPATCH_PROPERTYPUT:
                    setattr(self.target, dispid, args[0])
                    return None
                value = getattr(self.target, dispid)
                value = value(*args) if callable(value) else value
                if isinstance(value, list) and value and isinstance(value[0], Face):
                    return tuple(PyIDispatch(face) for face in value)
                return PyIDispatch(value) if isinstance(value, (Face, Feature, Body)) else value
        boss = Feature('Boss1', look((200, 60, 160)))
        faces = [Face(1e-4 * (i + 1), box(i / 10.), look((30, 30, 32)) if i % 3 else None, boss) for i in range(9)]
        tyre = Body('Tire', 9000., faces)
        tyre._oleobj_ = PyIDispatch(tyre)
        copy = tyre.Copy2(True)
        copy._oleobj_ = PyIDispatch(copy)
        failed = split._copy_look(tyre, copy, {}, split._Access())
        self.assertEqual(failed, 0)
        self.assertEqual([[round(v * 255) for v in face.MaterialPropertyValues[:3]] for face in copy.faces],
                         [[200, 60, 160] if i % 3 == 0 else [30, 30, 32] for i in range(9)])
        self.assertEqual(sorted(log), ['GetArea', 'GetBox', 'GetFaces', 'GetFeature', 'GetMaterialPropertyValues2',
                                       'MaterialPropertyValues', 'Name'])
        self.assertEqual(boss.reads, 1)

    def test_faces_out_of_order_pair_by_area_and_box(self):
        faces = [Face(1e-4, box(0.), look((255, 0, 0))), Face(2e-4, box(.1), look((0, 255, 0)))]
        swapped = [Face(2e-4, box(.1)), Face(1e-4, box(0.))]
        pairs = split._face_pairs(faces, swapped)
        self.assertEqual([(a.area, b.area) for a, b in pairs], [(1e-4, 1e-4), (2e-4, 2e-4)])
        self.assertIsNone(split._face_pairs(faces, swapped[:1]))
        self.assertIsNone(split._face_pairs(faces, [Face(1e-4, box(0.)), Face(2e-4, box(.5))]))
        # Faces of one area (walls and floors of pockets) pair by their box.
        walls = [Face(1e-4, box(i / 10.)) for i in range(5)]
        copies = [Face(1e-4, box(i / 10.)) for i in (3, 1, 4, 0, 2)]
        self.assertEqual([copies.index(b) for _, b in split._face_pairs(walls, copies)], [3, 1, 4, 0, 2])

    def test_faces_that_do_not_pair_off_fail_and_close_the_part(self):
        body = Body('Housing', 46000., [Face(1e-4, box(0.), look((255, 0, 0)))])
        body.Copy2 = lambda preserve: Body('Housing', 46000., [Face(1e-4, box(.4))])
        model = FakePart({}, self.saved)
        with self.assertRaises(ProgramError) as caught:
            self.make(model, ['Housing'], {'Housing': (body, 46000., None)})
        self.assertEqual(caught.exception.code, 'BODY_MISMATCH')
        self.assertEqual(caught.exception.details['colours_not_copied'], ['Housing'])
        self.assertEqual((self.saved, self.closed), ([], ['Part1']))

    def test_a_copy_that_makes_no_body_fails_and_closes_the_part(self):
        empty = Body('Housing', 46000., [])
        model = FakePart({}, self.saved)
        with self.assertRaises(ProgramError) as caught:
            self.make(model, ['Housing'], {'Housing': (empty, 46000., None)})
        self.assertEqual((caught.exception.code, caught.exception.details['body']), ('INSERT_PART_FAILED', 'Housing'))
        self.assertEqual(self.closed, ['Part1'])

    def test_derived_inserts_the_source_and_keeps_its_group_under_their_names(self):
        source = {'Housing': 46000., 'WingL': 288., 'WingR': 288.}
        model = FakePart(source, self.saved)
        sources = {name: (None, volume, None) for name, volume in source.items()}
        record = self.make(model, ['WingL', 'WingR'], sources, link='derived', rules=[{'rgb': '#ff0000'}],
                           references=[{'status': 'in_context'}])
        self.assertEqual(model.flags, 1 | 1048576)
        self.assertEqual(sorted(body.Name for body in model.bodies), ['WingL', 'WingR'])
        self.assertEqual((record['bodies'], record['volume_mm3'], record['external_references']),
                         (['WingL', 'WingR'], 576.0, {'count': 1, 'live': 1}))
        self.assertEqual((self.rules, self.closed), ([], ['wings.SLDPRT']))

    def test_a_missing_body_closes_the_new_part(self):
        model = FakePart({'Housing': 1.}, [])
        with self.assertRaises(ProgramError) as caught:
            self.make(model, ['WingL'], {'WingL': (None, 1., None)}, link='derived')
        self.assertEqual(caught.exception.code, 'BODY_NOT_FOUND')
        self.assertEqual(model.flags, 1 | 1048576)
        self.assertEqual(self.closed, ['Part1'])


class SplitFlowTests(unittest.TestCase):
    """split_part_to_assembly end to end on fakes: a part of copies per group, the assembly of them."""

    def test_parts_of_copies_and_the_assembly(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            source_path = folder / 'multi.SLDPRT'
            source_path.write_bytes(b'source')
            bodies = [Body(name, volume, [Face(1e-4 * (i + 1), box(i / 10.), look((40, 40, 40)))])
                      for i, (name, volume) in enumerate((('Housing', 46000.), ('WingL', 288.), ('WingR', 288.),
                                                          ('Spare', 10.)))]
            source = SimpleNamespace(GetType=lambda: 1, GetSaveFlag=lambda: False, GetBodies2=lambda *a: bodies,
                                     MaterialPropertyValues=look((228, 228, 228)))
            models = []

            def new_document(*args):
                models.append(FakePart({}, []))
                models[-1].title = f'Part{len(models)}'
                return models[-1]
            closed = []
            app = SimpleNamespace(DocumentVisible=lambda visible, kind: None, NewDocument=new_document,
                                  CloseDoc=closed.append)
            assembly_saved = []
            assembly = SimpleNamespace(Extension=SimpleNamespace(SaveAs3=lambda path, *a: (
                assembly_saved.append(path) or Path(path).write_bytes(b'asm') or (True, 0, 0))),
                Save3=lambda *a: (True, 0, 0))
            automation = SimpleNamespace(app=app, get_active_doc=lambda: (source, None),
                                         _get_doc_path=lambda doc: str(source_path),
                                         _resolve_document_template=lambda kind: ('part.prtdot', None),
                                         _create_from_template=lambda kind: (assembly, None))
            placed = lambda items, doc=None: {'ok': True, 'components': [
                {'component': Path(item['path']).stem + '-1'} for item in items]}
            with patch('solidworks_mcp.automation.shape_observation.activate_target'), \
                    patch('solidworks_mcp.automation.build_assembly.add_components', side_effect=placed), \
                    patch('solidworks_mcp.automation.assembly_split._source_rules', return_value=[
                        {'body': 'Housing', 'rgb': '#ff0000'}]), \
                    patch('solidworks_mcp.automation.script_helpers.rename_body', side_effect=rename), \
                    patch('solidworks_mcp.automation.colour_rules.write_rules') as written, \
                    patch('solidworks_mcp.automation.external_refs.references', return_value=[]):
                data = split.split_part_to_assembly(
                    automation, str(source_path), {'housing': ['Housing'], 'wings': ['WingL', 'WingR']},
                    str(folder / 'parts'), str(folder / 'split.SLDASM'))
            self.assertTrue(data['ok'])
            self.assertEqual([(part['name'], part['bodies'], part['component'], part['external_references'])
                              for part in data['parts']],
                             [('housing', ['Housing'], 'housing-1', {'count': 0, 'live': 0}),
                              ('wings', ['WingL', 'WingR'], 'wings-1', {'count': 0, 'live': 0})])
            self.assertEqual([[body.Name for body in model.bodies] for model in models],
                             [['Housing'], ['WingL', 'WingR']])
            self.assertEqual((data['left_out'], data['checks']['volume_mm3']['delta']), (['Spare'], 0.))
            self.assertEqual(closed, ['housing.SLDPRT', 'wings.SLDPRT'])
            self.assertEqual(written.call_args_list[0][0][1], [{'body': 'Housing', 'rgb': '#ff0000'}])
            self.assertEqual(written.call_count, 1)
            self.assertEqual(assembly_saved, [str(folder / 'split.SLDASM')])


class InspectionTests(unittest.TestCase):
    def setUp(self):
        self.doc = SimpleNamespace(GetComponents=lambda top: [
            SimpleNamespace(Name2='insert_a-1', GetPathName=lambda: r'C:\p\insert_a.SLDPRT'),
            SimpleNamespace(Name2='housing-1', GetPathName=lambda: r'C:\p\housing.SLDPRT')],
                                   FirstFeature=lambda: None)
        self.automation = SimpleNamespace(app=None)
        for target in (patch('solidworks_mcp.automation.assembly_reading.tree_order', return_value=({}, [])),
                       patch('solidworks_mcp.automation.build_assembly._placed_copies',
                             side_effect=lambda item, kind=0: [('Body', item.Name2)])):
            target.start()
            self.addCleanup(target.stop)

    def run_pairs(self, evidence, **limits):
        query = {'id': 'fit', 'a': {'component': 'insert_a-1'}, 'b': {'component': 'housing-1'}, **limits}
        with patch('solidworks_mcp.automation.build_assembly._pair_evidence', return_value=evidence):
            return inspection.inspect_assembly(self.automation, self.doc, r'C:\work\split.SLDASM', 'rev',
                                               body_pairs=[query])['body_pairs'][0]

    def test_a_pair_of_components_with_its_clearance_check(self):
        pair = self.run_pairs((0., .1, [[0, 10.1, 0], [0, 10, 0]], []), min_clearance_mm=.095, max_clearance_mm=.105)
        self.assertEqual((pair['relation'], pair['clearance_mm']), ('SEPARATED', .1))
        self.assertTrue(pair['clearance_check']['passed'])
        self.assertFalse(self.run_pairs((0., .2, None, []), max_clearance_mm=.105)['clearance_check']['passed'])
        overlap = self.run_pairs((12.5, None, None, []), min_clearance_mm=.05)
        self.assertEqual((overlap['relation'], overlap['clearance_mm'], overlap['clearance_check']['passed']),
                         ('OVERLAP', 0., False))
        self.assertIsNone(self.run_pairs((0., None, None, ['X']), min_clearance_mm=.05)['clearance_check']['passed'])

    def test_refusals(self):
        for options in ({'sections': [{}]}, {'printability': {}}, {'insertion': {'body': 'x'}},
                        {'components': ['a']}, {'precision': 'delivery'}):
            with self.subTest(options=options), self.assertRaises(ProgramError) as caught:
                inspection.inspect_assembly(self.automation, self.doc, 'p', 'r', **options)
            self.assertEqual(caught.exception.code, 'ASSEMBLY_NOT_SUPPORTED')
        for query, code in (({'id': 'x', 'a': {'body': 'A'}, 'b': {'component': 'housing-1'}}, 'ASSEMBLY_NOT_SUPPORTED'),
                            ({'id': 'x', 'a': {'component': 'nope-1'}, 'b': {'component': 'housing-1'}},
                             'UNKNOWN_COMPONENT'),
                            ({'id': 'x', 'a': {'component': 'housing-1'}, 'b': {'component': 'housing-1'}},
                             'BODY_PAIR_SCOPE')):
            with self.subTest(query=query), self.assertRaises(ProgramError) as caught:
                inspection.inspect_assembly(self.automation, self.doc, 'p', 'r', body_pairs=[query])
            self.assertEqual(caught.exception.code, code)

    def test_interference_names_components(self):
        with patch('solidworks_mcp.automation.build_assembly.component_interference',
                   return_value={'overlaps': []}) as measured:
            answer = inspection.inspect_assembly(self.automation, self.doc, 'p', 'r', interference={
                'bodies': ['insert_a-1', 'housing-1'], 'min_clearance_mm': .05, 'max_pairs': 10})
        self.assertEqual(answer['interference'], {'overlaps': []})
        self.assertEqual(measured.call_args[0][2:], (['insert_a-1', 'housing-1'], .05, 10))
        self.assertEqual(answer['kind'], 'assembly')


if __name__ == '__main__':
    unittest.main()
