"""The checks of assemblies, without SolidWorks: which pairs of bodies are measured and in which order, the true least
clearance of a motion, of meshes and of drafts, pairs that cannot be measured, budgets, cancel_operation, results kept
between runs."""
import asyncio
import math
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from solidworks_mcp.automation import assembly_inspection
from solidworks_mcp.automation import assembly_motion as motion
from solidworks_mcp.automation import assembly_program as programs
from solidworks_mcp.automation import body_relations as relations
from solidworks_mcp.automation import build_assembly as helpers
from solidworks_mcp.automation import cancellation, check_reuse, mesh_pairs, pair_order
from solidworks_mcp.automation.motion_rules import check_answer, sweep
from solidworks_mcp.shape_program import ProgramError

os.environ['SOLIDWORKS_MCP_AUTO_RESTART_ABOVE_GB'] = 'off'


def size(box):
    return [max(0., box[i + 3] - box[i]) for i in range(3)]


class Block:
    """A body made of boxes [x0, y0, z0, x1, y1, z1] mm (by default its own box; an L-shaped frame has two); the calls
    made on it are counted."""

    def __init__(self, box, name='block', parts=None):
        self.box, self.name = [float(v) for v in box], name
        self.parts = parts
        self.checks = self.volumes = self.boxes = 0

    def pieces(self):
        return self.parts or [self.box]

    def GetBodyBox(self):
        self.boxes += 1
        return [v / 1000. for v in self.box]

    def Check3(self):
        self.checks += 1
        return SimpleNamespace(Count=0)

    def GetMassProperties(self, density):
        self.volumes += 1
        sides = [size(piece) for piece in self.pieces()]
        return [0, 0, 0, sum(x * y * z for x, y, z in sides) / 1e9,
                sum(2. * (x * y + y * z + x * z) for x, y, z in sides) / 1e6]

    def Copy2(self, *args):
        return Block(self.box, self.name, self.parts)

    def Operations2(self, operation, other, error):
        if operation == 'SWBODYCUT':
            return [Block(self.box, self.name, self.parts)], 0
        common = []
        for a in self.pieces():
            for b in other.pieces():
                box = [max(a[i], b[i]) for i in range(3)] + [min(a[i + 3], b[i + 3]) for i in range(3)]
                if min(size(box)) > 0:
                    common.append(Block(box))
        return common or None, 0


class Document:
    """ClosestDistance of two blocks, or the distances given by name."""

    def __init__(self, distances=None):
        self.distances, self.calls = distances or {}, 0

    def ClosestDistance(self, a, b):
        self.calls += 1
        known = self.distances.get((a.name, b.name), self.distances.get((b.name, a.name)))
        distance = known if known is not None else relations.box_distance(a.box, b.box)
        return distance / 1000., (0., 0., 0.), (distance / 1000., 0., 0.)


def FRAME(name='frame'):
    """An L-shaped frame of 5 mm walls whose box covers the cube at (150..170, 150..170)."""
    return Block([0, 0, -10, 200, 200, 10], name, [[0, 0, -10, 200, 5, 10], [0, 0, -10, 5, 200, 10]])


class NativeFakes(unittest.TestCase):
    """body_relations on Block and Document in place of COM objects."""

    def setUp(self):
        self.enterContext(patch.object(relations, 'typed', side_effect=lambda obj, _: obj))
        self.enterContext(patch.object(relations, 'com_get', side_effect=lambda obj, name, *args: getattr(
            obj, name)(*args) if callable(getattr(obj, name)) else getattr(obj, name)))
        self.enterContext(patch.object(relations, 'resolve_solidworks_constant', side_effect=lambda name: name))
        self.enterContext(patch.object(helpers, 'com_get', side_effect=lambda obj, name, *args, **k: getattr(
            obj, name)(*args) if callable(getattr(obj, name, None)) else getattr(obj, name, k.get('default'))))


class PairOrderTests(unittest.TestCase):
    def test_the_search_stops_where_no_later_pair_can_be_nearer(self):
        real = {'far': 90., 'near': 4., 'middle': 30.}
        calls = []

        def measure(pair):
            calls.append(pair)
            return real[pair]
        found = pair_order.nearest_first([(80., 'far'), (3., 'near'), (20., 'middle')], measure)
        self.assertEqual((found[0], found[1], calls), (4., 'near', ['near']))

    def test_every_pair_within_the_limit_is_measured(self):
        calls = []
        pair_order.nearest_first([(0., 'a'), (.05, 'b'), (3., 'c')], lambda pair: calls.append(pair) or .01, keep=.1)
        self.assertEqual(calls, ['a', 'b'])

    def test_a_pair_that_cannot_be_measured_does_not_end_the_search(self):
        found = pair_order.nearest_first([(0., 'a'), (5., 'b')], lambda pair: None if pair == 'a' else 6.)
        self.assertEqual(found[:3], (6., 'b', 2))

    def test_a_stop_names_the_pairs_it_left(self):
        reasons = iter([None, 'BUDGET'])
        found = pair_order.nearest_first([(0., 'a'), (1., 'b'), (50., 'c')], lambda pair: 9.,
                                         stop=lambda: next(reasons))
        self.assertEqual((found[0], found[3], found[4]), (9., ['b'], 'BUDGET'))      # c cannot be nearer than 9

    def test_the_memory_reads_a_body_once_and_a_moved_box_again(self):
        reads = []
        body = SimpleNamespace(name='a')
        with pair_order.pair_memory() as memory:
            for _ in range(3):
                memory.once(body, 'volume', lambda b: reads.append('volume') or 5.)
                memory.once(body, 'box', lambda b: reads.append('box') or [0.] * 6)
            memory.moved(body)
            memory.once(body, 'volume', lambda b: reads.append('volume'))
            memory.once(body, 'box', lambda b: reads.append('box') or [1.] * 6)
            with pair_order.pair_memory() as inner:
                self.assertIs(inner, memory)
        self.assertEqual(reads, ['volume', 'box', 'box'])
        self.assertIsNone(pair_order.current_memory())


class MeasuredPairTests(NativeFakes):
    def test_bodies_apart_need_no_kernel_check(self):
        # Two L-shaped parts 0.3 mm apart whose boxes cross: the distance alone decides.
        a, b = Block([0, 0, 0, 100, 100, 10], 'a'), Block([50, 50, 0, 150, 150, 10], 'b')
        evidence = relations.measure_pair(Document({('a', 'b'): .3}), a, b, {'min_clearance_mm': .1})
        self.assertEqual((evidence['relation'], evidence['clearance_mm'], evidence['intersection_volume_mm3']),
                         ('SEPARATED', .3, 0.))
        self.assertTrue(evidence['clearance_check']['passed'])
        self.assertEqual((a.checks, b.checks, a.volumes), (0, 0, 0))

    def test_a_body_inside_a_hollow_one_takes_the_full_path(self):
        shell, ball = Block([-20, -20, -20, 20, 20, 20], 'shell'), Block([-5, -5, -5, 5, 5, 5], 'ball')
        evidence = relations.measure_pair(Document({('shell', 'ball'): 5.}), shell, ball)
        self.assertEqual(evidence['relation'], 'OVERLAP')       # the fake shell is solid: only the Boolean can tell
        self.assertAlmostEqual(evidence['intersection_volume_mm3'], 1000.)
        self.assertEqual((shell.checks, ball.checks), (1, 1))

    def test_a_failed_boolean_changes_nothing_where_the_distance_decides(self):
        a, b = Block([0, 0, 0, 10, 10, 10], 'a'), Block([20, 0, 0, 30, 10, 10], 'b')
        with patch.object(relations, 'native_intersection', side_effect=ProgramError('BODY_BOOLEAN_FAILED', 'x')):
            evidence = relations.measure_pair(Document(), a, b)
        self.assertEqual((evidence['relation'], evidence['errors']), ('SEPARATED', []))

    def test_a_run_checks_every_body_once(self):
        plate = Block([0, 0, 0, 100, 100, 10], 'plate')
        pins = [Block([10 * i + 1, 1, 5, 10 * i + 4, 4, 15], f'pin{i}') for i in range(5)]
        document = Document({('plate', f'pin{i}'): 0. for i in range(5)})
        with pair_order.pair_memory():
            for _ in range(2):
                for pin in pins:
                    self.assertEqual(relations.measure_pair(document, plate, pin)['relation'], 'OVERLAP')
        self.assertEqual((plate.checks, plate.volumes, document.calls), (1, 1, 5))


class InterferenceTests(NativeFakes):
    """28 screws and a frame of 20 bodies with three pairs near each other."""

    def setUp(self):
        super().setUp()
        self.screws = [(f'Screw{i}', Block([100 * i, 0, 0, 100 * i + 5, 5, 5], f'Screw{i}')) for i in range(28)]
        self.frame = [(f'Frame{i}', Block([100 * i, 50, 0, 100 * i + 5, 55, 5], f'Frame{i}')) for i in range(20)]
        for index in (3, 7, 11):
            self.frame[index][1].box = [100 * index, 5.05, 0, 100 * index + 5, 10, 5]
        self.document = Document()
        self.items = {'Hull': self.frame, 'Screws': self.screws}
        self.enterContext(patch.object(helpers, '_tree_components', side_effect=lambda automation, doc: list(self.items)))
        self.enterContext(patch.object(helpers, '_name', side_effect=lambda item: item))
        self.enterContext(patch.object(helpers, 'labelled_copies', side_effect=lambda item, *a, **k: self.items[item]))
        self.enterContext(patch.object(helpers, 'unmeasured_components', return_value=[]))
        self.enterContext(patch.object(helpers, 'read_scope'))

    def interference(self, **options):
        return helpers.component_interference(None, self.document, None, .1, **options)

    def test_only_the_bodies_near_each_other_are_measured(self):
        found = self.interference()
        self.assertEqual((self.document.calls, found['body_pairs_measured']), (3, 3))
        self.assertEqual(found['too_close'], [{'a': 'Hull', 'b': 'Screws', 'clearance_mm': .05,
                                               'points_mm': [[0., 0., 0.], [.05, 0., 0.]]}])
        self.assertEqual((found['passed'], found['narrowest'][0]['clearance_mm']), (False, .05))
        self.assertIn(found['narrowest'][0]['b_body'], ('Screw3', 'Screw7', 'Screw11'))

    def test_an_ignored_pair_is_not_measured(self):
        found = self.interference(ignore=[('Screws', 'Hull')])
        self.assertEqual((self.document.calls, found['passed'], found['ignored_pairs']), (0, True, 1))

    def test_an_overlap_too_small_to_round_is_still_an_overlap(self):
        self.frame[3][1].box = [304.966, 4.966, 4.966, 310, 10, 10]     # 0.034 mm into one corner: 0.00004 mm3
        found = self.interference()
        self.assertEqual((found['overlaps'][0]['volume_mm3'], found['passed']), (0., False))

    def test_the_budget_ends_the_check_between_two_pairs(self):
        self.items['Lid'] = [('Lid', Block([300, 0, 5.02, 305, 5, 10], 'Lid'))]
        clock = iter([0., 0., 0.] + [100.] * 20)
        with patch('solidworks_mcp.automation.cancellation.time.monotonic', side_effect=lambda: next(clock)):
            found = self.interference(deadline=50.)
        self.assertEqual((found['reason'], found['passed']), ('BUDGET', False))
        self.assertTrue(found['not_checked_pairs'])
        self.assertLess(self.document.calls, 4)

    def test_a_pair_that_cannot_be_measured_fails_the_check(self):
        closest = self.document.ClosestDistance

        def failing(a, b):
            if 'Screw7' in (a.name, b.name):
                raise RuntimeError('no solution')
            return closest(a, b)
        self.document.ClosestDistance = failing
        for index in (3, 7, 11):
            self.frame[index][1].box[1] = 5.1            # 0.1 mm: the pairs that are measured pass
        with patch.object(relations, 'native_intersection', side_effect=ProgramError('BODY_BOOLEAN_FAILED', 'x')):
            found = self.interference()
        self.assertEqual((found['passed'], found['reason'], found['too_close']), (False, 'UNMEASURED', []))
        self.assertEqual(found['unknown'][0]['bodies'][0]['a_body'], 'Frame7')

    def test_the_copies_of_a_run_are_made_once(self):
        placed = {}
        self.interference(placed=placed)
        helpers.labelled_copies.reset_mock()
        self.interference(placed=placed)
        self.assertEqual((sorted(placed), helpers.labelled_copies.call_count), (['Hull', 'Screws'], 0))


class NearestClearanceTests(NativeFakes):
    def test_a_clearance_is_the_least_one_of_all_bodies(self):
        # Boxes that cross stand 145 mm apart; the block whose box is 19 mm away is 20 mm away.
        first = [('cube', Block([150, 150, -10, 170, 170, 10], 'cube'))]
        second = [('frame', FRAME()), ('block', Block([189, 150, -10, 210, 170, 10], 'block'))]
        document = Document({('cube', 'frame'): 145., ('cube', 'block'): 20.})
        detail = {}
        volume, clearance, _, errors = helpers._pair_evidence(document, first, second, 0., detail=detail)
        self.assertEqual((volume, clearance, errors, detail['nearest']), (0., 20., [], ('cube', 'block')))

    def test_a_clearance_with_an_unmeasured_pair_is_incomplete(self):
        document = Document({('a', 'far'): 50.})
        original = document.ClosestDistance

        def failing(a, b):
            if 'odd' in (a.name, b.name):
                raise RuntimeError('no solution')
            return original(a, b)
        document.ClosestDistance = failing
        first = [('a', Block([0, 0, 0, 1, 1, 1], 'a'))]
        second = [('odd', Block([2, 0, 0, 3, 1, 1], 'odd')), ('far', Block([51, 0, 0, 52, 1, 1], 'far'))]
        detail = {}
        with patch.object(relations, 'native_intersection', side_effect=ProgramError('BODY_BOOLEAN_FAILED', 'x')):
            _, clearance, _, errors = helpers._pair_evidence(document, first, second, 0., detail=detail)
        self.assertEqual((clearance, errors[-1]), (50., 'BODY_BOOLEAN_FAILED'))
        self.assertEqual(detail['failed'][0]['b_body'], 'odd')
        check = assembly_inspection._clearance_check({'min_clearance_mm': 1.}, 0., clearance, bool(errors))
        self.assertEqual((check['passed'], check['reason']), (None, 'UNMEASURED'))
        self.assertFalse(assembly_inspection._clearance_check({'min_clearance_mm': 60.}, 0., 50., True)['passed'])


class MotionTests(NativeFakes):
    """The frame whose box covers the cube is 145 mm away, the block 20 mm."""

    CUBE = [150, 150, -10, 170, 170, 10]
    BLOCK = [190, 150, -10, 210, 170, 10]

    def measure(self, others, **distances):
        cube = Block(self.CUBE, 'cube')
        document = Document({('cube', name): value for name, value in distances.items()})
        pairs = {}
        answer = motion.measure_copies(document, [('cube', cube)], others, set(), 1., pairs)
        return answer, pairs, document

    def test_the_nearest_body_is_answered_however_far_away(self):
        frame = ('frame', [FRAME()], FRAME().box)
        block = ('block', [Block(self.BLOCK, 'block')], self.BLOCK)
        answer, pairs, _ = self.measure([frame, block], frame=145., block=20.)
        self.assertEqual((answer, pairs), ((0., 20., {'a': 'cube', 'b': 'block'}), {}))
        # Alone the block used to be answered null: its box lies past the minimum clearance plus 5 mm.
        self.assertEqual(self.measure([block], block=20.)[0], (0., 20., {'a': 'cube', 'b': 'block'}))

    def test_a_body_inside_another_is_found(self):
        shell = ('shell', [Block([100, 100, -60, 220, 220, 60], 'shell')], None)
        answer, pairs, _ = self.measure([shell], shell=50.)
        self.assertGreater(answer[0], 0.)
        self.assertEqual((answer[1], list(pairs.values())[0]['overlap_mm3']), (0., 8000.))

    def test_a_pair_that_cannot_be_measured_is_named(self):
        def broken(doc, a, b, query=None):
            return {'relation': 'UNKNOWN', 'clearance_mm': None, 'intersection_volume_mm3': None,
                    'errors': [{'phase': 'intersection', 'code': 'BODY_BOOLEAN_FAILED'}]}
        with patch.object(motion, 'measure_pair', broken):
            answer, pairs, _ = self.measure([('wall', [FRAME('wall')], None)])
        self.assertEqual(answer, (0., None, None))
        self.assertEqual(list(pairs.values()), [{'a': 'cube', 'b': 'wall', 'unknown': True,
                                                 'errors': ['BODY_BOOLEAN_FAILED']}])

    def test_an_unmeasured_position_fails_the_sweep(self):
        # 45 degrees is not measured, 0 and 90 stand 50 mm apart.
        def measure(position):
            if position == 45:
                return {'overlap_mm3': 0., 'clearance_mm': None, 'nearest': None,
                        'pairs': [{'a': 'mover', 'b': 'wall', 'unknown': True, 'errors': ['BODY_BOOLEAN_FAILED']}]}
            return {'overlap_mm3': 0., 'clearance_mm': 50., 'nearest': {'a': 'mover', 'b': 'wall'}, 'pairs': []}
        found = sweep([0, 45, 90], measure, 2.)
        self.assertEqual((found['passed'], found['reason'], found['margin_mm']), (False, 'UNMEASURED', 50.))
        self.assertEqual(found['unknown'], [{'position': 45., 'a': 'mover', 'b': 'wall',
                                             'errors': ['BODY_BOOLEAN_FAILED']}])
        answered = check_answer({'kind': 'motion', 'positions': [0., 45., 90.]}, found)
        self.assertEqual((answered['passed'], answered['unknown'][0]['position']), (False, 45.))

    def test_an_unmeasured_mesh_fails_the_sweep(self):
        found = sweep([0, 45], lambda p: {'overlap_mm3': 0., 'clearance_mm': None, 'nearest': None, 'pairs': [
            {'a': 'm', 'b': 'w', 'unknown': True, 'method': 'mesh'}]}, 2.)
        self.assertEqual((found['passed'], found['reason'], found['unknown_count']), (False, 'UNMEASURED', 2))
        self.assertNotIn('margin_reason', found)

    def test_a_pair_that_repeats_is_named_once(self):
        # A module rests on the open mesh of its holder at every angle, an arm meets it at two.
        def measure(position):
            pairs = [{'a': 'module', 'b': 'holder', 'unknown': True, 'method': 'mesh', 'errors': ['X']}]
            if position in (15, 30, 60):
                pairs.append({'a': 'arm', 'b': 'holder', 'unknown': True, 'method': 'mesh', 'errors': ['X']})
            return {'overlap_mm3': 0., 'clearance_mm': 4., 'nearest': None, 'pairs': pairs}
        found = sweep([0, 15, 30, 45, 60], measure)
        self.assertEqual(found['unknown'], [
            {'position': 0., 'a': 'module', 'b': 'holder', 'errors': ['X'], 'method': 'mesh', 'positions': 5,
             'runs': [[0., 60.]]},
            {'position': 15., 'a': 'arm', 'b': 'holder', 'errors': ['X'], 'method': 'mesh', 'positions': 3,
             'runs': [[15., 30.], [60., 60.]]}])
        self.assertEqual(found['unknown_count'], 8)
        self.assertIn('ignore', found['unknown_note'])
        self.assertNotIn('unknown_note', sweep([15, 45, 60], lambda p: {**measure(p), 'pairs': measure(p)['pairs'][1:]}))

    def test_nothing_to_measure_says_so(self):
        found = sweep([0, 45], lambda p: {'overlap_mm3': 0., 'clearance_mm': None, 'nearest': None, 'pairs': []})
        self.assertEqual((found['passed'], found['margin_mm'], found['margin_reason']),
                         (True, None, 'NOTHING_TO_MEASURE'))

    def test_a_cancelled_sweep_is_partial(self):
        reasons = iter([None, 'CANCELLED'])
        found = sweep([0, 10, 20], lambda p: {'overlap_mm3': 0., 'clearance_mm': 3., 'pairs': []},
                      stop=lambda: next(reasons))
        self.assertEqual((found['passed'], found['reason'], found['not_measured']['count']), (False, 'CANCELLED', 2))


def cuboid(low, high):
    import trimesh
    return trimesh.creation.box(bounds=[low, high])


class MeshGapTests(unittest.TestCase):
    """A frame 145 mm from a cube answered 12, 20 or 145 mm by the minimum clearance asked."""

    @classmethod
    def setUpClass(cls):
        import trimesh
        cls.frame = trimesh.boolean.union([cuboid([0, 0, 0], [200, 5, 20]), cuboid([0, 0, 0], [5, 200, 20])],
                                          engine='manifold')
        cls.cube = cuboid([150, 150, 0], [170, 170, 20])

    def test_the_gap_does_not_depend_on_the_clearance_asked(self):
        a, b = mesh_pairs.MeshItem('frame', self.frame.triangles), mesh_pairs.MeshItem('cube', self.cube.triangles)
        for minimum in (0., 5., 100.):
            with self.subTest(minimum=minimum):
                evidence = mesh_pairs.pair_evidence(a, b, minimum)
                self.assertEqual(evidence['relation'], 'SEPARATED')
                self.assertAlmostEqual(evidence['clearance_mm'], 145., places=4)

    def test_a_moved_mesh_keeps_the_gap_right(self):
        from solidworks_mcp.automation.motion_rules import motion_array
        a, b = mesh_pairs.MeshItem('frame', self.frame.triangles), mesh_pairs.MeshItem('cube', self.cube.triangles)
        moved = b.moved(motion_array('slide', (0, 0, 0), (0, 0, 1), 60.))
        self.assertAlmostEqual(mesh_pairs.pair_evidence(moved, a, 0.)['clearance_mm'], math.hypot(145., 40.), places=4)

    def test_meshes_that_overlap_have_no_gap(self):
        a = mesh_pairs.MeshItem('a', cuboid([0, 0, 0], [10, 10, 10]).triangles)
        b = mesh_pairs.MeshItem('b', cuboid([9, 0, 0], [20, 10, 10]).triangles)
        evidence = mesh_pairs.pair_evidence(a, b, 0.)
        self.assertEqual(evidence['relation'], 'OVERLAP')
        self.assertAlmostEqual(evidence['intersection_volume_mm3'], 100., places=3)

    def test_the_motion_takes_the_nearest_mesh(self):
        frame = mesh_pairs.MeshItem('frame', self.frame.triangles)
        block = mesh_pairs.MeshItem('block', cuboid([190, 150, 0], [210, 170, 20]).triangles)
        cube = mesh_pairs.MeshItem('cube', self.cube.triangles)
        pairs = {}
        found = motion.measure_meshes([(cube, frame), (cube, block)], set(), 0., pairs, (0., 30., {'a': 'x', 'b': 'y'}))
        self.assertEqual((round(found[1], 4), found[2], pairs), (20., {'a': 'cube', 'b': 'block'}, {}))
        # A pair of bodies nearer than every mesh stands.
        found = motion.measure_meshes([(cube, frame)], set(), 0., {}, (0., 3., {'a': 'x', 'b': 'y'}))
        self.assertEqual(found[1:], (3., {'a': 'x', 'b': 'y'}))


class DraftGapTests(unittest.TestCase):
    """The clearance of a draft is exact without a search a metre wide."""

    def solid(self, low, high):
        import manifold3d
        size = [b - a for a, b in zip(low, high)]
        return programs.DraftSolid(manifold3d.Manifold.cube(size).translate(low))

    def test_solids_far_apart(self):
        a, b = self.solid([0, 0, 0], [10, 10, 10]), self.solid([310, 0, 0], [320, 10, 10])
        volume, gap = programs._solid_pair(a, b)
        self.assertEqual(volume, 0.)
        self.assertAlmostEqual(gap, 300., places=5)
        self.assertEqual(programs._solid_pair(a, b, gap=False), (0., None))

    def test_solids_that_overlap(self):
        volume, gap = programs._solid_pair(self.solid([0, 0, 0], [10, 10, 10]), self.solid([5, 0, 0], [15, 10, 10]))
        self.assertAlmostEqual(volume, 500., places=3)
        self.assertEqual(gap, 0.)

    def test_the_draft_reports_every_check(self):
        parts = {name: {'box': [0, 0, 0, 10, 10, 10], 'solid': self.solid([0, 0, 0], [10, 10, 10]).solid}
                 for name in ('a', 'b')}
        code = ("asm = assembly('Two')\na = asm.part('a', 'a.SLDPRT')\nb = asm.part('b', 'b.SLDPRT', at=(60, 0, 0))\n"
                "asm.check.clearance(a, b, min=1)\nasm.check.no_interference()\n")
        program = programs.run_assembly_program(code)
        for item in program['components']:
            item['path'] = item['file']
        seen = []
        with patch.object(programs, 'draft_of', side_effect=lambda program, component: parts[component['name']]):
            answer = programs.draft(program, lambda stage, done, total, **details: seen.append(
                (stage, done, total, details.get('check'))))
        self.assertEqual(seen, [('draft_checks', 0, 2, 'clearance a-b'), ('draft_checks', 1, 2, 'no_interference')])
        clearance = next(item for item in answer['checks'] if item['kind'] == 'clearance')
        self.assertAlmostEqual(clearance['draft_clearance_mm'], 50., places=3)


class NativeCheckTests(unittest.TestCase):
    """native_checks: the limits as the program sees them."""

    @staticmethod
    def program(checks):
        return {'components': [{'name': name} for name in ('A', 'B', 'C')], 'joints': [], 'checks': checks}

    NAMES = {'A': 'A-1', 'B': 'B-1', 'C': 'C-1'}

    def run_checks(self, checks, found=None, evidence=None, **options):
        document = SimpleNamespace(GetComponentByName=lambda name: name)
        patches = [patch('solidworks_mcp.automation.com_utils.typed', side_effect=lambda obj, name: obj),
                   patch.object(helpers, '_placed_copies', side_effect=lambda name: [(name, object())])]
        if found is not None:
            patches.append(patch.object(helpers, 'component_interference', side_effect=found))
        if evidence is not None:
            patches.append(patch.object(helpers, '_pair_evidence', side_effect=evidence))
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        return programs.native_checks(None, document, self.program(checks), self.NAMES, unmeasured=[], **options)

    def test_the_ignored_pairs_reach_the_measurement_under_native_names(self):
        seen = {}

        def found(automation, doc, names, minimum, limit, **options):
            seen.update(options)
            return {'overlaps': [{'a': 'B-1', 'b': 'C-1', 'volume_mm3': 2.}], 'too_close': [], 'unknown': [],
                    'narrowest': [{'a': 'A-1', 'b': 'C-1', 'clearance_mm': .2}], 'checked': 2, 'not_checked': 0}
        answer = self.run_checks([{'kind': 'no_interference', 'ignore': [['A', 'B']], 'min_clearance_mm': 0.}], found)[0]
        self.assertEqual(seen['ignore'], [('A-1', 'B-1')])
        self.assertIsNotNone(seen['deadline'])
        self.assertEqual((answer['overlaps'][0]['a'], answer['passed'], answer['narrowest'][0]['b']), ('B', False, 'C'))
        self.assertIn('elapsed_ms', answer)

    def test_the_budget_inside_a_check_is_named(self):
        answer = self.run_checks(
            [{'kind': 'no_interference', 'ignore': [], 'min_clearance_mm': 0.}],
            lambda *a, **k: {'overlaps': [], 'too_close': [], 'unknown': [], 'reason': 'BUDGET', 'checked': 3,
                             'not_checked': 2, 'not_checked_pairs': [['A-1', 'B-1'], ['B-1', 'C-1']]})[0]
        self.assertEqual((answer['passed'], answer['partial'], answer['reason'], answer['not_checked_pairs']),
                         (False, True, 'BUDGET', [['A', 'B'], ['B', 'C']]))

    def test_an_unknown_pair_of_bodies_fails_a_clearance(self):
        def evidence(doc, first, second, minimum, detail=None, stop=None):
            detail.update(nearest=('a', 'far'), failed=[{'a_body': 'a', 'b_body': 'odd', 'errors': ['X']}])
            return 0., 50., None, ['BODY_BOOLEAN_FAILED']
        answer = self.run_checks([{'kind': 'clearance', 'a': 'A', 'b': 'B', 'min_mm': 1.}], evidence=evidence)[0]
        self.assertEqual((answer['passed'], answer['reason'], answer['clearance_mm']), (False, 'UNMEASURED', 50.))
        self.assertEqual(answer['unknown'][0]['b_body'], 'odd')

    def test_a_cancel_skips_the_checks_after_it(self):
        def found(*args, **options):
            cancellation.request('op')
            self.assertEqual(cancellation.stopper()(), 'CANCELLED')
            return {'overlaps': [], 'too_close': [], 'unknown': [], 'reason': 'CANCELLED', 'not_checked': 1,
                    'not_checked_pairs': [['A-1', 'B-1']], 'checked': 0}
        cancellation.begin('op')
        try:
            answers = self.run_checks([{'kind': 'no_interference', 'ignore': [], 'min_clearance_mm': 0.},
                                       {'kind': 'clearance', 'a': 'A', 'b': 'B', 'min_mm': 1.}], found)
        finally:
            self.assertTrue(cancellation.end())
        self.assertEqual([item['reason'] for item in answers], ['CANCELLED', 'CANCELLED'])
        self.assertTrue(answers[1]['skipped'])
        self.assertFalse(cancellation.requested('op'))


class ReuseTests(unittest.TestCase):
    """What has not changed since the last run is not measured again."""

    def record(self, keys, pairs, checks=(), program=None):
        return {'names': {'A': 'A-1', 'B': 'B-1'}, 'check_state': check_reuse.state_of(keys, pairs),
                'checks': list(checks), 'program': program or {}}

    def test_pairs_of_unchanged_components(self):
        record = self.record({'A-1': 'k1', 'B-1': 'k2', 'C-1': 'k3'},
                             [{'a': 'A-1', 'b': 'B-1', 'clearance_mm': .3, 'limit_mm': .1},
                              {'a': 'B-1', 'b': 'C-1', 'clearance_mm': .4, 'limit_mm': .1}])
        kept = check_reuse.CheckReuse(record, {'A-1': 'k1', 'B-1': 'k2', 'C-1': 'other'})
        self.assertEqual(kept.pair('B-1', 'A-1', .1)['clearance_mm'], .3)
        self.assertIsNone(kept.pair('A-1', 'B-1', 5.))          # searched to 0.1 mm only
        self.assertIsNone(kept.pair('B-1', 'C-1', .1))          # C changed

    def test_another_method_or_an_unsaved_component_is_measured(self):
        record = self.record({'A-1': 'k1', 'B-1': None}, [{'a': 'A-1', 'b': 'B-1', 'clearance_mm': 1., 'limit_mm': 1.}])
        self.assertEqual(record['check_state']['pairs'], [])
        record = self.record({'A-1': 'k1', 'B-1': 'k2'}, [{'a': 'A-1', 'b': 'B-1', 'clearance_mm': 1., 'limit_mm': 1.}])
        self.assertIsNotNone(check_reuse.CheckReuse(record, {'A-1': 'k1', 'B-1': 'k2'}).pair('A-1', 'B-1', 1.))
        self.assertIsNone(check_reuse.CheckReuse(record, {'A-1': 'k1', 'B-1': None}).pair('A-1', 'B-1', 1.))
        record['check_state']['method'] = 0
        self.assertIsNone(check_reuse.CheckReuse(record, {'A-1': 'k1', 'B-1': 'k2'}).pair('A-1', 'B-1', 1.))
        self.assertIsNone(check_reuse.CheckReuse(None, {'A-1': 'k1', 'B-1': 'k2'}).pair('A-1', 'B-1', 1.))

    def test_a_clearance_is_judged_by_the_new_limits(self):
        checks = [{'kind': 'clearance', 'a': 'A', 'b': 'B', 'clearance_mm': 3., 'overlap_mm3': 0., 'min_mm': 1.,
                   'passed': True}]
        record = self.record({'A-1': 'k1', 'B-1': 'k2'}, [], checks)
        with patch.object(programs, '_check_reuse', return_value=check_reuse.CheckReuse(
                record, {'A-1': 'k1', 'B-1': 'k2'})), \
                patch('solidworks_mcp.automation.com_utils.typed', side_effect=lambda obj, name: obj):
            state = {}
            answer = programs.native_checks(None, None, {
                'components': [{'name': 'A'}, {'name': 'B'}], 'joints': [],
                'checks': [{'kind': 'clearance', 'a': 'B', 'b': 'A', 'min_mm': 5.}]}, record['names'],
                unmeasured=[], previous=record, state=state)[0]
        self.assertEqual((answer['reused'], answer['clearance_mm'], answer['passed']), (True, 3., False))
        self.assertEqual(state['keys'], {'A-1': 'k1', 'B-1': 'k2'})

    def test_a_motion_needs_every_component_unchanged(self):
        check = {'kind': 'motion', 'joint': 'j', 'motion': 'turn', 'positions': [0., 90.], 'min_clearance_mm': 0.,
                 'ignore': []}
        program = {'joints': [{'name': 'j', 'moving': ['A']}], 'checks': [check]}
        done = {'kind': 'motion', 'joint': 'j', 'passed': True, 'margin_mm': 2., 'min_clearance_mm': 0.,
                'positions': {'count': 2}}
        record = self.record({'A-1': 'k1', 'B-1': 'k2'}, [], [done], program)
        names = record['names']
        self.assertEqual(check_reuse.CheckReuse(record, {'A-1': 'k1', 'B-1': 'k2'}).motion(check, program, names), done)
        self.assertIsNone(check_reuse.CheckReuse(record, {'A-1': 'k1', 'B-1': 'x'}).motion(check, program, names))
        moved = {**program, 'joints': [{'name': 'j', 'moving': ['B']}]}
        self.assertIsNone(check_reuse.CheckReuse(record, {'A-1': 'k1', 'B-1': 'k2'}).motion(check, moved, names))
        more = {**names, 'C': 'C-1'}
        self.assertIsNone(check_reuse.CheckReuse(record, {'A-1': 'k1', 'B-1': 'k2', 'C-1': 'k3'}).motion(
            check, program, more))

    def test_the_key_follows_the_file_the_place_and_unsaved_changes(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / 'a.SLDPRT'
        path.write_bytes(b'one')
        model = SimpleNamespace(GetUpdateStamp=1, GetFeatureCount=2, GetSaveFlag=False)
        item = SimpleNamespace(Name2='a-1', GetPathName=str(path), ReferencedConfiguration='Default', GetSuppression2=3,
                               GetModelDoc2=model, GetChildren=None,
                               Transform2=SimpleNamespace(ArrayData=[1, 0, 0, 0, 1, 0, 0, 0, 1, .01, 0, 0, 1, 0, 0, 0]))
        first = check_reuse.geometry_key(item)
        self.assertIsNotNone(first)
        self.assertEqual(check_reuse.geometry_key(item), first)
        item.Transform2.ArrayData = [1, 0, 0, 0, 1, 0, 0, 0, 1, .02, 0, 0, 1, 0, 0, 0]
        self.assertNotEqual(check_reuse.geometry_key(item), first)
        item.Transform2.ArrayData = [1, 0, 0, 0, 1, 0, 0, 0, 1, .01, 0, 0, 1, 0, 0, 0]
        path.write_bytes(b'two!')
        self.assertNotEqual(check_reuse.geometry_key(item), first)
        model.GetSaveFlag = True
        self.assertIsNone(check_reuse.geometry_key(item))

    def test_changed_only_can_be_switched_off(self):
        code = "asm = assembly('T')\nasm.part('a', 'a.SLDPRT')\nasm.part('b', 'b.SLDPRT')\nasm.check.no_interference({})\n"
        check = programs.run_assembly_program(code.format('changed_only=False'))['checks'][0]
        self.assertIs(check['changed_only'], False)
        self.assertNotIn('changed_only', programs.run_assembly_program(code.format(''))['checks'][0])
        with self.assertRaises(ProgramError):
            programs.run_assembly_program(code.format('changed_only=1'))


class CancelTests(unittest.TestCase):
    """cancel_operation: between two native calls, never inside one."""

    def executor(self):
        from solidworks_mcp.automation.sta_executor import StaExecutor
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        executor = StaExecutor(Path(folder.name) / 'session-writer.lock', identity_provider=lambda: [],
                               initialize=lambda: None, finalize=lambda: None, pump=lambda: None)
        self.addCleanup(executor.close)
        return executor

    def test_a_running_operation_stops_at_its_next_question(self):
        executor = self.executor()
        started = threading.Event()

        def work():
            stop, done = cancellation.stopper(), 0
            started.set()
            while stop() is None:
                done += 1
                time.sleep(.005)
            return {'success': True, 'message': 'partial', 'data': {'stopped_after': done}}
        op = executor.submit('execute_model_code', {}, work)
        self.assertTrue(started.wait(5))
        answer = executor.cancel(op.id)
        self.assertEqual((answer['cancel_requested'], answer['status']), (True, 'RUNNING'))
        result = op.response.result(5)
        self.assertEqual((op.status, result['data']['executor']['status']), ('CANCELLED', 'CANCELLED'))
        self.assertTrue(executor.cancel(op.id)['finished'])
        # The next operation is not touched by the request of the one before it.
        after = executor.submit('execute_model_code', {}, lambda: {'success': True, 'data': {
            'asked': cancellation.cancelled()}})
        self.assertFalse(after.response.result(5)['data']['asked'])
        self.assertEqual(after.status, 'COMPLETED')

    def test_an_operation_that_never_asks_completes(self):
        executor = self.executor()
        hold = threading.Event()
        op = executor.submit('execute_python', {}, lambda: {'success': hold.wait(5), 'data': {}})
        while op.status == 'QUEUED':
            time.sleep(.005)
        executor.cancel()                       # no id: the operation that runs now
        hold.set()
        op.response.result(5)
        self.assertEqual((op.cancel_requested, op.status), (True, 'COMPLETED'))
        self.assertFalse(cancellation.requested(op.id))

    def test_a_queued_operation_is_withdrawn(self):
        executor = self.executor()
        hold, ran = threading.Event(), []
        first = executor.submit('a', {}, lambda: {'success': hold.wait(5), 'data': {}})
        second = executor.submit('b', {}, lambda: ran.append(1) or {'success': True, 'data': {}})
        answer = executor.cancel(second.id)
        hold.set()
        first.response.result(5)
        self.assertEqual((answer['status'], answer['request_executed']), ('NOT_EXECUTED', False))
        self.assertEqual(second.response.result(5)['error_name'], 'NOT_EXECUTED')
        self.assertEqual(ran, [])
        self.assertIsNone(executor.cancel('nothing'))

    def test_a_build_stops_before_its_next_component(self):
        from solidworks_mcp.automation.shape_parametric import ParametricCompiler
        compiler = ParametricCompiler.__new__(ParametricCompiler)
        compiler.a, compiler.progress_phase, compiler.component_timings = SimpleNamespace(), None, {}
        built = []
        compiler.build = lambda spec: built.append(spec['id']) or cancellation.request('build')
        cancellation.begin('build')
        try:
            compiler.build_counted([{'id': 'one'}, {'id': 'two'}], 0, 2)
            with self.assertRaises(ProgramError) as caught:
                compiler.build_counted([{'id': 'one'}, {'id': 'two'}], 1, 2)
        finally:
            cancellation.end()
        self.assertEqual((built, caught.exception.code), (['one'], 'OPERATION_CANCELLED'))
        self.assertIn('two', caught.exception.details['stopped_before'])

    def test_a_cancelled_request_may_be_repeated(self):
        from solidworks_mcp.automation.request_execution import may_run_again
        cancelled = {'status': 'FAILED', 'before': {'sha': 1}, 'result': {'data': {'error': {
            'code': 'OPERATION_CANCELLED'}}}}
        self.assertTrue(may_run_again(cancelled, {'sha': 1}))
        self.assertFalse(may_run_again(cancelled, {'sha': 2}))
        self.assertFalse(may_run_again({**cancelled, 'result': {'data': {'error': {'code': 'OTHER'}}}}, {'sha': 1}))

    def test_a_refusal_before_any_change_may_be_repeated(self):
        from solidworks_mcp.automation.request_execution import may_run_again

        def failed(started, phase, **more):
            return {'status': 'FAILED', 'before': {'sha': 1}, 'after': {'sha': 1}, 'result': {'data': {'error': {
                'code': 'DOCUMENT_NAME_TAKEN', 'details': {'native_mutation_started': started, 'phase': phase}}}}, **more}
        self.assertTrue(may_run_again(failed(False, 'preflight'), {'sha': 1}))
        self.assertFalse(may_run_again(failed(False, 'preflight'), {'sha': 2}))
        self.assertFalse(may_run_again(failed(False, 'preflight'), None))
        self.assertFalse(may_run_again(failed(True, 'native_edit'), {'sha': 1}))
        self.assertFalse(may_run_again({**failed(False, 'preflight'), 'status': 'COMPLETED'}, {'sha': 1}))
        # create with replace=true has no state before: the one the refusal left counts.
        self.assertTrue(may_run_again(failed(False, 'preflight', before=None), {'sha': 1}))
        self.assertFalse(may_run_again(failed(False, 'preflight', before=None), {'sha': 2}))

    def test_the_tool_answers_without_com(self):
        import jsonschema
        from solidworks_mcp import server
        tool = server._full_tool('cancel_operation')
        jsonschema.validate({'operation_id': 'x'}, tool.inputSchema)
        jsonschema.validate({}, tool.inputSchema)
        self.assertTrue(server._is_com_free('cancel_operation', {}))
        self.assertLessEqual(len(tool.description), 1024)
        call = {'action': 'call', 'name': 'cancel_operation', 'arguments': {'operation_id': 'nothing'}}
        answer = asyncio.run(server._dispatch_tool('expert_tools', call)).structuredContent
        self.assertEqual(answer['error_name'], 'OPERATION_NOT_FOUND')


if __name__ == '__main__':
    unittest.main()
