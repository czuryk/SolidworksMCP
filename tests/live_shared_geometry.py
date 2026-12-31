"""Live test of geometry shared by several parts (28.12.2026).

common: a hull and a cover that run one shared file, and the hatch cut out of the hull (asm.part_from_program from_part=):
the joint has 0.2 mm on every side; a change of the shared file is named by get_model_context, one edit of the assembly
rebuilds all three, and a part alone takes the file with mode='edit', parameters={}.
thread: a screw and a nut with two starts, play and lead-in cones: built natively, with the play between them.

    python tests/live_shared_geometry.py --output outputs/<new folder> [--only common,thread]
"""
import math
import sys
import traceback

from live_common import call, run
from live_positions import checks, make

SKIN = """width = model.parameter('width', 80)
raw = model.prism('Raw', [(0, 0), (width, 0), (width, 40), (0, 40)], 12, center=(0, 0, 6))
way = model.extrude('Way', model.outline('Way_Sketch', 'Front', [
    ('line', (20, 10), (56, 10)), ('arc', (56, 10), (58.8284271, 11.1715729), (60, 14)), ('line', (60, 14), (60, 30)),
    ('line', (60, 30), (20, 30)), ('line', (20, 30), (20, 10))]), depth=20)
def ribs(host, count):
    rows = [model.prism(f'Rib_{k}', [(4 + 6 * k, 2), (6 + 6 * k, 2), (6 + 6 * k, 8), (4 + 6 * k, 8)], 3, center=(0, 0, 13))
            for k in range(count)]
    return model.combine('Ribbed', [host, *rows])
"""
HULL = """skin = model.include('common/skin.py', prefix='S_')
model.combine('Hull', [skin.ribs(skin.raw, 3), skin.way], operation='difference')
"""
COVER = """skin = model.include('common/skin.py', 'C_', only=['Raw'])
model.fillet('Cover', skin.raw, 1.0)
"""
CASE = """asm = assembly('Shared')
hull = asm.part_from_program('hull', 'hull.py', 'SG_Hull.SLDPRT', rotate=('z', 90), fixed=True)
hatch = asm.part_from_program('hatch', from_part=hull, keep='S_Way', clearance=0.2, output_path='SG_Hatch.SLDPRT', fixed=True)
cover = asm.part_from_program('cover', 'cover.py', 'SG_Cover.SLDPRT', at=(0, 0, -20), rotate=('z', 90), fixed=True)
asm.check.clearance(hull, hatch, min=0.199, max=0.201)
asm.check.no_interference()
"""


async def common(output, report, save):
    case = report['common'] = {}
    (output / 'common').mkdir()
    skin = output / 'common' / 'skin.py'
    skin.write_text(SKIN, encoding='utf-8')
    (output / 'hull.py').write_text(HULL, encoding='utf-8')
    (output / 'cover.py').write_text(COVER, encoding='utf-8')
    drafted, built, path = await make(output, 'Shared', CASE)
    case['draft'], case['built'] = checks(drafted), checks(built)
    save()
    hull = output / 'SG_Hull.SLDPRT'

    async def state(part):
        found, _, text = await call('get_model_context', {'document_path': str(part)}, True)
        assert found.get('success'), text[:2000]
        data = found['data']
        return data['revision'], data.get('includes_changed'), [body['bbox'] for body in data['bodies']]
    case['before'] = {part.stem: await state(part) for part in sorted(output.glob('SG_*.SLDPRT'))}
    skin.write_text(SKIN.replace("'width', 80", "'width', 90").replace('(20, 30)', '(24, 30)').replace('(20, 10)', '(24, 10)'),
                    encoding='utf-8')
    case['named'] = (await state(hull))[1]
    save()
    revision = (await call('get_model_context', {'document_path': str(path), 'detail': 'revision'}, True))[0]['data']['revision']
    edit = {'mode': 'edit', 'document_path': str(path), 'expected_revision': revision, 'parameters': {}, 'observe': False}
    edited, seconds, text = await call('execute_model_code', edit, True)
    assert edited.get('success'), text[:4000]
    data = edited['data']
    case['edited'] = {'seconds': seconds, 'parts': data.get('parts'), 'checks': checks(data)}
    save()
    case['after'] = {part.stem: await state(part) for part in sorted(output.glob('SG_*.SLDPRT'))}
    # A part alone: the same program, the file as it is now.
    skin.write_text(skin.read_text(encoding='utf-8').replace("'width', 90", "'width', 100"), encoding='utf-8')
    cover = output / 'SG_Cover.SLDPRT'
    alone, _, text = await call('execute_model_code', {
        'mode': 'edit', 'document_path': str(cover), 'expected_revision': (await state(cover))[0], 'parameters': {},
        'observe': False}, True)
    assert alone.get('success'), text[:4000]
    case['alone'] = await state(cover)
    save()
    size = lambda name, when: round(case[when][name][2][0]['max'][0] - case[when][name][2][0]['min'][0], 3)
    case['sizes'] = {'before': {name: size(name, 'before') for name in case['before']},
                     'after': {name: size(name, 'after') for name in case['after']}}
    gap = lambda items: next(item for item in items if item['kind'] == 'clearance')
    return (abs(gap(case['draft'])['draft_clearance_mm'] - .2) < 1e-3 and
            all(item['passed'] for item in case['built'] + case['edited']['checks']) and
            abs(gap(case['built'])['clearance_mm'] - .2) < 1e-4 and abs(gap(case['edited']['checks'])['clearance_mm'] - .2) < 1e-4 and
            case['named'] and case['named'][0]['change'] == 'changed' and
            [item['action'] for item in case['edited']['parts']] == ['rebuilt'] * 3 and
            not any(entry[1] for entry in case['after'].values()) and not case['alone'][1] and
            case['sizes'] == {'before': {'SG_Hull': 80., 'SG_Hatch': 39.6, 'SG_Cover': 80.},
                              'after': {'SG_Hull': 90., 'SG_Hatch': 35.6, 'SG_Cover': 90.}} and
            round(case['alone'][2][0]['max'][0] - case['alone'][2][0]['min'][0], 3) == 100.)


SCREW = """rod = model.revolve('Rod', [(-6, 3.6), (16, 3.6)])
model.thread('Screw', rod, radius=3.6, pitch=4, length=14, depth=1.2, starts=2, lead_in=(0, 2))
"""
NUT = """block = model.prism('Block', [(-8, -8), (8, -8), (8, 8), (-8, 8)], 8, center=(0, 7, 0), axis='Y')
bore = model.revolve('Bore', [(2, 3.85), (12, 3.85)])
bored = model.combine('Bored', [block, bore], operation='difference')
model.thread('Nut', bored, radius=3.6, pitch=4, length=14, depth=1.2, starts=2, internal=True, play=0.25)
"""
PAIR = """asm = assembly('Pair')
screw = asm.part_from_program('screw', code={screw!r}, output_path='TH_Screw.SLDPRT', fixed=True)
nut = asm.part_from_program('nut', code={nut!r}, output_path='TH_Nut.SLDPRT', fixed=True)
asm.check.clearance(screw, nut, min=0.2, max=0.3)
asm.check.no_interference()
"""


async def thread(output, report, save):
    case = report['thread'] = {}
    drafted, built, path = await make(output, 'Pair', PAIR.format(screw=SCREW, nut=NUT))
    case['draft'], case['built'], case['parts'] = checks(drafted), checks(built), built.get('parts')
    save()
    volumes = {}
    for name in ('TH_Screw', 'TH_Nut'):
        part = output / f'{name}.SLDPRT'
        found, _, text = await call('get_model_context', {'document_path': str(part), 'detail': 'revision'}, True)
        look, _, text = await call('inspect_model', {'document_path': str(part), 'expected_revision': 'current',
                                                     'bodies': [name[3:]], 'precision': 'tessellation'}, True)
        assert look.get('success'), text[:3000]
        case[name] = look['data']
        body = (look['data'].get('bodies') or [{}])[0]
        volumes[name] = body.get('volume')
    from solidworks_mcp.shape_draft import draft_components
    from solidworks_mcp.shape_program import run_program
    case['volumes'] = {name: [volumes[name], draft_components(run_program(code))[name[3:]]['solid'].volume()]
                       for name, code in (('TH_Screw', SCREW), ('TH_Nut', NUT))}
    save()
    return (all(item['passed'] for item in case['built']) and
            abs(case['draft'][0]['draft_clearance_mm'] - case['built'][0]['clearance_mm']) < .01 and
            all(native and math.isclose(native, draft, rel_tol=.01) for native, draft in case['volumes'].values()))


CASES = {'common': common, 'thread': thread}


async def main(output, report, save):
    outcome = {}
    for name in [name for name in CASES if not ONLY or name in ONLY]:
        folder = output / name
        folder.mkdir()
        try:
            outcome[name] = bool(await CASES[name](folder, report, save))
        except Exception as exc:
            outcome[name] = False
            report[f'{name}_error'] = str(exc) if isinstance(exc, AssertionError) else traceback.format_exc()
        print(name, 'PASSED' if outcome[name] else 'FAILED', flush=True)
        save()
    report['outcome'] = outcome
    report['status'] = 'PASSED' if all(outcome.values()) else 'FAILED'


ONLY = []
if __name__ == '__main__':
    if '--only' in sys.argv:
        index = sys.argv.index('--only')
        ONLY = sys.argv[index + 1].split(',')
        del sys.argv[index:index + 2]
    run(main, __doc__)
