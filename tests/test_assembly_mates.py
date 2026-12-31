"""Without SolidWorks: the mate rules (which entities a mate takes, how far a
placement is from it), mates and ports in assembly programs (entities, names, the default fixing, the draft, the edit
plan), the create -> check -> roll back core on a fake assembly whose solver is a function, free_motion, and ports
in shape programs and through add_port on a fake part (the native calls are the ones probed live on SW2026:
probes p17-p25 in %TEMP%\\sw-mcp-asm\\probes)."""
import json
import math
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from solidworks_mcp.automation import assembly_build as build
from solidworks_mcp.automation import assembly_mates as mates
from solidworks_mcp.automation import assembly_program as programs
from solidworks_mcp.automation import mate_rules as rules
from solidworks_mcp.automation import ports
from solidworks_mcp.automation.assembly_transforms import matrix16, same_placement
from solidworks_mcp.shape_program import ProgramError, run_program


def values(variant):
    return list(getattr(variant, 'value', variant))


# ---------------------------------------------------------------------------------------------
# Mate rules
# ---------------------------------------------------------------------------------------------

PLANE_Y0 = {'kind': 'plane', 'point': [0., 0., 0.], 'normal': [0., 1., 0.]}
AXIS_Z = {'kind': 'axis', 'point': [0., 0., 0.], 'direction': [0., 0., 1.]}


class RuleTests(unittest.TestCase):
    def test_what_a_port_gives_each_kind(self):
        self.assertEqual(rules.roles('coincident', 'port', 'port'), ('coordinate_system', 'coordinate_system'))
        self.assertEqual(rules.roles('coincident', 'port', 'plane'), ('plane', 'plane'))
        self.assertEqual(rules.roles('coincident', 'axis', 'port'), ('axis', 'axis'))
        self.assertEqual(rules.roles('concentric', 'port', 'port'), ('axis', 'axis'))
        self.assertEqual(rules.roles('distance', 'port', 'port'), ('plane', 'plane'))
        self.assertEqual(rules.roles('distance', 'port', 'axis'), ('axis', 'axis'))
        self.assertEqual(rules.roles('parallel', 'port', 'plane'), ('axis', 'plane'))
        self.assertEqual(rules.roles('angle', 'port', 'port'), ('axis', 'axis'))
        self.assertEqual(rules.roles('lock', 'component', 'component'), ('component', 'component'))
        self.assertEqual(rules.NATIVE_TYPES['concentric'], 0)       # SolidWorks takes no concentric of two axes

    def test_pairs_solidworks_does_not_mate(self):
        for kind, a, b in (('concentric', 'plane', 'plane'), ('angle', 'plane', 'axis'), ('tangent', 'plane', 'plane'),
                           ('coincident', 'component', 'plane'), ('distance', 'port', 'coordinate_system')):
            with self.subTest(kind=kind, a=a, b=b), self.assertRaises(rules.MateError) as caught:
                rules.roles(kind, a, b)
            self.assertEqual(caught.exception.code, 'INVALID_MATE')

    def test_values_and_alignments(self):
        self.assertEqual(rules.check_value('distance', -2, ('plane', 'plane')), -2.)
        self.assertEqual(rules.check_value('angle', 30), 30.)
        self.assertIsNone(rules.check_value('coincident', None))
        for kind, value, found in (('distance', 0, None), ('distance', -1, ('axis', 'axis')), ('angle', 180, None),
                                   ('angle', 0, None), ('coincident', 3, None), ('distance', None, None),
                                   ('distance', True, None)):
            with self.subTest(kind=kind, value=value), self.assertRaises(rules.MateError):
                rules.check_value(kind, value, found)
        self.assertEqual(rules.check_align('coincident', 'anti_aligned'), 'anti_aligned')
        for kind, align in (('coincident', 'anti'), ('perpendicular', 'aligned'), ('lock', 'aligned')):
            with self.subTest(kind=kind, align=align), self.assertRaises(rules.MateError):
                rules.check_align(kind, align)

    def test_default_planes_keep_their_case(self):
        self.assertEqual(rules.native_feature('plane', 'Top', 'plane'), 'Top Plane')
        self.assertEqual(rules.native_feature('plane', 'top', 'plane'), 'top')
        self.assertEqual(rules.native_feature('port', 'shaft', 'axis'), 'shaft_Axis')
        self.assertEqual(rules.native_feature('port', 'shaft', 'plane'), 'shaft_Plane')
        self.assertEqual(rules.native_feature('port', 'shaft', 'coordinate_system'), 'shaft')

    def test_coincident_planes(self):
        lifted = {'kind': 'plane', 'point': [3., 2., 1.], 'normal': [0., -1., 0.]}
        measured = rules.measure('coincident', PLANE_Y0, lifted)
        self.assertAlmostEqual(measured['distance_mm'], 2.)
        self.assertAlmostEqual(measured['angle_deg'], 0.)
        self.assertFalse(measured['aligned'])
        self.assertEqual(rules.meets('coincident', measured), (False, 'DISTANCE'))
        flush = {'kind': 'plane', 'point': [5., 0., 9.], 'normal': [0., -1., 0.]}
        self.assertEqual(rules.meets('coincident', rules.measure('coincident', PLANE_Y0, flush)), (True, None))
        self.assertEqual(rules.meets('coincident', rules.measure('coincident', PLANE_Y0, flush), 'aligned'),
                         (False, 'ALIGNMENT'))
        tilted = {'kind': 'plane', 'point': [0., 0., 0.], 'normal': [0., math.cos(0.1), math.sin(0.1)]}
        self.assertEqual(rules.meets('coincident', rules.measure('coincident', PLANE_Y0, tilted)), (False, 'ANGLE'))

    def test_a_distance_has_the_side_of_the_normal_of_a(self):
        above = {'kind': 'plane', 'point': [0., 3., 0.], 'normal': [0., 1., 0.]}
        self.assertEqual(rules.meets('distance', rules.measure('distance', PLANE_Y0, above, 3.)), (True, None))
        measured = rules.measure('distance', PLANE_Y0, above, -3.)
        self.assertAlmostEqual(measured['signed_mm'], 3.)
        self.assertAlmostEqual(measured['distance_mm'], 6.)
        # Seen from the other plane the same pair is 3 mm below it.
        self.assertAlmostEqual(rules.measure('distance', above, PLANE_Y0, -3.)['distance_mm'], 0.)
        # A plane and an axis: the side of the plane, whichever comes first.
        axis = {'kind': 'axis', 'point': [0., 4., 0.], 'direction': [1., 0., 0.]}
        self.assertAlmostEqual(rules.measure('distance', axis, PLANE_Y0, 4.)['distance_mm'], 0.)
        self.assertAlmostEqual(rules.measure('distance', PLANE_Y0, axis, 4.)['distance_mm'], 0.)

    def test_axes_ports_and_angles(self):
        apart = {'kind': 'axis', 'point': [3., 4., 9.], 'direction': [0., 0., -1.]}
        measured = rules.measure('concentric', AXIS_Z, apart)
        self.assertAlmostEqual(measured['distance_mm'], 5.)
        self.assertFalse(measured['aligned'])
        self.assertAlmostEqual(rules.measure('distance', AXIS_Z, apart, 5.)['distance_mm'], 0.)
        skew = {'kind': 'axis', 'point': [0., 4., 7.], 'direction': [math.sin(.5), 0., math.cos(.5)]}
        measured = rules.measure('distance', AXIS_Z, skew, 4.)     # the shortest distance of two skew lines
        self.assertAlmostEqual(measured['distance_mm'], 0.)
        self.assertEqual(measured['angle_deg'], 0.)
        self.assertEqual(rules.meets('perpendicular', rules.measure('perpendicular', AXIS_Z, {
            'kind': 'axis', 'point': [0., 0., 0.], 'direction': [1., 0., 0.]})), (True, None))
        turned = {'kind': 'axis', 'point': [0., 0., 0.], 'direction': [0., math.sin(math.radians(30)),
                                                                       math.cos(math.radians(30))]}
        self.assertAlmostEqual(rules.measure('angle', AXIS_Z, turned, 30.)['angle_deg'], 0.)
        self.assertAlmostEqual(rules.measure('angle', AXIS_Z, turned, 150.)['angle_deg'], 0.)   # either way round
        frame = {'origin': (1., 2., 3.), 'x_axis': (1., 0., 0.), 'y_axis': (0., 1., 0.), 'z_axis': (0., 0., 1.)}
        systems = [rules.port_geometry(frame, 'coordinate_system'),
                   rules.port_geometry({**frame, 'origin': (1., 2., 7.)}, 'coordinate_system')]
        self.assertAlmostEqual(rules.measure('coincident', *systems)['distance_mm'], 4.)
        self.assertEqual(rules.port_geometry(frame, 'plane'), {'kind': 'plane', 'point': [1., 2., 3.],
                                                               'normal': [0., 0., 1.]})

    def test_placed_geometry(self):
        array = matrix16((10, 0, 0), ('z', 90))          # part X along assembly Y
        placed = rules.placed({'kind': 'axis', 'point': [1., 0., 0.], 'direction': [1., 0., 0.]}, array)
        self.assertEqual([round(v, 9) for v in placed['point']], [10., 1., 0.])
        self.assertEqual([round(v, 9) for v in placed['direction']], [0., 1., 0.])


# ---------------------------------------------------------------------------------------------
# Assembly programs with mates
# ---------------------------------------------------------------------------------------------

MATED = """asm = assembly('M')
block = asm.part('block', 'parts/block.SLDPRT')
lid = asm.part('lid', 'parts/lid.SLDPRT', at=(7, 30, -5), rotate=('y', 20))
pin = asm.part('pin', 'parts/pin.SLDPRT', at=(50, 0, 0))
axle = asm.part('axle', 'parts/axle.SLDPRT', at=(80, 10, 0))
wheel = asm.part('wheel', 'parts/wheel.SLDPRT', at=(80, 10, 9))
asm.mate.coincident(lid.plane('Top'), block.plane('top'), align='aligned', name='lid_on_block')
asm.mate.coincident(lid.plane('Front'), block.plane('Front'))
asm.mate.coincident(lid.plane('Right'), block.plane('Right'))
asm.mate.concentric(wheel.port('bore'), axle.port('shaft'), align='aligned')
asm.mate.distance(axle.port('shaft'), wheel.port('bore'), 0.3, name='wheel_gap')
"""
PARTS = {'block': "model.prism('Block', [(-20, -20), (20, -20), (20, 20), (-20, 20)], 20, center=(0, 10, 0), "
                  "axis='Y')\nmodel.plane('top', origin=(0, 20, 0), normal=(0, 1, 0))",
         'lid': "model.prism('Lid', [(-20, -20), (20, -20), (20, 20), (-20, 20)], 5, center=(0, 2.5, 0), axis='Y')",
         'pin': "model.revolve('Pin', [(0, 2.9), (30, 2.9)])",
         'axle': "model.revolve('Axle', [(0, 5), (5, 5), (5, 2), (30, 2)], axis='Z', origin=(0, 0, 0))\n"
                 "model.port('shaft', (0, 0, 5), (0, 0, 1))",
         'wheel': "model.revolve('Wheel', [(0, 2.2), (0, 10), (6, 10), (6, 2.2)], axis='Z', origin=(0, 0, 0), "
                  "closed=True)\nmodel.port('bore', (0, 0, 0), (0, 0, 1))"}


class ProgramMateTests(unittest.TestCase):
    def test_mates_entities_and_names(self):
        program = programs.run_assembly_program(MATED)
        self.assertEqual([mate['name'] for mate in program['mates']],
                         ['lid_on_block', 'coincident_lid_block', 'coincident_lid_block_2', 'concentric_wheel_axle',
                          'wheel_gap'])
        self.assertEqual(program['mates'][0], {'name': 'lid_on_block', 'kind': 'coincident',
                                               'a': {'component': 'lid', 'entity': 'plane', 'name': 'Top'},
                                               'b': {'component': 'block', 'entity': 'plane', 'name': 'top'},
                                               'align': 'aligned'})
        self.assertEqual(program['mates'][4]['value'], 0.3)

    def test_a_mated_component_is_free_and_the_first_of_its_group_fixed(self):
        program = programs.run_assembly_program(MATED)
        self.assertEqual({item['name']: item['fixed'] for item in program['components']},
                         {'block': True, 'lid': False, 'pin': True, 'axle': True, 'wheel': False})
        explicit = programs.run_assembly_program(MATED.replace("asm.part('lid', 'parts/lid.SLDPRT',",
                                                               "asm.part('lid', 'parts/lid.SLDPRT', fixed=True,"))
        fixed = {item['name']: item['fixed'] for item in explicit['components']}
        self.assertEqual((fixed['block'], fixed['lid']), (False, True))       # the group has a fixed member
        floating = programs.run_assembly_program(
            MATED.replace("asm.part('axle', 'parts/axle.SLDPRT', at=(80, 10, 0))",
                          "asm.part('axle', 'parts/axle.SLDPRT', at=(80, 10, 0), fixed=False)")
            .replace("asm.part('wheel', 'parts/wheel.SLDPRT', at=(80, 10, 9))",
                     "asm.part('wheel', 'parts/wheel.SLDPRT', at=(80, 10, 9), fixed=False)"))
        self.assertEqual([item['fixed'] for item in floating['components'][3:]], [False, False])
        lone = programs.run_assembly_program("asm = assembly('a')\nasm.part('a', 'a.SLDPRT')\n")
        self.assertNotIn('mates', lone)
        self.assertTrue(lone['components'][0]['fixed'])

    def test_refusals(self):
        head = ("asm = assembly('a')\na = asm.part('a', 'a.SLDPRT')\nb = asm.part('b', 'b.SLDPRT')\n"
                "d = asm.define('d', 'd.SLDPRT')\n")
        for line, code in (("asm.mate.coincident(a.plane('Top'), a.plane('Front'))", 'INVALID_MATE'),
                           ("asm.mate.coincident(d.plane('Top'), a.plane('Top'))", 'INVALID_MATE'),
                           ("asm.mate.concentric(a.plane('Top'), b.plane('Top'))", 'INVALID_MATE'),
                           ("asm.mate.coincident(a, b)", 'INVALID_MATE'),
                           ("asm.mate.lock(a.plane('Top'), d)", 'INVALID_MATE'),
                           ("asm.mate.distance(a.plane('Top'), b.plane('Top'), 0)", 'INVALID_MATE'),
                           ("asm.mate.angle(a.axis('x'), b.axis('y'), 190)", 'INVALID_MATE'),
                           ("asm.mate.coincident(a.plane('Top'), b.plane('Top'), align='anti')", 'INVALID_MATE'),
                           ("asm.mate.coincident(a.plane('Top@x'), b.plane('Top'))", 'INVALID_MATE'),
                           ("asm.mate.coincident(a.plane('Top'), b.plane('Top'), name='1x')", 'INVALID_MATE'),
                           ("asm.mate.coincident(a.plane('Top'), b.plane('Top'), name='m')\n"
                            "asm.mate.parallel(a.plane('Front'), b.plane('Front'), name='m')", 'DUPLICATE_MATE')):
            with self.subTest(line=line), self.assertRaises(ProgramError) as caught:
                programs.run_assembly_program(head + line)
            self.assertEqual(caught.exception.code, code)
        locked = programs.run_assembly_program(head + "asm.mate.lock(a, b)")
        self.assertEqual(locked['mates'][0]['a'], {'component': 'a', 'entity': 'component', 'name': None})

    def test_the_hash_and_the_edit_plan_follow_the_mates(self):
        old = EditPlans.paths(programs.run_assembly_program(MATED))
        changed = EditPlans.paths(programs.run_assembly_program(MATED.replace('0.3,', '0.5,')))
        self.assertNotEqual(programs.program_hash(old), programs.program_hash(changed))
        self.assertEqual(programs.plan_edit(old, changed),
                         {'remove': [], 'add': [], 'move': [], 'fix': [], 'release': [],
                          'mates_remove': ['wheel_gap'], 'mates_add': ['wheel_gap']})
        refiled = EditPlans.paths(programs.run_assembly_program(MATED.replace('parts/wheel.SLDPRT',
                                                                              'parts/wheel2.SLDPRT')))
        plan = programs.plan_edit(old, refiled)
        self.assertEqual((plan['remove'], plan['add']), (['wheel'], ['wheel']))
        self.assertEqual(plan['mates_remove'], ['concentric_wheel_axle', 'wheel_gap'])
        self.assertEqual(plan['mates_add'], ['concentric_wheel_axle', 'wheel_gap'])
        gone = EditPlans.paths(programs.run_assembly_program(MATED.replace(
            "asm.mate.distance(axle.port('shaft'), wheel.port('bore'), 0.3, name='wheel_gap')\n", '')))
        self.assertEqual(programs.plan_edit(old, gone)['mates_remove'], ['wheel_gap'])
        self.assertEqual(programs.plan_edit(old, gone)['mates_add'], [])


class EditPlans:
    @staticmethod
    def paths(program, folder='C:/work'):
        for item in program['components']:
            item['path'] = folder + '/' + item['file']
        return program


class MateDraftTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        (self.folder / 'parts').mkdir()
        for name, source in PARTS.items():
            (self.folder / 'parts' / f'{name}.SLDPRT').write_bytes(b'fixture')
            (self.folder / 'parts' / f'{name}.shape.json').write_text(json.dumps({'source': source, 'program': {}}),
                                                                      encoding='utf-8')

    def draft(self, code):
        return programs.draft(programs.resolve(programs.run_assembly_program(code), str(self.folder)))

    def test_every_mate_measured_and_one_warning_per_moved_component(self):
        draft = self.draft(MATED)
        found = {item['name']: item for item in draft['mates']}
        self.assertFalse(found['lid_on_block']['satisfied'])
        self.assertEqual(found['lid_on_block']['free'], ['lid'])
        self.assertTrue(found['concentric_wheel_axle']['satisfied'])
        self.assertFalse(found['wheel_gap']['satisfied'])         # the wheel starts 9 mm out, not 5.3
        self.assertAlmostEqual(found['wheel_gap']['residual']['signed_mm'], 4.)
        moved = [item for item in draft['warnings'] if item['code'] == 'MATE_DISAGREES_WITH_PLACEMENT']
        self.assertEqual([item['moves'] for item in moved], [['lid'], ['wheel']])
        self.assertEqual(moved[0]['mates'], ['lid_on_block', 'coincident_lid_block', 'coincident_lid_block_2'])

    def test_a_placement_that_meets_the_mates(self):
        draft = self.draft(MATED.replace("at=(7, 30, -5), rotate=('y', 20)", 'at=(0, 20, 0)')
                           .replace('at=(80, 10, 9)', 'at=(80, 10, 5.3)'))
        self.assertTrue(all(item['satisfied'] for item in draft['mates']))
        self.assertEqual(draft['warnings'], [])

    def test_unknown_entities_and_two_fixed_components(self):
        draft = self.draft(MATED.replace("block.plane('top')", "block.plane('roof')")
                           .replace("asm.part('lid', 'parts/lid.SLDPRT',", "asm.part('lid', 'parts/lid.SLDPRT', "
                                                                           "fixed=True,")
                           .replace("asm.part('block', 'parts/block.SLDPRT')",
                                    "asm.part('block', 'parts/block.SLDPRT', fixed=True)"))
        codes = [(item['code'], item.get('name'), item.get('moves')) for item in draft['warnings']]
        self.assertIn(('MATE_ENTITY_UNKNOWN', 'roof', None), codes)
        unknown = next(item for item in draft['warnings'] if item['code'] == 'MATE_ENTITY_UNKNOWN')
        self.assertEqual(unknown['known'], ['Front', 'Right', 'Top', 'top'])
        both = [item for item in draft['warnings'] if item['code'] == 'MATE_DISAGREES_WITH_PLACEMENT']
        self.assertEqual([item.get('mate') for item in both if not item['moves']],
                         ['coincident_lid_block', 'coincident_lid_block_2'])
        self.assertIsNone(next(item for item in draft['mates'] if item['name'] == 'lid_on_block')['satisfied'])

    def test_analyze_lists_the_mates(self):
        answer = build.execute_assembly_program(None, MATED, 'analyze', output_path=str(self.folder / 'm.SLDASM'))
        self.assertEqual(len(answer['mates']), 5)


# ---------------------------------------------------------------------------------------------
# A fake assembly: parts with planes, axes and coordinate systems, a solver that is a function
# ---------------------------------------------------------------------------------------------

def plane(name, origin, normal):
    data = [1., 0., 0., 0., 1., 0., *normal, *(v / 1000. for v in origin), 1., 0., 0., 0.]
    return Feature(name, 'RefPlane', SimpleNamespace(Transform=SimpleNamespace(ArrayData=data)))


def axis(name, origin, direction):
    end = [o + 10. * d for o, d in zip(origin, direction)]
    return Feature(name, 'RefAxis', SimpleNamespace(GetRefAxisParams=lambda: [v / 1000. for v in list(origin) + end]))


class Feature:
    def __init__(self, name, kind, specific=None):
        self.Name, self.kind, self.specific, self.doc = name, kind, specific, None

    def GetTypeName2(self):
        return self.kind

    def GetSpecificFeature2(self):
        return self.specific

    def Select2(self, append, mark):
        self.doc.selected = self
        return True


class Part:
    def __init__(self, path, features, systems=None):
        self.path, self.features, self.systems = path, {f.Name: f for f in features}, systems or {}
        self.Extension = SimpleNamespace(GetCoordinateSystemTransformByName=lambda name: SimpleNamespace(
            ArrayData=self.systems[name]) if name in self.systems else None)

    def GetType(self):
        return 1

    def FeatureByName(self, name):
        return self.features.get(name)

    def GetPathName(self):
        return self.path


class Component:
    def __init__(self, name, part, array, fixed=False):
        self.Name2, self.part, self.fixed, self.status = name, part, fixed, 3 if fixed else 2
        self.Transform2 = SimpleNamespace(ArrayData=list(array))

    def GetModelDoc2(self):
        return self.part

    def FeatureByName(self, name):
        return self.part.FeatureByName(name)

    def GetPathName(self):
        return self.part.path

    def GetConstrainedStatus(self):
        return self.status

    def IsFixed(self):
        return self.fixed

    def place(self, at=(0, 0, 0), rotate=None):
        self.Transform2 = SimpleNamespace(ArrayData=matrix16(at, rotate))


class MateFeature(Feature):
    def __init__(self, doc, data, code):
        super().__init__(f'Mate{len(doc.made) + 1}', 'MateCoincident')
        self.doc, self.data, self.code = doc, data, code
        # IMate2.Type: what the doubled SolidWorks made (doc.made_type overrides the requested kind).
        self.specific = SimpleNamespace(Type=doc.made_type if doc.made_type is not None else
                                        getattr(data, 'kind', None))

    def GetErrorCode2(self):
        return self.code, False

    def GetDefinition(self):
        return self.data

    def ModifyDefinition(self, data, doc, component):
        self.data = data
        self.doc.solve(self)
        return True


class Assembly:
    def __init__(self, components):
        self.components = {item.Name2: item for item in components}
        self.made, self.selected, self.rebuilds, self.codes, self.solver, self.refuse = [], None, 0, [], None, False
        self.made_type = None
        self.Extension = SimpleNamespace(DeleteSelection2=self.delete)
        for item in components:
            for feature in item.part.features.values():
                feature.doc = self

    def GetType(self):
        return 2

    def GetComponentByName(self, name):
        return self.components.get(name)

    def GetComponents(self, top_level):
        return list(self.components.values())

    def FeatureByName(self, name):
        return next((item for item in self.made if item.Name == name), None)

    def CreateMateData(self, kind):
        return SimpleNamespace(kind=kind)

    def CreateMate(self, data):
        if self.refuse:
            return None
        feature = MateFeature(self, data, self.codes.pop(0) if self.codes else 0)
        self.made.append(feature)
        self.solve(feature)
        return feature

    def solve(self, feature):
        if self.solver:
            self.solver(feature)

    def EditRebuild3(self):
        self.rebuilds += 1

    def ClearSelection2(self, all_):
        self.selected = None

    def delete(self, options):
        if self.selected in self.made:
            self.made.remove(self.selected)
            return True
        return False

    def tree(self):
        return {}, [(item.Name, item.kind, (item.code, False)) for item in self.made]


class CoreCase(unittest.TestCase):
    def setUp(self):
        block = Part('C:/w/block.SLDPRT', [plane('top', (0, 20, 0), (0, 1, 0)), plane('Top Plane', (0, 0, 0), (0, 1, 0)),
                                           plane('Front Plane', (0, 0, 0), (0, 0, 1))])
        lid = Part('C:/w/lid.SLDPRT', [plane('Top Plane', (0, 0, 0), (0, 1, 0)),
                                       plane('Front Plane', (0, 0, 0), (0, 0, 1)), axis('edge', (0, 0, 0), (1, 0, 0))])
        frame = [1., 0., 0., 0., 1., 0., 0., 0., 1., 0., 0., 0.005, 1., 0., 0., 0.]
        axle = Part('C:/w/axle.SLDPRT', [Feature('shaft', 'CoordSys'), axis('shaft_Axis', (0, 0, 5), (0, 0, 1)),
                                         plane('shaft_Plane', (0, 0, 5), (0, 0, 1))], {'shaft': frame})
        wheel = Part('C:/w/wheel.SLDPRT', [Feature('bore', 'CoordSys'), axis('bore_Axis', (0, 0, 0), (0, 0, 1)),
                                           plane('bore_Plane', (0, 0, 0), (0, 0, 1))],
                     {'bore': [1., 0., 0., 0., 1., 0., 0., 0., 1., 0., 0., 0., 1., 0., 0., 0.]})
        self.block = Component('block-1', block, matrix16(), fixed=True)
        self.lid = Component('lid-1', lid, matrix16((7, 30, -5), ('y', 20)))
        self.axle = Component('axle-1', axle, matrix16((80, 10, 0)), fixed=True)
        self.wheel = Component('wheel-1', wheel, matrix16((83, 14, 20), ('x', 25)))
        self.doc = Assembly([self.block, self.lid, self.axle, self.wheel])
        tree = patch.object(mates, 'tree_order', side_effect=lambda automation, doc: doc.tree())
        tree.start()
        self.addCleanup(tree.stop)
        utility = SimpleNamespace(CreateTransform=lambda array: SimpleNamespace(ArrayData=values(array)))
        self.automation = SimpleNamespace(app=SimpleNamespace(GetMathUtility=lambda: utility))

    def make(self, kind, a, b, value=None, align=None, name=None, guard=()):
        spec = {'kind': kind, 'a': a, 'b': b, 'value': value, 'align': align, 'name': name}
        return mates.create_mate(self.automation, self.doc, spec, guard=guard)


class CoreTests(CoreCase):
    def test_a_mate_that_holds_is_kept_under_its_name(self):
        self.doc.solver = lambda feature: self.lid.place((7, 20, -5))
        answer = self.make('coincident', {'component': 'lid-1', 'entity': 'plane', 'name': 'Top'},
                           {'component': 'block-1', 'entity': 'plane', 'name': 'top'}, align='aligned',
                           name='lid_on_block')
        self.assertTrue(answer['ok'], answer)
        self.assertEqual((answer['mate'], answer['solved'], answer['error_code']), ('lid_on_block', True, 0))
        data = self.doc.made[0].data
        self.assertEqual((data.kind, data.MateAlignment), (0, 0))
        self.assertEqual([item.Name for item in values(data.EntitiesToMate)], ['Top Plane', 'top'])
        self.assertEqual(answer['made']['native'], 'lid_on_block')
        self.assertEqual(answer['constrained'], {'lid-1': 'under_defined', 'block-1': 'fully_defined'})

    def test_an_error_rolls_the_mate_back(self):
        self.doc.codes = [47]
        answer = self.make('coincident', {'component': 'lid-1', 'entity': 'plane', 'name': 'Top'},
                           {'component': 'block-1', 'entity': 'plane', 'name': 'top'})
        self.assertEqual((answer['ok'], answer['reason'], answer['cause'], answer['error_code']),
                         (False, 'MATE_FAILED', 'ERROR', 47))
        self.assertEqual(answer['error_name'], 'swFeatureErrorMateIlldefined')
        self.assertTrue(answer['removed'])
        self.assertEqual(self.doc.made, [])

    def test_a_placement_off_the_intent_rolls_back(self):
        self.doc.solver = lambda feature: self.lid.place((7, 21, -5))
        answer = self.make('coincident', {'component': 'lid-1', 'entity': 'plane', 'name': 'Top'},
                           {'component': 'block-1', 'entity': 'plane', 'name': 'top'})
        self.assertEqual((answer['ok'], answer['cause']), (False, 'DISTANCE'))
        self.assertAlmostEqual(answer['measured']['distance_mm'], 1.)
        self.assertEqual(self.doc.made, [])

    def test_a_distance_on_the_wrong_side_is_flipped_once(self):
        def solve(feature):
            side = -1 if not feature.data.FlipDimension else 1
            self.wheel.place((80, 10, 5 + side * 0.3))
        self.doc.solver = solve
        answer = self.make('distance', {'component': 'axle-1', 'entity': 'port', 'name': 'shaft'},
                           {'component': 'wheel-1', 'entity': 'port', 'name': 'bore'}, value=0.3)
        self.assertTrue(answer['ok'], answer)
        self.assertTrue(answer['flipped'])
        self.assertEqual([item.Name for item in values(self.doc.made[0].data.EntitiesToMate)],
                         ['shaft_Plane', 'bore_Plane'])
        self.assertEqual((self.doc.made[0].data.kind, self.doc.made[0].data.Distance), (5, 0.0003))

    def test_ports_give_their_axes_to_concentric(self):
        self.doc.solver = lambda feature: self.wheel.place((80, 10, 12))
        answer = self.make('concentric', {'component': 'wheel-1', 'entity': 'port', 'name': 'bore'},
                           {'component': 'axle-1', 'entity': 'port', 'name': 'shaft'}, align='aligned')
        self.assertTrue(answer['ok'], answer)
        self.assertEqual(self.doc.made[0].data.kind, 0)
        self.assertEqual([item.Name for item in values(self.doc.made[0].data.EntitiesToMate)],
                         ['bore_Axis', 'shaft_Axis'])

    def test_a_mate_that_breaks_an_earlier_one_rolls_back(self):
        self.doc.solver = lambda feature: self.lid.place((7, 20, -5))
        first = self.make('coincident', {'component': 'lid-1', 'entity': 'plane', 'name': 'Top'},
                          {'component': 'block-1', 'entity': 'plane', 'name': 'top'}, name='lid_on_block')
        self.doc.solver = lambda feature: self.lid.place((0, 25, 0))      # off the first mate, no error
        second = self.make('coincident', {'component': 'lid-1', 'entity': 'plane', 'name': 'Front'},
                           {'component': 'block-1', 'entity': 'plane', 'name': 'Front'}, guard=[first['made']])
        self.assertEqual((second['ok'], second['cause']), (False, 'BREAKS_MATE'))
        self.assertEqual(second['broken'], [{'mate': 'lid_on_block', 'cause': 'DISTANCE'}])
        self.assertEqual([item.Name for item in self.doc.made], ['lid_on_block'])

    def test_refusals_change_nothing(self):
        lid_top = {'component': 'lid-1', 'entity': 'plane', 'name': 'Top'}
        self.doc.made.append(MateFeature(self.doc, None, 0))
        self.doc.made[0].Name = 'taken'
        for a, b, kind, value, name, reason in (
                ({'component': 'nobody-1', 'entity': 'plane', 'name': 'Top'}, lid_top, 'coincident', None, None,
                 'COMPONENT_NOT_FOUND'),
                ({'component': 'block-1', 'entity': 'plane', 'name': 'roof'}, lid_top, 'coincident', None, None,
                 'ENTITY_NOT_FOUND'),
                ({'component': 'block-1', 'entity': 'axis', 'name': 'top'}, lid_top, 'parallel', None, None,
                 'ENTITY_KIND_MISMATCH'),
                (lid_top, {'component': 'lid-1', 'entity': 'plane', 'name': 'Front'}, 'coincident', None, None,
                 'INVALID_MATE'),
                ({'component': 'block-1', 'entity': 'plane', 'name': 'top'}, lid_top, 'distance', 0, None,
                 'INVALID_MATE'),
                ({'component': 'block-1', 'entity': 'plane', 'name': 'top'}, lid_top, 'coincident', None, 'taken',
                 'NAME_TAKEN')):
            with self.subTest(reason=reason):
                answer = self.make(kind, a, b, value=value, name=name)
                self.assertEqual((answer['ok'], answer['reason'], answer['part_changed']), (False, reason, False))
        self.assertEqual(len(self.doc.made), 1)

    def test_a_mate_of_another_type_rolls_back(self):
        self.doc.made_type = 3
        self.doc.solver = lambda feature: self.lid.place((7, 20, -5))
        answer = self.make('coincident', {'component': 'lid-1', 'entity': 'plane', 'name': 'Top'},
                           {'component': 'block-1', 'entity': 'plane', 'name': 'top'})
        self.assertEqual((answer['ok'], answer['cause'], answer['removed']), (False, 'TYPE', True))
        self.assertIn('parallel', answer['message'])

    def test_nothing_made(self):
        self.doc.refuse = True
        answer = self.make('coincident', {'component': 'lid-1', 'entity': 'plane', 'name': 'Top'},
                           {'component': 'block-1', 'entity': 'plane', 'name': 'top'})
        self.assertEqual((answer['ok'], answer['cause'], answer['removed']), (False, 'NOT_CREATED', False))

    def test_a_lock_takes_the_components(self):
        answer = self.make('lock', {'component': 'lid-1'}, {'component': 'block-1'})
        self.assertTrue(answer['ok'], answer)
        self.assertEqual(values(self.doc.made[0].data.EntitiesToMate), [self.lid, self.block])
        self.assertEqual(self.doc.made[0].data.kind, 16)

    def test_the_kind_of_an_entity_is_read_from_the_part(self):
        self.assertEqual(mates._entity_kind(self.wheel, 'bore'), 'port')
        self.assertEqual(mates._entity_kind(self.wheel, 'bore_Axis'), 'axis')
        self.assertEqual(mates._entity_kind(self.block, 'Top'), 'plane')
        self.assertIsNone(mates._entity_kind(self.block, 'roof'))


class ProgramBuildTests(CoreCase):
    def test_a_failing_program_mate_names_its_cause(self):
        program = programs.run_assembly_program(MATED)
        names = {'block': 'block-1', 'lid': 'lid-1', 'pin': 'pin-1', 'axle': 'axle-1', 'wheel': 'wheel-1'}
        self.doc.codes = [0, 47, 0, 47]         # made together, then one by one
        self.doc.solver = lambda feature: self.lid.place((0, 20, 0))
        with self.assertRaises(ProgramError) as caught:
            build._make_mates(self.automation, self.doc, program, names, {'lid_on_block', 'coincident_lid_block'},
                              {}, history='C:/w/h.SLDASM')
        error = caught.exception
        self.assertEqual((error.code, error.details['mate'], error.details['history']),
                         ('MATE_FAILED', 'coincident_lid_block', 'C:/w/h.SLDASM'))
        self.assertEqual(error.details['answer']['error_code'], 47)
        self.assertEqual([item.Name for item in self.doc.made], ['lid_on_block'])

    def test_the_summary_measures_every_mate_again(self):
        program = programs.run_assembly_program(MATED)
        names = {'block': 'block-1', 'lid': 'lid-1', 'axle': 'axle-1', 'wheel': 'wheel-1'}
        self.doc.solver = lambda feature: (self.lid.place((0, 20, 0)), self.wheel.place((80, 10, 5.3)))
        made = build._make_mates(self.automation, self.doc, program, names,
                                 {'lid_on_block', 'concentric_wheel_axle', 'wheel_gap'}, {})
        self.assertEqual(sorted(made), ['concentric_wheel_axle', 'lid_on_block', 'wheel_gap'])
        program['mates'] = [mate for mate in program['mates'] if mate['name'] in made]
        summary = build._mates_summary(self.automation, self.doc, program, names, made)
        self.assertEqual((summary['count'], summary['holding']), (3, 3))
        self.assertEqual(summary['free_components'], ['lid', 'wheel'])
        self.wheel.place((80, 10, 9))
        summary = build._mates_summary(self.automation, self.doc, program, names, made)
        self.assertEqual([item['name'] for item in summary['items'] if not item['holds']], ['wheel_gap'])


class TogetherTests(CoreCase):
    """The mates of an assembly are made in one go and checked after one rebuild;
    one by one only when they do not all hold."""
    NAMES = {'block': 'block-1', 'lid': 'lid-1', 'axle': 'axle-1', 'wheel': 'wheel-1'}
    THREE = {'lid_on_block', 'concentric_wheel_axle', 'wheel_gap'}

    def setUp(self):
        super().setUp()
        self.program = programs.run_assembly_program(MATED)

    def make_all(self, wanted=None, made=None):
        return build._make_mates(self.automation, self.doc, self.program, self.NAMES, wanted or self.THREE,
                                 {} if made is None else made)

    def test_one_rebuild_for_all(self):
        self.doc.solver = lambda feature: (self.lid.place((0, 20, 0)), self.wheel.place((80, 10, 5.3)))
        made = self.make_all()
        self.assertEqual(self.doc.rebuilds, 1)
        self.assertEqual([item.Name for item in self.doc.made], ['lid_on_block', 'concentric_wheel_axle', 'wheel_gap'])
        self.assertEqual(list(made), ['lid_on_block', 'concentric_wheel_axle', 'wheel_gap'])
        # The record is the one a mate made alone gets.
        self.doc.made.clear()
        spec = next(build._mate_spec(mate, self.NAMES) for mate in self.program['mates'] if mate['name'] == 'wheel_gap')
        alone = mates.create_mate(self.automation, self.doc, spec)
        self.assertEqual(made['wheel_gap'], alone['made'])

    def test_a_distance_on_the_wrong_side_is_turned_without_making_the_mates_again(self):
        def solve(feature):
            self.lid.place((0, 20, 0))
            turned = any(getattr(item.data, 'FlipDimension', False) for item in self.doc.made)
            self.wheel.place((80, 10, 5.3 if turned else 4.7))
        self.doc.solver = solve
        made = self.make_all()
        self.assertEqual((len(made), len(self.doc.made), self.doc.rebuilds), (3, 3, 2))

    def test_mates_that_do_not_hold_together_are_made_one_by_one(self):
        start = {item.Name2: list(item.Transform2.ArrayData) for item in (self.lid, self.wheel)}
        seen = []

        def solve(feature):
            # The first attempt of all three leaves the wheel off its gap; alone they hold, from where they stood.
            if len(seen) == 3:
                for item in (self.lid, self.wheel):
                    self.assertTrue(same_placement(start[item.Name2], item.Transform2.ArrayData, 1e-9, 1e-9), item.Name2)
            seen.append(feature)
            self.lid.place((0, 20, 0))
            self.wheel.place((80, 10, 7 if len(seen) <= 3 else 5.3))
        self.doc.solver = solve
        made = self.make_all()
        self.assertEqual((len(seen), len(self.doc.made)), (6, 3))
        self.assertEqual(sorted(made), sorted(self.THREE))
        self.assertTrue(all(mates.check_made(self.automation, self.doc, item)[0] for item in made.values()))

    def test_an_earlier_mate_turned_off_is_named(self):
        self.doc.solver = lambda feature: (self.lid.place((0, 20, 0)), self.wheel.place((80, 10, 5.3)))
        made = self.make_all({'lid_on_block'})
        self.doc.solver = lambda feature: (self.lid.place((0, 25, 0)), self.wheel.place((80, 10, 5.3)))
        with self.assertRaises(ProgramError) as caught:
            self.make_all({'concentric_wheel_axle', 'wheel_gap'}, made)
        self.assertEqual((caught.exception.details['mate'], caught.exception.details['answer']['cause']),
                         ('concentric_wheel_axle', 'BREAKS_MATE'))
        self.assertEqual([item.Name for item in self.doc.made], ['lid_on_block'])

    def test_a_mate_that_stays_is_not_passed_over(self):
        self.doc.codes = [0, 47]
        self.doc.Extension = SimpleNamespace(DeleteSelection2=lambda options: False)
        with self.assertRaises(ProgramError) as caught:
            self.make_all()
        self.assertEqual(caught.exception.code, 'MATE_FAILED')
        self.assertEqual(len(caught.exception.details['mates']), 3)

    def test_an_entity_that_is_missing_makes_nothing(self):
        for mate in self.program['mates']:
            if mate['name'] == 'wheel_gap':
                mate['a'] = {**mate['a'], 'name': 'nowhere'}
        with self.assertRaises(ProgramError) as caught:
            self.make_all({'lid_on_block', 'wheel_gap'})
        self.assertEqual((caught.exception.code, caught.exception.details['mate']), ('MATE_FAILED', 'lid_on_block'))
        self.doc.solver = lambda feature: self.lid.place((0, 20, 0))
        with self.assertRaises(ProgramError) as caught:
            self.make_all({'lid_on_block', 'wheel_gap'})
        self.assertEqual((caught.exception.code, caught.exception.details['mate']), ('ENTITY_NOT_FOUND', 'wheel_gap'))


class MotionTests(CoreCase):
    def test_free_held_and_coupled_motions(self):
        start = list(self.wheel.Transform2.ArrayData)

        def solve():
            # The mates keep the origin and the Z axis of the wheel: a turn about Z stays, everything else goes back.
            array = list(self.wheel.Transform2.ArrayData)
            if [round(v, 9) for v in array[6:12]] != [round(v, 9) for v in start[6:12]]:
                self.wheel.Transform2 = SimpleNamespace(ArrayData=list(start))
        self.doc.EditRebuild3 = solve
        utility = SimpleNamespace(CreateTransform=lambda array: SimpleNamespace(ArrayData=values(array)))
        automation = SimpleNamespace(app=SimpleNamespace(GetMathUtility=lambda: utility))
        self.wheel.Transform2 = SimpleNamespace(ArrayData=matrix16((80, 10, 5.3)))
        start[:] = self.wheel.Transform2.ArrayData
        with patch.object(mates, '_assembly', return_value=(automation, self.doc)):
            answer = mates.free_motion('wheel-1')
        self.assertEqual(answer['free'], ['turn_z'])
        self.assertEqual(answer['held'], ['move_x', 'move_y', 'move_z', 'turn_x', 'turn_y'])
        self.assertTrue(answer['restored'])
        self.assertEqual(answer['at'], [80.0, 10.0, 5.3])
        self.assertEqual(answer['moved_together'], [])

    def locked(self, back=True):
        """The lid is locked to the wheel, which only turns about Z; the solver moves
        the lid along with it. back=False: SolidWorks does not take the lid home again."""
        from solidworks_mcp.automation.assembly_transforms import multiply, transpose
        self.wheel.place((80, 10, 5.3))
        self.lid.place((85, 10, 5.3))
        home, lid_home = list(self.wheel.Transform2.ArrayData), list(self.lid.Transform2.ArrayData)

        def same(a, b):
            return [round(v, 9) for v in a] == [round(v, 9) for v in b]
        state = {'wheel': home[:12], 'turned': False}

        def solve():
            array = list(self.wheel.Transform2.ArrayData)[:12]
            if not same(array[6:12], home[6:12]):
                array = home[:12]
                self.wheel.Transform2 = SimpleNamespace(ArrayData=list(home))
            if not same(array, state['wheel']):
                # The lock: the lid turns about the Z axis of the wheel with it.
                turn = multiply(transpose([array[0:3], array[3:6], array[6:9]]),
                                [home[0:3], home[3:6], home[6:9]])
                arm = [a - b for a, b in zip(lid_home[9:12], home[9:12])]
                at = [sum(turn[i][k] * arm[k] for k in range(3)) + home[9 + i] for i in range(3)]
                self.lid.Transform2 = SimpleNamespace(ArrayData=array[0:9] + at + home[12:])
                state.update(wheel=array, turned=True)
            if not back and state['turned'] and same(array, home[:12]):
                self.lid.Transform2 = SimpleNamespace(ArrayData=lid_home[0:9] + [.09, .01, .0053] + home[12:])
        self.doc.EditRebuild3 = solve
        utility = SimpleNamespace(CreateTransform=lambda array: SimpleNamespace(ArrayData=values(array)))
        return SimpleNamespace(app=SimpleNamespace(GetMathUtility=lambda: utility)), lid_home

    def test_what_moved_along_goes_back_too(self):
        automation, lid_home = self.locked()
        with patch.object(mates, '_assembly', return_value=(automation, self.doc)):
            answer = mates.free_motion('wheel-1')
        self.assertEqual(answer['free'], ['turn_z'])
        self.assertEqual(answer['moved_together'], [{'component': 'lid-1', 'motions': ['turn_z']}])
        self.assertTrue(answer['restored'])
        self.assertEqual([round(v, 9) for v in self.lid.Transform2.ArrayData], [round(v, 9) for v in lid_home])

    def test_a_component_that_does_not_go_back_is_an_error(self):
        automation, _ = self.locked(back=False)
        with patch.object(mates, '_assembly', return_value=(automation, self.doc)):
            with self.assertRaises(ProgramError) as caught:
                mates.free_motion('wheel-1')
        self.assertEqual((caught.exception.code, caught.exception.details['components']),
                         ('FREE_MOTION_NOT_RESTORED', ['lid-1']))
        self.assertIn('without saving', str(caught.exception))


# ---------------------------------------------------------------------------------------------
# Ports
# ---------------------------------------------------------------------------------------------

# ---------------------------------------------------------------------------------------------
# 6.46.0rc48: points, limit mates and width (probe as4a on SW2026)
# ---------------------------------------------------------------------------------------------

def point_feature(name, at):
    data = SimpleNamespace(ArrayData=[v / 1000. for v in at])
    return Feature(name, 'RefPoint', SimpleNamespace(GetRefPoint=lambda: data))


class PointWidthRuleTests(unittest.TestCase):
    def test_a_point_on_a_plane_an_axis_and_a_point(self):
        point = {'kind': 'point', 'point': [3., 25., 2.]}
        plane_ = {'kind': 'plane', 'point': [0., 20., 0.], 'normal': [0., 1., 0.]}
        line = {'kind': 'axis', 'point': [0., 25., 0.], 'direction': [0., 0., 1.]}
        self.assertAlmostEqual(rules.measure('coincident', point, plane_)['distance_mm'], 5.)
        self.assertAlmostEqual(rules.measure('coincident', line, point)['distance_mm'], 3.)
        self.assertAlmostEqual(rules.measure('coincident', point, {'kind': 'point', 'point': [3., 25., 6.]})
                               ['distance_mm'], 4.)
        self.assertAlmostEqual(rules.measure('distance', plane_, point, 5.)['distance_mm'], 0.)
        self.assertAlmostEqual(rules.measure('distance', plane_, point, -5.)['distance_mm'], 10.)
        self.assertEqual(rules.roles('coincident', 'point', 'port'), ('point', 'plane'))
        with self.assertRaises(rules.MateError):
            rules.roles('parallel', 'point', 'plane')
        self.assertEqual(rules.placed({'kind': 'point', 'point': [0., 10., 0.]}, matrix16((63, 25, 0)))['point'],
                         [63., 35., 0.])

    def test_limits_go_with_distance_and_angle_around_the_value(self):
        self.assertEqual(rules.check_limits('distance', 5., 2, 10), (2., 10.))
        self.assertIsNone(rules.check_limits('distance', 5., None, None))
        for kind, value, low, high in (('coincident', None, 1, 2), ('distance', 5., 6, 10), ('distance', 5., 2, None),
                                       ('angle', 30., 10, 200), ('distance', 5., -1, 10)):
            with self.subTest(kind=kind, low=low, high=high), self.assertRaises(rules.MateError):
                rules.check_limits(kind, value, low, high)

    def test_a_tab_centred_between_walls(self):
        walls = [{'kind': 'plane', 'point': [-6., 0., 0.], 'normal': [1., 0., 0.]},
                 {'kind': 'plane', 'point': [6., 0., 0.], 'normal': [-1., 0., 0.]}]
        tab = [{'kind': 'plane', 'point': [x - 3., 4., 0.], 'normal': [-1., 0., 0.]} for x in (2.5,)] + \
            [{'kind': 'plane', 'point': [5.5, 4., 0.], 'normal': [1., 0., 0.]}]
        self.assertAlmostEqual(rules.measure_width(walls, tab)['distance_mm'], 2.5)
        centred = [dict(tab[0], point=[-3., 4., 0.]), dict(tab[1], point=[3., 4., 0.])]
        self.assertEqual((rules.measure_width(walls, centred)['distance_mm'], rules.measure_width(walls, centred)
                          ['angle_deg']), (0., 0.))
        self.assertEqual(rules.width_roles(['plane', 'port', 'plane', 'plane']), ['plane'] * 4)
        with self.assertRaises(rules.MateError):
            rules.width_roles(['plane', 'axis', 'plane', 'plane'])


class PointWidthCoreTests(CoreCase):
    def setUp(self):
        super().setUp()
        slot = Part('C:/w/slot.SLDPRT', [plane('wall_l', (-6, 0, 0), (1, 0, 0)), plane('wall_r', (6, 0, 0), (-1, 0, 0))])
        tab = Part('C:/w/tab.SLDPRT', [plane('side_l', (-3, 0, 0), (-1, 0, 0)), plane('side_r', (3, 0, 0), (1, 0, 0))])
        pin = Part('C:/w/pin.SLDPRT', [point_feature('tip', (0, 10, 0)), plane('Top Plane', (0, 0, 0), (0, 1, 0))])
        self.slot = Component('slot-1', slot, matrix16(), fixed=True)
        self.tab = Component('tab-1', tab, matrix16((2.5, 4, 0)))
        self.pin = Component('pin-1', pin, matrix16((63, 30, 2)))
        for item in (self.slot, self.tab, self.pin):
            self.doc.components[item.Name2] = item
            for feature in item.part.features.values():
                feature.doc = self.doc

    def test_a_width_mate_takes_two_planes_a_side_and_centres_the_tab(self):
        self.doc.solver = lambda feature: self.tab.place((0, 4, 0))
        walls = [{'component': 'slot-1', 'entity': 'plane', 'name': 'wall_l'},
                 {'component': 'slot-1', 'entity': 'plane', 'name': 'wall_r'}]
        sides = [{'component': 'tab-1', 'entity': 'plane', 'name': 'side_l'},
                 {'component': 'tab-1', 'entity': 'plane', 'name': 'side_r'}]
        answer = mates.create_mate(self.automation, self.doc, {'kind': 'width', 'a': walls, 'b': sides,
                                                               'name': 'tab_in_slot'})
        self.assertTrue(answer['ok'], answer)
        data = self.doc.made[0].data
        self.assertEqual((data.kind, data.ConstraintType), (11, 0))
        self.assertEqual([item.Name for item in values(data.WidthSelection)], ['wall_l', 'wall_r'])
        self.assertEqual([item.Name for item in values(data.TabSelection)], ['side_l', 'side_r'])
        self.assertEqual(answer['made']['a2']['name'], 'wall_r')
        # Off the middle: rolled back.
        self.doc.solver = lambda feature: self.tab.place((1, 4, 0))
        answer = mates.create_mate(self.automation, self.doc, {'kind': 'width', 'a': walls, 'b': sides})
        self.assertEqual((answer['ok'], answer['cause']), (False, 'DISTANCE'))
        refused = mates.create_mate(self.automation, self.doc, {'kind': 'width', 'a': walls, 'b': [sides[0], walls[0]]})
        self.assertEqual(refused['reason'], 'INVALID_MATE')

    def test_a_limit_distance_is_made_with_its_range_and_solved_at_its_value(self):
        self.doc.solver = lambda feature: self.pin.place((63, 25, 2))
        answer = mates.create_mate(self.automation, self.doc, {
            'kind': 'distance', 'a': {'component': 'block-1', 'entity': 'plane', 'name': 'top'},
            'b': {'component': 'pin-1', 'entity': 'plane', 'name': 'Top'}, 'value': 5, 'min': 2, 'max': 10})
        self.assertTrue(answer['ok'], answer)
        data = self.doc.made[0].data
        self.assertEqual((round(data.Distance, 6), round(data.MinimumDistance, 6), round(data.MaximumDistance, 6)),
                         (.005, .002, .01))
        self.assertEqual((answer['limits'], answer['made']['limits']), ([2., 10.], [2., 10.]))

    def test_a_reference_point_on_a_plane(self):
        self.doc.solver = lambda feature: self.pin.place((63, 30, 0))
        answer = mates.create_mate(self.automation, self.doc, {
            'kind': 'coincident', 'a': {'component': 'pin-1', 'name': 'tip'},
            'b': {'component': 'block-1', 'entity': 'plane', 'name': 'Front'}})
        self.assertTrue(answer['ok'], answer)
        self.assertEqual(answer['entities'][0]['role'], 'point')
        self.assertEqual([item.Name for item in values(self.doc.made[0].data.EntitiesToMate)], ['tip', 'Front Plane'])


class PointWidthProgramTests(unittest.TestCase):
    HEAD = ("asm = assembly('a')\nslot = asm.part('slot', 'slot.SLDPRT', fixed=True)\n"
            "tab = asm.part('tab', 'tab.SLDPRT', at=(2.5, 4, 0))\npin = asm.part('pin', 'pin.SLDPRT', at=(63, 30, 2))\n")

    def test_width_points_and_limits_in_a_program(self):
        program = programs.run_assembly_program(
            self.HEAD + "asm.mate.width((slot.plane('wall_l'), slot.plane('wall_r')), (tab.plane('side_l'), "
            "tab.plane('side_r')), name='tab_in_slot')\n"
            "asm.mate.distance(slot.plane('Top'), pin.plane('Top'), 5, min=2, max=10, name='lift')\n"
            "asm.mate.coincident(pin.point('tip'), slot.plane('Front'))\n")
        width, lift, point = program['mates']
        self.assertEqual(width, {'name': 'tab_in_slot', 'kind': 'width',
                                 'a': {'component': 'slot', 'entity': 'plane', 'name': 'wall_l'},
                                 'a2': {'component': 'slot', 'entity': 'plane', 'name': 'wall_r'},
                                 'b': {'component': 'tab', 'entity': 'plane', 'name': 'side_l'},
                                 'b2': {'component': 'tab', 'entity': 'plane', 'name': 'side_r'}})
        self.assertEqual((lift['value'], lift['min'], lift['max']), (5., 2., 10.))
        self.assertEqual((point['name'], point['a']['entity']), ('coincident_pin_slot', 'point'))
        spec = build._mate_spec(width, {'slot': 'slot-1', 'tab': 'tab-1', 'pin': 'pin-1'})
        self.assertEqual([side['name'] for side in spec['a'] + spec['b']], ['wall_l', 'wall_r', 'side_l', 'side_r'])
        spec = build._mate_spec(lift, {'slot': 'slot-1', 'tab': 'tab-1', 'pin': 'pin-1'})
        self.assertEqual((spec['min'], spec['max']), (2., 10.))

    def test_width_and_limit_refusals(self):
        for line, code in (
                ("asm.mate.width((slot.plane('wall_l'), tab.plane('side_l')), (tab.plane('a'), tab.plane('b')))",
                 'INVALID_MATE'),
                ("asm.mate.width((slot.plane('wall_l'), slot.plane('wall_r')), (slot.plane('a'), slot.plane('b')))",
                 'INVALID_MATE'),
                ("asm.mate.width((slot.plane('wall_l'),), (tab.plane('a'), tab.plane('b')))", 'INVALID_MATE'),
                ("asm.mate.width((slot.axis('x'), slot.plane('wall_r')), (tab.plane('a'), tab.plane('b')))",
                 'INVALID_MATE'),
                ("asm.mate.distance(slot.plane('Top'), pin.plane('Top'), 5, min=6, max=10)", 'INVALID_MATE'),
                # coincident takes no min or max at all: the program raises.
                ("asm.mate.coincident(slot.plane('Top'), pin.plane('Top'), min=1, max=2)", 'PROGRAM_EXCEPTION')):
            with self.subTest(line=line), self.assertRaises(ProgramError) as caught:
                programs.run_assembly_program(self.HEAD + line)
            self.assertEqual(caught.exception.code, code)

    def test_the_draft_measures_a_width_from_the_programs(self):
        walls = [{'kind': 'plane', 'point': [-6., 0., 0.], 'normal': [1., 0., 0.]},
                 {'kind': 'plane', 'point': [6., 0., 0.], 'normal': [-1., 0., 0.]}]
        sides = [{'kind': 'plane', 'point': [-3., 0., 0.], 'normal': [-1., 0., 0.]},
                 {'kind': 'plane', 'point': [3., 0., 0.], 'normal': [1., 0., 0.]}]
        program = programs.run_assembly_program(
            self.HEAD + "asm.mate.width((slot.plane('wall_l'), slot.plane('wall_r')), (tab.plane('side_l'), "
            "tab.plane('side_r')))\n")
        for component in program['components']:
            component['matrix'] = matrix16(component.get('at') or (0, 0, 0))
        entities = {'slot': {('plane', 'wall_l'): walls[0], ('plane', 'wall_r'): walls[1]},
                    'tab': {('plane', 'side_l'): sides[0], ('plane', 'side_r'): sides[1]}}
        with patch.object(programs, 'draft_of', side_effect=lambda program, component: {
                'entities': entities.get(component['name'], {})}):
            warnings = []
            drafts = programs.mate_drafts(program, warnings)
        self.assertEqual((drafts[0]['satisfied'], drafts[0]['residual']['distance_mm']), (False, 2.5))
        self.assertEqual(drafts[0]['free'], ['tab'])


class PortProgramTests(unittest.TestCase):
    def test_a_port_compiles_to_a_frame(self):
        program = run_program("model.prism('B', [(-5, -5), (5, -5), (5, 5), (-5, 5)], 4, axis='Y')\n"
                              "model.port('side', (5, 2, 0), (1, 0, 0), x_axis=(0, 1, 1))\n")
        node = program['nodes'][1]
        self.assertEqual((node['kind'], node['geometry']['origin']), ('port', [5.0, 2.0, 0.0]))
        from solidworks_mcp.shape_freeform import plan_freeform
        frame = plan_freeform('port', 'side', node['geometry'], {})['frame']
        self.assertEqual(frame['z_axis'], (1.0, 0.0, 0.0))
        self.assertAlmostEqual(frame['x_axis'][1], math.sqrt(.5))
        self.assertAlmostEqual(frame['y_axis'][1], -math.sqrt(.5))

    def test_port_refusals_and_names(self):
        base = "model.prism('B', [(-5, -5), (5, -5), (5, 5), (-5, 5)], 4, axis='Y')\n"
        for line, code in (("model.port('p', (0, 0, 0), (0, 0, 0))", 'INVALID_PORT'),
                           ("model.port('p', (0, 0, 0), (0, 0, 1), x_axis=(0, 0, 3))", 'INVALID_PORT'),
                           ("model.port('p', (0, 0), (0, 0, 1))", 'INVALID_POINT')):
            with self.subTest(line=line), self.assertRaises(ProgramError) as caught:
                run_program(base + line)
            self.assertEqual(caught.exception.code, code)
        from solidworks_mcp.shape_equations import plan_recipes
        with self.assertRaises(ProgramError) as caught:
            plan_recipes(run_program(base + "model.plane('p_Axis', origin=(0, 0, 0), normal=(0, 0, 1))\n"
                                            "model.port('p', (0, 0, 0), (0, 0, 1))"), {})
        self.assertEqual(caught.exception.code, 'NATIVE_NAME_COLLISION')

    def test_ports_are_helpers_of_the_draft(self):
        from solidworks_mcp.shape_draft import draft_extents
        program = run_program("model.prism('B', [(-5, -5), (5, -5), (5, 5), (-5, 5)], 4, axis='Y')\n"
                              "model.port('far', (0, 90, 0), (0, 1, 0))\n")
        self.assertEqual(draft_extents(program)['bbox'], [-5.0, -2.0, -5.0, 5.0, 2.0, 5.0])
        entities = programs.program_entities(program)
        self.assertIn(('port', 'far'), entities)
        self.assertEqual(entities[('axis', 'far_Axis')]['direction'], [0.0, 1.0, 0.0])
        self.assertEqual(entities[('plane', 'far_Plane')]['point'], [0.0, 90.0, 0.0])


class SketchItem:
    def __init__(self, doc, kind, points):
        self.doc, self.kind, self.points = doc, kind, points

    def Select4(self, append, data):
        if not append:
            self.doc.selection = []
        self.doc.selection.append(self)
        return True


class PortPart:
    """A part that builds what make_port asks for and reads it back from what it was given."""

    def __init__(self):
        self.features, self.selection, self.hidden, self.sketch, self.calls = [], [], [], None, []
        self.SketchManager = SimpleNamespace(Insert3DSketch=self.toggle, CreatePoint=self.point,
                                             CreateLine=self.line, AddToDB=False)
        self.FeatureManager = SimpleNamespace(CreateCoordinateSystem=self.system)
        self.SelectionManager = SimpleNamespace(CreateSelectData=lambda: SimpleNamespace(Mark=0))
        self.Extension = SimpleNamespace(GetLastFeatureAdded=lambda: self.features[-1] if self.features else None,
                                         GetCoordinateSystemTransformByName=self.transform,
                                         DeleteSelection2=lambda options: True)

    def GetType(self):
        return 1

    def toggle(self, flag):
        if self.sketch is None:
            self.sketch = []
        else:
            self.features.append(Feature('3DSketch1', '3DProfileFeature'))
            self.features[-1].doc = self
            self.sketch = None

    def point(self, x, y, z):
        return SketchItem(self, 'point', [(x * 1000., y * 1000., z * 1000.)])

    def line(self, *v):
        return SketchItem(self, 'line', [tuple(c * 1000. for c in v[:3]), tuple(c * 1000. for c in v[3:])])

    def add(self, feature):
        feature.doc = self
        self.features.append(feature)
        return feature

    def system(self, origin, x_axis, y_axis, z_axis):
        self.calls.append(('system', origin, values(x_axis), values(y_axis), values(z_axis)))
        x_line, z_line = values(x_axis)[0], values(z_axis)[0]
        unit = lambda line: [(b - a) / 10. for a, b in zip(*line.points)]
        x, z = unit(x_line), unit(z_line)
        y = [z[1] * x[2] - z[2] * x[1], z[2] * x[0] - z[0] * x[2], z[0] * x[1] - z[1] * x[0]]
        feature = Feature('Coordinate System1', 'CoordSys')
        feature.array = x + y + z + [v / 1000. for v in origin.points[0]] + [1., 0., 0., 0.]
        return self.add(feature)

    def transform(self, name):
        feature = self.FeatureByName(name)
        return SimpleNamespace(ArrayData=feature.array) if feature is not None else None

    def InsertAxis2(self, auto):
        line = self.selection[0]
        self.calls.append(('axis', line.kind))
        params = [v / 1000. for v in list(line.points[0]) + list(line.points[1])]
        self.add(Feature('Axis1', 'RefAxis', SimpleNamespace(GetRefAxisParams=lambda: params)))
        return True

    def CreatePlaneThru3Points3(self, flag):
        a, b, c = (item.points[0] for item in self.selection)
        self.calls.append(('plane', [item.kind for item in self.selection]))
        u = [q - p for p, q in zip(a, b)]
        w = [q - p for p, q in zip(a, c)]
        n = [u[1] * w[2] - u[2] * w[1], u[2] * w[0] - u[0] * w[2], u[0] * w[1] - u[1] * w[0]]
        length = math.sqrt(sum(v * v for v in n))
        feature = self.add(Feature('Plane1', 'RefPlane'))
        feature.normal = [v / length for v in n]
        return feature

    def ClearSelection2(self, all_):
        self.selection = []

    def FeatureByName(self, name):
        return next((item for item in self.features if item.Name == name), None)

    def BlankRefGeom(self):
        self.hidden.append(self.selected.Name)

    def BlankSketch(self):
        self.hidden.append(self.selected.Name)


class PortNativeTests(unittest.TestCase):
    def setUp(self):
        self.doc = PortPart()
        app = SimpleNamespace(GetUserPreferenceToggle=lambda option: True,
                              SetUserPreferenceToggle=lambda option, value: None)
        self.automation = SimpleNamespace(app=app)
        for target, value in (('solidworks_mcp.automation.ports.resolve_solidworks_constant', 0),):
            patcher = patch(target, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        normal = patch('solidworks_mcp.automation.shape_freeform.refplane_normal',
                       side_effect=lambda feature: tuple(feature.normal))
        normal.start()
        self.addCleanup(normal.stop)

    def test_make_port_builds_and_checks_four_features(self):
        from solidworks_mcp.shape_freeform import port_frame
        frame = port_frame({'origin': (1, 2, 3), 'axis': (0, 0, 2), 'x_axis': (1, 1, 0)}, 'p')
        answer = ports.make_port(self.automation, self.doc, 'shaft', frame)
        self.assertTrue(answer['ok'], answer)
        self.assertEqual(answer['features'], {'sketch': 'shaft_Points', 'coordinate_system': 'shaft',
                                              'axis': 'shaft_Axis', 'plane': 'shaft_Plane'})
        self.assertEqual([item.Name for item in self.doc.features],
                         ['shaft_Points', 'shaft', 'shaft_Axis', 'shaft_Plane'])
        system = self.doc.calls[0]
        self.assertEqual((system[1].kind, [item.kind for item in system[2]], system[3],
                          [item.kind for item in system[4]]), ('point', ['line'], [], ['line']))
        self.assertEqual(self.doc.calls[1:], [('axis', 'line'), ('plane', ['point', 'point', 'point'])])
        self.assertLess(answer['deviation_mm'], 1e-9)
        self.assertEqual(sorted(self.doc.hidden), ['shaft', 'shaft_Axis', 'shaft_Plane', 'shaft_Points'])

    def test_add_port_refuses_before_any_change(self):
        with patch('solidworks_mcp.automation.script_helpers._context', return_value=(self.automation, self.doc)):
            made = ports.add_port('mount', [0, 5, 0], [0, 1, 0])
            self.assertTrue(made['ok'], made)
            self.assertEqual(made['frame']['z_axis'], [0.0, 1.0, 0.0])
            count = len(self.doc.features)
            self.assertEqual(ports.add_port('mount', [0, 0, 0], [0, 0, 1])['reason'], 'NAME_TAKEN')
            self.assertEqual(ports.add_port('other', [0, 0, 0], [0, 0, 0])['reason'], 'INVALID_PORT')
            self.assertEqual(ports.add_port('a@b', [0, 0, 0], [0, 0, 1])['reason'], 'INVALID_PORT')
            self.assertEqual(len(self.doc.features), count)
            self.doc.GetType = lambda: 2
            with self.assertRaises(ValueError):
                ports.add_port('x', [0, 0, 0], [0, 0, 1])


class CreateTests(unittest.TestCase):
    def test_a_failed_mate_leaves_no_file(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            (folder / 'parts').mkdir()
            for name in ('block', 'lid'):
                (folder / 'parts' / f'{name}.SLDPRT').write_bytes(b'fixture')
            target = folder / 'm.SLDASM'
            closed = []
            save = lambda path, *rest: (Path(path).write_bytes(b'assembly'), (True, 0, 0))[1]
            doc = SimpleNamespace(GetTitle=lambda: 'm.SLDASM', Extension=SimpleNamespace(SaveAs3=save))
            automation = SimpleNamespace(is_connected=True, app=SimpleNamespace(CloseDoc=closed.append),
                                         _create_from_template=lambda kind: (doc, {}))
            code = ("asm = assembly('m')\nb = asm.part('b', 'parts/block.SLDPRT')\n"
                    "l = asm.part('l', 'parts/lid.SLDPRT')\nasm.mate.coincident(l.plane('Top'), b.plane('Top'))\n")
            added = {'ok': True, 'components': [{'component': 'block-1'}, {'component': 'lid-1'}]}
            with patch('solidworks_mcp.automation.build_assembly.add_components', return_value=added), \
                    patch.object(build, '_make_mates', side_effect=ProgramError('MATE_FAILED', 'm', mate='m')), \
                    self.assertRaises(ProgramError) as caught:
                build.execute_assembly_program(automation, code, 'create', output_path=str(target))
            self.assertEqual((caught.exception.code, caught.exception.details['discarded']),
                             ('MATE_FAILED', str(target)))
            self.assertFalse(target.exists())
            self.assertEqual(closed, ['m.SLDASM'])


class ContextTests(unittest.TestCase):
    def test_free_components_are_neither_fixed_nor_fully_defined(self):
        from solidworks_mcp.automation import assembly_reading as reading
        from solidworks_mcp.shape_responses import compact_assembly
        records = [{'name': 'block-1', 'fixed': True, 'constrained': 'fully_defined'},
                   {'name': 'lid-1', 'fixed': False, 'constrained': 'fully_defined'},
                   {'name': 'wheel-1', 'fixed': False, 'constrained': 'under_defined'}]
        self.assertEqual(mates.free_components(records), ['wheel-1'])
        state = {'configuration': 'Default', 'feature_count': 3, 'components': {}, 'mates': [],
                 'nested_components': 0, 'records': records}
        with patch.object(reading, 'assembly_state', return_value=state), \
                patch.object(reading, 'assembly_revision', return_value='r'):
            context = reading.assembly_context(None, None, full=True)
        self.assertEqual(context['free_components'], ['wheel-1'])
        self.assertEqual(compact_assembly(context)['free_components'], ['wheel-1'])


class NamespaceTests(unittest.TestCase):
    def test_the_helpers_are_in_the_namespace_and_the_reference(self):
        from solidworks_mcp import server
        from solidworks_mcp.automation.shape_service import API, cheatsheet
        names = server._namespace_names()
        for name in list(mates.HELPERS) + list(ports.HELPERS):
            self.assertIn(name, names)
            self.assertIn(name + '(', API['assembly'])
        self.assertIn('model.port', API['constructors'])
        self.assertEqual(cheatsheet()['constructors']['port'], 'name,origin,axis,x_axis=None')
        self.assertIn('asm.mate.coincident(', API['assembly'])


if __name__ == '__main__':
    unittest.main()
