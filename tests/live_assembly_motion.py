"""Live: subassemblies, pattern, mirror, joints and motion on SW2026.

    python tests/live_assembly_motion.py --output D:/.../assembly_motion_a

Fixture parts built by shape programs: a tire with a valve that stands 1.5 mm proud of it and a disc (in wheel/), a
body with four wheel arches of radius 12 mm and the same body with arches of 11 mm (in parts/). A wheel subassembly
is made by an assembly program with a port of its own ('hub', its axle axis). A car program places one wheel,
mirrors it through the middle plane and patterns both to the rear: four wheel subassemblies; every wheel has a
turning joint about its hub and a motion check over a full turn in steps of 15 degrees. analyze predicts the motion
on the draft solids; create builds the car and measures the motion on copies of the bodies (the valve clears the
arch by about 0.5 mm); get_model_context lists the parts inside the subassemblies; the helpers motion and children
work on the built car; an edit swaps in the body with arches 1 mm smaller and the motion fails with the angle of the
first contact (narrowed by bisection) and the pair (wheel, body), close to what the draft predicted; the wheels do
not move while their motion is measured. A motion check answers a summary (the span of the positions, the closest
position and its pair, the runs of positions in contact); the helper motion answers every position, with no
clearance where the bodies overlap (6.46.0rc10). The report is <output>/report.json.
"""
import json
from pathlib import Path

from live_common import call, expert, run  # noqa: E402

TIRE = """model.revolve('Ring', [(-3, 7), (-3, 10), (3, 10), (3, 7)], axis='Z', origin=(0, 0, 0), closed=True)
model.prism('Valve', [(-0.75, -0.75), (0.75, -0.75), (0.75, 0.75), (-0.75, 0.75)], 2, center=(0, -10.5, 0), axis='Y')
model.combine('Tire', ['Ring', 'Valve'])
"""
DISC = """model.revolve('Disc', [(-2, 7), (2, 7)], axis='Z', origin=(0, 0, 0))
"""


def body(radius):
    lines = ["model.prism('Box', [(-30, -60), (30, -60), (30, 60), (-30, 60)], 30, center=(0, 25, 0), axis='Y')"]
    for index, (x0, x1, z) in enumerate(((20, 31, 40), (20, 31, -40), (-31, -20, 40), (-31, -20, -40))):
        lines.append(f"model.revolve('Arch{index}', [({x0}, {radius}), ({x1}, {radius})], axis='X', "
                     f"origin=(0, 10, {z}))")
    lines.append("model.combine('Body', ['Box', 'Arch0', 'Arch1', 'Arch2', 'Arch3'], operation='difference')")
    return '\n'.join(lines) + '\n'


WHEEL = """asm = assembly('Wheel')
asm.part('tire', 'tire.SLDPRT')
asm.part('disc', 'disc.SLDPRT')
asm.port('hub', (0, 0, 0), (0, 0, 1))
"""

CAR = """asm = assembly('Car')
body = asm.part('body', 'parts/body12.SLDPRT')
wheel = asm.define('wheel', 'wheel/wheel.SLDASM')
fl = asm.place(wheel, 'wheel_FL', at=(25, 10, 40), rotate=('y', 90))
fr = asm.mirror([fl], plane='Right', part_plane='Right', name='wheel_FR')
rear = asm.pattern([fl] + fr, count=2, step=(0, 0, -80), name='{seed}_rear')
for w in [fl] + fr + rear:
    asm.check.motion(asm.joint(w.name + '_spin', w, axis=w.port('hub')), angles=range(0, 360, 15))
asm.check.no_interference()
"""

HELPERS = r"""import json
wheel = ARGS['wheel']
before = transform_of(wheel)
turned = motion(wheel, (wheel, 'hub'), angles=range(0, 360, 30))
inside = children(wheel)
after = transform_of(wheel)
rows = turned.get('positions') or []
print(json.dumps({'passed': turned.get('passed'), 'margin_mm': turned.get('margin_mm'),
                  'elapsed_ms': turned.get('elapsed_ms'), 'reason': turned.get('reason'), 'rows': len(rows),
                  'overlap_clearances': [row['clearance_mm'] for row in rows if row['overlap_mm3'] > 0],
                  'contacts': turned.get('contacts'), 'closest': turned.get('closest'),
                  'children': [item['name'] for item in inside], 'still': before['at'] == after['at'] and
                  before['rotate'] == after['rotate']}))
"""


def near(a, b, tolerance=1e-4):
    return a is not None and b is not None and len(a) == len(b) and all(abs(x - y) <= tolerance for x, y in zip(a, b))


def motions(data):
    return {item['joint']: item for item in (data or {}).get('checks') or [] if item.get('kind') == 'motion'}


async def main(output, report, save):
    for folder, name, code in (('wheel', 'tire', TIRE), ('wheel', 'disc', DISC), ('parts', 'body12', body(12)),
                               ('parts', 'body11', body(11))):
        (output / folder).mkdir(exist_ok=True)
        built, _, text = await call('execute_model_code', {'mode': 'create', 'code': code, 'observe': False,
                                                           'output_path': str(output / folder / f'{name}.SLDPRT')})
        assert built.get('success'), text[:2000]
    wheel, wheel_sec, text = await call('execute_model_code', {'mode': 'create', 'code': WHEEL,
                                                               'output_path': str(output / 'wheel' / 'wheel.SLDASM')})
    report['wheel'] = {'data': wheel.get('data'), 'seconds': wheel_sec, 'text': text[:600]}
    save()
    target = str(output / 'car.SLDASM')
    analyzed, _, text = await call('execute_model_code', {'mode': 'analyze', 'code': CAR, 'output_path': target})
    report['analyze'] = analyzed.get('data') or text[:2000]
    created, create_sec, text = await call('execute_model_code', {'mode': 'create', 'code': CAR,
                                                                  'output_path': target})
    report['create'] = {'data': created.get('data'), 'seconds': create_sec, 'text': text[:800]}
    save()
    names = {item['name']: item['component'] for item in (created.get('data') or {}).get('components') or []}
    context, _, _ = await call('get_model_context', {'document_path': target, 'detail': 'full'})
    assembly = (context.get('data') or {}).get('assembly') or {}
    report['context'] = {'components': assembly.get('components')}
    helped, _, text = await expert('execute_python', {'code': HELPERS, 'document_path': target,
                                                      'args': {'wheel': names.get('wheel_FL')}})
    report['helpers'] = json.loads(((helped.get('data') or {}).get('stdout') or '{}').strip().splitlines()[-1]) \
        if helped.get('success') else text[:3000]
    save()
    revision = (await call('get_model_context', {'document_path': target, 'detail': 'revision'}))[0]
    revision = (revision.get('data') or {}).get('revision')
    patch = [{'old': "'parts/body12.SLDPRT'", 'new': "'parts/body11.SLDPRT'"}]
    draft11, _, _ = await call('execute_model_code', {'mode': 'analyze', 'document_path': target, 'patch': patch})
    report['analyze11'] = draft11.get('data')
    edited, edit_sec, text = await call('execute_model_code', {'mode': 'edit', 'document_path': target,
                                                               'expected_revision': revision, 'patch': patch})
    report['edit'] = {'data': edited.get('data'), 'seconds': edit_sec, 'text': text[:800]}
    save()
    helped11, _, text = await expert('execute_python', {'code': HELPERS, 'document_path': target,
                                                        'args': {'wheel': names.get('wheel_FL')}})
    report['helpers11'] = json.loads(((helped11.get('data') or {}).get('stdout') or '{}').strip().splitlines()[-1]) \
        if helped11.get('success') else text[:3000]
    save()

    data = created.get('data') or {}
    placed = {item['name']: item for item in data.get('components') or []}
    native = motions(data)
    drafted = motions(report['analyze'] if isinstance(report['analyze'], dict) else {})
    native11 = motions(edited.get('data'))
    drafted11 = motions(report['analyze11'])
    records = {item['name']: item for item in report['context']['components'] or []}
    sub = records.get(names.get('wheel_FL')) or {}
    first = (native11.get('wheel_FL_spin') or {}).get('first_contact') or {}
    first_draft = (drafted11.get('wheel_FL_spin') or {}).get('first_contact') or {}
    helpers = report['helpers'] if isinstance(report['helpers'], dict) else {}
    helpers11 = report['helpers11'] if isinstance(report['helpers11'], dict) else {}
    front = native.get('wheel_FL_spin') or {}
    front11 = native11.get('wheel_FL_spin') or {}
    closest = front.get('closest') or {}
    wheel_program = ((wheel.get('data') or {}).get('record') or '')
    checks = {
        'the wheel subassembly builds with its hub port': wheel.get('success') is True and bool(wheel_program) and
            any(port['name'] == 'hub' for port in json.loads(Path(wheel_program).read_text(encoding='utf-8'))
                ['program'].get('ports') or []),
        'analyze predicts every turn free on the draft solids': len(drafted) == 4 and
            all(item.get('passed') is True for item in drafted.values()),
        'four wheel subassemblies by mirror and pattern': created.get('success') is True and
            near(placed.get('wheel_FR', {}).get('at'), [-25, 10, 40]) and
            placed.get('wheel_FR', {}).get('rotate') == [['y', -90.0]] and
            near(placed.get('wheel_FL_rear', {}).get('at'), [25, 10, -40]) and
            near(placed.get('wheel_FR_rear', {}).get('at'), [-25, 10, -40]),
        'every wheel turns a full turn without touching its arch': len(native) == 4 and
            all(item.get('passed') is True and 0.3 < (item.get('margin_mm') or 0) < 0.6 for item in native.values()),
        'get_model_context lists the parts inside a subassembly': sorted(child['name'] for child in
                                                                       sub.get('children') or []) ==
            sorted(f"{names.get('wheel_FL')}/{part}-1" for part in ('tire', 'disc')),
        'the helpers motion and children work and nothing moves': helpers.get('passed') is True and
            len(helpers.get('children') or []) == 2 and helpers.get('still') is True,
        'arches 1 mm smaller: the first contact and the pair': edited.get('success') is True and
            (edited.get('data') or {}).get('checks_passed') is False and
            all(item.get('passed') is False for item in native11.values()) and
            60 < (first.get('position') or 0) < 100 and
            any(pair.get('a') == 'wheel_FL' and pair.get('b') == 'body' for pair in first.get('pairs') or []),
        'draft and native first contact agree within 2 degrees': first_draft.get('position') is not None and
            abs(first_draft['position'] - (first.get('position') or 1e9)) < 2,
        # 6.46.0rc10: a program answers a summary of every motion check, the helper every position.
        'a motion check answers a summary: span, closest position and pair': front.get('positions') ==
            {'count': 24, 'from': 0, 'to': 345, 'step': 15} and front.get('contacts') is None and
            (closest.get('a'), closest.get('b')) == ('wheel_FL', 'body') and
            90 <= (closest.get('position') or 0) <= 270 and abs(closest.get('clearance_mm', 0) - front['margin_mm']) < 1e-9,
        'arches 1 mm smaller: the contact runs and the pair, a short answer':
            (front11.get('contacts') or {}).get('runs') == [[90, 270]] and
            (front11.get('contacts') or {}).get('count') == 13 and
            [(pair.get('a'), pair.get('b')) for pair in (front11.get('contacts') or {}).get('pairs') or []] ==
            [('wheel_FL', 'body')] and len(json.dumps((edited.get('data') or {}).get('checks') or [])) < 4000,
        'the helper motion: every position, no clearance where the bodies overlap': helpers.get('rows') == 12 and
            helpers.get('overlap_clearances') == [] and helpers11.get('rows') == 12 and
            helpers11.get('passed') is False and len(helpers11.get('overlap_clearances') or []) == 7 and
            all(value == 0 for value in helpers11['overlap_clearances']) and
            (helpers11.get('contacts') or {}).get('runs') == [[90, 270]],
    }
    report['checks'] = checks
    report['status'] = 'PASSED' if all(checks.values()) else 'FAILED: ' + ', '.join(
        name for name, passed in checks.items() if not passed)
    save()


if __name__ == '__main__':
    run(main, __doc__)
