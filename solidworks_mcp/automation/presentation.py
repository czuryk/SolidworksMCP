"""Turntable presentation of the active model for screen recording (present_model).

prepare frames the model for the whole turn and shows the first frame; start does the same
(or reuses a prepared frame) and turns the view about the model's vertical axis in equal
steps; stop ends a running turn from any thread without COM; restore returns the view saved
before the first presentation of the document.

Measured on SOLIDWORKS 2026 with a multi-body part in a 4K view: assigning
IModelView.Orientation3 costs about 40 ms before anything is drawn, while
IModelView.RotateAboutAxis plus one redraw costs about 17 ms. The turn therefore steps with
RotateAboutAxis and assigns the exact orientation once at the end. IModelView.Transform maps
model points to view pixels; in perspective, GetEyePoint and GetViewPlaneDistance complete it
exactly (project_point), so the frame for the whole turn is computed without moving the
camera through the turn.
"""

from __future__ import annotations

import ctypes
import logging
import math
import statistics
import threading
import time
from contextlib import contextmanager

from .com_utils import (_exe_name_for_pid, array_r8, build_view_orientation_data, com_get, cross,
                        dot, normalize, resolve_solidworks_constant, transform_point, typed)
from .runtime import atomic_json_write, default_state_dir

logger = logging.getLogger(__name__)

ACTIONS = ('start', 'prepare', 'stop', 'restore')
# Vertical axis of the model and the side the camera faces at yaw 0 (front view).
AXES = {'y': ((0.0, 1.0, 0.0), (0.0, 0.0, 1.0)),
        'z': ((0.0, 0.0, 1.0), (0.0, -1.0, 0.0))}
# 33 ms is 30 frames per second, the rate screen recorders capture (or half of it), so every
# recorded frame advances by the same angle; SOLIDWORKS needed about 21 ms per frame above.
DEFAULTS = {'degrees': 360.0, 'step_deg': 0.5, 'delay_ms': 33.0, 'direction': 'clockwise',
            'start_yaw_deg': 25.0, 'elevation_deg': 12.0, 'perspective': True,
            'perspective_distance': 3.0, 'fill': 0.9, 'up_axis': 'y', 'pivot': 'center',
            'hold_before_sec': 2.0, 'hold_after_sec': 2.0, 'hide_helpers': True}
# name: (minimum, maximum, minimum excluded)
LIMITS = {'degrees': (0.0, 3600.0, True), 'step_deg': (0.05, 10.0, False),
          'delay_ms': (0.0, 1000.0, False), 'start_yaw_deg': (-3600.0, 3600.0, False),
          'elevation_deg': (-60.0, 60.0, False), 'perspective_distance': (1.0, 50.0, False),
          'fill': (0.3, 0.98, False), 'hold_before_sec': (0.0, 30.0, False),
          'hold_after_sec': (0.0, 30.0, False)}
CHOICES = {'direction': ('clockwise', 'counterclockwise'), 'up_axis': tuple(AXES),
           'pivot': ('center', 'origin')}
FLAGS = ('perspective', 'hide_helpers')
MAX_RUNTIME_SEC = 1800.0   # Runtime hint of one executor operation.
MIN_FRAME_SEC = 0.010      # Fastest measured frame; bounds the duration estimate.
SAMPLE_STEP_DEG = 5.0      # Angular sampling of the turn when framing it.
FILL_TOLERANCE = 0.004     # Relative fill error accepted by the framing.
CENTER_TOLERANCE = 0.003   # Centre offset accepted by the framing, share of the viewport.
FRAMING_ITERATIONS = 6
PROGRESS_EVERY_SEC = 0.25
VK_ESCAPE = 0x1B

_STOP = threading.Event()
_LOCK = threading.Lock()
_RUNNING = {}      # Facts of the running turn for the COM-free stop answer.
_PREPARED = {}     # The last prepared frame, reused by start without moving the camera.


class PresentationError(Exception):
    def __init__(self, code, message, **details):
        super().__init__(message)
        self.code = code
        self.details = details


def request_stop():
    """COM-free: ask the running turn to stop after its current frame."""
    with _LOCK:
        running = dict(_RUNNING)
        if running:
            _STOP.set()
    return {'running': bool(running), 'stop_requested': bool(running), **running}


# ---------------------------------------------------------------------------
# Settings and geometry (COM-free)
# ---------------------------------------------------------------------------

def turn_settings(pivot_mm=None, **values):
    """Validated settings with defaults, frame count and the planned turn time."""
    settings = dict(DEFAULTS)
    settings.update({key: value for key, value in values.items() if value is not None})
    if pivot_mm is not None:
        if (not isinstance(pivot_mm, (list, tuple)) or len(pivot_mm) != 3 or
                any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v)
                    or abs(v) > 1e6 for v in pivot_mm)):
            raise PresentationError('INVALID_ARGUMENT', 'pivot_mm must be three finite numbers [x, y, z] in mm',
                                    parameter='pivot_mm')
        pivot_mm = tuple(float(v) for v in pivot_mm)
    settings['pivot_mm'] = pivot_mm
    for name, (low, high, exclusive) in LIMITS.items():
        value = settings[name]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise PresentationError('INVALID_ARGUMENT', f'{name} must be a finite number', parameter=name)
        if value > high or value < low or (exclusive and value <= low):
            bound = f'above {low:g}' if exclusive else f'at least {low:g}'
            raise PresentationError('INVALID_ARGUMENT', f'{name} must be {bound} and at most {high:g}',
                                    parameter=name, value=value)
        settings[name] = float(value)
    for name, options in CHOICES.items():
        if settings[name] not in options:
            raise PresentationError('INVALID_ARGUMENT', f'{name} must be one of: ' + ', '.join(options),
                                    parameter=name, value=settings[name])
    for name in FLAGS:
        if not isinstance(settings[name], bool):
            raise PresentationError('INVALID_ARGUMENT', f'{name} must be true or false', parameter=name)
    frames = max(1, math.ceil(settings['degrees'] / settings['step_deg'] - 1e-9))
    holds = settings['hold_before_sec'] + settings['hold_after_sec']
    shortest = frames * max(settings['delay_ms'] / 1000.0, MIN_FRAME_SEC) + holds
    if shortest > MAX_RUNTIME_SEC:
        raise PresentationError(
            'PRESENTATION_TOO_LONG',
            f'The turn would take at least {shortest:.0f} s; one presentation may last {MAX_RUNTIME_SEC:.0f} s',
            frames=frames, recommended_actions=['Increase step_deg, lower delay_ms or turn fewer degrees'])
    settings['frames'] = frames
    settings['frame_step_deg'] = settings['degrees'] / frames
    settings['sign'] = 1.0 if settings['direction'] == 'clockwise' else -1.0
    settings['planned_turn_sec'] = round(frames * settings['delay_ms'] / 1000.0, 2)
    return settings


def camera_toward(up, front, yaw_deg, elevation_deg):
    """Unit vector from the model toward the camera; yaw turns from the front toward the right side."""
    right = cross(up, front)
    yaw, elevation = math.radians(yaw_deg), math.radians(elevation_deg)
    return normalize(tuple(math.cos(elevation) * (math.cos(yaw) * f + math.sin(yaw) * r)
                           + math.sin(elevation) * u for u, f, r in zip(up, front, right)))


def orientation_data(up, front, yaw_deg, elevation_deg):
    """IModelView.Orientation3 ArrayData of the camera at this yaw and elevation."""
    toward = camera_toward(up, front, yaw_deg, elevation_deg)
    return build_view_orientation_data([-value for value in toward], up)


def rotate_about_axis(point, pivot, axis, angle):
    """Right-handed rotation of a point by angle (radians) about the line through pivot along axis."""
    offset = [p - c for p, c in zip(point, pivot)]
    cos_a, sin_a = math.cos(angle), math.sin(angle)
    turned = cross(axis, offset)
    along = dot(axis, offset) * (1.0 - cos_a)
    return tuple(c + o * cos_a + t * sin_a + a * along
                 for c, o, t, a in zip(pivot, offset, turned, axis))


def project_point(transform, point, eye=None, view_plane=None):
    """View pixels of a model point: IModelView.Transform, then the perspective of the eye if any.

    In perspective SOLIDWORKS keeps the orthographic Transform and divides by the depth
    behind the eye (GetEyePoint, screen space) with GetViewPlaneDistance as focal length;
    this reproduces MathPoint.MultiplyTransform(view.Transform) to the pixel.
    """
    x, y, z = transform_point(transform, point)
    if eye is None:
        return x, y
    depth = z - eye[2]
    if depth <= 1e-9:
        raise PresentationError('CAMERA_INSIDE_MODEL', 'Part of the model lies behind the perspective eye',
                                recommended_actions=['Raise perspective_distance or set perspective=false'])
    ratio = view_plane / depth
    return eye[0] + (x - eye[0]) * ratio, eye[1] + (y - eye[1]) * ratio


def turn_angles(degrees, sign):
    """Model rotations (radians, about the up axis) during the turn, relative to the first frame.

    The camera yaw grows by sign*degrees; in the camera frame the model turns the other way.
    """
    span = min(float(degrees), 360.0)
    count = max(2, math.ceil(span / SAMPLE_STEP_DEG) + 1)
    return [-sign * math.radians(span * index / (count - 1)) for index in range(count)]


def envelope_points(points, pivot, axis, degrees):
    """Points that bound a full turn: per height along the axis, the one farthest from it.

    Over a whole turn every point sweeps a circle; the circle of a nearer point at the same
    height lies inside the farther one in any projection, so it cannot set the frame.
    A partial turn keeps every point.
    """
    if degrees < 360.0:
        return list(points)
    farthest = {}
    for point in points:
        offset = [p - c for p, c in zip(point, pivot)]
        height = dot(offset, axis)
        radius = dot(offset, offset) - height * height
        key = round(height, 6)
        if key not in farthest or radius > farthest[key][0]:
            farthest[key] = (radius, point)
    return [point for _, point in farthest.values()]


def turn_extents(transform, points, pivot, axis, angles, eye=None, view_plane=None):
    """Pixel box [x0, y0, x1, y1] of every point at every sampled rotation of the turn."""
    xs, ys = [], []
    for angle in angles:
        for point in points:
            x, y = project_point(transform, rotate_about_axis(point, pivot, axis, angle), eye, view_plane)
            xs.append(x)
            ys.append(y)
    return [min(xs), min(ys), max(xs), max(ys)]


def framing_measure(box, rect):
    """Dominant fill and centre offset (share of the viewport) of a pixel box."""
    width, height = rect[2] - rect[0], rect[3] - rect[1]
    fill = max((box[2] - box[0]) / width, (box[3] - box[1]) / height)
    offset = (((box[0] + box[2]) - (rect[0] + rect[2])) / (2 * width),
              ((box[1] + box[3]) - (rect[1] + rect[3])) / (2 * height))
    clipped = box[0] < rect[0] - 1 or box[1] < rect[1] - 1 or box[2] > rect[2] + 1 or box[3] > rect[3] + 1
    return {'fill': fill, 'offset': offset, 'clipped': clipped}


def framing_correction(box, rect, pivot_px, fill, pixels_per_unit):
    """Zoom ratio and pivot shift (view units) that bring box to fill of rect, centred.

    Zooming scales the image about the pivot; a shift of the pivot moves it by
    pixels_per_unit per view unit (screen y grows downwards, view y upwards).
    """
    measured = framing_measure(box, rect)
    ratio = fill / measured['fill']
    centre = ((box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0)
    target = ((rect[0] + rect[2]) / 2.0, (rect[1] + rect[3]) / 2.0)
    zoomed = [p + ratio * (c - p) for p, c in zip(pivot_px, centre)]
    return ratio, ((target[0] - zoomed[0]) / pixels_per_unit, -(target[1] - zoomed[1]) / pixels_per_unit)


def framing_converged(measured, fill):
    return (abs(measured['fill'] / fill - 1.0) <= FILL_TOLERANCE and not measured['clipped'] and
            max(abs(value) for value in measured['offset']) <= CENTER_TOLERANCE)


def solve_framing(measure, points, pivot, axis, angles, rect, fill, scale, bias,
                  iterations=FRAMING_ITERATIONS):
    """Zoom and pivot position (view units) that fit the whole turn to `fill` of rect, centred.

    measure(scale, bias) shows the first frame with that zoom and pivot position and returns
    (Transform ArrayData, eye or None, view-plane distance or None). Orthographic framing is
    exact after one correction; perspective needs two or three because the eye stays fixed on
    the screen while the zoom and the pivot move.
    """
    history = []
    measured = None
    for iteration in range(1, iterations + 1):
        transform, eye, view_plane = measure(scale, bias)
        box = turn_extents(transform, points, pivot, axis, angles, eye, view_plane)
        measured = framing_measure(box, rect)
        history.append(round(measured['fill'], 4))
        if framing_converged(measured, fill) or iteration == iterations:
            break
        pixels_per_unit = transform[12] / scale
        if eye is not None:
            pixels_per_unit *= view_plane / (transform_point(transform, pivot)[2] - eye[2])
        ratio, shift = framing_correction(box, rect, project_point(transform, pivot, eye, view_plane),
                                          fill, pixels_per_unit)
        scale *= ratio
        bias = [bias[0] + shift[0], bias[1] + shift[1], bias[2]]
    return scale, bias, measured, history


def run_turn(frames, delay_sec, rotate, should_stop, *, clock=time.perf_counter, sleep=time.sleep,
             on_frame=None):
    """Draw up to `frames` steps on a beat of delay_sec; the duration of every frame in seconds.

    Frames start on the beat, so drawing time is part of the delay and late sleeps do not add
    up. A frame that ends after the next beat moves the beat to its end: the next frame
    follows at once and the lost time is not caught up, so every frame keeps the same angle,
    which a screen recording shows as even motion.
    """
    durations = []
    beat = clock()
    for index in range(1, frames + 1):
        if should_stop():
            break
        started = clock()
        rotate()
        ended = clock()
        durations.append(ended - started)
        if on_frame is not None:
            on_frame(index)
        beat = max(beat + delay_sec, ended)
        while True:
            remaining = beat - clock()
            if remaining <= 0:
                break
            sleep(min(remaining, 0.05))
    return durations


def frame_stats(durations, delay_sec):
    """Drawing time per frame in ms; with a delay, how many frames took longer than it."""
    if not durations:
        return {}
    ordered = sorted(durations)
    stats = {'median': round(1000 * statistics.median(ordered), 1),
             'p95': round(1000 * ordered[min(len(ordered) - 1, int(0.95 * len(ordered)))], 1),
             'max': round(1000 * ordered[-1], 1)}
    if delay_sec > 0:
        stats['slower_than_delay'] = sum(1 for value in durations if value > delay_sec)
    return stats


# ---------------------------------------------------------------------------
# Window and key helpers
# ---------------------------------------------------------------------------

@contextmanager
def physical_pixels():
    """Per-monitor DPI awareness for this thread: Win32 rectangles in the pixels of IModelView.Transform."""
    setter = getattr(ctypes.windll.user32, 'SetThreadDpiAwarenessContext', None)
    previous = None
    if setter is not None:
        setter.restype = ctypes.c_void_p
        setter.argtypes = [ctypes.c_void_p]
        previous = setter(ctypes.c_void_p(-4))   # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2
    try:
        yield
    finally:
        if setter is not None and previous:
            setter(ctypes.c_void_p(previous))


def viewport_rect(automation, view):
    """Visible graphics area in view pixels: the client area without the panes that cover it."""
    import win32gui
    handle = int(com_get(view, 'GetViewHWndx64'))
    frame = automation._find_sw_frame_window()
    with physical_pixels():
        origin = win32gui.ClientToScreen(handle, (0, 0))
        _, _, width, height = win32gui.GetClientRect(handle)
        rect = [0, 0, int(width), int(height)]
        children = []
        if frame:
            win32gui.EnumChildWindows(frame, lambda child, items: items.append(child), children)
        for child in children:
            try:
                if not win32gui.IsWindowVisible(child):
                    continue
                title = win32gui.GetWindowText(child)
                left, top, right, bottom = win32gui.GetWindowRect(child)
            except Exception:
                continue
            left, right = left - origin[0], right - origin[0]
            top, bottom = top - origin[1], bottom - origin[1]
            if right <= 0 or left >= width or bottom <= 0 or top >= height:
                continue
            if title == 'Tree Container Wnd' and left < width / 2:
                rect[0] = max(rect[0], right)
            elif title == 'Auto Hider' and left > width / 2:
                rect[2] = min(rect[2], left)
            elif title == 'swCmdMgr' and top <= 0 and bottom < height / 3:
                rect[1] = max(rect[1], bottom)
    return {'rect': rect, 'client': [int(width), int(height)]}


class StopWatch:
    """A stop request (present_model action=stop) or Esc pressed while SOLIDWORKS has the focus."""

    def __init__(self):
        self.reason = None
        self._foreground = {}

    def __call__(self):
        if self.reason is None:
            if _STOP.is_set():
                self.reason = 'stop_request'
            elif self._escape():
                self.reason = 'escape_key'
        return self.reason is not None

    def _escape(self):
        try:
            import win32api
            import win32gui
            import win32process
            if not win32api.GetAsyncKeyState(VK_ESCAPE) & 0x8000:
                return False
            window = win32gui.GetForegroundWindow()
            if window not in self._foreground:
                pid = win32process.GetWindowThreadProcessId(window)[1]
                self._foreground[window] = _exe_name_for_pid(pid) == 'sldworks.exe'
            return self._foreground[window]
        except Exception:
            return False


# ---------------------------------------------------------------------------
# Saved original views
# ---------------------------------------------------------------------------

def _state_path():
    return default_state_dir() / 'presentation-views.json'


def _read_saved():
    import json
    try:
        data = json.loads(_state_path().read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _document_key(automation, doc):
    path = automation._get_doc_path(doc) or ''
    return path.casefold() if path else 'unsaved:' + str(automation._get_doc_title(doc))


# ---------------------------------------------------------------------------
# COM operations
# ---------------------------------------------------------------------------

class PresentationOperations:
    """present_model: turntable presentation of the active part or assembly."""

    def present_model(self, action='start', document_path=None, degrees=None, step_deg=None,
                      delay_ms=None, direction=None, start_yaw_deg=None, elevation_deg=None,
                      perspective=None, perspective_distance=None, fill=None, up_axis=None,
                      pivot=None, pivot_mm=None, hold_before_sec=None, hold_after_sec=None,
                      hide_helpers=None):
        """Frame the model for a whole turn and turn it in equal steps for screen recording.

        Args:
            action: start (frame and turn), prepare (first frame only), stop (end a running
                turn; COM-free), restore (the view saved before the first presentation).
            document_path: saved part or assembly to activate or open first.
            degrees: total turn; step_deg: angle per frame; delay_ms: time from one frame to
                the next, drawing included.
            direction: clockwise or counterclockwise, the model seen from above.
            start_yaw_deg / elevation_deg: camera of the first frame (0 = front view).
            perspective / perspective_distance: SolidWorks perspective, in object sizes.
            fill: largest share of the viewport the model takes during the turn.
            up_axis: vertical model axis (y or z); pivot: center of the bodies or origin;
                pivot_mm: a point of the turn axis in model mm instead (its height is ignored).
            hold_before_sec / hold_after_sec: still frames around the turn.
            hide_helpers: hide planes, sketches, axes and origins.
        """
        if action == 'stop':
            data = request_stop()
            message = ('Stop requested; the turn ends after its current frame' if data['running']
                       else 'No presentation is running')
            return self._result(True, message, data={**data, 'action': 'stop'})
        try:
            if action not in ACTIONS:
                raise PresentationError('INVALID_ARGUMENT', 'action must be one of: ' + ', '.join(ACTIONS),
                                        parameter='action')
            # Arguments are checked before SolidWorks is touched.
            settings = None if action == 'restore' else turn_settings(
                degrees=degrees, step_deg=step_deg, delay_ms=delay_ms, direction=direction,
                start_yaw_deg=start_yaw_deg, elevation_deg=elevation_deg, perspective=perspective,
                perspective_distance=perspective_distance, fill=fill, up_axis=up_axis, pivot=pivot,
                pivot_mm=pivot_mm, hold_before_sec=hold_before_sec, hold_after_sec=hold_after_sec,
                hide_helpers=hide_helpers)
            doc = self._presentation_document(document_path)
            if action == 'restore':
                return self._result(True, 'View restored', data=self._restore_presentation_view(doc))
            return self._present(doc, action, settings)
        except PresentationError as exc:
            details = dict(exc.details)
            actions = details.pop('recommended_actions', None)
            return self._error(exc.code, str(exc), recoverable=True, details=details or None,
                               recommended_actions=actions)
        except Exception as exc:
            logger.exception('present_model failed')
            return self._error('PRESENTATION_FAILED', f'{type(exc).__name__}: {exc}', recoverable=True,
                               com_hresult=getattr(exc, 'hresult', None),
                               recommended_actions=['present_model(action="restore") returns the saved view'])

    # -- document and geometry --------------------------------------------------------------

    def _presentation_document(self, document_path):
        if document_path:
            from pathlib import Path
            if not Path(document_path).is_absolute():
                raise PresentationError('INVALID_PATH', 'document_path must be absolute', parameter='document_path')
            from .shape_observation import activate_target
            from ..shape_program import ProgramError
            try:
                activate_target(self, document_path)
            except ProgramError as exc:
                raise PresentationError(exc.code, str(exc), document_path=str(document_path)) from exc
        doc, error = self.get_active_doc()
        if error:
            raise PresentationError('NO_ACTIVE_DOCUMENT', error.get('message', 'No document is open'),
                                    recommended_actions=['Open the part or pass document_path'])
        if int(com_get(doc, 'GetType', default=0) or 0) not in (1, 2):
            raise PresentationError('PART_OR_ASSEMBLY_REQUIRED', 'Open a part or an assembly to present')
        if com_get(doc, 'ActiveView', default=None) is None:
            raise PresentationError('NO_ACTIVE_VIEW', 'The document has no model view')
        return doc

    def _presentation_points(self, doc):
        """Corners of the boxes of everything visible: bodies of a part, components of an assembly."""
        points = []
        if int(com_get(doc, 'GetType', default=0) or 0) == 1:
            for body_type in (0, 1):   # solid and surface bodies
                # Visible bodies in one call and typed GetBodyBox: 0.7 s instead of 2.3 s for 46 bodies.
                for body in com_get(doc, 'GetBodies2', body_type, True, default=None) or []:
                    typed_body = typed(body, 'IBody2')
                    box = (typed_body.GetBodyBox() if typed_body is not None
                           else com_get(body, 'GetBodyBox', default=None))
                    points.extend(self._bbox_corners(box))
        else:
            for component in com_get(doc, 'GetComponents', False, default=None) or []:
                if bool(com_get(component, 'IsSuppressed', default=False)) or \
                        bool(com_get(component, 'IsHidden', True, default=False)):
                    continue
                points.extend(self._bbox_corners(com_get(component, 'GetBox', False, False, default=None)))
            if not points:
                points = self._bbox_corners(com_get(doc, 'GetBox', 0, default=None))
        points = [tuple(float(value) for value in point) for point in points]
        if not self._points_have_extent(points):
            raise PresentationError('NOTHING_VISIBLE', 'The document shows no body with an extent',
                                    recommended_actions=['Show the bodies or components to present'])
        return points

    @staticmethod
    def _turn_geometry(points, settings):
        up, front = AXES[settings['up_axis']]
        lo = [min(point[axis] for point in points) for axis in range(3)]
        hi = [max(point[axis] for point in points) for axis in range(3)]
        centre = [(a + b) / 2.0 for a, b in zip(lo, hi)]
        if settings.get('pivot_mm') is not None:
            # A point of the axis; it keeps the height of the bodies' centre along the axis.
            point = [value / 1000.0 for value in settings['pivot_mm']]
            centre = [p + u * (dot(up, centre) - dot(up, point)) for p, u in zip(point, up)]
        elif settings['pivot'] == 'origin':
            centre = [u * dot(up, centre) for u in up]
        radius = max(math.sqrt(max(0.0, dot(d, d) - dot(d, up) ** 2))
                     for d in ([p - c for p, c in zip(point, centre)] for point in points))
        axial = [index for index, value in enumerate(up) if value]
        # A box around the swept cylinder for the first SolidWorks zoom.
        low = [lo[i] if i in axial else centre[i] - radius for i in range(3)]
        high = [hi[i] if i in axial else centre[i] + radius for i in range(3)]
        return {'up': up, 'front': front, 'pivot': centre, 'radius': radius, 'sweep_box': [low, high]}

    # -- camera ----------------------------------------------------------------------------------

    def _place_camera(self, doc, view, math_util, geometry, yaw, elevation, scale, bias):
        """Orientation, zoom and the pivot at bias in view space, drawn once."""
        data = orientation_data(geometry['up'], geometry['front'], yaw, elevation)
        rotated = [sum(geometry['pivot'][row] * data[row * 3 + column] for row in range(3))
                   for column in range(3)]
        translation = [b - value * scale for b, value in zip(bias, rotated)]
        view.EnableGraphicsUpdate = False
        try:
            view.Orientation3 = math_util.CreateTransform(array_r8(data))
            if abs(float(view.Scale2) - scale) > 1e-12 * max(1.0, scale):
                view.Scale2 = scale
            # Scale2 rewrites Translation3 on SOLIDWORKS 2026: the pivot is assigned last.
            view.Translation3 = math_util.CreateVector(array_r8(translation))
        finally:
            view.EnableGraphicsUpdate = True
        doc.GraphicsRedraw2()
        return data

    @staticmethod
    def _set_perspective(view, settings):
        if settings['perspective']:
            if not bool(com_get(view, 'HasPerspective')):
                com_get(view, 'AddPerspective')
            view.ObjectSizesAway = settings['perspective_distance']
            if not bool(com_get(view, 'HasPerspective')):
                raise PresentationError('PERSPECTIVE_UNAVAILABLE', 'SolidWorks did not turn perspective on',
                                        recommended_actions=['Repeat with perspective=false'])
        elif bool(com_get(view, 'HasPerspective')):
            com_get(view, 'RemovePerspective')

    def _frame_turn(self, doc, view, typed_view, math_util, settings, geometry, points):
        """Zoom and pivot position at which the whole turn fills `fill` of the viewport, centred."""
        if bool(com_get(view, 'HasPerspective')):
            com_get(view, 'RemovePerspective')
        # SOLIDWORKS centres a ViewZoomTo2 box in the visible graphics area: a sane first frame.
        start = orientation_data(geometry['up'], geometry['front'], settings['start_yaw_deg'],
                                 settings['elevation_deg'])
        view.Orientation3 = math_util.CreateTransform(array_r8(start))
        self._apply_zoom_bbox_m(doc, geometry['sweep_box'][0], geometry['sweep_box'][1], margin=0.05)
        scale = float(view.Scale2)
        rotated = math_util.CreatePoint(array_r8(geometry['pivot'])).MultiplyTransform(view.Orientation3).ArrayData
        bias = [t + p * scale for t, p in zip(view.Translation3.ArrayData, rotated)]
        self._set_perspective(view, settings)
        viewport = viewport_rect(self, view)
        rect = viewport['rect']
        if rect[2] - rect[0] < 200 or rect[3] - rect[1] < 120:
            raise PresentationError('VIEWPORT_TOO_SMALL', 'The SolidWorks graphics area is hidden or too small',
                                    viewport_px=rect,
                                    recommended_actions=['Restore the SolidWorks window and repeat'])

        def measure(zoom, pivot_at):
            self._place_camera(doc, view, math_util, geometry, settings['start_yaw_deg'],
                               settings['elevation_deg'], zoom, pivot_at)
            if not settings['perspective']:
                return list(view.Transform.ArrayData), None, None
            return (list(view.Transform.ArrayData), [float(value) for value in typed_view.GetEyePoint()],
                    float(typed_view.GetViewPlaneDistance()))

        angles = turn_angles(settings['degrees'], settings['sign'])
        points = envelope_points(points, geometry['pivot'], geometry['up'], settings['degrees'])
        scale, bias, measured, history = solve_framing(
            measure, points, geometry['pivot'], geometry['up'], angles, rect, settings['fill'], scale, bias)
        if measured['clipped'] or abs(measured['fill'] / settings['fill'] - 1.0) > 0.03:
            raise PresentationError('FRAMING_FAILED', 'The turn could not be framed in the viewport',
                                    fill=round(measured['fill'], 4), iterations=history, viewport_px=rect)
        return {'scale': scale, 'bias': bias, 'viewport': viewport, 'start_orientation': list(start),
                'fill': round(measured['fill'], 4),
                'center_offset': [round(value, 4) for value in measured['offset']],
                'iterations': len(history)}

    # -- presentation ----------------------------------------------------------------------------

    def _present(self, doc, action, settings):
        view = doc.ActiveView
        typed_view = typed(view, 'IModelView')
        math_util = typed(com_get(self._sw_app, 'GetMathUtility'), 'IMathUtility')
        if typed_view is None or math_util is None:
            raise PresentationError('TYPED_INTERFACE_UNAVAILABLE', 'Typed IModelView/IMathUtility unavailable')
        key = _document_key(self, doc)
        saved_view = self._save_presentation_view(doc, view, key)
        warnings = []
        doc.ClearSelection2(True)
        if settings['hide_helpers'] and not self._hide_helpers(doc):
            warnings.append({'code': 'HELPERS_VISIBLE', 'message': 'Planes and sketches could not be hidden'})
        stamp = int(com_get(doc, 'GetUpdateStamp', default=0) or 0)
        geometry, framing = self._reuse_prepared(view, key, settings, stamp)
        reused = framing is not None
        if framing is None:
            points = self._presentation_points(doc)
            geometry = self._turn_geometry(points, settings)
            framing = self._frame_turn(doc, view, typed_view, math_util, settings, geometry, points)
        with _LOCK:
            _PREPARED.clear()
            _PREPARED.update({'key': key, 'settings': _framing_key(settings), 'framing': framing,
                              'geometry': geometry, 'stamp': stamp, 'scale': float(view.Scale2)})
        camera = {'start_yaw_deg': settings['start_yaw_deg'], 'elevation_deg': settings['elevation_deg'],
                  'perspective': settings['perspective'],
                  'perspective_distance': settings['perspective_distance'] if settings['perspective'] else None,
                  'up_axis': settings['up_axis'],
                  'pivot': 'pivot_mm' if settings.get('pivot_mm') is not None else settings['pivot'],
                  'pivot_mm': [round(1000 * value, 2) for value in geometry['pivot']]}
        frame_facts = {'fill_target': settings['fill'], 'fill': framing['fill'],
                       'center_offset': framing['center_offset'], 'viewport_px': framing['viewport']['rect'],
                       'reused_prepared_frame': reused, 'iterations': framing['iterations']}
        data = {'action': action, 'document': self._get_doc_path(doc) or self._get_doc_title(doc),
                'camera': camera, 'framing': frame_facts, 'original_view_saved': saved_view,
                'restore': 'present_model(action="restore") returns the view saved before the presentation'}
        if warnings:
            data['warnings'] = warnings
        if action == 'prepare':
            data.update(status='PREPARED', turn={
                'degrees': settings['degrees'], 'frames': settings['frames'],
                'step_deg': round(settings['frame_step_deg'], 6), 'delay_ms': settings['delay_ms'],
                'planned_turn_sec': settings['planned_turn_sec']})
            return self._result(True, 'First frame ready; start turns the model from here', data=data)
        data.update(self._turn(doc, view, typed_view, math_util, settings, geometry, framing))
        stopped = data['status'] == 'STOPPED'
        return self._result(True, 'Presentation stopped' if stopped else 'Presentation finished', data=data)

    def _turn(self, doc, view, typed_view, math_util, settings, geometry, framing):
        frames, step = settings['frames'], settings['frame_step_deg']
        delay = settings['delay_ms'] / 1000.0
        angle = math.radians(-settings['sign'] * step)   # RotateAboutAxis turns the model, not the camera.
        pivot, up = geometry['pivot'], geometry['up']
        stop = StopWatch()
        started_at = time.time()
        expected = settings['hold_before_sec'] + settings['planned_turn_sec'] + settings['hold_after_sec']
        last_report = [0.0]
        document = self._get_doc_path(doc) or self._get_doc_title(doc)

        def report(stage, completed=None, force=False):
            now = time.monotonic()
            if not force and now - last_report[0] < PROGRESS_EVERY_SEC:
                return
            last_report[0] = now
            self._runtime.record_progress(stage, completed=completed, total=frames, unit='frames',
                                          expected_total_sec=expected, operation_started_at=started_at)

        def on_frame(index):
            with _LOCK:
                _RUNNING['frames_done'] = index
            report('presentation_turn', index)

        def rotate():
            view.EnableGraphicsUpdate = False
            try:
                typed_view.RotateAboutAxis(angle, pivot[0], pivot[1], pivot[2], up[0], up[1], up[2])
            finally:
                view.EnableGraphicsUpdate = True
            doc.GraphicsRedraw2()
            try:
                import pythoncom
                pythoncom.PumpWaitingMessages()
            except Exception:
                pass

        cursor = None
        try:
            cursor = bool(typed_view.SuppressWaitCursorDuringRedraw)
            typed_view.SuppressWaitCursorDuringRedraw = True
        except Exception:
            cursor = None
        with _LOCK:
            _STOP.clear()
            _RUNNING.clear()
            _RUNNING.update({'document': document, 'frames': frames, 'frames_done': 0,
                             'started_at': round(started_at, 3)})
        durations = []
        turn_started = turn_elapsed = None
        try:
            report('presentation_hold_before', 0, force=True)
            self._hold(settings['hold_before_sec'], stop)
            turn_started = time.perf_counter()
            if not stop():
                durations = run_turn(frames, delay, rotate, stop, on_frame=on_frame)
            turn_elapsed = time.perf_counter() - turn_started
            done = len(durations)
            drift = self._finish_orientation(doc, view, math_util, settings, geometry, framing, done)
            if stop.reason is None:
                report('presentation_hold_after', done, force=True)
                self._hold(settings['hold_after_sec'], stop)
        finally:
            with _LOCK:
                _RUNNING.clear()
                _STOP.clear()
            view.EnableGraphicsUpdate = True
            if cursor is not None:
                try:
                    typed_view.SuppressWaitCursorDuringRedraw = cursor
                except Exception:
                    pass
        done = len(durations)
        fps = done / turn_elapsed if done and turn_elapsed else None
        result = {'status': 'STOPPED' if stop.reason else 'COMPLETED', 'stopped_by': stop.reason,
                  'turn': {'degrees': settings['degrees'], 'degrees_done': round(done * step, 3),
                           'direction': settings['direction'], 'step_deg': round(step, 6),
                           'frames': frames, 'frames_done': done},
                  'timing': {'delay_ms': settings['delay_ms'], 'planned_turn_sec': settings['planned_turn_sec'],
                             'turn_sec': round(turn_elapsed, 2) if turn_elapsed else 0.0,
                             'frames_per_sec': round(fps, 1) if fps else None,
                             'frame_ms': frame_stats(durations, delay),
                             'elapsed_sec': round(time.time() - started_at, 2)},
                  'end_orientation_correction': drift}
        if delay > 0 and durations and statistics.median(durations) > delay:
            result.setdefault('warnings', []).append({
                'code': 'FRAMES_SLOWER_THAN_DELAY',
                'message': 'SolidWorks draws a frame slower than delay_ms: the turn ran slower than planned; '
                           'a larger step_deg keeps the speed'})
        return result

    def _hold(self, seconds, stop):
        until = time.perf_counter() + seconds
        while not stop():
            remaining = until - time.perf_counter()
            if remaining <= 0:
                return
            time.sleep(min(remaining, 0.05))

    def _finish_orientation(self, doc, view, math_util, settings, geometry, framing, done):
        """Assign the exact orientation of the last frame when the stepped one drifted from it."""
        yaw = settings['start_yaw_deg'] + settings['sign'] * done * settings['frame_step_deg']
        expected = orientation_data(geometry['up'], geometry['front'], yaw, settings['elevation_deg'])
        actual = list(view.Orientation3.ArrayData)
        drift = max(abs(a - b) for a, b in zip(actual[:9], expected[:9]))
        if drift > 1e-7:
            self._place_camera(doc, view, math_util, geometry, yaw, settings['elevation_deg'],
                               framing['scale'], framing['bias'])
        return {'max_matrix_error': float(f'{drift:.3g}'), 'reassigned': drift > 1e-7}

    def _reuse_prepared(self, view, key, settings, stamp):
        """(geometry, frame) of the last prepare or turn when nothing changed since: start does not jump.

        The camera must still show the first frame, the window must have the same size and the
        model the same update stamp; otherwise (None, None) and the turn is framed again.
        """
        with _LOCK:
            prepared = dict(_PREPARED)
        if (not prepared or prepared['key'] != key or prepared['settings'] != _framing_key(settings)
                or prepared['stamp'] != stamp):
            return None, None
        framing = prepared['framing']
        try:
            same_view = max(abs(a - b) for a, b in zip(list(view.Orientation3.ArrayData)[:9],
                                                        framing['start_orientation'][:9])) < 1e-6
            same_scale = abs(float(view.Scale2) - prepared['scale']) <= 1e-9 * max(1.0, prepared['scale'])
            same_window = viewport_rect(self, view) == framing['viewport']
            same_projection = bool(com_get(view, 'HasPerspective')) == settings['perspective']
        except Exception:
            return None, None
        if same_view and same_scale and same_window and same_projection:
            return prepared['geometry'], framing
        return None, None

    # -- helpers and the saved view --------------------------------------------------------------

    @staticmethod
    def _helper_toggle():
        return (resolve_solidworks_constant('swViewDisplayHideAllTypes'),
                resolve_solidworks_constant('swDetailingNoOptionSpecified'))

    def _hide_helpers(self, doc):
        try:
            hide, option = self._helper_toggle()
            doc.Extension.SetUserPreferenceToggle(hide, option, True)
            return bool(doc.Extension.GetUserPreferenceToggle(hide, option))
        except Exception as exc:
            logger.debug('Hiding helpers failed: %s', exc)
            return False

    def _save_presentation_view(self, doc, view, key):
        """Keep the view from before the first presentation of this document for restore."""
        saved = _read_saved()
        if key in saved:
            return False
        try:
            hide, option = self._helper_toggle()
            helpers_hidden = bool(doc.Extension.GetUserPreferenceToggle(hide, option))
        except Exception:
            helpers_hidden = None
        perspective = bool(com_get(view, 'HasPerspective'))
        saved[key] = {'document': self._get_doc_path(doc) or self._get_doc_title(doc), 'saved_at': time.time(),
                      'orientation': list(view.Orientation3.ArrayData),
                      'translation': list(view.Translation3.ArrayData), 'scale': float(view.Scale2),
                      'perspective': perspective,
                      'perspective_distance': float(view.ObjectSizesAway) if perspective else None,
                      'helpers_hidden': helpers_hidden}
        atomic_json_write(_state_path(), saved)
        return True

    def _restore_presentation_view(self, doc):
        key = _document_key(self, doc)
        saved = _read_saved()
        state = saved.get(key)
        if state is None:
            raise PresentationError('NO_SAVED_VIEW', 'No view of this document was saved by a presentation',
                                    document=self._get_doc_path(doc) or self._get_doc_title(doc))
        view = doc.ActiveView
        math_util = typed(com_get(self._sw_app, 'GetMathUtility'), 'IMathUtility')
        if bool(com_get(view, 'HasPerspective')):
            com_get(view, 'RemovePerspective')
        view.Orientation3 = math_util.CreateTransform(array_r8(state['orientation']))
        view.Scale2 = state['scale']
        view.Translation3 = math_util.CreateVector(array_r8(state['translation']))
        if state.get('helpers_hidden') is not None:
            hide, option = self._helper_toggle()
            doc.Extension.SetUserPreferenceToggle(hide, option, bool(state['helpers_hidden']))
        if state.get('perspective'):
            com_get(view, 'AddPerspective')
            if state.get('perspective_distance'):
                view.ObjectSizesAway = state['perspective_distance']
        doc.GraphicsRedraw2()
        del saved[key]
        atomic_json_write(_state_path(), saved)
        with _LOCK:
            if _PREPARED.get('key') == key:
                _PREPARED.clear()
        return {'action': 'restore', 'document': state['document'], 'perspective': bool(state.get('perspective')),
                'helpers_hidden': state.get('helpers_hidden')}


def _framing_key(settings):
    """Settings that change the frame; start reuses a prepared frame only when they are equal."""
    return tuple(settings.get(name) for name in ('degrees', 'direction', 'start_yaw_deg', 'elevation_deg',
                                                 'perspective', 'perspective_distance', 'fill', 'up_axis', 'pivot',
                                                 'pivot_mm'))
