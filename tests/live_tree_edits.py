"""Live test of edits that rebuild the first body of a part and of tree folders after a reopen (27.12.2026).

First body: every constructor below is the first solid of a part with another body after it; the edit changes its
outline, and the tree, the bodies and their volumes must be those of a fresh create of the edited program.
Folders: a folder made in an edit after the part was closed and opened (its end tag is Folder1___EndTag___0) takes the
next component, a folder is deleted by delete_features, a folder the program drops goes.
free_motion: a hub locked to an arm is back where it was.

    python tests/live_tree_edits.py --output outputs/<new folder> [--only first_body,folders,free_motion]
"""
import json
import sys
from pathlib import Path

from live_common import call, expert, python, run

READ = """import json
from solidworks_mcp import server
from solidworks_mcp.automation.com_utils import com_get, typed
from solidworks_mcp.automation.feature_index import tree_entries
automation, doc = server.sw_automation, sw.ActiveDoc
entries = tree_entries(automation, doc, include_sub=True, errors=True)
absorbed = {e.name for e in entries if e.parent is not None}
bodies = {}
for body in automation._get_solid_bodies(doc):
    mass = list(typed(body, 'IBody2').GetMassProperties(1.0))
    bodies[str(com_get(body, 'Name'))] = [round(mass[3] * 1e9, 3)] + [round(v * 1000, 4) for v in mass[:3]]
print(json.dumps({'tree': [[e.name, e.type] for e in entries if e.parent is None and e.name not in absorbed],
                  'errors': {e.name: e.error[0] for e in entries if e.error and e.error[0]},
                  'bodies': bodies}))
"""
SQUARE = "[(-5, -5), (5, -5), (5, 5), (-5, 5)]"
AFTER = f"model.prism('Other', {SQUARE}, 10, center=(40, 5, 60), axis='Z')\n"
POLY = "def poly(pts):\n    return [('line', pts[i], pts[(i + 1) % len(pts)]) for i in range(len(pts))]\n"
ARM = (POLY + "pl = model.plane('Side_Plane', origin=(0, 0, 0), normal=(1, 0, 0), x_dir=(0, 0, 1))\n"
       "o = model.outline('Arm_Outline', pl, poly([(0, 0), (40, 0), (40, 10), (0, 10)]))\n"
       "a = model.extrude('Arm_Side', o, depth=8{until})\n"
       "c = model.prism('Arm_Hole', [(-2, -2), (2, -2), (2, 2), (-2, 2)], 20, center=(0, -5, 20), axis='X')\n"
       "model.combine('Arm', [a, c], operation='difference')\n" + AFTER)
FIVE = ("(40, 0), (40, 10), (0, 10)", "(40, 0), (44, 6), (40, 10), (0, 10)")
PLATE = """pl = model.plane('Face', origin=(0, 0, 0), normal=(-1, 0, 0))
pts = [(0, 0), (40, 0), (40, 20), (0, 25)]
segs = [('line', (0, pts[i][1], pts[i][0]), (0, pts[(i + 1) % 4][1], pts[(i + 1) % 4][0])) for i in range(4)]
plate = model.extrude('Plate', model.outline('Outline', pl, segs, coords='model'), direction=(-1, 0, 0), depth=8.0)
ball = model.ellipsoid('Ball', (6, 6, 6), center=(30, 0, 0))
"""
SKIN = ("c1 = model.curve('C1', [(0, 6, 0), (0, 0, 4), (0, -6, 0), (0, 0, -4)], closed=True)\n"
        "c2 = model.curve('C2', [(15, 8, 0), (15, 0, 5), (15, -8, 0), (15, 0, -5)], closed=True)\n"
        "skin = model.boundary_surface('Skin', [c1, c2])\n"
        "cap_a = model.planar_surface('CapA', skin, at=(0, 0, 0))\n"
        "cap_b = model.planar_surface('CapB', skin, at=(15, 0, 0))\n"
        "model.knit('First', [skin, cap_a, cap_b])\n" + AFTER)
SHEET = (POLY + "face = model.plane('Face', origin=(0, 0, 0), normal=(0, 0, 1))\n"
         "sheet = model.planar_surface('Sheet', model.outline('Outline', face, "
         "poly([(0, 0), (40, 0), (40, 10), (0, 10)])))\nmodel.thicken('First', sheet, 3, toward=(20, 5, 5))\n" + AFTER)
# label: (program, old text, new text)
FIRST_BODY = {
    'extrude_mid_plane': (ARM.replace('{until}', ", until='mid_plane'"), *FIVE),
    'extrude_blind': (ARM.replace('{until}', ''), *FIVE),
    'extrude_model_coords': (PLATE, '(40, 20), (0, 25)', '(40, 22), (0, 25)'),
    'extrude_in_folder': ("model.folder('Arm parts')\n" + ARM.replace('{until}', '').replace(
        "model.prism('Other'", "model.folder('Rest')\nmodel.prism('Other'"), *FIVE),
    'prism': ("model.prism('First', [(0, 0), (40, 0), (40, 20), (0, 25)], 8, center=(0, 0, 0), axis='Y')\n" + AFTER,
              '(40, 20), (0, 25)', '(40, 20), (20, 30), (0, 25)'),
    'rounded_prism': ("model.rounded_prism('First', 30, 20, 8, 2, center=(0, 0, 0), axis='Y')\n" + AFTER,
                      "8, 2, center", "8, 0, center"),
    # Recipes that end in a native extrude, and the other ways to a first solid (31.12.2026).
    'slot': ("model.rounded_prism('First', 28, 12, 10, 2, center=(0, 0, 5))\n" + AFTER, '12, 10, 2', '12, 10, 6'),
    'round_pad': ("model.rounded_prism('First', 28, 12, 10, 6, center=(0, 0, 5))\n" + AFTER,
                  '28, 12, 10', '12, 12, 10'),
    'dome': ("model.dome('First', 10, 6, center=(0, 0, 0), axis='Y')\n" + AFTER, "axis='Y'", "axis='X'"),
    'ellipsoid': ("model.ellipsoid('First', (10, 8, 6), approximate=True)\n" + AFTER, ', approximate=True', ''),
    'guided_ellipsoid': ("model.ellipsoid('First', (10, 8, 6), approximate=False)\n" + AFTER, 'False', 'True'),
    'helix': ("model.tube('First', [(10, 0, 0), (10, 12, 0)], 1)\n" + AFTER,
              "tube('First', [(10, 0, 0), (10, 12, 0)], 1)", "helix('First', 10, 5, 3, 1)"),
    'thicken': (SHEET, *FIVE),
    'knit': (SKIN, '(15, 8, 0), (15, 0, 5), (15, -8, 0)', '(15, 8, 0), (15, 4, 4), (15, 0, 5), (15, -8, 0)'),
    'tube_straight': ("model.tube('First', [(0, 0, 0), (0, 0, 30)], 4)\n" + AFTER,
                      '[(0, 0, 0), (0, 0, 30)]', '[(0, 0, 0), (0, 10, 20), (0, 10, 40)]'),
    'tube_to_straight': ("model.tube('First', [(0, 0, 0), (0, 10, 20), (0, 10, 40)], 4)\n" + AFTER,
                         '[(0, 0, 0), (0, 10, 20), (0, 10, 40)]', '[(0, 0, 0), (0, 0, 30)]'),
    'revolve': ("model.revolve('First', [(0, 10), (10, 12), (20, 8)])\n" + AFTER,
                '(10, 12), (20, 8)', '(10, 12), (15, 11), (20, 8)'),
    'sectioned_solid': ("model.sectioned_solid('First', [(0, 20, 10), (10, 18, 9), (20, 10, 6)])\n" + AFTER,
                        '(10, 18, 9), (20, 10, 6)', '(10, 18, 9), (15, 15, 8), (20, 10, 6)'),
    'loft': ("model.loft('First', [{'at': 0, 'points': [(-10, -10), (10, -10), (10, 10), (-10, 10)]}, "
             "{'at': 20, 'points': [(-6, -6), (6, -6), (6, 6), (-6, 6)]}])\n" + AFTER,
             "{'at': 20, ", "{'at': 10, 'points': [(-9, -9), (9, -9), (9, 9), (-9, 9)]}, {'at': 20, "),
}


# SolidWorks starts the match of closed splines where the view shows them: the skin of an existing part lay 0.017 mm off
# its draft, the one of a new part 0.025 mm (31.12.2026), so their solids differ by 0.1 % of the volume.
LOOSE = {'knit': {'share': .003, 'absolute': .05}}


async def shape(mode, **arguments):
    result, seconds, text = await call('execute_model_code', {'mode': mode, 'observe': False, **arguments}, quiet=True)
    return result, seconds, text


async def opened(path):
    result, _, text = await expert('open_document', {'filepath': str(path)}, quiet=True)
    assert result.get('success'), text[:400]


async def first_body(output, report, save):
    found = report['first_body'] = {}
    only = [item for item in str(report.get('cases') or '').split(',') if item]
    for label, (code, old, new) in FIRST_BODY.items():
        if only and label not in only:
            continue
        assert code.count(old) == 1, label
        case = found[label] = {}
        part, fresh = output / f'{label}.SLDPRT', output / f'{label}_fresh.SLDPRT'
        made, _, text = await shape('create', code=code, output_path=str(part))
        if not made.get('success'):
            case['create'] = text[:1200]
            save()
            continue
        edited, seconds, text = await shape('edit', document_path=str(part), patch=[{'old': old, 'new': new}],
                                            expected_revision=made['data']['revision'])
        case['edit'] = {'success': edited.get('success'), 'seconds': seconds}
        if not edited.get('success'):
            case['edit']['text'] = text[:1500]
            print(label, 'EDIT FAILED', text[:300].replace('\n', ' '), flush=True)
            save()
            continue
        data = edited['data']
        case['edit'].update({key: data.get(key) for key in ('placement', 'preserved_components', 'rebuilt_components',
                                                            'folders')})
        after = await python(READ)
        made, _, text = await shape('create', code=code.replace(old, new), output_path=str(fresh))
        assert made.get('success'), text[:800]
        want = await python(READ)
        case.update(same_tree=[name for name, _ in after['tree']] == [name for name, _ in want['tree']],
                    same_bodies=close(after['bodies'], want['bodies'], **LOOSE.get(label, {})),
                    errors=after['errors'], tree=after['tree'], fresh_tree=want['tree'], bodies=after['bodies'],
                    fresh_bodies=want['bodies'])
        case['ok'] = case['same_tree'] and case['same_bodies'] and not after['errors']
        print(label, 'ok' if case['ok'] else 'DIFFERS', data.get('placement'), flush=True)
        save()
    return all(case.get('ok') for case in found.values())


def close(a, b, share=1e-6, absolute=1e-3):
    return sorted(a) == sorted(b) and all(abs(x - y) <= max(absolute, share * abs(y)) for name in a
                                          for x, y in zip(a[name], b[name]))


BOX = ("def box(name, sx, sy, sz, x=0, y=0, z=0):\n    corners = [(-sx/2, -sy/2), (sx/2, -sy/2), (sx/2, sy/2), "
       "(-sx/2, sy/2)]\n    return model.prism(name, corners, sz, center=(x, y, z), axis='Z')\n")


async def folders(output, report, save):
    case = report['folders'] = {}
    part = output / 'folders.SLDPRT'
    step1 = BOX + "model.folder('Hull')\nbox('Hull_Body', 40, 20, 20)\n"
    step2 = step1 + "model.folder('Wheels')\nbox('Wheel_L', 10, 10, 10, 60)\n"
    step3 = step2 + "box('Wheel_R', 10, 10, 10, 80)\n"
    made, _, text = await shape('create', code=step1, output_path=str(part))
    assert made.get('success'), text[:800]
    steps = []
    for label, code in (('wheels', step2), ('second_wheel', step3)):
        await expert('close_document', {'document_path': str(part)}, quiet=True)
        await opened(part)
        edited, seconds, text = await shape('edit', document_path=str(part), code=code, expected_revision=(
            await call('get_model_context', {'document_path': str(part), 'detail': 'revision'}, True))[0]['data'][
                'revision'])
        state = await python(READ)
        steps.append({'step': label, 'success': edited.get('success'), 'seconds': seconds,
                      'folders': (edited.get('data') or {}).get('folders'), 'tree': state['tree'],
                      **({} if edited.get('success') else {'text': text[:1200]})})
        print(label, edited.get('success'), (edited.get('data') or {}).get('folders'), flush=True)
    case['steps'] = steps
    names = [name for name, _ in steps[-1]['tree']]
    case['numbered_tag'] = any(name.endswith('___EndTag___0') for name in names)
    case['wheel_in_folder'] = names.index('Wheels') < names.index('Wheel_L') < names.index('Wheel_R') < max(
        index for index, name in enumerate(names) if '___EndTag___' in name)
    case['no_warnings'] = not any((step['folders'] or {}).get('warnings') for step in steps)
    save()
    # delete_features of a folder with a numbered end tag, then an edit that puts it back.
    gone, _, text = await expert('delete_features', {'names': ['Wheels']}, quiet=True)
    case['delete_features'] = {'success': gone.get('success'), 'text': '' if gone.get('success') else text[:800]}
    await expert('save_document', {'document_path': str(part)}, quiet=True)
    revision = (await call('get_model_context', {'document_path': str(part), 'detail': 'revision'}, True))[0]['data'][
        'revision']
    dropped, _, text = await shape('edit', document_path=str(part), expected_revision=revision,
                                   code=step1 + "model.folder('Lamps')\nbox('Lamp', 5, 5, 5, 0, 30)\n")
    state = await python(READ)
    case['other_folder'] = {'success': dropped.get('success'), 'folders': (dropped.get('data') or {}).get('folders'),
                            'tree': state['tree'], **({} if dropped.get('success') else {'text': text[:1200]})}
    dropped, _, text = await shape('edit', document_path=str(part), code=step1,
                                   expected_revision=dropped['data']['revision'])
    state = await python(READ)
    case['dropped_folder'] = (dropped.get('data') or {}).get('folders')
    case['folder_gone'] = 'Lamps' not in [name for name, _ in state['tree']]
    taken, _, text = await shape('edit', document_path=str(part), code=step1.replace("'Hull')", "'Right Bolt')"),
                                 expected_revision=dropped['data']['revision'])
    case['renamed'] = {'success': taken.get('success'), 'folders': (taken.get('data') or {}).get('folders')}
    save()
    ok = (case['wheel_in_folder'] and case['no_warnings'] and case['delete_features']['success'] and
          case['folder_gone'] and all(step['success'] for step in steps))
    print('folders', 'ok' if ok else 'FAILED', 'numbered tag', case['numbered_tag'], flush=True)
    return ok


FM = {'FM_Base': "model.prism('Base_Body', [(-20, -20), (20, -20), (20, -8), (-20, -8)], 40, center=(0, 0, 0), "
                 "axis='Z')\nmodel.port('Hinge', (0, 0, 0), (1, 0, 0))\n",
      'FM_Arm': "model.prism('Arm_Body', [(-5, -3), (60, -3), (60, 3), (-5, 3)], 6, center=(0, 0, 0), axis='X')\n"
                "model.port('Hinge', (0, 0, 0), (1, 0, 0))\n",
      'FM_Hub': "model.prism('Hub_Body', [(-4, -4), (4, -4), (4, 4), (-4, 4)], 4, center=(8, 0, 0), axis='X')\n"}
FM_ASM = """asm = assembly('FreeMotion')
base = asm.part('Base', 'FM_Base.SLDPRT', at=(0, 0, 0), fixed=True)
arm = asm.part('Arm', 'FM_Arm.SLDPRT', at=(0, 0, 0), fixed=False)
hub = asm.part('Hub', 'FM_Hub.SLDPRT', at=(0, 0, 0), fixed=False)
asm.mate.concentric(base.port('Hinge'), arm.port('Hinge'), align='aligned', name='Arm_on_hinge')
asm.mate.coincident(base.plane('Right'), arm.plane('Right'), align='aligned', name='Arm_in_middle')
asm.mate.lock(arm, hub, name='Hub_in_arm')
"""
FM_TRY = """import json
from solidworks_mcp.automation.assembly_transforms import difference
from solidworks_mcp.automation.assembly_reading import components, transform_array
from solidworks_mcp import server
def state():
    return {str(c.Name2): transform_array(c) for c in components(server.sw_automation, sw.ActiveDoc)}
before = state()
answer = free_motion('FM_Arm-1')
after = state()
print(json.dumps({'answer': answer, 'moved_mm': {name: difference(before[name], after[name])['moved_mm'] for name in
                  before}, 'turned_deg': {name: difference(before[name], after[name])['turned_deg'] for name in before}}))
"""


async def free_motion(output, report, save):
    case = report['free_motion'] = {}
    for name, code in FM.items():
        made, _, text = await shape('create', code=code, output_path=str(output / f'{name}.SLDPRT'))
        assert made.get('success'), text[:800]
    made, seconds, text = await shape('create', code=FM_ASM, output_path=str(output / 'FreeMotion.SLDASM'))
    assert made.get('success'), text[:1500]
    tried = case['tried'] = await python(FM_TRY)
    save()
    ok = (tried['answer']['restored'] and max(tried['moved_mm'].values()) < 1e-6 and
          max(tried['turned_deg'].values()) < 1e-6 and
          any(item['component'] == 'FM_Hub-1' for item in tried['answer']['moved_together']))
    print('free_motion', 'ok' if ok else 'FAILED', tried['answer'], flush=True)
    return ok


async def main(output, report, save):
    chosen = ONLY or ['first_body', 'folders', 'free_motion']
    report['cases'] = CASES
    results = {}
    for name in chosen:
        results[name] = await {'first_body': first_body, 'folders': folders, 'free_motion': free_motion}[name](
            output, report, save)
    report['results'] = results
    report['status'] = 'PASSED' if all(results.values()) else 'FAILED'
    print(json.dumps(results), flush=True)


ONLY, CASES = [], ''
if __name__ == '__main__':
    for option in ('--only', '--cases'):
        if option in sys.argv:
            place = sys.argv.index(option)
            value = sys.argv[place + 1]
            del sys.argv[place:place + 2]
            if option == '--only':
                ONLY = value.split(',')
            else:
                CASES = value
    Path('outputs').mkdir(exist_ok=True)
    run(main, __doc__)
