"""Live: the recipes of shape programs.

Runs the server dispatcher in this process (its own STA executor) and writes only into a NEW folder.

    python tests/live_shape_recipes.py --output D:/.../recipes_live

One part on a curved host (a cylinder of radius 20 along Z), built once and edited once, every result measured
with native rays:
- recess (floor='plane', draft 20): the floor 3 mm under its plane (0.02 mm), the four walls at 20 degrees (0.5);
- inlay in the side: a separate body, its top 0.3 mm under the face, 0.8 mm thick (0.02 mm), on the pocket floor;
- raised_strip on the top: 0.35 mm high (0.02 mm), its underside on the face, no intersection with the host;
- facet across the end: flat within 0.005 mm;
- groove around the top: 3 pieces, 0.15 mm deep (0.02 mm) along the whole line, joints included, a circular
  section (0.112 mm deep 0.1 mm off the line), nothing beside it;
- an edit of the recess depth (3 -> 4): its floor plane, floor outline and cut are built again, the floor follows;
- export: STEP with the three solids.
The report is <output>/recipes.json.
"""
import argparse
import asyncio
import json
import math
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from solidworks_mcp import server  # noqa: E402

R = 20.
SOURCE = """body = model.revolve('Body', [(0, 20), (80, 20)], axis='Z')
top = model.plane('Top20', origin=(0, 20, 0), normal=(0, 1, 0))
lamp = model.outline('LampOutline', top, [('line', (-6, -14), (6, -14)), ('line', (6, -14), (6, -6)),
                                           ('line', (6, -6), (-6, -6)), ('line', (-6, -6), (-6, -14))])
niche = model.recess('Lamp', body, lamp, depth=3, draft=20)
points = [(20 * sin(radians(a)), 20 * cos(radians(a)), 24) for a in range(-80, 81, 20)]
seam = model.groove('Seam0', niche, points, max_piece_mm=20)
side = model.plane('Side', origin=(21, 0, 0), normal=(1, 0, 0))
rest, glass = model.inlay('Glass', seam, model.outline('GlassOutline', side, [('circle', (-40, 0), 5)]))
above = model.plane('Above', origin=(0, 23, 0), normal=(0, 1, 0))
model.raised_strip('Trim', rest, model.outline('TrimOutline', above, [('line', (-12, -56), (12, -56)),
    ('line', (12, -56), (12, -54)), ('line', (12, -54), (-12, -54)), ('line', (-12, -54), (-12, -56))]), 0.35)
end = model.plane('End', origin=(0, 17, 77), normal=(0, 1, 1))
model.facet('Bevel', rest, model.outline('BevelOutline', end, [('line', (-25, -8), (25, -8)), ('line', (25, -8), (25, 8)),
    ('line', (25, 8), (-25, 8)), ('line', (-25, 8), (-25, -8))]))
"""
HOST = 'Bevel'
BODIES = ['Bevel', 'Glass', 'Trim']
DEEPER = [{'old': "depth=3, draft=20", 'new': "depth=4, draft=20"}]
TAN20 = math.tan(math.radians(20))

RAYS = """import json
spec = json.loads(%r)
out = {}
for key, item in spec.items():
    out[key] = ray_cast(item['origins'], item['direction'], bodies=item.get('bodies'), mode=item.get('mode', 'first'))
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


def joints():
    """The angles where the pieces of the groove meet, from the plan (COM-free)."""
    from solidworks_mcp.shape_equations import plan_recipes
    from solidworks_mcp.shape_program import run_program
    spec = next(s for s in plan_recipes(run_program(SOURCE), {}) if s['id'] == 'Seam0')
    pieces = spec['freeform']['pieces']
    return len(pieces), [math.degrees(math.atan2(p['samples'][-1][0], p['samples'][-1][1])) for p in pieces[:-1]]


def ray_spec(floor_y, joint_angles):
    n = 1 / math.sqrt(2)
    facet = []
    for a in (-8, -4, 0, 4, 8):
        for b in (-2, 0, 2):
            p = (a, 17 + b * n, 77 - b * n)
            if p[0] ** 2 + p[1] ** 2 <= (R - 1) ** 2 and p[2] <= 79:
                facet.append([p[0], p[1] + 5 * n, p[2] + 5 * n])
    angles = sorted(set([float(a) for a in range(-78, 79, 3)] + [round(a, 3) for a in joint_angles]))
    groove = [[25 * math.sin(math.radians(a)), 25 * math.cos(math.radians(a)), 24] for a in angles]
    radial = [[-math.sin(math.radians(a)), -math.cos(math.radians(a)), 0] for a in angles]
    beside = [-60, -30, 0, 30, 60]

    def ring(z):
        return [[25 * math.sin(math.radians(a)), 25 * math.cos(math.radians(a)), z] for a in beside]
    inlay = [[30, y, z] for y, z in ((0, 40), (3, 40), (-3, 40), (0, 43), (0, 37), (2, 42))]
    strip = [[x, 30, 55] for x in (-10, -5, 0, 5, 10)]
    spec = {'floor': {'origins': [[x, 30, 10] for x in (-4, -2, 0, 2, 4)] + [[0, 30, z] for z in (7.5, 12.5)],
                      'direction': [0, -1, 0], 'bodies': [HOST]},
            'inlay': {'origins': inlay, 'direction': [-1, 0, 0], 'bodies': ['Glass'], 'mode': 'all'},
            'pocket': {'origins': inlay, 'direction': [-1, 0, 0], 'bodies': [HOST]},
            'strip': {'origins': strip, 'direction': [0, -1, 0], 'bodies': ['Trim'], 'mode': 'all'},
            'strip_host': {'origins': strip, 'direction': [0, -1, 0], 'bodies': [HOST]},
            'facet': {'origins': facet, 'direction': [0, -n, -n], 'bodies': [HOST]},
            'groove': {'origins': groove, 'direction': radial, 'bodies': [HOST]},
            'groove_off': {'origins': ring(23.9) + ring(24.1), 'direction': [[-p[0] / 25, -p[1] / 25, 0]
                                                                          for p in ring(24) * 2], 'bodies': [HOST]},
            'groove_beside': {'origins': ring(23.6) + ring(24.4), 'direction': [[-p[0] / 25, -p[1] / 25, 0]
                                                                            for p in ring(24) * 2], 'bodies': [HOST]}}
    # The four drafted walls, 0.4 and 1.4 mm above the floor, from the middle of the recess.
    for label, direction in (('wall_px', [1, 0, 0]), ('wall_nx', [-1, 0, 0]), ('wall_pz', [0, 0, 1]),
                             ('wall_nz', [0, 0, -1])):
        spec[label] = {'origins': [[0, floor_y + .4, 10], [0, floor_y + 1.4, 10]], 'direction': direction,
                       'bodies': [HOST]}
    return spec, angles


def measure(hits, floor_y, angles):
    """Every measured value against its expectation; failures list what is off."""
    facts, failures = {}, []

    def check(label, value, expected, tolerance):
        ok = value is not None and abs(value - expected) <= tolerance
        if not ok:
            failures.append({'check': label, 'value': value, 'expected': expected, 'tolerance': tolerance})
        return value

    floors = [h['point'][1] if h else None for h in hits['floor']]
    facts['floor_y'] = [check('floor', y, floor_y, .02) for y in floors]
    walls = {}
    for label, edge in (('wall_px', 6), ('wall_nx', 6), ('wall_pz', 4), ('wall_nz', 4)):
        low, high = hits[label]
        if low is None or high is None:
            failures.append({'check': label, 'value': None})
            continue
        angle = math.degrees(math.atan2(high['distance'] - low['distance'], 1.0))
        walls[label] = {'angle_deg': round(angle, 4), 'at_floor_mm': round(low['distance'] - .4 * TAN20, 4)}
        check(label + '_angle', angle, 20, .5)
        check(label + '_edge', low['distance'] - .4 * TAN20, edge, .02)
    facts['walls'] = walls
    inlay = []
    for origin, glass, pocket in zip(hits['inlay_origins'], hits['inlay'], hits['pocket']):
        face = math.sqrt(R ** 2 - origin[1] ** 2)
        row = {'y': origin[1], 'z': origin[2]}
        if len(glass) < 2 or pocket is None:
            failures.append({'check': 'inlay', 'at': origin, 'hits': len(glass)})
            continue
        row['top_below_face'] = round(face - glass[0]['point'][0], 5)
        row['thickness'] = round(glass[0]['point'][0] - glass[-1]['point'][0], 5)
        row['on_floor'] = round(glass[-1]['point'][0] - pocket['point'][0], 5)
        check('inlay_top', row['top_below_face'], .3, .02)
        check('inlay_thickness', row['thickness'], .8, .02)
        check('inlay_on_floor', row['on_floor'], 0, .005)
        inlay.append(row)
    facts['inlay'] = inlay
    strip = []
    for origin, trim, host in zip(hits['strip_origins'], hits['strip'], hits['strip_host']):
        face = math.sqrt(R ** 2 - origin[0] ** 2)
        if len(trim) < 2 or host is None:
            failures.append({'check': 'strip', 'at': origin, 'hits': len(trim)})
            continue
        row = {'x': origin[0], 'height': round(trim[0]['point'][1] - trim[-1]['point'][1], 5),
               'underside_on_face': round(trim[-1]['point'][1] - host['point'][1], 5),
               'face_y': round(host['point'][1] - face, 5)}
        check('strip_height', row['height'], .35, .02)
        check('strip_on_face', row['underside_on_face'], 0, .005)
        strip.append(row)
    facts['strip'] = strip
    n = 1 / math.sqrt(2)
    off = [abs((h['point'][1] - 17) * n + (h['point'][2] - 77) * n) if h else None for h in hits['facet']]
    facts['facet_off_plane'] = [None if v is None else round(v, 6) for v in off]
    for value in off:
        check('facet_flat', value, 0, .005)
    depths = [None if h is None else round(h['distance'] - 5, 5) for h in hits['groove']]
    facts['groove'] = [{'angle': a, 'depth': d} for a, d in zip(angles, depths)]
    for angle, depth in zip(angles, depths):
        check(f'groove_depth_{angle:g}', depth, .15, .02)
    off_line = [None if h is None else round(h['distance'] - 5, 5) for h in hits['groove_off']]
    facts['groove_off_line'] = off_line
    for depth in off_line:
        check('groove_section', depth, math.sqrt(.15 ** 2 - .1 ** 2), .02)
    beside = [None if h is None else round(h['distance'] - 5, 5) for h in hits['groove_beside']]
    facts['groove_beside'] = beside
    for depth in beside:
        check('groove_beside', depth, 0, .005)
    return facts, failures


async def rays(floor_y, angles_from_plan):
    spec, angles = ray_spec(floor_y, angles_from_plan)
    hits = await python(RAYS % json.dumps(spec))
    hits['inlay_origins'] = spec['inlay']['origins']
    hits['strip_origins'] = spec['strip']['origins']
    return measure(hits, floor_y, angles)


async def main(args):
    output = Path(args.output).resolve()
    if output.exists():
        raise SystemExit('Output folder already exists: ' + str(output))
    output.mkdir(parents=True)
    report = {'started_at': time.time()}

    def save():
        (output / 'recipes.json').write_text(json.dumps(report, indent=2, default=str), encoding='utf-8')

    prefix = str(output.parent / 'recipes_')
    report['closed_before'] = await python(CLOSE % prefix.lower())
    try:
        await run(output, report, save)
    finally:
        report['closed_after'] = await python(CLOSE % prefix.lower())
        report['finished_at'] = time.time()
        save()
    print(report.get('status'), flush=True)


async def run(output, report, save):
    count, joint_angles = joints()
    report['plan'] = {'pieces': count, 'joints_deg': joint_angles}
    assert count == 3, report['plan']
    analyzed, _, text = await call('execute_model_code', {'mode': 'analyze', 'code': SOURCE})
    assert analyzed.get('success'), text[:3000]
    draft = analyzed['data']['draft']
    report['analyze'] = {'bodies': draft['bodies'], 'estimated': draft.get('estimated'),
                         'warnings': analyzed['data'].get('warnings'),
                         'components': analyzed['data'].get('component_count')}
    save()
    assert not report['analyze']['warnings'], report['analyze']
    assert sorted(draft['bodies']) == BODIES, report['analyze']
    path = str(output / 'recipes.SLDPRT')
    created, wall, text = await call('execute_model_code', {'mode': 'create', 'output_path': path, 'code': SOURCE,
                                                            'observe': False})
    data = created.get('data') or {}
    report['create'] = {'wall_sec': wall, 'success': created.get('success'), 'warnings': data.get('warnings'),
                        'bodies': data.get('bodies'), 'timings_ms': data.get('timings_ms'),
                        'error': None if created.get('success') else text[:4000]}
    save()
    assert created.get('success'), text[:4000]
    revision = data['revision']
    context, _, _ = await call('get_model_context', {'detail': 'full'})
    components = context['data']['components']
    report['components'] = {name: {key: value for key, value in components[name].items()
                                   if key not in ('frame', 'polygons', 'dependencies')}
                            for name in ('Lamp', 'Glass', 'Glass_Pocket', 'Trim', 'Bevel', 'Seam0')}
    save()
    groove = components['Seam0'].get('groove') or {}
    assert groove.get('pieces') == 3, groove
    inspected, _, text = await call('inspect_model', {
        'document_path': path, 'expected_revision': revision, 'bodies': BODIES, 'precision': 'delivery',
        'body_pairs': [{'id': 'trim', 'a': {'body': 'Trim'}, 'b': {'body': HOST}},
                       {'id': 'glass', 'a': {'body': 'Glass'}, 'b': {'body': HOST}}]})
    assert inspected.get('success'), text[:3000]
    idata = inspected['data']
    bodies = {item['name']: item for item in idata.get('bodies') or []}
    pairs = {item['id']: item for item in idata.get('body_pairs') or []}
    report['inspect'] = {'bodies': {name: {'volume': item.get('volume'), 'bbox': item.get('bbox')}
                                    for name, item in bodies.items()},
                         'pairs': {key: {k: pair.get(k) for k in ('relation', 'boundary_distance_mm',
                                                                 'intersection_volume_mm3')}
                                   for key, pair in pairs.items()},
                         'kernel': idata.get('kernel') or idata.get('delivery')}
    save()
    assert sorted(bodies) == BODIES, sorted(bodies)
    for key in ('trim', 'glass'):
        pair = pairs[key]
        assert not (pair.get('intersection_volume_mm3') or 0) > 1e-6 and \
            (pair.get('boundary_distance_mm') or 0) < .01, pair
    assert abs(bodies['Glass']['volume'] - .8 * math.pi * 25) < .005 * .8 * math.pi * 25, bodies['Glass']
    assert abs(bodies['Trim']['volume'] - .35 * 24 * 2) < .005 * .35 * 48, bodies['Trim']
    facts, failures = await rays(17, joint_angles)
    report['measured'] = facts
    report['failures'] = failures
    save()
    assert not failures, failures
    # The recess 1 mm deeper: its floor, floor outline and cut are built again (and what depends on the body).
    planned, _, text = await call('execute_model_code', {'mode': 'analyze', 'document_path': path, 'patch': DEEPER})
    report['edit_plan'] = (planned.get('data') or {}).get('plan')
    edited, wall, text = await call('execute_model_code', {'mode': 'edit', 'document_path': path,
                                                           'expected_revision': revision, 'patch': DEEPER,
                                                           'observe': False})
    data = edited.get('data') or {}
    report['edit_depth'] = {'wall_sec': wall, 'success': edited.get('success'),
                            'rebuilt': data.get('rebuilt_components'), 'warnings': data.get('warnings'),
                            'error': None if edited.get('success') else text[:3000]}
    save()
    assert edited.get('success'), report['edit_depth']
    rebuilt = data.get('rebuilt_components') or []
    assert {'Lamp_Floor', 'Lamp_FloorOutline', 'Lamp'} <= set(rebuilt), rebuilt
    assert not {'Body', 'Top20', 'LampOutline'} & set(rebuilt), rebuilt
    revision = data['revision']
    facts, failures = await rays(16, joint_angles)
    report['measured_after_edit'] = facts
    report['failures_after_edit'] = failures
    save()
    assert not failures, failures
    exported, wall, text = await call('export_model', {'document_path': path, 'expected_revision': revision,
                                                       'directory': str(output / 'export')})
    report['export'] = {'success': exported.get('success'), 'wall_sec': wall, 'text': text[:1500]}
    save()
    assert exported.get('success'), text[:3000]
    manifest = json.loads((output / 'export' / 'manifest.json').read_text(encoding='utf-8'))
    step = next(item for item in manifest['files'] if item['kind'] == 'step')['inspection']
    report['step'] = {key: step.get(key) for key in ('solid_body_count', 'surface_body_count')}
    assert step['solid_body_count'] == 3, step
    report['status'] = 'SHAPE_RECIPES_PASS'


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--output', required=True, help='New folder; must not exist')
    try:
        asyncio.run(main(parser.parse_args()))
    finally:
        server.cad_executor.close()
