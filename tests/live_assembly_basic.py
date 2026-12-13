"""Live: tools on an assembly, reading it and the raw path with helpers, on SW2026.

    python tests/live_assembly_basic.py --output D:/.../assembly_basic_a

Three fixture parts built by shape programs in <output> (a block 40 x 20 x 40 mm with a bore of 6 mm, a lid
40 x 5 x 40 mm, a pin of 5.8 x 30 mm) and an assembly of them placed by matrices with add_components: the placements
read back to 1e-6 mm, get_model_context lists the three components, interference finds the pin inside the lid
(and SolidWorks' interference manager agrees) and nothing after the pin is moved down, the answer of the script
names the moved pin, the pin clears the bore by 0.1 mm, export_model writes the STEP and an STL per part in the
coordinates of that part, observe_model shows the assembly, a part tool is refused, and the assembly opens again
without a dialog. The report is <output>/report.json.
"""
import json
import math
import struct
import time
from pathlib import Path

from live_common import CLOSE, call, expert, python, run  # noqa: E402

FIXTURES = {
    'block': """model.prism('Block', [(-20, -20), (20, -20), (20, 20), (-20, 20)], 20, center=(0, 10, 0), axis='Y')
model.revolve('Bore', [(-1, 3), (21, 3)])
model.combine('Housing', ['Block', 'Bore'], operation='difference')
model.appearance('Housing', (90, 140, 200))
""",
    'lid': """model.prism('Lid', [(-20, -20), (20, -20), (20, 20), (-20, 20)], 5, center=(0, 2.5, 0), axis='Y')
model.appearance('Lid', (220, 120, 60))
""",
    'pin': """model.revolve('Pin', [(0, 2.9), (30, 2.9)])
model.appearance('Pin', (60, 180, 90))
""",
}

PLACE = r"""import json
models = ARGS['models']
wanted = [{'path': models + '/block.SLDPRT'}, {'path': models + '/lid.SLDPRT', 'at': [0, 20, 0], 'fixed': False},
          {'path': models + '/pin.SLDPRT', 'at': [0, 5, 0], 'rotate': ('y', 30), 'fixed': False}]
added = add_components(wanted)
placed = {name: transform_of(name) for name in ('block-1', 'lid-1', 'pin-1')}
result = {'added': added, 'placed': placed, 'interference': interference(manager=True),
          'clearance': clearance('pin-1', 'block-1'), 'missing': add_component('C:/nowhere/x.SLDPRT')}
print(json.dumps(result))
"""

MOVE = r"""import json
moved = set_transform('pin-1', at=[0, -12, 0])
print(json.dumps({'moved': moved, 'interference': interference()}))
"""


def stl_box(path):
    data = Path(path).read_bytes()
    count = struct.unpack('<I', data[80:84])[0]
    lo, hi = [1e9] * 3, [-1e9] * 3
    for index in range(count):
        base = 84 + index * 50 + 12
        for corner in range(3):
            for axis, value in enumerate(struct.unpack('<fff', data[base + 12 * corner: base + 12 * corner + 12])):
                lo[axis], hi[axis] = min(lo[axis], value), max(hi[axis], value)
    return {'triangles': count, 'min': [round(v, 3) for v in lo], 'max': [round(v, 3) for v in hi]}


def near(a, b, tolerance=1e-6):
    return a is not None and abs(a - b) <= tolerance


async def main(output, report, save):
    models = output / 'models'
    models.mkdir()
    for name, code in FIXTURES.items():
        result, seconds, text = await call('execute_model_code', {'mode': 'create', 'code': code, 'observe': False,
                                                                  'output_path': str(models / f'{name}.SLDPRT')})
        assert result.get('success'), text[:2000]
    await python(CLOSE % str(output).lower())
    assembly = output / 'basic.SLDASM'
    created, _, text = await expert('create_new_assembly', {})
    assert created.get('success'), text
    saved, _, text = await expert('save_document', {'filepath': str(assembly)})
    assert saved.get('success'), text
    placed, _, text = await expert('execute_python', {'document_path': str(assembly), 'code': PLACE,
                                                      'args': {'models': str(models).replace('\\', '/')}})
    assert placed.get('success'), text[:3000]
    first = json.loads(placed['data']['stdout'].strip().splitlines()[-1])
    report['place'] = first
    await expert('save_document', {})
    refused, _, _ = await expert('list_bodies', {})
    context, _, _ = await call('get_model_context', {'document_path': str(assembly)})
    revision_only, _, _ = await call('get_model_context', {'document_path': str(assembly), 'detail': 'revision'})
    report['context'] = context.get('data')
    moved, _, text = await expert('execute_python', {'document_path': str(assembly), 'code': MOVE})
    assert moved.get('success'), text[:3000]
    second = json.loads(moved['data']['stdout'].strip().splitlines()[-1])
    report['move'] = {**second, 'changes': moved['data'].get('changes'), 'message': moved.get('message')}
    await expert('save_document', {})
    context_after, _, _ = await call('get_model_context', {'document_path': str(assembly)})
    revision = context_after['data']['revision']
    views, _, _ = await call('observe_model', {'document_path': str(assembly), 'expected_revision': 'current',
                                               'views': ['isometric', 'front'], 'width': 600,
                                               'directory': str(output / 'views')})
    report['observe'] = views.get('data')
    delivery, _, text = await call('export_model', {'document_path': str(assembly), 'expected_revision': revision,
                                                    'directory': str(output / 'delivery'), 'appearance': True})
    report['export'] = delivery.get('data')
    folder = output / 'delivery'
    files = sorted(p.relative_to(folder).as_posix() for p in folder.rglob('*') if p.is_file()) \
        if folder.is_dir() else []
    boxes = {p.stem: stl_box(p) for p in (folder / 'stl').glob('*.stl')} if folder.is_dir() else {}
    report['delivery'] = {'files': files, 'stl_boxes': boxes}
    await python(CLOSE % str(output).lower())
    started = time.perf_counter()
    reopened, _, text = await expert('open_document', {'filepath': str(assembly)})
    reopen_sec = time.perf_counter() - started
    health, _, _ = await expert('feature_health', {})
    context_reopened, _, _ = await call('get_model_context', {'document_path': str(assembly)})
    report['reopen'] = {'success': reopened.get('success'), 'seconds': round(reopen_sec, 2), 'text': text[:300],
                        'health': health.get('data'), 'revision': context_reopened.get('data', {}).get('revision')}
    save()

    requested = {'block-1': ([0, 0, 0], []), 'lid-1': ([0, 20, 0], []), 'pin-1': ([0, 5, 0], [['y', 30.0]])}
    components = (context.get('data') or {}).get('assembly', {}).get('components') or []
    overlaps = first['interference']['overlaps']
    lid_pin = math.pi * 2.9 ** 2 * 5
    checks = {
        'add_components placed three parts': first['added']['ok'] and
            [item['component'] for item in first['added']['components']] == ['block-1', 'lid-1', 'pin-1'],
        'placements read back to 1e-6 mm': all(
            all(near(a, b) for a, b in zip(first['placed'][name]['at'], at)) and
            [[axis, round(value, 6)] for axis, value in first['placed'][name]['rotate']] == rotate
            for name, (at, rotate) in requested.items()),
        'block fixed, lid and pin free': [first['placed'][name]['fixed'] for name in requested] == [True, False, False],
        'a missing file is refused before any change': first['missing']['reason'] == 'FILE_NOT_FOUND' and
            first['missing']['part_changed'] is False,
        'get_model_context lists the three components in tree order':
            [item['name'] for item in components] == ['block-1', 'lid-1', 'pin-1'] and
            [item['file'] for item in components] == ['block.SLDPRT', 'lid.SLDPRT', 'pin.SLDPRT'],
        'detail=revision gives the same revision': revision_only['data']['revision'] == context['data']['revision'],
        'interference finds the pin inside the lid': len(overlaps) == 1 and
            (overlaps[0]['a'], overlaps[0]['b']) == ('lid-1', 'pin-1') and near(overlaps[0]['volume_mm3'], lid_pin, .01),
        'the interference manager agrees': first['interference']['manager']['agrees'] is True,
        'the pin clears the bore by 0.1 mm': near(first['clearance']['clearance_mm'], .1, .001),
        'a part tool is refused on the assembly': refused.get('error_name') == 'ASSEMBLY_NOT_SUPPORTED',
        'set_transform moves the pin down 17 mm': second['moved']['ok'] and near(second['moved']['moved_mm'], 17.),
        'no overlap after the move': second['interference']['overlaps'] == [],
        'the script answer names the moved pin': [item['component'] for item in
                                                  (report['move']['changes'] or {}).get('components_moved', [])]
            == ['pin-1'] and '=== Components ===' in report['move']['message'],
        'observe_model shows the assembly': len((views.get('data') or {}).get('images') or []) == 2,
        'export writes the STEP, the 3MF and an STL per part': delivery.get('success') and
            {'model.step', 'model.3mf', 'manifest.json', 'stl/block.stl', 'stl/lid.stl', 'stl/pin.stl'} <= set(files),
        'every STL lies in the coordinates of its part': boxes.get('lid', {}).get('min', [0, 1])[1] == 0.0 and
            near(boxes.get('lid', {}).get('max', [0, 0])[1], 5., 1e-3) and
            near(boxes.get('pin', {}).get('max', [0, 0])[1], 30., 1e-3),
        'the assembly opens again without a dialog': reopened.get('success') and reopen_sec < 20,
        'feature_health after reopening': (health.get('data') or {}).get('assembly', {}).get('components') == 3,
    }
    report['checks'] = checks
    report['status'] = 'PASSED' if all(checks.values()) else 'FAILED: ' + ', '.join(
        name for name, passed in checks.items() if not passed)
    save()


if __name__ == '__main__':
    run(main, __doc__)
