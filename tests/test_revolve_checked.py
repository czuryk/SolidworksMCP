"""revolve_checked and the revolved cut (finishing pass, 6.46.0rc21)."""
import math
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from solidworks_mcp.automation import revolve_checked as rc

Y_AXIS = ([0., 0., 0.], [0., 1., 0.])


def rectangle(x0, y0, x1, y1, z=0.):
    """Two triangles of a rectangle in the XY plane (mm), counter-clockwise seen from +Z."""
    a, b, c, d = [x0, y0, z], [x1, y0, z], [x1, y1, z], [x0, y1, z]
    return [[a, b, c], [a, c, d]]


def region(x0, y0, x1, y1):
    triangles = rectangle(x0, y0, x1, y1)
    area, centroid, normal = rc.triangles_moment(triangles)
    return {'area_mm2': area, 'centroid_mm': centroid, 'normal': normal,
            'points': [p for t in triangles for p in t], 'inner_mm': rc.inner_point(triangles)}


class GeometryTests(unittest.TestCase):
    def test_area_centroid_and_normal_of_a_region(self):
        area, centroid, normal = rc.triangles_moment(rectangle(5, 15, 10, 25))
        self.assertAlmostEqual(area, 50.)
        self.assertEqual([round(v, 9) for v in centroid], [7.5, 20., 0.])
        self.assertEqual(normal, [0., 0., 1.])
        self.assertEqual(rc.triangles_moment([]), (0., None, None))

    def test_pappus_gives_the_measured_ring(self):
        # Probe r2: a 5..10 x 10 ring about Y cut exactly pi (10^2 - 5^2) 10 = 2356.1945 mm3.
        self.assertAlmostEqual(rc.pappus([region(5, 15, 10, 25)], Y_AXIS, 360), 2356.1945, places=4)
        self.assertAlmostEqual(rc.pappus([region(25, 15, 30, 25)], Y_AXIS, 90), 8639.3798 / 4, places=3)
        self.assertIsNone(rc.pappus([region(5, 15, 10, 25)], None, 360))

    def test_regions_on_both_sides_of_the_axis_cross_it(self):
        # Probe r7: a centerline across a square splits it into two regions of 50 mm2.
        left, right = region(-5, 15, 0, 25), region(0, 15, 5, 25)
        self.assertEqual(rc.crosses_axis([left, right], Y_AXIS), [0, 1])
        self.assertEqual(rc.crosses_axis([region(-5, 15, 5, 25)], Y_AXIS), [0])
        self.assertEqual(rc.crosses_axis([right, region(6, 15, 8, 25)], Y_AXIS), [])
        self.assertIsNone(rc.pappus([left, right], Y_AXIS, 360))
        # An axis out of the plane of the region says nothing.
        self.assertEqual(rc.crosses_axis([left, right], ([0., 0., 5.], [0., 1., 0.])), [])

    def test_rotation_and_the_probe_points(self):
        turned = rc.rotate([10., 0., 0.], Y_AXIS, math.pi / 2)
        self.assertEqual([round(v, 9) for v in turned], [0., 0., -10.])
        ring = region(5, 15, 10, 25)
        self.assertEqual(len(rc.probe_points(ring, Y_AXIS, 360)), 1)
        both = rc.probe_points(ring, Y_AXIS, 90)
        self.assertEqual(len(both), 2)
        self.assertAlmostEqual(both[0][2], -both[1][2])

    def test_the_inner_point_of_an_l_shape_is_inside_it(self):
        # An L of a 10 x 2 bar and a 2 x 8 bar on it: its centroid (3.22, 3.22) lies outside the L.
        triangles = rectangle(0, 0, 10, 2) + rectangle(0, 2, 2, 10)
        _, centroid, _ = rc.triangles_moment(triangles)
        self.assertAlmostEqual(centroid[0], 116. / 36.)
        point = rc.inner_point(triangles)
        self.assertTrue((0 <= point[0] <= 10 and 0 <= point[1] <= 2) or (0 <= point[0] <= 2 and 0 <= point[1] <= 10))

    def test_the_volume_against_pappus(self):
        self.assertIsNone(rc.volume_problem('boss', False, 8639.3798, 8639.3798))
        self.assertEqual(rc.volume_problem('boss', False, 4000., 8639.3798)['check'], 'volume_pappus')
        # Probe r3: a scoped cut removed 8931.4165 of a 146869 mm3 ring (the rest is outside the block).
        self.assertIsNone(rc.volume_problem('cut', False, -8931.4165, 146869.4565))
        self.assertIsNotNone(rc.volume_problem('cut', False, -150000., 146869.4565))
        self.assertIsNone(rc.volume_problem('boss', True, 12566.3706, 12566.3706))
        self.assertIsNone(rc.volume_problem('cut', False, -10., None))


class Selectable:
    def __init__(self, name, answer=True):
        self.Name, self.answer, self.calls = name, answer, []

    def Select2(self, append, mark):
        self.calls.append((append, getattr(mark, 'Mark', mark)))
        return self.answer


class Manager:
    def __init__(self, made=True):
        self.calls, self.made = [], made

    def FeatureRevolve2(self, *args):
        self.calls.append(args)
        return SimpleNamespace(Name='Revolve1') if self.made else None


class BuildRevolveTests(unittest.TestCase):
    def setUp(self):
        self.manager = Manager()
        self.doc = SimpleNamespace(FeatureManager=self.manager, ClearSelection2=lambda flag: True)
        for item in (patch.object(rc, 'native', side_effect=lambda obj, name: obj),
                     patch.object(rc, 'create_select_data', side_effect=lambda doc, mark: SimpleNamespace(Mark=mark))):
            item.start()
            self.addCleanup(item.stop)

    def test_a_cut_needs_merge_and_a_scope_takes_mark_1(self):
        profile, axis, body = Selectable('Prof'), Selectable('Axis1'), Selectable('Block')
        rc.build_revolve(self.doc, 'cut', profile, axis, 90., [body])
        self.assertEqual((profile.calls, axis.calls, body.calls), ([(False, 0)], [(True, 4)], [(True, 1)]))
        args = self.manager.calls[0]
        self.assertTrue(args[3])                       # IsCut
        self.assertAlmostEqual(args[8], math.pi / 2)   # Dir1Angle
        self.assertEqual(args[17:], (True, True, False))   # Merge, UseFeatScope, UseAutoSelect

    def test_an_unmerged_boss_without_scope_selects_automatically(self):
        rc.build_revolve(self.doc, 'boss', Selectable('Prof'))
        args = self.manager.calls[0]
        self.assertFalse(args[3])
        self.assertEqual(args[17:], (False, False, True))

    def test_a_failed_selection_is_a_lookup_error(self):
        with self.assertRaises(LookupError):
            rc.build_revolve(self.doc, 'boss', Selectable('Prof', answer=False))
        self.assertEqual(self.manager.calls, [])


class World:
    """A part whose solid volume follows the revolve built last."""

    def __init__(self, outcome, names=('Block',), volume=64000.):
        self.outcome, self.names, self.volume = outcome, list(names), volume
        self.built, self.dropped, self.renamed, self.extra, self.deleted = [], [], [], [], []

    def build(self, doc, kind, profile, axis_feature=None, angle=360., scope=(), merge=False, reverse=False):
        self.built.append({'kind': kind, 'axis': axis_feature, 'angle': angle, 'merge': merge,
                           'scope': [getattr(b, 'Name', b) for b in scope]})
        delta = self.outcome(len(self.built), kind)
        if delta is None:
            return None
        self.volume += delta
        if kind == 'boss' and not merge:
            self.extra = ['Revolve1']
        return SimpleNamespace(Name='Revolve1', delta=delta)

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
    def __init__(self, world):
        self.world = world

    def _rename_feature_safe(self, doc, feature, name):
        feature.Name = name
        return name, None

    def _get_solid_bodies(self, doc):
        return []

    def _delete_feature_object(self, doc, feature, name):
        self.world.deleted.append(name)
        if hasattr(feature, 'delta'):
            self.world.volume -= feature.delta
            self.world.extra = []
        return True


class RevolveLoopTests(unittest.TestCase):
    def run_revolve(self, outcome, found=None, spec=None, rays=None, taken=False, **kwargs):
        world = World(outcome)
        automation, doc = Automation(world), SimpleNamespace(ClearSelection2=lambda flag: True)
        rays = rays or {}
        found = [region(5, 15, 10, 25)] if found is None else found
        spec = spec or {'feature': None, 'line': Y_AXIS, 'source': 'centerline', 'created': False}
        stack = [patch.object(rc.helpers, '_context', return_value=(automation, doc)),
                 patch.object(rc, 'sketch_feature', side_effect=lambda target, doc_: SimpleNamespace(Name=target)),
                 patch.object(rc.helpers, 'as_body', side_effect=lambda name, doc=None: SimpleNamespace(Name=name)),
                 patch.object(rc, 'regions', return_value=found),
                 patch.object(rc, 'axis_spec', return_value=spec),
                 patch.object(rc, 'build_revolve', side_effect=world.build),
                 patch.object(rc.ec, 'solid_state', side_effect=world.state),
                 patch.object(rc.body_guard, 'read_states', return_value={}),
                 patch.object(rc.helpers, 'error_code', return_value=(0, False)),
                 patch.object(rc.ec, 'keep_scope_names', return_value=[]),
                 patch.object(rc.ec, 'drop', side_effect=world.drop),
                 patch('solidworks_mcp.automation.sweep_checked.inside', side_effect=lambda points, bodies, doc_:
                       rays.get('after' if world.built else 'before', [True] * len(points))),
                 patch.object(rc.helpers, 'rename_body', side_effect=world.rename),
                 patch('solidworks_mcp.automation.build_helpers.exists', return_value=taken)]
        for item in stack:
            item.start()
            self.addCleanup(item.stop)
        answer = rc.revolve_checked(**{'kind': 'boss', 'sketch': 'Prof', **kwargs})
        return answer, world

    def test_a_ring_of_the_pappus_volume_passes_and_takes_the_name(self):
        answer, world = self.run_revolve(lambda n, kind: 2356.1945, name='Ring')
        self.assertTrue(answer['ok'], answer)
        self.assertEqual((answer['feature'], answer['result_body']), ('Ring', 'Ring'))
        self.assertEqual(world.renamed, [('Revolve1', 'Ring')])
        self.assertEqual(answer['checks'], ['feature_error', 'volume_pappus', 'about_axis', 'guard'])
        self.assertAlmostEqual(answer['expected_volume_mm3'], 2356.1945, places=3)

    def test_a_revolve_of_another_profile_is_deleted_again(self):
        answer, world = self.run_revolve(lambda n, kind: 900.)
        self.assertEqual((answer['ok'], answer['reason'], answer['part_changed']), (False, 'VOLUME_OFF_AXIS', False))
        self.assertEqual((world.dropped, world.volume), (['Revolve1'], 64000.))

    def test_a_cut_that_leaves_the_profile_in_material_is_off_axis(self):
        answer, world = self.run_revolve(lambda n, kind: -2356.1945, kind='cut', scope=['Block'],
                                         rays={'before': [True], 'after': [True]})
        self.assertEqual(answer['reason'], 'OFF_AXIS')
        self.assertEqual(world.built[0]['scope'], ['Block'])

    def test_a_cut_that_misses_its_bodies_says_so(self):
        answer, world = self.run_revolve(lambda n, kind: None if kind == 'cut' else 5000., kind='cut')
        self.assertEqual((answer['reason'], answer['diagnosis']['cause']), ('NO_FEATURE', 'CUT_MISSES_BODIES'))
        self.assertTrue(answer['diagnosis']['revolve_builds_as_body'])
        self.assertEqual((world.deleted, world.volume), (['Revolve1'], 64000.))

    def test_no_axis_and_a_profile_across_the_axis_are_named(self):
        answer, _ = self.run_revolve(lambda n, kind: None, spec={'feature': None, 'line': None,
                                                                 'source': 'centerline', 'created': False,
                                                                 'cause': 'NO_AXIS'})
        self.assertEqual(answer['diagnosis'], {'cause': 'NO_AXIS'})
        answer, _ = self.run_revolve(lambda n, kind: None, found=[region(-5, 15, 0, 25), region(0, 15, 5, 25)])
        self.assertEqual(answer['diagnosis']['cause'], 'PROFILE_CROSSES_AXIS')
        self.assertIsNone(answer['expected_volume_mm3'])

    def test_an_axis_made_for_a_failed_revolve_is_deleted_again(self):
        axis = SimpleNamespace(Name='Cut_Axis')
        answer, world = self.run_revolve(lambda n, kind: 900., spec={'feature': axis, 'line': Y_AXIS,
                                                                     'source': 'line', 'created': True})
        self.assertFalse(answer['ok'])
        self.assertEqual(world.deleted, ['Cut_Axis'])
        self.assertIs(world.built[0]['axis'], axis)

    def test_arguments_are_checked_first(self):
        with self.assertRaises(ValueError):
            rc.revolve_checked('slot', 'Prof')
        with self.assertRaises(ValueError):
            rc.revolve_checked('boss', 'Prof', angle=400)
        with self.assertRaises(ValueError):
            rc.revolve_checked('cut', 'Prof', merge=True)
        answer, world = self.run_revolve(lambda n, kind: 1., taken=True, name='Ring')
        self.assertEqual((answer['reason'], world.built), ('NAME_TAKEN', []))


class NamespaceTests(unittest.TestCase):
    def test_the_helper_is_in_the_namespace_and_the_reference(self):
        from solidworks_mcp import server
        from solidworks_mcp.automation.shape_service import API
        self.assertIn('revolve_checked', server._namespace_names())
        self.assertIn('revolve_checked(', API['python_build'])

    def test_the_command_takes_cut(self):
        import inspect
        from solidworks_mcp import server
        self.assertIn('cut', server._full_tool('revolve_boss').inputSchema['properties'])
        self.assertIn('cut', inspect.signature(server.sw_automation.revolve_boss).parameters)


if __name__ == '__main__':
    unittest.main()
