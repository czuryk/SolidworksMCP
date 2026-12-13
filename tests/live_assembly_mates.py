"""Live: ports and mates on SW2026.

    python tests/live_assembly_mates.py --output D:/.../assembly_mates_a

Fixture parts built by shape programs in <output>/parts: a block with a named plane 'top' on its upper face, a lid,
an axle with a collar and the port 'shaft' on the collar face (Z along the shaft), a wheel with the port 'bore'. An
assembly program places the lid away from the block, shifted and turned, and mates it back by three plane mates
(its bottom on 'top', its Front and Right planes on the block's), and puts the wheel, shifted and tilted, on the
axle by a concentric and a distance mate of their ports. The draft measures every mate on the placements; create
makes the mates under their program names and checks them; the lid ends on the block exactly; the wheel keeps one
freedom (a turn about the shaft: free_motion, and a 90 degree turn through Transform2 holds while a shift along the
shaft is put back by the solver); an edit changes the gap; a program with a contradicting mate answers MATE_FAILED
with the error SolidWorks gave and leaves no file, and the same mate through the script helper is deleted again;
add_port makes a checked port in a part (the lid: its shape program draws the PART_HAS_PROGRAM warning) and refuses
a taken name and a zero axis. The report is <output>/report.json.
"""
import json
from pathlib import Path

from live_common import call, expert, run  # noqa: E402

FIXTURES = {
    'block': """model.prism('Block', [(-20, -20), (20, -20), (20, 20), (-20, 20)], 20, center=(0, 10, 0), axis='Y')
model.revolve('Bore', [(-1, 3), (21, 3)])
model.combine('Housing', ['Block', 'Bore'], operation='difference')
model.plane('top', origin=(0, 20, 0), normal=(0, 1, 0))
""",
    'lid': """model.prism('Lid', [(-20, -20), (20, -20), (20, 20), (-20, 20)], 5, center=(0, 2.5, 0), axis='Y')
""",
    'axle': """model.revolve('Axle', [(0, 5), (5, 5), (5, 2), (30, 2)], axis='Z', origin=(0, 0, 0))
model.port('shaft', (0, 0, 5), (0, 0, 1))
""",
    'wheel': """model.revolve('Wheel', [(0, 2.2), (0, 10), (6, 10), (6, 2.2)], axis='Z', origin=(0, 0, 0), closed=True)
model.port('bore', (0, 0, 0), (0, 0, 1))
""",
}

PROGRAM = """asm = assembly('Mates')
block = asm.part('block', 'parts/block.SLDPRT')
lid = asm.part('lid', 'parts/lid.SLDPRT', at=(7, 30, -5), rotate=[('y', 20), ('x', 10)])
axle = asm.part('axle', 'parts/axle.SLDPRT', at=(80, 10, 0))
wheel = asm.part('wheel', 'parts/wheel.SLDPRT', at=(83, 14, 20), rotate=('x', 25))
asm.mate.coincident(lid.plane('Top'), block.plane('top'), align='aligned', name='lid_on_block')
asm.mate.coincident(lid.plane('Front'), block.plane('Front'), align='aligned', name='lid_front')
asm.mate.coincident(lid.plane('Right'), block.plane('Right'), align='aligned', name='lid_side')
asm.mate.concentric(wheel.port('bore'), axle.port('shaft'), align='aligned', name='wheel_on_axle')
asm.mate.distance(axle.port('shaft'), wheel.port('bore'), 0.3, name='wheel_gap')
asm.check.no_interference()
"""

CONFLICT = PROGRAM.replace("asm.check.no_interference()",
                           "asm.mate.distance(block.plane('top'), lid.plane('Top'), 2, name='lid_lifted')\n"
                           "asm.check.no_interference()")

MOTION = r"""import json
wheel = ARGS['wheel']
before = transform_of(wheel)
free = free_motion(wheel)
turned = set_transform(wheel, rotate={'axes': [[0, 1, 0], [-1, 0, 0], [0, 0, 1]]})
after_turn = transform_of(wheel)
shifted = set_transform(wheel, at=[after_turn['at'][0], after_turn['at'][1], after_turn['at'][2] + 2])
after_shift = transform_of(wheel)
conflict = mate('distance', (ARGS['block'], 'top'), (ARGS['lid'], 'Top'), 2, name='lid_lifted_raw')
print(json.dumps({'before': before, 'free': free, 'turned': turned, 'after_turn': after_turn,
                  'shifted': shifted, 'after_shift': after_shift, 'conflict': conflict,
                  'mates': mates(), 'wheel_mates': mates(wheel)}, default=str))
"""

PORT = r"""import json
made = add_port('mount', [0, 5, 0], [0, 1, 0], x_axis=[1, 0, 1])
again = add_port('mount', [0, 5, 0], [0, 1, 0])
bad = add_port('other', [0, 0, 0], [0, 0, 0])
print(json.dumps({'made': made, 'again': again, 'bad': bad}, default=str))
"""


def near(a, b, tolerance=1e-4):
    return a is not None and b is not None and len(a) == len(b) and all(abs(x - y) <= tolerance for x, y in zip(a, b))


async def main(output, report, save):
    parts = output / 'parts'
    parts.mkdir()
    built = {}
    for name, code in FIXTURES.items():
        answer, seconds, text = await call('execute_model_code', {'mode': 'create', 'code': code, 'observe': False,
                                                                  'output_path': str(parts / f'{name}.SLDPRT')})
        assert answer.get('success'), text[:2000]
        built[name] = {'seconds': seconds}
    axle, _, _ = await call('get_model_context', {'document_path': str(parts / 'axle.SLDPRT'), 'detail': 'full'})
    shaft = ((axle.get('data') or {}).get('components') or {}).get('shaft') or {}
    built['axle']['shaft'] = {key: shaft.get(key) for key in ('output', 'frame', 'port_features', 'deviation_mm')}
    report['fixtures'] = built
    save()
    target = str(output / 'mates.SLDASM')
    analyzed, _, text = await call('execute_model_code', {'mode': 'analyze', 'code': PROGRAM, 'output_path': target})
    report['analyze'] = analyzed.get('data') or text[:2000]
    created, create_sec, text = await call('execute_model_code', {'mode': 'create', 'code': PROGRAM,
                                                                  'output_path': target})
    report['create'] = {'data': created.get('data'), 'seconds': create_sec, 'text': text[:800]}
    save()
    names = {item['name']: item['component'] for item in (created.get('data') or {}).get('components') or []}
    context, _, _ = await call('get_model_context', {'document_path': target, 'detail': 'full'})
    assembly = (context.get('data') or {}).get('assembly') or {}
    report['context'] = {'mates': assembly.get('mates'), 'free_components': assembly.get('free_components'),
                         'components': assembly.get('components')}
    placed = {item['name']: item for item in assembly.get('components') or []}
    motion, _, text = await expert('execute_python', {'code': MOTION, 'document_path': target,
                                                      'args': {'wheel': names.get('wheel'), 'lid': names.get('lid'),
                                                               'block': names.get('block')}})
    report['motion'] = json.loads(((motion.get('data') or {}).get('stdout') or '{}').strip().splitlines()[-1]) \
        if motion.get('success') else text[:3000]
    save()
    saved, _, _ = await expert('save_document', {})
    report['saved'] = saved.get('success')
    context, _, _ = await call('get_model_context', {'document_path': target})
    revision = (context.get('data') or {}).get('revision')
    patch = [{'old': "wheel.port('bore'), 0.3,", 'new': "wheel.port('bore'), 0.5,"}]
    edited, edit_sec, text = await call('execute_model_code', {'mode': 'edit', 'document_path': target,
                                                               'expected_revision': revision, 'patch': patch})
    report['edit'] = {'data': edited.get('data'), 'seconds': edit_sec, 'text': text[:800]}
    save()
    conflict_target = str(output / 'conflict.SLDASM')
    failed, _, text = await call('execute_model_code', {'mode': 'create', 'code': CONFLICT,
                                                        'output_path': conflict_target})
    report['conflict'] = {'success': failed.get('success'), 'error': failed.get('error_name'),
                          'details': failed.get('details') or (failed.get('data') or {}), 'text': text[:1500],
                          'file_left': Path(conflict_target).exists()}
    save()
    plate = parts / 'lid.SLDPRT'
    ported, _, text = await expert('execute_python', {'code': PORT, 'document_path': str(plate)})
    report['add_port'] = json.loads(((ported.get('data') or {}).get('stdout') or '{}').strip().splitlines()[-1]) \
        if ported.get('success') else text[:3000]
    save()

    data = created.get('data') or {}
    mates = data.get('mates') or {}
    lid = placed.get(names.get('lid')) or {}
    wheel = placed.get(names.get('wheel')) or {}
    draft_mates = {item['name']: item for item in (report['analyze'] or {}).get('mates') or []} \
        if isinstance(report['analyze'], dict) else {}
    warnings = [item.get('code') for item in (report['analyze'] or {}).get('warnings') or []] \
        if isinstance(report['analyze'], dict) else []
    motion_data = report['motion'] if isinstance(report['motion'], dict) else {}
    after_turn = motion_data.get('after_turn') or {}
    after_shift = motion_data.get('after_shift') or {}
    conflict_raw = motion_data.get('conflict') or {}
    edit_items = {item['name']: item for item in ((edited.get('data') or {}).get('mates') or {}).get('items') or []}
    conflict = report['conflict']
    detail = ((conflict.get('details') or {}).get('error') or {}).get('details') or {}
    answer = detail.get('answer') or {}
    edited_wheel = next((item for item in (edited.get('data') or {}).get('components') or []
                         if item['name'] == 'wheel'), {})
    port = report['add_port'] if isinstance(report['add_port'], dict) else {}
    tree = {item['name'] for item in report['context']['mates'] or []}
    checks = {
        'fixtures with ports build': built['axle']['shaft'].get('output') == 'port' and
            near(built['axle']['shaft'].get('frame', {}).get('origin'), [0, 0, 5]) and
            near(built['axle']['shaft'].get('frame', {}).get('z_axis'), [0, 0, 1]),
        'analyze measures every mate and names the moves': len(draft_mates) == 5 and
            draft_mates['lid_on_block'].get('satisfied') is False and
            draft_mates['lid_on_block'].get('free') == ['lid'] and 'MATE_DISAGREES_WITH_PLACEMENT' in warnings and
            'MATE_ENTITY_UNKNOWN' not in warnings,
        'create makes every mate and they hold': created.get('success') and mates.get('count') == 5 and
            mates.get('holding') == 5,
        'the mates carry the program names': {'lid_on_block', 'lid_front', 'lid_side', 'wheel_on_axle',
                                              'wheel_gap'} <= tree,
        'the lid ends on the block from its shifted start': near(lid.get('at'), [0, 20, 0]) and
            not lid.get('rotate'),
        'the wheel sits 0.3 mm off the collar on the shaft': near(wheel.get('at'), [80, 10, 5.3]),
        'the wheel keeps one freedom: a turn about the shaft': (motion_data.get('free') or {}).get('free') ==
            ['turn_z'] and (motion_data.get('free') or {}).get('restored') is True,
        'a 90 degree turn holds, a shift is put back': (motion_data.get('turned') or {}).get('ok') is True and
            (motion_data.get('shifted') or {}).get('ok') is False and
            near(after_shift.get('at'), after_turn.get('at')),
        'free components name the wheel': report['context']['free_components'] == [names.get('wheel')],
        'an edit changes the gap only': edited.get('success') and (edited.get('data') or {}).get('plan', {}).get(
            'mates_remove') == ['wheel_gap'] and edit_items.get('wheel_gap', {}).get('holds') is True and
            near(edited_wheel.get('at'), [80, 10, 5.5]),
        'a contradicting mate answers MATE_FAILED and leaves no file': conflict['success'] is False and
            conflict['error'] == 'MATE_FAILED' and answer.get('error_code') == 47 and answer.get('removed') is True
            and detail.get('discarded') == conflict_target and not conflict['file_left'],
        'the helper deletes a contradicting mate again': conflict_raw.get('ok') is False and
            conflict_raw.get('removed') is True and 'lid_lifted_raw' not in {
                item['name'] for item in motion_data.get('mates') or []},
        'add_port makes a checked port, refuses a taken name and a zero axis': port.get('made', {}).get('ok') is True
            and (port.get('again') or {}).get('reason') == 'NAME_TAKEN' and
            (port.get('bad') or {}).get('reason') == 'INVALID_PORT' and
            ((port.get('made') or {}).get('warning') or {}).get('code') == 'PART_HAS_PROGRAM',
    }
    report['checks'] = checks
    report['status'] = 'PASSED' if all(checks.values()) else 'FAILED: ' + ', '.join(
        name for name, passed in checks.items() if not passed)
    save()


if __name__ == '__main__':
    run(main, __doc__)
