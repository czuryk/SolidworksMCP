"""Every pair of bodies at once; distance and angle."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from solidworks_mcp.automation import body_relations, build_helpers as build
from solidworks_mcp.shape_program import ProgramError


def body(name, box_mm):
    return SimpleNamespace(Name=name, GetBodyBox=lambda: [v / 1000. for v in box_mm])


class ScanTests(unittest.TestCase):
    def scan(self, bodies, relations, **options):
        automation = SimpleNamespace(_get_solid_bodies=lambda doc: bodies)
        measured = []

        def measure(doc, a, b, query):
            measured.append((a.Name, b.Name))
            return relations[(a.Name, b.Name)]
        with patch.object(body_relations, 'measure_pair', side_effect=measure):
            result = body_relations.interference_scan(automation, None,
                                                      body_relations.validate_interference(options))
        return result, measured

    def test_far_pairs_are_skipped_and_the_near_ones_measured(self):
        bodies = [body('A', (0, 0, 0, 10, 10, 10)), body('B', (10.05, 0, 0, 20, 10, 10)),
                  body('C', (5, 5, 5, 8, 8, 8)), body('Far', (100, 100, 100, 110, 110, 110))]
        relations = {('A', 'B'): {'relation': 'SEPARATED', 'clearance_mm': .05, 'closest_points_mm': [[10, 5, 5],
                                                                                                    [10.05, 5, 5]],
                                  'errors': []},
                     ('A', 'C'): {'relation': 'OVERLAP', 'intersection_volume_mm3': 27., 'clearance_mm': 0.,
                                  'errors': []}}
        result, measured = self.scan(bodies, relations, min_clearance_mm=.1)
        self.assertEqual(sorted(measured), [('A', 'B'), ('A', 'C')])
        self.assertEqual((result['pairs'], result['pruned_by_box'], result['checked']), (6, 4, 2))
        self.assertEqual(result['overlaps'], [{'a': 'A', 'b': 'C', 'volume_mm3': 27.}])
        self.assertEqual(result['too_close'][0]['clearance_mm'], .05)
        self.assertFalse(result['passed'])

    def test_a_clearance_at_the_limit_passes(self):
        bodies = [body('Insert', (0, 0, 0, 10, 10, 10)), body('Host', (10.1, 0, 0, 20, 10, 10))]
        relations = {('Host', 'Insert'): {'relation': 'SEPARATED', 'clearance_mm': .0998, 'errors': []}}
        result, _ = self.scan(bodies, relations, min_clearance_mm=.1)
        self.assertEqual(result['too_close'], [])
        self.assertTrue(result['passed'])

    def test_more_near_pairs_than_allowed_are_counted(self):
        bodies = [body(f'B{i}', (i, 0, 0, i + 1.5, 1, 1)) for i in range(4)]
        relations = {(a, b): {'relation': 'OVERLAP', 'intersection_volume_mm3': .5, 'errors': []}
                     for a in ('B0', 'B1', 'B2', 'B3') for b in ('B0', 'B1', 'B2', 'B3')}
        result, measured = self.scan(bodies, relations, max_pairs=2)
        self.assertEqual((result['checked'], result['not_checked']), (2, result['pairs'] - result['pruned_by_box'] - 2))
        self.assertFalse(result['passed'])

    def test_wrong_options_are_refused(self):
        for options in ({'bodies': ['A']}, {'min_clearance_mm': -1}, {'max_pairs': 0}, {'pairs': 3}):
            with self.assertRaises(ProgramError):
                body_relations.validate_interference(options)


class MeasureTests(unittest.TestCase):
    def test_distance_between_two_entities_in_mm(self):
        doc = SimpleNamespace(ClosestDistance=lambda a, b: (0.0025, (0., 0., 0.), (0.0025, 0., 0.)))
        with patch.object(build, '_context', return_value=(SimpleNamespace(), doc)), \
                patch.object(build, 'typed', side_effect=lambda obj, name: obj):
            answer = build.distance(object(), object())
        self.assertEqual(answer, {'distance_mm': 2.5, 'points_mm': [[0., 0., 0.], [2.5, 0., 0.]]})

    def test_angle_between_vectors_and_planar_faces(self):
        self.assertEqual(build.angle([1, 0, 0], [0, 1, 0]), {'degrees': 90., 'acute': 90.})
        face = SimpleNamespace(GetSurface=lambda: SimpleNamespace(IsPlane=True), Normal=[0., 0., -1.])
        with patch.object(build, 'typed', side_effect=lambda obj, name: obj):
            self.assertEqual(build.angle(face, [0, 0, 1]), {'degrees': 180., 'acute': 0.})


class InsertionTests(unittest.TestCase):
    def check(self, distance_of):
        from solidworks_mcp.automation import model_inspection as inspection
        import numpy
        triangles = numpy.array([[[0, 0, 0], [1, 0, 0], [0, 1, 0]], [[1, 0, 0], [1, 1, 0], [0, 1, 0]]], float)
        bodies = [SimpleNamespace(Name='Lamp'), SimpleNamespace(Name='Body')]
        automation = SimpleNamespace(_get_solid_bodies=lambda doc: bodies)
        calls = {}

        def rays(points, direction, bodies=None, mode='first', doc=None):
            calls.update(points=points, direction=direction, bodies=[b.Name for b in bodies], mode=mode)
            rows = []
            for p in points:
                found = distance_of(p)
                # A number is a hit entering the host; a list gives the hits as they are.
                rows.append([] if found is None else (found if isinstance(found, list) else
                                                      [{'distance': found, 'kind': 'enter'}]))
            return rows
        options = inspection.insertion_options({'body': 'Lamp', 'host': 'Body', 'direction': [0, 0, -2],
                                                'samples': 100})
        with patch('solidworks_mcp.automation.native_mesh.document_meshes', return_value={'Lamp': triangles}), \
                patch('solidworks_mcp.automation.native_mesh.mesh_cache_key', return_value='k'), \
                patch('solidworks_mcp.automation.script_helpers.ray_cast', side_effect=rays):
            return inspection.insertion_check(automation, None, options, 'rev'), calls

    def test_host_material_in_the_way_blocks_the_insert(self):
        # Host material over the half x > 0.5; the edge x = 0 touches it.
        result, calls = self.check(lambda p: 4.2 if p[0] > .5 else (0. if p[0] == 0 else None))
        self.assertEqual(calls['direction'], [0., 0., 1.])
        self.assertEqual(calls['bodies'], ['Body'])
        self.assertGreater(result['samples'], 8)
        self.assertTrue(0 < result['blocked_share'] < 1)
        self.assertGreater(result['contact_share'], 0)
        self.assertFalse(result['passes'])
        self.assertEqual(result['blocked_at'][0]['host_after_mm'], 4.2)

    def test_a_free_path_passes(self):
        result, calls = self.check(lambda p: None)
        self.assertTrue(result['passes'])
        self.assertEqual(calls['mode'], 'all')

    def test_a_sample_the_tessellation_puts_inside_the_host_is_contact(self):
        # F8 (SW2026): an insert on a curved floor; its floor samples lay up to 0.010 mm inside the host and read as
        # blocked. Without a document the chord tolerance is CHORD_FALLBACK_MM (0.05 mm).
        from solidworks_mcp.automation import model_inspection as inspection
        leaving = [{'distance': .008, 'kind': 'exit'}]
        result, _ = self.check(lambda p: leaving)
        self.assertTrue(result['passes'], result)
        self.assertEqual(result['contact_share'], 1.)
        self.assertEqual(result['contact_tolerance_mm'], inspection.CHORD_FALLBACK_MM)
        # Leaving the host at once and then meeting it again 3 mm on: blocked there.
        result, _ = self.check(lambda p: leaving + [{'distance': 3., 'kind': 'enter'}])
        self.assertFalse(result['passes'])
        self.assertEqual(result['blocked_at'][0]['host_after_mm'], 3.)
        # Deep inside the host (an overlap) stays blocked.
        result, _ = self.check(lambda p: [{'distance': .4, 'kind': 'exit'}])
        self.assertFalse(result['passes'])

    def test_the_chord_tolerance_is_the_shaded_deviation_of_the_document(self):
        from solidworks_mcp.automation import model_inspection as inspection
        extension = SimpleNamespace(GetUserPreferenceDouble=lambda option, extra: 4.33e-5)
        doc = SimpleNamespace(Extension=extension)
        with patch.object(inspection, 'typed', side_effect=lambda obj, name: obj), \
                patch('solidworks_mcp.automation.com_utils.resolve_solidworks_constant', return_value=32):
            self.assertAlmostEqual(inspection.chord_tolerance(doc), .0433)
        self.assertEqual(inspection.chord_tolerance(None), inspection.CHORD_FALLBACK_MM)

    def test_wrong_insertion_options_are_refused(self):
        from solidworks_mcp.automation import model_inspection as inspection
        for value in ({'body': 'A', 'host': 'A', 'direction': [0, 0, 1]}, {'body': 'A', 'host': 'B'},
                      {'body': 'A', 'host': 'B', 'direction': [0, 0, 0]}):
            with self.assertRaises(ProgramError):
                inspection.insertion_options(value)


class SampleTests(unittest.TestCase):
    def test_a_coarse_mesh_is_sampled_inside_its_triangles(self):
        # 6.45.0rc8 through MCP: a box insert was sampled at its 8 vertices only.
        import numpy
        from solidworks_mcp.automation.model_inspection import surface_samples
        square = numpy.array([[[0, 0, 0], [10, 0, 0], [0, 10, 0]], [[10, 0, 0], [10, 10, 0], [0, 10, 0]]], float)
        points = surface_samples(square, 200)
        self.assertGreater(len(points), 100)
        self.assertLessEqual(len(points), 200)
        self.assertTrue(numpy.all((points >= -1e-9) & (points <= 10 + 1e-9)))


if __name__ == '__main__':
    unittest.main()
