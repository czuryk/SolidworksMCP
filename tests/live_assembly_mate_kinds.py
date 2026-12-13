"""Live: width, limit and point mates (6.46.0rc48) on SW2026.

    python tests/live_assembly_mate_kinds.py --output D:/.../mate_kinds_a

Fixture parts built by shape programs in <output>/parts: a slot (walls 12 mm apart: planes wall_l at x -6 and wall_r at
x 6), a tab 6 mm wide (planes side_l, side_r), a block 20 mm high (plane top) and a pin that gets the reference point
tip at (0, 10, 0) from add_point. An assembly program puts the tab 2.5 mm off centre and centres it with a width mate,
lifts the pin 5 mm above the block with a limit distance (min 2, max 10) and puts the pin's point on the block's Front
plane. analyze measures the width from the part programs (the tab moves 2.5 mm) and names the point unknown to the
pin's program; create makes the three mates (the tab at x 0, the pin at y 25 and z 0), mates() reads the width and the
limits back; an edit of the limit to 7 mm lifts the pin to y 27 and makes that mate alone again; the helper refuses a
limit that does not hold the value. The report is <output>/report.json.
"""
import json

from live_common import call, expert, run  # noqa: E402

FIXTURES = {
    'slot': """model.prism('Base', [(-12, -10), (12, -10), (12, 10), (-12, 10)], 4, center=(0, 2, 0), axis='Y')
model.prism('WallL', [(-12, -10), (-6, -10), (-6, 10), (-12, 10)], 10, center=(0, 9, 0), axis='Y')
model.prism('WallR', [(6, -10), (12, -10), (12, 10), (6, 10)], 10, center=(0, 9, 0), axis='Y')
model.combine('Slot', ['Base', 'WallL', 'WallR'], operation='union')
model.plane('wall_l', origin=(-6, 0, 0), normal=(1, 0, 0))
model.plane('wall_r', origin=(6, 0, 0), normal=(-1, 0, 0))
""",
    'tab': """model.prism('Tab', [(-3, -5), (3, -5), (3, 5), (-3, 5)], 8, center=(0, 4, 0), axis='Y')
model.plane('side_l', origin=(-3, 0, 0), normal=(-1, 0, 0))
model.plane('side_r', origin=(3, 0, 0), normal=(1, 0, 0))
""",
    'block': """model.prism('Block', [(-10, -10), (10, -10), (10, 10), (-10, 10)], 20, center=(0, 10, 0), axis='Y')
model.plane('top', origin=(0, 20, 0), normal=(0, 1, 0))
""",
    'pin': """model.prism('Pin', [(-2, -2), (2, -2), (2, 2), (-2, 2)], 10, center=(0, 5, 0), axis='Y')
""",
}
POINT = """import json
print(json.dumps(add_point('tip', at=[0, 10, 0])))
"""
PROGRAM = """asm = assembly('Kinds')
slot = asm.part('slot', 'parts/slot.SLDPRT', fixed=True)
tab = asm.part('tab', 'parts/tab.SLDPRT', at=(2.5, 4, 0))
block = asm.part('block', 'parts/block.SLDPRT', at=(60, 0, 0), fixed=True)
pin = asm.part('pin', 'parts/pin.SLDPRT', at=(63, 30, 2))
asm.mate.width((slot.plane('wall_l'), slot.plane('wall_r')), (tab.plane('side_l'), tab.plane('side_r')),
               name='tab_in_slot')
asm.mate.distance(block.plane('top'), pin.plane('Top'), 5, min=2, max=10, name='pin_lift')
asm.mate.coincident(pin.point('tip'), block.plane('Front'), name='pin_on_front')
"""
READ = """import json
out = {'mates': mates(), 'tab': transform_of(ARGS['tab'])['at'], 'pin': transform_of(ARGS['pin'])['at']}
out['bad_limit'] = mate('distance', (ARGS['block'], 'top'), (ARGS['pin'], 'Top'), 5, min=6, max=10)
print(json.dumps(out, default=str))
"""


def near(a, b, tolerance=1e-3):
    return a is not None and b is not None and len(a) == len(b) and all(abs(x - y) <= tolerance for x, y in zip(a, b))


async def main(output, report, save):
    parts = output / 'parts'
    parts.mkdir()
    for name, code in FIXTURES.items():
        answer, seconds, text = await call('execute_model_code', {'mode': 'create', 'code': code, 'observe': False,
                                                                  'output_path': str(parts / f'{name}.SLDPRT')})
        assert answer.get('success'), text[:2000]
    pointed, _, text = await expert('execute_python', {'code': POINT, 'document_path': str(parts / 'pin.SLDPRT')})
    report['add_point'] = json.loads(((pointed.get('data') or {}).get('stdout') or '{}').strip().splitlines()[-1]) \
        if pointed.get('success') else text[:2000]
    await expert('save_document', {})
    target = str(output / 'kinds.SLDASM')
    analyzed, _, text = await call('execute_model_code', {'mode': 'analyze', 'code': PROGRAM, 'output_path': target})
    report['analyze'] = analyzed.get('data') or text[:2000]
    created, seconds, text = await call('execute_model_code', {'mode': 'create', 'code': PROGRAM, 'output_path': target})
    report['create'] = {'success': created.get('success'), 'seconds': seconds, 'data': created.get('data'),
                        'text': text[:1500]}
    save()
    names = {item['name']: item['component'] for item in (created.get('data') or {}).get('components') or []}
    read, _, text = await expert('execute_python', {'code': READ, 'document_path': target, 'args': names})
    report['read'] = json.loads(((read.get('data') or {}).get('stdout') or '{}').strip().splitlines()[-1]) \
        if read.get('success') else text[:3000]
    await expert('save_document', {})
    context, _, _ = await call('get_model_context', {'document_path': target})
    revision = (context.get('data') or {}).get('revision')
    patch = [{'old': "pin.plane('Top'), 5, min=2", 'new': "pin.plane('Top'), 7, min=2"}]
    edited, edit_sec, text = await call('execute_model_code', {'mode': 'edit', 'document_path': target,
                                                               'expected_revision': revision, 'patch': patch})
    report['edit'] = {'success': edited.get('success'), 'seconds': edit_sec, 'data': edited.get('data'),
                      'text': text[:1500]}
    save()

    analyze = report['analyze'] if isinstance(report['analyze'], dict) else {}
    drafts = {item['name']: item for item in analyze.get('mates') or []}
    warnings = [item.get('code') for item in analyze.get('warnings') or []]
    data = report['create']['data'] or {}
    mates = data.get('mates') or {}
    read = report['read'] if isinstance(report['read'], dict) else {}
    tree = {item['name']: item for item in read.get('mates') or []}
    edit = report['edit']['data'] or {}
    plan = edit.get('plan') or {}
    pin_after = next((item.get('at') for item in edit.get('components') or [] if item['name'] == 'pin'), None)
    point = report['add_point'] if isinstance(report['add_point'], dict) else {}
    checks = {
        'add_point_reads_back': point.get('ok') is True and near(point.get('at_mm'), [0, 10, 0], 1e-6),
        'draft_measures_the_width': (drafts.get('tab_in_slot') or {}).get('satisfied') is False and
        abs(((drafts.get('tab_in_slot') or {}).get('residual') or {}).get('distance_mm', 0) - 2.5) < 1e-6,
        'draft_names_the_point_unknown': 'MATE_ENTITY_UNKNOWN' in warnings and
        (drafts.get('pin_on_front') or {}).get('satisfied') is None,
        'create_makes_three_mates_that_hold': report['create']['success'] is True and mates.get('count') == 3 and
        mates.get('holding') == 3,
        'tab_centred': near(read.get('tab'), [0, 4, 0]),
        'pin_lifted_and_on_front': near(read.get('pin'), [63, 25, 0]),
        'width_and_limits_read_back': (tree.get('tab_in_slot') or {}).get('kind') == 'width' and
        (tree.get('pin_lift') or {}).get('limits_mm') == [2.0, 10.0] and
        (tree.get('pin_lift') or {}).get('value_mm') == 5.0,
        'helper_refuses_a_limit_without_its_value': (read.get('bad_limit') or {}).get('reason') == 'INVALID_MATE',
        'edit_lifts_the_pin_to_7': report['edit']['success'] is True and near(pin_after, [63, 27, 0]) and
        plan.get('mates_remove') == ['pin_lift'] and plan.get('mates_add') == ['pin_lift'],
    }
    report['checks'] = checks
    report['status'] = 'PASSED' if all(checks.values()) else 'FAILED'
    for name, ok in checks.items():
        print(('ok  ' if ok else 'FAIL'), name, flush=True)
    save()


if __name__ == '__main__':
    run(main, __doc__)
