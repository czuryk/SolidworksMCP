"""Live: the car-body-lite acceptance on SW2026.

    python tests/live_car_body_lite.py --output D:/.../car_body_lite_a

A body-class part from one shape program and nothing else (tests/fixtures/car_body_lite_program.py, no execute_python
in the build): a pebble 120 x 40 x 50 skinned through five C curves, mirrored, capped and knitted; a chin cut along a
side profile, a front niche with drafted walls, a glass pane set into the side under a plane through three points
with a raised frame around it, a door gap groove through twelve points and a dark lower band split on the side.
Checks:
- analyze predicts the three bodies without warnings; create builds them in under 5 minutes, feature_health is
  clean (no errors, no warnings) and every body passes the kernel check of precision='delivery';
- the draft against the native part: every body box within 0.5 mm (the estimated components are listed);
- colours: the glass, the frame and the band in their colours, every other face of the body silver;
- views: the car side (SolidWorks front) and nose (SolidWorks left) are saved with a mapping each; the glass is
  where the mapping of the side view puts its box;
- an edit of one point of one base curve (the floor point of C3 drops 1 mm) in under 2 minutes rebuilds that curve,
  the base and everything built on the body, keeps the other curves and the planes, and the colours stay; the
  edited draft matches the native part again;
- export with colours: STEP with the three solids.
execute_python only reads (face colours, active document) and closes the test part.
The report is <output>/report.json.
"""
import json
from pathlib import Path

import numpy as np
from PIL import Image

from live_common import ROOT, call, expert, python, run  # noqa: E402
from solidworks_mcp.shape_draft import draft_components, draft_extents  # noqa: E402
from solidworks_mcp.shape_program import run_program  # noqa: E402

SOURCE = (ROOT / 'tests' / 'fixtures' / 'car_body_lite_program.py').read_text(encoding='utf-8')
BODIES = ['Body', 'Glass', 'Trim']
SILVER, BAND, GLASS, TRIM = [200, 204, 210], [48, 50, 56], [40, 62, 84], [24, 24, 26]
# One point of one base curve: the floor point of the middle C curve drops 1 mm.
EDIT = [{'old': "model.curve('C3', [(0, 0, 0),", 'new': "model.curve('C3', [(0, -1, 0),"}]
BASE = ['C3', 'Half', 'Other', 'Shell', 'Nose', 'Tail', 'Pebble']
ON_BODY = ['Lip', 'Niche', 'Glass_Pocket', 'Glass', 'Trim', 'Body', 'Band']
KEPT = ['C1', 'C2', 'C4', 'C5', 'Side', 'LampPlane', 'WindowPlane']
CREATE_LIMIT_SEC, EDIT_LIMIT_SEC, DRAFT_TOLERANCE_MM = 300, 120, .5
# The band outline on the plane z = 30 (plane coordinates are model x, y).
BAND_BOX = {'x': (-26, 46), 'y': (4, 8.5)}

# Face boxes from the tessellation (IFace2.GetBox is loose on B-spline faces: the band read y 1.19..9.78 for an
# outline 4..8.5), an interior point and the outward normal there.
COLOURS = """import json
import numpy as np
from solidworks_mcp.automation.appearance import face_point_normal
from solidworks_mcp.automation.com_utils import com_get, typed
out = {}
for body in typed(doc, 'IPartDoc').GetBodies2(0, False) or []:
    rows = []
    for face in body.GetFaces() or []:
        face = typed(face, 'IFace2')
        values = com_get(face, 'MaterialPropertyValues', default=None)
        rgb = None if values is None else [round(float(v) * 255) for v in list(values)[:3]]
        points = np.asarray(face.GetTessTriangles(True) or (), float).reshape(-1, 3) * 1000.
        point, normal = face_point_normal(face)
        rows.append({'rgb': rgb, 'area': round(float(face.GetArea()) * 1e6, 3),
                     'box': [round(float(v), 2) for v in list(points.min(axis=0)) + list(points.max(axis=0))]
                     if len(points) else None,
                     'point': None if point is None else [round(float(v), 3) for v in point],
                     'normal': None if normal is None else [round(float(v), 3) for v in normal]})
    out[str(com_get(body, 'Name'))] = rows
print(json.dumps(out))
"""


def draft_boxes(source):
    """Per-body draft boxes and the estimated components (COM-free)."""
    program = run_program(source)
    extents = draft_extents(program, draft_components(program))
    return extents['bodies'], extents['estimated']


def box_of(item):
    box = item.get('bbox')
    return list(box['min']) + list(box['max']) if isinstance(box, dict) else list(box)


def compare(native, draft):
    """Largest difference of the six box values per body."""
    return {name: round(max(abs(a - b) for a, b in zip(box_of(native[name]), draft[name])), 4) for name in BODIES}


def check_colours(colours):
    """The glass, the frame and the band in their colours, every other face of the body silver."""
    facts, problems = {}, []
    for name, rgb in (('Glass', GLASS), ('Trim', TRIM)):
        wrong = [f for f in colours.get(name, []) if f['rgb'] != rgb]
        facts[name] = {'faces': len(colours.get(name, [])), 'wrong': wrong[:4]}
        if not colours.get(name) or wrong:
            problems.append(name)
    body = colours.get('Body', [])
    band = [f for f in body if f['rgb'] == BAND]
    others = [f for f in body if f['rgb'] not in (BAND, SILVER)]
    area = sum(f['area'] for f in band)
    facts['Body'] = {'faces': len(body), 'band_faces': len(band), 'band_area': round(area, 2),
                     'band': [{key: f[key] for key in ('box', 'point', 'normal', 'area')} for f in band][:6],
                     'other_colours': others[:4]}
    # The band lies on the +Z side inside the outline seen along -Z (its tessellation within 0.05 mm), facing +Z;
    # on the sloping side its area exceeds the area of the outline, 319.7 mm2, by less than half.
    inside = all(f['box'] and f['box'][2] > 0 and f['normal'] and f['normal'][2] > .3 and
                 BAND_BOX['x'][0] - .05 <= f['box'][0] and f['box'][3] <= BAND_BOX['x'][1] + .05 and
                 BAND_BOX['y'][0] - .05 <= f['box'][1] and f['box'][4] <= BAND_BOX['y'][1] + .05 for f in band)
    if not band or not inside or others or not 319.7 < area < 1.5 * 319.7:
        problems.append('Body')
    facts['problems'] = problems
    return facts


def pixel(mapping, point):
    offset = np.asarray(point, float) - np.asarray(mapping['centre_mm'], float)
    return (mapping['centre_px'][0] + mapping['px_per_mm'] * float(offset @ np.asarray(mapping['right'])),
            mapping['centre_px'][1] + mapping['px_per_mm'] * float(offset @ np.asarray(mapping['down'])))


def predicted_box(mapping, box):
    corners = [pixel(mapping, (x, y, z)) for x in (box[0], box[3]) for y in (box[1], box[4]) for z in (box[2], box[5])]
    return [min(c[0] for c in corners), min(c[1] for c in corners), max(c[0] for c in corners),
            max(c[1] for c in corners)]


def glass_pixels(path, around, margin=20):
    """Pixel box of the blue glass (shading keeps blue well above red) within margin px of the box around; the
    background of the viewport stays out of the search."""
    with Image.open(path) as image:
        rgb = np.asarray(image.convert('RGB')).astype(int)
    blue = (rgb[..., 2] > 1.5 * rgb[..., 0]) & (rgb[..., 2] - rgb[..., 0] > 25) & (rgb[..., 2] > rgb[..., 1] + 8)
    window = np.zeros_like(blue)
    x0, y0 = max(0, int(around[0]) - margin), max(0, int(around[1]) - margin)
    window[y0:int(around[3]) + margin, x0:int(around[2]) + margin] = True
    rows, cols = np.nonzero(blue & window)
    box = [int(cols.min()), int(rows.min()), int(cols.max()) + 1, int(rows.max()) + 1] if len(rows) else None
    return box, int((blue & window).sum()), list(rgb.shape[1::-1])


async def inspect(path, revision):
    inspected, _, text = await call('inspect_model', {'document_path': path, 'expected_revision': revision,
                                                      'bodies': BODIES, 'precision': 'delivery'})
    assert inspected.get('success'), text[:3000]
    return {item['name']: item for item in inspected['data'].get('bodies') or []}, inspected['data']


async def health():
    result, _, text = await expert('feature_health', {})
    assert result.get('success'), text[:2000]
    data = result['data']
    return {key: data.get(key) for key in ('healthy', 'error_count', 'warning_count', 'errors', 'warnings',
                                           'missing_refs', 'feature_count', 'bodies')}


async def main(output, report, save):
    draft, estimated = draft_boxes(SOURCE)
    analyzed, _, text = await call('execute_model_code', {'mode': 'analyze', 'code': SOURCE})
    assert analyzed.get('success'), text[:3000]
    adata = analyzed['data']
    report['analyze'] = {'bodies': adata['draft']['bodies'], 'estimated': adata['draft'].get('estimated'),
                         'warnings': adata.get('warnings'), 'components': adata.get('component_count')}
    save()
    assert not report['analyze']['warnings'], report['analyze']
    assert sorted(adata['draft']['bodies']) == BODIES, report['analyze']
    # Create: the whole part from the program, timed.
    path = str(output / 'car_body_lite.SLDPRT')
    created, wall, text = await call('execute_model_code', {'mode': 'create', 'output_path': path, 'code': SOURCE,
                                                            'observe': False})
    data = created.get('data') or {}
    report['create'] = {'wall_sec': wall, 'success': created.get('success'), 'warnings': data.get('warnings'),
                        'appearance': data.get('appearance'), 'timings_ms': data.get('timings_ms'),
                        'bodies': data.get('bodies'), 'error': None if created.get('success') else text[:4000]}
    save()
    assert created.get('success'), text[:4000]
    assert wall < CREATE_LIMIT_SEC, report['create']
    revision = data['revision']
    report['health'] = await health()
    save()
    assert report['health']['healthy'] and not report['health']['error_count'] and \
        not report['health']['warning_count'], report['health']
    context, _, _ = await call('get_model_context', {'detail': 'full'})
    components = context['data']['components']
    report['components'] = {name: {key: value for key, value in components[name].items()
                                   if key in ('kind', 'bodies', 'consumed_by', 'groove', 'zone_faces', 'zone_area_mm2',
                                              'split_faces', 'extrude', 'output')}
                            for name in ('Pebble', 'Lip', 'Niche', 'Glass_Pocket', 'Glass', 'Trim', 'Body', 'Band')}
    report['component_count'] = len(components)
    save()
    assert (components['Body'].get('groove') or {}).get('pieces', 0) >= 2, components['Body']
    assert components['Band'].get('zone_faces', 0) >= 1, components['Band']
    # The draft against the native part.
    bodies, idata = await inspect(path, revision)
    report['native'] = {name: {'bbox': box_of(item), 'volume': item.get('volume'),
                               'kernel_passed': item.get('kernel_passed')} for name, item in bodies.items()}
    report['draft'] = {'bodies': draft, 'estimated': estimated, 'max_difference_mm': compare(bodies, draft)}
    report['delivery'] = {key: value for key, value in idata.items() if key not in ('bodies', 'document_path')}
    save()
    assert sorted(bodies) == BODIES, sorted(bodies)
    assert all(item['kernel_passed'] is True for item in report['native'].values()), report['native']
    assert all(v <= DRAFT_TOLERANCE_MM for v in report['draft']['max_difference_mm'].values()), report['draft']
    report['colours'] = check_colours(await python(COLOURS))
    save()
    assert not report['colours']['problems'], report['colours']
    # Views: the car side (SolidWorks front, from +Z) and the nose (SolidWorks left, from -X), each with a mapping.
    observed, wall, text = await call('observe_model', {'document_path': path, 'expected_revision': revision,
                                                        'views': ['front', 'left'], 'return_images': 'paths',
                                                        'directory': str(output / 'views')})
    assert observed.get('success'), text[:3000]
    frames = {frame['view']: frame for frame in observed['data']['images']}
    report['views'] = {'wall_sec': wall,
                       'frames': {view: {key: frame.get(key) for key in ('path', 'mapping', 'size_px')}
                                  for view, frame in frames.items()}}
    save()
    assert set(frames) == {'front', 'left'}, sorted(frames)
    for frame in frames.values():
        assert Path(frame['path']).is_file() and Path(frame['path']).stat().st_size > 1000, frame
        assert frame.get('mapping') and frame['mapping']['px_per_mm'] > 0, frame
    side = frames['front']
    expected = predicted_box(side['mapping'], box_of(bodies['Glass']))
    found, count, size = glass_pixels(side['path'], expected)
    report['views']['glass'] = {'found_px': found, 'count': count, 'size_px': size,
                                'predicted_px': [round(v, 1) for v in expected]}
    save()
    assert found is not None and all(abs(a - b) <= 4 for a, b in zip(found, expected)), report['views']['glass']
    # One point of one base curve: the floor of C3 1 mm lower.
    planned, _, text = await call('execute_model_code', {'mode': 'analyze', 'document_path': path, 'patch': EDIT})
    report['edit_plan'] = (planned.get('data') or {}).get('plan')
    edited_source = SOURCE.replace(EDIT[0]['old'], EDIT[0]['new'])
    assert edited_source != SOURCE
    edited, wall, text = await call('execute_model_code', {'mode': 'edit', 'document_path': path,
                                                           'expected_revision': revision, 'patch': EDIT,
                                                           'observe': False})
    data = edited.get('data') or {}
    rebuilt = data.get('rebuilt_components') or []
    report['edit'] = {'wall_sec': wall, 'success': edited.get('success'), 'rebuilt': rebuilt,
                      'preserved_count': data.get('preserved_count'), 'appearance': data.get('appearance'),
                      'warnings': data.get('warnings'), 'error': None if edited.get('success') else text[:4000]}
    save()
    assert edited.get('success'), text[:4000]
    assert wall < EDIT_LIMIT_SEC, report['edit']
    assert set(BASE + ON_BODY) <= set(rebuilt), sorted(set(BASE + ON_BODY) - set(rebuilt))
    assert not set(KEPT) & set(rebuilt), sorted(set(KEPT) & set(rebuilt))
    revision = data['revision']
    report['health_after_edit'] = await health()
    save()
    assert report['health_after_edit']['healthy'] and not report['health_after_edit']['error_count'], \
        report['health_after_edit']
    edited_draft, _ = draft_boxes(edited_source)
    bodies, _ = await inspect(path, revision)
    report['after_edit'] = {'native': {name: box_of(item) for name, item in bodies.items()}, 'draft': edited_draft,
                            'max_difference_mm': compare(bodies, edited_draft)}
    save()
    assert all(v <= DRAFT_TOLERANCE_MM for v in report['after_edit']['max_difference_mm'].values()), \
        report['after_edit']
    # The floor moved: the body now reaches 1 mm lower than before.
    assert box_of(bodies['Body'])[1] < report['native']['Body']['bbox'][1] - .8, report['after_edit']
    report['colours_after_edit'] = check_colours(await python(COLOURS))
    save()
    assert not report['colours_after_edit']['problems'], report['colours_after_edit']
    # Delivery with colours: three solids in the STEP.
    exported, wall, text = await call('export_model', {'document_path': path, 'expected_revision': revision,
                                                       'directory': str(output / 'export'), 'appearance': True})
    report['export'] = {'success': exported.get('success'), 'wall_sec': wall, 'text': text[:1500]}
    save()
    assert exported.get('success'), text[:3000]
    manifest = json.loads((output / 'export' / 'manifest.json').read_text(encoding='utf-8'))
    step = next(item for item in manifest['files'] if item['kind'] == 'step')['inspection']
    report['step'] = {key: step.get(key) for key in ('solid_body_count', 'surface_body_count', 'appearance')}
    assert step['solid_body_count'] == 3, step
    report['status'] = 'CAR_BODY_LITE_PASS'


if __name__ == '__main__':
    run(main, __doc__)
