"""insert_and_pocket and insert_fit on fakes (the outline in its plane, the
offsets, the insertion direction, the native steps in order with their rollback, the checks), the plane end of
extrude_checked and the outline offset worker shared with create_multibody_insert."""
import math
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from solidworks_mcp.automation import extrude_checked as extrude
from solidworks_mcp.automation import insert_pocket as recipe

TOP_AT_30 = {'origin': [0., 30., 0.], 'x': [1., 0., 0.], 'y': [0., 0., -1.], 'normal': [0., 1., 0.], 'name': 'PL_TOP'}
SQUARE = [(-8, 30, -10), (8, 30, -10), (8, 30, 10), (-8, 30, 10)]


class OutlineTests(unittest.TestCase):
    def test_a_polygon_a_loop_of_it_and_a_circle(self):
        self.assertEqual(recipe.outline_loop(SQUARE), ('polygon', [[float(v) for v in p] for p in SQUARE]))
        self.assertEqual(recipe.outline_loop([SQUARE])[0], 'polygon')
        closed = list(SQUARE) + [SQUARE[0]]
        self.assertEqual(len(recipe.outline_loop(closed)[1]), 4)
        self.assertEqual(recipe.outline_loop({'circle': [(0, 30, 84), 6]}), ('circle', ([0., 30., 84.], 6.)))
        self.assertEqual(recipe.outline_loop([{'circle': [(0, 30, 84), 6]}])[0], 'circle')

    def test_segments_two_loops_and_a_bad_circle_are_refused(self):
        for value in ([SQUARE, SQUARE], [{'line': [SQUARE[0], SQUARE[1]]}], SQUARE[:2], {'circle': [(0, 0, 0), 0]},
                      {'arc': [1, 2, 3]}):
            with self.assertRaises(ValueError):
                recipe.outline_loop(value)

    def test_points_go_into_the_plane_and_back(self):
        flat = recipe.to_plane(TOP_AT_30, SQUARE)
        self.assertEqual(flat[0], [-8., 10.])
        self.assertEqual(recipe.to_model(TOP_AT_30, flat)[2], [8., 30., 10.])
        with self.assertRaisesRegex(ValueError, 'off the plane PL_TOP'):
            recipe.to_plane(TOP_AT_30, [(0, 30.01, 0), (1, 30, 0), (0, 30, 1)])

    def test_points_spread_inside_the_outline(self):
        ring = recipe.to_plane(TOP_AT_30, SQUARE)
        points = recipe.inner_points(ring, 48)
        self.assertGreater(len(points), 40)
        self.assertTrue(all(recipe.inside(p, ring) for p in points))
        self.assertTrue(any(abs(abs(p[0]) - 8) < .05 for p in points), 'edge points just inside')
        self.assertFalse(recipe.inside((9, 0), ring))
        self.assertAlmostEqual(abs(recipe.ring_area(ring)), 320.)

    def test_the_insert_is_inset_and_the_pocket_offset_by_the_clearance(self):
        # The GEOS worker of create_multibody_insert, in its own process.
        loops = recipe.outline_offsets('polygon', [list(map(float, p)) for p in SQUARE], TOP_AT_30, .03, .1)
        self.assertAlmostEqual(loops['insert_area_mm2'], 15.94 * 19.94, places=3)
        self.assertAlmostEqual(loops['pocket_area_mm2'], 16.14 * 20.14, places=3)
        xs = [p[0] for p in loops['pocket']]
        self.assertAlmostEqual(max(xs), 8.07, places=6)
        self.assertTrue(all(abs(p[1] - 30.) < 1e-9 for p in loops['insert'] + loops['pocket']))
        round_loops = recipe.outline_offsets('circle', ([0., 30., 84.], 6.), TOP_AT_30, .03, .1)
        self.assertEqual(round_loops['insert'], [{'circle': [[0., 30., 84.], 5.97]}])
        self.assertAlmostEqual(round_loops['pocket'][0]['circle'][1], 6.07)
        with self.assertRaises(ValueError):
            recipe.outline_offsets('circle', ([0., 30., 84.], .02), TOP_AT_30, .03, .1)

    def test_the_worker_never_loads_geos_here(self):
        original = __import__

        def guarded(name, *args, **kwargs):
            if name.startswith('shapely'):
                raise AssertionError('GEOS must not load in the COM process')
            return original(name, *args, **kwargs)
        from solidworks_mcp.automation.outline_offset import offset_rings
        with patch('builtins.__import__', side_effect=guarded):
            rings = offset_rings([[0, 0], [4, 0], [4, 1], [1, 1], [1, 4], [0, 4]], [-.1, .2], mitre_limit=3.)
        self.assertEqual(len(rings), 2)
        self.assertLess(rings[0]['area'], 7.)
        self.assertGreater(rings[1]['area'], rings[0]['area'])


STADIUM = [{'line': [(-10, 20, -5), (10, 20, -5)]}, {'arc': [(10, 20, -5), (15, 20, 0), (10, 20, 5)]},
           {'line': [(10, 20, 5), (-10, 20, 5)]}, {'arc': [(-10, 20, 5), (-15, 20, 0), (-10, 20, -5)]}]


class OutlineSegmentTests(unittest.TestCase):
    """6.46.0rc25 (F8 gap): an outline of lines, arcs and splines, sampled into one polygon."""

    def test_a_stadium_of_lines_and_arcs(self):
        kind, points = recipe.outline_loop(STADIUM)
        self.assertEqual(kind, 'polygon')
        self.assertGreater(len(points), 40)
        # Every point lies on a side line (z = +-5) or on an end circle of radius 5.
        for x, y, z in points:
            on_line = abs(abs(z) - 5) < 1e-9 and -10 - 1e-9 <= x <= 10 + 1e-9
            on_arc = abs(math.dist((x, z), (10 if x > 0 else -10, 0)) - 5) < 1e-9
            self.assertTrue(on_line or on_arc, (x, y, z))
            self.assertEqual(y, 20.)
        self.assertEqual(recipe.outline_loop([STADIUM])[0], 'polygon')

    def test_an_arc_runs_through_its_middle_point_either_way(self):
        for middle in ((0, 0, 10), (0, 0, -10)):
            points = recipe.arc_through((10, 0, 0), middle, (-10, 0, 0))
            self.assertTrue(all(abs(math.dist(p, (0, 0, 0)) - 10) < 1e-9 for p in points))
            self.assertTrue(any(math.dist(p, middle) < .05 for p in points))
            self.assertEqual([round(v, 9) for v in points[-1]], [-10., 0., 0.])
        # The chord error stays under 0.005 mm.
        points = recipe.arc_through((10, 0, 0), (0, 0, 10), (-10, 0, 0))
        middle = [(a + b) / 2 for a, b in zip(points[0], points[1])]
        self.assertLessEqual(10 - math.dist(middle, (0, 0, 0)), .005)
        with self.assertRaises(ValueError):
            recipe.arc_through((0, 0, 0), (1, 0, 0), (2, 0, 0))

    def test_a_spline_runs_through_its_points(self):
        through = [(10, 0, 0), (12, 0, 5), (10, 0, 10)]
        points = recipe.spline_through(through)
        for target in through:
            self.assertTrue(any(math.dist(p, target) < 1e-9 for p in points))
        points, facts = recipe.sample_segments([{'line': [(0, 0, 0), (10, 0, 0)]}, {'spline': through},
                                                {'line': [(10, 0, 10), (0, 0, 10)]},
                                                {'line': [(0, 0, 10), (0, 0, 0)]}])
        self.assertEqual(facts['segments'], {'line': 3, 'spline': 1})
        self.assertIn('spline_note', facts)

    def test_open_or_broken_loops_are_refused(self):
        for loop in ([{'line': [(0, 0, 0), (10, 0, 0)]}, {'line': [(10, 0, 0), (10, 0, 10)]}],
                     [{'line': [(0, 0, 0), (10, 0, 0)]}, {'line': [(11, 0, 0), (0, 0, 0)]}],
                     [{'line': [(0, 0, 0), (10, 0, 0)]}, {'bezier': [(10, 0, 0), (0, 0, 0)]}],
                     [{'arc': [(0, 0, 0), (1, 0, 0)]}]):
            with self.assertRaises(ValueError):
                recipe.sample_segments(loop)


class OffsetFloorWorld:
    """A host whose surface is 10 mm along the rays; InsertOffsetSurface makes a sheet 3 mm inside it (reverse) or
    outside (not reverse)."""

    def __init__(self, inside_when_reversed=True):
        self.inside_when_reversed, self.sheets, self.offsets, self.deleted = inside_when_reversed, [], [], []
        self.last = None
        face = SimpleNamespace(Select4=lambda append, data: True)
        self.face = face
        self.doc = SimpleNamespace(ClearSelection2=lambda flag: True, InsertOffsetSurface=self.offset,
                                   Extension=SimpleNamespace(GetLastFeatureAdded=lambda: self.last),
                                   GetFeatureCount=lambda: 10 + len(self.sheets))

    def offset(self, depth, reverse):
        name = f'Surface-Offset{len(self.offsets) + 1}'
        self.offsets.append((round(depth * 1000, 6), reverse))
        self.sheets.append(name)
        self.last = SimpleNamespace(Name=name, GetTypeName2=lambda: 'OffsetRefSurface', reverse=reverse)

    def ray_cast(self, origins, direction, bodies=None, faces=False, kind='solid', doc=None):
        if kind == 'sheet':
            inside = self.last.reverse == self.inside_when_reversed
            return [{'distance': 13. if inside else 7.}]
        return [{'distance': 10., 'face': self.face, 'face_id': 'F1'} for _ in origins]


class OffsetFloorTests(unittest.TestCase):
    def run_floor(self, world):
        automation = SimpleNamespace(_get_sheet_bodies=lambda doc: [SimpleNamespace(Name=n) for n in world.sheets])

        def delete(doc, item):
            world.deleted.append(item)
            world.sheets.pop()
            return True
        with patch.object(recipe, '_context', return_value=(automation, world.doc)), \
                patch.object(recipe, 'typed', side_effect=lambda obj, name: obj), \
                patch('solidworks_mcp.automation.com_utils.create_select_data', return_value=None), \
                patch('solidworks_mcp.automation.script_helpers.ray_cast', side_effect=world.ray_cast), \
                patch('solidworks_mcp.automation.build_helpers.rename_feature',
                      side_effect=lambda name, new, doc=None: {'name': new}), \
                patch('solidworks_mcp.automation.build_helpers.feature', side_effect=lambda name, doc=None: name), \
                patch('solidworks_mcp.automation.build_edges._delete', side_effect=delete):
            made = []
            end, facts = recipe.offset_floor(world.doc, 'Cyl', [[0, 30, 0], [1, 30, 0]], [0, -1, 0], 3., 'I_Floor',
                                             made)
        return end, facts, made

    def test_the_sheet_inside_the_host_is_the_floor(self):
        world = OffsetFloorWorld()
        end, facts, made = self.run_floor(world)
        self.assertEqual(end, {'type': 'up_to_body', 'body': 'Surface-Offset1'})
        self.assertEqual((facts['offset'], facts['host_faces'], facts['reversed']), (3., 1, True))
        self.assertEqual((made, world.offsets), (['I_Floor'], [(3., True)]))

    def test_the_other_side_is_tried_when_the_first_lies_outside(self):
        world = OffsetFloorWorld(inside_when_reversed=False)
        end, facts, made = self.run_floor(world)
        self.assertEqual(world.offsets, [(3., True), (3., False)])
        self.assertEqual((world.deleted, facts['reversed'], made), (['I_Floor'], False, ['I_Floor']))
        self.assertEqual(end['body'], 'Surface-Offset2')


class FloorTests(unittest.TestCase):
    def test_an_offset_floor_is_made_later(self):
        self.assertEqual(recipe.floor_end({'offset': 3}), ('offset', 3., None))
        for bad in ({'offset': 0}, {'offset': -2}):
            with self.assertRaises(ValueError):
                recipe.floor_end(bad)

    def test_a_depth_a_sheet_and_a_plane(self):
        sheets = {'FLOOR': object()}
        with patch('solidworks_mcp.automation.build_helpers.body', side_effect=lambda name, kind, doc: sheets.get(name)), \
                patch.object(extrude, 'end_plane', side_effect=lambda name, doc: object()):
            self.assertEqual(recipe.floor_end(14), ('depth', 14., {'type': 'blind', 'depth': 14.}))
            self.assertEqual(recipe.floor_end('FLOOR')[2], {'type': 'up_to_body', 'body': 'FLOOR'})
            self.assertEqual(recipe.floor_end('PL_F')[2], {'type': 'up_to_face', 'plane': 'PL_F'})
            self.assertEqual(recipe.floor_end({'plane': 'Top'})[:2], ('plane', 'Top'))
            for bad in (0, -1, {'depth': 2, 'sheet': 'FLOOR'}, {'body': 'X'}, True, None):
                with self.assertRaises(ValueError):
                    recipe.floor_end(bad)
            with self.assertRaises(ValueError):
                recipe.floor_end({'sheet': 'NONE'})

    def test_a_name_that_is_neither_a_sheet_nor_a_plane(self):
        with patch('solidworks_mcp.automation.build_helpers.body', return_value=None), \
                patch.object(extrude, 'end_plane', side_effect=LookupError('Box is not a reference plane')):
            with self.assertRaisesRegex(ValueError, 'no sheet body and no reference plane'):
                recipe.floor_end('Box')


def hit(distance, kind='enter', point=(0, 0, 0)):
    return {'distance': distance, 'kind': kind, 'point': list(point)}


class DirectionTests(unittest.TestCase):
    def choose(self, plus, minus, given=None):
        def rays(points, direction, bodies=None, mode='first', doc=None):
            return [plus if direction[1] > 0 else minus for _ in points]
        with patch('solidworks_mcp.automation.script_helpers.ray_cast', side_effect=rays):
            return recipe.choose_direction(TOP_AT_30, object(), [[0, 30, 0], [1, 30, 0]], given)

    def test_the_side_where_the_rays_enter_the_host(self):
        direction, share, refusal = self.choose(None, hit(10.))
        self.assertEqual((direction, share, refusal), ([0., -1., 0.], 1., None))

    def test_refusals(self):
        self.assertEqual(self.choose(hit(5.), hit(10.))[2]['reason'], 'AMBIGUOUS_DIRECTION')
        self.assertEqual(self.choose(None, None)[2]['reason'], 'OUTLINE_MISSES_HOST')
        self.assertEqual(self.choose(None, hit(2., 'exit'))[2]['reason'], 'PLANE_IN_HOST')
        # Leaving the host right at the plane is the plane lying on its face, not inside it.
        self.assertEqual(self.choose(hit(0., 'exit'), hit(0.))[0], [0., -1., 0.])

    def test_a_given_direction_runs_along_the_plane_normal(self):
        self.assertEqual(self.choose(hit(5.), hit(10.), given=[0, -2, 0])[0], [0., -1., 0.])
        with self.assertRaises(ValueError):
            self.choose(None, hit(10.), given=[1, -1, 0])


class Native:
    """The part as the recipe's helpers see it: bodies by name, features made in order."""

    def __init__(self):
        self.bodies = {'Box', 'FLOOR', 'Emblem'}
        self.features = []
        self.calls = []
        self.deleted = []
        self.combine_answers = {}
        self.made, self.consumed = {}, {}      # feature -> the bodies it made, the bodies it consumed

    def outline(self, name, on_plane, loops, doc=None):
        self.calls.append(('outline', name, on_plane, len(loops)))
        self.features.append(name)
        return {'ok': True, 'feature': name, 'regions': 1, 'part_changed': True}

    def extrude_checked(self, kind, sketch, end='blind', toward=None, name=None, fallback='report', doc=None, **_):
        self.calls.append(('extrude', kind, sketch, end, toward, name))
        self.features.append(name)
        self.bodies.add(name)
        self.made[name] = [name]
        return {'ok': True, 'feature': name, 'volume_delta_mm3': 4480.}

    def copy_body(self, host, name, doc=None):
        self.calls.append(('copy', host, name))
        self.features.append('Body-Move/Copy1')
        self.bodies.add(name)
        self.made['Body-Move/Copy1'] = [name]
        return {'ok': True, 'feature': 'Body-Move/Copy1', 'result_body': name}

    def combine(self, op, bodies, keep_name=False, doc=None, **_):
        self.calls.append(('combine', op, list(bodies), keep_name))
        if op in self.combine_answers:
            return self.combine_answers[op]
        number = sum(1 for f in self.features if f.startswith('Combine')) + 1
        self.features.append(f'Combine{number}')
        self.consumed[f'Combine{number}'] = list(bodies[1:])
        for consumed in bodies[1:]:
            self.bodies.discard(consumed)
        return {'ok': True, 'feature': f'Combine{number}', 'bodies_out': [bodies[0]]}

    def rename_feature(self, target, new_name, doc=None):
        self.features[self.features.index(target)] = new_name
        for table in (self.made, self.consumed):
            if target in table:
                table[new_name] = table.pop(target)
        return {'name': new_name, 'refused': False}

    def feature(self, name, doc=None):
        return SimpleNamespace(Name=name) if name in self.features else None

    def delete(self, doc, item):
        self.deleted.append(item.Name)
        self.features.remove(item.Name)
        self.bodies -= set(self.made.pop(item.Name, []))
        self.bodies |= set(self.consumed.pop(item.Name, []))
        return True


class RecipeCase(unittest.TestCase):
    def setUp(self):
        self.native = native = Native()
        self.fit = {'passed': True, 'failed': []}
        bodies = lambda target, doc=None: SimpleNamespace(Name=target if isinstance(target, str) else target.Name)
        build = 'solidworks_mcp.automation.build_helpers.'
        stack = [
            patch.object(recipe, '_context', return_value=(SimpleNamespace(), SimpleNamespace())),
            patch.object(recipe, '_solid', side_effect=bodies),
            patch.object(extrude, 'plane_frame', return_value=TOP_AT_30),
            patch.object(recipe, 'outline_offsets', return_value={
                'insert': [[-7.97, 30, -9.97]], 'pocket': [[-8.07, 30, -10.07]],
                'insert_ring': recipe.to_plane(TOP_AT_30, SQUARE), 'insert_area_mm2': 317.8436,
                'pocket_area_mm2': 325.0596}),
            patch.object(recipe, 'choose_direction', return_value=([0., -1., 0.], 1., None)),
            patch.object(recipe, '_centroid', return_value=[0., 20., 0.]),
            patch.object(recipe, 'insert_fit', side_effect=lambda *a, **k: dict(self.fit)),
            patch(build + 'exists', side_effect=lambda name, doc=None: name in native.features),
            patch(build + 'body', side_effect=lambda name, kind='any', doc=None:
                  SimpleNamespace(Name=name) if name in native.bodies else None),
            patch(build + 'body_names_now', side_effect=lambda doc=None: set(native.bodies)),
            patch(build + 'faults', return_value=0),
            patch(build + 'volume', return_value=1000.),
            patch(build + 'copy_body', side_effect=native.copy_body),
            patch(build + 'rename_feature', side_effect=native.rename_feature),
            patch(build + 'feature', side_effect=native.feature),
            patch(build + 'keep_body_names', return_value=None),
            patch('solidworks_mcp.automation.build_surfaces.outline', side_effect=native.outline),
            patch('solidworks_mcp.automation.build_surfaces._hide_features', side_effect=lambda doc, names: names),
            patch('solidworks_mcp.automation.extrude_checked.extrude_checked', side_effect=native.extrude_checked),
            patch('solidworks_mcp.automation.script_helpers.combine', side_effect=native.combine),
            patch('solidworks_mcp.automation.build_edges._delete', side_effect=native.delete)]
        for item in stack:
            item.start()
            self.addCleanup(item.stop)


class RecipeTests(RecipeCase):
    def test_the_steps_in_order_and_the_answer(self):
        answer = recipe.insert_and_pocket('Box', SQUARE, 'PL_TOP', 14, extra_bodies=['Emblem'])
        self.assertTrue(answer['ok'], answer)
        calls = self.native.calls
        self.assertEqual([c[0] for c in calls], ['outline', 'outline', 'extrude', 'extrude', 'copy', 'combine',
                                                 'combine', 'combine'])
        self.assertEqual(calls[0][1:3], ('Box_Insert_Outline', 'PL_TOP'))
        self.assertEqual(calls[2][1:], ('boss', 'Box_Insert_Outline', {'type': 'blind', 'depth': 14.}, [0., -1., 0.],
                                        'Box_Insert_Tool'))
        self.assertEqual(calls[3][5], 'Box_Pocket_Tool')
        self.assertEqual(calls[5][1:], ('intersect', ['Box_Insert', 'Box_Insert_Tool'], True))
        self.assertEqual(calls[6][1:], ('add', ['Box_Insert', 'Emblem'], True))
        self.assertEqual(calls[7][1:], ('subtract', ['Box', 'Box_Pocket_Tool'], True))
        self.assertEqual(answer['features'], ['Box_Insert_Outline', 'Box_Pocket_Outline', 'Box_Insert_Tool',
                                              'Box_Pocket_Tool', 'Box_Insert_Copy', 'Box_Insert_Common',
                                              'Box_Insert_Join', 'Box_Pocket'])
        self.assertEqual((answer['insert'], answer['pocket'], answer['floor']), ('Box_Insert', 'Box_Pocket',
                                                                               {'depth': 14.}))
        self.assertEqual(answer['hidden'], ['Box_Insert_Outline', 'Box_Pocket_Outline'])
        self.assertEqual(answer['volumes']['insert_tool_mm3'], 4480.)
        self.assertTrue(answer['part_changed'])

    def test_one_extra_body_by_name(self):
        answer = recipe.insert_and_pocket('Box', SQUARE, 'PL_TOP', 14, extra_bodies='Emblem')
        self.assertTrue(answer['ok'], answer)
        self.assertIn(('combine', 'add', ['Box_Insert', 'Emblem'], True), self.native.calls)

    def test_floors_by_sheet_and_plane_end_both_tools_there(self):
        with patch.object(extrude, 'end_plane', return_value=object()):
            recipe.insert_and_pocket('Box', SQUARE, 'PL_TOP', 'FLOOR', names={'insert': 'I', 'pocket': 'P'})
            recipe.insert_and_pocket('Box', SQUARE, 'PL_TOP', {'plane': 'PL_F'}, names={'insert': 'J', 'pocket': 'Q'})
        ends = [c[3] for c in self.native.calls if c[0] == 'extrude']
        self.assertEqual(ends, [{'type': 'up_to_body', 'body': 'FLOOR'}] * 2 + [{'type': 'up_to_face', 'plane': 'PL_F'}] * 2)

    def test_a_name_in_use_is_refused_before_anything_is_built(self):
        self.native.features.append('Box_Pocket')
        answer = recipe.insert_and_pocket('Box', SQUARE, 'PL_TOP', 14)
        self.assertEqual((answer['ok'], answer['reason'], answer['taken'], answer['part_changed']),
                         (False, 'NAME_TAKEN', ['Box_Pocket'], False))
        self.assertEqual(self.native.calls, [])

    def test_a_refused_intersection_rolls_everything_back(self):
        self.native.combine_answers['intersect'] = {
            'ok': False, 'reason': 'COMBINE_FAILED', 'part_changed': False, 'kernel_errors': [{'kernel_error': 1058}],
            'coincident': [{'face_a': 3, 'face_b': 7}]}
        answer = recipe.insert_and_pocket('Box', SQUARE, 'PL_TOP', 14)
        self.assertFalse(answer['ok'])
        self.assertEqual((answer['step'], answer['reason'], answer['part_changed'], answer['deleted']),
                         ('common', 'COMBINE_FAILED', False, True))
        self.assertIn('raise inset', answer['hint'])
        self.assertEqual(answer['details']['kernel_errors'], [{'kernel_error': 1058}])
        self.assertEqual(self.native.deleted, ['Box_Insert_Copy', 'Box_Pocket_Tool', 'Box_Insert_Tool',
                                               'Box_Pocket_Outline', 'Box_Insert_Outline'])

    def test_a_tool_that_does_not_reach_the_floor(self):
        def refuse(kind, sketch, **kwargs):
            self.native.features.append('never')
            self.native.features.remove('never')
            return {'ok': False, 'reason': 'NO_VARIANT_MATCHED', 'diagnosis': {'cause': 'PROFILE_PAST_TARGET'},
                    'attempts': [{'flags': {'reverse': True}, 'reason': 'NO_FEATURE', 'elapsed_sec': 1}]}
        with patch('solidworks_mcp.automation.extrude_checked.extrude_checked', side_effect=refuse):
            answer = recipe.insert_and_pocket('Box', SQUARE, 'PL_TOP', 'FLOOR')
        self.assertEqual((answer['step'], answer['reason']), ('insert_tool', 'TOOL_FAILED'))
        self.assertEqual(answer['details']['diagnosis'], {'cause': 'PROFILE_PAST_TARGET'})
        self.assertEqual(answer['details']['attempts'], [{'flags': {'reverse': True}, 'reason': 'NO_FEATURE'}])
        self.assertEqual(self.native.deleted, ['Box_Insert_Outline', 'Box_Pocket_Outline'][::-1])

    def test_a_failed_check_rolls_back_unless_kept(self):
        self.fit = {'passed': False, 'failed': ['thickness']}
        answer = recipe.insert_and_pocket('Box', SQUARE, 'PL_TOP', 14, min_wall_mm=3)
        self.assertEqual((answer['ok'], answer['reason'], answer['failed'], answer['part_changed']),
                         (False, 'CHECK_FAILED', ['thickness'], False))
        self.assertEqual(len(self.native.deleted), 7)
        self.native.deleted.clear()
        answer = recipe.insert_and_pocket('Box', SQUARE, 'PL_TOP', 14, min_wall_mm=3, keep_failed=True)
        self.assertEqual((answer['ok'], answer['part_changed'], self.native.deleted), (False, True, []))
        self.assertIn("delete_features(['Box_Pocket', 'Box_Insert_Common'", answer['undo'])

    def test_pieces_are_refused(self):
        self.native.combine_answers['subtract'] = {'ok': True, 'feature': 'Combine9', 'bodies_out': ['Box', 'Box2']}
        self.native.features.append('Combine9')
        answer = recipe.insert_and_pocket('Box', SQUARE, 'PL_TOP', 14)
        self.assertEqual((answer['step'], answer['reason']), ('pocket', 'HOST_IN_PIECES'))

    def test_arguments(self):
        for kwargs in ({'clearance': 0}, {'inset': -.1}, {'min_wall_mm': 0}, {'extra_bodies': ['Box']},
                       {'names': {'body': 'X'}}):
            with self.assertRaises(ValueError):
                recipe.insert_and_pocket('Box', SQUARE, 'PL_TOP', 14, **kwargs)


class CheckTests(unittest.TestCase):
    def test_wall_gaps_and_the_host_behind_the_lower_half(self):
        rows = [[hit(.1), hit(2.4, 'exit')], [hit(.1), hit(.16, 'exit')], [], [hit(.3, 'exit')]]
        report = recipe.summarize_walls([[0, 0, 0], [0, 1, 0], [0, 2, 0], [0, 3, 0]], rows, [True, False, True, True])
        self.assertEqual((report['gap_min_mm'], report['host_wall_min_mm']), (.1, 2.3))
        self.assertEqual((report['misses'], report['inside_host']), (1, 1))

    def test_thickness_of_the_insert_and_of_the_host_under_it(self):
        insert_rows = [[hit(1., point=(0, 20, 0)), hit(5., 'exit')], [hit(1.5, point=(1, 19.5, 0)), hit(5., 'exit')]]
        host_rows = [[hit(5.), hit(21., 'exit')], []]
        report = recipe.summarize_thickness([[0, 21, 0], [1, 21, 0]], insert_rows, host_rows)
        self.assertEqual((report['insert_min_mm'], report['insert_max_mm']), (3.5, 4.))
        self.assertEqual((report['host_floor_min_mm'], report['through']), (16., 1))

    def fit(self, **facts):
        defaults = {'faults': 0, 'overlap': (0., 0), 'insertion': True,
                    'walls': {'rays': 8, 'gap_min_mm': .1, 'host_wall_min_mm': 9.9},
                    'thickness': {'rays': 4, 'insert_min_mm': 4., 'host_floor_min_mm': 16.}, 'others': []}
        defaults.update(facts)
        insertion = {'passes': defaults['insertion'], 'blocked_share': 0., 'contact_share': .3, 'samples': 1500,
                     'blocked_at': []}
        with patch.object(recipe, '_context', return_value=(SimpleNamespace(), SimpleNamespace())), \
                patch.object(recipe, '_solid', side_effect=lambda name, doc: SimpleNamespace(Name=name)), \
                patch('solidworks_mcp.automation.build_helpers.faults', return_value=defaults['faults']), \
                patch.object(recipe, '_overlap', return_value=defaults['overlap']), \
                patch('solidworks_mcp.automation.model_inspection.insertion_check', return_value=insertion), \
                patch('solidworks_mcp.automation.native_mesh.body_mesh', return_value={}), \
                patch.object(recipe, 'wall_gaps', return_value=defaults['walls']), \
                patch.object(recipe, 'thickness', return_value=defaults['thickness']), \
                patch.object(recipe, '_others', return_value=defaults['others']):
            return recipe.insert_fit('I', 'Box', [0, -1, 0], clearance=facts.get('clearance', .1),
                                     min_wall_mm=facts.get('min_wall'), host_faults_before=0)

    def test_every_check_and_what_fails_it(self):
        self.assertEqual(self.fit()['failed'], [])
        self.assertEqual(self.fit(overlap=(.5, 0))['failed'], ['overlap'])
        self.assertEqual(self.fit(insertion=False)['failed'], ['insertion'])
        self.assertEqual(self.fit(faults=2)['failed'], ['faults'])
        self.assertEqual(self.fit(walls={'gap_min_mm': .097})['failed'], ['clearance'])
        self.assertEqual(self.fit(walls={'gap_min_mm': .1, 'inside_host': 3})['failed'], ['clearance'])
        self.assertEqual(self.fit(min_wall=5)['failed'], ['thickness'])
        report = self.fit(others=[{'body': 'Bar', 'overlap_mm3': 2.}])
        self.assertTrue(report['passed'])
        self.assertIn('OTHER_BODIES_OVERLAP_INSERT', report['warnings'][0])


class PlaneEndTests(unittest.TestCase):
    def test_an_end_at_a_plane_is_accepted_and_selected_as_a_feature(self):
        self.assertEqual(extrude.end_spec({'type': 'up_to_face', 'plane': 'PL_F'})['plane'], 'PL_F')
        selected = []
        plane = SimpleNamespace(Select2=lambda append, mark: selected.append(('plane', append, mark)) or True)
        sketch = SimpleNamespace(Select2=lambda append, mark: selected.append(('sketch', append, mark)) or True)
        made = []
        manager = SimpleNamespace(FeatureExtrusion3=lambda *args: made.append(args) or 'feature')
        doc = SimpleNamespace(ClearSelection2=lambda flag: True, FeatureManager=manager)
        with patch.object(extrude.helpers, 'as_feature', return_value=sketch), \
                patch.object(extrude.helpers, 'cast', side_effect=lambda item, name: item), \
                patch.object(extrude, 'native', side_effect=lambda item, name: item), \
                patch.object(extrude, 'end_plane', return_value=plane):
            extrude.build(None, doc, 'boss', 'SK', {'type': 'up_to_face', 'plane': 'PL_F'},
                          {'reverse': False, 'draft_outward': None, 'offset_reverse': False}, 0., [], False)
        self.assertEqual(selected, [('sketch', False, 0), ('plane', True, 1)])
        self.assertEqual(made[0][3], 4)           # swEndCondUpToSurface

    def test_why_no_extrusion_reached_the_plane(self):
        frame = {'origin': [0., 16., 0.], 'x': [1., 0., 0.], 'y': [0., 0., -1.], 'normal': [0., 1., 0.],
                 'name': 'PL_F'}
        with patch.object(extrude, 'plane_frame', return_value=frame), \
                patch.object(extrude, '_profile_samples', return_value=[[0., 30., 0.], [5., 30., 0.]]):
            behind = extrude._plane_diagnosis('SK', {'plane': 'PL_F'}, [0., 1., 0.], None)
            ahead = extrude._plane_diagnosis('SK', {'plane': 'PL_F'}, [0., -1., 0.], None)
            parallel = extrude._plane_diagnosis('SK', {'plane': 'PL_F'}, [1., 0., 0.], None)
        self.assertEqual((behind['cause'], behind['plane_distance_mm']), ('PLANE_BEHIND_PROFILE', [-14., -14.]))
        self.assertNotIn('cause', ahead)
        self.assertEqual(parallel['cause'], 'PLANE_PARALLEL')


class NamespaceTests(unittest.TestCase):
    def test_the_helpers_are_in_the_script_namespace(self):
        from solidworks_mcp import server
        names = server._namespace_names()
        self.assertIn('insert_and_pocket', names)
        self.assertIn('insert_fit', names)


if __name__ == '__main__':
    unittest.main()
