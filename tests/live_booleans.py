"""Live test of Booleans SolidWorks does not make with one Combine (27.12.2026).

Each case is created; the ones that build are measured against the draft and edited, the one that cannot build must
name the two cutters and the place.

    python tests/live_booleans.py --output outputs/<new folder> [--cases label,label]
"""
import sys
from pathlib import Path

from live_common import python, run
from live_tree_edits import BOX, READ, close, shape

# label: (program, number of bodies, their volumes sorted, patch of a later edit or None)
CASES = {
    'intersection_pattern': (BOX + """plate = box('Plate', 60, 10, 20)
post = box('Post', 10, 30, 10, -15)
posts = model.pattern('Posts', [post], count=3, step=(15, 0, 0))
model.combine('Common', [plate, posts], operation='intersection', expected_bodies=2)
""", 3, [1000., 1000., 3000.], ("60, 10, 20", "60, 12, 20")),
    'intersection_leaves_one_out': (BOX + """plate = box('Plate', 30, 10, 20)
post = box('Post', 10, 30, 10, -40)
posts = model.pattern('Posts', [post], count=4, step=(20, 0, 0))
model.combine('Common', [plate, posts], operation='intersection', expected_bodies=1)
""", 2, [1000., 3000.], None),
    'union_apart': (BOX + "model.combine('Pair', [box('A', 10, 10, 10), box('B', 10, 10, 10, 30)], operation='union', "
                    "expected_bodies=2)\n", 2, [1000., 1000.], ("'B', 10, 10, 10, 30", "'B', 10, 14, 10, 30")),
    'union_two_groups': (BOX + "model.combine('Pair', [box('A', 10, 10, 10), box('B', 10, 10, 10, 40), box('C', 10, 10, "
                         "10, 5), box('D', 10, 10, 10, 45)], operation='union', expected_bodies=2)\n", 2,
                         [1500., 1500.], ("'D', 10, 10, 10, 45", "'D', 10, 10, 10, 47")),
    'cut_of_two_targets': (BOX + "model.combine('Halves', [box('L', 20, 10, 10, -15), box('R', 20, 10, 10, 15), "
                           "box('Rod', 60, 4, 4), box('Notch', 4, 20, 4, 20)], operation='difference', targets=2)\n", 2,
                           [1584., 1680.], ("60, 4, 4", "60, 5, 4")),
    'cut_of_a_pattern': (BOX + """p = box('P', 10, 10, 10)
row = model.pattern('Row', [p], count=3, step=(20, 0, 0))
model.combine('Drilled', [row, box('Rod', 100, 4, 4)], operation='difference', expected_bodies=2)
""", 3, [840., 840., 1000.], None),
}
TOUCHING = BOX + """block = box('Block', 40, 40, 10)
model.combine('Body', [block, box('Slot', 10, 10, 6, -5, -5, 5), box('Pocket', 10, 10, 6, 5, 5, 5)], operation='difference')
"""


async def main(output, report, save):
    ok = True
    for label, (code, count, volumes, change) in CASES.items():
        if ONLY and label not in ONLY:
            continue
        case = report[label] = {}
        part = output / f'{label}.SLDPRT'
        made, seconds, text = await shape('create', code=code, output_path=str(part))
        case['create'] = {'success': made.get('success'), 'seconds': seconds}
        if not made.get('success'):
            case['create']['text'] = text[:1800]
            print(label, 'CREATE FAILED', text[:700].replace('\n', ' '), flush=True)
            ok = False
            save()
            continue
        state = await python(READ)
        found = sorted(round(item[0], 2) for item in state['bodies'].values())
        case.update(bodies=state['bodies'], tree=state['tree'], errors=state['errors'],
                    warnings=[w.get('code') for w in made['data']['warnings']])
        good = len(found) == count and all(abs(a - b) < .01 for a, b in zip(found, volumes)) and not state['errors']
        if change:
            old, new = change
            fresh = output / f'{label}_fresh.SLDPRT'
            edited, _, text = await shape('edit', document_path=str(part), patch=[{'old': old, 'new': new}],
                                          expected_revision=made['data']['revision'])
            case['edit'] = edited.get('success') or text[:1500]
            after = await python(READ)
            made, _, text = await shape('create', code=code.replace(old, new), output_path=str(fresh))
            want = await python(READ)
            case['same_after_edit'] = edited.get('success') and close(after['bodies'], want['bodies']) and \
                after['tree'] == want['tree']
            if not case['same_after_edit']:
                case.update(edited_state=after, fresh_state=want)
            good = good and case['same_after_edit']
        case['ok'] = bool(good)
        ok = ok and good
        print(label, 'ok' if good else 'FAILED', found, case['warnings'], str(case.get('edit'))[:900], flush=True)
        save()
    if not ONLY or 'touching' in ONLY:
        failed, seconds, text = await shape('create', code=TOUCHING, output_path=str(output / 'touching.SLDPRT'))
        error = (failed.get('data') or {}).get('error') or {}
        details = error.get('details') or {}
        case = report['touching'] = {'code': error.get('code'), 'seconds': seconds, 'message': failed.get('message'),
                                     'failing_pair': details.get('failing_pair'), 'at_mm': details.get('at_mm'),
                                     'native_error': details.get('native_error'),
                                     'warnings': [w.get('code') for w in details.get('program_warnings') or []]}
        case['ok'] = sorted(case['failing_pair'] or []) == ['Pocket', 'Slot'] and \
            [round(v, 2) for v in (case['at_mm'] or [9, 9])[:2]] == [0, 0]
        ok = ok and case['ok']
        print('touching', 'ok' if case['ok'] else 'FAILED', case, flush=True)
    report['status'] = 'PASSED' if ok else 'FAILED'


ONLY = []
if __name__ == '__main__':
    if '--cases' in sys.argv:
        place = sys.argv.index('--cases')
        ONLY = sys.argv[place + 1].split(',')
        del sys.argv[place:place + 2]
    Path('outputs').mkdir(exist_ok=True)
    run(main, __doc__)
