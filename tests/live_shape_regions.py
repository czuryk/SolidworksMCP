"""Live: zones and trimmed sheets of shape programs.

Runs the server dispatcher in this process (its own STA executor) and writes only into a NEW folder.

    python tests/live_shape_regions.py --output D:/.../regions_live

One part, built once and edited three times:
- a lens zone on the top of a box that a Boolean then takes (the zone lies on the result), a label zone in front
  of a cylinder (SolidWorks also splits its back: that piece keeps the colour of the knob);
- colours: exactly the zone faces in the zone colour, every other face in the colour of its body;
- a window cut out of a flat sheet and thickened (volume 2 (1200 - 36 pi)), a disc kept on a curved sheet;
- an edit of an unrelated parameter (the plate thickness) rebuilds the plate only, the colours stay;
- an edit of the box height rebuilds the lens zone on the new top, the colour follows it;
- an outline moved off the box: analyze warns SPLIT_OUTSIDE_FACES, the edit fails with it and the file is unchanged;
- export with appearance: STEP solids with colours.
The report is <output>/regions.json.
"""
import argparse
import asyncio
import hashlib
import json
import math
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from solidworks_mcp import server  # noqa: E402

RECT = "[('line', (-5, 5), (5, 5)), ('line', (5, 5), (5, 15)), ('line', (5, 15), (-5, 15)), ('line', (-5, 15), (-5, 5))]"
SOURCE = f"""H = model.parameter('H', 20)
Thk = model.parameter('Thk', 1)
box = model.rounded_prism('Box', 40, 30, H, 0, center=(0, H / 2, 0), axis='Y')
above = model.plane('Above', origin=(0, 40, 0), normal=(0, 1, 0))
lens = model.split_region('Lens', box, model.outline('LensOutline', above, [('circle', (0, 0), 6)]))
cap = model.dome('Cap', 6, 4, center=(-12, H, 8))
body = model.combine('Body', [box, cap])
knob = model.revolve('Knob', [(0, 10), (20, 10), (30, 0)], center_xz=(60, 0))
side = model.plane('Side', origin=(60, 0, 30), normal=(0, 0, 1))
label = model.split_region('Label', knob, model.outline('LabelOutline', side, {RECT}))
model.appearance(body, (70, 72, 78))
model.appearance(lens, (230, 200, 120))
model.appearance(knob, (40, 40, 44))
model.appearance(label, (200, 30, 30))
flat = model.planar_surface('Flat', model.outline('FlatOutline', 'Front', [('line', (100, 0), (140, 0)),
    ('line', (140, 0), (140, 30)), ('line', (140, 30), (100, 30)), ('line', (100, 30), (100, 0))]))
front2 = model.plane('Front2', origin=(120, 15, 20), normal=(0, 0, 1))
framed = model.trim_sheet('Framed', flat, model.outline('Window', front2, [('circle', (0, 0), 6)]), keep=(102, 2, 0))
model.thicken('Plate', framed, Thk, both=True)
model.curve('L1', [(150, 0, -10), (160, 2, -10), (170, 0, -10)])
model.curve('L2', [(150, 0, 10), (160, 2, 10), (170, 0, 10)])
model.curve('S1', [(150, 0, -10), (150, 3, 0), (150, 0, 10)])
model.curve('S2', [(170, 0, -10), (170, 3, 0), (170, 0, 10)])
roof = model.boundary_surface('Roof', ['L1', 'L2'], ['S1', 'S2'])
roof_above = model.plane('RoofAbove', origin=(160, 20, 0), normal=(0, 1, 0))
lid = model.trim_sheet('Lid', roof, model.outline('RoofHole', roof_above, [('circle', (0, 0), 4)]), keep=(160, 5, 0))
model.thicken('LidShell', lid, 0.5, both=True)
"""
BODIES = ['Body', 'Knob', 'LidShell', 'Plate']
GREY, LENS, KNOB, RED = [70, 72, 78], [230, 200, 120], [40, 40, 44], [200, 30, 30]
DISC = math.pi * 36
MISS = [{'old': "lens = model.split_region('Lens', box, model.outline('LensOutline', above, [('circle', (0, 0), 6)]))",
         'new': "lens = model.split_region('Lens', box, model.outline('LensOutline', above, [('circle', (200, 0), 6)]))"}]

COLOURS = """import json
from solidworks_mcp.automation.com_utils import com_get, typed
out = {}
for body in typed(doc, 'IPartDoc').GetBodies2(0, False) or []:
    rows = []
    for face in body.GetFaces() or []:
        face = typed(face, 'IFace2')
        values = com_get(face, 'MaterialPropertyValues', default=None)
        rgb = None if values is None else [round(float(v) * 255) for v in list(values)[:3]]
        rows.append({'rgb': rgb, 'area': round(float(face.GetArea()) * 1e6, 3),
                     'box': [round(float(v) * 1000, 2) for v in list(face.GetBox())]})
    out[str(com_get(body, 'Name'))] = rows
print(json.dumps(out))
"""
CLOSE = """import json
from solidworks_mcp.automation.com_utils import com_get
closed = []
for _ in range(8):
    active = sw.ActiveDoc
    path = str(com_get(active, 'GetPathName') or '') if active is not None else ''
    if not path.lower().startswith(%r):
        break
    closed.append(path)
    sw.CloseDoc(str(com_get(active, 'GetTitle')))
print(json.dumps(closed))
"""


async def call(name, arguments):
    started = time.perf_counter()
    rendered = await server._dispatch_tool(name, arguments)
    result = rendered.structuredContent
    while result and result.get('success') and (result.get('data') or {}).get('status') == 'RUNNING':
        rendered = await server._dispatch_tool('wait_operation', {'operation_id': result['data']['operation_id'],
                                                                  'wait_sec': 45})
        result = rendered.structuredContent
    text = rendered.content[0].text if getattr(rendered, 'content', None) else ''
    print(name, result.get('success'), round(time.perf_counter() - started, 1), 's', text[:300].replace('\n', ' '),
          flush=True)
    return result, round(time.perf_counter() - started, 2), text


async def python(code):
    result, _, text = await call('expert_tools', {'action': 'call', 'name': 'execute_python',
                                                  'arguments': {'code': code}})
    assert result.get('success'), text[:2000]
    data = result.get('data') or {}
    # A long output comes clipped, the whole text is in the file the answer names.
    printed = Path(data['stdout_path']).read_text(encoding='utf-8') if data.get('stdout_path') else data.get('stdout', '')
    return json.loads(printed.strip().splitlines()[-1])


def check_colours(colours, height):
    """The lens disc and the label are the only zone-coloured faces; the rest wear the colour of their body."""
    facts = {}
    body = colours['Body']
    lens = [f for f in body if f['rgb'] == LENS]
    facts['lens'] = lens
    assert len(lens) == 1 and abs(lens[0]['area'] - DISC) < .01 and abs(lens[0]['box'][1] - height) < .01, lens
    others = [f for f in body if f['rgb'] != LENS]
    assert all(f['rgb'] == GREY for f in others), [f for f in others if f['rgb'] != GREY]
    knob = colours['Knob']
    red = [f for f in knob if f['rgb'] == RED]
    facts['label'] = red
    assert len(red) == 1 and red[0]['box'][5] > 9.9, red          # the front piece (z up to 10)
    back = [f for f in knob if f['rgb'] == KNOB and abs(f['area'] - red[0]['area']) < .01]
    facts['label_back'] = back
    assert len(back) == 1 and back[0]['box'][2] < -9.9, back       # split too, in the colour of the knob
    assert all(f['rgb'] in (KNOB, RED) for f in knob), knob
    return facts


async def main(args):
    output = Path(args.output).resolve()
    if output.exists():
        raise SystemExit('Output folder already exists: ' + str(output))
    output.mkdir(parents=True)
    report = {'started_at': time.time()}

    def save():
        (output / 'regions.json').write_text(json.dumps(report, indent=2, default=str), encoding='utf-8')

    prefix = str(output.parent / 'regions_')
    report['closed_before'] = await python(CLOSE % prefix.lower())
    try:
        await run(output, report, save)
    finally:
        report['closed_after'] = await python(CLOSE % prefix.lower())
        report['finished_at'] = time.time()
        save()
    print(report.get('status'), flush=True)


async def inspect(path, revision):
    inspected, _, text = await call('inspect_model', {'document_path': path, 'expected_revision': revision,
                                                      'bodies': BODIES})
    assert inspected.get('success'), text[:2000]
    return {item['name']: item for item in inspected['data'].get('bodies') or []}


async def run(output, report, save):
    analyzed, _, text = await call('execute_model_code', {'mode': 'analyze', 'code': SOURCE})
    assert analyzed.get('success'), text[:3000]
    report['analyze'] = {'bodies': analyzed['data']['draft']['bodies'], 'sheets': analyzed['data']['draft'].get('sheets'),
                         'warnings': analyzed['data'].get('warnings')}
    save()
    assert not report['analyze']['warnings'], report['analyze']
    assert sorted(report['analyze']['bodies']) == BODIES, report['analyze']
    path = str(output / 'regions.SLDPRT')
    created, wall, text = await call('execute_model_code', {'mode': 'create', 'output_path': path, 'code': SOURCE,
                                                            'observe': False})
    data = created.get('data') or {}
    report['create'] = {'wall_sec': wall, 'success': created.get('success'), 'appearance': data.get('appearance'),
                        'warnings': data.get('warnings'), 'error': None if created.get('success') else text[:4000]}
    save()
    assert created.get('success'), text[:4000]
    revision = data['revision']
    context, _, _ = await call('get_model_context', {'detail': 'full'})
    components = context['data']['components']
    report['components'] = {name: {key: value for key, value in components[name].items()
                                   if key not in ('frame', 'polygons', 'dependencies')}
                            for name in ('Lens', 'Label', 'Framed', 'Lid', 'Box', 'Knob')}
    save()
    lens, label = components['Lens'], components['Label']
    assert lens['zone_faces'] == 1 and abs(lens['zone_area_mm2'] - DISC) < .01, lens
    assert label['zone_faces'] == 1 and label['split_faces'] == 1, label
    assert components['Box']['consumed_by'] == 'Body' and components['Knob']['bodies'] == ['Knob'], components['Knob']
    assert components['Framed']['trim']['kept'] == 'outside' and components['Lid']['trim']['kept'] == 'inside'
    bodies = await inspect(path, revision)
    report['inspect'] = {name: {'volume': item.get('volume'), 'bbox': item.get('bbox')} for name, item in bodies.items()}
    save()
    assert sorted(bodies) == BODIES, sorted(bodies)
    assert abs(bodies['Plate']['volume'] - 2 * (1200 - DISC)) < .01, bodies['Plate']
    assert abs(bodies['LidShell']['volume'] - 51.1136) < .6, bodies['LidShell']
    report['colours'] = check_colours(await python(COLOURS), 20)
    save()
    # An unrelated parameter: only the plate is built again, the colours are applied again.
    edited, wall, text = await call('execute_model_code', {'mode': 'edit', 'document_path': path,
                                                           'expected_revision': revision, 'parameters': {'Thk': 1.5},
                                                           'observe': False})
    data = edited.get('data') or {}
    report['edit_thickness'] = {'wall_sec': wall, 'success': edited.get('success'),
                                'rebuilt': data.get('rebuilt_components'), 'appearance': data.get('appearance'),
                                'error': None if edited.get('success') else text[:3000]}
    save()
    assert edited.get('success') and data.get('rebuilt_components') == ['Plate'], report['edit_thickness']
    revision = data['revision']
    report['colours_after_thickness'] = check_colours(await python(COLOURS), 20)
    # The box gets taller: the lens zone is built again on the new top and keeps its colour.
    edited, wall, text = await call('execute_model_code', {'mode': 'edit', 'document_path': path,
                                                           'expected_revision': revision, 'parameters': {'H': 24},
                                                           'observe': False})
    data = edited.get('data') or {}
    report['edit_height'] = {'wall_sec': wall, 'success': edited.get('success'),
                             'rebuilt': data.get('rebuilt_components'), 'updated': data.get('updated_components'),
                             'appearance': data.get('appearance'), 'error': None if edited.get('success') else text[:3000]}
    save()
    assert edited.get('success') and 'Lens' in (data.get('rebuilt_components') or []), report['edit_height']
    revision = data['revision']
    report['colours_after_height'] = check_colours(await python(COLOURS), 24)
    save()
    # The lens outline moved off the box: predicted, then refused natively, the saved part untouched.
    analyzed, _, text = await call('execute_model_code', {'mode': 'analyze', 'document_path': path, 'patch': MISS})
    report['miss_analyze'] = (analyzed.get('data') or {}).get('warnings')
    assert [w['code'] for w in report['miss_analyze'] or []] == ['SPLIT_OUTSIDE_FACES'], report['miss_analyze']
    before = hashlib.sha256(Path(path).read_bytes()).hexdigest()
    failed, _, text = await call('execute_model_code', {'mode': 'edit', 'document_path': path,
                                                        'expected_revision': revision, 'patch': MISS,
                                                        'observe': False})
    error = (failed.get('data') or {}).get('error') or {}
    report['miss_edit'] = {'success': failed.get('success'), 'code': error.get('code'),
                           'restored': error.get('document_restored'), 'message': error.get('message')}
    save()
    assert not failed.get('success') and error.get('code') == 'SPLIT_OUTSIDE_FACES', text[:3000]
    assert error.get('document_restored') and hashlib.sha256(Path(path).read_bytes()).hexdigest() == before
    exported, wall, text = await call('export_model', {'document_path': path, 'expected_revision': revision,
                                                       'directory': str(output / 'export'), 'appearance': True})
    report['export'] = {'success': exported.get('success'), 'wall_sec': wall, 'text': text[:1500]}
    save()
    assert exported.get('success'), text[:3000]
    manifest = json.loads((output / 'export' / 'manifest.json').read_text(encoding='utf-8'))
    step = next(item for item in manifest['files'] if item['kind'] == 'step')['inspection']
    report['step'] = step
    assert step['solid_body_count'] == 4 and step['appearance']['colour_rgb'] >= 4, step
    report['status'] = 'SHAPE_REGIONS_PASS'


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--output', required=True, help='New folder; must not exist')
    try:
        asyncio.run(main(parser.parse_args()))
    finally:
        server.cad_executor.close()
