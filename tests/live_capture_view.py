"""Live: observe_model as capture_view for any part on SW2026.

    python tests/live_capture_view.py --output D:/.../capture_a

A cube 20 mm (x -10..10, y 0..20, z -10..10) whose +X face is red (model.appearance with a box) and a small body
Far beside it. One observation with the Front view and two cameras of their own framing:
- plus_x looks from +X with fit=["Cube"]: the red face fills the frame where the mapping of the frame puts it (its
  pixel box within 3 px), its centre within 5 % of the image centre, red the dominant colour of the frame;
- box_cam frames box_mm around the upper half of the cube: its frame box and mapping centre are that box;
- helpers (planes, sketches, origins) are hidden for the capture and the user's setting is back afterwards;
- return_images="paths" delivers no image content (D7);
- bodies=["Far"] frames that body alone, a part without components; fit="content" moves the mapping with the crop.
The report is <output>/report.json.
"""
import numpy as np
from PIL import Image

from live_common import call, python, run, server  # noqa: E402

SOURCE = """cube = model.rounded_prism('Cube', 20, 20, 20, 0, center=(0, 10, 0), axis='Y')
far = model.rounded_prism('Far', 8, 8, 8, 0, center=(0, 4, 60), axis='Y')     # beside the cube, not in front of +X
model.appearance(cube, (230, 40, 40), bbox=((9.9, -1, -11), (10.1, 21, 11)))
"""
HELPERS = """import json
from solidworks_mcp.automation.com_utils import resolve_solidworks_constant
toggle = doc.Extension.GetUserPreferenceToggle(resolve_solidworks_constant('swViewDisplayHideAllTypes'),
                                               resolve_solidworks_constant('swDetailingNoOptionSpecified'))
print(json.dumps(bool(toggle)))
"""


def pixel(mapping, point):
    offset = np.asarray(point, float) - np.asarray(mapping['centre_mm'], float)
    return (mapping['centre_px'][0] + mapping['px_per_mm'] * float(offset @ np.asarray(mapping['right'])),
            mapping['centre_px'][1] + mapping['px_per_mm'] * float(offset @ np.asarray(mapping['down'])))


def red_box(path):
    with Image.open(path) as image:
        rgb = np.asarray(image.convert('RGB')).astype(int)
    red = (rgb[..., 0] > 120) & (rgb[..., 0] > 2 * rgb[..., 1]) & (rgb[..., 0] > 2 * rgb[..., 2])
    rows, cols = np.nonzero(red)
    box = [int(cols.min()), int(rows.min()), int(cols.max()) + 1, int(rows.max()) + 1] if len(rows) else None
    return box, int(red.sum()), list(rgb.shape[1::-1])


async def main(output, report, save):
    path = str(output / 'capture.SLDPRT')
    created, wall, text = await call('execute_model_code', {'mode': 'create', 'output_path': path, 'code': SOURCE,
                                                            'observe': False})
    assert created.get('success'), text[:3000]
    revision = created['data']['revision']
    report['create_sec'] = wall
    helpers_before = await python(HELPERS)
    cameras = [{'name': 'plus_x', 'direction': [-1, 0, 0], 'fit': ['Cube']},
               {'name': 'box_cam', 'direction': [0, 0, -1], 'box_mm': [[-10, 10, -10], [10, 20, 10]]}]
    observed, wall, text = await call('observe_model', {
        'document_path': path, 'expected_revision': revision, 'views': ['front'], 'cameras': cameras,
        'return_images': 'paths', 'directory': str(output / 'views')})
    assert observed.get('success'), text[:3000]
    report['observe_sec'] = wall
    frames = {frame['view']: frame for frame in observed['data']['images']}
    report['frames'] = frames
    save()
    assert set(frames) == {'front', 'plus_x', 'box_cam'}, sorted(frames)
    assert all('mapping' in frame for frame in frames.values()), frames
    # +X: the red face where the mapping puts it.
    plus = frames['plus_x']
    corners = [pixel(plus['mapping'], (10, y, z)) for y in (0, 20) for z in (-10, 10)]
    predicted = [min(c[0] for c in corners), min(c[1] for c in corners), max(c[0] for c in corners),
                 max(c[1] for c in corners)]
    found, count, size = red_box(plus['path'])
    report['plus_x'] = {'predicted_px': [round(v, 1) for v in predicted], 'red_px': found, 'red_count': count,
                        'size_px': size, 'mapping': plus['mapping']}
    save()
    assert found is not None, 'no red face in the +X frame'
    assert all(abs(a - b) <= 3 for a, b in zip(found, predicted)), (found, predicted)
    face_px = (predicted[2] - predicted[0]) * (predicted[3] - predicted[1])
    assert count >= .9 * face_px, (count, face_px)
    centre = ((found[0] + found[2]) / 2, (found[1] + found[3]) / 2)
    assert abs(centre[0] - size[0] / 2) <= .05 * size[0] and abs(centre[1] - size[1] / 2) <= .05 * size[1], centre
    assert plus['mapping']['centre_mm'] == [0, 10, 0], plus['mapping']
    assert plus['own_framing'] == {'fit': ['Cube']}, plus
    # The camera with box_mm frames that box.
    box = frames['box_cam']
    assert box['frame_box_mm'] == {'min': [-10, 10, -10], 'max': [10, 20, 10]}, box
    assert box['mapping']['centre_mm'] == [0, 15, 0], box['mapping']
    # Its own, closer frame: more pixels per mm than the shared frame of the whole part (Far 60 mm away).
    assert box['mapping']['px_per_mm'] > 1.5 * frames['front']['mapping']['px_per_mm'], (box, frames['front'])
    # Helpers hidden for the capture, the user's setting back afterwards; no image went inline.
    helpers_after = await python(HELPERS)
    report['helpers'] = {'before': helpers_before, 'after': helpers_after}
    assert helpers_after == helpers_before, report['helpers']
    rendered = await server._dispatch_tool('observe_model', {
        'document_path': path, 'expected_revision': revision, 'views': ['front'], 'return_images': 'paths',
        'directory': str(output / 'views')})
    assert not any(getattr(item, 'type', '') == 'image' for item in rendered.content), 'paths delivered an image'
    # A body of its own, framed on it.
    far, _, text = await call('observe_model', {'document_path': path, 'expected_revision': revision,
                                               'bodies': ['Far'], 'views': ['front'], 'return_images': 'paths',
                                               'directory': str(output / 'views')})
    assert far.get('success'), text[:3000]
    report['far'] = {'bbox_mm': far['data']['bbox_mm'], 'bodies': [b['name'] for b in far['data']['bodies']]}
    assert report['far']['bodies'] == ['Far'], report['far']
    assert np.allclose(far['data']['bbox_mm']['min'], [-4, 0, 56], atol=.01), far['data']['bbox_mm']
    # fit=content: the mapping follows the crop.
    cropped, _, text = await call('observe_model', {'document_path': path, 'expected_revision': revision,
                                                   'cameras': [cameras[0]], 'views': ['front'], 'fit': 'content',
                                                   'return_images': 'paths', 'directory': str(output / 'views')})
    assert cropped.get('success'), text[:3000]
    frame = next(item for item in cropped['data']['images'] if item['view'] == 'plus_x')
    found, _, size = red_box(frame['path'])
    centre_px = pixel(frame['mapping'], (10, 10, 0))
    report['cropped'] = {'crop_px': frame.get('crop_px'), 'red_px': found, 'centre_px': centre_px, 'size_px': size}
    save()
    assert frame.get('crop_px'), frame
    assert abs(centre_px[0] - (found[0] + found[2]) / 2) <= 3 and abs(centre_px[1] - (found[1] + found[3]) / 2) <= 3
    report['status'] = 'CAPTURE_VIEW_PASS'


if __name__ == '__main__':
    run(main, __doc__)
