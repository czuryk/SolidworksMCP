"""Exact extents (P0-1), located kernel faults (P1-1) and located export rejections (P3-1); COM-free.

GetExtremePoint missed real extremes next to trim and groove edges in a test run (Y 11.91
instead of 12.30, X -9.81 instead of -9.93 on a mirrored body) and export_model refused correct
geometry. The doubles below reproduce that with plain objects: a body whose extreme points are wrong
on one side and whose tessellation and faces tell the truth.
"""
import math
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from solidworks_mcp.automation import model_inspection  # noqa: E402
from solidworks_mcp.automation.shape_service import extent_warnings  # noqa: E402
from solidworks_mcp.mesh_acceptance import inspect_mesh, classify_bbox_failure  # noqa: E402


def identity(obj, name):
    return obj


class Dome:
    """A spherical face (mm) whose top is the true extreme; answers in metres like IFace2."""

    def __init__(self, center, radius, feature='Canopy', triangles=None):
        self.center, self.radius = np.asarray(center, float), float(radius)
        self.feature = SimpleNamespace(Name=feature)
        self.triangles = triangles

    def GetTessTriangles(self, no_conversion):
        return list((np.asarray(self.triangles, float) / 1000.).ravel())

    def GetClosestPointOn(self, x, y, z):
        q = np.array([x, y, z]) * 1000.
        d = q - self.center
        p = self.center + self.radius * d / np.linalg.norm(d)
        return tuple(p / 1000.)

    @property
    def GetFeature(self):
        return self.feature


class Body:
    """IBody2 double: extreme points given per side (mm), faces with tessellation."""

    def __init__(self, extremes, faces, name='Body'):
        self.extremes, self.faces, self.Name = extremes, faces, name

    def GetExtremePoint(self, x, y, z):
        axis = int(np.argmax(np.abs([x, y, z])))
        side = 'max' if (x, y, z)[axis] > 0 else 'min'
        point = self.extremes[(side, axis)]
        return (True,) + tuple(v / 1000. for v in point)

    @property
    def GetFaces(self):
        return self.faces


def box_corners(low, high):
    return [[x, y, z] for x in (low[0], high[0]) for y in (low[1], high[1]) for z in (low[2], high[2])]


def triangles_of(points):
    """A fan of triangles through all points: only the vertices matter for the envelope."""
    points = [list(p) for p in points]
    return [points[0] + points[i] + points[i + 1] for i in range(1, len(points) - 1)]


def canopy_body(native_top=11.91, true_top=12.2977):
    radius = 20.
    dome = Dome((0., true_top - radius, 0.), radius)
    # Tessellation of the dome near its top: vertices on the sphere, the best one 0.01 mm low.
    ring = []
    for angle in np.linspace(0, 2 * math.pi, 12, endpoint=False):
        polar = .032       # about 0.64 mm from the top: a coarse display chord
        ring.append(dome.center + radius * np.array([math.sin(polar) * math.cos(angle), math.cos(polar),
                                                     math.sin(polar) * math.sin(angle)]))
    dome.triangles = triangles_of(ring)
    base = [[-15, 0, -20], [15, 0, -20], [15, 0, 20], [-15, 0, 20]]
    floor = Dome((0, -1000, 0), 1000., feature='Floor', triangles=triangles_of(base))
    extremes = {('min', 0): [-15, 0, 0], ('max', 0): [15, 0, 0], ('min', 1): [0, 0, 0],
                ('max', 1): [3.1, native_top, -4.0],              # A point on a trim edge, 0.39 mm low.
                ('min', 2): [0, 0, -20], ('max', 2): [0, 0, 20]}
    return Body(extremes, [dome, floor], 'Shell')


class RobustBboxTests(unittest.TestCase):
    def setUp(self):
        self.typed = patch.object(model_inspection, 'typed', identity)
        self.typed.start()

    def tearDown(self):
        self.typed.stop()

    def test_a_missed_extreme_is_taken_from_the_tessellation_and_climbed_on_its_face(self):
        box, report = model_inspection.robust_bbox(canopy_body())
        self.assertAlmostEqual(box['max'][1], 12.2977, places=4)
        self.assertEqual(report['method'], 'GetExtremePoint+tessellation')
        disagreement, = report['disagreements']
        self.assertEqual((disagreement['axis'], disagreement['side']), ('Y', 'max'))
        self.assertAlmostEqual(disagreement['native'], 11.91, places=4)
        self.assertGreater(disagreement['delta_mm'], .38)
        self.assertTrue(disagreement['refined'])
        self.assertEqual(disagreement['feature'], 'Canopy')
        self.assertLess(report['uncertainty_mm'], .006)
        # The other five sides agree with GetExtremePoint and keep its values.
        self.assertEqual(box['min'], [-15, 0, -20])
        self.assertEqual(box['max'][0], 15)

    def test_a_mirrored_body_gets_both_sides_of_its_width(self):
        corner = [-9.9335, 5.372, -17.663]
        faces = [Dome((0, 0, 0), 1e6, 'Pod', triangles=triangles_of(
            [corner, [9.9335, 5.372, -17.663], [0, 7.42, 13.246], [-9.806, 7.42, 13.246]]))]
        extremes = {('min', 0): [-9.806, 7.42, 13.246], ('max', 0): [9.9335, 5.372, -17.663],
                    ('min', 1): [0, 5.372, 0], ('max', 1): [0, 7.42, 0],
                    ('min', 2): [0, 0, -17.663], ('max', 2): [0, 0, 13.246]}
        box, report = model_inspection.robust_bbox(Body(extremes, faces), refine=False)
        self.assertAlmostEqual(box['min'][0], -9.9335, places=4)
        self.assertAlmostEqual(-box['min'][0], box['max'][0], places=4)
        self.assertEqual([(d['axis'], d['side']) for d in report['disagreements']], [('X', 'min')])
        self.assertEqual(report['disagreements'][0]['point'], [round(v, 5) for v in corner])

    def test_agreeing_extremes_stay_native(self):
        box, report = model_inspection.robust_bbox(canopy_body(native_top=12.2977))
        self.assertAlmostEqual(box['max'][1], 12.2977, places=6)
        self.assertEqual(report['disagreements'], [])
        self.assertEqual(report['uncertainty_mm'], model_inspection.EXTENT_AGREEMENT_MM)

    def test_without_tessellation_the_native_answer_is_kept_and_marked(self):
        body = canopy_body()
        body.faces = []
        box, report = model_inspection.robust_bbox(body)
        self.assertEqual(box['max'][1], 11.91)
        self.assertEqual(report['method'], 'IBody2.GetExtremePoint')
        self.assertFalse(report['verified'])

    def test_extents_are_measured_once_per_native_state(self):
        calls = []
        original = model_inspection.robust_bbox

        def counted(body, **kwargs):
            calls.append(body.Name)
            return original(body, **kwargs)
        automation = SimpleNamespace()
        state = {'path': 'D:\\a.SLDPRT', 'configuration': 'Default', 'update_stamp': 7}
        with patch.object(model_inspection, 'robust_bbox', counted), \
             patch.object(model_inspection, 'geometry_state', lambda doc: state):
            first = model_inspection.body_extents(automation, None, {'Shell': canopy_body()})
            second = model_inspection.body_extents(automation, None, {'Shell': canopy_body()})
            state['update_stamp'] = 8
            model_inspection.body_extents(automation, None, {'Shell': canopy_body()})
        self.assertEqual(calls, ['Shell', 'Shell'])
        self.assertEqual(first['Shell'][0], second['Shell'][0])


class ExtentWarningTests(unittest.TestCase):
    def state(self, delta):
        return {'bodies': [{'name': 'Shell', 'bbox': {'min': [-9.9335, 0, -20], 'max': [9.9335, 12.3, 20]}}],
                'extent_disagreements': [{'body': 'Shell', 'axis': 'Y', 'side': 'max', 'native': 11.91,
                                          'value': 11.91 + delta, 'delta_mm': delta, 'feature': 'TopLoft',
                                          'point': [0, 11.91 + delta, 0], 'native_point': [3, 11.91, -4],
                                          'face_index': 3}]}

    def test_a_disagreement_above_002_mm_is_reported_with_its_component(self):
        native = {'ownership': {'Cabin': {'features': ['TopLoft'], 'support': []}}}
        warning, = extent_warnings(self.state(.384), native)
        self.assertEqual(warning['code'], 'NATIVE_EXTENT_DISAGREES')
        self.assertEqual((warning['axis'], warning['side'], warning['component']), ('Y', 'max', 'Cabin'))
        self.assertEqual(extent_warnings(self.state(.01), native), [])

    def test_asymmetric_native_body_of_a_symmetric_draft_is_reported(self):
        state = {'bodies': [{'name': 'Body', 'bbox': {'min': [-9.8065, 0, -20], 'max': [9.9335, 12, 20]}}]}
        native = {'components': {'Body': {'bodies': ['Body']}}}
        drafted = {'Body': {'kind': 'prism', 'consumed_by': None, 'estimated': False, 'solid': None,
                            'pieces': [np.array([[-9.9335, 0, -20], [9.9335, 12, 20]])]}}
        program = {'nodes': [{'id': 'Body', 'kind': 'prism', 'geometry': {}}]}
        codes = [w['code'] for w in extent_warnings(state, native, program, drafted)]
        self.assertIn('NATIVE_EXTENT_ASYMMETRIC', codes)
        self.assertIn('DRAFT_NATIVE_EXTENT_MISMATCH', codes)
        state['bodies'][0]['bbox']['min'][0] = -9.9335
        self.assertEqual(extent_warnings(state, native, program, drafted), [])

    def test_a_rounding_the_draft_leaves_out_explains_a_smaller_body(self):
        # 28.12.2026: a chamfer over a whole side of the body was reported as a cut that stopped short.
        def codes(low, high, size, kind='chamfer', **geometry):
            program = {'nodes': [{'id': 'Block', 'kind': 'prism', 'geometry': {}},
                                 {'id': 'Edges', 'kind': kind, 'geometry': {'seeds': ['Block'], **size}},
                                 {'id': 'Body', 'kind': 'combine', 'geometry': {'seeds': ['Edges'], **geometry}}]}
            drafted = {'Body': {'kind': 'combine', 'consumed_by': None, 'estimated': False, 'solid': None,
                                'pieces': [np.array([[-10, 0, -20], [10, 12, 20]], float)]}}
            state = {'bodies': [{'name': 'Body', 'bbox': {'min': [low, 0, -20], 'max': [high, 12, 20]}}]}
            return [w['code'] for w in extent_warnings(state, {'components': {'Body': {'bodies': ['Body']}}}, program, drafted)]
        self.assertEqual(codes(-10, 8, {'size': 1., 'size2': 2.}), [])
        self.assertEqual(codes(-10, 8, {'full_round': True}, 'fillet'), [])
        self.assertEqual(codes(-10, 7, {'size': 1., 'size2': 2.}),
                         ['DRAFT_NATIVE_EXTENT_MISMATCH', 'NATIVE_EXTENT_ASYMMETRIC'])
        # A body that grew past its draft is no rounding.
        self.assertIn('DRAFT_NATIVE_EXTENT_MISMATCH', codes(-10, 10.5, {'size': 2.}))


def box_triangles(low, high):
    x0, y0, z0 = low
    x1, y1, z1 = high
    v = np.array([[x0, y0, z0], [x1, y0, z0], [x1, y1, z0], [x0, y1, z0],
                  [x0, y0, z1], [x1, y0, z1], [x1, y1, z1], [x0, y1, z1]], float)
    faces = [(0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7), (0, 1, 5), (0, 5, 4),
             (2, 3, 7), (2, 7, 6), (1, 2, 6), (1, 6, 5), (0, 4, 7), (0, 7, 3)]
    return v[np.array(faces)]


class ExportRejectionTests(unittest.TestCase):
    def test_every_axis_and_side_and_the_worst_point_are_reported(self):
        triangles = box_triangles((0, 0, 0), (10, 12.2977, 5))
        native = {'min': [0, 0, 0], 'max': [10, 11.91, 5]}
        points = {'min': [[0, 0, 0]] * 3, 'max': [[10, 0, 0], [3.1, 11.91, -4], [0, 0, 5]]}
        result = inspect_mesh(triangles, 10 * 12.2977 * 5, native, .02, points)
        self.assertFalse(result['passed'])
        worst = result['bbox_worst']
        self.assertEqual((worst['axis'], worst['side']), ('Y', 'max'))
        self.assertAlmostEqual(worst['delta_mm'], .3877, places=4)
        self.assertEqual(worst['native_point'], [3.1, 11.91, -4])
        self.assertAlmostEqual(worst['stl_point'][1], 12.2977, places=4)
        self.assertEqual(result['bbox_deltas_mm']['X'], {'min': 0, 'max': 0})
        self.assertEqual(result['bbox_failure']['cause'], 'STL_BEYOND_NATIVE_EXTENT')
        self.assertEqual(classify_bbox_failure(worst, .04, on_body_mm=0.)['cause'], 'NATIVE_EXTENT_SUSPECT')

    def test_an_stl_short_of_the_native_extent_points_at_a_dropped_fragment(self):
        triangles = box_triangles((-9.88, 0, 0), (10, 5, 5))
        result = inspect_mesh(triangles, 19.88 * 25, {'min': [-9.93, 0, 0], 'max': [10, 5, 5]}, .02)
        self.assertEqual(result['bbox_failure']['cause'], 'STL_SHORT_OF_NATIVE_EXTENT')
        self.assertEqual((result['bbox_worst']['axis'], result['bbox_worst']['side']), ('X', 'min'))

    def test_a_passing_mesh_carries_no_location(self):
        triangles = box_triangles((0, 0, 0), (1, 1, 1))
        result = inspect_mesh(triangles, 1., {'min': [0, 0, 0], 'max': [1, 1, 1]}, .02)
        self.assertTrue(result['passed'])
        self.assertNotIn('bbox_worst', result)


class FaceDouble:
    """IFace2 + IEntity double: planar face of a component at X = at (mm)."""

    def __init__(self, feature, at, neighbours=()):
        self.feature, self.at, self.neighbours = SimpleNamespace(Name=feature), at, list(neighbours)

    def GetType(self):
        return 2

    @property
    def GetFeature(self):
        return self.feature

    @property
    def GetBox(self):
        return [self.at / 1000., .003, -.016, self.at / 1000., .005, -.012]

    def GetClosestPointOn(self, x, y, z):
        return (self.at / 1000., y, z)

    @property
    def GetSurface(self):
        return SimpleNamespace(IsPlane=True, PlaneParams=[1., 0., 0., self.at / 1000., 0., 0.])

    @property
    def GetEdges(self):
        return [SimpleNamespace(GetTwoAdjacentFaces2=lambda: [self] + self.neighbours)]


class EdgeDouble:
    def __init__(self, faces, middle):
        self.faces, self.middle = faces, middle

    def GetType(self):
        return 1

    def GetTwoAdjacentFaces2(self):
        return self.faces

    @property
    def GetCurveParams2(self):
        return [*(np.array(self.middle) / 1000.), *(np.array(self.middle) / 1000.), 0., 1., 0, 0, 0]

    def Evaluate2(self, parameter, derivatives):
        return [v / 1000. for v in self.middle]


class KernelFaultReportTests(unittest.TestCase):
    def test_faults_carry_code_kind_point_and_the_components_that_meet(self):
        disc = FaceDouble('SpokeDisc', 9.25)
        step = FaceDouble('RimBarrel', 9.25, neighbours=[disc])
        lip = FaceDouble('RimBarrel', 9.955)
        edge = EdgeDouble([lip, FaceDouble('SpokeDisc', 9.955)], [9.955, 1.26, -15.77])
        entities = [step, edge]
        faults = SimpleNamespace(Count=3, Entity=lambda i: entities[i % 2], ErrorCode=lambda i: [21, 7, 24][i])
        bad = SimpleNamespace(Name='Rim', Check3=faults)
        automation = SimpleNamespace(_get_solid_bodies=lambda doc: [bad])
        ownership = {'RimBarrel': {'features': ['RimBarrel'], 'support': []},
                     'SpokeDisc': {'features': ['SpokeDisc'], 'support': []}}
        with patch.object(model_inspection, 'typed', identity):
            report, = model_inspection.kernel_faults(automation, None, ownership)
        self.assertEqual(report['fault_count'], 3)
        self.assertEqual([f['error'] for f in report['faults']],
                         ['swFaceSelfIntersecting', 'swEdgeVertexNotLie', 'swFaceFaceInconsistency'])
        self.assertEqual([f['entity'] for f in report['faults']], ['face', 'edge', 'face'])
        xs = sorted({round(f['point_mm'][0], 3) for f in report['faults']})
        self.assertEqual(xs, [9.25, 9.955])
        self.assertIn(['RimBarrel', 'SpokeDisc'], report['component_pairs'])
        self.assertEqual({p['text'] for p in report['planes']}, {'X = 9.25', 'X = 9.955'})
        action = model_inspection.fault_action(report)
        self.assertIn('RimBarrel and SpokeDisc', action)
        self.assertIn('X = 9.25', action)
        self.assertIn('0.01 mm', action)


if __name__ == '__main__':
    unittest.main()
