"""Live test of replace over open documents, kept states and rebuild_references (27.12.2026).

held: with the assembly open a part of it is created again with replace=true and another size: the assembly shows the
new one, its mates hold, revert brings the old one back; a create that fails natively leaves part and history alone.
assembly: an assembly made by a program, with a part its program builds, is replaced and reverted, open and closed.
pinned: a pinned state comes back after five edits, and a plain revert undoes that.
references: a derived part and an assembly that is closed follow a change of the source.

    python tests/live_history.py --output outputs/<new folder> [--only held,assembly,pinned,references]
"""
import json
import sys
from pathlib import Path

from live_common import call, expert, run
from live_tree_edits import BOX, opened, shape

BASE = BOX + "box('Base_Body', 60, 10, 60, 0, -5, 0)\nmodel.port('Seat', (10, 0, 10), (0, 1, 0))\n"
CUBE = BOX + "s = model.parameter('S', {size})\nbox('Cube_Body', s, s, s, 0, s / 2, 0)\n" \
             "model.port('Foot', (0, 0, 0), (0, 1, 0))\n"
# The same port after two more bodies: its features have other ids than those the mates were made on.
OTHER = BOX + "box('Left', 10, 12, 10, -8, 6, 0)\nbox('Right', 10, 12, 10, 8, 6, 0)\nbox('Bridge', 26, 4, 10, 0, 14, 0)\n" \
              "model.port('Foot', (0, 0, 0), (0, 1, 0))\n"
VIZ = """asm = assembly('Viz')
base = asm.part('Base', 'NF_Base.SLDPRT', fixed=True)
cube = asm.part('Cube', 'NF_Cube.SLDPRT', at=(0, 0, 0))
asm.mate.coincident(base.port('Seat'), cube.port('Foot'), name='Cube_on_seat')
asm.mate.parallel(base.plane('Right'), cube.plane('Right'), align='aligned', name='Cube_straight')
asm.check.no_interference()
"""
# Volumes and boxes of the components of the open assembly, and its mates with an error.
SHOWN = """import json
from solidworks_mcp import server
from solidworks_mcp.automation.assembly_reading import tree_order
from solidworks_mcp.automation.com_utils import com_get
doc = sw.GetOpenDocumentByName(ARGS['path'])
found = {}
for name in ARGS['names']:
    part = component(name, doc=doc)
    found[name] = round(sum(volume(b) for b in bodies_of(part)), 2)
print(json.dumps({'volumes': found, 'errors': [n for n, _, e in tree_order(server.sw_automation, doc)[1]
                                               if e and e[0]],
                  'open': [str(com_get(d, 'GetTitle')) for d in list(com_get(sw, 'GetDocuments', default=None) or [])]}))
"""


async def shown(path, *names):
    result, _, text = await expert('execute_python', {'code': SHOWN, 'args': {'path': str(path), 'names': names},
                                                      'document_path': str(path)}, quiet=True)
    assert result.get('success'), text[:1500]
    return json.loads(result['data']['stdout'].strip().splitlines()[-1])


async def revision(path):
    answer, _, text = await call('get_model_context', {'document_path': str(path), 'detail': 'revision'}, True)
    assert answer.get('success'), text[:600]
    return answer['data']['revision']


async def make(path, code, **arguments):
    answer, seconds, text = await shape('create', code=code, output_path=str(path), **arguments)
    return answer, seconds, text


async def held(output, report, save):
    case = report['held'] = {}
    base, cube, viz = output / 'NF_Base.SLDPRT', output / 'NF_Cube.SLDPRT', output / 'viz.SLDASM'
    for path, code in ((base, BASE), (cube, CUBE.format(size=20)), (viz, VIZ)):
        answer, _, text = await make(path, code)
        assert answer.get('success'), text[:1500]
    await opened(viz)
    case['before'] = await shown(viz, 'NF_Cube-1')
    replaced, case['replace_sec'], text = await make(cube, CUBE.format(size=30), replace=True)
    data = replaced.get('data') or {}
    case['replaced'] = {'success': replaced.get('success'), 'replaced': data.get('replaced'),
                        'affected': data.get('affected_assemblies'), 'text': '' if replaced.get('success') else
                        text[:2500]}
    save()
    assert replaced.get('success'), text[:2500]
    case['after'] = await shown(viz, 'NF_Cube-1')
    checked, _, text = await call('inspect_model', {'document_path': str(viz), 'expected_revision': 'current'}, True)
    case['inspect'] = {'success': checked.get('success'), 'text': text[:300]}
    # A create that fails natively (a round larger than the block) leaves the part of the assembly alone.
    wrong = CUBE.format(size=20) + ("model.fillet('Rim', 'Cube_Body', 40, edges={'planar_loop': {'axis': 'Y', "
                                    "'side': 'max'}})\n")
    failed, _, text = await make(cube, wrong, replace=True)
    listed = (await expert('history', {'document_path': str(cube)}, True))[0]['data']['states']
    case['failed'] = {'success': failed.get('success'), 'error': failed.get('error_name'), 'states': listed,
                      'shown': await shown(viz, 'NF_Cube-1'),
                      'replaced': (((failed.get('data') or {}).get('error') or {}).get('details') or {}).get(
                          'replaced')}
    save()
    back, _, text = await shape('revert', document_path=str(cube), expected_revision=await revision(cube))
    case['reverted'] = {'success': back.get('success'), 'shown': await shown(viz, 'NF_Cube-1'),
                        'text': '' if back.get('success') else text[:1500]}
    other, _, text = await make(cube, OTHER, replace=True)
    case['other_structure'] = {'success': other.get('success'), 'shown': await shown(viz, 'NF_Cube-1'),
                               'replaced': (other.get('data') or {}).get('replaced'),
                               'text': '' if other.get('success') else text[:1500]}
    save()
    ok = (abs(case['after']['volumes']['NF_Cube-1'] - 27000) < .1 and not case['after']['errors'] and
          case['replaced']['replaced']['held_by'] == [str(viz)] and case['inspect']['success'] and
          not failed.get('success') and case['failed']['shown']['volumes']['NF_Cube-1'] == 27000 and
          len(listed) == 1 and abs(case['reverted']['shown']['volumes']['NF_Cube-1'] - 8000) < .1 and
          not case['reverted']['shown']['errors'] and
          abs(case['other_structure']['shown']['volumes']['NF_Cube-1'] - 3440) < .1)
    print('held', 'ok' if ok else 'FAILED', 'replace', case['replace_sec'], 's; other structure:',
          case['other_structure']['shown'], case['other_structure']['replaced'], flush=True)
    return ok


async def assembly(output, report, save):
    case = report['assembly'] = {}
    (output / 'pin.py').write_text("d = model.parameter('D', 6)\nmodel.revolve('Pin', [(0, d / 2), (20, d / 2)])\n"
                                   "model.port('Foot', (0, 0, 0), (1, 0, 0))\n", encoding='utf-8')
    base = output / 'as_Base.SLDPRT'
    answer, _, text = await make(base, BASE)
    assert answer.get('success'), text[:1500]
    code = ("asm = assembly('Set')\nd = asm.parameter('pin_d', {d})\nasm.part('Base', 'as_Base.SLDPRT', fixed=True)\n"
            "asm.part_from_program('Pin', 'pin.py', 'as_Pin.SLDPRT', parameters={{'D': d}}, at=(0, {y}, 0))\n"
            "asm.check.no_interference()\n")
    top = output / 'set.SLDASM'
    first, _, text = await make(top, code.format(d=6, y=10))
    assert first.get('success'), text[:1500]
    case['first'] = await shown(top, 'as_Pin-1')
    refused, _, _ = await make(top, code.format(d=8, y=20))
    replaced, case['replace_sec'], text = await make(top, code.format(d=8, y=20), replace=True)
    case['replaced'] = {'without_replace': refused.get('error_name'), 'success': replaced.get('success'),
                        'replaced': (replaced.get('data') or {}).get('replaced'),
                        'parts': (replaced.get('data') or {}).get('parts'), 'text': '' if replaced.get('success') else
                        text[:2500]}
    save()
    assert replaced.get('success'), text[:2500]
    case['after'] = await shown(top, 'as_Pin-1')
    # One that fails (the pin inside the base) is not undone: checks report, they do not refuse. A missing part does.
    failed, _, text = await make(top, code.format(d=8, y=20).replace("as_Base.SLDPRT", "missing.SLDPRT"), replace=True)
    case['failed'] = {'success': failed.get('success'), 'error': failed.get('error_name'),
                      'shown': await shown(top, 'as_Pin-1')}
    back, _, text = await shape('revert', document_path=str(top), expected_revision=await revision(top))
    case['reverted'] = {'success': back.get('success'), 'shown': await shown(top, 'as_Pin-1'),
                        'text': '' if back.get('success') else text[:1500]}
    save()
    volumes = [case[key]['volumes']['as_Pin-1'] if key in ('first', 'after') else case[key]['shown']['volumes'][
        'as_Pin-1'] for key in ('first', 'after', 'failed', 'reverted')]
    ok = (refused.get('error_name') == 'OUTPUT_EXISTS' and not failed.get('success') and
          volumes[0] == volumes[3] and volumes[1] == volumes[2] and volumes[1] > volumes[0] * 1.7)
    print('assembly', 'ok' if ok else 'FAILED', volumes, case['replaced']['replaced'], flush=True)
    return ok


async def pinned(output, report, save):
    case = report['pinned'] = {}
    part = output / 'pinned.SLDPRT'
    made, _, text = await make(part, CUBE.format(size=10))
    assert made.get('success'), text[:1500]
    await expert('history', {'document_path': str(part), 'pin': 'before RC'}, True)
    for size in (11, 12, 13, 14, 15):
        edited, _, text = await shape('edit', document_path=str(part), expected_revision=await revision(part),
                                      parameters={'S': size})
        assert edited.get('success'), text[:1500]
    case['states'] = (await expert('history', {'document_path': str(part)}, True))[0]['data']['states']
    back, case['revert_sec'], text = await shape('revert', document_path=str(part),
                                                 expected_revision=await revision(part), to='before RC')
    case['back'] = {'success': back.get('success'), 'parameters': (back.get('data') or {}).get('parameters'),
                    'message': back.get('message') or text[:600]}
    again, _, text = await shape('revert', document_path=str(part), expected_revision=await revision(part))
    case['undone'] = {'success': again.get('success'), 'parameters': (again.get('data') or {}).get('parameters')}
    save()
    ok = (len(case['states']) == 4 and case['back']['parameters'] == {'S': 10.0} and
          case['undone']['parameters'] == {'S': 15.0})
    print('pinned', 'ok' if ok else 'FAILED', case['back'], case['undone'], flush=True)
    return ok


DERIVED = """import json
from solidworks_mcp.automation.com_utils import typed
part = typed(sw.ActiveDoc, 'IPartDoc')
print(json.dumps(part.InsertPart3(ARGS['source'], 1, '') is not None))
"""


async def references(output, report, save):
    case = report['references'] = {}
    source, derived, top = output / 'Left.SLDPRT', output / 'Right.SLDPRT', output / 'pair.SLDASM'
    made, _, text = await make(source, CUBE.format(size=10))
    assert made.get('success'), text[:1500]
    await expert('create_new_part', {}, True)
    inserted, _, text = await expert('execute_python', {'code': DERIVED, 'args': {'source': str(source)}}, True)
    assert inserted.get('success'), text[:1500]
    await expert('save_document', {'filepath': str(derived)}, True)
    made, _, text = await make(top, "asm = assembly('Pair')\nasm.part('Left', 'Left.SLDPRT', fixed=True)\n"
                                    "asm.part('Right', 'Right.SLDPRT', at=(40, 0, 0), fixed=True)\n")
    assert made.get('success'), text[:1500]
    for path in (top, derived):
        await expert('close_document', {'document_path': str(path)}, True)
    edited, _, text = await shape('edit', document_path=str(source), expected_revision=await revision(source),
                                  parameters={'S': 14})
    assert edited.get('success'), text[:1500]
    listed = (await expert('rebuild_references', {'document_path': str(source), 'dry_run': True}, True))[0]
    done, case['seconds'], text = await expert('rebuild_references', {'document_path': str(source)}, True)
    case.update(listed=(listed.get('data') or {}).get('documents'), done=done.get('data') or text[:1500])
    save()
    await opened(top)
    case['shown'] = await shown(top, 'Left-1', 'Right-1')
    save()
    ok = ([Path(item).name for item in case['listed'] or []] == ['Right.SLDPRT', 'pair.SLDASM'] and
          case['done']['complete'] and all(abs(v - 2744) < .1 for v in case['shown']['volumes'].values()))
    print('references', 'ok' if ok else 'FAILED', case['seconds'], 's', case['done'], case['shown'], flush=True)
    return ok


async def main(output, report, save):
    known = {'held': held, 'assembly': assembly, 'pinned': pinned, 'references': references}
    results = {}
    for name in ONLY or list(known):
        try:
            results[name] = await known[name](output, report, save)
        except Exception as exc:
            results[name] = False
            report[name + '_exception'] = f'{type(exc).__name__}: {exc}'[:3000]
            print(name, 'EXCEPTION', type(exc).__name__, str(exc)[:2500], flush=True)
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
