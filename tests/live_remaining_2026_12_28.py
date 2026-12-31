"""Live test of what no other live test of 6.46.0rc68 builds (28.12.2026).

motion_edit: an edit that moves a component and rebuilds a part of an assembly whose program checks a motion.
cutters: plane_cut and half_space without a size on bodies of thicken and knit and inside a joined cutter: the volume
and the extents are those of the draft.
parameter: a parameter the edited program no longer declares is gone from the equations of the part, one an equation made
by hand still names is refused.
holes: holes square to a cylinder and to a dome, native volume against the draft.
nested: a subassembly whose program is gone has no draft before the first create and is measured by the second analyze.
mates: nine mates of three pins, made together and one by one, end in the same places; a mate that contradicts is still
named.

    python tests/live_remaining_2026_12_28.py --output outputs/<new folder> [--only motion_edit,cutters,...]
"""
import math
import sys
import traceback

from live_common import CLOSE, call, python, run
from live_document_state import script
from live_positions import block, checks, make, part


async def revision_of(path):
    found, _, text = await call('get_model_context', {'document_path': str(path), 'detail': 'revision'}, True)
    assert found.get('success'), text[:2000]
    return found['data']['revision']


async def edit(path, **arguments):
    return await call('execute_model_code', {'mode': 'edit', 'document_path': str(path), 'observe': False,
                                             'expected_revision': await revision_of(path), **arguments}, True)


FLIP = """asm = assembly('Flip')
lift = asm.parameter('lift', 10)
""" + part('base', block(-20, -20, -4, 20, 20, 0, name='Base'), 'RM_Base.SLDPRT', fixed=True) + """
lid = asm.part_from_program('lid', code=LID, output_path='RM_Lid.SLDPRT', parameters={'long': 30 + lift},
                            at=(0, 0, lift))
turn = asm.joint('flip', lid, axis=((-20, 0, 2), (0, 1, 0)))
asm.check.motion(turn, angles=[0, -30, -60, -90])
""".replace('LID', repr("""long = model.parameter('long', 40)
model.prism('Lid', [(-20, -15), (-20 + long, -15), (-20 + long, 15), (-20, 15)], 3, center=(0, 0, 1.5))
"""))


async def motion_edit(output, report, save):
    case = report['motion_edit'] = {}
    drafted, built, path = await make(output, 'Flip', FLIP)
    case['before'] = {'draft': checks(drafted), 'built': checks(built)}
    planned, _, text = await call('execute_model_code', {
        'mode': 'analyze', 'document_path': str(path), 'parameters': {'lift': 12}}, True)
    case['plan'] = checks(planned.get('data') or {}) or text[:3000]
    save()
    edited, case['edit_sec'], text = await edit(path, parameters={'lift': 12})
    case['edited'] = checks(edited.get('data') or {}) or text[:3000]
    case['parts'] = (edited.get('data') or {}).get('parts')
    save()
    if not edited.get('success') or not planned.get('success'):
        return False
    # Every margin measured on the bodies is the one the draft foretold, before and after the lid moves.
    pairs = [(case['before']['draft'][0], case['before']['built'][0]), (case['plan'][0], case['edited'][0])]
    return (all(built['passed'] and abs(built['margin_mm'] - guess['margin_mm']) < .01 for guess, built in pairs) and
            abs(pairs[0][1]['margin_mm'] - pairs[1][1]['margin_mm']) > .1 and
            [item['action'] for item in case['parts'] if 'lid' in str(item).lower()] == ['rebuilt'])


SHELL = """a = model.curve('A', [(0, 0, 0), (40, 14, 0), (80, 0, 0)])
b = model.curve('B', [(0, 0, 60), (40, 14, 60), (80, 0, 60)])
skin = model.boundary_surface('Skin', [a, b])
"""
CUTTERS = {
    'rounded': ("body = model.rounded_prism('Body', 200, 100, 300, 12)\n"
                "model.plane_cut('Cut', body, (0, 40, 0), (0, 1, 0))\n", 'Cut'),
    'thicken': (SHELL + "shell = model.thicken('Shell', skin, 3, toward=(40, -50, 30))\n"
                "cutter = model.half_space('Above', (0, 6, 0), (0, 1, 0))\n"
                "model.combine('Cut', [shell, cutter], operation='difference', expected_bodies=2)\n", 'Cut'),
    'knit': ("""front = model.curve('A', [(20, 0, 0), (0, 14, 0), (-20, 0, 0), (0, -14, 0)], closed=True)
middle = model.curve('B', [(26, 0, 150), (0, 18, 150), (-26, 0, 150), (0, -18, 150)], closed=True)
back = model.curve('C', [(20, 0, 300), (0, 14, 300), (-20, 0, 300), (0, -14, 300)], closed=True)
skin = model.boundary_surface('Skin', [front, middle, back])
caps = [model.planar_surface(f'Cap{k}', skin, at=(0, 0, 300 * k)) for k in (0, 1)]
pod = model.knit('Pod', [skin, *caps])
model.plane_cut('Cut', pod, (0, 8, 0), (0, 1, 0))
""", 'Cut'),
    'joined': ("""body = model.rounded_prism('Body', 200, 100, 300, 0)
half = model.half_space('Half', (0, 40, 0), (0, 1, 0))
notch = model.rounded_prism('Notch', 10, 10, 10, 0, center=(0, 38, 0))
tool = model.combine('Tool', [half, notch], operation='union')
model.combine('Cut', [body, tool], operation='difference')
""", 'Cut'),
}


def drafted_body(code, name):
    from solidworks_mcp.shape_draft import draft_components, item_bounds
    from solidworks_mcp.shape_program import run_program
    item = draft_components(run_program(code))[name]
    low, high = item_bounds(item)
    return item['solid'].volume(), [[round(float(v), 3) for v in low], [round(float(v), 3) for v in high]]


async def compared(output, label, code, name, rel=.004, gap=.06):
    """A part built from code against its draft: (entry, within the tolerances)."""
    path = output / f'{label}.SLDPRT'
    volume, bounds = drafted_body(code, name)
    entry = {'draft_mm3': round(volume, 2), 'draft_box': bounds}
    built, entry['create_sec'], text = await call('execute_model_code', {
        'mode': 'create', 'code': code, 'output_path': str(path), 'observe': False}, True)
    if not built.get('success'):
        entry['error'] = text[:2500]
        return entry, False
    look, _, text = await call('inspect_model', {'document_path': str(path), 'expected_revision': 'current',
                                                 'precision': 'tessellation', 'verbose': True}, True)
    assert look.get('success'), text[:3000]
    # A cut may leave several bodies (Cut-1, Cut-2): the part holds nothing else.
    bodies, box = look['data']['bodies'], look['data']['bbox']
    entry.update(native_bodies=[body['name'] for body in bodies], native_mm3=sum(body['volume'] for body in bodies),
                 native_box=[box['min'], box['max']])
    off = max(abs(a - b) for side, drawn in zip(entry['native_box'], bounds) for a, b in zip(side, drawn))
    entry['box_off_mm'] = round(off, 4)
    return entry, math.isclose(entry['native_mm3'], volume, rel_tol=rel) and off < gap


async def cutters(output, report, save):
    case, good = report.setdefault('cutters', {}), []
    for label, (code, name) in CUTTERS.items():
        # The draft of a thickened sheet is an estimate; what counts there is that nothing is left above the plane.
        loose = {'rel': .03, 'gap': .3} if label == 'thicken' else {}
        case[label], fine = await compared(output, label, code, name, **loose)
        good.append(fine)
        save()
    # 200 x 90 x 300 less the 700 mm3 the notch takes below the plane.
    return (all(good) and abs(case['joined']['native_mm3'] - 5399300.) < 1. and
            abs(case['thicken']['native_box'][1][1] - 6.) < .001)


TWO = """width = model.parameter('width', 30)
gone = model.parameter('gone', 5)
model.prism('Block', [(0, 0), (width, 0), (width, 20), (0, 20)], 10 + gone)
"""
ONE = TWO.replace("gone = model.parameter('gone', 5)\n", '').replace(' + gone', ' + 5')
EQUATIONS = """import json
from solidworks_mcp.automation.com_utils import com_get, typed
manager = typed(typed(doc, 'IModelDoc2').GetEquationMgr(), 'IEquationMgr')
if ARGS.get('add'):
    manager.Add2(-1, ARGS['add'], True)
    typed(doc, 'IModelDoc2').Save3(1, 0, 0)
print(json.dumps([str(manager.Equation(index)) for index in range(int(com_get(manager, 'GetCount')))]))
"""


async def parameter(output, report, save):
    case = report['parameter'] = {}
    answers = []
    for label, more in (('free', None), ('named', '"mine" = "gone" * 2')):
        path = output / f'{label}.SLDPRT'
        built, _, text = await call('execute_model_code', {'mode': 'create', 'code': TWO, 'output_path': str(path),
                                                           'observe': False}, True)
        assert built.get('success'), text[:2500]
        before = await script(EQUATIONS, path, add=more)
        edited, _, text = await edit(path, code=ONE)
        after = await script(EQUATIONS, path)
        case[label] = {'before': before, 'after': after, 'success': bool(edited.get('success')),
                       'removed': (edited.get('data') or {}).get('removed_parameters'), 'text': text[:600]}
        answers.append(edited)
        save()
    names = lambda label, when: any('"gone"' in line for line in case[label][when])
    return (case['free']['success'] and not names('free', 'after') and names('free', 'before') and
            not case['named']['success'] and 'PARAMETER_IN_USE' in case['named']['text'] and names('named', 'after'))


HOLES = {
    'drum': ("drum = model.tube('Drum', [(0, 0, 0), (0, 60, 0)], 30)\n"
             "model.surface_holes('Drilled', drum, [(30, 15, 0), (21, 30, 21), (0, 45, 30)], 4, 6)\n", 'Drilled'),
    'dome': ("cap = model.dome('Cap', 30, 18)\n"
             "model.surface_holes('Drilled', cap, [(0, 18, 0), (12, 14, 0)], 4, 5)\n", 'Drilled'),
}


async def holes(output, report, save):
    case, good = report['holes'] = {}, []
    for label, (code, name) in HOLES.items():
        case[label], fine = await compared(output, label, code, name)
        good.append(fine)
        save()
    return all(good)


SUB = ("asm = assembly('Sub')\n" + part('foot', block(-6, -6, 0, 6, 6, 5, name='Foot'), 'RM_Foot.SLDPRT', fixed=True) +
       part('mast', block(-2, -2, 0, 2, 2, 20, name='Mast'), 'RM_Mast.SLDPRT', at=(0, 0, 5), fixed=True))
FLOOR = block(-30, -30, -5, 30, 30, 0, name='Floor')
WHOLE = ("asm = assembly('Whole')\n" + part('floor', FLOOR, 'RM_Floor.SLDPRT', fixed=True) +
         "tower = asm.part('tower', 'RM_Sub.SLDASM', at=(0, 0, 0.7), fixed=True)\n"
         "asm.check.clearance(floor, tower, min=0.5, max=0.9)\n")


async def nested(output, report, save):
    case = report['nested'] = {}
    built, _, text = await call('execute_model_code', {'mode': 'create', 'code': SUB, 'observe': False,
                                                       'output_path': str(output / 'RM_Sub.SLDASM')}, True)
    assert built.get('success'), text[:3000]
    # Its program is gone, as in an assembly made by hand or imported from a STEP file.
    record = output / 'RM_Sub.shape.json'
    record.rename(output / 'RM_Sub.shape.json.away')
    drafted, built, path = await make(output, 'Whole', WHOLE)
    case['first'], case['built'] = checks(drafted), checks(built)
    save()
    again, case['again_sec'], text = await call('execute_model_code', {
        'mode': 'analyze', 'document_path': str(path), 'patch': [{'old': '0.7', 'new': '0.8'}]}, True)
    case['second'] = checks(again.get('data') or {}) or text[:2500]
    save()
    return (case['built'][0]['passed'] and abs(case['built'][0]['clearance_mm'] - .7) < 1e-3 and
            case['first'][0].get('draft_clearance_mm') is None and
            abs(case['second'][0]['draft_clearance_mm'] - .8) < .01)


PIN = """model.tube('Pin', [(0, 0, 0), (0, 0, 20)], 3)
model.port('foot', (0, 0, 0), (0, 0, 1), (1, 0, 0))
"""
PLATE = """model.prism('Plate', [(-40, -10), (40, -10), (40, 10), (-40, 10)], 6, center=(0, 0, -3))
for k in range(3):
    model.port(f'seat_{k}', (-25 + 25 * k, 0, 0), (0, 0, 1), (1, 0, 0))
"""
BOARD = ("asm = assembly('Board')\n" + part('plate', PLATE, 'RM_Plate.SLDPRT', fixed=True) +
         f"pins = [asm.part_from_program(f'pin_{{k}}', code={PIN!r}, output_path=f'RM_Pin_{{k}}.SLDPRT', "
         "at=(-24 + 25 * k, 1, 0.4)) for k in range(3)]\n"
         "for k, item in enumerate(pins):\n"
         "    asm.mate.concentric(item.port('foot'), plate.port(f'seat_{k}'), name=f'axis_{k}')\n"
         "    asm.mate.coincident(item.plane('Front'), plate.plane('Front'), name=f'floor_{k}')\n"
         "    asm.mate.parallel(item.plane('Right'), plate.plane('Right'), name=f'turn_{k}')\n")


async def mates(output, report, save):
    from solidworks_mcp.automation import mates_together
    case = report['mates'] = {}
    together, placed = mates_together.create_mates, {}
    try:
        for label in ('together', 'one_by_one'):
            mates_together.create_mates = together if label == 'together' else (lambda *a, **k: None)
            folder = output / label
            folder.mkdir()
            _, built, path = await make(folder, 'Board', BOARD)
            context, _, text = await call('get_model_context', {'document_path': str(path)}, True)
            assert context.get('success'), text[:2000]
            placed[label] = {item['name']: item['at'] for item in context['data']['assembly']['components']}
            case[label] = {'mates_ms': (built.get('timing_ms') or {}).get('mates'), 'at': placed[label],
                           'holds': [item.get('holds') for item in (built.get('mates') or {}).get('items') or []]}
            save()
            # The next assembly has parts of the same names in a folder of its own.
            await python(CLOSE % str(folder).lower())
    finally:
        mates_together.create_mates = together
    # A tenth mate that contradicts: the ten do not hold together, one by one names it.
    folder = output / 'against'
    folder.mkdir()
    code = BOARD + "asm.mate.distance(plate.plane('Front'), pins[1].plane('Front'), 4, name='against')\n"
    refused, _, text = await call('execute_model_code', {'mode': 'create', 'code': code, 'observe': False,
                                                         'output_path': str(folder / 'Board.SLDASM')}, True)
    case['against'] = {'success': refused.get('success'), 'text': text[:900]}
    save()
    near = all(math.dist(placed['together'][name], placed['one_by_one'][name]) < 1e-3 for name in placed['together'])
    return (near and case['together']['holds'] == [True] * 9 and case['one_by_one']['holds'] == [True] * 9 and
            not refused.get('success') and 'against' in text)


CASES = {'motion_edit': motion_edit, 'cutters': cutters, 'parameter': parameter, 'holes': holes, 'nested': nested,
         'mates': mates}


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
