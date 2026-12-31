"""Constant outlines drawn as plain lines (6.46.0rc68, plain_outlines.py and automation/plain_lines.py): which sketches, their record, an edit in
place, the comparison with the record. COM-free; the live test is tests/live_plain_lines.py."""
import math
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from solidworks_mcp import plain_outlines, record_codec
from solidworks_mcp.automation import hand_edits, plain_lines, shape_parametric
from solidworks_mcp.automation.shape_parametric import curves_current
from solidworks_mcp.automation.shape_reconcile import prepare_reconcile, reduced_program
from solidworks_mcp.shape_equations import plan_recipes, topology
from solidworks_mcp.shape_program import ProgramError, run_program

H = 'D1@ShapeParameters'


def sketches(code, **dims):
    program = run_program(code)
    names = {name: f'D{i + 1}@ShapeParameters' for i, name in enumerate(program['parameters'])}
    return {sketch['name']: sketch for spec in plan_recipes(program, dims or names) for sketch in spec['sketches']}


def drawn(code):
    """{sketch: number of corners} of the sketches drawn with plain lines."""
    found = {name: plain_outlines.planned(sketch) for name, sketch in sketches(code).items()}
    return {name: len(shape.corners) for name, shape in found.items() if shape}


SQUARE = '[(0, 0), (4, 0), (4, 9), (0, 9)]'


class LinearTests(unittest.TestCase):
    def test_expressions_the_compiler_writes(self):
        for text, expected in {'0': (0, 0), '-5': (-5, 0), '(3.3*t+0.05)': (.05, 3.3), '(10*t+-5)': (-5, 10),
                               '(-6.2333333*t+10.3333333)': (10.3333333, -6.2333333), '(1*t+-4)': (-4, 1), 't': (0, 1),
                               '-t': (0, -1), '(2*(3-t))/4': (1.5, -.5), 'sqr(16)*t': (0, 4), '2^3': (8, 0)}.items():
            found = plain_outlines.linear(text)
            self.assertAlmostEqual(found[0], expected[0], msg=text)
            self.assertAlmostEqual(found[1], expected[1], msg=text)

    def test_what_is_not_a_plain_line(self):
        for text in ('t^2', 't*t', 'sin(t)', '1/t', '1/(1+t)', '2^t', '(1/(1+(t^(2))))*5', f'"{H}"', f'("{H}"*t+0)', 'x', '1/0', ''):
            self.assertIsNone(plain_outlines.linear(text), text)

    def test_the_ends_of_a_side(self):
        curve = {'xyz': ['(3*t+1)', '2', '-7'], 'range': [0., 1.]}
        self.assertEqual(plain_outlines.side(curve, '3d'), ((1., 2., -7.), (4., 2., -7.)))
        self.assertEqual(plain_outlines.side(curve, '2d'), ((1., 2., 0.), (4., 2., 0.)))       # a flat sketch has no z
        self.assertIsNone(plain_outlines.side({**curve, 'xyz': ['t^2', '2', '0']}, '3d'))


class PlannedTests(unittest.TestCase):
    def test_constant_outlines_of_prism_loft_and_revolve(self):
        code = (f"model.prism('P', {SQUARE}, 3)\n"
                "model.loft('L', [{'at': 0, 'points': [(-5, -5), (5, -5), (0, 5)]}, {'at': 9, 'points': [(-3, -4), (4, -3), (0, 4)]}])\n"
                "model.revolve('R', [(0, 4), (6, 4), (6, 7), (10, 5)])\n")
        self.assertEqual(drawn(code), {'P_Profile': 4, 'L_Section1': 3, 'L_Section2': 3, 'R_Profile': 6})

    def test_one_side_bound_to_a_parameter_or_bent_keeps_the_sketch_on_curves(self):
        self.assertEqual(drawn("w = model.parameter('w', 4)\nmodel.prism('P', [(0, 0), (w, 0), (4, 9), (0, 9)], 3)\n"), {})
        self.assertEqual(drawn("model.rounded_prism('B', 10, 8, 3, 1)\nmodel.dome('D', 6, 4)\n"
                               "model.ellipsoid('E', (4, 5, 6))\nmodel.sectioned_solid('S', [(0, 5, 5), (9, 4, 4)])\n"), {})

    def test_a_depth_or_place_bound_to_a_parameter_moves_the_whole_outline(self):
        # A prism is drawn symmetrically about its centre: its outline stands half the depth below it.
        self.assertEqual(drawn(f"d = model.parameter('d', 4)\nmodel.prism('P', {SQUARE}, d)\n"), {})
        self.assertEqual(drawn(f"d = model.parameter('d', 4)\nmodel.prism('P', {SQUARE}, 3, center=(d, 0, 0))\n"), {})
        self.assertEqual(drawn(f"d = model.parameter('d', 4)\nmodel.prism('P', {SQUARE}, 3)\n"), {'P_Profile': 4})

    def test_paths_radii_and_directions_stay_as_they_were(self):
        self.assertEqual(drawn("model.tube('T', [(0, 0, 0), (0, 9, 0)], 2)\n"
                               f"model.prism('P', {SQUARE}, 3)\nmodel.pattern('Row', ['P'], count=3, step=(9, 0, 0))\n"),
                         {'P_Profile': 4})

    def test_the_switch(self):
        with patch.dict(os.environ, {'SOLIDWORKS_MCP_PLAIN_LINES': 'off'}):
            self.assertEqual(drawn(f"model.prism('P', {SQUARE}, 3)\n"), {})

    def test_outlines_that_meet_themselves_or_have_a_side_too_short(self):
        def sides(points):
            return [{'xyz': [f'({b[0] - a[0]}*t+{a[0]})', f'({b[1] - a[1]}*t+{a[1]})', '0'], 'range': [0., 1.]}
                    for a, b in zip(points, points[1:] + points[:1])]
        self.assertEqual(len(plain_outlines.outline(sides([(0, 0), (4, 0), (4, 4)]), '3d').corners), 3)
        self.assertIsNone(plain_outlines.outline(sides([(0, 0), (4, 0), (0, 0), (0, 4)]), '3d'))        # two sides over there and back
        self.assertIsNone(plain_outlines.outline(sides([(0, 0), (2, 2), (4, 0), (4, 4), (2, 2), (0, 4)]), '3d'))
        self.assertIsNone(plain_outlines.outline(sides([(0, 0), (4, 0), (4, .00001), (0, 4)]), '3d'))
        self.assertIsNone(plain_outlines.outline(sides([(0, 0), (4, 0)]), '3d'))
        self.assertIsNone(plain_outlines.outline(sides([(0, 0), (4, 0), (4, 4)]), 'anchor'))

    def test_the_corners_of_two_sides_are_one_whatever_the_rounding(self):
        shape = plain_outlines.planned(sketches("model.prism('P', [(0.1, 0), (10.3333333, 0.7), (4.1, 7.77)], 3.3, center=(1/3, 0, 0))\n")['P_Profile'])
        self.assertEqual(shape.sides, [(0, 1), (1, 2), (2, 0)])


class AxisTests(unittest.TestCase):
    def test_the_centre_line_keeps_clear_of_the_corners(self):
        def reach(profile):
            low, high = plain_outlines.axis_reach(plain_outlines.planned(
                sketches(f"model.revolve('R', {profile}, axis='X')\n")['R_Profile']))
            return round(low * 1000, 3), round(high * 1000, 3)
        self.assertEqual(reach('[(0, 4), (10, 6)]'), (-1, 100))
        self.assertEqual(reach('[(0, 4), (100, 6)]'), (-1, 101.37))
        self.assertEqual(reach('[(-1, 4), (100, 0), (101.37, 6)]'), (-2.37, 102.74))
        self.assertEqual(plain_outlines.axis_reach(None), (-.001, .1))              # drawn with curves: as before


class DrawingTests(unittest.TestCase):
    """What the compiler tells SolidWorks to draw and what it records."""

    def compiler(self, refuse=()):
        calls = []

        class Manager:
            AddToDB = False

            def CreateLine(self, *values):
                calls.append((self.AddToDB, [round(v * 1000, 6) for v in values]))
                return None if len(calls) in refuse else object()
        app = SimpleNamespace(GetUserPreferenceToggle=lambda option: True, SetUserPreferenceToggle=lambda option, state: None)

        def require(state, message, code='NATIVE_BUILD_FAILED', **details):
            if not state:
                raise ProgramError(code, message, **details)
        return SimpleNamespace(doc=SimpleNamespace(SketchManager=Manager()), a=SimpleNamespace(app=app), require=require), calls

    def test_lines_in_metres_in_the_order_of_the_sides(self):
        c, calls = self.compiler()
        with patch('solidworks_mcp.automation.shape_freeform.resolve_solidworks_constant', return_value=1):
            plain_lines.draw(c, plain_outlines.Outline([(0., 0., 1.), (4., 0., 1.), (4., 9., 1.)], [(0, 1), (1, 2), (2, 0)]))
        self.assertEqual(calls, [(True, [0, 0, 1, 4, 0, 1]), (True, [4, 0, 1, 4, 9, 1]), (True, [4, 9, 1, 0, 0, 1])])
        self.assertFalse(c.doc.SketchManager.AddToDB)

    def test_a_refused_side_is_an_error_and_the_switches_come_back(self):
        c, _ = self.compiler(refuse={2})
        with patch('solidworks_mcp.automation.shape_freeform.resolve_solidworks_constant', return_value=1):
            with self.assertRaises(ProgramError):
                plain_lines.draw(c, plain_outlines.Outline([(0., 0., 1.), (4., 0., 1.), (4., 9., 1.)], [(0, 1), (1, 2), (2, 0)]))
        self.assertFalse(c.doc.SketchManager.AddToDB)

    def test_the_record_of_a_line(self):
        rows = plain_outlines.recorded(sketches(f"model.prism('P', {SQUARE}, 3)\n")['P_Profile'])
        self.assertEqual([row['index'] for row in rows], [0, 1, 2, 3])
        self.assertEqual({(row['sketch'], row['mode'], row['entity']) for row in rows}, {('P_Profile', '3d', 'line')})
        self.assertNotIn('persistent_id', rows[0])
        self.assertEqual(rows[0]['range'], [0., 1.])
        # The proof after a rebuild reads such a row like a curve by formula.
        points = [SimpleNamespace(X=x / 1000, Y=y / 1000, Z=-.0015) for x, y in ((0, 0), (4, 0), (4, 9), (0, 9))]
        feature = SimpleNamespace(GetSpecificFeature2=SimpleNamespace(GetSketchPoints2=points))
        automation = SimpleNamespace(_find_feature=lambda doc, name: feature)
        self.assertTrue(curves_current(automation, None, {'curves': rows}))
        points[2].X = .005
        self.assertFalse(curves_current(automation, None, {'curves': rows}))


class SizeTests(unittest.TestCase):
    def test_a_line_counts_less_than_a_curve(self):
        program = run_program("".join(f"model.prism('P{i}', [(0, 0), (4, 0), (4, {i + 1})], 3)\n" for i in range(20)))
        with patch.dict(os.environ, {'SOLIDWORKS_MCP_PLAIN_LINES': 'off'}):
            curves = record_codec.estimate(program)
        self.assertEqual(curves - record_codec.estimate(program), 60 * (record_codec.PER_CURVE - record_codec.PER_LINE))


def record(code, lines=True):
    """The record a build of this program leaves, as far as the plan of an edit reads it."""
    program = run_program(code)
    bindings = {name: {'dimension': f'D{i + 1}@ShapeParameters', 'unit': p['unit'], 'native_name': name, 'global_index': i}
                for i, (name, p) in enumerate(program['parameters'].items())}
    specs = plan_recipes(program, {name: item['dimension'] for name, item in bindings.items()})
    curves = []
    for spec in specs:
        for sketch in spec['sketches']:
            curves += plain_outlines.recorded(sketch) if lines and plain_outlines.planned(sketch) else [
                {'sketch': sketch['name'], 'index': i, 'mode': sketch['mode'], 'persistent_id': 'x', **curve}
                for i, curve in enumerate(sketch['curves'])]
    return {'program': program, 'native': {
        'parameter_bindings': bindings, 'ownership': {spec['id']: {} for spec in specs}, 'feature_inventory': {'x': 'y'},
        'curves': curves, 'recipe_topology': topology(specs), 'components': {}, 'feature_refs': {}}}


BASE = f"w = model.parameter('w', 4)\nmodel.prism('A', {SQUARE}, 3)\nmodel.prism('B', [(0, 0), (w, 0), (w, 9)], 3)\nmodel.combine('C', ['A', 'B'])\n"


class PlanOfAnEditTests(unittest.TestCase):
    def built_again(self, old, new, lines=True):
        plan, _, _ = prepare_reconcile(record(old, lines), run_program(new))
        return plan['build']

    def test_other_corners_stay_in_place(self):
        self.assertEqual(self.built_again(BASE, BASE.replace('(4, 9), (0, 9)', '(5, 9), (0, 8)')), [])

    def test_a_side_that_follows_a_parameter_now_builds_the_component_again(self):
        new = BASE.replace(SQUARE, '[(0, 0), (w, 0), (w, 9), (0, 9)]')
        self.assertEqual(self.built_again(BASE, new), ['A', 'C'])
        self.assertEqual(self.built_again(BASE, new, lines=False), [])        # a part drawn with curves: in place, as before

    def test_a_curve_whose_side_is_constant_now_stays_a_curve(self):
        self.assertEqual(self.built_again(BASE, BASE.replace('[(0, 0), (w, 0), (w, 9)]', '[(0, 0), (4, 0), (4, 9)]')), [])

    def test_corners_that_fall_together_build_the_component_again(self):
        self.assertEqual(self.built_again(BASE, BASE.replace('(4, 9), (0, 9)', '(4, 9), (4, 9.00001)')), ['A', 'C'])

    def test_one_corner_moves_while_another_component_is_built(self):
        # 30.12.2026, a real body: an edit that builds something reads only the sides that change, here two of the four,
        # and a corner is found on the whole outline.
        class Stop(Exception):
            pass
        old = record(BASE)
        new = run_program(BASE.replace('(4, 9), (0, 9)', '(4, 9.5), (0, 9)') + "model.prism('D', [(20, 0), (21, 0), (21, 1)], 1)\n")
        plan, _, _ = prepare_reconcile(old, new)
        self.assertEqual((plan['build'], sorted(plan['preserve'])), (['D'], ['A', 'B', 'C']))
        with patch.object(plain_lines, 'changed', return_value=False) as compared, \
                patch.object(plain_lines, 'move_corners', side_effect=Stop) as moved, \
                patch.object(shape_parametric, 'write_equation', return_value=False):
            with self.assertRaises(Stop):
                shape_parametric.update_native(SimpleNamespace(), SimpleNamespace(GetEquationMgr=None), old,
                                               reduced_program(new, set(plan['preserve'])), rebuild_follows=True,
                                               has_booleans=True, changed=set())
        self.assertEqual([(call.args[2], len(call.args[3])) for call in compared.call_args_list], [('A_Profile', 4)])
        sketch, mode, corners = moved.call_args.args[2:]
        self.assertEqual((sketch, mode, len(corners)), ('A_Profile', '3d', 4))
        self.assertEqual([(a, b) for a, b in corners if math.dist(a, b) > 1e-9], [((4., 9., -1.5), (4., 9.5, -1.5))])

    def test_a_component_that_is_gone_is_not_built_again(self):
        old = BASE.replace("model.combine('C', ['A', 'B'])\n", '')
        plan, _, _ = prepare_reconcile(record(old), run_program(old.replace(f"model.prism('A', {SQUARE}, 3)\n", '')))
        self.assertEqual((plan['build'], plan['deleted']), ([], ['A']))


class MovesTests(unittest.TestCase):
    def rows(self, points):
        return plain_outlines.recorded(sketches(f"model.prism('P', {points}, 3)\n")['P_Profile'])

    def test_every_corner_once(self):
        old, new = self.rows(SQUARE), self.rows('[(0, 0), (4, 0), (5, 9), (0, 9)]')
        moved = plain_outlines.moves(old, new, '3d')
        self.assertEqual([(a, b) for a, b in moved if a != b], [((4., 9., -1.5), (5., 9., -1.5))])
        self.assertEqual(len(moved), 4)

    def test_the_whole_outline_of_a_side_that_changes(self):
        old = self.rows(SQUARE)
        other = [{**row, 'sketch': 'Other_Profile'} for row in old]
        bent = {'sketch': 'Vase', 'index': 0, 'mode': '2d', 'xyz': ['t', 't^2', ''], 'range': [0., 1.]}
        self.assertEqual(plain_outlines.whole([*old, bent, *other], [bent, old[2]]), old)
        self.assertEqual(plain_outlines.whole([*old, bent, *other], [bent]), [])

    def test_only_the_changed_sketches(self):
        old = self.rows(SQUARE)
        planned = {('P_Profile', row['index']): {'xyz': row['xyz'], 'range': row['range']} for row in old}
        self.assertEqual(plain_outlines.planned_moves(old, planned), {})
        for row in self.rows('[(0, 0), (4, 0), (5, 9), (0, 9)]'):
            planned[('P_Profile', row['index'])] = {'xyz': row['xyz'], 'range': row['range']}
        mode, moved, members, new = plain_outlines.planned_moves(old, planned)['P_Profile']
        self.assertEqual((mode, len(moved), members == old, len(new)), ('3d', 4, True, 4))
        planned[('P_Profile', 1)] = {'xyz': [f'"{H}"', '9*t', '-1.5'], 'range': [0., 1.]}
        with self.assertRaises(ProgramError) as raised:
            plain_outlines.planned_moves(old, planned)
        self.assertEqual(raised.exception.code, 'TOPOLOGY_CHANGE_REQUIRED')


class Sketch:
    """A sketch of lines as the part of the API these functions use: fixed points do not move, those of a closed sketch
    neither, and a point put on another one is merged with it."""

    def __init__(self, corners, sides):
        self.places, self.sides, self.fixed, self.open, self.merged = [list(c) for c in corners], sides, True, False, 0
        self.calls = 0
        self.RelationManager = SimpleNamespace(DeleteAllRelations=self.free)

    def free(self):
        self.fixed = False
        return True

    def GetSketchPoints2(self):
        return [Point(self, index) for index in range(len(self.places))]

    def GetLines2(self, hatch):
        return [value for a, b in self.sides for value in [38., 2., 0., 0., -1., 31.] +
                [v / 1000 for v in self.places[a]] + [v / 1000 for v in self.places[b]]]


class Point:
    def __init__(self, sketch, index):
        self.sketch, self.index = sketch, index

    X = property(lambda self: self.sketch.places[self.index][0] / 1000)
    Y = property(lambda self: self.sketch.places[self.index][1] / 1000)
    Z = property(lambda self: self.sketch.places[self.index][2] / 1000)

    def SetCoords(self, x, y, z):
        self.sketch.calls += 1
        if self.sketch.open and not self.sketch.fixed:
            place = [x * 1000, y * 1000, z * 1000]
            self.sketch.merged += any(math.dist(place, other) < 1e-5 for i, other in enumerate(self.sketch.places) if i != self.index)
            self.sketch.places[self.index] = place
        return True


class Document:
    def __init__(self, sketch):
        self.sketch, self.left, self.selected = sketch, [], []
        self.SketchManager = SimpleNamespace(AddToDB=False, ActiveSketch=None, Insert3DSketch=self.leave, InsertSketch=self.leave)
        self.Extension = SimpleNamespace(MultiSelect2=lambda objects, append, data: len(sketch.places))
        self.feature = SimpleNamespace(GetSpecificFeature2=sketch, Select2=lambda append, mark: True)

    def leave(self, rebuild):
        self.left.append(rebuild)
        self.sketch.open, self.SketchManager.ActiveSketch = False, None

    def ClearSelection2(self, every):
        return True

    def EditSketch(self):
        self.sketch.open, self.SketchManager.ActiveSketch = True, self.sketch

    def SketchAddConstraints(self, relation):
        self.sketch.fixed = relation == 'sgFIXED'


class NativeTests(unittest.TestCase):
    def setUp(self):
        for name, value in {'typed': lambda item, interface: item, 'create_select_data': lambda doc, mark: None}.items():
            patcher = patch(f'solidworks_mcp.automation.com_utils.{name}', side_effect=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch('solidworks_mcp.automation.native_stl.dispatch_array', side_effect=list)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.corners = [(0., 0., 1.), (4., 0., 1.), (4., 9., 1.), (0., 9., 1.)]
        self.sketch = Sketch(self.corners, [(0, 1), (1, 2), (2, 3), (3, 0)])
        self.doc = Document(self.sketch)
        self.automation = SimpleNamespace(_find_feature=lambda doc, name: self.doc.feature if name == 'P_Profile' else None)

    def move(self, new, mode='3d'):
        return plain_lines.move_corners(self.automation, self.doc, 'P_Profile', mode, list(zip(self.corners, new)))

    def test_corners_move_in_the_open_sketch_and_are_fixed_again(self):
        new = [(0., 0., 1.), (4., 0., 1.), (5., 9., 1.), (0., 8., 1.)]
        self.assertEqual(self.move(new), 2)
        for place, wanted in zip(self.sketch.places, new):
            self.assertLess(math.dist(place, wanted), 1e-9)
        self.assertEqual((self.sketch.fixed, self.sketch.open, self.doc.left, self.sketch.calls), (True, False, [False], 2))
        self.assertFalse(self.doc.SketchManager.AddToDB)

    def test_corners_that_land_where_others_stand_go_aside_first(self):
        new = [(x + 4., y, z) for x, y, z in self.corners]
        self.assertEqual(self.move(new), 4)
        for place, wanted in zip(self.sketch.places, new):
            self.assertLess(math.dist(place, wanted), 1e-9)
        self.assertEqual((self.sketch.merged, self.sketch.calls), (0, 8))

    def test_a_line_that_is_no_side_stays_where_it_is(self):
        self.sketch.places += [[-1., 0., 1.], [100., 0., 1.]]
        self.sketch.sides.append((4, 5))
        new = [(0., 0., 1.), (4., 0., 1.), (5., 9., 1.), (0., 8., 1.)]
        self.assertEqual(self.move(new), 2)
        self.assertEqual(self.sketch.places[4:], [[-1., 0., 1.], [100., 0., 1.]])
        self.corners = new
        self.sketch.places[5] = [5., 9., 1.]                              # its end stands on a corner, and goes with it
        with self.assertRaises(ProgramError) as raised:
            self.move([(0., 0., 1.), (4., 0., 1.), (7., 7., 1.), (0., 8., 1.)])
        self.assertEqual(raised.exception.code, 'NATIVE_EDIT_FAILED')
        self.assertIn('axis', str(raised.exception))

    def test_a_corner_that_is_not_where_the_record_has_it(self):
        self.sketch.places[2][0] = 4.01
        with self.assertRaises(ProgramError) as raised:
            self.move([(0., 0., 1.), (4., 0., 1.), (5., 9., 1.), (0., 9., 1.)])
        self.assertEqual(raised.exception.code, 'NATIVE_MAPPING_STALE')
        self.assertEqual((self.sketch.open, self.doc.left), (False, [False]))          # the sketch is left in every case

    def test_points_that_do_not_follow_are_an_error(self):
        self.sketch.free = lambda: True
        self.sketch.RelationManager = SimpleNamespace(DeleteAllRelations=lambda: False)       # the fixings stay
        with self.assertRaises(ProgramError) as raised:
            self.move([(0., 0., 1.), (4., 0., 1.), (5., 9., 1.), (0., 9., 1.)])
        self.assertEqual(raised.exception.code, 'NATIVE_EDIT_FAILED')

    def rows(self):
        return [{**row, 'xyz': [*row['xyz'][:2], '1']}
                for row in plain_outlines.recorded(sketches(f"model.prism('P', {SQUARE}, 3)\n")['P_Profile'])]

    def test_the_sketch_is_compared_with_one_read(self):
        rows = self.rows()
        self.assertFalse(plain_lines.changed(self.automation, self.doc, 'P_Profile', rows))
        self.sketch.sides = [(2, 1), (3, 2), (0, 3), (1, 0)]                    # another order and direction: the same lines
        self.assertFalse(plain_lines.changed(self.automation, self.doc, 'P_Profile', rows))
        self.sketch.places[2][0] = 4.001
        self.assertTrue(plain_lines.changed(self.automation, self.doc, 'P_Profile', rows))
        with self.assertRaises(ProgramError):
            plain_lines.changed(self.automation, self.doc, 'Gone_Profile', rows)

    def test_what_differs_from_the_record(self):
        rows = self.rows() + [{**row, 'sketch': 'Gone_Profile'} for row in self.rows()]
        rows.append({'sketch': 'Vase', 'index': 0, 'mode': '2d', 'persistent_id': 'a', 'xyz': ['t', 't^2', ''], 'range': [0., 1.]})
        spline = SimpleNamespace(GetEquationParameters2=lambda: (True, 't', 't^3', '', 0., 1.))
        self.sketch.places[2][0] = 4.001
        with patch.object(shape_parametric, 'restore', return_value=spline):
            self.assertEqual(list(hand_edits.differing(self.automation, self.doc, rows)),
                             [('P_Profile', 'curves'), ('Gone_Profile', 'lost'), ('Vase', 'curves')])


class CrumbTests(unittest.TestCase):
    """A lens of 0.000002 mm3 beside the result of a cut is no body of the part (automation/boolean_crumbs.py)."""

    class Body:
        def __init__(self, name, volume, area):
            self.Name, self.facts = name, [0., 0., 0., volume * 1e-9, area * 1e-6]

        def GetMassProperties(self, density):
            return self.facts

    def setUp(self):
        self.main, self.crumb = self.Body('Cut', 1754469.55, 115598.1), self.Body('Cut[1]', 2e-6, .0183)

    def found(self, bodies, expected=1):
        from solidworks_mcp.automation import boolean_crumbs
        return [body.Name for body in boolean_crumbs.crumbs(bodies, expected)]

    def test_what_is_a_crumb(self):
        piece = self.Body('Piece', 5e-4, .0378)                              # a cube of 0.08 mm: small, but a piece
        self.assertEqual(self.found([self.crumb, self.main]), ['Cut[1]'])
        self.assertEqual(self.found([self.main]), [])
        self.assertEqual(self.found([self.main, self.crumb], expected=2), [])
        self.assertEqual(self.found([piece, self.main]), [])
        self.assertEqual(self.found([piece, self.crumb, self.main]), [])     # one piece too many all the same
        self.assertEqual(self.found([self.crumb, self.Body('Second', 3e-6, .02), self.main]), ['Cut[1]', 'Second'])
        self.assertEqual(self.found([self.crumb, self.Body('Second', 3e-6, .02)]), [])

    def test_a_body_too_many_is_named(self):
        from solidworks_mcp.automation.boolean_crumbs import unexpected
        for body in (self.main, self.crumb):
            body.GetBodyBox = lambda: [.001, .002, .003, .003, .004, .005]
        text, facts = unexpected([self.main, self.crumb], {'Cut'})
        self.assertIn('a crumb of 2e-06 mm3 more near (2, 3, 4)', text)
        self.assertEqual(facts, {'unexpected_bodies': [{'volume_mm3': 2e-06, 'at_mm': [2.0, 3.0, 4.0]}], 'only_crumbs': True})
        self.assertNotIn('crumb', unexpected([self.main, self.crumb], {'Cut[1]'})[0])
        self.assertEqual(unexpected([self.main], {'Cut'}), ('', {}))

    def test_an_edit_stops_at_a_body_nobody_owns(self):
        from solidworks_mcp.automation.boolean_crumbs import refuse_unexpected
        for body in (self.main, self.crumb):
            body.GetBodyBox = lambda: [.001, .002, .003, .003, .004, .005]
        components = {'Cut': {'bodies': ['Cut']}, 'Base': {'bodies': []}, 'Skin': {'sheets': ['Skin']}}
        refuse_unexpected([self.main], components)
        with self.assertRaises(ProgramError) as stopped:
            refuse_unexpected([self.main, self.crumb], components)
        self.assertEqual(stopped.exception.code, 'NATIVE_REBUILD_FAILED')
        self.assertTrue(stopped.exception.details['only_crumbs'])
        self.assertIn('a crumb of 2e-06 mm3 more', str(stopped.exception))

    def test_the_cut_at_the_crumb_is_built_anew(self):
        from solidworks_mcp.automation.boolean_crumbs import holders
        code = ("model.prism('Base', [(0, 0), (20, 0), (20, 10), (0, 10)], 1)\n"
                "model.prism('Band', [(18.998, 11), (17, 11), (21, 7), (21, 8.998)], 3)\n"
                "model.prism('Slot', [(4, -1), (6, -1), (6, 11), (4, 11)], 3)\n"
                "model.combine('Cut', ['Base', 'Band'], operation='difference')\n"
                "model.combine('Gap', ['Cut', 'Slot'], operation='difference', expected_bodies=2)\n")
        program = run_program(code)
        details = {'unexpected_bodies': [{'volume_mm3': 2e-06, 'at_mm': [19.999, 9.999, 0.]}], 'only_crumbs': True}
        self.assertEqual(holders(details, program), {'Cut'})
        self.assertEqual(holders({**details, 'only_crumbs': False}, program), set())
        self.assertEqual(holders({}, program), set())
        # A crumb that went with the new values: its Delete Body feature is the first that fails, others follow.
        lost = [{'feature': name, 'code': 1} for name in ('Cut_Crumbs', 'Gap', 'Gap_Crumbs', 'Other_Crumbs')]
        self.assertEqual(holders({'features': lost}, program), {'Cut', 'Gap'})
        self.assertEqual(holders({'features': [{'feature': 'Slot', 'code': 1}, *lost]}, program), set())
        with patch('solidworks_mcp.shape_draft.draft_components', side_effect=ValueError('draft')):
            self.assertEqual(holders(details, program), set())               # the error of the edit is the answer
        by_outline = run_program(
            "model.prism('Base', [(0, 0), (20, 0), (20, 10), (0, 10)], 1)\n"
            "def loop(*points): return [('line', points[i - 1], points[i]) for i in range(len(points))]\n"
            "model.outline('Band', model.plane('Before', origin=(0, 0, 3), normal=(0, 0, 1)), "
            "loop((18.998, 11), (17, 11), (21, 7), (21, 8.998)))\n"
            "model.prism('Far', [(40, 0), (50, 0), (50, 9), (40, 9)], 1)\n"
            "model.outline('Hole', 'Before', loop((44, 2), (46, 2), (46, 4), (44, 4)))\n"
            "model.extrude('Cut', 'Band', operation='cut', depth=6, direction=(0, 0, -1), scope=['Base'])\n"
            "model.extrude('Other', 'Hole', operation='cut', depth=6, direction=(0, 0, -1), scope=['Far'])\n")
        self.assertEqual(holders(details, by_outline), {'Cut'})
        native = record(code)
        plan, _, _ = prepare_reconcile(native, program)
        self.assertEqual(plan['build'], [])
        plan, _, _ = prepare_reconcile(native, program, ['Cut'])
        self.assertEqual((plan['remove'], plan['build']), (['Gap', 'Cut'], ['Cut', 'Gap']))

    def test_the_answer_names_the_cut_built_anew(self):
        from solidworks_mcp.shape_responses import compact_mutation
        data = {'status': 'NATIVE_GEOMETRY_UPDATED', 'components': {}, 'rebuilt_components': ['Cut', 'Whole']}
        self.assertNotIn('built_again', compact_mutation(data))
        self.assertEqual(compact_mutation({**data, 'built_again': ['Cut']})['built_again'], ['Cut'])

    def test_a_deleted_crumb_is_told_once(self):
        from solidworks_mcp.after_build import measured
        boolean = {'crumbs': [{'volume_mm3': 2e-06, 'at_mm': [-5.698, 137.041, 199.862]}]}
        native = {'components': {'Cut': {'boolean_diagnostics': boolean}, 'Other': {'boolean_diagnostics': {'retry_count': 0}}}}
        told, = measured(native)
        self.assertEqual((told['code'], told['component'], told['feature']), ('BOOLEAN_CRUMB_DELETED', 'Cut', 'Cut_Crumbs'))
        self.assertIn('2e-06 mm3', told['action'])
        self.assertIn('(-5.698, 137.041, 199.862)', told['action'])
        self.assertEqual(measured(native, native), [])                       # an edit that left it alone says nothing
        del boolean['crumbs']
        self.assertEqual(measured(native), [])


class PatternNamesTests(unittest.TestCase):
    """The copies of a native pattern in the order of the row or of the turn, whatever order SolidWorks lists them in."""

    def ordered(self, seeds, bodies, info):
        from solidworks_mcp.automation import body_order
        with patch.object(body_order, 'mass', side_effect=lambda items: items[0][1:]):
            return [body[0] for body in body_order.by_seeds(
                body_order.seed_facts(seeds), bodies, body_order.pattern_motions(info))]

    def test_a_row(self):
        seeds = [('Rib', 10., (0., 0., 0.))]
        copies = [('c', 10., (0., 0., 36.)), ('a', 10., (0., 0., 12.)), ('b', 10., (0., 0., 24.))]
        self.assertEqual(self.ordered(seeds, copies, {'mode': 'row', 'count': 4, 'step': [0, 0, 12]}), ['a', 'b', 'c'])

    def test_two_seeds_of_which_one_stands_where_a_copy_of_the_other_does(self):
        seeds = [('Big', 90., (0., 0., 0.)), ('Small', 5., (10., 0., 0.))]
        copies = [('small 2', 5., (30., 0., 0.)), ('big 2', 90., (20., 0., 0.)), ('small 1', 5., (20., 0., 0.)),
                  ('big 1', 90., (10., 0., 0.))]
        self.assertEqual(self.ordered(seeds, copies, {'mode': 'row', 'count': 3, 'step': [10, 0, 0]}),
                         ['big 1', 'small 1', 'big 2', 'small 2'])

    def test_round_an_axis(self):
        at = lambda degrees: (5 * math.cos(math.radians(degrees)), 5 * math.sin(math.radians(degrees)), 0.)        # noqa: E731
        seeds = [('Bolt', 10., at(0))]
        whole = {'mode': 'circle', 'count': 4, 'center': [0, 0, 0], 'direction': [0, 0, 10]}
        self.assertEqual(self.ordered(seeds, [(turn, 10., at(turn)) for turn in (270, 90, 180)], whole), [90, 180, 270])
        part = {**whole, 'count': 3, 'angle': -30}
        self.assertEqual(self.ordered(seeds, [(turn, 10., at(turn)) for turn in (-60, -30)], part), [-30, -60])

    def test_a_mirror_and_a_placement(self):
        from solidworks_mcp.automation import body_order
        seeds = [('A', 10., (5., 1., 0.)), ('B', 10., (9., 1., 0.)), ('C', 3., (9., 1., 0.))]
        image = [('c', 3., (-9., 1., 0.)), ('b', 10., (-9., 1., 0.)), ('a', 10., (-5., 1., 0.))]
        turned = [('b', 10., (2., 3., 10.)), ('c', 3., (2., 3., 10.)), ('a', 10., (2., 3., 6.))]
        steps = [{'kind': 'rotate', 'axis': 'Y', 'direction': -1, 'value': math.pi / 2},
                 {'kind': 'translate', 'axes': {'X': {'value': 2.}, 'Y': {'value': 2.}, 'Z': {'value': 1.}}}]
        with patch.object(body_order, 'mass', side_effect=lambda items: items[0][1:]):
            facts = body_order.seed_facts(seeds)
            for bodies, motion in ((image, body_order.mirror_motion({'plane': 'Right'})),
                                   (turned, body_order.placement_motion(steps))):
                self.assertEqual([body[0] for body in body_order.by_seeds(facts, bodies, [motion])], ['a', 'b', 'c'])

    def test_pieces_by_their_place(self):
        from solidworks_mcp.automation import body_order
        pieces = [('right', 1., (4., 0., 0.)), ('top', 1., (-1e-9, 7., 0.)), ('low', 9., (1e-9, 2., 0.))]
        with patch.object(body_order, 'mass', side_effect=lambda items: items[0][1:]):
            self.assertEqual([body[0] for body in body_order.by_place(pieces)], ['low', 'top', 'right'])

    def test_noise_in_the_last_digit_does_not_change_the_names_of_the_pieces(self):
        from solidworks_mcp.automation import body_order
        with patch.object(body_order, 'mass', side_effect=lambda items: items[0][1:]):
            for noise in (0., 1e-12, -1e-12, 3e-7, -3e-7):          # 12.345 rounds to 12.34 or to 12.35
                pieces = [('upper', 1., (12.345 + noise, 30., 0.)), ('lower', 1., (12.345 - noise, 10., 0.))]
                for listed in (pieces, pieces[::-1]):
                    self.assertEqual([body[0] for body in body_order.by_place(listed)], ['lower', 'upper'], noise)

    def test_the_core_and_the_ring_of_a_round_cut(self):
        from solidworks_mcp.automation import body_order
        pieces = [('ring', 90., (5., 5., 1.)), ('core', 20., (5. + 1e-10, 5., 1.)), ('left', 50., (-30., 5., 1.))]
        with patch.object(body_order, 'mass', side_effect=lambda items: items[0][1:]):
            for listed in (pieces, pieces[::-1], pieces[1:] + pieces[:1]):
                self.assertEqual([body[0] for body in body_order.by_place(listed)], ['left', 'core', 'ring'])

    def test_the_plan_names_the_way(self):
        code = "model.prism('B', [(5, 0), (6, 0), (6, 1)], 3)\nmodel.pattern('P', ['B'], count=5, axis='Z', center=(1, 2, 3))\n"
        spec = plan_recipes(run_program(code), {})[-1]
        self.assertEqual((spec['pattern']['center'], spec['pattern']['direction']), ([1, 2, 3], [0, 0, 10]))


if __name__ == '__main__':
    unittest.main()
