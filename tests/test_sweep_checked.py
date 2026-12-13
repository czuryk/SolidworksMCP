"""sweep_checked and the native sweep it shares with create_swept_member."""
import math
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from solidworks_mcp.automation import sweep_checked as sc

AREA4 = 4 * math.pi


class PathGeometryTests(unittest.TestCase):
    def test_arcs_turn_about_their_normal(self):
        # Read on SW2026 (probe p8): a counter-clockwise Front arc has normal (0, 0, 1), a clockwise one (0, 0, -1).
        points, radius = sc.arc_points([0, 0, 0], [10, 0, 0], [0, 10, 0], [0, 0, 1], step_mm=1)
        self.assertAlmostEqual(radius, 10.)
        self.assertEqual([round(v, 6) for v in points[0]], [10, 0, 0])
        self.assertEqual([round(v, 6) for v in points[-1]], [0, 10, 0])
        self.assertTrue(all(abs(math.dist(p, [0, 0, 0]) - 10) < 1e-9 for p in points))
        middle = points[len(points) // 2]
        self.assertGreater(middle[0], 0)
        self.assertGreater(middle[1], 0)
        points, _ = sc.arc_points([20, 0, 0], [30, 0, 0], [20, -10, 0], [0, 0, -1])
        self.assertLess(points[len(points) // 2][1], 0)
        self.assertEqual([round(v, 6) for v in points[-1]], [20, -10, 0])

    def test_a_closed_arc_is_a_full_circle(self):
        points, _ = sc.arc_points([0, 0, 0], [5, 0, 0], [5, 0, 0], [0, 0, 1], step_mm=0.5)
        length = sum(math.dist(a, b) for a, b in zip(points, points[1:]))
        self.assertAlmostEqual(length, 2 * math.pi * 5, delta=0.05)

    def test_bend_radius_from_the_derivatives(self):
        self.assertEqual(sc.bend_radius([1, 0, 0], [0, 0, 0]), math.inf)
        t, r = 0.7, 3.0
        first = [-r * math.sin(t), r * math.cos(t), 0]
        second = [-r * math.cos(t), -r * math.sin(t), 0]
        self.assertAlmostEqual(sc.bend_radius(first, second), r)

    def test_segments_in_any_order_and_direction_make_one_path(self):
        line1 = ([[-20, 0, 0], [30, 0, 0]], [math.inf, math.inf])
        arc = ([[30, 0, 0], [37.07, 2.93, 0], [40, 10, 0]], [10, 10, 10])
        line2 = ([[40, 40, 0], [40, 10, 0]], [math.inf, math.inf])
        points, radii, gaps = sc.chain_polylines([arc, line2, line1])
        # It starts at a free end (either way round is one path).
        self.assertEqual(sorted([points[0], points[-1]]), [[-20, 0, 0], [40, 40, 0]])
        self.assertEqual((len(points), gaps), (5, 0))
        self.assertEqual(radii[2], 10)
        points, _, _ = sc.chain_polylines([line1, arc, line2])
        self.assertEqual((points[0], points[-1]), ([-20, 0, 0], [40, 40, 0]))
        _, _, gaps = sc.chain_polylines([line1, ([[50, 50, 0], [60, 50, 0]], [math.inf] * 2)])
        self.assertEqual(gaps, 1)

    def test_pieces_of_equal_length_reach_into_the_next(self):
        points = [[float(x), 0., 0.] for x in range(31)]
        pieces = sc.split_pieces(points, 15)
        self.assertEqual([(p['from_mm'], p['to_mm']) for p in pieces], [(0., 15.), (15., 30.)])
        pieces = sc.split_pieces(points, 12, overlap_mm=1.)
        self.assertEqual([(p['index'], p['from_mm'], p['to_mm']) for p in pieces],
                         [(1, 0., 11.), (2, 10., 21.), (3, 20., 30.)])
        self.assertEqual(pieces[0]['points'][-1], [11., 0., 0.])
        self.assertLessEqual(max(len(p['points']) for p in sc.split_pieces(points * 1, 30)), 24)

    def test_the_tightest_bend_and_where(self):
        self.assertIsNone(sc.tightest([[0, 0, 0], [1, 0, 0]], [math.inf, None]))
        self.assertEqual(sc.tightest([[0, 0, 0], [1, 1, 0], [2, 0, 0]], [9.0, 0.58671, math.inf]),
                         {'radius_mm': 0.5867, 'at': [1, 1, 0]})


class VolumeAndPathChecks(unittest.TestCase):
    def test_a_new_body_is_length_times_area(self):
        expected = 92.4083 * AREA4
        self.assertIsNone(sc.volume_problem('boss', False, 1161.2623, expected))
        # Measured: the sweep ran along a 10 mm sketch selected beside the path.
        problem = sc.volume_problem('boss', False, 125.6637, expected)
        self.assertEqual(problem['check'], 'volume_path')
        self.assertAlmostEqual(problem['expected_mm3'], round(expected, 4))

    def test_a_merged_boss_and_a_cut_have_an_upper_bound(self):
        expected = 95.708 * 2.25 * math.pi
        self.assertIsNone(sc.volume_problem('boss', True, 605.8339, expected))
        self.assertIsNone(sc.volume_problem('cut', False, -825.7106, 95.708 * AREA4))
        self.assertEqual(sc.volume_problem('cut', False, -1300., 95.708 * AREA4)['check'], 'volume_path')
        self.assertEqual(sc.volume_problem('boss', True, 900., expected)['check'], 'volume_path')
        self.assertIsNone(sc.volume_problem('boss', False, 10., None))

    def test_a_profile_of_several_regions_keeps_the_upper_bound(self):
        self.assertIsNone(sc.volume_problem('boss', False, 50., 100., exact=False))
        self.assertIsNotNone(sc.volume_problem('boss', False, 150., 100., exact=False))

    def test_rays_from_the_path(self):
        points = [[0, 0, 0], [1, 0, 0], [2, 0, 0]]
        self.assertIsNone(sc.along_path('boss', points, None, [True, None, True]))
        self.assertEqual(sc.along_path('boss', points, None, [True, False, True])['points'], [[1, 0, 0]])
        self.assertIsNone(sc.along_path('cut', points, [True, False, True], [False, False, False]))
        problem = sc.along_path('cut', points, [True, True, False], [False, True, True])
        self.assertEqual(problem['points'], [[1, 0, 0]])


class Definition:
    def __init__(self):
        self.values, self.walls = {}, []

    def __setattr__(self, key, value):
        if key in ('values', 'walls'):
            object.__setattr__(self, key, value)
        else:
            self.values[key] = value

    def SetWallThickness(self, forward, value):
        self.walls.append((forward, value))

    def SetTwistAngle(self, value):
        self.values['TwistAngle'] = value


class Selectable:
    def __init__(self, name, answer=True, sketch=None):
        self.Name, self.answer, self.sketch, self.calls = name, answer, sketch, []

    def Select2(self, append, mark):
        self.calls.append((append, getattr(mark, 'Mark', mark)))
        return self.answer

    def GetSpecificFeature2(self):
        return self.sketch


class Manager:
    def __init__(self, made=True):
        self.types, self.made = [], made
        self.definition = Definition()

    def CreateDefinition(self, kind):
        self.types.append(kind)
        return self.definition

    def CreateFeature(self, data):
        return SimpleNamespace(Name='Sweep1') if self.made else None


class BuildSweepTests(unittest.TestCase):
    def setUp(self):
        self.manager = Manager()
        self.cleared = []
        self.doc = SimpleNamespace(FeatureManager=self.manager, ClearSelection2=lambda flag: self.cleared.append(flag))
        for item in (patch.object(sc, 'native', side_effect=lambda obj, name: obj),
                     patch.object(sc, 'create_select_data', side_effect=lambda doc, mark: SimpleNamespace(Mark=mark))):
            item.start()
            self.addCleanup(item.stop)

    def test_a_round_boss_selects_the_path_feature_with_mark_4(self):
        path = Selectable('PathA')
        feature, contract = sc.build_sweep(self.doc, 'boss', path, diameter_mm=4.0)
        self.assertEqual(feature.Name, 'Sweep1')
        self.assertEqual(path.calls, [(False, 4)])
        self.assertEqual(self.manager.types, [17])
        values = self.manager.definition.values
        self.assertEqual((values['CircularProfile'], values['CircularProfileDiameter'], values['Merge'],
                          values['AutoSelect'], values['FeatureScope']), (True, 0.004, False, True, True))
        self.assertEqual(contract['path_selection'], 'sketch_feature')
        self.assertEqual(contract['profile_strategy'], 'circular_profile')
        self.assertTrue(self.cleared)

    def test_a_scoped_cut_selects_its_bodies_with_mark_8(self):
        path, body = Selectable('Path2D'), Selectable('Block1')
        sc.build_sweep(self.doc, 'cut', path, diameter_mm=4.0, scope=[body])
        self.assertEqual((path.calls, body.calls), ([(False, 4)], [(True, 8)]))
        values = self.manager.definition.values
        self.assertEqual(self.manager.types, [18])
        self.assertEqual((values['AutoSelect'], values['FeatureScope']), (False, True))
        self.assertNotIn('Merge', values)

    def test_a_profile_sketch_goes_first_with_mark_1(self):
        # create_swept_member and model.tube (test_v6 keeps this contract): profile (False, 1), path (True, 4).
        profile, path = Selectable('Profile'), Selectable('Path')
        feature, contract = sc.build_sweep(self.doc, 'boss', path, profile=profile, merge=True)
        self.assertEqual((profile.calls, path.calls), ([(False, 1)], [(True, 4)]))
        self.assertFalse(self.manager.definition.values['CircularProfile'])
        self.assertTrue(self.manager.definition.values['Merge'])
        self.assertEqual(contract, {'path_mark': 4, 'profile_mark': 1, 'path_selection': 'sketch_feature',
                                    'path_segments_selected': None, 'profile_strategy': 'materialized_sketch'})

    def test_the_contour_when_the_feature_does_not_select(self):
        contour = Selectable('contour')
        path = Selectable('Path3D', answer=False, sketch=SimpleNamespace(GetSketchContours=lambda: [contour]))
        _, contract = sc.build_sweep(self.doc, 'boss', path, diameter_mm=2.0)
        self.assertEqual((contract['path_selection'], contour.calls), ('contour', [(False, 4)]))
        lost = Selectable('Lost', answer=False, sketch=SimpleNamespace(GetSketchContours=lambda: []))
        with self.assertRaises(sc.SweepSelectionError):
            sc.build_sweep(self.doc, 'boss', lost, diameter_mm=2.0)


class World:
    """A part whose solid volume follows the sweep built last; build() gives the volume change or None."""

    def __init__(self, outcome, names=('Block1',), volume=1000.):
        self.outcome, self.names, self.volume = outcome, list(names), volume
        self.built, self.dropped, self.renamed = [], [], []
        self.extra = []

    def sweep(self, automation, doc, kind, path, profile, diameter, scope, merge, smoothing):
        self.built.append({'kind': kind, 'scope': list(scope), 'merge': merge, 'diameter': diameter})
        delta = self.outcome(len(self.built))
        if delta is None:
            return None, {'path_selection': 'sketch_feature'}
        self.volume += delta
        if kind == 'boss' and not merge:
            self.extra = ['Sweep1']
        return SimpleNamespace(Name='Sweep1', delta=delta), {'path_selection': 'sketch_feature'}

    def state(self, automation, doc):
        return {'names': self.names + self.extra, 'volume_mm3': self.volume}

    def rename(self, body, name, doc=None):
        """rename_body: the new body takes the name (or keeps its own when refuse lists it)."""
        self.renamed.append((body, name))
        if name in getattr(self, 'refuse', ()):
            return {'name': body, 'previous': body, 'requested': name, 'refused': True, 'reason': 'reserved'}
        self.extra = [name if item == body else item for item in self.extra]
        return {'name': name}

    def drop(self, automation, doc, feature, before):
        self.dropped.append(feature.Name)
        self.volume -= feature.delta
        self.extra = []
        return True


class Automation:
    def _rename_feature_safe(self, doc, feature, name):
        feature.Name = name
        return name, None

    def _get_solid_bodies(self, doc):
        return []


GEOMETRY = {'length_mm': 92.4083, 'points': [[float(x), 0., 0.] for x in range(93)],
            'radii': [math.inf] * 93, 'gaps': 0, 'segments': 1, 'is_3d': True}


class SweepLoopCase(unittest.TestCase):
    def run_sweep(self, outcome, rays=None, geometry=None, pieces=None, taken=False, **kwargs):
        world = World(outcome)
        automation, doc = Automation(), SimpleNamespace(ClearSelection2=lambda flag: True)
        calls = {'pieces': []}

        def fake_pieces(automation_, doc_, kind, geometry_, diameter, scope, merge, piece_mm, tag, keep):
            calls['pieces'].append(keep)
            report = pieces(keep) if pieces else []
            return report, ([(SimpleNamespace(Name=f'{tag}_Piece1'), f'{tag}_Path1')] if keep else [])
        rays = rays or {}
        stack = [patch.object(sc.helpers, '_context', return_value=(automation, doc)),
                 patch.object(sc, 'sketch_feature', side_effect=lambda target, doc_, what: SimpleNamespace(Name=target)),
                 patch.object(sc, 'path_feature', side_effect=lambda target, doc_: SimpleNamespace(Name=target)),
                 patch.object(sc.helpers, 'as_body', side_effect=lambda name, doc=None: SimpleNamespace(Name=name)),
                 patch.object(sc, 'path_geometry', return_value=geometry or GEOMETRY),
                 patch.object(sc.ec, 'solid_state', side_effect=world.state),
                 patch.object(sc.body_guard, 'read_states', return_value={}),
                 patch.object(sc, '_sweep_once', side_effect=world.sweep),
                 patch.object(sc.helpers, 'error_code', return_value=(0, False)),
                 patch.object(sc.ec, 'keep_scope_names', return_value=[]),
                 patch.object(sc.ec, 'drop', side_effect=world.drop),
                 patch.object(sc, '_bodies', return_value=[]),
                 patch.object(sc, 'inside', side_effect=lambda points, bodies, doc_:
                              rays.get('after' if world.built else 'before', [True] * len(points))),
                 patch.object(sc.helpers, 'rename_body', side_effect=world.rename),
                 patch.object(sc, '_pieces', side_effect=fake_pieces),
                 patch('solidworks_mcp.automation.build_helpers.exists', return_value=taken)]
        for item in stack:
            item.start()
            self.addCleanup(item.stop)
        answer = sc.sweep_checked(**{'kind': 'boss', 'path': 'PathA', 'diameter': 4, **kwargs})
        return answer, world, calls


class SweepLoopTests(SweepLoopCase):
    def test_a_tube_of_length_times_area_passes_and_its_body_takes_the_name(self):
        answer, world, _ = self.run_sweep(lambda n: 92.4083 * AREA4 + 0.02, name='Tube')
        self.assertTrue(answer['ok'], answer)
        self.assertEqual((answer['feature'], answer['result_body']), ('Tube', 'Tube'))
        self.assertEqual(world.renamed, [('Sweep1', 'Tube')])
        self.assertEqual(answer['checks'], ['feature_error', 'volume_path', 'along_path', 'guard'])
        self.assertAlmostEqual(answer['expected_volume_mm3'], round(92.4083 * AREA4, 4))

    def test_a_sweep_along_another_sketch_is_deleted_again(self):
        answer, world, _ = self.run_sweep(lambda n: 125.6637)
        self.assertFalse(answer['ok'])
        self.assertEqual((answer['reason'], answer['part_changed']), ('VOLUME_OFF_PATH', False))
        self.assertEqual(world.dropped, ['Sweep1'])
        self.assertEqual(world.volume, 1000.)

    def test_a_cut_that_leaves_path_points_in_material_is_off_path(self):
        answer, world, _ = self.run_sweep(lambda n: -300., kind='cut', scope=['Block1'],
                                          rays={'before': [True] * 5, 'after': [False, True, False, False, False]})
        self.assertEqual(answer['reason'], 'OFF_PATH')
        self.assertEqual(world.built[0]['scope'], ['Block1'])
        self.assertEqual(world.dropped, ['Sweep1'])

    def test_no_feature_names_the_tight_bend_and_the_pieces(self):
        geometry = dict(GEOMETRY, radii=[math.inf] * 50 + [0.5867] + [math.inf] * 42)

        def pieces(keep):
            return [{'index': 1, 'built': True}, {'index': 2, 'built': False, 'min_bend_radius_mm': 0.5867}]
        answer, world, calls = self.run_sweep(lambda n: None, geometry=geometry, pieces=pieces, name='Hairpin')
        self.assertFalse(answer['ok'])
        self.assertEqual((answer['reason'], answer['part_changed']), ('NO_FEATURE', False))
        diagnosis = answer['diagnosis']
        self.assertEqual((diagnosis['cause'], diagnosis['failed_pieces']), ('BEND_TIGHTER_THAN_PROFILE', [2]))
        self.assertEqual(diagnosis['tightest_bend']['at'], [50., 0., 0.])
        self.assertIn('pieces [2] do not build', answer['hint'])
        self.assertEqual(calls['pieces'], [False])

    def test_fallback_use_keeps_the_pieces_when_all_build(self):
        def pieces(keep):
            return [{'index': 1, 'built': True}, {'index': 2, 'built': True}]
        answer, _, calls = self.run_sweep(lambda n: None, pieces=pieces, fallback='use', name='Seam')
        self.assertTrue(answer['ok'], answer)
        self.assertEqual((answer['used_fallback'], answer['features']), ('pieces', ['Seam_Piece1']))
        self.assertEqual(calls['pieces'], [False, True])

    def test_report_only_says_the_pieces_build(self):
        def pieces(keep):
            return [{'index': 1, 'built': True}, {'index': 2, 'built': True}]
        answer, _, calls = self.run_sweep(lambda n: None, pieces=pieces)
        self.assertFalse(answer['ok'])
        self.assertIn("fallback='use' keeps them", answer['hint'])
        self.assertEqual(calls['pieces'], [False])

    def test_a_name_in_use_is_refused_first(self):
        answer, world, _ = self.run_sweep(lambda n: 1000., taken=True, name='Tube')
        self.assertEqual((answer['reason'], world.built), ('NAME_TAKEN', []))

    def test_merge_names_the_body_to_join(self):
        answer, world, _ = self.run_sweep(lambda n: 600., merge='Block1')
        self.assertTrue(answer['ok'], answer)
        self.assertEqual(world.built[0]['scope'], ['Block1'])
        self.assertTrue(world.built[0]['merge'])
        self.assertEqual(answer['merge_with'], ['Block1'])

    def test_arguments_are_checked_before_anything(self):
        for kwargs in ({'kind': 'pocket', 'path': 'P', 'diameter': 2}, {'kind': 'boss', 'path': 'P'},
                       {'kind': 'boss', 'path': 'P', 'diameter': 2, 'profile': 'S'},
                       {'kind': 'boss', 'path': 'P', 'diameter': -1}, {'kind': 'cut', 'path': 'P', 'diameter': 2,
                                                                         'merge': True},
                       {'kind': 'boss', 'path': 'P', 'diameter': 2, 'fallback': 'maybe'},
                       {'kind': 'boss', 'path': 'P', 'diameter': 2, 'piece_mm': 0}):
            with self.assertRaises(ValueError, msg=str(kwargs)):
                sc.sweep_checked(**kwargs)


# 6.46.0rc47 (F4): curve features sampled along their edges, composite curves made from sketches, segments or edges.
class CurveEdge:
    """An edge from start to end over 0..1; GetCurve gives a curve whose Evaluate2 runs elsewhere (as ICurve of a
    line ran past its ends on SW2026, probe f4a)."""
    def __init__(self, at, length):
        self.at, self.length = at, length

    def Evaluate2(self, t, derivatives):
        return [v / 1000. for v in self.at(t)] + [0.] * 3 * derivatives

    def GetCurve(self):
        return SimpleNamespace(Evaluate2=lambda t, n: [9.] * 9, GetLength3=lambda a, b: self.length / 1000.)

    def GetCurveParams3(self):
        return SimpleNamespace(UMinValue=0., UMaxValue=1.)


class CurveFeatureTests(unittest.TestCase):
    def test_a_line_and_an_arc_are_sampled_along_the_edges(self):
        line = CurveEdge(lambda t: [20 * t, 0, 0], 20.)
        arc = CurveEdge(lambda t: [20 + 10 * math.sin(t * math.pi / 2), 10 - 10 * math.cos(t * math.pi / 2), 0],
                        10 * math.pi / 2)
        with patch.object(sc, '_reference_curve', return_value=(object(), [line, arc])), \
                patch.object(sc, 'native', side_effect=lambda obj, name: obj), \
                patch.object(sc, 'com_get', side_effect=lambda obj, name, *a, default=None: 'CompositeCurve'):
            geometry = sc.curve_geometry(SimpleNamespace(), step_mm=1.)
        self.assertEqual((geometry['segments'], geometry['gaps']), (2, 0))
        self.assertAlmostEqual(geometry['length_mm'], 20 + 5 * math.pi, places=5)
        self.assertEqual([round(v, 6) for v in geometry['points'][0]], [0, 0, 0])
        self.assertEqual([round(v, 6) for v in geometry['points'][-1]], [30, 10, 0])
        bends = [r for r in geometry['radii'] if r != math.inf]
        self.assertTrue(bends and all(abs(r - 10) < 1e-6 for r in bends))

    def test_three_point_radii(self):
        circle = [[5 * math.cos(a / 10), 5 * math.sin(a / 10), 0] for a in range(8)]
        self.assertTrue(all(abs(r - 5) < 1e-9 for r in sc.three_point_radii(circle)))
        self.assertEqual(sc.three_point_radii([[0, 0, 0], [1, 0, 0], [2, 0, 0]]), [math.inf] * 3)


class CompositeCurveTests(unittest.TestCase):
    def setUp(self):
        self.marks, self.count, self.make = [], 10, True
        self.doc = SimpleNamespace(ClearSelection2=lambda flag: True, GetFeatureCount=lambda: self.count,
                                   InsertCompositeCurve=self.insert)
        self.made = SimpleNamespace(Name='CompositeCurve1', GetTypeName2=lambda: 'CompositeCurve')
        stack = [patch('solidworks_mcp.automation.script_helpers._context', return_value=(SimpleNamespace(), self.doc)),
                 patch.object(sc, 'native', side_effect=lambda obj, name: obj),
                 patch('solidworks_mcp.automation.build_helpers.exists', return_value=False),
                 patch('solidworks_mcp.automation.build_helpers.last_feature', side_effect=lambda doc=None: self.made),
                 patch('solidworks_mcp.automation.build_helpers.rename_feature',
                       side_effect=lambda feature, name, doc=None: {'name': name}),
                 patch('solidworks_mcp.automation.com_utils.create_select_data',
                       side_effect=lambda doc, mark: SimpleNamespace(Mark=mark)),
                 patch('solidworks_mcp.automation.build_surfaces._hide_features', side_effect=lambda doc, names: names),
                 patch.object(sc, 'curve_geometry', return_value={'segments': 2, 'length_mm': 35.708, 'gaps': 0})]
        for item in stack:
            item.start()
            self.addCleanup(item.stop)

    def insert(self):
        if self.make:
            self.count += 1
        return self.make

    def piece(self, label):
        return SimpleNamespace(Select2=lambda append, mark: self.marks.append((label, mark)) or True,
                               Select4=lambda append, data: self.marks.append((label, data.Mark)) or True)

    def run_pieces(self, line_mm=20., segment_mm=15.708, edge_mm=0.):
        line, segment, edge = self.piece('LINE'), self.piece('SEG'), self.piece('EDGE')
        segment.GetLength = lambda: segment_mm / 1000.
        inside = SimpleNamespace(GetLength=lambda: line_mm / 1000.)
        casts = {id(line): {'IFeature': line}, id(segment): {'ISketchSegment': segment}, id(edge): {'IEntity': edge},
                 id(inside): {'ISketchSegment': inside}}
        deleted = []
        with patch('solidworks_mcp.automation.script_helpers.cast',
                   side_effect=lambda obj, name: casts.get(id(obj), {}).get(name)), \
                patch.object(sc, '_sketch', return_value=None), patch.object(sc, '_segments', return_value=[inside]), \
                patch.object(sc, '_edge_curve', return_value=(None, None, 0., 1., edge_mm)), \
                patch('solidworks_mcp.automation.build_edges._delete',
                      side_effect=lambda doc, feature: deleted.append(feature.Name) or True):
            answer = sc.composite_curve('PATH', [line, segment, {'edge': edge}])
        return answer, deleted

    def test_sketches_segments_and_edges_go_on_mark_1(self):
        answer, deleted = self.run_pieces()
        self.assertEqual(self.marks, [('LINE', 1), ('SEG', 1), ('EDGE', 1)])
        self.assertEqual((answer['ok'], answer['feature'], answer['length_mm'], answer['hidden']),
                         (True, 'PATH', 35.708, ['PATH']))
        self.assertEqual(deleted, [])

    def test_a_curve_shorter_than_its_pieces_dropped_one(self):
        # The live test: a sketch apart from the others was left out of the curve without an error.
        answer, deleted = self.run_pieces(edge_mm=10.)
        self.assertEqual((answer['ok'], answer['reason'], answer['pieces_length_mm']), (False, 'PIECES_DROPPED', 45.708))
        self.assertEqual((deleted, answer['part_changed']), (['CompositeCurve1'], False))

    def test_pieces_that_do_not_chain_make_no_curve(self):
        self.make = False
        edge = self.piece('EDGE')
        with patch('solidworks_mcp.automation.script_helpers.cast',
                   side_effect=lambda obj, name: obj if name == 'IEntity' else None), \
                patch.object(sc, '_edge_curve', return_value=(None, None, 0., 1., 10.)):
            answer = sc.composite_curve('PATH', [edge])
        self.assertEqual((answer['ok'], answer['reason']), (False, 'NO_FEATURE'))


if __name__ == '__main__':
    unittest.main()
