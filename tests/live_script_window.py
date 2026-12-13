"""Live: how the SolidWorks window behaves while an execute_python script runs inside ISldWorks.CommandInProgress
(6.44.0rc6, the default) and outside it (command_in_progress=false), on SW2026.

    python tests/live_script_window.py --output D:/.../script_window_a

A 20 mm cube is built and shown from the front. The SolidWorks window is restored without activation for the test and
given its placement back at the end (a minimized window is minimized again). A watcher process (per-monitor DPI aware,
no COM) samples the main window 20 times a second (WM_NULL through SendMessageTimeout, IsHungAppWindow,
IsWindowEnabled) and the graphics area 10 times a second from the screen (the colour at its centre and the width of
the face at the centre along the centre row). Phases:
- idle 3 s: a mouse wheel message posted to the view zooms it out (on the screen and in IModelView.Scale2);
- a script in the scope (the default) reads Scale2 for 7 s; at 1 s it adds a boss in front of the cube (a cylinder
  r 15 about its axis: the face at the centre gets wider), at 2.5 s it paints every face red (IFace2 material values),
  at 4 s it calls GraphicsRedraw2, at 5.5 s it posts a wheel message (zoom in) to the view;
- idle 3 s; the same script outside the scope (r 20, blue, zoom out); idle 3 s.
A change is reported by the last event before it reached the screen: "after boss" is drawn by itself, "after redraw"
by GraphicsRedraw2, "after wheel" by the repaint of the zoom, "after end"/"after returned" when the script was over.
Asserted: the view is not covered by another window and the screen is live; no WM_NULL waits 3 s and the window never
counts as hung in a script; the boss and the colour reach the screen within 3 s of the script's call returning.
Recorded: when the boss, the colour and the zoom reach the screen and Scale2, WM_NULL waits, whether the window is
enabled. The report is <output>/report.json (the samples in watch.jsonl); the part is closed unsaved and deleted.
"""
import asyncio
import ctypes
import json
import shutil
import subprocess
import sys
import time
from ctypes import wintypes
from pathlib import Path

WM_NULL, WM_MOUSEWHEEL = 0, 0x020A
SMTO_ABORTIFHUNG = 0x2
GA_ROOT = 2
DWMWA_CLOAKED = 14
NULL_TIMEOUT_MS = 3000
SAMPLE_SEC, GRAB_SEC = .05, .1
BAND = 10                       # the grabbed band is the centre row of the view +- BAND pixels
SAME_COLOUR = 45                # a face pixel differs from the centre patch by at most this in every channel
WIDTH_CHANGE = .03              # a zoom changes the width of the face on the screen by more than this share
RED, BLUE = (230, 40, 40), (40, 80, 230)
SOURCE = "cube = model.rounded_prism('Cube', 20, 20, 20, 0, center=(0, 10, 0), axis='Y')\n"

_kernel32 = ctypes.WinDLL('kernel32')
_frequency = ctypes.c_int64()
_kernel32.QueryPerformanceFrequency(ctypes.byref(_frequency))


def qpc():
    """QueryPerformanceCounter in seconds: one clock for this process, the watcher and the scripts."""
    value = ctypes.c_int64()
    _kernel32.QueryPerformanceCounter(ctypes.byref(value))
    return value.value / _frequency.value


def user32_api():
    user32 = ctypes.WinDLL('user32', use_last_error=True)
    user32.SendMessageTimeoutW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
                                           wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t)]
    user32.SendMessageTimeoutW.restype = ctypes.c_ssize_t
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.PostMessageW.restype = wintypes.BOOL
    for name in ('IsHungAppWindow', 'IsWindowEnabled'):
        getattr(user32, name).argtypes = [wintypes.HWND]
        getattr(user32, name).restype = wintypes.BOOL
    user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetAncestor.restype = wintypes.HWND
    user32.WindowFromPoint.argtypes = [wintypes.POINT]
    user32.WindowFromPoint.restype = wintypes.HWND
    user32.IsChild.argtypes = [wintypes.HWND, wintypes.HWND]
    user32.IsChild.restype = wintypes.BOOL
    user32.GetWindowDpiAwarenessContext.argtypes = [wintypes.HWND]
    user32.GetWindowDpiAwarenessContext.restype = ctypes.c_void_p
    user32.GetAwarenessFromDpiAwarenessContext.argtypes = [ctypes.c_void_p]
    user32.GetAwarenessFromDpiAwarenessContext.restype = ctypes.c_int
    user32.GetDpiForWindow.argtypes = [wintypes.HWND]
    user32.GetDpiForWindow.restype = wintypes.UINT
    return user32


def wheel(user32, view, point, delta):
    """Post WM_MOUSEWHEEL to the view: delta in the high word of wParam, the screen point in lParam."""
    x, y = point
    return bool(user32.PostMessageW(view, WM_MOUSEWHEEL, (delta & 0xFFFF) << 16, ((y & 0xFFFF) << 16) | (x & 0xFFFF)))


def cloaked(hwnd):
    value = ctypes.c_int(0)
    ctypes.windll.dwmapi.DwmGetWindowAttribute(wintypes.HWND(hwnd), DWMWA_CLOAKED, ctypes.byref(value),
                                               ctypes.sizeof(value))
    return bool(value.value)


def covering(main, rect):
    """Visible, uncloaked windows of other processes above the main window in the z-order that overlap rect."""
    import win32con
    import win32gui
    import win32process
    pid = win32process.GetWindowThreadProcessId(main)[1]
    found = []
    hwnd = win32gui.GetWindow(main, win32con.GW_HWNDPREV)
    while hwnd:
        if win32gui.IsWindowVisible(hwnd) and not win32gui.IsIconic(hwnd) and not cloaked(hwnd) and \
                win32process.GetWindowThreadProcessId(hwnd)[1] != pid:
            left, top, right, bottom = win32gui.GetWindowRect(hwnd)
            if left < rect[2] and right > rect[0] and top < rect[3] and bottom > rect[1]:
                found.append([win32gui.GetClassName(hwnd), win32gui.GetWindowText(hwnd)[:40],
                              [left, top, right, bottom]])
        hwnd = win32gui.GetWindow(hwnd, win32con.GW_HWNDPREV)
    return found


def watch(view, samples, stop, limit=300.):
    """The watcher process: no COM, physical pixels. The first line of samples is the meta record."""
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
    import numpy as np
    import win32con
    import win32gui
    import win32ui
    user32 = user32_api()
    main = user32.GetAncestor(view, GA_ROOT)
    left, top, right, bottom = win32gui.GetWindowRect(view)
    cx, cy = (left + right) // 2, (top + bottom) // 2
    hits = []
    for fx, fy in ((0, 0), (-.3, -.3), (.3, -.3), (-.3, .3), (.3, .3)):
        x, y = int(cx + fx * (right - left)), int(cy + fy * (bottom - top))
        hit = user32.WindowFromPoint(wintypes.POINT(x, y))
        hits.append(bool(hit) and (hit == view or bool(user32.IsChild(view, hit))))
    awareness = user32.GetAwarenessFromDpiAwarenessContext(user32.GetWindowDpiAwarenessContext(main))
    dpi = user32.GetDpiForWindow(main)
    factor = 1. if awareness else dpi / 96.        # an unaware SolidWorks reads logical screen points
    started = qpc()
    meta = {'view': view, 'main': main, 'view_rect': [left, top, right, bottom], 'centre': [cx, cy],
            'covered_by': covering(main, (left, top, right, bottom)), 'view_hit': hits,
            'sw_dpi_awareness': awareness, 'sw_dpi': dpi, 'point': [round(cx / factor), round(cy / factor)],
            'started': started}
    width, height = right - left, 2 * BAND + 1

    def look():
        screen = win32gui.GetDC(0)
        source = win32ui.CreateDCFromHandle(screen)
        memory = source.CreateCompatibleDC()
        bitmap = win32ui.CreateBitmap()
        try:
            bitmap.CreateCompatibleBitmap(source, width, height)
            memory.SelectObject(bitmap)
            memory.BitBlt((0, 0), (width, height), source, (left, cy - BAND), win32con.SRCCOPY)
            grabbed = qpc()
            band = np.frombuffer(bitmap.GetBitmapBits(True), dtype=np.uint8).reshape(height, width, 4)
        finally:
            memory.DeleteDC()
            source.DeleteDC()
            win32gui.ReleaseDC(0, screen)
            win32gui.DeleteObject(bitmap.GetHandle())
        column = cx - left
        patch = band[:, column - BAND:column + BAND + 1, 2::-1].astype(int)         # BGRA -> RGB
        colour = patch.reshape(-1, 3).mean(axis=0)
        row = band[BAND, :, 2::-1].astype(int)
        same = (np.abs(row - colour).max(axis=1) <= SAME_COLOUR)
        right_run = int(np.argmin(same[column:])) if not same[column:].all() else width - column
        left_run = int(np.argmin(same[column::-1])) if not same[column::-1].all() else column + 1
        return {'tg': round(grabbed, 4), 'rgb': [int(round(v)) for v in colour], 'width': left_run + right_run - 1}

    with open(samples, 'w', encoding='utf-8') as out:
        out.write(json.dumps({'meta': meta}) + '\n')
        out.flush()
        answer = ctypes.c_size_t()
        next_grab = 0.
        while not Path(stop).exists() and qpc() - started < limit:
            at = qpc()
            answered = user32.SendMessageTimeoutW(main, WM_NULL, 0, 0, SMTO_ABORTIFHUNG, NULL_TIMEOUT_MS,
                                                  ctypes.byref(answer))
            sample = {'t': round(at, 4), 'null_ms': round((qpc() - at) * 1000, 2), 'answered': bool(answered),
                      'hung': bool(user32.IsHungAppWindow(main)), 'enabled': bool(user32.IsWindowEnabled(main))}
            if at >= next_grab:
                next_grab = at + GRAB_SEC
                sample.update(look())
            out.write(json.dumps(sample) + '\n')
            out.flush()
            rest = at + SAMPLE_SEC - qpc()
            if rest > 0:
                time.sleep(rest)


if __name__ == '__main__' and len(sys.argv) == 5 and sys.argv[1] == '--watch':
    watch(int(sys.argv[2]), sys.argv[3], sys.argv[4])
    sys.exit(0)

from live_common import call, expert, run  # noqa: E402

VIEW = """import json
from solidworks_mcp.automation.com_utils import com_get
view = doc.ActiveView
if ARGS.get('front'):
    doc.ShowNamedView2('*Front', 1)
    doc.ViewZoomtofit2()
hwnd = com_get(view, 'GetViewHWndx64', default=None) or com_get(view, 'GetViewHWnd', default=None)
print(json.dumps({'view_hwnd': int(hwnd or 0), 'scale': float(view.Scale2), 'display_mode': int(view.DisplayMode)}))
"""
PHASE = r"""import json
from solidworks_mcp.automation.appearance import material_values, write_face
from solidworks_mcp.automation.com_utils import standard_plane_features, typed
from tests.live_script_window import qpc, user32_api, wheel
user32 = user32_api()
view = doc.ActiveView
planes = standard_plane_features(automation, doc)
manager = doc.SketchManager
features = typed(doc.FeatureManager, 'IFeatureManager')


def boss(radius, depth):
    # A cylinder about the cube's axis, mid-plane on Front: its face lies in front of the cube's front face.
    doc.ClearSelection2(True)
    assert planes['Front'].Select2(False, 0)
    manager.InsertSketch(True)
    manager.AddToDB = True
    manager.CreateCircleByRadius(0, .010, 0, radius)
    manager.AddToDB = False
    manager.InsertSketch(True)
    sketch = doc.FeatureByPositionReverse(0)
    doc.ClearSelection2(True)
    assert sketch.Select2(False, 0)
    made = features.FeatureExtrusion3(True, False, False, 6, 0, depth, 0., False, False, False, False, 0., 0., False,
                                      False, False, False, True, True, True, 0, 0., False)
    doc.ClearSelection2(True)
    return made is not None


marks = {'start': qpc(), 'in_progress': bool(typed(sw, 'ISldWorks').CommandInProgress)}
scales = [[marks['start'], float(view.Scale2)]]
reads = 0
while True:
    at = qpc()
    elapsed = at - marks['start']
    if elapsed >= ARGS['seconds']:
        break
    if 'boss' not in marks and elapsed >= ARGS['boss_at']:
        marks['boss'] = at
        marks['boss_made'] = boss(ARGS['radius'], ARGS['depth'])
        marks['boss_done'] = qpc()
    if 'color' not in marks and elapsed >= ARGS['color_at']:
        marks['color'] = at
        values = material_values(ARGS['rgb'])
        faces = [face for body in doc.GetBodies2(0, True) for face in body.GetFaces()]
        marks['faces'] = len(faces)
        marks['color_kept'] = sum(bool(write_face(face, values)) for face in faces)
        marks['color_done'] = qpc()
    if 'redraw' not in marks and elapsed >= ARGS['redraw_at']:
        marks['redraw'] = at
        doc.GraphicsRedraw2()
        marks['redraw_done'] = qpc()
    if 'wheel' not in marks and elapsed >= ARGS['wheel_at']:
        marks['wheel_posted'] = wheel(user32, ARGS['view_hwnd'], ARGS['point'], ARGS['delta'])
        marks['wheel'] = qpc()
    scale = float(view.Scale2)
    reads += 1
    if scale != scales[-1][1]:
        scales.append([qpc(), scale])
marks['end'] = qpc()
print(json.dumps({'marks': marks, 'scales': scales, 'reads': reads}))
"""
TIMING = {'seconds': 7., 'boss_at': 1., 'color_at': 2.5, 'redraw_at': 4., 'wheel_at': 5.5}
EVENTS = ('boss', 'color', 'redraw', 'wheel', 'end', 'returned')
IDLE_SEC = 3.


async def script(code, args=None, **options):
    result, wall, text = await expert('execute_python', {'code': code, **({'args': args} if args else {}), **options},
                                      quiet=True)
    assert result.get('success'), text[:4000]
    return json.loads(result['data']['stdout'].strip().splitlines()[-1])


def colour_class(rgb):
    r, g, b = rgb
    if r - max(g, b) > 60:
        return 'red'
    if b - max(r, g) > 60:
        return 'blue'
    return 'other'


def grabs(samples, start, end=float('inf')):
    return [s for s in samples if 'tg' in s and start <= s['tg'] < end]


def window_stats(samples, start, end):
    inside = [s for s in samples if start <= s['t'] < end]
    waits = sorted(s['null_ms'] for s in inside if s['answered'])
    return {'samples': len(inside), 'unanswered': sum(not s['answered'] for s in inside),
            'hung': sum(s['hung'] for s in inside), 'disabled': sum(not s['enabled'] for s in inside),
            'null_ms_median': waits[len(waits) // 2] if waits else None,
            'null_ms_p95': waits[min(len(waits) - 1, int(len(waits) * .95))] if waits else None,
            'null_ms_max': waits[-1] if waits else None}


def median_width(samples, start, end):
    widths = sorted(s['width'] for s in grabs(samples, start, end))
    return widths[len(widths) // 2] if widths else None


def zoom_seen(samples, base, after, end=float('inf')):
    """The first grab after `after` whose face width differs from base by more than WIDTH_CHANGE."""
    return next((s for s in grabs(samples, after, end) if base and abs(s['width'] - base) > WIDTH_CHANGE * base),
                None)


def stage(t, marks, returned):
    """The last event of the script before t: the change reached the screen between it and the next one."""
    if t is None:
        return 'not seen'
    passed = [name for name in EVENTS if (returned if name == 'returned' else marks.get(name, float('inf'))) <= t]
    return 'after ' + passed[-1] if passed else 'before boss'


def ms(later, earlier):
    return None if later is None or earlier is None else round((later - earlier) * 1000)


def script_phase(samples, data, colour, until):
    marks, returned = data['marks'], data['returned']
    base = median_width(samples, marks['start'], marks['boss'])
    grown = zoom_seen(samples, base, marks['boss_done'], until)
    grown_at = grown['tg'] if grown else None
    seen = next((s for s in grabs(samples, marks['color_done'], until) if colour_class(s['rgb']) == colour), None)
    seen_at = seen['tg'] if seen else None
    before_wheel = median_width(samples, marks['redraw_done'], marks['wheel'])
    zoomed = zoom_seen(samples, before_wheel, marks['wheel'], until)
    zoomed_at = zoomed['tg'] if zoomed else None
    scale_at = next((t for t, _ in data['scales'][1:] if t >= marks['wheel']), None)
    return {
        'in_progress': marks['in_progress'], 'reads': data['reads'], 'boss_made': marks.get('boss_made'),
        'faces': marks.get('faces'), 'faces_painted': marks.get('color_kept'),
        'boss_ms': ms(marks['boss_done'], marks['boss']), 'paint_ms': ms(marks['color_done'], marks['color']),
        'redraw_ms': ms(marks['redraw_done'], marks['redraw']), 'returned_after_end_ms': ms(returned, marks['end']),
        'window': window_stats(samples, marks['start'], marks['end']),
        'window_after': window_stats(samples, returned, until),
        'boss_on_screen': {'seen': stage(grown_at, marks, returned), 'after_boss_ms': ms(grown_at, marks['boss_done']),
                           'after_return_ms': ms(grown_at, returned), 'width_before': base,
                           'width_after': grown['width'] if grown else None},
        'colour': {'seen': stage(seen_at, marks, returned), 'after_paint_ms': ms(seen_at, marks['color_done']),
                   'after_return_ms': ms(seen_at, returned)},
        'zoom_on_screen': {'seen': stage(zoomed_at, marks, returned), 'after_wheel_ms': ms(zoomed_at, marks['wheel']),
                           'width_before': before_wheel, 'width_after': zoomed['width'] if zoomed else None},
        'scale2': {'changed': stage(scale_at, marks, returned), 'after_wheel_ms': ms(scale_at, marks['wheel']),
                   'values': [round(v, 6) for _, v in data['scales']]},
        'wheel_posted': marks.get('wheel_posted')}


def show(main):
    """Restore the SolidWorks window without activating it and put it on top; returns the placement to give back."""
    import win32con
    import win32gui
    placement = win32gui.GetWindowPlacement(main)
    win32gui.ShowWindow(main, win32con.SW_SHOWNOACTIVATE)
    win32gui.SetWindowPos(main, win32con.HWND_TOP, 0, 0, 0, 0,
                          win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_NOACTIVATE)
    return placement


def give_back(main, placement):
    import win32con
    import win32gui
    flags, show_cmd, minimum, maximum, normal = placement
    if show_cmd == win32con.SW_SHOWMINIMIZED:
        show_cmd = win32con.SW_SHOWMINNOACTIVE
    win32gui.SetWindowPlacement(main, (flags, show_cmd, minimum, maximum, normal))


async def idle(seconds):
    started = qpc()
    await asyncio.sleep(seconds)
    return started, qpc()


async def main(output, report, save):
    import win32gui
    import win32process
    user32 = user32_api()
    path = output / 'window.SLDPRT'
    samples_path, stop = output / 'watch.jsonl', output / 'watch.stop'
    created, wall, text = await call('execute_model_code', {'mode': 'create', 'output_path': str(path),
                                                            'code': SOURCE, 'observe': False}, quiet=True)
    assert created.get('success'), text[:3000]
    report['create_sec'] = wall
    view = (await script(VIEW))['view_hwnd']
    main_window = user32.GetAncestor(view, GA_ROOT)
    assert view and main_window, (view, main_window)
    report['solidworks_pid'] = win32process.GetWindowThreadProcessId(main_window)[1]
    placement, watcher, errors = None, None, None
    try:
        placement = show(main_window)
        report['placement_before'] = placement
        await asyncio.sleep(1.5)
        report['view'] = await script(VIEW, {'front': True})
        save()
        await asyncio.sleep(1.)
        errors = open(output / 'watch.err', 'w', encoding='utf-8')
        watcher = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), '--watch', str(view),
                                    str(samples_path), str(stop)], stdout=subprocess.DEVNULL, stderr=errors)
        for _ in range(100):
            if samples_path.exists() and samples_path.read_text(encoding='utf-8').count('\n') >= 3:
                break
            await asyncio.sleep(.1)
        meta = json.loads(samples_path.read_text(encoding='utf-8').splitlines()[0])['meta']
        report['meta'] = meta
        point = meta['point']
        save()

        # Idle: one wheel notch (zoom out) posted to the view while no script runs.
        idle_a = qpc()
        await asyncio.sleep(.8)
        posted_at = qpc()
        idle_posted = wheel(user32, view, point, 120)
        await asyncio.sleep(IDLE_SEC - .8)
        idle_a_end = qpc()
        scale_after = (await script(VIEW))['scale']

        inside_args = {**TIMING, 'radius': .015, 'depth': .024, 'rgb': list(RED), 'delta': -120, 'view_hwnd': view,
                       'point': point}
        inside = await script(PHASE, inside_args)
        inside['returned'] = qpc()
        idle_c = await idle(IDLE_SEC)
        outside = await script(PHASE, {**inside_args, 'radius': .02, 'depth': .028, 'rgb': list(BLUE), 'delta': 120},
                               command_in_progress=False)
        outside['returned'] = qpc()
        idle_e = await idle(IDLE_SEC)
        stop.write_text('stop', encoding='utf-8')
        watcher.wait(timeout=10)
        lines = [json.loads(line) for line in samples_path.read_text(encoding='utf-8').splitlines() if line.strip()]
        samples = lines[1:]

        base = median_width(samples, idle_a, posted_at)
        zoomed = zoom_seen(samples, base, posted_at, idle_a_end)
        report['idle'] = {'window': window_stats(samples, idle_a, idle_a_end), 'wheel_posted': idle_posted,
                          'scale_before': round(report['view']['scale'], 6), 'scale_after': round(scale_after, 6),
                          'zoom_on_screen_ms': ms(zoomed['tg'] if zoomed else None, posted_at),
                          'width_before': base, 'width_after': zoomed['width'] if zoomed else None}
        report['inside'] = script_phase(samples, inside, 'red', idle_c[1])
        report['outside'] = script_phase(samples, outside, 'blue', idle_e[1])
        report['idle_after'] = {'after_inside': window_stats(samples, *idle_c),
                                'after_outside': window_stats(samples, *idle_e)}
        report['grabs'] = len(grabs(samples, 0))
        report['final_colour'] = colour_class(grabs(samples, idle_e[0])[-1]['rgb']) if grabs(samples, idle_e[0]) \
            else None
        save()

        assert not meta['covered_by'], meta
        assert report['inside']['in_progress'] and not report['outside']['in_progress'], report
        live = report['outside']['colour']['seen'] != 'not seen' and report['final_colour'] == 'blue'
        report['screen_live'] = live
        assert live, 'The screen never showed the blue faces: no live pixels to judge (monitor off or covered?)'
        for side in ('inside', 'outside'):
            phase = report[side]
            assert phase['boss_made'] and phase['faces'] and phase['faces_painted'] == phase['faces'], (side, phase)
            window = phase['window']
            assert window['samples'] > 50 and window['unanswered'] == 0 and window['hung'] == 0, (side, window)
            for change in ('boss_on_screen', 'colour'):
                after = phase[change]['after_return_ms']
                assert phase[change]['seen'] != 'not seen' and after <= 3000, (side, change, phase)
        report['status'] = 'SCRIPT_WINDOW_PASS'
        save()
    finally:
        if watcher is not None and watcher.poll() is None:
            stop.write_text('stop', encoding='utf-8')
            try:
                watcher.wait(timeout=10)
            except subprocess.TimeoutExpired:
                watcher.kill()
        if errors is not None:
            errors.close()
            if not (output / 'watch.err').read_text(encoding='utf-8').strip():
                (output / 'watch.err').unlink()
        stop.unlink(missing_ok=True)
        if placement is not None:
            give_back(main_window, placement)
            report['placement_after'] = win32gui.GetWindowPlacement(main_window)
        closed, _, _ = await expert('close_document', {'save': False}, quiet=True)
        report['closed'] = bool(closed.get('success'))
        if report['closed']:
            path.unlink(missing_ok=True)
            for extra in output.glob('window.*'):
                extra.unlink()
            shutil.rmtree(output / '.solidworks-mcp-history', ignore_errors=True)
        save()


if __name__ == '__main__':
    run(main, __doc__)
