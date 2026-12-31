"""Live: planes, outlines, curves and extrudes of shape programs.

Runs the server dispatcher in this process (its own STA executor) and writes only into a NEW folder.

    python tests/live_shape_freeform.py --output D:/.../freeform_live

One part, built once and edited twice:
- S1: an oblique plane: the native normal within 1e-6 (components[...].normal_deviation), a post on it whose
  native extents match the draft within 0.1 mm;
- S2 and S4-1: a rounded triangle of three lines and three tangent arcs on a floor plane 8 mm under the top of
  a box, cut through_all upward with a 25 degree draft outward: one native region, the removed volume within
  0.5 % of the draft, the floor 8 mm deep, the wall moves h * tan 25 between two heights (0.05 mm);
- S4-2: a peg up to the body of a revolve (a cone): gap under 0.01 mm, no intersection, extents as drafted;
- S3: a groove projected onto the cone: the native spline within 0.001 mm of the cone along its length;
- S4-3: a recess 1.1 mm past the cone face (offset_from_face, translate): the floor 1.1 mm under the cone
  along rays (0.02 mm);
- S4-4: a boss joined to A only, straddling A and a touching body B: B stays a body of its own;
- S4-5: an edit of the face origin rebuilds only the recess; an edit of the cone (a parameter of the revolve,
  updated in place) rebuilds the peg, the groove and the recess on the new cone.
The report is <output>/freeform.json.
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
from solidworks_mcp.shape_draft import draft_components, draft_extents  # noqa: E402
from solidworks_mcp.shape_program import run_program  # noqa: E402

TAN25 = math.tan(math.radians(25))
AXIS = (80., 0.)            # x, z of the cone axis


def rounded_triangle(vertices, radius):
    """Segments of a triangle with tangent arcs of radius at its corners (counter-clockwise vertices)."""
    def unit(v):
        length = math.hypot(*v)
        return (v[0] / length, v[1] / length)
    corners = []
    for i, vertex in enumerate(vertices):
        previous, following = vertices[i - 1], vertices[(i + 1) % 3]
        a = unit((previous[0] - vertex[0], previous[1] - vertex[1]))
        b = unit((following[0] - vertex[0], following[1] - vertex[1]))
        half = math.acos(max(-1., min(1., a[0] * b[0] + a[1] * b[1]))) / 2
        reach, center = radius / math.tan(half), radius / math.sin(half)
        bisector = unit((a[0] + b[0], a[1] + b[1]))
        mid = (vertex[0] + bisector[0] * (center - radius), vertex[1] + bisector[1] * (center - radius))
        corners.append(((vertex[0] + a[0] * reach, vertex[1] + a[1] * reach), mid,
                        (vertex[0] + b[0] * reach, vertex[1] + b[1] * reach)))
    segments = []
    for i, (start, mid, end) in enumerate(corners):
        segments.append(('arc', tuple(round(v, 9) for v in start), tuple(round(v, 9) for v in mid),
                         tuple(round(v, 9) for v in end)))
        segments.append(('line', tuple(round(v, 9) for v in end), tuple(round(v, 9) for v in corners[(i + 1) % 3][0])))
    return segments


LAMP = rounded_triangle([(-14., -8.), (14., -8.), (0., 12.)], 3.)
GROOVE = [(round(AXIS[0] + 10 * math.cos(math.radians(a)), 6), 40, round(10 * math.sin(math.radians(a)), 6))
          for a in (60, 82.5, 105, 127.5, 150)]
SOURCE = f"""Hk = model.parameter('Hk', 18)
box = model.rounded_prism('Box', 60, 40, 20, 0, center=(0, 10, 0), axis='Y')
floor = model.plane('Floor', origin=(0, 12, 0), normal=(0, 1, 0))
lamp = model.outline('Lamp', floor, {LAMP})
model.extrude('Pocket', lamp, operation='cut', until='through_all', draft=(25, 'outward'), scope=[box])
tilt = model.plane('Tilt', origin=(0, 5, -60), normal=(0.3, 1, 0.4))
post = model.outline('PostOutline', tilt, [('circle', (0, 0), 4), ('circle', (0, 0), 1.5)])
model.extrude('TiltPost', post, depth=6)
shelf = model.rounded_prism('Shelf', 12, 12, 4, 0, center=(45, 30, 20), axis='Y')
pin = model.outline('PinOutline', 'Top', [('circle', (45, -20), 2)])
model.extrude('Pin', pin, until='up_to_next')
lid = model.rounded_prism('Lid', 10, 10, 2, 0, center=(-45, 15, 0), axis='Y')
base = model.rounded_prism('Base', 10, 10, 10, 0, center=(-45, 5, 0), axis='Y')
over = model.plane('Over', origin=(0, 30, 0), normal=(0, 1, 0))
vent = model.outline('VentOutline', over, [('circle', (-45, 0), 1.5)])
model.extrude('Vent', vent, operation='cut', until='up_to_next', direction=(0, -1, 0), scope=[lid, base])
knob = model.revolve('Knob', [(0, 18), (8, 18), (Hk, 0)], center_xz=({AXIS[0]}, {AXIS[1]}))
high = model.plane('High', origin=(0, 40, 0), normal=(0, 1, 0))
peg = model.outline('PegOutline', high, [('circle', (88, 0), 2.5)])
model.extrude('Peg', peg, direction=(0, -1, 0), until=('up_to_body', knob))
model.surface_curve('Groove', knob, {GROOVE}, direction=(0, -1, 0))
recess = model.outline('RecessOutline', high, [('circle', (72, 0), 2.5)])
face = model.face(knob, origin=(72, 40, 0), direction=(0, -1, 0))
model.extrude('Recess', recess, operation='cut', direction=(0, -1, 0), until=('offset_from_face', face, -1.1),
              scope=[knob])
a = model.rounded_prism('A', 10, 10, 10, 0, center=(0, 5, 50), axis='Y')
b = model.rounded_prism('B', 10, 10, 10, 0, center=(10, 5, 50), axis='Y')
atop = model.plane('ATop', origin=(0, 10, 0), normal=(0, 1, 0))
cap = model.outline('CapOutline', atop, [('circle', (5, -50), 3)])
model.extrude('Cap', cap, operation='join', depth=4, scope=[a])
"""
FACE_EDIT = [{'old': 'origin=(72, 40, 0)', 'new': 'origin=(72.5, 40, 0.5)'}]
# The shelf changes its recipe (a box gets rounded corners): the pin up to it and everything after the pin
# is built again, so the pin meets the shelf as in a fresh build (6.38.0rc1 lost the pin's body here).
SHELF_EDIT = [{'old': "model.rounded_prism('Shelf', 12, 12, 4, 0,", 'new': "model.rounded_prism('Shelf', 12, 12, 4, 1,"}]
AFTER_PIN = ['Shelf', 'Pin', 'Lid', 'Base', 'Over', 'VentOutline', 'Vent', 'Knob', 'High', 'PegOutline', 'Peg',
             'Groove', 'RecessOutline', 'Recess', 'A', 'B', 'ATop', 'CapOutline', 'Cap']
BODIES = ['B', 'Cap', 'Peg', 'Pin', 'Pocket', 'Recess', 'Shelf', 'TiltPost', 'Vent']
LID_LEFT = 200 - 2 * math.pi * 1.5 ** 2      # the lid after the vent went through it (mm3)


def cone_height(r, apex):
    """Height of the cone of the knob at distance r from its axis: from (r 18, y 8) to (r 0, y apex)."""
    return apex - r * (apex - 8) / 18


def cone_distance(point, apex):
    r = math.hypot(point[0] - AXIS[0], point[2] - AXIS[1])
    slope = (apex - 8) / 18
    return abs(point[1] - cone_height(r, apex)) / math.sqrt(1 + slope * slope)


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


def box_of(item):
    box = item.get('bbox')
    if isinstance(box, dict):
        return list(box['min']) + list(box['max'])
    return list(box)


RAYS = """import json
hits = ray_cast(%s, %s, bodies=%s)
print(json.dumps([None if h is None else h['distance'] for h in hits]))
"""
CURVE = """import json
from solidworks_mcp.automation.com_utils import com_get, typed
sketch = com_get(automation._find_feature(doc, 'Groove'), 'GetSpecificFeature2')
segments = list(com_get(sketch, 'GetSketchSegments') or [])
curve = typed(com_get(segments[0], 'GetCurve'), 'ICurve')
ends = curve.GetEndParams()
points = []
for k in range(241):
    t = ends[1] + (ends[2] - ends[1]) * k / 240
    value = list(curve.Evaluate2(float(t), 0))
    points.append([v * 1000 for v in value[:3]])
print(json.dumps({'segments': len(segments), 'points': points}))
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


async def close_test_parts(prefix):
    """Close the parts of earlier runs of this test that are still open (never anything else)."""
    return await python(CLOSE % prefix.lower())


async def rays(origins, direction, body):
    return await python(RAYS % (json.dumps(origins), json.dumps(direction), json.dumps([body])))


async def measure(report, apex, key):
    """Floor, walls, groove and recess of the current part."""
    facts = {}
    facts['pocket_floor'] = (await rays([[0, 30, 0]], [0, -1, 0], 'Pocket'))[0]
    walls = await rays([[0, 13, 0], [0, 19.9, 0]], [0, 0, 1], 'Pocket')
    facts['pocket_walls'] = walls
    facts['pocket_wall_move'] = walls[1] - walls[0]
    probes = [[72 + dx, 40, dz] for dx, dz in ((0, 0), (1.2, 0), (-1.2, .5), (.3, -1.4))]
    floors = await rays(probes, [0, -1, 0], 'Recess')
    facts['recess_depth'] = [round(cone_height(math.hypot(p[0] - AXIS[0], p[2] - AXIS[1]), apex) - (40 - d), 4)
                             for p, d in zip(probes, floors)]
    curve = await python(CURVE)
    facts['groove_segments'] = curve['segments']
    facts['groove_max_distance'] = max(cone_distance(p, apex) for p in curve['points'])
    report[key] = facts
    assert abs(facts['pocket_floor'] - 18) < .02, facts
    expected = [8 + 1 * TAN25, 8 + 7.9 * TAN25]
    assert all(abs(w - e) < .02 for w, e in zip(walls, expected)), (walls, expected)
    assert abs(facts['pocket_wall_move'] - 6.9 * TAN25) < .05, facts
    assert all(abs(d - 1.1) < .02 for d in facts['recess_depth']), facts['recess_depth']
    assert facts['groove_segments'] == 1 and facts['groove_max_distance'] < .001, facts['groove_max_distance']
    return facts


async def main(args):
    output = Path(args.output).resolve()
    if output.exists():
        raise SystemExit('Output folder already exists: ' + str(output))
    output.mkdir(parents=True)
    report = {'started_at': time.time()}

    def save():
        (output / 'freeform.json').write_text(json.dumps(report, indent=2, default=str), encoding='utf-8')

    prefix = str(output.parent / 'freeform_')
    report['closed_before'] = await close_test_parts(prefix)
    try:
        await run(output, report, save)
    finally:
        report['closed_after'] = await close_test_parts(prefix)
        report['finished_at'] = time.time()
        save()
    print(report.get('status'), flush=True)


async def run(output, report, save):
    program = run_program(SOURCE)
    drafted = draft_components(program)
    extents = draft_extents(program, drafted)
    report['draft'] = {'bodies': extents['bodies'], 'estimated': extents['estimated'],
                       'volumes': {name: round(item['solid'].volume(), 3) for name, item in drafted.items()
                                   if item.get('solid') is not None and item.get('consumed_by') is None}}
    assert sorted(extents['bodies']) == BODIES, extents['bodies']
    assert sorted(extents['estimated']) == ['Peg', 'Pin', 'Recess', 'Vent'], extents['estimated']
    assert abs(extents['bodies']['Pin'][4] - 28) < .01, extents['bodies']['Pin']
    save()
    path = str(output / 'freeform.SLDPRT')
    created, wall, text = await call('execute_model_code', {'mode': 'create', 'output_path': path, 'code': SOURCE,
                                                            'observe': False})
    report['create'] = {'wall_sec': wall, 'success': created.get('success'),
                        'warnings': (created.get('data') or {}).get('warnings'),
                        'error': None if created.get('success') else text[:3000]}
    save()
    assert created.get('success'), text[:3000]
    context, _, _ = await call('get_model_context', {'detail': 'full'})
    components = context['data']['components']
    report['components'] = {name: {key: value for key, value in item.items()
                                   if key in ('bodies', 'consumed_by', 'normal_deviation', 'regions', 'output',
                                              'max_projection_mm', 'extrude', 'fit_rms_mm')}
                            for name, item in components.items()}
    save()
    for plane in ('Floor', 'Tilt', 'High', 'ATop'):
        assert components[plane]['normal_deviation'] < 1e-6, (plane, components[plane])
    assert components['Lamp']['regions'] == 1 and components['PostOutline']['regions'] == 2
    assert components['Box']['consumed_by'] == 'Pocket' and components['Knob']['consumed_by'] == 'Recess'
    assert components['A']['consumed_by'] == 'Cap' and components['B']['bodies'] == ['B']
    assert components['Lid']['consumed_by'] == 'Vent' and components['Base']['consumed_by'] == 'Vent'
    pin = components['Pin']['extrude']
    assert pin['next_body'] == 'Shelf' and abs(pin['attempts'][-1]['end_mm'] - 28) < .02, pin
    # The vent cuts through the lid only: the first body along it (named before the cut renamed the scope).
    assert components['Vent']['extrude']['next_body'] == 'Lid', components['Vent']
    warnings = [w for w in report['create']['warnings'] or [] if w.get('code') == 'DRAFT_NATIVE_EXTENT_MISMATCH']
    assert not warnings, warnings
    revision = created['data']['revision']
    vents = components['Vent']['bodies']
    names = sorted(set(BODIES) - {'Vent'} | set(vents))
    inspected, _, text = await call('inspect_model', {
        'document_path': path, 'expected_revision': revision, 'bodies': names,
        'body_pairs': [{'id': 'peg', 'a': {'body': 'Peg'}, 'b': {'body': 'Recess'}},
                       {'id': 'cap', 'a': {'body': 'Cap'}, 'b': {'body': 'B'}},
                       {'id': 'pin', 'a': {'body': 'Pin'}, 'b': {'body': 'Shelf'}}]})
    assert inspected.get('success'), text[:2000]
    data = inspected['data']
    bodies = {item['name']: item for item in data.get('bodies') or []}
    pairs = {item['id']: item for item in data.get('body_pairs') or []}
    report['inspect'] = {'bodies': {name: {'volume': item.get('volume'), 'bbox': box_of(item),
                                           'keys': sorted(item)} for name, item in bodies.items()}, 'pairs': pairs}
    save()
    assert sorted(bodies) == names, sorted(bodies)
    volumes = sorted(bodies[name]['volume'] for name in vents)
    report['vent_volumes'] = volumes
    assert len(vents) == 2 and abs(volumes[0] - LID_LEFT) < .01 and abs(volumes[1] - 1000) < .01, volumes
    assert abs(box_of(bodies['Pin'])[4] - 28) < .01 and (pairs['pin'].get('boundary_distance_mm') or 0) < .01, \
        (bodies['Pin'], pairs['pin'])
    for name in ('Pocket', 'TiltPost', 'Cap', 'Peg', 'Pin', 'Shelf'):
        native, draft = box_of(bodies[name]), extents['bodies'][name]
        assert max(abs(a - b) for a, b in zip(native, draft)) < .1, (name, native, draft)
    removed_native = 60 * 40 * 20 - bodies['Pocket']['volume']
    removed_draft = 60 * 40 * 20 - report['draft']['volumes']['Pocket']
    report['pocket_removed'] = {'native': removed_native, 'draft': removed_draft}
    assert abs(removed_native - removed_draft) < .005 * removed_draft, report['pocket_removed']
    peg = pairs['peg']
    report['peg_pair'] = peg
    assert (peg.get('boundary_distance_mm') or 0) < .01 and not (peg.get('intersection_volume_mm3') or 0) > 1e-6, peg
    save()
    await measure(report, 18, 'measured')
    save()
    # S4-5: the face origin moves on the same face: only the recess is built again.
    edited, wall, text = await call('execute_model_code', {'mode': 'edit', 'document_path': path,
                                                           'expected_revision': revision, 'patch': FACE_EDIT,
                                                           'observe': False})
    data = edited.get('data') or {}
    report['face_edit'] = {'wall_sec': wall, 'success': edited.get('success'),
                           'rebuilt': data.get('rebuilt_components'), 'error': None if edited.get('success') else text[:3000]}
    save()
    assert edited.get('success') and data.get('rebuilt_components') == ['Recess'], report['face_edit']
    # The cone becomes taller: the revolve is updated in place, what is fixed to it is built again.
    edited, wall, text = await call('execute_model_code', {'mode': 'edit', 'document_path': path,
                                                           'expected_revision': data['revision'],
                                                           'parameters': {'Hk': 20}, 'observe': False})
    data = edited.get('data') or {}
    report['cone_edit'] = {'wall_sec': wall, 'success': edited.get('success'),
                           'rebuilt': data.get('rebuilt_components'), 'updated': data.get('updated_components'),
                           'error': None if edited.get('success') else text[:3000]}
    save()
    assert edited.get('success') and sorted(data.get('rebuilt_components') or []) == ['Groove', 'Peg', 'Recess'], \
        report['cone_edit']
    await measure(report, 20, 'measured_after_edit')
    # The shelf gets rounded corners (a new recipe): everything after the pin is built again after it.
    edited, wall, text = await call('execute_model_code', {'mode': 'edit', 'document_path': path,
                                                           'expected_revision': data['revision'],
                                                           'patch': SHELF_EDIT, 'observe': False})
    data = edited.get('data') or {}
    report['shelf_edit'] = {'wall_sec': wall, 'success': edited.get('success'),
                            'rebuilt': data.get('rebuilt_components'), 'warnings': data.get('warnings'),
                            'error': None if edited.get('success') else text[:3000]}
    save()
    assert edited.get('success') and data.get('rebuilt_components') == AFTER_PIN, report['shelf_edit']
    context, _, _ = await call('get_model_context', {'components': ['Pin', 'Vent']})
    after = context['data']['components']
    report['after_shelf_edit'] = {name: after[name].get('extrude') for name in ('Pin', 'Vent')}
    save()
    assert after['Pin']['extrude']['next_body'] == 'Shelf' and \
        abs(after['Pin']['extrude']['attempts'][-1]['end_mm'] - 28) < .02, after['Pin']
    await measure(report, 20, 'measured_after_shelf_edit')
    report['status'] = 'SHAPE_FREEFORM_PASS'


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--output', required=True, help='New folder; must not exist')
    try:
        asyncio.run(main(parser.parse_args()))
    finally:
        server.cad_executor.close()
