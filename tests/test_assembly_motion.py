"""Without SolidWorks: discrete motion (turns and slides, the sweep and its
bisection), pattern, mirror, ports of an assembly and joints in assembly programs, the draft of a subassembly from
its record and of a motion on draft solids, the native sweep on fake body copies, nested components (the native
calls are the ones probed live on SW2026: probes p31, p32 in %TEMP%\\sw-mcp-asm\\probes)."""
import json
import math
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from solidworks_mcp.automation import assembly_motion as motion
from solidworks_mcp.automation import assembly_program as programs
from solidworks_mcp.automation import build_assembly as helpers
from solidworks_mcp.automation import motion_rules as rules
from solidworks_mcp.automation.assembly_transforms import apply, matrix16, placement
from solidworks_mcp.shape_program import ProgramError


def values(variant):
    return list(getattr(variant, 'value', variant))


class RuleTests(unittest.TestCase):
    def test_turns_and_slides(self):
        turned = rules.motion_array('turn', (0, 0, 0), (0, 1, 0), 90)
        self.assertLess(max(abs(a - b) for a, b in zip(turned, matrix16((0, 0, 0), ('y', 90)))), 1e-12)
        about = rules.motion_array('turn', (10, 0, 0), (0, 0, 2), 90)
        self.assertEqual([round(v, 9) for v in apply(about, (20, 0, 0))], [10., 10., 0.])
        slid = rules.motion_array('slide', (5, 5, 5), (0, 0, 3), 4)
        self.assertEqual([round(v, 9) for v in apply(slid, (1, 2, 3))], [1., 2., 7.])
        placed = rules.compose(about, matrix16((5, 0, 0)))
        self.assertEqual([round(v, 9) for v in apply(placed, (15, 0, 0))], [10., 10., 0.])
        self.assertEqual(rules.affine(matrix16((1, 2, 3)))[0], [1., 0., 0., 1.])
        with self.assertRaises(rules.MotionError):
            rules.motion_array('turn', (0, 0, 0), (0, 0, 0), 10)

    def test_positions(self):
        self.assertEqual(rules.positions_of(angles=range(0, 360, 90)), ('turn', [0., 90., 180., 270.]))
        self.assertEqual(rules.positions_of(travel=[0, 2.5]), ('slide', [0., 2.5]))
        for kwargs in ({}, {'angles': [0], 'travel': [0]}, {'angles': []}, {'angles': ['a']},
                       {'travel': list(range(800))}):
            with self.subTest(kwargs=kwargs), self.assertRaises(rules.MotionError):
                rules.positions_of(**kwargs)

    def test_contact(self):
        self.assertTrue(rules.contact({'overlap_mm3': 0.01}, 0.))
        self.assertTrue(rules.contact({'clearance_mm': 0.}, 0.))            # touching rubs
        self.assertFalse(rules.contact({'clearance_mm': 0.2}, 0.))
        self.assertTrue(rules.contact({'clearance_mm': 0.2}, 0.3))
        self.assertFalse(rules.contact({'clearance_mm': 0.2995}, 0.3))      # within the slack
        self.assertFalse(rules.contact({'clearance_mm': None}, 0.))

    def test_the_sweep_narrows_the_first_contact(self):
        # A ball of 1 mm at 10 mm from a Z axis, turned toward a ball of 1 mm on the Y axis: they touch where
        # 10 sqrt(2 - 2 sin a) = 2, a = 78.52 degrees.
        def measure(angle):
            a = math.radians(angle)
            gap = 10 * math.sqrt(max(0., 2 - 2 * math.sin(a))) - 2
            return {'overlap_mm3': max(0., -gap), 'clearance_mm': max(gap, 0.), 'pairs': [] if gap > 0 else
                    [{'a': 'm', 'b': 's'}]}
        found = rules.sweep(range(0, 360, 15), measure)
        self.assertFalse(found['passed'])
        self.assertAlmostEqual(found['first_contact']['position'], 78.52, delta=0.15)
        self.assertEqual(found['first_contact']['between'][0] < found['first_contact']['position'], True)
        self.assertAlmostEqual(found['margin_mm'], 10 * math.sqrt(2 - 2 * math.sin(math.radians(75))) - 2, places=6)
        self.assertEqual(len(found['positions']), 24)
        self.assertEqual(found['closest']['position'], 75.)
        self.assertEqual(found['contacts'], {'count': 1, 'runs': [[90., 90.]], 'pairs': [{'a': 'm', 'b': 's'}]})
        self.assertEqual(found['positions'][6]['clearance_mm'], 0.)
        free = rules.sweep([0, 30], lambda angle: {'clearance_mm': 3., 'overlap_mm3': 0.})
        self.assertEqual((free['passed'], free['first_contact'], free['margin_mm'], free['contacts']),
                         (True, None, 3., None))
        self.assertEqual(free['closest'], {'position': 0., 'clearance_mm': 3.})

    def test_an_overlap_has_no_clearance(self):
        # One body of the moving part overlaps while another stays 3 mm away: the position has no clearance (6.46.0rc8
        # answered the 3 mm of the other body there).
        overlaps = {90: 1., 135: 2., 180: 1.5}

        def measure(angle):
            if angle in overlaps:
                return {'overlap_mm3': overlaps[angle], 'clearance_mm': 3., 'nearest': {'a': 'm', 'b': 'n'},
                        'pairs': [{'a': 'm', 'b': 's', 'overlap_mm3': overlaps[angle]}]}
            return {'overlap_mm3': 0., 'clearance_mm': 1.5 if angle == 45 else 2., 'nearest': {'a': 'm', 'b': 's'}}
        found = rules.sweep(range(0, 360, 45), measure)
        rows = {row['position']: row for row in found['positions']}
        self.assertEqual([rows[p]['clearance_mm'] for p in (90., 135., 180.)], [0., 0., 0.])
        self.assertEqual(found['contacts'], {'count': 3, 'runs': [[90., 180.]],
                                             'pairs': [{'a': 'm', 'b': 's', 'overlap_mm3': 2.}]})
        self.assertEqual(found['closest'], {'position': 45., 'clearance_mm': 1.5, 'a': 'm', 'b': 's'})
        self.assertEqual((found['margin_mm'], found['first_contact']['position']), (1.5, 90.))
        # Too close under a minimum clearance: runs apart, the pair with its least clearance.
        close = rules.sweep([0, 10, 20, 30], lambda p: {'overlap_mm3': 0., 'clearance_mm': 0.2 if p in (10, 30) else 1.,
                                                         'pairs': [{'a': 'm', 'b': 's', 'clearance_mm': 0.2}]
                                                         if p in (10, 30) else []}, 0.3)
        self.assertEqual(close['contacts'], {'count': 2, 'runs': [[10., 10.], [30., 30.]],
                                             'pairs': [{'a': 'm', 'b': 's', 'clearance_mm': 0.2}]})
        self.assertEqual(close['closest'], {'position': 0., 'clearance_mm': 1.})

    def test_the_span_and_the_check_answer(self):
        self.assertEqual(rules.span(range(0, 360, 15)), {'count': 24, 'from': 0., 'to': 345., 'step': 15.})
        self.assertEqual(rules.span([0, 10, 25]), {'count': 3, 'from': 0., 'to': 25.})
        self.assertEqual(rules.span([5]), {'count': 1, 'from': 5., 'to': 5.})
        check = {'kind': 'motion', 'joint': 'j', 'motion': 'turn', 'positions': [0., 90.], 'min_clearance_mm': 0.,
                 'ignore': []}
        answer = rules.check_answer(check, {'passed': True, 'margin_mm': 2., 'positions': [{'position': 0.}]})
        self.assertEqual(answer['positions'], {'count': 2, 'from': 0., 'to': 90., 'step': 90.})
        self.assertEqual((list(answer)[:4], answer['passed']), (['kind', 'joint', 'motion', 'positions'], True))
        self.assertEqual(check['positions'], [0., 90.])


CAR = """asm = assembly('Car')
body = asm.part('body', 'parts/body12.SLDPRT')
wheel = asm.define('wheel', 'wheel/wheel.SLDASM')
fl = asm.place(wheel, 'wheel_FL', at=(25, 10, 40), rotate=('y', 90))
fr = asm.mirror([fl], plane='Right', part_plane='Right', name='wheel_FR')
rear = asm.pattern([fl] + fr, count=2, step=(0, 0, -80), name='{seed}_rear')
for w in [fl] + fr + rear:
    asm.check.motion(asm.joint(w.name + '_spin', w, axis=w.port('hub')), angles=range(0, 360, 15))
asm.check.no_interference()
"""


class ProgramTests(unittest.TestCase):
    def test_mirror_and_pattern_place_instances(self):
        program = programs.run_assembly_program(CAR)
        found = {item['name']: item for item in program['components']}
        self.assertEqual(list(found), ['body', 'wheel_FL', 'wheel_FR', 'wheel_FL_rear', 'wheel_FR_rear'])
        self.assertEqual((found['wheel_FR']['at'], found['wheel_FR']['rotate']), ([-25., 10., 40.], [['y', -90.]]))
        self.assertEqual((found['wheel_FR_rear']['at'], found['wheel_FR_rear']['rotate']),
                         ([-25., 10., -40.], [['y', -90.]]))
        self.assertEqual(found['wheel_FL_rear']['file'], 'wheel/wheel.SLDASM')
        self.assertEqual(len(program['joints']), 4)
        self.assertEqual(program['joints'][1], {'name': 'wheel_FR_spin', 'moving': ['wheel_FR'], 'kind': 'turn',
                                                'entity': {'component': 'wheel_FR', 'entity': 'port',
                                                           'name': 'hub'}})
        motions = [check for check in program['checks'] if check['kind'] == 'motion']
        self.assertEqual((len(motions), motions[0]['positions'][:2], motions[0]['motion']), (4, [0., 15.], 'turn'))

    def test_a_mirror_image_is_the_reflection_of_a_symmetric_part(self):
        seed = matrix16((5, 2, 1), [('x', 30), ('z', 50)])
        # A point of the part and its mirror image through the part's Right plane land mirrored in the assembly.
        image = programs.mirrored(seed, ([0., 0., 0.], [1., 0., 0.]), ([0., 0., 0.], [1., 0., 0.]))
        for point in ((1, 2, 3), (-4, 0.5, 2)):
            original = apply(seed, point)
            mirrored_point = apply(image, (-point[0], point[1], point[2]))
            self.assertEqual([round(v, 9) for v in mirrored_point], [round(-original[0], 9), round(original[1], 9),
                                                                     round(original[2], 9)])
        rows = [image[0:3], image[3:6], image[6:9]]
        determinant = (rows[0][0] * (rows[1][1] * rows[2][2] - rows[1][2] * rows[2][1]) -
                       rows[0][1] * (rows[1][0] * rows[2][2] - rows[1][2] * rows[2][0]) +
                       rows[0][2] * (rows[1][0] * rows[2][1] - rows[1][1] * rows[2][0]))
        self.assertAlmostEqual(determinant, 1.)

    def test_a_circular_pattern(self):
        program = programs.run_assembly_program(
            "asm = assembly('a')\nb = asm.part('bolt', 'b.SLDPRT', at=(10, 0, 0))\n"
            "asm.pattern(b, 4, axis=((0, 0, 0), (0, 1, 0)), angle=90)\n")
        self.assertEqual([[round(v, 6) for v in item['at']] for item in program['components']],
                         [[10., 0., 0.], [0., 0., -10.], [-10., 0., 0.], [0., 0., 10.]])
        self.assertEqual([item['name'] for item in program['components']], ['bolt', 'bolt_2', 'bolt_3', 'bolt_4'])

    def test_ports_and_joints_of_an_assembly(self):
        program = programs.run_assembly_program(
            "asm = assembly('w')\nasm.part('tire', 't.SLDPRT')\nasm.port('hub', (0, 0, 0), (0, 0, 2))\n"
            "asm.joint('spin', asm.part('disc', 'd.SLDPRT'), axis=((0, 0, 0), (0, 0, 1)), kind='slide')\n")
        self.assertEqual(program['ports'][0]['frame']['z_axis'], [0., 0., 1.])
        self.assertEqual(program['joints'][0], {'name': 'spin', 'moving': ['disc'], 'kind': 'slide',
                                                'point': [0., 0., 0.], 'direction': [0., 0., 1.]})

    def test_refusals(self):
        head = "asm = assembly('a')\nb = asm.part('b', 'b.SLDPRT')\nd = asm.define('d', 'd.SLDPRT')\n"
        for line, code in (("asm.pattern(b, 1, step=(1, 0, 0))", 'INVALID_PATTERN'),
                           ("asm.pattern(b, 3)", 'INVALID_PATTERN'),
                           ("asm.pattern(b, 3, step=(1, 0, 0), axis=((0, 0, 0), (0, 1, 0)))", 'INVALID_PATTERN'),
                           ("asm.pattern(b, 3, axis=((0, 0, 0), (0, 1, 0)), angle=0)", 'INVALID_PATTERN'),
                           ("asm.pattern(b, 3, step=(1, 0, 0), name='{x}')", 'INVALID_PATTERN'),
                           ("asm.pattern(d, 3, step=(1, 0, 0))", 'INVALID_COMPONENT'),
                           ("asm.pattern(b, 2, step=(1, 0, 0), name='b')", 'DUPLICATE_COMPONENT'),
                           ("asm.mirror(b)", 'INVALID_MIRROR'),
                           ("asm.mirror(b, plane='Side', part_plane='Right')", 'INVALID_MIRROR'),
                           ("asm.port('p', (0, 0, 0), (0, 0, 0))", 'INVALID_PORT'),
                           ("asm.port('b', (0, 0, 0), (0, 0, 1))", 'DUPLICATE_PORT'),
                           ("asm.joint('j', b, axis=b.plane('Top'))", 'INVALID_JOINT'),
                           ("asm.joint('j', b, axis=((0, 0, 0), (0, 0, 1)), kind='spin')", 'INVALID_JOINT'),
                           ("asm.check.motion('nope', angles=[0])", 'UNKNOWN_JOINT'),
                           ("asm.check.motion(asm.joint('j', b, axis=((0, 0, 0), (0, 0, 1))), travel=[1])",
                            'INVALID_CHECK'),
                           ("asm.check.motion(asm.joint('j', b, axis=((0, 0, 0), (0, 0, 1))))", 'INVALID_CHECK')):
            with self.subTest(line=line), self.assertRaises(ProgramError) as caught:
                programs.run_assembly_program(head + line)
            self.assertEqual(caught.exception.code, code)

    def test_the_edit_plan_and_the_hash_follow_ports_and_joints(self):
        old = EditPaths.paths(programs.run_assembly_program(
            "asm = assembly('w')\nasm.part('t', 't.SLDPRT')\nasm.port('hub', (0, 0, 0), (0, 0, 1))\n"))
        new = EditPaths.paths(programs.run_assembly_program(
            "asm = assembly('w')\nasm.part('t', 't.SLDPRT')\nasm.port('hub', (0, 0, 1), (0, 0, 1))\n"
            "asm.port('rim', (0, 9, 0), (0, 1, 0))\n"))
        plan = programs.plan_edit(old, new)
        self.assertEqual((plan['ports_remove'], plan['ports_add']), (['hub'], ['hub', 'rim']))
        self.assertNotEqual(programs.program_hash(old), programs.program_hash(new))
        plain = EditPaths.paths(programs.run_assembly_program("asm = assembly('w')\nasm.part('t', 't.SLDPRT')\n"))
        self.assertNotIn('ports_remove', programs.plan_edit(plain, plain))


class EditPaths:
    @staticmethod
    def paths(program, folder='C:/work'):
        for item in program['components']:
            item['path'] = folder + '/' + item['file']
        return program


TIRE = """model.revolve('Ring', [(-3, 7), (-3, 10), (3, 10), (3, 7)], axis='Z', origin=(0, 0, 0), closed=True)
model.prism('Valve', [(-0.75, -0.75), (0.75, -0.75), (0.75, 0.75), (-0.75, 0.75)], 2, center=(0, -10.5, 0), axis='Y')
model.combine('Tire', ['Ring', 'Valve'])
"""
DISC = "model.revolve('Disc', [(-2, 7), (2, 7)], axis='Z', origin=(0, 0, 0))\n"


def body(radius):
    lines = ["model.prism('Box', [(-30, -60), (30, -60), (30, 60), (-30, 60)], 30, center=(0, 25, 0), axis='Y')"]
    for index, (x0, x1, z) in enumerate(((20, 31, 40), (20, 31, -40), (-31, -20, 40), (-31, -20, -40))):
        lines.append(f"model.revolve('Arch{index}', [({x0}, {radius}), ({x1}, {radius})], axis='X', "
                     f"origin=(0, 10, {z}))")
    lines.append("model.combine('Body', ['Box', 'Arch0', 'Arch1', 'Arch2', 'Arch3'], operation='difference')")
    return '\n'.join(lines) + '\n'


class DraftTests(unittest.TestCase):
    """The acceptance geometry of AS5 drafted: a wheel subassembly from its record, a car of four wheels."""

    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.TemporaryDirectory()
        base = Path(cls.folder.name)
        for folder, name, source in (('wheel', 'tire', TIRE), ('wheel', 'disc', DISC), ('parts', 'body12', body(12)),
                                     ('parts', 'body11', body(11))):
            (base / folder).mkdir(exist_ok=True)
            (base / folder / f'{name}.SLDPRT').write_bytes(b'fixture')
            (base / folder / f'{name}.shape.json').write_text(json.dumps({'source': source, 'program': {}}),
                                                              encoding='utf-8')
        wheel = programs.resolve(programs.run_assembly_program(
            "asm = assembly('Wheel')\nasm.part('tire', 'tire.SLDPRT')\nasm.part('disc', 'disc.SLDPRT')\n"
            "asm.port('hub', (0, 0, 0), (0, 0, 1))\n"), str(base / 'wheel'))
        (base / 'wheel' / 'wheel.SLDASM').write_bytes(b'fixture')
        programs.write_assembly_record(base / 'wheel' / 'wheel.SLDASM', {'schema': programs.SCHEMA, 'program': wheel})
        cls.base = base

    @classmethod
    def tearDownClass(cls):
        cls.folder.cleanup()

    def test_a_subassembly_from_its_record(self):
        found = programs.component_draft(str(self.base / 'wheel' / 'wheel.SLDASM'))
        self.assertEqual([round(v, 3) for v in found['box']], [-10., -11.5, -3., 10., 10., 3.])
        self.assertIn(('port', 'hub'), found['entities'])
        self.assertEqual(found['entities'][('axis', 'hub_Axis')]['direction'], [0., 0., 1.])
        self.assertIsNotNone(found['solid'])
        self.assertFalse(found['partial'])

    def test_the_motion_on_draft_solids(self):
        free = programs.draft(programs.resolve(programs.run_assembly_program(CAR), str(self.base)))
        checks = [check for check in free['checks'] if check['kind'] == 'motion']
        self.assertEqual(len(checks), 4)
        self.assertTrue(all(check['passed'] for check in checks))
        self.assertAlmostEqual(checks[0]['margin_mm'], 0.4756, delta=0.02)
        self.assertEqual(free['components'][1]['box_mm'], [22., -1.5, 30., 28., 20., 50.])
        # A summary: the span of the positions, the closest one (the valve under the arch) and its pair.
        self.assertEqual(checks[0]['positions'], {'count': 24, 'from': 0., 'to': 345., 'step': 15.})
        closest = checks[0]['closest']
        self.assertEqual((closest['a'], closest['b'], 90 <= closest['position'] <= 270), ('wheel_FL', 'body', True))
        self.assertIsNone(checks[0]['contacts'])
        tight = programs.draft(programs.resolve(programs.run_assembly_program(CAR.replace('body12', 'body11')),
                                                str(self.base)))
        motion11 = [check for check in tight['checks'] if check['kind'] == 'motion'][0]
        first = motion11['first_contact']
        self.assertAlmostEqual(first['position'], 86.13, delta=1.)
        self.assertEqual((first['pairs'][0]['a'], first['pairs'][0]['b']), ('wheel_FL', 'body'))
        self.assertEqual((motion11['contacts']['count'], motion11['contacts']['runs']), (13, [[90., 270.]]))
        self.assertEqual([(pair['a'], pair['b']) for pair in motion11['contacts']['pairs']], [('wheel_FL', 'body')])
        self.assertLess(len(json.dumps(tight['checks'])), 4000)        # 6.46.0rc8: a row per position, ~15 KB


class Ball:
    """A body copy of a ball: its centre (mm) follows ApplyTransform, its box is in metres as GetBodyBox gives."""

    def __init__(self, center, radius=1.):
        self.center, self.radius = list(center), radius

    def ApplyTransform(self, transform):
        self.center = apply(transform.ArrayData, self.center)

    def GetBodyBox(self):
        return [(v - self.radius) / 1000. for v in self.center] + [(v + self.radius) / 1000. for v in self.center]


def ball_pair(doc, a, b, query=None):
    gap = math.dist(a.center, b.center) - a.radius - b.radius
    if gap < 0:
        return {'relation': 'OVERLAP', 'intersection_volume_mm3': -gap, 'clearance_mm': 0.}
    return {'relation': 'SEPARATED', 'intersection_volume_mm3': 0., 'clearance_mm': gap}


class NativeSweepTests(unittest.TestCase):
    def test_copies_turn_and_meet(self):
        moving_ball, static_ball = Ball((10, 0, 0)), Ball((0, 10, 0))
        items = {'arm-1': [('arm', moving_ball)], 'post-1': [('post', static_ball)]}
        utility = SimpleNamespace(CreateTransform=lambda array: SimpleNamespace(ArrayData=values(array)))
        automation = SimpleNamespace(app=SimpleNamespace(GetMathUtility=lambda: utility))
        arm, post = SimpleNamespace(Name2='arm-1'), SimpleNamespace(Name2='post-1')
        with patch.object(motion, '_placed_copies', side_effect=lambda item: items[item.Name2]), \
                patch.object(motion, 'measure_pair', side_effect=ball_pair), \
                patch.object(motion, 'unmeasured_components', return_value=[]), \
                patch.object(helpers, 'unmeasured_components', return_value=[]):
            found = motion.native_sweep(automation, None, [arm], (0, 0, 0), (0, 0, 1), 'turn', range(0, 360, 15),
                                        static=[post])
        self.assertFalse(found['passed'])
        self.assertAlmostEqual(found['first_contact']['position'], 78.52, delta=0.15)
        self.assertEqual(found['first_contact']['pairs'][0]['a'], 'arm-1')
        self.assertEqual((found['moving'], found['static']), (['arm-1'], ['post-1']))
        # The copy is where the last measured position left it: the model itself was never moved.
        self.assertAlmostEqual(math.dist(moving_ball.center, (0, 0, 0)), 10., places=9)

    def test_a_slide_and_ignored_pairs(self):
        items = {'pin-1': [('pin', Ball((0, 0, 0)))], 'wall-1': [('wall', Ball((0, 0, 10)))]}
        utility = SimpleNamespace(CreateTransform=lambda array: SimpleNamespace(ArrayData=values(array)))
        automation = SimpleNamespace(app=SimpleNamespace(GetMathUtility=lambda: utility))
        pin, wall = SimpleNamespace(Name2='pin-1'), SimpleNamespace(Name2='wall-1')
        with patch.object(motion, '_placed_copies', side_effect=lambda item: items[item.Name2]), \
                patch.object(motion, 'measure_pair', side_effect=ball_pair), \
                patch.object(motion, 'unmeasured_components', return_value=[]), \
                patch.object(helpers, 'unmeasured_components', return_value=[]):
            found = motion.native_sweep(automation, None, [pin], (0, 0, 0), (0, 0, 1), 'slide', [0, 4, 8, 12],
                                        static=[wall])
            self.assertAlmostEqual(found['first_contact']['position'], 8., delta=0.05)
            free = motion.native_sweep(automation, None, [pin], (0, 0, 0), (0, 0, 1), 'slide', [0, 4],
                                       ignore=[('pin-1', 'wall-1')], static=[wall])
        self.assertTrue(free['passed'])

    @staticmethod
    def _arm():
        # An arm of two balls (10 and 5 mm from the Z axis) turned toward a post ball on the Y axis: at 90 degrees
        # the outer ball overlaps the post while the inner one stays 3 mm away.
        items = {'arm-1': [('outer', Ball((10, 0, 0))), ('inner', Ball((5, 0, 0)))],
                 'post-1': [('post', Ball((0, 10, 0)))]}
        utility = SimpleNamespace(CreateTransform=lambda array: SimpleNamespace(ArrayData=values(array)))
        automation = SimpleNamespace(app=SimpleNamespace(GetMathUtility=lambda: utility))
        return items, automation, SimpleNamespace(Name2='arm-1'), SimpleNamespace(Name2='post-1')

    def test_a_body_in_contact_leaves_no_clearance(self):
        items, automation, arm, post = self._arm()
        with patch.object(motion, '_placed_copies', side_effect=lambda item: items[item.Name2]), \
                patch.object(motion, 'measure_pair', side_effect=ball_pair), \
                patch.object(motion, 'unmeasured_components', return_value=[]), \
                patch.object(helpers, 'unmeasured_components', return_value=[]):
            found = motion.native_sweep(automation, None, [arm], (0, 0, 0), (0, 0, 1), 'turn', range(0, 360, 15),
                                        static=[post])
        at90 = found['positions'][6]
        self.assertEqual((at90['position'], at90['clearance_mm'], at90['overlap_mm3'] > 0), (90., 0., True))
        self.assertEqual(found['contacts']['runs'], [[90., 90.]])
        self.assertEqual((found['closest']['position'], found['closest']['a'], found['closest']['b']),
                         (75., 'arm-1', 'post-1'))
        self.assertAlmostEqual(found['closest']['clearance_mm'], 10 * math.sqrt(2 - 2 * math.sin(math.radians(75))) - 2,
                               places=5)
        self.assertEqual(list(found)[-1], 'positions')

    def test_the_program_answers_the_summary_in_its_own_names(self):
        items, automation, arm, post = self._arm()
        components = {'arm-1': arm, 'post-1': post}
        program = {'joints': [{'name': 'spin', 'moving': ['arm'], 'kind': 'turn', 'point': [0., 0., 0.],
                               'direction': [0., 0., 1.]}],
                   'checks': [{'kind': 'motion', 'joint': 'spin', 'motion': 'turn',
                               'positions': [float(v) for v in range(0, 360, 15)], 'min_clearance_mm': 0.,
                               'ignore': []}]}
        with patch.object(motion, '_placed_copies', side_effect=lambda item: items[item.Name2]), \
                patch.object(motion, 'measure_pair', side_effect=ball_pair), \
                patch.object(motion, 'unmeasured_components', return_value=[]), \
                patch.object(helpers, 'unmeasured_components', return_value=[]), \
                patch.object(motion, '_tree_components', return_value=[arm, post]), \
                patch.object(helpers, 'find_component', side_effect=lambda doc, name: components.get(name)):
            answer = programs.native_checks(automation, None, program, {'arm': 'arm-1', 'post': 'post-1'})[0]
        self.assertEqual(answer['positions'], {'count': 24, 'from': 0., 'to': 345., 'step': 15.})
        self.assertEqual((answer['passed'], answer['moving'], answer['static']), (False, ['arm'], ['post']))
        self.assertEqual((answer['closest']['a'], answer['closest']['b']), ('arm', 'post'))
        self.assertEqual(answer['first_contact']['pairs'][0]['a'], 'arm')
        self.assertEqual(answer['contacts'], {'count': 1, 'runs': [[90., 90.]],
                                              'pairs': [{'a': 'arm', 'b': 'post', 'overlap_mm3': 2.}]})
        self.assertEqual(program['checks'][0]['positions'][:2], [0., 15.])


class NestedTests(unittest.TestCase):
    def test_nested_components_through_their_parents(self):
        part = SimpleNamespace(Name2='sub-1/part-1', GetChildren=lambda: [])
        inner = SimpleNamespace(Name2='sub-1/inner-1/bolt-1', GetChildren=lambda: [])
        middle = SimpleNamespace(Name2='sub-1/inner-1', GetChildren=lambda: [inner])
        sub = SimpleNamespace(Name2='sub-1', GetChildren=lambda: [part, middle])
        doc = SimpleNamespace(GetComponentByName=lambda name: sub if name == 'sub-1' else None)
        self.assertIs(helpers.find_component(doc, 'sub-1/part-1'), part)
        self.assertIs(helpers.find_component(doc, 'sub-1/inner-1/bolt-1'), inner)
        self.assertIsNone(helpers.find_component(doc, 'sub-1/nope-1'))
        self.assertIsNone(helpers.find_component(doc, 'other-1/part-1'))
        from solidworks_mcp.automation.assembly_reading import descendants
        self.assertEqual([item.Name2 for item in descendants(sub)], ['sub-1/part-1', 'sub-1/inner-1',
                                                                     'sub-1/inner-1/bolt-1'])

    def test_a_subassembly_gives_the_bodies_of_its_parts(self):
        class Body:
            def __init__(self, name):
                self.Name, self.moved = name, []

            def Copy2(self, keep):
                copy = Body(self.Name)
                return copy

            def ApplyTransform(self, transform):
                self.moved.append(transform)

        def part(name, body, transform):
            return SimpleNamespace(Name2=name, GetChildren=lambda: [], Transform2=transform,
                                   GetBodies3=lambda kind, info: ([body], None))
        sub = SimpleNamespace(Name2='sub-1', GetChildren=lambda: [part('sub-1/a-1', Body('A'), 'ta'),
                                                                   part('sub-1/b-1', Body('B'), 'tb')],
                              GetBodies3=lambda kind, info: ([], None))
        copies = helpers._placed_copies(sub)
        self.assertEqual([(name, copy.moved) for name, copy in copies], [('A', ['ta']), ('B', ['tb'])])


class PlacedTests(unittest.TestCase):
    def test_the_record_keeps_where_components_stand(self):
        from solidworks_mcp.automation import assembly_build as build
        component = SimpleNamespace(Transform2=SimpleNamespace(ArrayData=matrix16((1, 2, 3))))
        doc = SimpleNamespace(GetComponentByName=lambda name: component if name == 'lid-1' else None)
        program = {'components': [{'name': 'lid'}, {'name': 'gone'}]}
        found = build._placed(doc, program, {'lid': 'lid-1', 'gone': 'gone-1'})
        self.assertEqual(list(found), ['lid'])
        self.assertEqual(placement(found['lid'])['at'], [1., 2., 3.])

    def test_a_failing_port_names_itself(self):
        from solidworks_mcp.automation import assembly_build as build
        program = {'ports': [{'name': 'hub', 'frame': {}}]}
        with patch('solidworks_mcp.automation.ports.make_port', return_value={'ok': False,
                                                                              'reason': 'PORT_FRAME_MISMATCH',
                                                                              'message': 'off'}), \
                self.assertRaises(ProgramError) as caught:
            build._make_ports(None, None, program, {'hub'}, history='h')
        self.assertEqual((caught.exception.code, caught.exception.details['port'],
                          caught.exception.details['history']), ('PORT_FRAME_MISMATCH', 'hub', 'h'))


class NamespaceTests(unittest.TestCase):
    def test_the_helpers_are_in_the_namespace_and_the_reference(self):
        from solidworks_mcp import server
        from solidworks_mcp.automation.shape_service import API
        names = server._namespace_names()
        for name in motion.HELPERS:
            self.assertIn(name, names)
            self.assertIn(name + '(', API['assembly'])
        for text in ('asm.pattern(', 'asm.mirror(', 'asm.joint(', 'asm.check.motion(', 'asm.port('):
            self.assertIn(text, API['assembly'])


if __name__ == '__main__':
    unittest.main()
