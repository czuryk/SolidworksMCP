"""Curves by formula drawn without solving the sketch after each of them, what they cost SolidWorks, and the names of many
bodies read in one call each (6.46.0rc68, found while the limit of 1024 components was tried)."""

import json
import math
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from solidworks_mcp import curve_costs
from solidworks_mcp.automation import com_lists, formula_curves, shape_working_view
from solidworks_mcp.shape_program import ProgramError

H = '"D1@ShapeParameters"'


class Manager:
    """ISketchManager: what was switched when, and the curves it was asked for."""
    def __init__(self, auto=True, refuse=None):
        self.__dict__.update(log=[], drawn=[], refuse=refuse, AutoSolve=auto, AddToDB=False)
        self.log.clear()

    def __setattr__(self, name, value):
        self.log.append((name, value))
        self.__dict__[name] = value

    def CreateEquationSpline2(self, *arguments):
        self.drawn.append((arguments, self.AutoSolve, self.AddToDB))
        return None if self.refuse == len(self.drawn) else SimpleNamespace(ConstructionGeometry=True, at=len(self.drawn))


class App:
    def __init__(self):
        self.relations, self.log = True, []

    def GetUserPreferenceToggle(self, _option):
        return self.relations

    def SetUserPreferenceToggle(self, _option, value):
        self.relations = value
        self.log.append(value)


class Compiler:
    def __init__(self, manager):
        self.a, self.doc = SimpleNamespace(app=App()), SimpleNamespace(SketchManager=manager)

    @staticmethod
    def require(found, message, code='NATIVE_RECIPE_FAILED', **_details):
        if not found:
            raise ProgramError(code, message)


def sketch(count, mode='3d', y=H):
    """A polygon of `count` sides whose places follow y."""
    at = [(20 * math.cos(2 * math.pi * i / count), 20 * math.sin(2 * math.pi * i / count)) for i in range(count)]
    return {'name': 'Arm_Profile', 'mode': mode, 'curves': [
        {'xyz': [f'({b[0] - a[0]:.6f}*t+{a[0]:.6f})', f'({b[1] - a[1]:.6f}*t+{a[1]:.6f})+{y}', '1'], 'range': [0., 1.]}
        for a, b in zip(at, at[1:] + at[:1])]}


class Drawing(unittest.TestCase):
    def draw(self, spec, **options):
        manager = Manager(**options)
        compiler = Compiler(manager)
        with patch.object(formula_curves, 'typed', lambda item, _interface: item), \
                patch.object(formula_curves, 'resolve_solidworks_constant', lambda _name: 11):
            try:
                return formula_curves.draw(compiler, spec), manager, compiler.a.app
            except ProgramError as exc:
                return exc, manager, compiler.a.app

    def test_the_sketch_is_solved_once_after_all_curves(self):
        made, manager, app = self.draw(sketch(5))
        self.assertEqual([segment.at for segment in made], [1, 2, 3, 4, 5])
        self.assertEqual([state[1:] for state in manager.drawn], [(False, True)] * 5)
        self.assertEqual([entry for entry in manager.log if entry[0] == 'AutoSolve'], [('AutoSolve', False), ('AutoSolve', True)])
        self.assertEqual(manager.log[-1], ('AutoSolve', True))          # after the relations and AddToDB are back
        self.assertEqual((manager.AddToDB, app.log), (False, [False, True]))
        self.assertFalse(any(segment.ConstructionGeometry for segment in made))

    def test_one_curve_needs_no_switch(self):
        made, manager, _app = self.draw({**sketch(5), 'curves': sketch(5)['curves'][:1]})
        self.assertEqual((len(made), [entry for entry in manager.log if entry[0] == 'AutoSolve']), (1, []))

    def test_no_curve_touches_nothing(self):
        made, manager, app = self.draw({'name': 'Axis', 'mode': '2d', 'curves': []})
        self.assertEqual((made, manager.log, app.log), ([], [], []))

    def test_a_refused_curve_leaves_every_switch_as_it_was(self):
        found, manager, app = self.draw(sketch(5), refuse=3)
        self.assertIsInstance(found, ProgramError)
        self.assertEqual((manager.AutoSolve, manager.AddToDB, app.relations, len(manager.drawn)), (True, False, True, 3))

    def test_a_sketch_that_is_not_solved_stays_so(self):
        _made, manager, _app = self.draw(sketch(5), auto=False)
        self.assertEqual([entry for entry in manager.log if entry[0] == 'AutoSolve'], [])
        self.assertFalse(manager.AutoSolve)

    def test_a_solidworks_without_the_switch_draws_as_before(self):
        class Old(Manager):
            def __getattribute__(self, name):
                if name == 'AutoSolve':
                    raise AttributeError(name)
                return super().__getattribute__(name)
        with formula_curves.solving_off(Old()):
            pass

    def test_a_lost_solidworks_is_not_hidden(self):
        class Gone(Manager):
            def __getattribute__(self, name):
                if name == 'AutoSolve':
                    raise OSError('gone')
                return super().__getattribute__(name)
        with patch.object(formula_curves, 'is_rpc_disconnect', lambda exc: isinstance(exc, OSError)), \
                self.assertRaises(OSError):
            with formula_curves.solving_off(Gone()):
                pass

    def test_a_flat_sketch_has_no_third_expression(self):
        _made, manager, _app = self.draw({**sketch(4, mode='2d'), 'curves': [
            {**curve, 'xyz': curve['xyz'][:2]} for curve in sketch(4)['curves']]})
        self.assertEqual({state[0][2] for state in manager.drawn}, {''})
        self.assertEqual(manager.drawn[0][0][3:], ('0.0', '1.0', False, 0, 0, 0, True, True))

    def test_the_compiler_draws_through_it(self):
        text = (ROOT / 'solidworks_mcp/automation/shape_parametric.py').read_text(encoding='utf-8')
        self.assertIn('objects=formula_curves.draw(self,spec)', text)
        self.assertNotIn('CreateEquationSpline2', text)


class Costs(unittest.TestCase):
    def test_the_measured_outlines(self):
        for count, measured in ((4, 25), (8, 69), (16, 212), (26, 498)):
            curves, megabytes = curve_costs.sketch_cost(sketch(count))
            self.assertEqual(curves, count)
            self.assertLess(abs(megabytes / measured - 1), .02, (count, megabytes))

    def test_what_follows_no_parameter_costs_nothing(self):
        self.assertEqual(curve_costs.sketch_cost(sketch(26, y='5')), (0, 0.))
        self.assertEqual(curve_costs.sketch_cost({'name': 'Path', 'mode': '3d', 'curves': []}), (0, 0.))

    def test_a_curve_counts_from_where_it_is_drawn(self):
        late, early = sketch(8, y='5'), sketch(8, y='5')
        late['curves'][7] = early['curves'][0] = sketch(8)['curves'][0]
        self.assertLess(curve_costs.sketch_cost(late)[1], curve_costs.sketch_cost(early)[1])

    def test_the_warning_names_the_costliest_components(self):
        specs = [{'id': f'Arm{i}', 'sketches': [sketch(40)]} for i in range(6)] + [{'id': 'Rib', 'sketches': [sketch(4)]}]
        found = curve_costs.curves_warning(specs)
        self.assertEqual((found['code'], found['curves'], found['sketches']), ('SOLIDWORKS_MEMORY_FORECAST', 244, 7))
        self.assertEqual(found['components'], [f'Arm{i}' for i in range(5)])
        self.assertEqual([(item['component'], item['curves']) for item in found['costliest']], [(f'Arm{i}', 40) for i in range(5)])
        self.assertGreater(found['memory_gb'], curve_costs.WARN_GB)
        self.assertIn('model.place', found['action'])
        json.dumps(found)
        self.assertIsNone(curve_costs.curves_warning(specs[:2]))
        self.assertIsNone(curve_costs.curves_warning([]))

    def test_analyze_says_it_before_anything_is_built(self):
        from solidworks_mcp.server import sw_automation
        code = ('S=model.parameter("S",5)\n'
                'points=[(20*cos(2*pi*i/40),20*sin(2*pi*i/40)) for i in range(40)]\n'
                'for k in range({}):\n'
                ' model.prism("Arm"+str(k),points,3,center=(50*k,0,S))\n')
        for arms, wanted in ((8, True), (2, False)):
            answer = sw_automation.execute_model_code(mode='analyze', code=code.format(arms))
            self.assertTrue(answer['success'], answer.get('message'))
            codes = [item['code'] for item in answer['data']['warnings']]
            self.assertEqual('SOLIDWORKS_MEMORY_FORECAST' in codes, wanted, codes)


class Names(unittest.TestCase):
    """A build asks for the names of all bodies before and after every component."""
    class Body:
        def __init__(self, name):
            self.Name, self.Visible = name, True

        def GetBodyBox(self):
            return [0, 0, 0, 1, 1, 1]

    def automation(self):
        from solidworks_mcp.automation.advanced_features import AdvancedFeatureOperations
        from solidworks_mcp.automation.high_level import HighLevelOperations

        class One(HighLevelOperations, AdvancedFeatureOperations):
            def _require_part(self):
                return 'doc', None

            def _get_solid_bodies(self, _doc, include_hidden=True):
                raise AssertionError('the slow list was read')

            def _result(self, success, message, *_rest):
                return {'success': success, 'message': message}

            def _error(self, name, message, **details):
                return {'success': False, 'error_name': name, 'message': message, **details}
        return One()

    def test_names_come_from_the_typed_bodies(self):
        bodies = [self.Body(name) for name in ('A', 'B', 'Boss-Extrude1')]
        with patch.object(com_lists, 'solid_bodies', lambda *_a, **_k: bodies):
            automation = self.automation()
            self.assertEqual(automation._body_names('doc'), ['A', 'B', 'Boss-Extrude1'])
            self.assertTrue(automation._rename_new_body(['A', 'B'], 'C')['success'])
            self.assertEqual([body.Name for body in bodies], ['A', 'B', 'C'])
            self.assertEqual(automation._rename_new_body(['A'], 'D')['error_name'], 'UNEXPECTED_BODY_MERGE')

    def test_the_working_view_reads_them_too(self):
        bodies = [self.Body(name) for name in ('A', 'B')]
        with patch.object(com_lists, 'solid_bodies', lambda *_a, **_k: bodies), \
                patch.object(shape_working_view, 'frame_bounds', lambda *_a: {'verified': True}):
            self.assertEqual(shape_working_view.focus_bodies(self.automation(), 'doc', ['B'])['bodies'], ['B'])


if __name__ == '__main__':
    unittest.main()
