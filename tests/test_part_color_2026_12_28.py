"""The colour of a whole part: model.part_color, the expert tool set_part_color, the colour in the context and in the
record beside the part. SolidWorks is played by small objects."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import jsonschema

from solidworks_mcp import server
from solidworks_mcp.automation import part_color as pc
from solidworks_mcp.shape_program import ProgramError, run_program

BAR = "model.prism('Bar', [(0, 0), (9, 0), (9, 5), (0, 5)], 3)\n"
WHITE = [228 / 255, 228 / 255, 228 / 255, 1., 1., .5, .4, 0., 0.]
NONE = [-1.] * 9


def plain(values):
    return [float(v) for v in getattr(values, 'value', values)]


class Coloured:
    def __init__(self, values=None, keeps=True):
        self.now, self.keeps, self.writes = list(values or NONE), keeps, 0

    @property
    def MaterialPropertyValues(self):
        return tuple(self.now)

    @MaterialPropertyValues.setter
    def MaterialPropertyValues(self, values):
        self.writes += 1
        if self.keeps:
            # SolidWorks cuts a channel down to a step of 255.
            values = plain(values)
            self.now = [int(v * 255) / 255 for v in values[:3]] + values[3:]


class Body:
    def __init__(self, faces, values=None):
        self.faces, self.MaterialPropertyValues2 = faces, tuple(values or NONE)

    def GetFaces(self):
        return self.faces


class Part(Coloured):
    def __init__(self, path, values=WHITE, bodies=None, dirty=False, **more):
        super().__init__(values, **more)
        self.path, self.bodies, self.dirty, self.saves = str(path), bodies or [Body([Coloured()] * 6)], dirty, 0

    def GetPathName(self):
        return self.path

    def GetBodies2(self, kind, visible):
        return self.bodies

    @property
    def GetSaveFlag(self):
        return self.dirty or self.saves < self.writes

    def GraphicsRedraw2(self):
        pass


class Material:
    def __init__(self, components, rgb, clear, stubborn=False):
        self.components, self.Transparency, self.Specular, self.stubborn = components, clear, .5, stubborn
        self.PrimaryColor = self.of_file = rgb[0] | rgb[1] << 8 | rgb[2] << 16

    def GetEntities(self):
        return self.components


class Component:
    def __init__(self, name, model, values=None):
        self.Name2, self.model, self.values = name, model, list(values or NONE)

    def GetPathName(self):
        return self.model.path

    def GetModelDoc2(self):
        return self.model

    def GetMaterialPropertyValues2(self, option, names):
        return tuple(self.values)

    def SetMaterialPropertyValues2(self, values, option, names):
        self.values = plain(values)
        return True


class Assembly(Part):
    def __init__(self, path, components, materials=()):
        super().__init__(path, bodies=[Body([])])
        self.components, self.materials, self.given = components, list(materials), 0
        self.Extension = self

    def GetComponents(self, top):
        return self.components

    def GetRenderMaterials2(self, option, names):
        return self.materials

    def AddDisplayStateSpecificRenderMaterial(self, material, *rest):
        # The answer says yes; a stubborn material keeps the colour of its file (28.12.2026).
        if material.stubborn:
            material.PrimaryColor = material.of_file
        self.given += 1
        self.writes += 1
        return True, 1, 2


class App:
    ActiveDoc = None


class Automation:
    app = App()

    def __init__(self, documents):
        self.documents = {os.path.normcase(doc.path): doc for doc in documents}
        self.files, self.calls = dict(self.documents), []

    def open_document_at(self, path):
        return self.documents.get(os.path.normcase(path))

    def open_document(self, path):
        self.calls.append(('open', Path(path).stem))
        self.documents[os.path.normcase(path)] = self.files[os.path.normcase(path)]
        return {'success': True}

    def close_document(self, document_path):
        self.calls.append(('close', Path(document_path).stem))
        del self.documents[os.path.normcase(document_path)]
        return {'success': True}

    def close(self, *paths):
        for path in paths:
            del self.documents[os.path.normcase(str(path))]


def saved(doc):
    doc.saves = doc.writes
    return {'ok': True}


class Files(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        for name, target in (('solidworks_mcp.automation.documents.save_in_place', saved),
                             ('solidworks_mcp.automation.document_refresh.before_save', lambda doc: {}),
                             ('solidworks_mcp.automation.document_refresh.after_save', lambda doc, before: False),
                             ('solidworks_mcp.automation.document_refresh.keep_assembly_identity', lambda *a: True),
                             ('solidworks_mcp.automation.assembly_reading.tree_order', lambda *a: ({}, []))):
            patched = mock.patch(name, target)
            patched.start()
            self.addCleanup(patched.stop)

    def part(self, name, *args, **more):
        path = self.folder / f'{name}.SLDPRT'
        path.write_bytes(b'part')
        return Part(path, *args, **more)

    def assembly(self, components, materials=(), name='show'):
        path = self.folder / f'{name}.SLDASM'
        path.write_bytes(b'assembly')
        return Assembly(path, components, materials)


class ProgramTests(unittest.TestCase):
    def test_part_color_of_a_program(self):
        for call, wanted in (("'#7d6556', look='matte'", {'rgb': [125, 101, 86], 'look': 'matte'}),
                             ('(125, 101, 86)', {'rgb': [125, 101, 86]}),
                             ('(0.5, 0.2, 1), transparency=0.75', {'rgb': [128, 51, 255], 'transparency': .75})):
            program = run_program(BAR + f'model.part_color({call})')
            self.assertEqual(program['part_color'], wanted)
            # A colour is no geometry: nothing is rebuilt for it.
            self.assertEqual(program['program_hash'], run_program(BAR)['program_hash'])
        self.assertNotIn('part_color', run_program(BAR))
        for call in ("'brown'", '(1, 2)', '(300, 0, 0)', "'#7d6556', look='shiny'", "'#7d6556', transparency=2"):
            with self.assertRaises(ProgramError) as caught:
                run_program(BAR + f'model.part_color({call})')
            self.assertEqual(caught.exception.code, 'INVALID_COLOR', call)

    def test_a_build_paints_the_part(self):
        doc = Coloured(WHITE)
        self.assertIsNone(pc.apply_program_color(doc, {}))
        self.assertEqual(pc.apply_program_color(doc, {'part_color': {'rgb': [125, 101, 86]}}), {'rgb': '#7d6556'})
        self.assertEqual(doc.now[3:7], WHITE[3:7])                                    # the shine stays
        self.assertEqual(pc.apply_program_color(doc, {'part_color': {'rgb': [1, 2, 3], 'look': 'matte'}}),
                         {'rgb': '#010203'})
        self.assertEqual(doc.now[3:7], [1., 1., .25, .3])
        # The colour of a replaced part, unless the program has its own.
        self.assertEqual(pc.apply_program_color(doc, {}, {'rgb': '#204060', 'transparency': .5}),
                         {'rgb': '#204060', 'transparency': .5, 'from': 'replaced_part'})
        self.assertEqual(pc.apply_program_color(doc, {'part_color': {'rgb': [9, 9, 9], 'transparency': 0}},
                                                {'rgb': '#204060'}), {'rgb': '#090909'})
        self.assertEqual(pc.apply_program_color(Coloured(WHITE, keeps=False), {'part_color': {'rgb': [9, 9, 9]}})['code'],
                         'MATERIAL_WRITE_MISMATCH')

    def test_every_step_survives_reading_and_writing_again(self):
        """Colours read back and written again lost a step each time (125 to 124)."""
        doc = Coloured(WHITE)
        for step in range(256):
            pc.paint_part(doc, [step, 255 - step, 7])
            for _ in range(3):
                pc.paint_part(doc, pc.colour_facts(doc)['rgb'])
            self.assertEqual(pc.colour_facts(doc)['rgb'], f'#{step:02x}{255 - step:02x}07')

    def test_answers_and_record(self):
        from solidworks_mcp.record_codec import SIDECAR_KEYS
        from solidworks_mcp.shape_responses import compact_context, compact_mutation
        self.assertEqual(compact_context({'part_color': {'rgb': '#7d6556'}})['part_color'], {'rgb': '#7d6556'})
        self.assertEqual(compact_mutation({'part_color': {'rgb': '#7d6556'}})['part_color'], {'rgb': '#7d6556'})
        self.assertIn('part_color', SIDECAR_KEYS)                  # beside the part only: the part keeps its bytes


class ToolTests(Files):
    def test_parts_by_path(self):
        a, b = self.part('A'), self.part('B', [.1, .2, .4, 1, 1, .5, .4, .5, 0])
        sidecar = Path(a.path).with_suffix('.shape.json')
        sidecar.write_text(json.dumps({'program': {}, 'native_file_sha256': 'x'}), encoding='utf-8')
        automation = Automation([a, b])
        automation.close(b.path)
        data, message = pc.set_part_color(automation, '#7d6556', parts=[a.path, b.path], look='matte')
        self.assertEqual((pc.colour_facts(a), pc.colour_facts(b)), ({'rgb': '#7d6556'}, {'rgb': '#7d6556',
                                                                                         'transparency': .5}))
        self.assertEqual((data['painted'], data['saved'], data['colours_after']), (2, 2, {'#7d6556': ['A', 'B']}))
        self.assertEqual(data['colours_before'], {'#e4e4e4': ['A'], '#1a3366': ['B']})
        self.assertEqual(automation.calls, [('open', 'B'), ('close', 'B')])            # closed before, closed after
        self.assertEqual(json.loads(sidecar.read_text(encoding='utf-8'))['part_color'], {'rgb': '#7d6556'})
        self.assertIn('2 part(s) painted #7d6556', message)

    def test_unsaved_work_is_not_saved_along(self):
        a = self.part('A', dirty=True)
        data, _ = pc.set_part_color(Automation([a]), [1, 2, 3], parts=[a.path])
        self.assertEqual((data['painted'], data['saved'], a.saves), (1, 0, 0))
        self.assertEqual(data['unsaved'], [{'document_path': a.path, 'reason': 'it had unsaved changes before'}])

    def test_dry_run_only_reads(self):
        a, b = self.part('A'), self.part('B', bodies=[Body([Coloured([.1] * 9), Coloured()])])
        data, message = pc.set_part_color(Automation([a, b]), parts=[a.path, b.path], dry_run=True)
        self.assertEqual(data, {'colours': {'#e4e4e4': ['A', 'B']}, 'own_colours': [{'part': 'B', 'own_colours': .5}]})
        self.assertIn('nothing was changed', message)
        self.assertEqual(a.writes + b.writes, 0)

    def test_own_colours(self):
        own = lambda share: [Body([Coloured([.2] * 9) if k < share * 100 else Coloured() for k in range(100)])]
        for share in (0., .3, 1.):
            self.assertAlmostEqual(pc.own_share(self.part('A', bodies=own(share))), share, delta=.02)
        # A painted body counts with all its faces; a part without solids has none.
        mixed = self.part('A', bodies=[Body([Coloured()] * 30, [.5] * 9), Body([Coloured()] * 10)])
        self.assertEqual(pc.own_share(mixed), .75)
        self.assertEqual(pc.own_share(self.part('A', bodies=[Body([])])), 0.)
        # Named by path it is painted all the same, and the answer says what still hides the colour.
        a = self.part('A', bodies=own(1.))
        data, _ = pc.set_part_color(Automation([a]), '#7d6556', parts=[a.path])
        self.assertEqual((data['painted'], data['warnings'][0]['code']), (1, 'OWN_COLOURS_STAY'))

    def show(self):
        """The user's assembly in small: hull parts, tyres in colours of their own, a roof the assembly shows 75 %
        transparent, a part shown in red."""
        hull, roof, tyre, pin = self.part('Hull'), self.part('Roof'), self.part('Tyre', bodies=[Body([Coloured([.1] * 9)])]), \
            self.part('Pin')
        items = [Component('Hull-1', hull), Component('Roof-1', roof, WHITE[:7] + [.75, 0.]), Component('Tyre-1', tyre),
                 Component('Hull-2', hull, [.8, 0., 0., 1., 1., .5, .4, 0., 0.]), Component('Pin-1', pin)]
        roof_look = Material([items[1]], (228, 228, 227), .75)
        return self.assembly(items, [roof_look]), (hull, roof, tyre, pin), items, roof_look

    def test_an_assembly(self):
        top, (hull, roof, tyre, pin), items, look = self.show()
        data, message = pc.set_part_color(Automation([top, hull, roof, tyre, pin]), '#7d6556', assembly=top.path,
                                          exclude=['Pin'])
        self.assertEqual([pc.colour_facts(doc)['rgb'] for doc in (hull, roof, tyre, pin)],
                         ['#7d6556', '#7d6556', '#e4e4e4', '#e4e4e4'])
        self.assertEqual({item['part']: item['reason'] for item in data['kept']},
                         {'Tyre': 'shows colours of its own', 'Pin': 'excluded'})
        # The screen follows the render material: that one is changed and given to the assembly again.
        self.assertEqual((look.PrimaryColor, look.Transparency, top.given), (125 | 101 << 8 | 86 << 16, .75, 1))
        self.assertEqual([round(v, 2) for v in items[1].values], [.49, .4, .34, 1., 1., .5, .4, .75, 0.])
        self.assertEqual(data['components'], [
            {'assembly': 'show', 'components': ['Roof-1'], 'rgb': '#7d6556', 'transparency': .75, 'painted': True},
            {'assembly': 'show', 'components': ['Hull-2'], 'rgb': '#cc0000'}])
        self.assertEqual((data['painted'], data['saved'], top.saves), (2, 3, 1))
        self.assertIn('1 component(s) in the assembly', message)

    def test_components_all_or_none(self):
        top, parts, items, look = self.show()
        pc.set_part_color(Automation([top, *parts]), '#7d6556', assembly=top.path, components='keep')
        self.assertEqual((top.given, top.saves, look.PrimaryColor), (0, 0, 228 | 228 << 8 | 227 << 16))
        top, parts, items, look = self.show()
        pc.set_part_color(Automation([top, *parts]), '#7d6556', assembly=top.path, components='all')
        self.assertEqual(round(items[3].values[0], 2), .49)

    def test_a_component_that_stays_as_it_was_is_named(self):
        """A write that reads back is no proof: the screen follows the render material."""
        top, parts, items, look = self.show()
        look.stubborn = True
        data, _ = pc.set_part_color(Automation([top, *parts]), '#7d6556', assembly=top.path)
        self.assertEqual([(item['code'], item['components']) for item in data['warnings']],
                         [('COMPONENT_COLOUR_KEPT', ['Roof-1'])])
        self.assertNotIn('painted', data['components'][0])

    def test_the_program_paints_it_again(self):
        a = self.part('A')
        with mock.patch.object(pc, '_program_color', lambda path: {'rgb': [228, 228, 228]}):
            data, _ = pc.set_part_color(Automation([a]), '#7d6556', parts=[a.path])
            self.assertEqual(data['warnings'][0]['code'], 'PROGRAM_PART_COLOR')
            data, _ = pc.set_part_color(Automation([a]), '#e4e4e4', parts=[a.path])
            self.assertNotIn('warnings', data)

    def test_refusals(self):
        a = self.part('A')
        top = self.assembly([Component('A-1', a)])
        for code, arguments in (
                ('INVALID_ARGUMENT', {'rgb': '#000000'}),
                ('INVALID_ARGUMENT', {'rgb': '#000000', 'parts': [a.path], 'assembly': top.path}),
                ('INVALID_COLOR', {'parts': [a.path]}), ('INVALID_COLOR', {'rgb': 'brown', 'parts': [a.path]}),
                ('INVALID_COLOR', {'rgb': '#000000', 'parts': [a.path], 'transparency': 3}),
                ('INVALID_PATH', {'rgb': '#000000', 'parts': ['A.SLDPRT']}),
                ('INVALID_PATH', {'rgb': '#000000', 'assembly': a.path}),
                ('DOCUMENT_NOT_FOUND', {'rgb': '#000000', 'parts': [str(self.folder / 'none.SLDPRT')]}),
                ('INVALID_ARGUMENT', {'rgb': '#000000', 'parts': [a.path], 'exclude': ['A']}),
                ('UNKNOWN_COMPONENT', {'rgb': '#000000', 'assembly': top.path, 'exclude': ['Lid']})):
            with self.assertRaises(ProgramError) as caught:
                pc.set_part_color(Automation([a, top]), **arguments)
            self.assertEqual(caught.exception.code, code, arguments)
        self.assertEqual(a.writes, 0)

    def test_through_the_server(self):
        tool = server._full_tool('set_part_color')
        for arguments in ({'rgb': '#7d6556', 'parts': ['C:/a.SLDPRT'], 'look': 'matte'},
                          {'rgb': [125, 101, 86], 'assembly': 'C:/a.SLDASM', 'exclude': ['Lid'], 'transparency': 0,
                           'components': 'all', 'save': False}, {'assembly': 'C:/a.SLDASM', 'dry_run': True}):
            jsonschema.validate(arguments, tool.inputSchema)
        self.assertLessEqual(len(tool.description), 1024)
        self.assertIn('set_part_color', server.MUTATING_TOOLS)
        self.assertEqual(server._expert_category('set_part_color'), 'appearance')
        self.assertFalse(server._is_com_free('set_part_color', {}))
        from solidworks_mcp.automation.assembly_support import support
        self.assertEqual(support('set_part_color'), 'works')


if __name__ == '__main__':
    unittest.main()
