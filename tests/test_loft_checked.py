"""loft_checked (F4 p. 5), curve features as sweep paths and the own name of a new extruded body (6.46.0rc31)."""

import math
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from solidworks_mcp.automation import extrude_checked as ec
from solidworks_mcp.automation import loft_checked as lc
from solidworks_mcp.automation import sweep_checked as sc

from test_extrude_checked import FakeAutomation, World


def section(name, area, y, normal=(0., 1., 0.), regions=1):
    return {'name': name, 'regions': regions, 'area_mm2': area, 'normal': list(normal), 'origin': [0., y, 0.]}


class EstimateTests(unittest.TestCase):
    def test_the_frustum_of_two_circles_is_exact(self):
        # Circle R10 to R5 over 20 mm: SolidWorks read 3664.9303 mm3 (probe l1).
        estimate, why = lc.sections_estimate([section('A', math.pi * 100, 0), section('B', math.pi * 25, 20)])
        self.assertIsNone(why)
        self.assertAlmostEqual(estimate, 3665.1914, places=3)

    def test_three_sections_add_their_frustums(self):
        estimate, _ = lc.sections_estimate([section('A', 400., 0), section('B', 400., 20), section('C', 100., 40)])
        self.assertAlmostEqual(estimate, 8000. + lc.frustum(400., 100., 20.), places=6)

    def test_no_estimate_without_parallel_planes_one_region_or_height(self):
        tilted = section('B', 100., 20, normal=(0., 0.8, 0.6))
        self.assertIn('not parallel', lc.sections_estimate([section('A', 100., 0), tilted])[1])
        self.assertIn('one closed region', lc.sections_estimate([section('A', None, 0), section('B', 100., 20)])[1])
        self.assertIn('one plane', lc.sections_estimate([section('A', 100., 5), section('B', 100., 5)])[1])
        three_d = {'name': 'S3', 'regions': 1, 'area_mm2': 100., 'normal': None, 'origin': None}
        self.assertIn('3D sketch', lc.sections_estimate([section('A', 100., 0), three_d])[1])

    def test_a_twisted_loft_is_named_and_an_untwisted_one_passes(self):
        # A square to itself turned 45 degrees read 0.9024 of the frustum, a square to a circle 1.0033.
        problem = lc.volume_problem('boss', False, 7218.9514, 8000.)
        self.assertEqual((problem['check'], problem['ratio']), ('volume_sections', 0.9024))
        self.assertIsNone(lc.volume_problem('boss', False, 4854.4456, 4838.612))
        self.assertIsNone(lc.volume_problem('boss', False, 7218.9514, 8000., tolerance=0.15))

    def test_a_cut_and_a_merged_boss_are_not_bounded_by_the_frustum(self):
        # The review of 6.46.0rc31: the frustum is no upper bound (a loft between dissimilar sections is larger) and
        # no lower bound of what a cut removes (part of the loft may lie outside the body).
        self.assertIsNone(lc.volume_problem('cut', False, -1000., 2345.7))
        self.assertIsNone(lc.volume_problem('cut', False, -3000., 2345.7))
        self.assertIsNone(lc.volume_problem('boss', True, 10., 2345.7))
        self.assertIsNone(lc.volume_problem('boss', True, 9000., 2345.7))
        self.assertIsNone(lc.volume_problem('boss', False, 10., None))


class ArgumentTests(unittest.TestCase):
    def test_kind_profiles_and_tolerance_are_checked_first(self):
        for kwargs in ({'kind': 'skin', 'profiles': ['A', 'B']}, {'kind': 'boss', 'profiles': ['A']},
                       {'kind': 'boss', 'profiles': 'AB'}, {'kind': 'boss', 'profiles': ['A', 'B'],
                                                            'volume_tolerance': 1.5},
                       {'kind': 'cut', 'profiles': ['A', 'B'], 'merge': True}):
            with self.assertRaises(ValueError, msg=kwargs):
                lc.loft_checked(**kwargs)


class Manager:
    def __init__(self):
        self.calls = []

    def InsertProtrusionBlend2(self, *args):
        self.calls.append(('boss', args))
        return SimpleNamespace(Name='Loft1')

    def InsertCutBlend(self, *args):
        self.calls.append(('cut', args))
        return SimpleNamespace(Name='Cut-Loft1')


class Selectable(SimpleNamespace):
    def Select2(self, append, mark):
        self.selected.append((self.Name, append, getattr(mark, 'Mark', mark)))
        return True


class BuildTests(unittest.TestCase):
    def build(self, kind, merge=False, scope=False, guides=False):
        selected, manager = [], Manager()
        doc = SimpleNamespace(ClearSelection2=lambda flag: True, FeatureManager=manager)
        profiles = [Selectable(Name='A', selected=selected), Selectable(Name='B', selected=selected)]
        guide_items = [Selectable(Name='G', selected=selected)] if guides else []
        bodies = [Selectable(Name='Block', selected=selected)] if scope else []
        with patch.object(lc, 'native', side_effect=lambda obj, name: obj), \
                patch.object(lc, 'create_select_data', side_effect=lambda doc_, mark: SimpleNamespace(Mark=mark)):
            feature = lc.build_loft(doc, kind, profiles, guide_items, bodies, merge)
        return feature, selected, manager.calls

    def test_profiles_go_in_order_with_mark_1_then_guides_and_scope(self):
        _, selected, calls = self.build('cut', scope=True, guides=True)
        self.assertEqual(selected, [('A', False, 1), ('B', True, 1), ('G', True, 2), ('Block', True, 8)])
        kind, args = calls[0]
        self.assertEqual((kind, len(args), args[-2:]), ('cut', 12, (True, False)))

    def test_an_unmerged_boss_and_a_scopeless_cut_use_the_probed_flags(self):
        _, _, calls = self.build('boss')
        kind, args = calls[0]
        # (... Merge, UseFeatScope, UseAutoSelect, GuideCurveInfluence) as in probe l1.
        self.assertEqual((kind, len(args), args[-4:]), ('boss', 18, (False, False, False, 0)))
        _, _, calls = self.build('cut')
        self.assertEqual(calls[0][1][-2:], (False, True))
        _, _, calls = self.build('boss', merge=True, scope=True)
        self.assertEqual(calls[0][1][-4:], (True, True, False, 0))


class FakeCurve:
    """A straight edge from (0, 0, 0) to (length mm, 0, 0) with parameters 0..1."""

    def __init__(self, length_mm):
        self.length = length_mm / 1000.

    def Evaluate2(self, t, order):
        return (self.length * t, 0., 0., self.length, 0., 0., 0., 0., 0.)

    def GetLength3(self, t0, t1):
        return self.length * (t1 - t0)


class FakeEdge:
    def __init__(self, length_mm):
        self.curve = FakeCurve(length_mm)

    def GetCurve(self):
        return self.curve

    def GetCurveParams3(self):
        return SimpleNamespace(UMinValue=0., UMaxValue=1.)

    def Evaluate2(self, t, derivatives):
        # 6.46.0rc47: the path of a curve feature is read along its edges (IEdge.Evaluate2), not their ICurve.
        return self.curve.Evaluate2(t, derivatives)


class CurvePathTests(unittest.TestCase):
    def feature(self, kind, edges):
        curve = SimpleNamespace(GetSegments=lambda: edges)
        return SimpleNamespace(Name='Helix/Spiral1', GetTypeName2=kind, GetSpecificFeature2=curve)

    def test_a_curve_feature_is_a_path_with_its_edge_length(self):
        item = self.feature('Helix', [FakeEdge(30.)])
        with patch.object(sc, 'native', side_effect=lambda obj, name: obj), \
                patch.object(sc.helpers, 'cast', side_effect=lambda obj, name: obj), \
                patch.object(sc.helpers, 'as_feature', side_effect=lambda target, doc=None: target):
            self.assertIs(sc.path_feature(item, None), item)
            geometry = sc.path_geometry(item)
        self.assertEqual((geometry['length_mm'], geometry['segments'], geometry['curve']), (30., 1, 'Helix'))
        self.assertEqual(geometry['points'][0], [0., 0., 0.])
        self.assertAlmostEqual(geometry['points'][-1][0], 30.)
        self.assertTrue(all(math.isinf(radius) for radius in geometry['radii']))

    def test_a_feature_without_edges_is_no_path(self):
        item = SimpleNamespace(Name='Fillet1', GetTypeName2='Fillet', GetSpecificFeature2=None)
        with patch.object(sc, 'native', side_effect=lambda obj, name: obj), \
                patch.object(sc.helpers, 'as_feature', side_effect=lambda target, doc=None: target):
            with self.assertRaises(ValueError) as caught:
                sc.path_feature(item, None)
        self.assertIn('curve feature', str(caught.exception))


class ExtrudeOwnNameTests(unittest.TestCase):
    def test_the_new_body_of_a_named_boss_gets_the_name_as_its_own(self):
        world = World(lambda flags: {'delta': 100.0, 'probes': []})
        built = world.build

        def build(*args):
            feature = built(*args)
            if feature is not None:
                world.names.append(feature.Name)          # the new body is called after its feature
            return feature

        renamed = []

        def rename_body(body, new_name, doc=None):
            renamed.append((body, new_name))
            world.names = [new_name if item == body else item for item in world.names]
            return {'name': new_name, 'pinned': True}

        automation = FakeAutomation(world)
        doc = SimpleNamespace(ClearSelection2=lambda flag: True)
        with patch.object(ec.helpers, '_context', return_value=(automation, doc)), \
                patch.object(ec.helpers, 'as_feature', side_effect=lambda item, doc=None: SimpleNamespace(Name=item)), \
                patch.object(ec.helpers, 'error_code', side_effect=lambda feature, doc=None: (feature.code, False)), \
                patch.object(ec.helpers, 'rename_body', side_effect=rename_body), \
                patch.object(ec, 'sketch_normal', return_value=[0, 1, 0]), \
                patch.object(ec, 'build', side_effect=build), \
                patch.object(ec, 'solid_state', side_effect=world.state), \
                patch.object(ec, 'measure', side_effect=world.measure), \
                patch.object(ec, 'body_states', side_effect=world.facts), \
                patch.object(ec, 'keep_scope_names', return_value=[]):
            answer = ec.extrude_checked('boss', 'SK', end='blind', depth=5, toward=[0, 1, 0], name='Blk')
        self.assertTrue(answer['ok'], answer)
        self.assertEqual(renamed, [('Feature1', 'Blk')])
        self.assertEqual((answer['result_body'], answer['feature']), ('Blk', 'Blk'))


if __name__ == '__main__':
    unittest.main()
