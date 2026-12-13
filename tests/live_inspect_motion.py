"""Live: inspect_model(motion=...) of an assembly (6.46.0rc15).

    python tests/live_inspect_motion.py --output D:/.../inspect_motion_a

The tire with a valve and the bodies with wheel arches of tests/live_assembly_motion.py; the tire gets a port 'hub'
(its axle axis). Two assemblies place the tire in the front left arch of the body with arches of 12 mm and of 11 mm.
inspect_model(motion={moving, axis: {component, feature: 'hub'}, angles}) turns the tire a full turn in steps of
15 degrees: in the 12 mm arch it never touches (the valve passes with about 0.48 mm, 12 - sqrt(11.5^2 + 0.75^2)); in
the 11 mm arch the first contact is at about 86 degrees between the tire and the body. travel slides the tire along
its axis toward the end wall of the arch, 2 mm away: the first contact at about -2 mm. verbose=true lists every
position; the tire does not move; a part refuses motion (ASSEMBLY_REQUIRED). The report is <output>/report.json.
"""
import json

from live_common import call, expert, run  # noqa: E402
from live_assembly_motion import TIRE, body  # noqa: E402

TIRE_HUB = TIRE + "model.port('hub', (0, 0, 0), (0, 0, 1))\n"
CAR = """asm = assembly('Car')
asm.part('body', '{body}')
asm.part('wheel', 'tire.SLDPRT', at=(25, 10, 40), rotate=('y', 90))
"""
CLOSE = r"""import json
for title in ARGS['titles']:
    sw.CloseDoc(title)
print(json.dumps(True))
"""
TURN = list(range(0, 360, 15))


def motion(moving, angles=None, travel=None):
    found = {'moving': [moving], 'axis': {'component': moving, 'feature': 'hub'}}
    found.update({'angles': angles} if angles is not None else {'travel': travel})
    return found


async def inspect(target, arguments, verbose=False):
    result, seconds, text = await call('inspect_model', {'document_path': target, 'expected_revision': 'current',
                                                         'motion': arguments, **({'verbose': True} if verbose else {})})
    return result, seconds, text


async def placement(target, name):
    context, _, _ = await call('get_model_context', {'document_path': target, 'components': [name]}, quiet=True)
    records = ((context.get('data') or {}).get('assembly') or {}).get('components') or []
    found = next((item for item in records if item.get('name') == name), {})
    return found.get('at'), found.get('rotate')


async def main(output, report, save):
    for name, code in (('tire', TIRE_HUB), ('body12', body(12)), ('body11', body(11))):
        made, _, text = await call('execute_model_code', {'mode': 'create', 'code': code, 'observe': False,
                                                          'output_path': str(output / f'{name}.SLDPRT')})
        assert made.get('success'), text[:1500]
    await expert('execute_python', {'code': CLOSE, 'args': {'titles': ['tire.SLDPRT', 'body12.SLDPRT',
                                                                      'body11.SLDPRT']}})
    cars = {}
    for arch in (12, 11):
        target = str(output / f'car{arch}.SLDASM')
        made, _, text = await call('execute_model_code', {'mode': 'create', 'output_path': target,
                                                          'code': CAR.format(body=f'body{arch}.SLDPRT')})
        assert made.get('success'), text[:1500]
        cars[arch] = (target, {item['name']: item['component'] for item in (made.get('data') or {}).get('components')
                               or []})
    target12, names12 = cars[12]
    wheel12 = names12['wheel']
    before = await placement(target12, wheel12)
    turned, turn_sec, text = await inspect(target12, motion(wheel12, TURN))
    report['turn12'] = {'success': turned.get('success'), 'seconds': turn_sec,
                        'motion': (turned.get('data') or {}).get('motion'), 'text': text[:600]}
    after = await placement(target12, wheel12)
    full, _, _ = await inspect(target12, motion(wheel12, TURN), verbose=True)
    report['turn12_rows'] = len(((full.get('data') or {}).get('motion') or {}).get('positions') or [])
    target11, names11 = cars[11]
    wheel11 = names11['wheel']
    touched, touch_sec, text = await inspect(target11, motion(wheel11, TURN))
    report['turn11'] = {'success': touched.get('success'), 'seconds': touch_sec,
                        'motion': (touched.get('data') or {}).get('motion'), 'text': text[:600]}
    slid, _, text = await inspect(target12, motion(wheel12, travel=[0, -1, -2, -3]))
    report['slide12'] = {'success': slid.get('success'), 'motion': (slid.get('data') or {}).get('motion'),
                         'text': text[:600]}
    part, _, text = await inspect(str(output / 'tire.SLDPRT'), motion('tire-1', TURN))
    report['part'] = {'success': part.get('success'), 'code': part.get('error_name'), 'text': text[:400]}
    report['placement'] = {'before': before, 'after': after}
    save()
    turn12 = report['turn12']['motion'] or {}
    turn11 = report['turn11']['motion'] or {}
    slide12 = report['slide12']['motion'] or {}
    first11 = turn11.get('first_contact') or {}
    first_slide = slide12.get('first_contact') or {}
    pair = lambda found: [(item.get('a'), item.get('b')) for item in (found or {}).get('pairs') or []]
    checks = {
        'a full turn in the 12 mm arch never touches (about 0.48 mm)': turned.get('success') is True and
            turn12.get('passed') is True and 0.3 < (turn12.get('margin_mm') or 0) < 0.6 and
            turn12.get('positions') == {'count': 24, 'from': 0, 'to': 345, 'step': 15} and
            turn12.get('motion') == 'turn',
        'verbose lists every position': report['turn12_rows'] == 24,
        'the tire does not move while it is measured': before[0] is not None and before == after,
        'in the 11 mm arch the first contact is near 86 degrees, tire and body': turn11.get('passed') is False and
            60 < (first11.get('position') or 0) < 100 and
            (wheel11, names11['body']) in pair(first11),
        'a slide toward the end wall of the arch touches at about -2 mm': slide12.get('motion') == 'slide' and
            slide12.get('passed') is False and -2.1 < (first_slide.get('position') or 0) < -1.8,
        'a part refuses motion': report['part']['success'] is False and report['part']['code'] == 'ASSEMBLY_REQUIRED',
    }
    report['checks'] = checks
    report['status'] = 'PASSED' if all(checks.values()) else 'FAILED: ' + ', '.join(
        name for name, passed in checks.items() if not passed)
    save()


if __name__ == '__main__':
    run(main, __doc__)
