"""present_model: turntable presentation for screen recording; no native COM.

The live numbers were measured on SOLIDWORKS 2026 with a 46-body part on
2026-11-16: IModelView.Transform of the front view at 10 degrees elevation, the perspective eye
and view-plane distance at 3 object sizes, and the pixel SolidWorks gave the model centre.
"""
import asyncio
import math
import tempfile
import unittest
from unittest.mock import patch

from solidworks_mcp import server
from solidworks_mcp.automation import SolidWorksAutomation
from solidworks_mcp.automation import presentation as p
from solidworks_mcp.automation.com_utils import dot, transform_point
from solidworks_mcp.session_trace import SessionTrace

LIVE_TRANSFORM = [1.0, 0.0, 0.0, 0.0, -0.9848077530122069, -0.17364817766693724, 0.0, 0.17364817766693727,
                  -0.9848077530122069, 1692.2808336921883, 1385.9543641124742, 161.61334518351006,
                  5161.222413248657, 0.0, 0.0, 0.0]
LIVE_CENTRE = (-0.006448246370231534, 0.12955000000000003, 0.008952890738579165)
LIVE_EYE = (1525.0, 735.5, -6047.486886280082)
LIVE_VIEW_PLANE = 5004.592984183782
LIVE_PERSPECTIVE_CENTRE_X = 1635.891593895317
LIVE_VIEWPORT = [287, 34, 3011, 1471]
# Visible bodies of the live part: box corners in metres.
ROBOT_LO, ROBOT_HI = (-0.0705, 0.0, -0.0259), (0.0576, 0.2591, 0.0438)


def corners(lo, hi):
    return [(x, y, z) for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])]


def axes(data):
    """right, up, toward of Orientation3 ArrayData (its columns)."""
    return [(data[column], data[3 + column], data[6 + column]) for column in range(3)]


class FakeCamera:
    """Pixels the way IModelView.Transform gives them: x right, y down, z into the screen.

    View-space (0, 0) is the client centre and one view metre is 6813 px (5161 px/m at
    Scale2 0.7575 live). In perspective the eye stays at the client centre and its distance and
    the view-plane distance grow with the zoom, as measured live (1.1717 and 0.9697 model metres).
    """

    def __init__(self, orientation, pivot, perspective, client=(3050, 1471), pixels_per_unit=6813.3):
        self.right, self.up, self.toward = axes(orientation)
        self.pivot, self.perspective = pivot, perspective
        self.origin = (client[0] / 2.0, client[1] / 2.0)
        self.pixels_per_unit = pixels_per_unit
        self.calls = 0

    def __call__(self, scale, bias):
        self.calls += 1
        rows = [(self.right[i], -self.up[i], -self.toward[i]) for i in range(3)]
        size = self.pixels_per_unit * scale
        target = (self.origin[0] + self.pixels_per_unit * bias[0], self.origin[1] - self.pixels_per_unit * bias[1],
                  -self.pixels_per_unit * bias[2])
        rotated = (dot(self.pivot, self.right), -dot(self.pivot, self.up), -dot(self.pivot, self.toward))
        translation = [target[i] - size * rotated[i] for i in range(3)]
        transform = [value for row in rows for value in row] + translation + [size, 0.0, 0.0, 0.0]
        if not self.perspective:
            return transform, None, None
        return transform, [self.origin[0], self.origin[1], -1.1717 * size], 0.9697 * size


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class Settings(unittest.TestCase):
    def test_defaults_turn_once_in_about_24_seconds(self):
        settings = p.turn_settings()
        self.assertEqual(settings['frames'], 720)
        self.assertEqual(settings['frame_step_deg'], 0.5)
        self.assertEqual(settings['planned_turn_sec'], 23.76)
        self.assertEqual((settings['direction'], settings['sign']), ('clockwise', 1.0))
        self.assertTrue(settings['perspective'])

    def test_step_is_adjusted_so_the_turn_ends_exactly(self):
        settings = p.turn_settings(degrees=100, step_deg=0.3)
        self.assertEqual(settings['frames'], 334)
        self.assertAlmostEqual(settings['frames'] * settings['frame_step_deg'], 100.0, places=9)
        self.assertLessEqual(settings['frame_step_deg'], 0.3)

    def test_invalid_values_are_refused(self):
        for bad in ({'step_deg': 0}, {'degrees': 0}, {'degrees': -90}, {'delay_ms': -1}, {'fill': 1.2},
                    {'direction': 'left'}, {'up_axis': 'x'}, {'pivot': 'feet'}, {'perspective': 'yes'},
                    {'step_deg': True}, {'elevation_deg': float('nan')}):
            with self.subTest(bad=bad), self.assertRaises(p.PresentationError) as caught:
                p.turn_settings(**bad)
            self.assertEqual(caught.exception.code, 'INVALID_ARGUMENT')

    def test_pivot_point(self):
        self.assertIsNone(p.turn_settings()['pivot_mm'])
        self.assertEqual(p.turn_settings(pivot_mm=[0, 5, -28.16])['pivot_mm'], (0.0, 5.0, -28.16))
        for bad in ([0, 1], [0, 'a', 1], [0, float('inf'), 1], 'center', [True, 0, 0]):
            with self.subTest(bad=bad), self.assertRaises(p.PresentationError):
                p.turn_settings(pivot_mm=bad)
        # The axis runs through the given point at the height of the bodies' centre.
        points = corners((-0.0358, 0.0, -0.0645), (0.0358, 0.1526, 0.0248))
        geometry = p.PresentationOperations._turn_geometry(points, p.turn_settings(pivot_mm=[0, 999, -28.16]))
        self.assertEqual([round(v, 6) for v in geometry['pivot']], [0.0, 0.0763, -0.02816])
        # The farthest corners from that axis are the front ones (z = +24.8 mm).
        self.assertAlmostEqual(geometry['radius'], math.hypot(0.0358, 0.0248 + 0.02816), places=9)
        self.assertNotEqual(p._framing_key(p.turn_settings(pivot_mm=[0, 0, -28.16])),
                            p._framing_key(p.turn_settings()))

    def test_turn_longer_than_one_operation_is_refused(self):
        with self.assertRaises(p.PresentationError) as caught:
            p.turn_settings(degrees=3600, step_deg=0.05, delay_ms=1000)
        self.assertEqual(caught.exception.code, 'PRESENTATION_TOO_LONG')
        # Frames are never assumed faster than SolidWorks draws them (10 ms): 72000 take 12 minutes.
        self.assertEqual(p.turn_settings(degrees=3600, step_deg=0.05, delay_ms=0)['frames'], 72000)
        with self.assertRaises(p.PresentationError):
            p.turn_settings(degrees=3600, step_deg=0.05, delay_ms=25)


class Camera(unittest.TestCase):
    def test_yaw_zero_without_elevation_is_the_front_view(self):
        for axis, expected in (('y', [1, 0, 0, 0, 1, 0, 0, 0, 1]), ('z', [1, 0, 0, 0, 0, -1, 0, 1, 0])):
            up, front = p.AXES[axis]
            data = p.orientation_data(up, front, 0, 0)
            self.assertEqual([round(value, 9) + 0.0 for value in data[:9]], expected)

    def test_yaw_and_elevation(self):
        up, front = p.AXES['y']
        self.assertEqual([round(v, 9) + 0.0 for v in p.camera_toward(up, front, 90, 0)], [1, 0, 0])
        toward = p.camera_toward(up, front, 25, 12)
        self.assertAlmostEqual(toward[1], math.sin(math.radians(12)))
        right, screen_up, _ = axes(p.orientation_data(up, front, 25, 12))
        self.assertAlmostEqual(right[1], 0.0)   # the horizon stays level
        self.assertGreater(screen_up[1], 0.97)

    def test_turning_the_camera_equals_turning_the_model(self):
        """The framing samples turned models under the first camera; the turn moves the camera."""
        up, front = p.AXES['y']
        pivot, point = (0.01, 0.1, -0.02), (0.05, 0.2, 0.03)
        start = axes(p.orientation_data(up, front, 25, 12))
        for sign in (1.0, -1.0):
            moved = axes(p.orientation_data(up, front, 25 + sign * 37, 12))
            turned = p.rotate_about_axis(point, pivot, up, p.turn_angles(37, sign)[-1])
            for a, b in zip(moved, start):
                self.assertAlmostEqual(dot([q - c for q, c in zip(point, pivot)], a),
                                       dot([q - c for q, c in zip(turned, pivot)], b), places=12)

    def test_frame_rotation_matches_the_sampled_rotation(self):
        # RotateAboutAxis turns the model right-handed about +up (checked live: +1 degree moved
        # the camera yaw by -1 degree), so a clockwise turn steps by a negative angle.
        settings = p.turn_settings(degrees=90, step_deg=1)
        self.assertAlmostEqual(math.radians(-settings['sign'] * settings['frame_step_deg']),
                               p.turn_angles(1, settings['sign'])[-1])

    def test_rotation_is_right_handed(self):
        turned = p.rotate_about_axis((0, 0, 1), (0, 0, 0), (0, 1, 0), math.pi / 2)
        self.assertEqual([round(v, 9) + 0.0 for v in turned], [1, 0, 0])


class Projection(unittest.TestCase):
    def test_orthographic_is_the_view_transform(self):
        x, y = p.project_point(LIVE_TRANSFORM, LIVE_CENTRE)
        self.assertAlmostEqual(x, 1659.0, places=6)
        self.assertAlmostEqual(y, 735.5, places=6)

    def test_perspective_reproduces_the_solidworks_pixel(self):
        x, y = p.project_point(LIVE_TRANSFORM, LIVE_CENTRE, LIVE_EYE, LIVE_VIEW_PLANE)
        self.assertAlmostEqual(x, LIVE_PERSPECTIVE_CENTRE_X, places=3)
        self.assertAlmostEqual(y, 735.5, places=6)
        # Nearer points grow, farther ones shrink around the eye.
        near = p.project_point(LIVE_TRANSFORM, (0.05, 0.25, 0.04), LIVE_EYE, LIVE_VIEW_PLANE)
        far = p.project_point(LIVE_TRANSFORM, (0.05, 0.25, -0.04), LIVE_EYE, LIVE_VIEW_PLANE)
        self.assertGreater(abs(near[0] - LIVE_EYE[0]), abs(far[0] - LIVE_EYE[0]))

    def test_point_behind_the_eye_is_refused(self):
        with self.assertRaises(p.PresentationError) as caught:
            p.project_point(LIVE_TRANSFORM, LIVE_CENTRE, (1525.0, 735.5, 10.0), LIVE_VIEW_PLANE)
        self.assertEqual(caught.exception.code, 'CAMERA_INSIDE_MODEL')

    def test_full_turn_keeps_the_farthest_point_per_height(self):
        pivot, up = (0.0, 0.0, 0.0), (0.0, 1.0, 0.0)
        points = [(0.01, 0.0, 0.0), (0.03, 0.0, 0.0), (0.0, 0.0, -0.02), (0.01, 0.1, 0.0)]
        self.assertEqual(sorted(p.envelope_points(points, pivot, up, 360)), [(0.01, 0.1, 0.0), (0.03, 0.0, 0.0)])
        self.assertEqual(p.envelope_points(points, pivot, up, 90), points)


class Framing(unittest.TestCase):
    def solve(self, perspective, degrees=360.0):
        up, front = p.AXES['y']
        points = corners(ROBOT_LO, ROBOT_HI)
        pivot = [(a + b) / 2 for a, b in zip(ROBOT_LO, ROBOT_HI)]
        camera = FakeCamera(p.orientation_data(up, front, 25, 12), pivot, perspective)
        angles = p.turn_angles(degrees, 1.0)
        envelope = p.envelope_points(points, pivot, up, degrees)
        # A poor first guess: far too small and off centre.
        scale, bias, measured, history = p.solve_framing(
            camera, envelope, pivot, up, angles, LIVE_VIEWPORT, 0.9, 0.3, [0.05, -0.02, 0.0])
        return camera, points, pivot, up, scale, bias, measured, history

    def test_orthographic_turn_is_framed_in_two_measurements(self):
        _, _, _, _, _, _, measured, history = self.solve(False)
        self.assertTrue(p.framing_converged(measured, 0.9), measured)
        self.assertLessEqual(len(history), 2)

    def test_perspective_turn_converges(self):
        camera, _, _, _, _, _, measured, history = self.solve(True)
        self.assertTrue(p.framing_converged(measured, 0.9), measured)
        self.assertLessEqual(len(history), 4)

    def test_frame_holds_at_every_degree_of_the_turn(self):
        """Sampling every 5 degrees and keeping the envelope never clips a finer turn."""
        for perspective in (False, True):
            camera, points, pivot, up, scale, bias, _, _ = self.solve(perspective)
            transform, eye, view_plane = camera(scale, bias)
            fine = [-math.radians(angle) for angle in range(360)]
            box = p.turn_extents(transform, points, pivot, up, fine, eye, view_plane)
            measured = p.framing_measure(box, LIVE_VIEWPORT)
            self.assertFalse(measured['clipped'])
            self.assertLessEqual(measured['fill'], 0.9 * 1.005)

    def test_partial_turn_is_framed_for_its_own_angles(self):
        *_, measured, _ = self.solve(True, degrees=90.0)
        self.assertTrue(p.framing_converged(measured, 0.9), measured)


class Pacing(unittest.TestCase):
    def run_frames(self, costs, delay, stop_after=None):
        """Frame start times and durations when drawing frame i costs costs[i] seconds."""
        clock, starts, remaining = FakeClock(), [], iter(costs)

        def rotate():
            starts.append(clock.now)
            clock.now += next(remaining)

        stop = (lambda: False) if stop_after is None else (lambda: len(starts) >= stop_after)
        durations = p.run_turn(len(costs), delay, rotate, stop, clock=clock, sleep=clock.sleep)
        return starts, durations

    def test_frames_start_on_the_beat(self):
        starts, durations = self.run_frames([0.010] * 4, 0.033)
        self.assertEqual([round(s, 6) for s in starts], [0.0, 0.033, 0.066, 0.099])
        self.assertEqual(len(durations), 4)

    def test_a_slow_frame_is_followed_at_once_without_catching_up(self):
        starts, _ = self.run_frames([0.010, 0.050, 0.010, 0.010], 0.033)
        self.assertEqual([round(s, 6) for s in starts], [0.0, 0.033, 0.083, 0.116])

    def test_zero_delay_draws_back_to_back(self):
        starts, _ = self.run_frames([0.020] * 4, 0.0)
        self.assertEqual([round(s, 6) for s in starts], [0.0, 0.02, 0.04, 0.06])

    def test_stop_ends_before_the_next_frame(self):
        starts, durations = self.run_frames([0.010] * 4, 0.033, stop_after=2)
        self.assertEqual(len(starts), 2)
        self.assertEqual(len(durations), 2)

    def test_frame_statistics(self):
        stats = p.frame_stats([0.02, 0.03, 0.04], 0.033)
        self.assertEqual((stats['median'], stats['max'], stats['slower_than_delay']), (30.0, 40.0, 1))
        self.assertNotIn('slower_than_delay', p.frame_stats([0.02], 0.0))


class Stopping(unittest.TestCase):
    def tearDown(self):
        p._STOP.clear()
        p._RUNNING.clear()

    def test_stop_without_a_turn_does_not_arm_the_next_one(self):
        self.assertEqual(p.request_stop(), {'running': False, 'stop_requested': False})
        self.assertFalse(p._STOP.is_set())

    def test_stop_reaches_the_running_turn(self):
        p._RUNNING.update({'document': 'D:/a.SLDPRT', 'frames': 720, 'frames_done': 153})
        answer = p.request_stop()
        self.assertTrue(answer['stop_requested'])
        self.assertEqual(answer['frames_done'], 153)
        watch = p.StopWatch()
        self.assertTrue(watch())
        self.assertEqual(watch.reason, 'stop_request')

    def test_escape_in_solidworks_stops(self):
        with patch.object(p.StopWatch, '_escape', return_value=True):
            watch = p.StopWatch()
            self.assertTrue(watch())
        self.assertEqual(watch.reason, 'escape_key')


class Tool(unittest.TestCase):
    def automation(self):
        return SolidWorksAutomation.__new__(SolidWorksAutomation)

    def test_stop_answers_without_solidworks(self):
        result = self.automation().present_model(action='stop')
        self.assertTrue(result['success'])
        self.assertFalse(result['data']['running'])

    def test_arguments_are_checked_before_solidworks(self):
        with patch.object(SolidWorksAutomation, 'get_active_doc', side_effect=AssertionError('COM touched')):
            for arguments in ({'step_deg': 0}, {'action': 'spin'}, {'direction': 'left'}):
                result = self.automation().present_model(**arguments)
                self.assertFalse(result['success'])
                self.assertEqual(result['error_name'], 'INVALID_ARGUMENT')
            result = self.automation().present_model(action='prepare', document_path='relative/part.SLDPRT')
            self.assertEqual(result['error_name'], 'INVALID_PATH')

    def test_catalog_finds_the_turntable(self):
        for query in ('turntable', 'video', 'presentation', 'present'):
            names = [tool['name'] for tool in server._resolve_expert({'action': 'list', 'query': query})['data']['tools']]
            self.assertIn('present_model', names, query)

    def test_schema_fits_strict_clients(self):
        tool = server._full_tool('present_model')
        self.assertLessEqual(len(tool.description), 1024)
        self.assertFalse(tool.inputSchema['additionalProperties'])
        method = SolidWorksAutomation.present_model
        import inspect
        parameters = set(inspect.signature(method).parameters) - {'self'}
        self.assertEqual(set(tool.inputSchema['properties']) - {'execution_timeout_sec'}, parameters)
        for name, value in p.DEFAULTS.items():
            self.assertEqual(tool.inputSchema['properties'][name]['default'], value, name)

    def test_present_model_is_a_view_tool(self):
        self.assertNotIn('present_model', server.MUTATING_TOOLS)
        self.assertTrue(server._is_com_free('present_model', {'action': 'stop'}))
        self.assertFalse(server._is_com_free('present_model', {'action': 'start'}))
        self.assertFalse(server._is_com_free('present_model', {}))

    def call(self, arguments):
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(server, 'session_trace', SessionTrace(directory)), \
                patch.object(server.cad_executor, 'submit', side_effect=AssertionError('queued on the STA')):
            rendered = asyncio.run(server.call_tool('expert_tools', {'action': 'call', 'name': 'present_model',
                                                                     'arguments': arguments}))
        return rendered.content[0].text

    def test_stop_never_waits_for_the_cad_executor(self):
        text = self.call({'action': 'stop'})
        self.assertIn('[SUCCESS]', text)

    def test_misspelt_argument_is_named_without_the_schema(self):
        text = self.call({'stepdeg': 1})
        self.assertIn('stepdeg', text)
        self.assertNotIn('Failed validating', text)
        self.assertLess(len(text), 600)


if __name__ == '__main__':
    unittest.main()
