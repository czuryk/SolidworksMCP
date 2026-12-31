"""Live test of documents that change only because this server changed something else (27.12.2026).

rebuilds: three EditRebuild3 of an unchanged assembly keep its revision.
part_edit: a part is edited while its assembly is open; the answer names the assembly, and a view, an inspection, an
export and an edit of the assembly need no save and no second reading of the revision.
saved: a part saved again without a change (after a forced rebuild) still is the source of analyze with patch.
parts: feature_health(parts=true, rebuild=true) and the revisions of all parts in one call.
by_hand: a component moved by hand is never saved by itself; the refusal says what moved and which call keeps it.

    python tests/live_document_state.py --output outputs/<new folder> [--only rebuilds,part_edit,...]
"""
import json
import sys

from live_common import call, expert, run
from live_history import BASE, CUBE, VIZ, make, revision, shown
from live_tree_edits import opened, shape

REBUILD = """import json
from solidworks_mcp.automation.com_utils import typed
doc = typed(sw.GetOpenDocumentByName(ARGS['path']), 'IModelDoc2')
answers = [bool(doc.EditRebuild3()) for _ in range(ARGS['times'])] if not ARGS.get('force') else \\
    [bool(doc.ForceRebuild3(False))]
print(json.dumps({'answers': answers, 'dirty': bool(doc.GetSaveFlag())}))
"""
MOVE = """import json
from solidworks_mcp.automation.com_utils import array_r8, com_get, typed
item = typed(component('NF_Free-1'), 'IComponent2')
utility = typed(com_get(sw, 'GetMathUtility'), 'IMathUtility')
item.Transform2 = utility.CreateTransform(array_r8(ARGS['matrix']))
doc = typed(sw.ActiveDoc, 'IModelDoc2')
doc.GraphicsRedraw2()
if ARGS['drag']:
    doc.SetSaveFlag()                       # what a drag with the mouse leaves behind; Transform2 alone does not
print(json.dumps(bool(doc.GetSaveFlag())))
"""
FREE = VIZ.replace("asm.check", "free = asm.part('Free', 'NF_Free.SLDPRT', at=(0, 40, 0))\nasm.check")


async def script(code, document, **arguments):
    result, _, text = await expert('execute_python', {'code': code, 'args': arguments, 'document_path': str(document)},
                                   True)
    assert result.get('success'), text[:1500]
    return json.loads(result['data']['stdout'].strip().splitlines()[-1])


async def made(output):
    base, cube, free, viz = (output / name for name in ('NF_Base.SLDPRT', 'NF_Cube.SLDPRT', 'NF_Free.SLDPRT',
                                                        'viz.SLDASM'))
    if not viz.exists():
        for path, code in ((base, BASE), (cube, CUBE.format(size=20)), (free, CUBE.format(size=8)), (viz, FREE)):
            answer, _, text = await make(path, code)
            assert answer.get('success'), text[:1500]
    await opened(viz)
    return cube, viz


async def rebuilds(output, report, save):
    case = report['rebuilds'] = {}
    _, viz = await made(output)
    case['revisions'] = [await revision(viz)]
    for _ in range(3):
        case['rebuild'] = await script(REBUILD, viz, path=str(viz), times=1)
        case['revisions'].append(await revision(viz))
    looked, _, text = await call('inspect_model', {'document_path': str(viz), 'expected_revision':
                                                   case['revisions'][0]}, True)
    case['inspect'] = looked.get('success') or text[:800]
    save()
    return len(set(case['revisions'])) == 1 and looked.get('success')


async def part_edit(output, report, save):
    case = report['part_edit'] = {}
    cube, viz = await made(output)
    before = await revision(viz)
    edited, case['edit_sec'], text = await shape('edit', document_path=str(cube), expected_revision=await revision(cube),
                                                 parameters={'S': 24})
    assert edited.get('success'), text[:1500]
    affected = (edited.get('data') or {}).get('affected_assemblies') or []
    case['affected'] = affected
    named = affected[0]['revision'] if affected else None
    view, case['view_sec'], text = await call('observe_model', {'document_path': str(viz), 'expected_revision': named,
                                                                'views': ['front']}, True)
    case['view'] = {'success': view.get('success'), 'auto_saved': (view.get('data') or {}).get('auto_saved'),
                    'retried': (view.get('data') or {}).get('retried'), 'text': '' if view.get('success') else text[:900]}
    stale, _, text = await call('inspect_model', {'document_path': str(viz), 'expected_revision': before}, True)
    case['stale'] = {'success': stale.get('success'), 'message': stale.get('message')}
    looked, _, text = await call('inspect_model', {'document_path': str(viz), 'expected_revision': named,
                                                   'interference': {'min_clearance_mm': 0}}, True)
    case['inspect'] = looked.get('success') or text[:900]
    # The part changes again and the next call is the export: no view in between that would have saved the assembly.
    edited, _, text = await shape('edit', document_path=str(cube), expected_revision=await revision(cube),
                                  parameters={'S': 22})
    named = edited['data']['affected_assemblies'][0]['revision']
    sent, case['export_sec'], text = await call('export_model', {'document_path': str(viz), 'expected_revision': named,
                                                                 'directory': str(output / 'delivery'), 'step': False},
                                                True)
    case['export'] = {'success': sent.get('success'), 'auto_saved': (sent.get('data') or {}).get('auto_saved'),
                      'text': '' if sent.get('success') else text[:1500]}
    save()
    edited, _, text = await shape('edit', document_path=str(cube), expected_revision=await revision(cube),
                                  parameters={'S': 21})
    named = edited['data']['affected_assemblies'][0]['revision']
    moved, case['assembly_edit_sec'], text = await shape('edit', document_path=str(viz), expected_revision=named, patch=[
        {'old': 'at=(0, 40, 0)', 'new': 'at=(0, 45, 0)'}])
    case['assembly_edit'] = {'success': moved.get('success'), 'text': '' if moved.get('success') else text[:1500]}
    case['shown'] = await shown(viz, 'NF_Cube-1')
    save()
    return (len(affected) == 1 and named and view.get('success') and looked.get('success') and
            not stale.get('success') and 'NF_Cube' in str(case['stale']['message']) and sent.get('success') and
            moved.get('success') and abs(case['shown']['volumes']['NF_Cube-1'] - 21 ** 3) < .1 and
            not case['shown']['errors'])


async def saved(output, report, save):
    case = report['saved'] = {}
    cube, viz = await made(output)
    await expert('close_document', {'document_path': str(viz)}, True)
    await opened(cube)
    case['rebuild'] = await script(REBUILD, cube, path=str(cube), times=1, force=True)
    before = await revision(cube)
    kept, _, text = await expert('save_document', {'document_path': str(cube)}, True)
    case['save'] = kept.get('success') or text[:600]
    case['same_revision'] = await revision(cube) == before
    draft, _, text = await shape('analyze', document_path=str(cube), patch=[{'old': 's / 2', 'new': 's / 2 + 1'}])
    case['analyze'] = {'success': draft.get('success'), 'error': draft.get('error_name'),
                       'text': '' if draft.get('success') else text[:900]}
    explained, _, _ = await call('get_model_context', {'document_path': str(cube), 'detail': 'revision'}, True)
    case['context'] = explained.get('data')
    await opened(viz)
    save()
    return bool(kept.get('success') and case['same_revision'] and draft.get('success'))


async def parts(output, report, save):
    case = report['parts'] = {}
    _, viz = await made(output)
    before = await revision(viz)
    health, case['health_sec'], text = await expert('feature_health', {'document_path': str(viz), 'parts': True,
                                                                       'rebuild': True}, True)
    case['health'] = {'message': health.get('message'), 'parts': (health.get('data') or {}).get('parts') or text[:900]}
    listed, case['revisions_sec'], text = await call('get_model_context', {'document_path': str(viz), 'detail':
                                                                           'revision', 'parts': True}, True)
    data = listed.get('data') or {}
    case['revisions'] = data.get('parts') or text[:900]
    case['same_revision'] = data.get('revision') == before
    save()
    found = case['health']['parts'] if isinstance(case['health']['parts'], dict) else {}
    return bool(health.get('success') and found.get('count') == 3 and found.get('healthy') and
                not found.get('changed_by_rebuild') and len(case['revisions']) == 3 and case['same_revision'])


async def by_hand(output, report, save):
    case = report['by_hand'] = {}
    _, viz = await made(output)
    matrix = [1, 0, 0, 0, 1, 0, 0, 0, 1, .05, .06, 0, 1, 0, 0, 0]
    for label, drag in (('moved_by_script', False), ('export', True)):
        dirty = await script(MOVE, viz, matrix=matrix, drag=drag)
        current = await revision(viz)
        refused, _, text = await call('export_model', {'document_path': str(viz), 'expected_revision': current,
                                                       'directory': str(output / 'refused'), 'step': False}, True)
        error = ((refused.get('data') or {}).get('error') or {})
        case[label] = {'dirty': dirty, 'error': refused.get('error_name'), 'message': refused.get('message'),
                       'details': error.get('details'), 'actions': error.get('recommended_actions')}
    edit, _, _ = await shape('edit', document_path=str(viz), expected_revision=current,
                             patch=[{'old': "name='Cube_straight'", 'new': "name='Cube_turned'"}])
    case['edit'] = {'error': edit.get('error_name'), 'message': edit.get('message')}
    kept, _, text = await expert('save_document', {'document_path': str(viz)}, True)
    case['save'] = kept.get('success') or text[:500]
    save()
    return (case['moved_by_script']['error'] in ('REBUILD_REQUIRED', 'DOCUMENT_DIRTY') and
            case['export']['error'] == 'DOCUMENT_DIRTY' and
            all('Free' in json.dumps(case[label]['details']) and 'save_document' in json.dumps(case[label]['actions'])
                for label in ('moved_by_script', 'export')) and edit.get('error_name') == 'DOCUMENT_DIRTY' and
            not (output / 'refused').exists() and kept.get('success'))


CASES = {'rebuilds': rebuilds, 'part_edit': part_edit, 'saved': saved, 'parts': parts, 'by_hand': by_hand}


async def main(output, report, save):
    chosen = [name for name in CASES if not ONLY or name in ONLY]
    results = {}
    for name in chosen:
        try:
            results[name] = bool(await CASES[name](output, report, save))
        except AssertionError as exc:
            results[name] = False
            report.setdefault('stopped', {})[name] = str(exc)[:1500]
        print(name, 'ok' if results[name] else 'FAILED ' + json.dumps(report.get(name), default=str)[:3000], flush=True)
    report['results'] = results
    report['status'] = 'PASSED' if all(results.values()) else 'FAILED'


ONLY = ()
if __name__ == '__main__':
    if '--only' in sys.argv:
        at = sys.argv.index('--only')
        ONLY = tuple(sys.argv[at + 1].split(','))
        del sys.argv[at:at + 2]
    run(main, __doc__)
