"""Fixes of the two code reviews of 6.46.0rc21-rc34 (13.12.2026): one test class per finding (A1-A13, B1-B14)."""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from solidworks_mcp.automation import extrude_checked as ec
from solidworks_mcp.automation import loft_checked as lc
from solidworks_mcp.automation import script_helpers as sh
from solidworks_mcp.automation import sweep_checked as sc

from test_extrude_checked import FakeAutomation, World


# ---------------------------------------------------------------------------------------------
# 6.46.0rc35: loft_checked, the names of new bodies, rename_body, the reference curve of a sweep path
# ---------------------------------------------------------------------------------------------

def section(name, area, y, regions=1):
    return {'name': name, 'regions': regions, 'area_mm2': area, 'normal': [0., 1., 0.], 'origin': [0., y, 0.]}


class LoftWorld:
    """A part for loft_checked: the solid volume, the body names and the kernel fault counts of every body."""

    def __init__(self, delta, names=('Block',), faults=None, faults_after=None):
        self.delta, self.names, self.volume = delta, list(names), 1000.
        self.faults = dict(faults or {})
        self.faults_after = faults_after or {}
        self.built, self.dropped, self.renamed, self.refuse = [], [], [], ()

    def state(self, automation, doc):
        return {'names': list(self.names), 'volume_mm3': self.volume}

    def build(self, doc, kind, items, guides=(), scope=(), merge=False, closed=False):
        self.built.append(kind)
        self.volume += self.delta
        if kind == 'boss' and not merge:
            self.names.append('Loft1')
        self.faults.update(self.faults_after)
        return SimpleNamespace(Name='Loft1')

    def counts(self, automation, doc, names):
        return {name: self.faults.get(name, 0) for name in names if name in self.names}

    def drop(self, automation, doc, feature, before):
        self.dropped.append(feature.Name)
        self.volume -= self.delta
        self.names = [name for name in self.names if name != 'Loft1']
        return True

    def rename(self, body, name, doc=None):
        self.renamed.append((body, name))
        if name in self.refuse:
            return {'name': body, 'previous': body, 'requested': name, 'refused': True, 'reason': 'reserved'}
        self.names = [name if item == body else item for item in self.names]
        return {'name': name, 'previous': body, 'requested': name, 'refused': False}


class FollowingAutomation:
    """_rename_feature_safe as on SW2026: a body still called after its feature follows the feature's new name."""

    def __init__(self, world):
        self.world = world

    def _rename_feature_safe(self, doc, feature, name):
        old = feature.Name
        feature.Name = name
        self.world.names = [name if item == old else item for item in self.world.names]
        return name, None


def run_loft(world, sections, **kwargs):
    automation, doc = FollowingAutomation(world), SimpleNamespace(ClearSelection2=lambda flag: True)
    by_name = {item['name']: item for item in sections}
    stack = [patch.object(lc.helpers, '_context', return_value=(automation, doc)),
             patch.object(lc, 'profile_feature', side_effect=lambda target, doc_: SimpleNamespace(Name=target)),
             patch.object(lc, 'section_facts', side_effect=lambda item: dict(by_name[item.Name])),
             patch.object(lc.helpers, 'as_body', side_effect=lambda name, doc_=None: SimpleNamespace(Name=name)),
             patch.object(lc.ec, 'solid_state', side_effect=world.state),
             patch.object(lc.body_guard, 'read_states', return_value={}),
             patch.object(lc.ec, 'guard_check', return_value=[]),
             patch.object(lc, 'build_loft', side_effect=world.build),
             patch.object(lc, '_bodies', return_value=[]),
             patch.object(lc.helpers, 'error_code', return_value=(0, False)),
             patch.object(lc, 'fault_counts', side_effect=world.counts),
             patch.object(lc.helpers, 'body_faults', return_value=[{'code_name': 'swFaceBadLoops'}]),
             patch.object(lc.ec, 'drop', side_effect=world.drop),
             patch.object(lc.ec, 'keep_scope_names', return_value=[]),
             patch.object(lc.helpers, 'rename_body', side_effect=world.rename),
             patch('solidworks_mcp.automation.build_helpers.exists', return_value=False)]
    for item in stack:
        item.start()
    try:
        return lc.loft_checked(**{'kind': 'boss', 'profiles': [item['name'] for item in sections], **kwargs})
    finally:
        for item in reversed(stack):
            item.stop()


class A1LoftFrustumIsALowerBoundTests(unittest.TestCase):
    """A1: the frustum is exact for similar sections and a lower bound for dissimilar ones (probe p1: a rectangle
    40 x 10 to a square 10 x 10 over 20 mm, 5000 mm3 against 4666.7)."""

    def test_a_loft_between_dissimilar_sections_passes(self):
        expected = lc.frustum(400., 100., 20.)
        self.assertAlmostEqual(expected, 4666.6667, places=3)
        self.assertIsNone(lc.volume_problem('boss', False, 5000., expected))
        world = LoftWorld(5000.)
        answer = run_loft(world, [section('RECT', 400., 0), section('SQ', 100., 20)])
        self.assertTrue(answer['ok'], answer)
        self.assertEqual(answer['measured']['ratio'], 1.0714)
        self.assertIn('volume_sections', answer['checks'])

    def test_a_twisted_loft_is_still_refused_from_below(self):
        problem = lc.volume_problem('boss', False, 7218.9514, 8000.)
        self.assertEqual((problem['check'], problem['ratio'], problem['min_mm3']), ('volume_sections', 0.9024, 7600.))
        self.assertIn('at least', problem['note'])

    def test_a_cut_is_not_checked_against_the_frustum(self):
        world = LoftWorld(-5000.)
        answer = run_loft(world, [section('RECT', 400., 0), section('SQ', 100., 20)], kind='cut', scope=['Block'])
        self.assertTrue(answer['ok'], answer)
        self.assertNotIn('volume_sections', answer['checks'])
        self.assertEqual(answer['measured']['ratio'], 1.0714)


class A2LoftKernelFaultsBeforeTests(unittest.TestCase):
    """A2: a body with old kernel faults no longer fails every loft; only faults the loft added count."""

    def test_old_faults_of_the_cut_body_pass(self):
        world = LoftWorld(-500., faults={'Block': 2})
        answer = run_loft(world, [section('A', 100., 0), section('B', 100., 20)], kind='cut', scope=['Block'])
        self.assertTrue(answer['ok'], answer)

    def test_faults_the_cut_added_are_refused(self):
        world = LoftWorld(-500., faults={'Block': 2}, faults_after={'Block': 3})
        answer = run_loft(world, [section('A', 100., 0), section('B', 100., 20)], kind='cut', scope=['Block'])
        self.assertEqual((answer['ok'], answer['reason'], answer['part_changed']), (False, 'KERNEL_FAULTS', False))
        self.assertEqual(answer['problems'][0]['bodies'],
                         [{'body': 'Block', 'faults': 3, 'before': 2, 'first': 'swFaceBadLoops'}])

    def test_new_faults_against_the_body_of_the_same_or_of_a_gone_name(self):
        self.assertEqual(lc.new_faults({'A': 2}, {'A': 2}, ['A'], ['A']), [])
        self.assertEqual(lc.new_faults({}, {'Loft1': 1}, ['A'], ['A', 'Loft1']),
                         [{'body': 'Loft1', 'faults': 1, 'before': 0}])
        # A body called after its feature took the name of the cut: compared with the body that is gone.
        self.assertEqual(lc.new_faults({'Boss1': 2}, {'Cut-Loft1': 2}, ['Boss1'], ['Cut-Loft1']), [])
        self.assertEqual(lc.new_faults({'A': None}, {'A': 1}, ['A'], ['A']), [{'body': 'A', 'faults': 1, 'before': 0}])


class Contour:
    def __init__(self, closed=True):
        self.IsClosed, self.selected = closed, []

    def Select2(self, append, data):
        self.selected.append((append, getattr(data, 'Mark', data)))
        return True


class A8LoftThreeDProfileTests(unittest.TestCase):
    """A8: a 3D sketch has no region; SolidWorks lofts through its one closed contour (probe p1)."""

    def sketch_item(self, contours):
        sketch = SimpleNamespace(GetSketchContours=lambda: contours, GetSketchRegions=lambda: [])
        return SimpleNamespace(Name='S3D', GetTypeName2='3DProfileFeature', GetSpecificFeature2=sketch,
                               Select2=lambda append, mark: True)

    def test_the_closed_contours_are_its_regions(self):
        item = self.sketch_item([Contour(), Contour(False)])
        with patch.object(lc, 'native', side_effect=lambda obj, name: obj):
            facts = lc.section_facts(item)
        self.assertEqual((facts['regions'], facts['contours'], facts['area_mm2'], facts['sketch_3d']),
                         (1, 2, None, True))
        self.assertIn('3D sketch', lc.sections_estimate([section('A', 100., 0), facts])[1])

    def test_the_contour_is_selected_with_mark_1(self):
        contour = Contour()
        item = self.sketch_item([contour])
        with patch.object(lc, 'native', side_effect=lambda obj, name: obj), \
                patch.object(lc, 'create_select_data', side_effect=lambda doc, mark: SimpleNamespace(Mark=mark)):
            self.assertTrue(lc.select_profile(None, item, True))
        self.assertEqual(contour.selected, [(True, 1)])

    def test_a_3d_sketch_of_two_closed_contours_is_refused_first(self):
        world = LoftWorld(500.)
        three = {'name': 'S3D', 'regions': 2, 'area_mm2': None, 'sketch_3d': True, 'contours': 2}
        answer = run_loft(world, [section('A', 100., 0), three])
        self.assertEqual((answer['reason'], answer['profiles'], answer['part_changed']),
                         ('PROFILE_SEVERAL_CONTOURS', ['S3D'], False))
        self.assertEqual(world.built, [])

    def test_a_3d_profile_lofts_without_an_estimate(self):
        world = LoftWorld(500.)
        three = {'name': 'S3D', 'regions': 1, 'area_mm2': None, 'sketch_3d': True, 'contours': 1}
        answer = run_loft(world, [section('A', 100., 0), three])
        self.assertTrue(answer['ok'], answer)
        self.assertEqual((answer['expected_volume_mm3'], answer['estimate_skipped']),
                         (None, 'a 3D sketch profile has no plane'))


class A5BodyRenameTests(unittest.TestCase):
    """A5: a refused own name is reported (body_rename) and the new body read after the feature took its name."""

    def test_a_loft_body_that_refuses_the_name_follows_its_feature(self):
        world = LoftWorld(4666.6667)
        world.refuse = ('Cone',)
        answer = run_loft(world, [section('A', 400., 0), section('B', 100., 20)], name='Cone')
        self.assertTrue(answer['ok'], answer)
        self.assertEqual((answer['feature'], answer['result_body']), ('Cone', 'Cone'))
        self.assertEqual(answer['body_rename']['refused'], True)

    def test_a_loft_body_that_takes_the_name_has_no_body_rename(self):
        world = LoftWorld(4666.6667)
        answer = run_loft(world, [section('A', 400., 0), section('B', 100., 20)], name='Cone')
        self.assertEqual((answer['result_body'], 'body_rename' in answer), ('Cone', False))

    def extrude(self, refuse=(), **kwargs):
        world = World(lambda flags: {'delta': 100.0, 'probes': []})
        built = world.build

        def build(*args):
            feature = built(*args)
            if feature is not None:
                world.names.append(feature.Name)
            return feature

        def rename_body(body, new_name, doc=None):
            if new_name in refuse:
                return {'name': body, 'previous': body, 'requested': new_name, 'refused': True, 'reason': 'reserved'}
            world.names = [new_name if item == body else item for item in world.names]
            return {'name': new_name, 'refused': False}

        class Following(FakeAutomation):
            def _rename_feature_safe(self, doc, feature, name):
                old = feature.Name
                feature.Name = name
                world.names = [name if item == old else item for item in world.names]
                return name, None

        doc = SimpleNamespace(ClearSelection2=lambda flag: True)
        with patch.object(ec.helpers, '_context', return_value=(Following(world), doc)), \
                patch.object(ec.helpers, 'as_feature', side_effect=lambda item, doc=None: SimpleNamespace(Name=item)), \
                patch.object(ec.helpers, 'error_code', side_effect=lambda feature, doc=None: (feature.code, False)), \
                patch.object(ec.helpers, 'rename_body', side_effect=rename_body), \
                patch.object(ec, 'sketch_normal', return_value=[0, 1, 0]), \
                patch.object(ec, 'build', side_effect=build), \
                patch.object(ec, 'solid_state', side_effect=world.state), \
                patch.object(ec, 'measure', side_effect=world.measure), \
                patch.object(ec, 'body_states', side_effect=world.facts), \
                patch.object(ec, 'keep_scope_names', return_value=[]):
            return ec.extrude_checked('boss', 'SK', end='blind', depth=5, toward=[0, 1, 0], name='Blk', **kwargs)

    def test_an_extruded_body_that_refuses_the_name_is_reported(self):
        answer = self.extrude(refuse=('Blk',))
        self.assertTrue(answer['ok'], answer)
        self.assertEqual((answer['feature'], answer['result_body'], answer['body_rename']['refused']),
                         ('Blk', 'Blk', True))
        self.assertNotIn('body_rename', self.extrude())

    def test_the_fallback_kept_gives_its_body_the_name(self):
        world = World(lambda flags: None)
        renamed = []

        def build(automation, doc, kind, sketch_name, spec, flags, angle, scope, merge):
            world.names.append('Boss-Extrude1')
            world.volume += 50.
            return SimpleNamespace(Name='Boss-Extrude1', code=0, delta=50.)

        def rename_body(body, new_name, doc=None):
            renamed.append((body, new_name))
            world.names = [new_name if item == body else item for item in world.names]
            return {'name': new_name, 'refused': False}

        automation, doc = FakeAutomation(world), SimpleNamespace(ClearSelection2=lambda flag: True)
        spec = {'type': 'up_to_body', 'body': 'Target'}
        coverage = {'samples': 4, 'hit_share': 1.0, 'miss_at': [], 'min_gap_mm': 4.0, 'max_gap_mm': 5.0}
        with patch.object(ec.helpers, 'as_body', side_effect=lambda item, doc=None: SimpleNamespace(Name=item)), \
                patch.object(ec, 'target_coverage', return_value=coverage), \
                patch.object(ec, '_profile_samples', return_value=[]), \
                patch.object(ec, 'edge_segments', return_value=[]), \
                patch.object(ec, 'build', side_effect=build), \
                patch.object(ec.helpers, 'error_code', return_value=(0, False)), \
                patch.object(ec.helpers, 'rename_body', side_effect=rename_body), \
                patch.object(ec, 'solid_state', side_effect=world.state):
            diagnosis = ec._diagnose_no_feature(automation, doc, 'boss', 'SK', spec, [], False, [0, 1, 0], None,
                                                world.state(None, None), 'use', 'Post')
        self.assertEqual(renamed, [('Boss-Extrude1', 'Post')])
        self.assertEqual((diagnosis['fallback_feature'], diagnosis['fallback_body']), ('Post', 'Post'))


class A4RenameBodyPinTests(unittest.TestCase):
    """A4: a pinned name SolidWorks does not take back leaves the temporary one: part_changed and the name now."""

    def run_rename(self, body, name, refused):
        written = []

        def set_name(target, requested):
            written.append(requested)
            if requested not in refused(written):
                target.Name = requested
            return target.Name, None

        with patch.object(sh, '_context', return_value=(None, None)), \
                patch.object(sh, 'as_body', side_effect=lambda item, doc: item), \
                patch.object(sh, 'com_get', side_effect=lambda obj, attr, *args, **kwargs: getattr(obj, attr)), \
                patch.object(sh, '_set_body_name', side_effect=set_name), \
                patch.object(sh, 'body_names', return_value=[body.Name]):
            return sh.rename_body(body, name), written

    def test_a_pin_that_does_not_come_back_says_the_part_changed(self):
        body = SimpleNamespace(Name='Blk')
        # The temporary name is taken, the old one is not taken back.
        answer, written = self.run_rename(body, 'Blk', lambda written: {'Blk'} if len(written) > 1 else set())
        self.assertEqual((answer['refused'], answer['pinned'], answer['part_changed']), (True, False, True))
        self.assertEqual((answer['name'], body.Name), (written[0], written[0]))
        self.assertIn(written[0], answer['reason'])

    def test_a_refusal_that_cannot_put_the_old_name_back_says_so(self):
        body = SimpleNamespace(Name='Boss-Extrude1')
        answer, written = self.run_rename(body, 'Host', lambda written: {'Host', 'Boss-Extrude1'})
        self.assertEqual((answer['refused'], answer['part_changed'], answer['name']), (True, True, written[1]))

    def test_a_refusal_that_put_the_old_name_back_changed_nothing(self):
        body = SimpleNamespace(Name='Boss-Extrude1')
        answer, _ = self.run_rename(body, 'Host', lambda written: {'Host'})
        self.assertEqual((answer['refused'], answer['name']), (True, 'Boss-Extrude1'))
        self.assertNotIn('part_changed', answer)


class A12ReferenceCurveCastTests(unittest.TestCase):
    """A12: the specific feature of a curve is asked for IReferenceCurve by QueryInterface."""

    def test_a_feature_that_is_no_reference_curve_has_no_edges(self):
        item = SimpleNamespace(GetSpecificFeature2=SimpleNamespace(GetSegments=lambda: ['edge']))
        with patch.object(sc, 'native', side_effect=lambda obj, name: obj), \
                patch.object(sc.helpers, 'cast', return_value=None) as cast:
            self.assertEqual(sc._reference_curve(item), (None, []))
        self.assertEqual(cast.call_args[0][1], 'IReferenceCurve')

    def test_a_reference_curve_gives_its_edges(self):
        curve = SimpleNamespace(GetSegments=lambda: ['edge', None])
        item = SimpleNamespace(GetSpecificFeature2=curve)
        with patch.object(sc, 'native', side_effect=lambda obj, name: obj), \
                patch.object(sc.helpers, 'cast', side_effect=lambda obj, name: obj):
            self.assertEqual(sc._reference_curve(item), (curve, ['edge']))



# ---------------------------------------------------------------------------------------------
# 6.46.0rc36: revolve_checked (B1, B2, B10, B12)
# ---------------------------------------------------------------------------------------------

from solidworks_mcp.automation import revolve_checked as rc  # noqa: E402

from test_revolve_checked import Automation as RevolveAutomation, World as RevolveWorld, Y_AXIS, region  # noqa: E402


def square(cx, cy, half, z=0.):
    """Two triangles of a square in the XY plane (mm)."""
    a, b, c, d = [cx - half, cy - half, z], [cx + half, cy - half, z], [cx + half, cy + half, z], [cx - half, cy + half, z]
    return [[a, b, c], [a, c, d]]


def frame(cx, cy, outer, inner, z=0.):
    """Eight triangles of a square frame (outer and inner half sizes) in the XY plane (mm)."""
    o = [[cx - outer, cy - outer, z], [cx + outer, cy - outer, z], [cx + outer, cy + outer, z], [cx - outer, cy + outer, z]]
    i = [[cx - inner, cy - inner, z], [cx + inner, cy - inner, z], [cx + inner, cy + inner, z], [cx - inner, cy + inner, z]]
    triangles = []
    for k in range(4):
        n = (k + 1) % 4
        triangles += [[o[k], o[n], i[n]], [o[k], i[n], i[k]]]
    return triangles


def tessellated_region(triangles):
    area, centroid, normal = rc.triangles_moment(triangles)
    return {'area_mm2': area, 'centroid_mm': centroid, 'normal': normal, 'points': [p for t in triangles for p in t],
            'inner_mm': rc.inner_point(triangles), 'outer': rc.outer_loop(triangles)}


def run_revolve(outcome, found=None, spec=None, rays=None, build_error=None, state_error=None, holder=None,
                **kwargs):
    world = RevolveWorld(outcome)
    if holder is not None:
        holder['world'] = world
    automation, doc = RevolveAutomation(world), SimpleNamespace(ClearSelection2=lambda flag: True)
    rays = rays or {}
    found = [region(5, 15, 10, 25)] if found is None else found
    spec = spec or {'feature': None, 'line': Y_AXIS, 'source': 'centerline', 'created': False}
    calls = {'state': 0}

    def build(*args, **kw):
        if build_error is not None:
            raise build_error
        return world.build(*args, **kw)

    def state(automation_, doc_):
        calls['state'] += 1
        if state_error is not None and calls['state'] == 2:
            raise state_error
        return world.state(automation_, doc_)

    def inside(points, bodies, doc_):
        value = rays.get('after' if world.built else 'before', [True] * len(points))
        if isinstance(value, Exception):
            raise value
        return value

    stack = [patch.object(rc.helpers, '_context', return_value=(automation, doc)),
             patch.object(rc, 'sketch_feature', side_effect=lambda target, doc_: SimpleNamespace(Name=target)),
             patch.object(rc.helpers, 'as_body', side_effect=lambda name, doc=None: SimpleNamespace(Name=name)),
             patch.object(rc, 'regions', return_value=found),
             patch.object(rc, 'axis_spec', return_value=spec),
             patch.object(rc, 'build_revolve', side_effect=build),
             patch.object(rc.ec, 'solid_state', side_effect=state),
             patch.object(rc.body_guard, 'read_states', return_value={}),
             patch.object(rc.helpers, 'error_code', return_value=(0, False)),
             patch.object(rc.ec, 'keep_scope_names', return_value=[]),
             patch.object(rc.ec, 'drop', side_effect=world.drop),
             patch('solidworks_mcp.automation.sweep_checked.inside', side_effect=inside),
             patch.object(rc.helpers, 'rename_body', side_effect=world.rename),
             patch('solidworks_mcp.automation.build_helpers.exists', return_value=False)]
    for item in stack:
        item.start()
    try:
        return rc.revolve_checked(**{'kind': 'boss', 'sketch': 'Prof', **kwargs}), world
    finally:
        for item in reversed(stack):
            item.stop()


class B1PartialRevolvedCutTests(unittest.TestCase):
    """B1: a cut under 360 degrees probes both half turns; only when every probe point was in material and stays is
    the cut off its axis (probe_revolve.py of the review: the point on the side the cut did not take stays)."""

    def test_the_point_on_the_side_the_cut_did_not_take_stays_and_the_cut_passes(self):
        answer, _ = run_revolve(lambda n, kind: -500., kind='cut', scope=['Block'], angle=90,
                                rays={'before': [True, False], 'after': [True, False]})
        self.assertTrue(answer['ok'], answer)
        self.assertNotIn('about_axis', answer['checks'])
        self.assertIn('about_axis_skipped', answer['measured'])

    def test_both_points_in_material_and_both_left_is_off_axis(self):
        answer, _ = run_revolve(lambda n, kind: -500., kind='cut', scope=['Block'], angle=90,
                                rays={'before': [True, True], 'after': [True, True]})
        self.assertEqual((answer['ok'], answer['reason']), (False, 'OFF_AXIS'))

    def test_one_point_emptied_confirms_the_cut(self):
        answer, _ = run_revolve(lambda n, kind: -500., kind='cut', scope=['Block'], angle=90,
                                rays={'before': [True, True], 'after': [True, False]})
        self.assertTrue(answer['ok'], answer)
        self.assertIn('about_axis', answer['checks'])


class B2NestedRegionsTests(unittest.TestCase):
    """B2: nested contours revolve by the odd-even rule (probe p1: two concentric circles gave a disk and a ring, and
    SolidWorks revolved the ring only); Pappus counts the regions of odd depth."""

    def test_the_outer_loop_of_a_frame_is_its_outside(self):
        loop = rc.outer_loop(frame(500., 50., 10., 5.))
        xs = sorted({round(p[0], 6) for segment in loop for p in segment})
        self.assertEqual((len(loop), xs), (4, [490., 510.]))
        self.assertEqual(len(rc.boundary_loops(frame(500., 50., 10., 5.))), 2)
        self.assertTrue(rc.inside_loop([500., 50., 0.], loop, [0., 0., 1.]))
        self.assertFalse(rc.inside_loop([515., 50., 0.], loop, [0., 0., 1.]))

    def test_a_hole_is_a_region_of_even_depth_and_pappus_skips_it(self):
        outer, inner = tessellated_region(frame(500., 50., 10., 5.)), tessellated_region(square(500., 50., 5.))
        found = rc.nesting([outer, inner])
        self.assertEqual([item['depth'] for item in found], [1, 2])
        axis = ([470., 0., 0.], [0., 1., 0.])
        # Probe p1: a square 20 with a square hole 10 at 30 mm from the axis revolved to 56548.6678 = 300 x 2 pi x 30.
        self.assertAlmostEqual(rc.pappus(found, axis, 360), 56548.6678, places=3)

    def test_three_nested_contours_give_material_hole_material(self):
        found = rc.nesting([tessellated_region(frame(0., 50., 10., 6.)), tessellated_region(frame(0., 50., 6., 3.)),
                            tessellated_region(square(0., 50., 3.))])
        self.assertEqual([item['depth'] for item in found], [1, 2, 3])

    def test_side_by_side_regions_are_both_material(self):
        found = rc.nesting([tessellated_region(square(20., 50., 3.)), tessellated_region(square(40., 50., 3.))])
        self.assertEqual([item['depth'] for item in found], [1, 1])

    def test_the_ring_of_the_review_probe_passes(self):
        outer, inner = tessellated_region(frame(27.5, 20., 2.5, 1.)), tessellated_region(square(27.5, 20., 1.))
        expected = outer['area_mm2'] * 27.5 * 2 * 3.141592653589793
        answer, _ = run_revolve(lambda n, kind: expected, found=[outer, inner])
        self.assertTrue(answer['ok'], answer)
        self.assertAlmostEqual(answer['expected_volume_mm3'], expected, places=3)
        self.assertEqual(answer['hole_regions'], 1)

    def test_regions_of_a_sketch_mark_their_holes(self):
        faces = [frame(500., 50., 10., 5.), square(500., 50., 5.)]

        def fake_region(triangles):
            flat = [v / 1000. for t in triangles for p in t for v in p]
            area, _, _ = rc.triangles_moment(triangles)
            face = SimpleNamespace(GetTessTriangles=lambda noconv: flat, GetArea=lambda: area / 1e6)
            loop = SimpleNamespace(GetFace=lambda: face)
            return SimpleNamespace(GetFirstLoop=lambda: loop)
        sketch = SimpleNamespace(GetSketchRegions=lambda: [fake_region(item) for item in faces])
        with patch.object(rc, 'native', side_effect=lambda obj, name: obj), \
                patch.object(rc, '_sketch', return_value=sketch):
            found = rc.nesting(rc.regions(None))
        self.assertEqual([(round(item['area_mm2'], 6), item['depth']) for item in found], [(300., 1), (100., 2)])


class B10AxisCleanupTests(unittest.TestCase):
    """B10: the reference axis <tag>_Axis made for the revolve goes again when the helper raises."""

    def test_an_exception_of_the_build_deletes_the_axis(self):
        axis = SimpleNamespace(Name='Prof_Revolve_Axis')
        spec = {'feature': axis, 'line': Y_AXIS, 'source': 'line', 'created': True}
        holder = {}
        with self.assertRaises(RuntimeError):
            run_revolve(lambda n, kind: 100., spec=spec, build_error=RuntimeError('COM error'), holder=holder)
        self.assertEqual(holder['world'].deleted, ['Prof_Revolve_Axis'])

    def test_an_exception_after_the_build_deletes_the_revolve_and_the_axis(self):
        axis = SimpleNamespace(Name='Prof_Revolve_Axis')
        spec = {'feature': axis, 'line': Y_AXIS, 'source': 'line', 'created': True}
        holder = {}
        with self.assertRaises(RuntimeError) as caught:
            run_revolve(lambda n, kind: 2356.1945, spec=spec, state_error=RuntimeError('read failed'), holder=holder)
        self.assertEqual(str(caught.exception), 'read failed')
        self.assertEqual(holder['world'].deleted, ['Revolve1', 'Prof_Revolve_Axis'])
        self.assertEqual(holder['world'].volume, 64000.)

    def test_a_failed_rename_of_a_new_axis_deletes_it(self):
        deleted = []
        line = SimpleNamespace(GetType=0, GetName=lambda: 'Line1')
        sketch = SimpleNamespace(GetSketchSegments=lambda: [line])

        class Axis:
            def GetTypeName2(self):
                return 'RefAxis'

            @property
            def Name(self):
                return 'Axis1'

            @Name.setter
            def Name(self, value):
                raise RuntimeError('name refused')
        made = Axis()
        extension = SimpleNamespace(SelectByID2=lambda *args: True, GetLastFeatureAdded=lambda: made)
        doc = SimpleNamespace(ClearSelection2=lambda flag: True, Extension=extension,
                              InsertAxis2=lambda flag: True)
        with patch.object(rc, 'native', side_effect=lambda obj, name: obj), \
                patch.object(rc, '_sketch', return_value=sketch), \
                patch('solidworks_mcp.automation.build_edges._delete',
                      side_effect=lambda doc_, feature: deleted.append(feature) or True):
            with self.assertRaises(RuntimeError):
                rc.axis_through_line(SimpleNamespace(Name='AxisSketch'), 'Prof_Revolve_Axis', doc)
        self.assertEqual(deleted, [made])


class B12AboutAxisListedOnlyWhenRunTests(unittest.TestCase):
    """B12: checks names about_axis only when the rays ran and told something."""

    def test_failed_rays_leave_about_axis_out(self):
        answer, _ = run_revolve(lambda n, kind: 2356.1945, rays={'after': RuntimeError('ray failed')})
        self.assertTrue(answer['ok'], answer)
        self.assertNotIn('about_axis', answer['checks'])
        self.assertIn('rays_error', answer['measured'])

    def test_a_cut_with_no_point_in_material_before_leaves_it_out(self):
        answer, _ = run_revolve(lambda n, kind: -500., kind='cut', scope=['Block'],
                                rays={'before': [False], 'after': [False]})
        self.assertTrue(answer['ok'], answer)
        self.assertNotIn('about_axis', answer['checks'])



# ---------------------------------------------------------------------------------------------
# 6.46.0rc37: insert_and_pocket (A6, B4) and overhangs (B5)
# ---------------------------------------------------------------------------------------------

import numpy as np  # noqa: E402

from solidworks_mcp import mesh_checks  # noqa: E402
from solidworks_mcp.automation import insert_pocket as recipe  # noqa: E402

from test_insert_pocket import SQUARE, OffsetFloorWorld, RecipeCase  # noqa: E402
from test_overhangs import box  # noqa: E402


class A6HostInPiecesTests(RecipeCase):
    """A6: pocket_2, pocket_3 cut a host: HOST_IN_PIECES, and no hint of one host per call."""

    def setUp(self):
        super().setUp()
        self.native.bodies.add('Box2')
        rays = patch('solidworks_mcp.automation.script_helpers.ray_cast',
                     side_effect=lambda points, direction, bodies=None, mode='first', doc=None:
                     [{'kind': 'enter', 'distance': 1.} for _ in points])
        rays.start()
        self.addCleanup(rays.stop)

    def run_pieces(self, host):
        combine = self.native.combine

        def pieces(op, bodies, keep_name=False, doc=None, **_):
            answer = combine(op, bodies, keep_name, doc)
            if op == 'subtract' and bodies[0] == host:
                answer = {**answer, 'bodies_out': [host, host + '_1']}
            return answer
        with patch('solidworks_mcp.automation.script_helpers.combine', side_effect=pieces):
            return recipe.insert_and_pocket(['Box', 'Box2'], SQUARE, 'PL_TOP', 14)

    def test_the_second_host_in_pieces_is_a_host_in_pieces(self):
        answer = self.run_pieces('Box2')
        self.assertEqual((answer['step'], answer['reason'], answer['part_changed']),
                         ('pocket_2', 'HOST_IN_PIECES', False))
        self.assertIn('Box2', answer['hint'])
        self.assertNotIn('per call', answer['hint'])

    def test_an_insert_in_pieces_is_still_named_so(self):
        combine = self.native.combine

        def pieces(op, bodies, keep_name=False, doc=None, **_):
            answer = combine(op, bodies, keep_name, doc)
            return {**answer, 'bodies_out': [bodies[0], bodies[0] + '_1']} if op == 'add' else answer
        with patch('solidworks_mcp.automation.script_helpers.combine', side_effect=pieces):
            answer = recipe.insert_and_pocket(['Box', 'Box2'], SQUARE, 'PL_TOP', 14)
        self.assertEqual((answer['step'], answer['reason']), ('join', 'INSERT_IN_PIECES'))
        self.assertNotIn('per call', answer['hint'])


class NoFirstOffsetWorld(OffsetFloorWorld):
    """The first InsertOffsetSurface (reversed) makes nothing; the last feature added is then an older offset of the
    user's."""

    def __init__(self):
        super().__init__(inside_when_reversed=False)
        self.last = SimpleNamespace(Name='UserOffset', GetTypeName2=lambda: 'OffsetRefSurface', reverse=True)

    def offset(self, depth, reverse):
        if reverse:
            self.offsets.append((round(depth * 1000, 6), reverse))
            return
        super().offset(depth, reverse)


class B4OffsetFloorTests(unittest.TestCase):
    """B4: only a feature the call added is renamed and deleted; a failed deletion is reported and kept for the
    rollback."""

    def run_floor(self, world, deleted_ok=True):
        automation = SimpleNamespace(_get_sheet_bodies=lambda doc: [SimpleNamespace(Name=n) for n in world.sheets])
        renamed = []

        def delete(doc, item):
            world.deleted.append(item)
            if deleted_ok:
                world.sheets.pop()
            return deleted_ok

        def rename(name, new, doc=None):
            renamed.append(name)
            return {'name': new}
        with patch.object(recipe, '_context', return_value=(automation, world.doc)), \
                patch.object(recipe, 'typed', side_effect=lambda obj, name: obj), \
                patch('solidworks_mcp.automation.com_utils.create_select_data', return_value=None), \
                patch('solidworks_mcp.automation.script_helpers.ray_cast', side_effect=world.ray_cast), \
                patch('solidworks_mcp.automation.build_helpers.rename_feature', side_effect=rename), \
                patch('solidworks_mcp.automation.build_helpers.feature', side_effect=lambda name, doc=None: name), \
                patch('solidworks_mcp.automation.build_edges._delete', side_effect=delete):
            made = []
            end, facts = recipe.offset_floor(world.doc, 'Cyl', [[0, 30, 0], [1, 30, 0]], [0, -1, 0], 3., 'I_Floor',
                                             made)
        return end, facts, made, renamed

    def test_an_older_offset_is_never_taken_for_the_new_one(self):
        world = NoFirstOffsetWorld()
        end, facts, made, renamed = self.run_floor(world)
        # The older UserOffset is neither renamed nor deleted; the offset of the second try is the floor.
        self.assertEqual(renamed, ['Surface-Offset2'])
        self.assertEqual((made, world.deleted, end['body']), (['I_Floor'], [], 'Surface-Offset2'))
        self.assertEqual(facts['reversed'], False)

    def test_a_wrong_side_offset_that_cannot_be_deleted_is_reported(self):
        world = OffsetFloorWorld(inside_when_reversed=False)
        end, facts, made, _ = self.run_floor(world, deleted_ok=False)
        self.assertIsNone(end)
        self.assertEqual((facts['reason'], facts['not_deleted'], made), ('FLOOR_OFFSET_FAILED', 'I_Floor', ['I_Floor']))
        self.assertEqual(world.offsets, [(3., True)])


class B5OverhangsOnOtherBodiesTests(unittest.TestCase):
    """B5: a body standing on another body rests on it, the support may stand on another body, and the contact
    tolerance reaches the overhangs (probe_overhang.py of the review)."""

    def test_a_block_on_a_bar_rests_and_the_bar_wings_still_hang(self):
        stem, bar, top = box(-5, 0, -5, 5, 20, 5), box(-15, 20, -5, 15, 25, 5), box(-15, 25, -5, 15, 35, 5)
        facts = mesh_checks.printability({'Stem': stem, 'Bar': bar, 'Top': top}, min_wall_mm=1.)
        by = {item['body']: item for item in facts['overhangs']}
        self.assertEqual((by['Top']['needs_support'], by['Top']['resting_on_bodies_mm2']), (False, 300.))
        self.assertTrue(by['Bar']['needs_support'])
        self.assertGreater(by['Bar']['resting_on_bodies_mm2'], 50.)
        self.assertAlmostEqual(by['Bar']['overhang_area_mm2'] + by['Bar']['resting_on_bodies_mm2'], 300., places=1)
        self.assertTrue(all(spot['support_on'] == 'plate' for spot in by['Bar']['spots']))

    def test_a_bar_over_a_base_has_its_support_on_the_base(self):
        base, bar = box(-20, 0, -5, 20, 10, 5), box(-10, 15, -5, 10, 20, 5)
        facts = mesh_checks.printability({'Base': base, 'Bar': bar}, min_wall_mm=1.)
        hang = {item['body']: item for item in facts['overhangs']}['Bar']
        spot = hang['spots'][0]
        self.assertEqual((spot['support_on'], spot['support_body'], spot['support_height_mm']), ('part', 'Base', 5.))
        self.assertEqual((hang['overhang_area_mm2'], hang['undercut_area_mm2']), (200., 200.))

    def test_the_contact_tolerance_reaches_the_overhangs(self):
        base, lid = box(-20, 0, -5, 20, 10, 5), box(-20, 10.08, -5, 20, 15, 5)
        tight = mesh_checks.printability({'Base': base, 'Lid': lid}, min_wall_mm=1.)
        loose = mesh_checks.printability({'Base': base, 'Lid': lid}, min_wall_mm=1., contact_tolerance_mm=0.1)
        self.assertTrue({item['body']: item for item in tight['overhangs']}['Lid']['needs_support'])
        self.assertFalse({item['body']: item for item in loose['overhangs']}['Lid']['needs_support'])

    def test_one_body_alone_is_as_before(self):
        result = mesh_checks.overhangs(box(-15, 20, -5, 15, 25, 5), up='Y', ground=0.)
        self.assertEqual((result['needs_support'], result['overhang_area_mm2']), (True, 300.))
        self.assertNotIn('resting_on_bodies_mm2', result)

    def test_the_split_weights_are_equal_sub_triangles(self):
        weights = mesh_checks._split_weights(3)
        self.assertEqual(weights.shape, (9, 3))
        self.assertTrue(np.allclose(weights.sum(axis=1), 1.))
        self.assertTrue(np.allclose(weights.mean(axis=0), [1 / 3, 1 / 3, 1 / 3]))



# ---------------------------------------------------------------------------------------------
# 6.46.0rc38: assemblies (A3, A7, A9)
# ---------------------------------------------------------------------------------------------

from solidworks_mcp.automation import assembly_delivery as delivery  # noqa: E402
from solidworks_mcp.automation import assembly_reading as reading  # noqa: E402
from solidworks_mcp.automation import build_assembly as builder  # noqa: E402


def component(name, path, at=(0., 0., 0.), solving=0, children=(), **extra):
    array = [1., 0., 0., 0., 1., 0., 0., 0., 1., at[0] / 1000., at[1] / 1000., at[2] / 1000., 1., 0., 0., 0.]
    fields = dict(Name2=name, GetPathName=path, Transform2=SimpleNamespace(ArrayData=array), IsFixed=False,
                  GetSuppression2=2, Visible=1, ReferencedConfiguration='Default', Solving=solving,
                  GetChildren=lambda: list(children), GetModelDoc2=None)
    fields.update(extra)
    return SimpleNamespace(**fields)


def wheelsub(name, at, solving=0, pin_at=None):
    pin = component(f'{name}/pin-1', 'C:/a/pin.SLDPRT', pin_at or (at[0], at[1] + 6., at[2] + 5.))
    wheel = component(f'{name}/wheel-1', 'C:/a/wheel.SLDPRT', at)
    return component(name, 'C:/a/wheelsub.SLDASM', at, solving=solving, children=(wheel, pin))


class A3FlexibleRevisionTests(unittest.TestCase):
    """A3: the key of a flexible subassembly holds its solving state and the placement of its parts; a rigid one keeps
    the key (and the revision) it had."""

    def state(self, *items):
        return {'components': {item.Name2: reading.component_key(item) for item in items}, 'mates': [],
                'configuration': 'Default', 'feature_count': 10}

    def test_a_rigid_subassembly_keeps_its_key(self):
        key = reading.component_key(wheelsub('wheelsub-1', (30., 0., 0.)))
        self.assertEqual(len(key), 7)
        self.assertEqual(key[0], 'C:/a/wheelsub.SLDASM')

    def test_turning_flexible_changes_the_revision(self):
        rigid = self.state(wheelsub('wheelsub-2', (-30., 0., 0.)))
        flexible = self.state(wheelsub('wheelsub-2', (-30., 0., 0.), solving=1))
        self.assertEqual(flexible['components']['wheelsub-2'][7], 'flexible')
        self.assertNotEqual(reading.state_revision('C:/a/car.SLDASM', rigid),
                            reading.state_revision('C:/a/car.SLDASM', flexible))
        changes = reading.assembly_changes(rigid, flexible)
        self.assertEqual(changes['components_state'], [{'component': 'wheelsub-2', 'solving': ['rigid', 'flexible']}])

    def test_a_part_of_a_flexible_subassembly_moved_by_the_mates(self):
        before = self.state(wheelsub('wheelsub-2', (-30., 0., 0.), solving=1))
        after = self.state(wheelsub('wheelsub-2', (-30., 0., 0.), solving=1, pin_at=(-25., 6., 5.)))
        self.assertNotEqual(reading.state_revision('C:/a/car.SLDASM', before),
                            reading.state_revision('C:/a/car.SLDASM', after))
        moved = reading.assembly_changes(before, after)['components_moved']
        self.assertEqual((moved[0]['component'], moved[0]['moved_mm']), ('wheelsub-2/pin-1', 5.))

    def test_the_order_of_the_parts_does_not_matter(self):
        # Probe p5: GetChildren gave the parts of wheelsub-2 in another order between two reads.
        item = wheelsub('wheelsub-2', (-30., 0., 0.), solving=1)
        first = reading.component_key(item)
        children = item.GetChildren()
        item.GetChildren = lambda: list(reversed(children))
        self.assertEqual(reading.component_key(item), first)

    def test_the_parts_of_a_rigid_subassembly_are_not_read(self):
        item = wheelsub('wheelsub-1', (30., 0., 0.))
        with patch.object(reading, 'descendants', side_effect=AssertionError('read')):
            reading.component_key(item)


class A7FlexibleConfigurationTests(unittest.TestCase):
    """A7: set_flexible writes the referenced configuration back as the component has it, or nothing."""

    def run_flexible(self, item):
        calls = []

        def config(*args):
            calls.append(args)
            item.Solving = args[1]
            return True
        model = SimpleNamespace(ClearSelection2=lambda flag: True, EditRebuild3=lambda: True,
                                SelectionManager=SimpleNamespace(CreateSelectData=None))
        assembly = SimpleNamespace(CompConfigProperties6=config)
        with patch.object(builder, '_assembly', return_value=(SimpleNamespace(), SimpleNamespace())), \
                patch.object(builder, '_as_component', return_value=item), \
                patch.object(builder, 'find_component', return_value=item), \
                patch.object(builder, 'typed', side_effect=lambda obj, name: {'IModelDoc2': model,
                                                                             'IAssemblyDoc': assembly}.get(name)), \
                patch.object(builder, 'com_get', side_effect=lambda obj, name, *args, default=None: (
                    getattr(obj, name)() if callable(getattr(obj, name, None)) else getattr(obj, name, default))):
            return builder.set_flexible(item, True), calls

    def sub(self, **extra):
        return SimpleNamespace(Name2='wheelsub-2', GetChildren=lambda: ['a', 'b'], GetPathName='C:/a/wheelsub.SLDASM',
                               Solving=0, GetSuppression2=2, Visible=1, ExcludeFromBOM=False, IsEnvelope=False,
                               Select4=lambda append, data, flag: True, **extra)

    def test_a_component_on_the_active_configuration_stays_so(self):
        answer, calls = self.run_flexible(self.sub(UseNamedConfiguration=False, ReferencedConfiguration=''))
        self.assertTrue(answer['ok'], answer)
        self.assertEqual(calls, [(2, 1, 1, False, '', False, False, 0)])

    def test_a_named_configuration_goes_back_by_name(self):
        _, calls = self.run_flexible(self.sub(UseNamedConfiguration=True, ReferencedConfiguration='Long'))
        self.assertEqual(calls[0][3:5], (True, 'Long'))

    def test_an_unreadable_configuration_changes_nothing(self):
        for extra in ({'ReferencedConfiguration': 'Default'}, {'UseNamedConfiguration': True},
                      {'UseNamedConfiguration': True, 'ReferencedConfiguration': ''}):
            answer, calls = self.run_flexible(self.sub(**extra))
            self.assertEqual((answer['ok'], answer['reason'], answer['part_changed'], calls),
                             (False, 'CONFIGURATION_UNREADABLE', False, []), extra)


class A9FlexibleStepInstancesTests(unittest.TestCase):
    """A9: a flexible instance of a subassembly is a STEP definition of its own (probe p2: 7 records, not 5)."""

    def test_one_rigid_and_one_flexible_instance(self):
        block = component('block-1', 'C:/a/block.SLDPRT')
        rigid = [block, wheelsub('wheelsub-1', (30., 0., 0.)), wheelsub('wheelsub-2', (-30., 0., 0.))]
        flexible = [block, wheelsub('wheelsub-1', (30., 0., 0.)), wheelsub('wheelsub-2', (-30., 0., 0.), solving=1)]
        self.assertEqual(delivery.step_instances_expected(delivery._tree(rigid)), 5)
        self.assertEqual(delivery.step_instances_expected(delivery._tree(flexible)), 7)
        both = [block, wheelsub('wheelsub-1', (30., 0., 0.), solving=1), wheelsub('wheelsub-2', (-30., 0., 0.),
                                                                                    solving=1)]
        self.assertEqual(delivery.step_instances_expected(delivery._tree(both)), 3 + 2 + 2)



# ---------------------------------------------------------------------------------------------
# 6.46.0rc39: the active document after an unknown outcome (B3), "current" for export (A10), compact deliveries (A13),
# cached extents (A11), unreadable kernel checks (B13)
# ---------------------------------------------------------------------------------------------

from solidworks_mcp.automation import model_inspection  # noqa: E402
from solidworks_mcp.automation.shape_observation import require_target  # noqa: E402
from solidworks_mcp.error_actions import recovery_actions  # noqa: E402
from solidworks_mcp.shape_program import ProgramError  # noqa: E402
from solidworks_mcp.shape_responses import COMPACT_FILES, compact_export  # noqa: E402


class B3UnknownOutcomeTests(unittest.TestCase):
    """B3: sta_executor.failure() names the code in error_name; the active document stays after it."""

    def restores(self, result):
        from solidworks_mcp import server
        server.sw_automation._target_activated = True
        try:
            return server._restores_active_after_mutation('execute_model_code', {'mode': 'edit'}, result)
        finally:
            server.sw_automation._target_activated = None

    def test_the_real_failure_shape_keeps_the_edited_document_active(self):
        from solidworks_mcp.automation.sta_executor import failure
        for code in ('REQUEST_OUTCOME_UNKNOWN', 'ROLLBACK_UNCONFIRMED', 'OUTCOME_UNKNOWN'):
            self.assertFalse(self.restores(failure(code, 'x', request_key='k')), code)

    def test_a_known_failure_still_gives_the_document_back(self):
        self.assertTrue(self.restores({'success': False, 'error_name': 'NATIVE_REBUILD_FAILED',
                                       'data': {'error': {'code': 'NATIVE_REBUILD_FAILED'}}}))


class A10ExportCurrentTests(unittest.TestCase):
    """A10: only the refusal of "current" by a delivery recommends reading the revision."""

    def test_the_refusal_is_marked(self):
        with self.assertRaises(ProgramError) as caught:
            require_target(None, 'C:/p.SLDPRT', 'current', allow_current=False)
        self.assertEqual((caught.exception.code, caught.exception.details),
                         ('INVALID_ARGUMENT', {'argument': 'expected_revision', 'refused': 'current'}))

    def test_another_invalid_argument_gets_no_revision_hint(self):
        arguments = {'document_path': 'C:/p.SLDPRT', 'expected_revision': 'current', 'directory': 'C:/out'}
        self.assertEqual(recovery_actions('INVALID_ARGUMENT', 'export_model', arguments, {'argument': 'formats'}), [])
        actions = recovery_actions('INVALID_ARGUMENT', 'export_model', arguments,
                                   {'argument': 'expected_revision', 'refused': 'current'})
        self.assertEqual((actions[0]['tool'], actions[0]['arguments']['detail']), ('get_model_context', 'revision'))


class A13CompactExportTests(unittest.TestCase):
    """A13: a delivery up to 64 bodies answers as before; only larger ones are summarised."""

    def delivery(self, bodies):
        files = [{'path': 'model.SLDPRT', 'kind': 'sldprt', 'size_bytes': 1},
                 {'path': 'model.step', 'kind': 'step', 'size_bytes': 1},
                 {'path': 'model.3mf', 'kind': '3mf', 'size_bytes': 1}]
        files += [{'path': f'stl/B_{i}.stl', 'kind': 'stl', 'body': f'B{i}', 'size_bytes': 684} for i in range(bodies)]
        names = [f'B{i}' for i in range(bodies)]
        return {'status': 'EXPORT_VALIDATED', 'files': files,
                'preflight_cache': {'cache': 'miss', 'kernel_checked': names, 'kernel_reused': []}}

    def test_eleven_and_sixty_four_bodies_list_every_file(self):
        for bodies in (11, 64):
            answer = compact_export(self.delivery(bodies))
            self.assertEqual(len(answer['files']), bodies + 3, bodies)
            self.assertNotIn('files_count', answer)
            self.assertEqual(len(answer['preflight_cache']['kernel_checked']), bodies)

    def test_sixty_five_bodies_are_summarised(self):
        answer = compact_export(self.delivery(65))
        self.assertEqual((len(answer['files']), answer['files_count']['stl']), (COMPACT_FILES, 65))
        self.assertEqual(answer['preflight_cache']['kernel_checked_count'], 65)


class A11CachedExtentsTests(unittest.TestCase):
    """A11: extents reused for an equal print keep no face index or feature of the earlier measure, the cache key holds
    the content of the document, and a cached mesh of another geometry is not used."""

    def test_a_reused_report_drops_the_face_and_the_feature(self):
        report = {'method': 'x', 'disagreements': [{'axis': 'x', 'side': 'max', 'value': 5., 'point': [5., 0., 0.],
                                                    'face_index': 3, 'feature': 'Boss1'}]}
        box, reused = model_inspection._reused(({'min': [0, 0, 0], 'max': [5, 1, 1]}, report))
        self.assertEqual(reused['disagreements'], [{'axis': 'x', 'side': 'max', 'value': 5., 'point': [5., 0., 0.]}])
        self.assertTrue(reused['reused'])
        self.assertEqual(report['disagreements'][0]['face_index'], 3)

    def test_the_same_stamp_with_another_saved_file_measures_again(self):
        measured = []
        state = {'path': 'D:\\a.SLDPRT', 'configuration': 'Default', 'update_stamp': 7}
        files = iter(['hash-A', 'hash-B'])

        def robust(body, **kwargs):
            measured.append(body.Name)
            return {'min': [0, 0, 0], 'max': [1, 1, 1]}, {'method': 'x'}
        with patch.object(model_inspection, 'geometry_state', lambda doc: dict(state)), \
                patch.object(model_inspection, 'robust_bbox', side_effect=robust), \
                patch.object(model_inspection, 'body_fingerprint', side_effect=lambda body: None), \
                patch('solidworks_mcp.automation.assembly_reading.file_fingerprint', side_effect=lambda path: next(files)):
            automation = SimpleNamespace()
            for _ in range(2):
                model_inspection.body_extents(automation, None, {'A': SimpleNamespace(Name='A')})
        self.assertEqual(measured, ['A', 'A'])

    def test_a_cached_mesh_must_fit_the_body(self):
        mesh = {'faces': np.array([0, 1, 1]), 'triangles': np.zeros((3, 3, 3)) + 1.}
        body = SimpleNamespace(GetBodyBox=lambda: [0., 0., 0., .01, .01, .01])
        self.assertTrue(model_inspection._mesh_matches(mesh, ['f0', 'f1'], body))
        self.assertFalse(model_inspection._mesh_matches(mesh, ['f0', 'f1', 'f2'], body))
        far = {'faces': np.array([0, 1, 1]), 'triangles': np.zeros((3, 3, 3)) + 50.}
        self.assertFalse(model_inspection._mesh_matches(far, ['f0', 'f1'], body))


class B13UnreadableKernelCheckTests(unittest.TestCase):
    """B13: a body whose Check3 cannot be read is named and not counted as checked."""

    def bodies(self):
        class Unreadable:
            Name = 'Bad'

            @property
            def Check3(self):
                raise RuntimeError('Check3 failed')
        sound = SimpleNamespace(Name='Good', Check3=SimpleNamespace(Count=0))
        return [sound, Unreadable()]

    def test_the_brief_names_the_unreadable_body(self):
        automation = SimpleNamespace(_get_solid_bodies=lambda doc: self.bodies())
        unreadable = []
        with patch.object(model_inspection, 'typed', side_effect=lambda obj, name: obj):
            found = model_inspection.kernel_fault_brief(automation, None, unreadable=unreadable)
        self.assertEqual((found, unreadable), ([], ['Bad']))

    def test_get_model_context_counts_only_real_checks(self):
        from solidworks_mcp.automation.shape_service import ShapeProgramOperations
        bodies = self.bodies()
        service = SimpleNamespace(_get_solid_bodies=lambda doc: bodies)
        with patch.object(model_inspection, 'typed', side_effect=lambda obj, name: obj):
            result = ShapeProgramOperations._context_kernel_faults(service, None)
        self.assertEqual((result['kernel_check']['checked_bodies'], result['kernel_check']['unreadable_bodies']),
                         (1, ['Bad']))



# ---------------------------------------------------------------------------------------------
# 6.46.0rc40: smoothness of a body object (B6), instance colours (B7), fill curvature (B8), import (B9), the edges
# of the extrude diagnosis (B11), trims in turn (B14)
# ---------------------------------------------------------------------------------------------

import tempfile  # noqa: E402
from pathlib import Path  # noqa: E402

from solidworks_mcp.automation import appearance  # noqa: E402
from solidworks_mcp.automation import build_surfaces as bs  # noqa: E402
from solidworks_mcp.automation import neutral_import as ni  # noqa: E402
from solidworks_mcp.automation import surface_checks  # noqa: E402


class B6BodyObjectTests(unittest.TestCase):
    """B6: a body object is told from a face by QueryInterface; typed() answered for both."""

    def test_a_body_object_lists_its_faces_and_a_face_stays_a_face(self):
        faces = [SimpleNamespace(GetArea=lambda: 1.), SimpleNamespace(GetArea=lambda: 2.)]
        body = SimpleNamespace(Name='Cyl', GetFaces=lambda: faces, kind='body')
        face = SimpleNamespace(GetBody=lambda: body, kind='face')
        with patch.object(surface_checks.helpers, 'cast',
                          side_effect=lambda obj, name: obj if getattr(obj, 'kind', None) == 'body' and name == 'IBody2'
                          else None), \
                patch.object(surface_checks.helpers, 'as_body', side_effect=lambda item, doc=None: item), \
                patch.object(surface_checks, 'native', side_effect=lambda obj, name: obj), \
                patch.object(surface_checks, 'typed', side_effect=lambda obj, name: obj), \
                patch.object(surface_checks, 'wrap', side_effect=lambda obj: obj):
            listed = surface_checks._faces_of(body, None)
            single = surface_checks._faces_of(face, None)
        self.assertEqual([(name, index) for name, index, _ in listed], [('Cyl', 0), ('Cyl', 1)])
        self.assertEqual([(name, index) for name, index, _ in single], [('Cyl', None)])


class Definition(SimpleNamespace):
    def AccessSelections(self, doc, component):
        self.calls.append('access')
        return self.access

    def ReleaseSelectionAccess(self):
        self.calls.append('release')


class B7StopPropagationTests(unittest.TestCase):
    """B7: the answers of AccessSelections and ModifyDefinition are read; the access is released on failure."""

    def stop(self, access=True, modify=True):
        data = Definition(calls=[], access=access, PropagateVisualProperty=True)
        check = SimpleNamespace(PropagateVisualProperty=not modify)
        definitions = iter([data, check])
        feature = SimpleNamespace(GetDefinition=lambda: next(definitions),
                                  ModifyDefinition=lambda d, doc, comp: data.calls.append('modify') or modify)
        with patch.object(appearance, 'typed', side_effect=lambda obj, name: obj):
            return appearance.stop_propagation(None, feature, 'IMirrorPatternFeatureData'), data.calls

    def test_a_modified_definition_is_off(self):
        self.assertEqual(self.stop(), (True, ['access', 'modify']))

    def test_a_refused_modification_releases_the_access(self):
        self.assertEqual(self.stop(modify=False), (False, ['access', 'modify', 'release']))

    def test_a_refused_access_modifies_nothing(self):
        self.assertEqual(self.stop(access=False), (False, ['access']))


class B9ImportFailureTests(unittest.TestCase):
    """B9: a failure after LoadFile4 names the part that stays open."""

    def test_the_open_part_is_named(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        source = Path(folder.name) / 'a.step'
        source.write_bytes(b'ISO-10303-21;')

        class Scope:
            def __init__(self, app, purpose):
                pass

            def apply(self, preferences):
                return preferences

            def restore(self):
                return {'failed': []}
        doc = SimpleNamespace(GetTitle='a.SLDPRT', GetPathName='')
        app = SimpleNamespace(GetImportFileData=lambda path: object(), LoadFile4=lambda *args: (doc, 0))
        with patch('solidworks_mcp.automation.export_options.PreferenceScope', Scope), \
                patch.object(ni, 'typed', side_effect=lambda obj, name: obj), \
                patch.object(ni, 'DialogWatch') as watch, \
                patch.object(ni, 'describe_bodies', side_effect=RuntimeError('Check3 failed')):
            watch.return_value.__enter__.return_value = SimpleNamespace(seen=[], closed=[])
            with self.assertRaises(ProgramError) as caught:
                ni.import_neutral(SimpleNamespace(app=app), str(source))
        self.assertEqual(caught.exception.code, 'IMPORT_FAILED')
        self.assertEqual(caught.exception.details['document'], {'title': 'a.SLDPRT', 'open': True})
        self.assertIn('a.SLDPRT', str(caught.exception))
        self.assertIn('close_document', caught.exception.details['hint'])


class Edge:
    """An arc of radius 10 about the origin in the XY plane from angle 0 to span (radians), parameters 0..1."""

    def __init__(self, span):
        self.span = span
        start, end = self.at(0.), self.at(1.)
        self.GetCurveParams3 = SimpleNamespace(StartPoint=start, EndPoint=end, UMinValue=0., UMaxValue=1.)

    def at(self, t):
        import math
        return [.01 * math.cos(self.span * t), .01 * math.sin(self.span * t), 0.]

    def Evaluate2(self, t, order):
        return self.at(t)


class B11EdgeSamplesTests(unittest.TestCase):
    """B11: a curved edge is a polyline (a circle is no longer a point), a profile is sampled along its segments."""

    def test_a_circle_and_a_half_circle_are_polylines(self):
        import math
        with patch.object(ec, 'native', side_effect=lambda obj, name: obj):
            circle = ec.edge_points(Edge(2 * math.pi))
            half = ec.edge_points(Edge(math.pi))
        self.assertEqual(len(circle), ec.EDGE_SAMPLES + 1)
        self.assertTrue(all(abs(math.hypot(p[0], p[1]) - 10.) < 1e-9 for p in circle + half))
        # A profile point on the far side of the half circle is on its edge; on its diameter it is not.
        segments = list(zip(half, half[1:]))
        self.assertIsNotNone(ec.profile_on_edges([[0., 10., 0.]], segments, tolerance=0.2))
        self.assertIsNone(ec.profile_on_edges([[0., 0., 0.]], segments, tolerance=0.2))

    def test_a_straight_edge_is_its_chord(self):
        line = SimpleNamespace(GetCurveParams3=SimpleNamespace(StartPoint=[0., 0., 0.], EndPoint=[.01, 0., 0.],
                                                               UMinValue=0., UMaxValue=1.),
                               Evaluate2=lambda t, order: [.01 * t, 0., 0.])
        with patch.object(ec, 'native', side_effect=lambda obj, name: obj):
            self.assertEqual(ec.edge_points(line), [[0., 0., 0.], [10., 0., 0.]])

    def test_the_profile_points_lie_along_its_segments(self):
        sketch = SimpleNamespace()
        segment = SimpleNamespace()
        with patch('solidworks_mcp.automation.sweep_checked._sketch', return_value=sketch), \
                patch('solidworks_mcp.automation.sweep_checked._segments', return_value=[segment]), \
                patch('solidworks_mcp.automation.sweep_checked.segment_polyline',
                      return_value=([[0., 0., 0.], [2., 0., 0.]], [None, None])), \
                patch.object(ec.helpers, 'as_feature', side_effect=lambda name, doc=None: name), \
                patch.object(ec.helpers, 'sketch_to_model', side_effect=lambda sk, points: points):
            points = ec.outline_points('SK', step_mm=0.5)
        self.assertEqual([p[0] for p in points], [0., .5, 1., 1.5, 2.])

    def test_without_targets_the_visible_bodies_are_checked(self):
        seen = {}
        bodies = [SimpleNamespace(Name='Host', Visible=True), SimpleNamespace(Name='Hidden', Visible=False)]
        automation = SimpleNamespace(_get_solid_bodies=lambda doc: bodies)
        with patch.object(ec, 'target_coverage', return_value=None), \
                patch.object(ec, '_profile_samples', return_value=[[0., 0., 0.]]), \
                patch.object(ec, 'edge_segments', side_effect=lambda items, doc=None: seen.setdefault(
                    'bodies', [item.Name for item in items]) and []):
            ec._diagnose_no_feature(automation, None, 'cut', 'SK', {'type': 'blind', 'depth': 5}, [], False,
                                    [0, 1, 0], None, {'names': [], 'volume_mm3': 0.}, 'none', None)
        self.assertEqual(seen['bodies'], ['Host'])


class B14TrimInTurnTests(unittest.TestCase):
    """B14: a failed deletion says the part changed, an exception leaves no trim of the chain."""

    def run_trims(self, answers, deleted_ok=True):
        made, deleted = [], []

        def trim(name, sheet, tool, keep=None, remove=None, doc=None):
            answer = next(answers)
            if isinstance(answer, Exception):
                raise answer
            if answer.get('ok'):
                made.append(name)
            return {**answer, 'feature': name} if answer.get('ok') else answer

        def delete(doc, item):
            deleted.append(item)
            return deleted_ok
        with patch.object(bs, '_context', return_value=(None, None)), \
                patch.object(bs, '_sheet', return_value=SimpleNamespace(Name='Sheet')), \
                patch.object(bs, 'trim_surface', side_effect=trim), \
                patch.object(bs, '_delete', side_effect=delete), \
                patch('solidworks_mcp.automation.build_helpers.feature', side_effect=lambda name, doc=None: name):
            try:
                return bs._trim_in_turn('T', 'Sheet', ['P1', 'P2', 'P3'], (0, 0, 0), None, None), deleted
            except RuntimeError as exc:
                return {'raised': str(exc)}, deleted

    def test_a_trim_that_cannot_be_deleted_says_the_part_changed(self):
        answer, deleted = self.run_trims(iter([{'ok': True}, {'ok': False, 'reason': 'NO_FEATURE'}]), deleted_ok=False)
        self.assertEqual((answer['ok'], answer['part_changed'], answer['not_deleted'], answer['deleted']),
                         (False, True, ['T'], []))

    def test_a_clean_rollback_changed_nothing(self):
        answer, deleted = self.run_trims(iter([{'ok': True}, {'ok': True}, {'ok': False, 'reason': 'WRONG_PIECE'}]))
        self.assertEqual((answer['part_changed'], answer['deleted'], deleted), (False, ['T_2', 'T'], ['T_2', 'T']))

    def test_an_exception_in_the_chain_deletes_the_trims_made(self):
        answer, deleted = self.run_trims(iter([{'ok': True}, RuntimeError('COM error')]))
        self.assertEqual((answer, deleted), ({'raised': 'COM error'}, ['T']))



class B8FillCurvatureTests(unittest.TestCase):
    """B8: an unmeasured curvature edge fails, and a merged patch is checked on the edges of the fill feature (probe p6:
    one face, four edges between two faces, G1 0.004 degrees)."""

    def check(self, readings, middles=None, merged=None):
        undone = []
        answer = {'ok': True, 'feature': 'PATCH'}
        edge = SimpleNamespace(GetTwoAdjacentFaces2=lambda: ['around'])
        results = {'PATCH': SimpleNamespace(GetFaces=lambda: ['patch'])}
        with patch('solidworks_mcp.automation.surface_checks.edge_continuity', side_effect=lambda e, faces: next(readings)), \
                patch.object(bs, 'typed', side_effect=lambda obj, name: obj), \
                patch.object(bs, 'native', side_effect=lambda obj, name: obj), \
                patch.object(bs, '_nearest_face', return_value='patch'), \
                patch.object(bs, '_merged_pairs', return_value=merged or []), \
                patch.object(bs, '_undo', side_effect=lambda doc, created, answer_, reason, hint=None:
                             undone.append(reason) or {**answer_, 'ok': False, 'reason': reason}):
            result = bs._check_curvature(None, 'PATCH', answer, [edge], [bs.CURVATURE], results, middles=middles)
        return result, undone

    def test_an_empty_reading_fails(self):
        result, undone = self.check(iter([None]))
        self.assertEqual((result['ok'], undone, result['continuity']),
                         (False, ['CURVATURE_NOT_MET'], [{'edge': 0, 'error': 'not measured'}]))

    def test_a_measured_tangent_edge_passes(self):
        reading = {'g1_max_deg': 0.0044, 'g2_max_jump_per_mm': 0.00025, 'kind': 'tangent'}
        result, undone = self.check(iter([reading]))
        self.assertEqual((result['ok'], undone), (True, []))

    def test_a_merged_patch_is_read_on_its_own_edges(self):
        reading = {'g1_max_deg': 0.0037, 'g2_max_jump_per_mm': 0.00017, 'kind': 'tangent'}
        merged = [(0, 'merged edge', ['around', 'patch'], None), (1, None, None, 'the edge is not found on the '
                                                                             'merged patch')]
        result, undone = self.check(iter([reading]), middles=[(0, [0, 0, 0]), (1, [1, 1, 1])], merged=merged)
        self.assertEqual(undone, ['CURVATURE_NOT_MET'])
        self.assertEqual([item.get('error') for item in result['continuity']],
                         [None, 'the edge is not found on the merged patch'])

    def test_the_merged_edges_are_matched_by_their_middles(self):
        class Face(SimpleNamespace):
            pass
        patch_face = Face(name='patch')
        around = Face(name='around')
        near = SimpleNamespace(GetTwoAdjacentFaces2=lambda: [around, patch_face], middle=[0., 108., 52.])
        far = SimpleNamespace(GetTwoAdjacentFaces2=lambda: [patch_face, around], middle=[6., 107., 60.])
        patch_face.GetEdges = lambda: [near, far]
        created = SimpleNamespace(GetFaces=lambda: [patch_face])
        import math
        with patch.object(bs, 'typed', side_effect=lambda obj, name: obj), \
                patch.object(bs, 'native', side_effect=lambda obj, name: obj), \
                patch.object(bs, '_edge_gap', side_effect=lambda edge, point: math.dist(edge.middle, point)), \
                patch('solidworks_mcp.automation.surface_checks._face_key', side_effect=lambda face: face.name):
            pairs = bs._merged_pairs(created, [(0, [0., 108., 52.005]), (1, [9., 9., 9.])])
        self.assertEqual(pairs[0][1:3], (near, [around, patch_face]))
        self.assertEqual((pairs[1][1], pairs[1][3]), (None, 'the edge is not found on the merged patch'))


if __name__ == '__main__':
    unittest.main()
