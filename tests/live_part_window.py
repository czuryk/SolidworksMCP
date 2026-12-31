"""Live test of the window a part of an assembly gets for a while (30.12.2026, acceptance of 6.46.0rc68).

SolidWorks writes the STL of selected faces from the active document, so a part an assembly has loaded gets a window for
the further tessellations of its bodies and loses it again.

unsaved: the part holds a change nobody has saved. After the mesh check of the assembly it is still marked as changed,
its window is gone, a restart of SolidWorks is refused because of it, and save_document writes it. CloseDoc alone took
the mark away: nothing asked any more before the change was lost.
follower: a mirrored part whose source has changed since is rebuilt when its window opens, and the bodies read before
answer nothing. The print set and the mesh check read them again and show the new shape.

    python tests/live_part_window.py --output outputs/<new folder> [--only unsaved,follower]
"""
import json
import sys

from live_common import call, expert, python, run
from live_tree_edits import BOX, opened, shape

# Two pockets that touch along an edge: no tessellation closes this body, so every attempt is made.
PLATE = BOX + """box('Block', 40, 40, 10)
box('Slot', 10, 10, {depth}, -5, -5, 5)
box('Pocket', 10, 10, {depth}, 5.0002, 5.0002, 5)
model.combine('Body', ['Block', 'Slot', 'Pocket'], operation='difference')
box('Knob', 6, 6, 6, 0, 40, 0)
"""
STATE = """import json, os
from solidworks_mcp.automation.com_utils import com_get, typed
rows = {}
for doc in list(sw.GetDocuments or ()):
    path = str(com_get(doc, 'GetPathName') or '')
    if not path.lower().startswith(%r):
        continue
    bodies = [] if path.lower().endswith('.sldasm') else list(com_get(doc, 'GetBodies2', 0, True, default=None) or [])
    volume = sum(list((typed(b, 'IBody2') or b).GetMassProperties(1.))[3] * 1e9 for b in bodies)
    rows[os.path.basename(path)] = {'changed': bool(com_get(doc, 'GetSaveFlag')), 'window': bool(com_get(doc, 'Visible')),
                                    'bodies': len(bodies), 'volume': round(volume, 3)}
print(json.dumps(rows))
"""
SUPPRESS = """import json, os
from solidworks_mcp.automation.com_utils import com_get, typed
doc = next(d for d in list(sw.GetDocuments or ()) if os.path.basename(str(com_get(d, 'GetPathName'))) == 'plate.SLDPRT')
feature, names, knob = com_get(doc, 'FirstFeature'), [], None
while feature is not None:
    names.append([str(com_get(feature, 'Name')), str(com_get(feature, 'GetTypeName2'))])
    if names[-1][0].startswith('Knob') and names[-1][1] != 'ProfileFeature':
        knob = feature
    feature = com_get(feature, 'GetNextFeature')
print(json.dumps([names[-6:], bool((typed(knob, 'IFeature') or knob).SetSuppression2(0, 1, None)) if knob is not None else None]))
"""
MIRROR = """import json
from solidworks_mcp.automation.com_utils import com_get, typed
doc = typed(sw.ActiveDoc, 'IModelDoc2')
doc.ClearSelection2(True)
chosen = select_by_id2(doc, 'Right Plane', 'PLANE') if 'select_by_id2' in globals() else None
if not chosen:
    planes = []
    feature = com_get(doc, 'FirstFeature')
    while feature is not None:
        if str(com_get(feature, 'GetTypeName2')) == 'RefPlane':
            planes.append(feature)
        feature = com_get(feature, 'GetNextFeature')
    chosen = (typed(planes[2], 'IFeature') or planes[2]).Select2(False, 0)
answer = typed(sw.ActiveDoc, 'IPartDoc').MirrorPart2(False, 1)
made = typed(sw.ActiveDoc, 'IModelDoc2')
saved = made.Extension.SaveAs3(%r, 0, 1, None, None, 0, 0)
print(json.dumps([bool(chosen), str(com_get(sw.ActiveDoc, 'GetPathName')), str(saved)]))
"""


async def documents(output):
    return await python(STATE % (str(output).lower(),))


async def shut(*paths):
    """Close documents of the test, saved or not."""
    for path in paths:
        await expert('close_document', {'document_path': str(path), 'save': False}, quiet=True)


async def unsaved(output, report, save):
    case = report['unsaved'] = {}
    folder = output / 'unsaved'
    folder.mkdir()
    part, whole = folder / 'plate.SLDPRT', folder / 'whole.SLDASM'
    made, _, text = await shape('create', code=PLATE.format(depth=6), output_path=str(part), validation='fast')
    assert made.get('success'), text[:900]
    made, _, text = await shape('create', code="asm = assembly('Whole')\nasm.part('Plate', 'plate.SLDPRT', at=(0, 0, 0), fixed=True)\n",
                                output_path=str(whole))
    assert made.get('success'), text[:900]
    await shut(whole, part)
    await opened(whole)
    case['opened'] = await documents(folder)
    case['suppressed'] = await python(SUPPRESS)
    case['before'] = await documents(folder)
    looked, seconds, text = await call('inspect_model', {'document_path': str(whole), 'expected_revision': 'current',
                                                         'precision': 'tessellation'}, True)
    case['tessellation'] = (looked.get('data') or {}).get('tessellation') or text[:900]
    case['after'], case['seconds'] = await documents(folder), seconds
    save()
    # Without the mark the next call would restart SolidWorks for real.
    assert case['after']['plate.SLDPRT']['changed'], 'the mesh check took the mark of the unsaved change away'
    refused, _, text = await expert('restart_solidworks', {}, quiet=True)
    case['restart'] = [refused.get('success'), text[:400]]
    assert not refused.get('success') and 'plate' in text.lower(), text[:900]
    saved, _, text = await expert('save_document', {'document_path': str(part)}, quiet=True)
    case['saved'] = saved.get('success') or text[:600]
    case['after_save'] = await documents(folder)
    await shut(whole, part)
    await opened(part)
    case['reopened'] = await documents(folder)
    await shut(part)
    before, after, again = (case[key].get('plate.SLDPRT') or {} for key in ('before', 'after', 'reopened'))
    ok = (case['opened']['plate.SLDPRT']['bodies'] == 2 and before == {**before, 'changed': True, 'window': False, 'bodies': 1} and
          after == before and case['tessellation'].get('failing') == ['plate.SLDPRT'] and
          again.get('bodies') == 1 and again.get('volume') == before['volume'])
    print('unsaved', 'ok' if ok else 'FAILED', json.dumps(case)[:1800], flush=True)
    return ok


async def follower(output, report, save):
    case = report['follower'] = {}
    folder = output / 'follower'
    folder.mkdir()
    left, right, whole = folder / 'left.SLDPRT', folder / 'right.SLDPRT', folder / 'pair.SLDASM'
    made, _, text = await shape('create', code=PLATE.format(depth=6), output_path=str(left), validation='fast')
    assert made.get('success'), text[:900]
    await opened(left)
    case['mirrored'] = await python(MIRROR % (str(right),))
    assert right.is_file(), case['mirrored']
    pair = ("asm = assembly('Pair')\nasm.part('Left', 'left.SLDPRT', at=(-50, 0, 0), fixed=True)\n"
            "asm.part('Right', 'right.SLDPRT', at=(50, 0, 0), fixed=True)\n")
    made, _, text = await shape('create', code=pair, output_path=str(whole))
    assert made.get('success'), text[:900]
    await shut(whole, right, left)
    context, _, _ = await call('get_model_context', {'document_path': str(left), 'detail': 'revision'}, True)
    edited, _, text = await shape('edit', document_path=str(left), code=PLATE.format(depth=8),
                                  expected_revision=context['data']['revision'])
    assert edited.get('success'), text[:900]
    await shut(left)
    await opened(whole)
    case['opened'] = await documents(folder)
    printed, _, text = await expert('export_print_set', {'directory': str(folder / 'Print'), 'assembly': str(whole),
                                                         'skip_failed': True}, quiet=True)
    case['print_set'] = printed.get('data') or text[:1500]
    case['after_print'] = await documents(folder)
    save()
    looked, _, text = await call('inspect_model', {'document_path': str(whole), 'expected_revision': 'current',
                                                   'precision': 'tessellation'}, True)
    case['tessellation'] = (looked.get('data') or {}).get('tessellation') or text[:900]
    case['after'] = await documents(folder)
    save()
    await shut(whole, right, left)
    print_set = case['print_set'] if isinstance(case['print_set'], dict) else {}
    warnings = {row['code']: row for row in print_set.get('warnings') or []}
    refused = {row['part']: row for row in (warnings.get('NOT_WRITTEN') or {}).get('files') or []}
    before, printed_, after = ({name: row['volume'] for name, row in case[key].items()} for key in ('opened', 'after_print', 'after'))
    rows = case['tessellation'].get('parts') or []
    ok = (before['right.SLDPRT'] != before['left.SLDPRT'] and after['right.SLDPRT'] == printed_['right.SLDPRT'] == before['left.SLDPRT'] and
          (warnings.get('PART_REBUILT') or {}).get('part') == 'right.SLDPRT' and case['after_print']['right.SLDPRT']['changed'] and
          not case['after_print']['right.SLDPRT']['window'] and set(refused) == {'left.SLDPRT', 'right.SLDPRT'} and
          all(row.get('inspection') and not row.get('error') for row in refused.values()) and
          [(row['part'], row['passed'], 'error' in row) for row in rows] == [('left.SLDPRT', False, False), ('right.SLDPRT', False, False)])
    print('follower', 'ok' if ok else 'FAILED', json.dumps(case)[:900], flush=True)
    return ok


async def main(output, report, save):
    known = {'unsaved': unsaved, 'follower': follower}
    results = {}
    for name in ONLY or list(known):
        try:
            results[name] = await known[name](output, report, save)
        except Exception as exc:
            results[name] = False
            report[name + '_exception'] = f'{type(exc).__name__}: {exc}'[:2000]
            print(name, 'EXCEPTION', type(exc).__name__, str(exc)[:1500], flush=True)
        save()
    report['results'] = results
    report['status'] = 'PASSED' if all(results.values()) else 'FAILED'
    print(json.dumps(results), flush=True)


ONLY = []
if __name__ == '__main__':
    if '--only' in sys.argv:
        place = sys.argv.index('--only')
        ONLY = sys.argv[place + 1].split(',')
        del sys.argv[place:place + 2]
    run(main, __doc__)
