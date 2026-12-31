"""Live: probe_model on a built part.

Runs the server dispatcher in this process (its own STA executor) and writes only into a NEW folder.

    python tests/live_probe_model.py --output D:/.../probe_live

A box 40 x 30 x 20 with a pocket 16 x 10 x 3 and a pad 6 x 4 x 2 on its top, built once:
- height_map from above (native rays, grid nodes 0.25 mm off every edge): the pocket a RECESS 3 mm deep, the pad
  a BUMP 2 mm high (0.01 mm), the base plane level, values at points, npz with the documented arrays;
- diff_reference against the STL export_model wrote of the same part: |difference| <= 0.01 mm everywhere, no
  region; the same with source='draft' (COM-free);
- diff_reference against the STL of a part with a 2 mm pocket: one MODEL_BELOW region 1 mm deep of the pocket area;
- rays: the pocket floor, the pad top and the box top with the components that made the faces;
- sections: the outline at z = 0 with the notch and the pad (764 mm2);
- argument checks answer INVALID_ARGUMENT before any ray.
The report is <output>/probe.json.
"""
import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from solidworks_mcp import server  # noqa: E402

SOURCE = """box = model.rounded_prism('Box', 40, 30, 20, 0, center=(0, 10, 0), axis='Y')
top = model.plane('Top20', origin=(0, 20, 0), normal=(0, 1, 0))
pit = model.outline('PitOutline', top, [('line', (-8, -5), (8, -5)), ('line', (8, -5), (8, 5)),
                                        ('line', (8, 5), (-8, 5)), ('line', (-8, 5), (-8, -5))])
pocket = model.extrude('Pocket', pit, operation='cut', direction=(0, -1, 0), depth={depth}, scope=[box])
pad = model.outline('PadOutline', top, [('line', (10, -2), (16, -2)), ('line', (16, -2), (16, 2)),
                                        ('line', (16, 2), (10, 2)), ('line', (10, 2), (10, -2))])
model.extrude('Boss', pad, operation='join', direction=(0, 1, 0), depth=2, scope=[pocket])
"""
DOWN = {'origin': [0, 30, 0], 'u': [1, 0, 0], 'v': [0, 0, 1]}          # w = u x v = -Y
BOX = [-15.25, 19.75, -12.25, 12.25]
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
    print(name, result.get('success'), round(time.perf_counter() - started, 1), 's', text[:240].replace('\n', ' '),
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


async def build(output, name, depth):
    path = str(output / f'{name}.SLDPRT')
    created, wall, text = await call('execute_model_code', {'mode': 'create', 'output_path': path,
                                                            'code': SOURCE.format(depth=depth), 'observe': False})
    assert created.get('success'), text[:3000]
    revision = created['data']['revision']
    exported, _, text = await call('export_model', {'document_path': path, 'expected_revision': revision,
                                                    'directory': str(output / f'{name}_export')})
    assert exported.get('success'), text[:3000]
    return path, revision, str(output / f'{name}_export' / 'stl' / 'Boss.stl'), wall


def near(value, expected, tolerance=.01):
    return value is not None and abs(value - expected) <= tolerance


async def run(output, report, save):
    shallow_path, shallow_revision, shallow_stl, _ = await build(output, 'probe_shallow', 2)
    path, revision, stl, wall = await build(output, 'probe', 3)
    report['create_sec'] = wall
    folder = str(output / 'probes')
    # Height map from above.
    probed, wall, text = await call('probe_model', {
        'mode': 'height_map', 'document_path': path, 'expected_revision': revision, 'frame': DOWN, 'box': BOX,
        'step_mm': 0.5, 'points': [[0.25, 0.25], [12.75, 0.25], [-12.25, 0.25]], 'directory': folder})
    assert probed.get('success'), text[:3000]
    data = probed['data']
    report['height_map'] = {key: data.get(key) for key in ('grid', 'depth_mm', 'base_plane', 'features', 'points',
                                                           'coverage', 'rays_cast', 'elapsed_ms', 'npz_path')}
    report['height_map']['wall_sec'] = wall
    save()
    kinds = {item['kind']: item for item in data['features']}
    assert set(kinds) == {'RECESS', 'BUMP'} and len(data['features']) == 2, data['features']
    assert near(kinds['RECESS']['max_mm'], 3) and kinds['RECESS']['size_mm'] == [16.0, 10.0], kinds['RECESS']
    assert near(kinds['RECESS']['depth_mm'][0], 13) and near(kinds['RECESS']['depth_mm'][1], 13), kinds['RECESS']
    assert near(kinds['BUMP']['max_mm'], 2) and kinds['BUMP']['size_mm'] == [6.0, 4.0], kinds['BUMP']
    assert abs(data['base_plane']['tilt_deg']) < 1e-3, data['base_plane']
    assert [round(p['depth_mm'], 3) for p in data['points']] == [13, 8, 10], data['points']
    assert data['coverage'] == 1 and data['rays_cast'] == 71 * 50, (data['coverage'], data['rays_cast'])
    with np.load(data['npz_path']) as arrays:
        report['npz_files'] = sorted(arrays.files)
        assert {'a', 'b', 'depth', 'body', 'bodies', 'normal', 'origin', 'u', 'v', 'w', 'step'} <= set(arrays.files)
        assert arrays['depth'].shape == (50, 71) and arrays['normal'].shape == (50, 71, 3)
        floor = arrays['normal'][25, 31]
        assert np.allclose(floor, [0, 1, 0], atol=1e-6), floor
    # The same part as an STL (export_model): no difference.
    diff_args = {'mode': 'diff_reference', 'frame': DOWN, 'box': BOX, 'step_mm': 0.5, 'tolerance_mm': 0.01,
                 'directory': folder}
    same, wall, text = await call('probe_model', {**diff_args, 'document_path': path, 'expected_revision': revision,
                                                  'reference_mesh': stl})
    assert same.get('success'), text[:3000]
    report['diff_same'] = {key: same['data'].get(key) for key in ('difference_mm', 'coverage', 'regions')}
    report['diff_same']['wall_sec'] = wall
    save()
    assert same['data']['difference_mm']['max_abs'] <= .01 and not same['data']['regions'], report['diff_same']
    drafted, wall, text = await call('probe_model', {**diff_args, 'document_path': path, 'source': 'draft',
                                                     'reference_mesh': stl})
    assert drafted.get('success'), text[:3000]
    report['diff_draft'] = {key: drafted['data'].get(key) for key in ('difference_mm', 'coverage', 'regions')}
    report['diff_draft']['wall_sec'] = wall
    save()
    assert drafted['data']['difference_mm']['max_abs'] <= .01 and not drafted['data']['regions'], report['diff_draft']
    # Against the part with a 2 mm pocket: the pocket of this one lies 1 mm under it.
    deeper, _, text = await call('probe_model', {**diff_args, 'document_path': path, 'expected_revision': revision,
                                                 'reference_mesh': shallow_stl})
    assert deeper.get('success'), text[:3000]
    regions = deeper['data']['regions']
    report['diff_deeper'] = {'difference_mm': deeper['data']['difference_mm'], 'regions': regions}
    save()
    assert len(regions) == 1 and regions[0]['kind'] == 'MODEL_BELOW', regions
    assert near(regions[0]['max_mm'], 1) and regions[0]['area_mm2'] == 160.0, regions
    # Rays: the components that made the faces.
    rays, _, text = await call('probe_model', {
        'mode': 'rays', 'document_path': path, 'expected_revision': revision,
        'rays': [{'origin': [0, 30, 0], 'direction': [0, -1, 0]}, {'origin': [13, 30, 0], 'direction': [0, -1, 0]},
                 {'origin': [-15, 30, 0], 'direction': [0, -1, 0]}, {'origin': [100, 30, 0], 'direction': [0, -1, 0]}]})
    assert rays.get('success'), text[:3000]
    report['rays'] = rays['data']['rays']
    save()
    hits = [item['hit'] for item in rays['data']['rays']]
    assert [None if h is None else round(h['point'][1], 4) for h in hits] == [17, 22, 20, None], hits
    assert [h['component'] for h in hits[:3]] == ['Pocket', 'Boss', 'Box'], hits
    # Sections at z = 0.
    section, _, text = await call('probe_model', {'mode': 'sections', 'document_path': path,
                                                  'expected_revision': revision, 'plane': {'axis': 'Z', 'offset_mm': 0},
                                                  'directory': folder})
    assert section.get('success'), text[:3000]
    report['sections'] = section['data']['bodies']
    save()
    loops = section['data']['bodies'][0]['polylines']
    assert len(loops) == 1 and loops[0]['role'] == 'outer' and near(loops[0]['area_mm2'], 764), loops
    # Refusals before any ray.
    refusals = {}
    for label, arguments in (('w_in_plane', {'mode': 'height_map', 'frame': {**DOWN, 'w': [1, 0, 0]}, 'box': BOX}),
                             ('plane_for_height_map', {'mode': 'height_map', 'frame': DOWN, 'box': BOX,
                                                       'plane': {'axis': 'Z'}})):
        refused, _, text = await call('probe_model', {'document_path': path, **arguments})
        refusals[label] = refused.get('error_name')
        assert not refused.get('success') and refused.get('error_name') == 'INVALID_ARGUMENT', text[:1500]
    # Rays are native: on a built part source='draft' means that part (H-23), on a program alone they are refused.
    ray = {'mode': 'rays', 'source': 'draft', 'rays': [{'origin': [0, 30, 0], 'direction': [0, -1, 0]}]}
    cast, _, text = await call('probe_model', {'document_path': path, **ray})
    assert cast.get('success') and cast['data']['source_chosen'].startswith('native'), text[:1500]
    assert near(cast['data']['rays'][0]['hit']['distance'], 13), text[:1500]
    refused, _, text = await call('probe_model', {'code': SOURCE.format(depth=3), **ray})
    refusals['rays_on_program'] = refused.get('error_name')
    assert not refused.get('success') and refused.get('error_name') == 'INVALID_ARGUMENT', text[:1500]
    report['refusals'] = refusals
    report['status'] = 'PROBE_MODEL_PASS'


async def main(args):
    output = Path(args.output).resolve()
    if output.exists():
        raise SystemExit('Output folder already exists: ' + str(output))
    output.mkdir(parents=True)
    report = {'started_at': time.time()}

    def save():
        (output / 'probe.json').write_text(json.dumps(report, indent=2, default=str), encoding='utf-8')

    prefix = str(output / 'probe').lower()
    report['closed_before'] = await python(CLOSE % prefix)
    try:
        await run(output, report, save)
    finally:
        report['closed_after'] = await python(CLOSE % prefix)
        report['finished_at'] = time.time()
        save()
    print(report.get('status'), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--output', required=True, help='New folder; must not exist')
    try:
        asyncio.run(main(parser.parse_args()))
    finally:
        server.cad_executor.close()
