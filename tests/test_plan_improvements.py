"""Draft predictions, warning identities, program files, new constructors and checks; COM-free.

The cases come from a test run: a rim barrel that
touches the spoke disc in two planes (P1-1), a hood loft whose width drops 29.56 -> 23.13 mm in
0.35 mm (P1-2), repeated harmless warnings (P3-2), program files (P2-3), the helper-free plane cut
and polygon lofts (P2-2), inner faces of split parts in compare_mesh (P2-4), print scale (P3-5),
COM traps (P3-6), progress (P3-4) and memory (P2-5).
"""
import json
import math
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from solidworks_mcp.shape_program import run_program, ProgramError  # noqa: E402
from solidworks_mcp.shape_draft import draft_components, draft_extents  # noqa: E402
from solidworks_mcp.shape_checks import program_warnings  # noqa: E402
from solidworks_mcp import shape_warnings  # noqa: E402

RIM = """
WY, WZ = 3.645, -14.0
AX = (0, WY, WZ)
SeatR, FlangeR, SlotW = 2.92, 3.12, 0.60
barrel = model.revolve('RimBarrel', [(6.30, 2.45), (6.30, FlangeR), (6.60, FlangeR), (6.60, SeatR), (9.50, SeatR),
                                     (9.50, FlangeR), (9.955, FlangeR), {lip}], axis='X', origin=AX, closed=True)
disc = model.revolve('SpokeDisc', [(9.25, 0.80), (9.59, 0.80), (9.955, 2.97), (9.25, 2.97)], axis='X', origin=AX,
                     closed=True)
th = 38.0 * pi / 180.0
uz, uy = -cos(th), sin(th)
vz, vy = -uy, uz
r0, r1, hw = 0.40, 3.10, SlotW / 2
slot_pts = [(r0 * uz - hw * vz, r0 * uy - hw * vy), (r1 * uz - hw * vz, r1 * uy - hw * vy),
            (r1 * uz + hw * vz, r1 * uy + hw * vy), (r0 * uz + hw * vz, r0 * uy + hw * vy)]
slot = model.prism('Slot', slot_pts, 1.30, center=(9.62, WY, WZ), axis='X')
slots = model.pattern('Slots', [slot], count=6, axis='X', center=(9.62, WY, WZ))
spokes = model.combine('Spokes', [disc, slot, slots], operation='difference', expected_bodies=6)
hub = model.revolve('Hub', [(6.30, 1.25), (9.30, 1.25), (9.30, 0.95), (9.52, 0.95)], axis='X', origin=AX)
cap = model.dome('Cap', radius=0.90, height=0.15, center=(9.52, WY, WZ), axis='X')
model.combine('Rim', [barrel, spokes, hub, cap], operation='union')
"""
COPLANAR = RIM.replace('{lip}', '(9.955, 2.95), (9.25, 2.70), (9.25, 2.45)')
TRANSVERSAL = RIM.replace('{lip}', '(9.955, 3.02), (9.40, 2.45)')
HOOD = """
HOOD_SEC = [(0, 30, 8.114), (0.4, 30, 7.991), (0.9, 30, 7.87), (1.35, 30, 7.851), (1.9, 30, 7.851),
            (2.35, 30, 7.857), (2.9, 30, 7.918), (3.45, 30, 7.987), (3.8, 29.56, 8.034), (4.15, 23.125, 8.052),
            (4.6, 20.96, 7.964), (4.9, 20.18, 7.843), (5.25, 19.651, 7.711), (6.05, 19.009, 7.403)]
model.sectioned_solid('HoodLoft', HOOD_SEC, axis='Z', origin=(0, 0, 11.9){spans})
"""


def warnings_of(code):
    program = run_program(code)
    return program, program_warnings(program, draft_components(program))


class DraftPredictionTests(unittest.TestCase):
    def test_union_inputs_touching_in_a_plane_are_predicted(self):
        _, warnings = warnings_of(COPLANAR)
        contact, = [w for w in warnings if w['code'] == 'COPLANAR_UNION_CONTACT']
        self.assertEqual(contact['components'], ['RimBarrel', 'SpokeDisc'])
        self.assertEqual(contact['component'], 'Rim')
        self.assertEqual(sorted(contact['planes']), ['X = 9.25', 'X = 9.955'])
        self.assertEqual({c['kind'] for c in contact['contacts']}, {'area', 'edge'})

    def test_a_transversal_union_and_a_stacked_cap_stay_quiet(self):
        _, warnings = warnings_of(TRANSVERSAL)
        self.assertEqual([w for w in warnings if w['code'] == 'COPLANAR_UNION_CONTACT'], [])

    def test_a_steep_smooth_loft_names_its_stations(self):
        _, warnings = warnings_of(HOOD.replace('{spans}', ''))
        steep, = [w for w in warnings if w['code'] == 'LOFT_STEEP_SECTIONS']
        self.assertEqual(steep['section_indices'], [8, 9])
        self.assertEqual(steep['stations'], [9, 10])
        self.assertEqual(steep['at'], [3.8, 4.15])
        self.assertGreater(steep['slope_mm_per_mm'], 18)
        # Ruled spans do not need the warning.
        _, linear = warnings_of(HOOD.replace('{spans}', ", spans='linear'"))
        self.assertFalse([w for w in linear if w['code'] == 'LOFT_STEEP_SECTIONS'])

    def test_a_tapering_canopy_tail_is_not_steep(self):
        code = ("model.sectioned_solid('Canopy', [(0.0, 12.4, 1.72), (24.3, 11.31, 3.646), (27.3, 9.68, 2.594), "
                "(30.3, 7.45, 1.413), (32.3, 5.48, 0.572), (33.1, 4.7, 0.23)], axis='Z')")
        _, warnings = warnings_of(code)
        self.assertFalse([w for w in warnings if w['code'] == 'LOFT_STEEP_SECTIONS'])

    def test_spans_auto_is_accepted_and_planned_as_one_smooth_loft(self):
        from solidworks_mcp.shape_equations import plan_recipes
        program = run_program(HOOD.replace('{spans}', ", spans='auto'"))
        spec, = plan_recipes(program, {})
        self.assertTrue(spec['spans_auto'])
        self.assertEqual(len(spec['sketches']), 14)
        self.assertEqual(len(spec['loft_stations']), 14)


class WarningIdentityTests(unittest.TestCase):
    def skin(self, gap, at):
        return {'code': 'NEAR_COINCIDENT_CUT', 'component': 'SillGroove', 'target_component': 'Body',
                'gap_mm': gap, 'at_mm': at, 'normal_axis': '+Z'}

    def test_the_id_survives_a_small_move(self):
        self.assertEqual(shape_warnings.warning_id(self.skin(.133, [1, 2, 3])),
                         shape_warnings.warning_id(self.skin(.131, [1.1, 2, 3])))

    def test_accepted_warnings_leave_the_answer_and_new_ones_come_first(self):
        old = self.skin(.133, [1, 2, 3])
        new = {'code': 'NEAR_COINCIDENT_CUT', 'component': 'NoseSideSlot', 'target_component': 'Body',
               'gap_mm': .03, 'at_mm': [0, 0, 0], 'normal_axis': '+X'}
        steep = {'code': 'LOFT_STEEP_SECTIONS', 'component': 'Hood', 'stations': [9, 10]}
        previous = [shape_warnings.warning_id(old), shape_warnings.warning_id(steep)]
        kept, accepted = shape_warnings.finalize([dict(old), dict(new), dict(steep)], None,
                                                 [{'code': 'NEAR_COINCIDENT_CUT', 'component': 'SillGroove',
                                                   'min_gap_mm': .1}], previous)
        self.assertEqual(accepted, [shape_warnings.warning_id(old)])
        self.assertEqual([w['component'] for w in kept], ['NoseSideSlot', 'Hood'])
        self.assertTrue(kept[0]['new'])
        self.assertFalse(kept[1]['new'])

    def test_the_program_can_accept_a_warning(self):
        program = run_program("model.accept_warning('NEAR_COINCIDENT_CUT', component='SillGroove', min_gap_mm=0.1)\n"
                              "model.dome('Cap', 4, 2)")
        self.assertEqual(program['accepted_warnings'][0]['min_gap_mm'], .1)
        kept, accepted = shape_warnings.finalize([self.skin(.133, [1, 2, 3])], program)
        self.assertEqual((kept, len(accepted)), ([], 1))
        with self.assertRaises(ProgramError):
            run_program("model.accept_warning('bad code')\nmodel.dome('Cap', 4, 2)")


class ProgramFileTests(unittest.TestCase):
    def test_code_path_and_source_hash(self):
        from solidworks_mcp import server
        from solidworks_mcp.tool_registry import dispatch_new_tool
        from solidworks_mcp.automation.shape_service import source_sha256
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'program.py'
            path.write_bytes(b"model.dome('Cap', 4, 2)\r\n")
            result = dispatch_new_tool(server.sw_automation, 'execute_model_code', {'code_path': str(path)})
            self.assertTrue(result['success'], result)
            self.assertEqual(result['data']['source_sha256'], source_sha256("model.dome('Cap', 4, 2)\n"))
            both = dispatch_new_tool(server.sw_automation, 'execute_model_code',
                                     {'code_path': str(path), 'code': 'x'})
            self.assertFalse(both['success'])

    def test_source_path_never_overwrites_other_text(self):
        from solidworks_mcp.automation.shape_service import write_source
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'embedded.py'
            first = write_source({}, str(path), "model.dome('Cap', 4, 2)\r\n")
            self.assertEqual(path.read_text(encoding='utf-8'), "model.dome('Cap', 4, 2)\n")
            self.assertEqual(write_source({}, str(path), "model.dome('Cap', 4, 2)\n")['source_sha256'],
                             first['source_sha256'])
            path.write_text('local change', encoding='utf-8')
            with self.assertRaises(ProgramError) as caught:
                write_source({}, str(path), "model.dome('Cap', 4, 2)\n")
            self.assertEqual(caught.exception.code, 'OUTPUT_EXISTS')


class ConstructorTests(unittest.TestCase):
    CODE = """
H = model.parameter('H', 10)
model.loft('Vent', [{'at': 0, 'points': [(-4, -2), (4, -2), (4, 2), (-4, 2)]},
                    {'at': 6, 'points': [(-2, -1), (3, -1), (3, 1.5), (-2, 1.5)]},
                    {'at': H, 'points': [(-1, -0.5), (1, -0.5), (1, 0.5), (-1, 0.5)]}], origin=(0, 5, 0))
block = model.rounded_prism('Block', 20, 20, 20, 0, center=(0, 0, 0))
model.plane_cut('Cut', block, (5, 0, 0), (1, 0, 0))
model.sectioned_solid('Lean', [(0, 3, 2), (5, 2, 2, 1.5, 0.5), (8, 1, 1, 2.5, 1)], axis='Z', origin=(30, 0, 0))
"""

    def test_polygon_loft_plane_cut_and_leaning_sections_draft_exactly(self):
        program = run_program(self.CODE)
        bodies = draft_extents(program)['bodies']
        self.assertEqual(bodies['Vent'], [-4.0, 3.0, 0.0, 4.0, 7.0, 10.0])
        self.assertEqual(bodies['Cut'], [-10.0, -10.0, -10.0, 5.0, 10.0, 10.0])
        # A smooth loft through three sections bulges past the ruled extents [27, -2, 0, 33.5, 2.5, 8] (6.42: the
        # draft follows the native interpolation, test_shape_draft.SmoothLoftTests).
        for value, expected in zip(bodies['Lean'], [27.0, -2.01, 0.0, 33.52, 2.52, 8.0]):
            self.assertAlmostEqual(value, expected, delta=.011)

    def test_polygon_loft_is_planned_with_its_first_vertices(self):
        from solidworks_mcp.shape_equations import plan_recipes
        specs = {s['id']: s for s in plan_recipes(run_program(self.CODE), {'H': 'D1@ShapeParameters'})}
        vent = specs['Vent']
        self.assertEqual([s['name'] for s in vent['sketches']],
                         ['Vent_Section1', 'Vent_Section2', 'Vent_Section2b', 'Vent_Section3'])
        self.assertEqual(vent['spans'], 'linear')
        self.assertEqual([round(v, 6) for v in vent['loft_vertex0']['Vent_Section1']], [-.004, .003, 0.])

    def test_polygon_loft_needs_matching_sections(self):
        with self.assertRaises(ProgramError):
            run_program("model.loft('L', [{'at': 0, 'points': [(0, 0), (1, 0), (0, 1)]}, "
                        "{'at': 1, 'points': [(0, 0), (1, 0), (1, 1), (0, 1)]}])")

    def test_half_space_turns_onto_its_normal(self):
        from solidworks_mcp.shape_program import Frame, resolve
        for normal in [(1, 1, 0), (0, 0, -1), (0, 1, 0), (.3, -.5, .8)]:
            program = run_program(f"model.half_space('Half', (1, 2, 3), {normal})")
            place = next(n for n in program['nodes'] if n['kind'] == 'place')
            direction = Frame(tuple(place['geometry']['origin']), tuple(place['geometry']['rotation']))
            length = math.sqrt(sum(v * v for v in normal))
            got = resolve(direction.direction((0, 0, 1)), {})
            self.assertTrue(all(abs(a - b / length) < 1e-9 for a, b in zip(got, normal)), (normal, got))


class MeshComparisonTests(unittest.TestCase):
    def box(self, low, high):
        from tests.test_extent_robustness import box_triangles
        return box_triangles(low, high)

    def test_inner_faces_leave_with_visible_only_and_the_maximum_is_located(self):
        from solidworks_mcp.mesh_compare import compare_meshes
        outer = self.box((0, 0, 0), (10, 10, 10))
        inner = self.box((3, 3, 3), (6, 6, 6))           # A pin inside: its faces are hidden.
        model = {'triangles': np.vstack([outer, inner]), 'body': np.array([0] * 12 + [1] * 12),
                 'bodies': ['Body', 'Pin'], 'faces': np.zeros(24, int)}
        reference = self.box((0, 0, 0), (10, 10, 10.5))
        plain = compare_meshes(model, reference, .2, spacing_mm=.5)
        visible = compare_meshes(model, reference, .2, spacing_mm=.5, visible_only=True)
        self.assertGreater(visible['samples']['hidden']['model'], 0)
        self.assertLess(visible['samples']['model'], plain['samples']['model'])
        self.assertLessEqual(visible['model_to_reference']['mean_mm'], plain['model_to_reference']['mean_mm'])
        location = visible['max_location']['reference_to_model']
        self.assertAlmostEqual(abs(location['deviation_mm']), .5, places=1)

    def test_zones_of_every_shape_count_what_they_removed(self):
        from solidworks_mcp.mesh_compare import compare_meshes
        model = {'triangles': self.box((0, 0, 0), (10, 10, 10)), 'body': np.zeros(12, int), 'bodies': ['Body'],
                 'faces': np.zeros(12, int)}
        zones = [{'cylinder': {'axis': 'Z', 'center': [5, 5, 0], 'radius': 2, 'from': -1, 'to': 11}, 'label': 'bore'},
                 {'sphere': {'center': [0, 0, 0], 'radius': 3}}, {'body': 'Body', 'label': 'all'}]
        result = compare_meshes(model, self.box((0, 0, 0), (10, 10, 10)), .2, exclude=zones, spacing_mm=.5)
        counts = {zone['label']: zone for zone in result['samples']['zones']}
        self.assertGreater(counts['bore']['excluded_model'], 0)
        self.assertGreater(counts['sphere 2']['excluded_reference'], 0)
        self.assertEqual(result['samples']['model'], 0)


class PrintScaleTests(unittest.TestCase):
    def test_thresholds_are_print_millimetres(self):
        from solidworks_mcp.automation import model_inspection as inspection
        options = inspection.printability_options({'scale': 2, 'min_wall_mm': .8, 'contact_tolerance_mm': .2,
                                                   'accept': [{'body': 'B', 'min_mm': .4}]})
        model = inspection.model_print_options(options)
        self.assertEqual((model['min_wall_mm'], model['contact_tolerance_mm'], model['accept'][0]['min_mm']),
                         (.4, .1, .2))
        facts = inspection.with_print_scale({'min_wall_mm': .4, 'walls': [{'min_thickness_mm': .3, 'thin_spots': []}],
                                             'support': {'margin_mm': 1.5}}, 2.)
        self.assertEqual(facts['walls'][0]['min_thickness_print_mm'], .6)
        self.assertEqual(facts['support']['margin_print_mm'], 3.)
        pairs = inspection.scaled_pairs([{'id': 'p', 'a': {'body': 'A'}, 'b': {'body': 'B'}, 'min_clearance_mm': .4,
                                          'scale': 2}])
        self.assertEqual(pairs[0]['min_clearance_mm'], .2)
        self.assertNotIn('scale', pairs[0])


class ComTrapTests(unittest.TestCase):
    def test_hints_name_the_call_form(self):
        from solidworks_mcp.automation.com_helpers import call_hint
        self.assertIn('doc_title', call_hint("TypeError: 'str' object is not callable"))
        self.assertIn('extreme_point', call_hint("TypeError: 'tuple' object is not callable"))
        self.assertIn('closest_point', call_hint('com_error: Member not found.'))
        self.assertIsNone(call_hint('ZeroDivisionError'))

    def test_failed_scripts_carry_the_hint(self):
        from solidworks_mcp.automation.python_diagnostics import execution_failure
        failure = execution_failure(TypeError("'str' object is not callable"), 'execute_python', '', '', '')
        self.assertIn('call_hint', failure['data']['error']['details'])


class ProgressTests(unittest.TestCase):
    def test_a_busy_solidworks_is_not_a_stall_and_eta_counts_down(self):
        from solidworks_mcp.automation.progress import update_progress, progress_snapshot
        now = time.time()
        progress = update_progress(None, {'stage': 'native_update', 'expected_total_sec': 300.,
                                          'operation_started_at': now - 100}, now - 200)
        progress['last_cpu_advance_at'] = now - 5
        snapshot = progress_snapshot(progress, now)
        self.assertNotIn('warning', snapshot)
        self.assertAlmostEqual(snapshot['eta_sec'], 200., delta=1)
        progress['last_cpu_advance_at'] = now - 120
        self.assertEqual(progress_snapshot(progress, now)['warning'], 'NO_PROGRESS_OBSERVED')


class MemoryTests(unittest.TestCase):
    def test_growth_and_share_of_physical_memory_warn(self):
        from solidworks_mcp.automation import session_identity as identity
        sizes = {'bytes': 4 * 2**30}
        with patch.object(identity, 'solidworks_processes', lambda: [{'pid': 999999}]), \
             patch.object(identity, 'process_private_bytes', lambda pid: sizes['bytes']), \
             patch.object(identity, 'physical_memory', lambda: 32 * 2**30), \
             patch.object(identity, 'commit_memory', lambda: (40 * 2**30, 64 * 2**30)), \
             patch.dict(identity._baseline, {}, clear=True), patch.dict(identity._mark, {}, clear=True):
            self.assertNotIn('warning', identity.solidworks_memory())
            identity.mark_memory()
            sizes['bytes'] = 14 * 2**30
            state = identity.solidworks_memory()
        self.assertEqual(state['warning'], 'SOLIDWORKS_MEMORY_HIGH')
        self.assertEqual(set(state['reasons']), {'share_of_physical', 'growth_since_start', 'growth_this_build'})
        self.assertEqual(state['growth_this_build_mb'], 10240)


class LoftDiagnosisTests(unittest.TestCase):
    def compiler(self, failing_windows):
        from solidworks_mcp.automation.shape_parametric import ParametricCompiler
        compiler = ParametricCompiler.__new__(ParametricCompiler)
        compiler.component, compiler.stage = 'HoodLoft', 'parametric_loft'
        built = []

        def loft(profiles, path=None):
            window = (profiles[0], profiles[-1])
            built.append(window)
            return None if window in failing_windows else SimpleNamespace(window=window)
        compiler.loft = loft
        compiler.delete_feature = lambda feature: True
        compiler.body_names = lambda: {'Other'}
        return compiler, built

    def test_the_window_around_the_steep_span_fails_first(self):
        stations = [[0, 30, 8], [3.45, 30, 8], [3.8, 29.56, 8], [4.15, 23.125, 8], [4.6, 20.96, 8], [5.25, 19.65, 8]]
        compiler, built = self.compiler({(1, 4)})
        failing, tried = compiler.loft_windows({'loft_stations': stations}, list(range(6)))
        self.assertEqual(failing, [2])
        self.assertEqual(built[0], (1, 4))                  # The steepest span (2 -> 3) is tried first.
        error = compiler.loft_error({'loft_stations': stations}, failing, tried)
        self.assertEqual(error.details['stations'], [3, 4])
        self.assertIn('[3.8, 4.15]', str(error))

    def test_auto_spans_split_at_the_failing_span(self):
        from solidworks_mcp.automation.shape_parametric import ParametricCompiler
        self.assertEqual(ParametricCompiler.loft_pieces(14, [8]), [(0, 8), (8, 9), (9, 13)])
        self.assertEqual(ParametricCompiler.loft_pieces(5, [0, 3]), [(0, 1), (1, 3), (3, 4)])


class FaultActionTests(unittest.TestCase):
    def test_invalid_body_recovery_reverts_and_names_the_plane(self):
        from solidworks_mcp.error_actions import recovery_actions
        actions = recovery_actions('NATIVE_BODY_INVALID', 'export_model',
                                   {'document_path': 'D:\\p.SLDPRT', 'expected_revision': 'r1'},
                                   {'faults': {'components': ['RimBarrel'],
                                               'involved_components': ['RimBarrel', 'SpokeDisc'],
                                               'planes': [{'text': 'X = 9.25'}]}})
        self.assertEqual(actions[0]['arguments'], {'components': ['RimBarrel', 'SpokeDisc']})
        self.assertIn('X = 9.25', actions[0]['why'])
        self.assertEqual(actions[1]['arguments']['mode'], 'revert')

    def test_a_failed_loft_points_at_the_stations_and_a_preview(self):
        from solidworks_mcp.error_actions import recovery_actions
        actions = recovery_actions('NATIVE_RECIPE_FAILED', 'execute_model_code', {'document_path': 'D:\\p.SLDPRT'},
                                   {'stage': 'parametric_loft', 'component': 'HoodLoft',
                                    'failing_spans': [{'stations': [9, 10], 'at': [3.8, 4.15]}]})
        self.assertIn('[9, 10]', actions[0]['why'])
        self.assertEqual(actions[1]['arguments']['mode'], 'preview')


if __name__ == '__main__':
    unittest.main()
