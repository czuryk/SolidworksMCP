"""Live: observe_model display modes and the image width of a camera (6.44.0rc7) on SW2026.

    python tests/live_capture_display.py --output D:/.../display_a

The cube of tests/live_capture_view.py (20 mm, its +X face red). The view of the part is put into hidden lines removed
first, a mode the captures must give back:
- display="shaded_edges": the edges are dark lines around the red face; display="shaded": almost no dark pixels; the
  red face where the mapping puts it (3 px) in both; the view is back in hidden lines removed after each call;
- display="current" captures the user's mode (hidden lines removed: no red face);
- a camera with width 1600 and one with width 400 beside the call's width 1000 give images of those widths; the
  close-up has twice the pixels per mm of the same camera at 800; color_by="body" draws its camera at that width too.
The report is <output>/report.json; the part is closed and deleted.
"""
import numpy as np
from PIL import Image

from live_capture_view import SOURCE, pixel, red_box  # noqa: E402
from live_common import call, python, run  # noqa: E402

MODE = """import json
view = doc.ActiveView
if ARGS.get('set') is not None:
    view.DisplayMode = ARGS['set']
print(json.dumps(int(view.DisplayMode)))
"""
HIDDEN_LINES_REMOVED = 2


def luminance(path):
    with Image.open(path) as image:
        return np.asarray(image.convert('L')).astype(int)


def darker_pixels(shaded, edges):
    """Pixels the edges image draws darker than the shaded one (by more than 40 grey levels). The edge lines are one
    or two pixels wide at native size, so after the frame is scaled down they are dark red or grey, not black."""
    return int(((luminance(shaded) - luminance(edges)) > 40).sum())


async def mode(output, value=None):
    from live_common import expert
    result, _, text = await expert('execute_python', {'code': MODE, 'args': {'set': value}}, quiet=True)
    assert result.get('success'), text[:2000]
    return int(result['data']['stdout'].strip().splitlines()[-1])


async def main(output, report, save):
    import json
    path = str(output / 'display.SLDPRT')
    created, wall, text = await call('execute_model_code', {'mode': 'create', 'output_path': path, 'code': SOURCE,
                                                            'observe': False})
    assert created.get('success'), text[:3000]
    revision = created['data']['revision']
    report['user_mode_before'] = await mode(output)
    report['test_mode'] = await mode(output, HIDDEN_LINES_REMOVED)
    assert report['test_mode'] == HIDDEN_LINES_REMOVED, report
    cameras = [{'name': 'plus_x', 'direction': [-1, 0, 0], 'fit': ['Cube'], 'width': 1600},
               {'name': 'box_cam', 'direction': [0, 0, -1], 'box_mm': [[-10, 10, -10], [10, 20, 10]], 'width': 400}]
    shots = {}
    try:
        for display in ('shaded_edges', 'shaded', 'current'):
            observed, wall, text = await call('observe_model', {
                'document_path': path, 'expected_revision': revision, 'views': ['front'], 'cameras': cameras,
                'width': 1000, 'display': display, 'return_images': 'paths',
                'directory': str(output / ('views_' + display))})
            assert observed.get('success'), text[:3000]
            frames = {frame['view']: frame for frame in observed['data']['images']}
            plus = frames['plus_x']
            corners = [pixel(plus['mapping'], (10, y, z)) for y in (0, 20) for z in (-10, 10)]
            predicted = [min(c[0] for c in corners), min(c[1] for c in corners), max(c[0] for c in corners),
                         max(c[1] for c in corners)]
            found, count, size = red_box(plus['path'])
            shots[display] = {'display': observed['data'].get('display'), 'wall_sec': wall,
                              'sizes': {name: frame['size_px'] for name, frame in frames.items()},
                              'px_per_mm': {name: frame['mapping']['px_per_mm'] for name, frame in frames.items()},
                              'red_px': found, 'red_count': count, 'predicted_px': [round(v, 1) for v in predicted],
                              'plus_x_path': plus['path'], 'mode_after': await mode(output)}
            report['shots'] = shots
            save()
        edges, shaded, current = shots['shaded_edges'], shots['shaded'], shots['current']
        assert (edges['display'], shaded['display'], current['display']) == (
            'shaded_edges', 'shaded', 'hidden_lines_removed'), shots
        assert all(shot['mode_after'] == HIDDEN_LINES_REMOVED for shot in shots.values()), shots
        for shot in (edges, shaded):
            assert shot['red_px'] is not None, shot
            assert all(abs(a - b) <= 3 for a, b in zip(shot['red_px'], shot['predicted_px'])), shot
        side = edges['predicted_px'][2] - edges['predicted_px'][0]
        # The edges around the red face (about four sides of it) are drawn darker than in the shaded frame.
        report['edges_darker_px'] = darker_pixels(shaded['plus_x_path'], edges['plus_x_path'])
        report['shaded_darker_px'] = darker_pixels(edges['plus_x_path'], shaded['plus_x_path'])
        save()
        assert report['edges_darker_px'] > 2 * side, report
        assert report['shaded_darker_px'] < report['edges_darker_px'] / 10, report
        assert current['red_count'] < .01 * side * side, current       # hidden lines removed: no shaded red face
        sizes = edges['sizes']
        assert sizes['front'][0] == 1000 and sizes['plus_x'][0] == 1600 and sizes['box_cam'][0] == 400, sizes
        # The close-up at 1600 against the same camera at 800: twice the pixels per mm.
        half, _, text = await call('observe_model', {
            'document_path': path, 'expected_revision': revision, 'cameras': [{**cameras[0], 'width': 800}],
            'views': ['front'], 'display': 'shaded', 'color_by': 'body', 'return_images': 'paths',
            'directory': str(output / 'views_half')})
        assert half.get('success'), text[:3000]
        frames = {frame['view']: frame for frame in half['data']['images']}
        report['half'] = {'px_per_mm': frames['plus_x']['mapping']['px_per_mm'],
                          'size': frames['plus_x']['size_px']}
        with Image.open(frames['bodies_plus_x']['path']) as image:
            report['half']['bodies_size'] = list(image.size)
        save()
        ratio = edges['px_per_mm']['plus_x'] / report['half']['px_per_mm']
        report['half']['ratio'] = round(ratio, 4)
        assert abs(ratio - 2) < .01, report['half']
        assert report['half']['bodies_size'][0] == 800, report['half']
        report['status'] = 'CAPTURE_DISPLAY_PASS'
    finally:
        report['user_mode_after'] = await mode(output, report['user_mode_before'])
        save()
        closed = await python("import json\nsw.CloseDoc(str(com_get(doc, 'GetTitle')))\nprint(json.dumps(True))")
        report['closed'] = closed
        save()
    json.dumps(report)


if __name__ == '__main__':
    run(main, __doc__)
