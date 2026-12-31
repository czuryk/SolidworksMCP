"""Live test of the part record, kept failed builds, the checks of an edit and the mesh check after a build
(27.12.2026).

failed_build: the last of six components fails, <name>.failed.SLDPRT keeps the other five, create(resume=true) builds
only the corrected one and the kept file goes.
record: a part whose record is version 2 is read, edited and carries version 3 afterwards, also after a reopen.
edit_checks: a sketch shown by hand is hidden again; a curve changed by hand and saved stops the next edit; three forced
rebuilds keep the revision.
mesh_check: two pockets that touch along an edge are named right after create, in an edit and in the tessellation of
an assembly.

    python tests/live_records.py --output outputs/<new folder> [--only failed_build,record,edit_checks,mesh_check]
"""
import json
import sys
from pathlib import Path

from live_common import call, expert, python, run
from live_tree_edits import BOX, READ, close, opened, shape

HEADER = """import json
from solidworks_mcp.automation.shape_parametric import property_manager, read_record
manager = property_manager(sw.ActiveDoc)
header = json.loads(manager.Get6('ShapeProgramRecord', False)[1])
names = [str(n) for n in (manager.GetNames() or []) if str(n).startswith('ShapeProgramData')]
print(json.dumps({'version': header['version'], 'chunks': header['chunks'], 'properties': len(names),
                  'components': sorted(read_record(sw.ActiveDoc, use_cache=False)['native']['components'])}))
"""
# The record of the active part written again the way 6.46.0rc67 did.
AS_VERSION_2 = """import base64, hashlib, json, zlib
from solidworks_mcp import record_codec
from solidworks_mcp.automation.shape_parametric import property_manager, read_record, stored_chunks
doc = sw.ActiveDoc
raw = record_codec.dumps(read_record(doc, use_cache=False)).encode()
text = base64.b64encode(zlib.compress(raw)).decode()
manager = property_manager(doc)
for i in range(stored_chunks(manager)):
    manager.Delete2(f'ShapeProgramData{i:03d}')
chunks = [text[i:i + 1000] for i in range(0, len(text), 1000)]
for i, chunk in enumerate(chunks):
    manager.Add3(f'ShapeProgramData{i:03d}', 30, chunk, 2)
manager.Add3('ShapeProgramRecord', 30, json.dumps({'version': 2, 'chunks': len(chunks),
             'sha256': hashlib.sha256(raw).hexdigest()}), 2)
print(json.dumps(len(chunks)))
"""


async def context(part, detail='revision'):
    answer, _, text = await call('get_model_context', {'document_path': str(part), 'detail': detail}, True)
    assert answer.get('success'), text[:600]
    return answer['data']


SIX = BOX + """box('Base', 40, 10, 40)
box('PostA', 6, 20, 6, -10, 12, 0)
box('PostB', 6, 20, 6, 10, 12, 0)
model.combine('Frame', ['Base', 'PostA', 'PostB'])
box('Cap', 30, 4, 10, 0, {height}, 0)
model.combine('All', ['Frame', 'Cap'], expected_bodies=1)
"""


async def failed_build(output, report, save):
    case = report['failed_build'] = {}
    part, kept = output / 'six.SLDPRT', output / 'six.failed.SLDPRT'
    failed, seconds, text = await shape('create', code=SIX.format(height=60), output_path=str(part))
    error = (failed.get('data') or {}).get('error') or {}
    case['error'] = {'code': error.get('code'), 'failed_build': (error.get('details') or {}).get('failed_build'),
                     'actions': error.get('recommended_actions'), 'seconds': seconds,
                     'text': '' if error.get('code') else text[:1500]}
    save()
    case['files'] = sorted(item.name for item in output.glob('six*'))
    case['part_missing'] = not part.exists()
    await opened(kept)
    state = await python(READ)
    case['kept'] = {'tree': state['tree'], 'bodies': state['bodies'], 'errors': state['errors']}
    info = await context(kept, 'summary')
    case['kept_context'] = {'components': info.get('component_count'), 'revision': bool(info.get('revision'))}
    seen, _, text = await call('observe_model', {'document_path': str(kept), 'expected_revision': 'current',
                                                 'directory': str(output / 'kept_views'), 'views': ['front']}, True)
    case['observed'] = seen.get('success') or text[:600]
    looked, _, text = await call('inspect_model', {'document_path': str(kept), 'expected_revision': 'current',
                                                   'components': ['Frame', 'Cap']}, True)
    case['inspected'] = looked.get('success') or text[:600]
    save()
    made, seconds, text = await shape('create', code=SIX.format(height=24), output_path=str(part), resume=True)
    data = made.get('data') or {}
    case['resume'] = {'success': made.get('success'), 'seconds': seconds, 'resumed': data.get('resumed'),
                      **({} if made.get('success') else {'text': text[:2000]})}
    save()
    if not made.get('success'):
        return False
    after = await python(READ)
    case['kept_gone'] = not kept.exists() and not kept.with_suffix('.shape.json').exists()
    fresh = output / 'six_fresh.SLDPRT'
    made, _, text = await shape('create', code=SIX.format(height=24), output_path=str(fresh))
    assert made.get('success'), text[:800]
    want = await python(READ)
    case.update(tree=after['tree'], fresh_tree=want['tree'], same_bodies=close(after['bodies'], want['bodies']),
                same_tree=after['tree'] == want['tree'], bodies=after['bodies'])
    # The resumed part is a part like any other: it is edited and reopened.
    edited, _, text = await shape('edit', document_path=str(part), patch=[{'old': '30, 4, 10', 'new': '30, 5, 10'}],
                                  expected_revision=(await context(part))['revision'])
    case['edited_later'] = edited.get('success') or text[:1200]
    built = (case['resume']['resumed'] or {})
    ok = (case['error']['code'] is not None and case['part_missing'] and 'six.failed.SLDPRT' in case['files'] and
          case['error']['failed_build']['components_built'] == 5 and case['observed'] is True and
          case['inspected'] is True and case['kept_gone'] and case['same_bodies'] and case['same_tree'] and
          built.get('kept_components') == 4 and built.get('updated_components') == ['Cap'] and
          built.get('built_components') == ['All'] and case['edited_later'] is True)
    print('failed_build', 'ok' if ok else 'FAILED', case['error'].get('failed_build'), case['resume'], flush=True)
    save()
    return ok


async def record(output, report, save):
    case = report['record'] = {}
    part = output / 'record.SLDPRT'
    code = BOX + "box('Base', 40, 10, 40)\n" + ''.join(
        f"model.tube('Rod{i}', [({i} * 3 - 18, 5, 0), ({i} * 3 - 18, 20, {i % 3})], 1)\n" for i in range(12))
    made, _, text = await shape('create', code=code, output_path=str(part))
    assert made.get('success'), text[:800]
    case['created'] = await python(HEADER)
    case['version_2_chunks'] = await python(AS_VERSION_2)
    await expert('save_document', {'document_path': str(part)}, quiet=True)
    await expert('close_document', {'document_path': str(part)}, quiet=True)
    await opened(part)
    case['old'] = await python(HEADER)
    edited, _, text = await shape('edit', document_path=str(part), patch=[{'old': "'Base', 40, 10, 40", 'new':
                                                                          "'Base', 40, 12, 40"}],
                                  expected_revision=(await context(part))['revision'])
    case['edit'] = edited.get('success') or text[:1200]
    case['new'] = await python(HEADER)
    await expert('close_document', {'document_path': str(part)}, quiet=True)
    await opened(part)
    case['reopened'] = await python(HEADER)
    context_after = await context(part)
    sidecar = json.loads(part.with_suffix('.shape.json').read_text(encoding='utf-8'))
    case['revision_in_sidecar'] = sidecar.get('observed', {}).get('revision') == context_after['revision']
    ok = (case['old']['version'] == 2 and case['edit'] is True and case['new']['version'] == 3 and
          case['new']['chunks'] == case['new']['properties'] and case['reopened'] == case['new'] and
          case['revision_in_sidecar'])
    print('record', 'ok' if ok else 'FAILED', {k: case[k] for k in ('old', 'new', 'revision_in_sidecar')}, flush=True)
    save()
    return ok


SHOW = """import json
from solidworks_mcp import server
from solidworks_mcp.automation.com_utils import com_get
doc = sw.ActiveDoc
feature = server.sw_automation._find_feature(doc, %r)
doc.ClearSelection2(True)
feature.Select2(False, 0)
com_get(doc, 'UnblankSketch')
doc.ClearSelection2(True)
print(json.dumps(int(com_get(feature, 'Visible'))))
"""
VISIBLE = """import json
from solidworks_mcp import server
from solidworks_mcp.automation.com_utils import com_get
print(json.dumps(int(com_get(server.sw_automation._find_feature(sw.ActiveDoc, %r), 'Visible'))))
"""
BEND = """import json
from solidworks_mcp import server
from solidworks_mcp.automation.com_utils import com_get, typed
from solidworks_mcp.automation.shape_parametric import read_record, restore
doc = sw.ActiveDoc
curve = read_record(doc)['native']['curves'][0]
spline = typed(restore(doc, curve['persistent_id']), 'ISketchSpline')
old = spline.GetEquationParameters2()
x, y, z = list(old[1:4])
ok = spline.SetEquationParameters2(x, y + ' + 0.0004', z, *curve['range'], False, 0, 0, 0, True, True)
doc.ForceRebuild3(False)
print(json.dumps([bool(ok), curve['sketch']]))
"""
REBUILD = """import json
for _ in range(3):
    sw.ActiveDoc.ForceRebuild3(False)
print(json.dumps(True))
"""


async def edit_checks(output, report, save):
    case = report['edit_checks'] = {}
    part = output / 'checks.SLDPRT'
    code = BOX + ("model.sectioned_solid('Vase', [(0, 20, 14), (12, 16, 11), (24, 10, 7)])\n"
                  "box('Block', 20, 10, 10, 60)\nbox('Last', 10, 10, 10, 90)\n")
    made, _, text = await shape('create', code=code, output_path=str(part))
    assert made.get('success'), text[:800]
    record_of_part = json.loads(part.with_suffix('.shape.json').read_text(encoding='utf-8'))
    sketch = record_of_part['native']['ownership']['Block']['support'][0]
    before = (await context(part))['revision']
    await python(REBUILD)
    case['revision_kept'] = (await context(part))['revision'] == before
    case['shown'] = await python(SHOW % sketch)
    await expert('save_document', {'document_path': str(part)}, quiet=True)
    # Helpers are hidden by a create and by an edit that builds something, as before.
    edited, _, text = await shape('edit', document_path=str(part), patch=[{'old': "box('Last', 10, 10, 10, 90)", 'new':
                                  "box('Last', 10, 14, 10, 90)\nbox('Extra', 10, 10, 10, 150)"}],
                                  expected_revision=(await context(part))['revision'])
    case['edit'] = edited.get('success') or text[:1200]
    case['hidden_again'] = await python(VISIBLE % sketch)
    save()
    # A curve bent by hand: the revision given by the last answer is stale, and with the new one the whole tree is
    # compared (the file is not the one the last commit wrote), so the edit stops.
    old_revision = edited['data']['revision']
    case['bent'] = await python(BEND)
    await expert('save_document', {'document_path': str(part)}, quiet=True)
    stale, _, text = await shape('edit', document_path=str(part), patch=[{'old': "'Last', 10, 14, 10", 'new':
                                                                         "'Last', 10, 16, 10; model.tube('T', [(0, 60, 0), (0, 70, 0)], 2)"}],
                                 expected_revision=old_revision)
    case['stale'] = ((stale.get('data') or {}).get('error') or {}).get('code') or text[:300]
    stopped, _, text = await shape('edit', document_path=str(part), patch=[{'old': "box('Last', 10, 14, 10, 90)", 'new':
                                   "box('Last', 10, 14, 10, 90)\nbox('More', 10, 10, 10, 120)"}],
                                   expected_revision=(await context(part))['revision'])
    case['stopped'] = ((stopped.get('data') or {}).get('error') or {}).get('code') or text[:300]
    # Such a part is delivered as it stands, and the answer names the curve.
    delivered, case['export_sec'], text = await call('export_model', {
        'document_path': str(part), 'expected_revision': (await context(part))['revision'],
        'directory': str(output / 'changed'), 'step': False, 'print': False}, True)
    case['delivered'] = [item for item in (delivered.get('data') or {}).get('warnings') or []
                         if item['code'] == 'PART_CHANGED_BY_HAND'] or text[:600]
    ok = (case['revision_kept'] and case['shown'] == 2 and case['edit'] is True and case['hidden_again'] == 1 and
          'STALE_REVISION' in case['stale'] and case['stopped'] == 'NATIVE_MAPPING_STALE' and
          isinstance(case['delivered'], list) and case['delivered'][0].get('curves') == ['Vase_Section1'] and
          not set(case['delivered'][0]) & {'added', 'removed', 'lost', 'parameters'})
    print('edit_checks', 'ok' if ok else 'FAILED', case, flush=True)
    save()
    return ok


POCKETS = BOX + """box('Block', 40, 40, 10)
box('Slot', 10, 10, 6, -5, -5, 5)
box('Pocket', 10, 10, 6, {at}, {at}, 5)
model.combine('Body', ['Block', 'Slot', 'Pocket'], operation='difference')
"""


async def mesh_check(output, report, save):
    case = report['mesh_check'] = {}
    part = output / 'pockets.SLDPRT'
    made, _, text = await shape('create', code=POCKETS.format(at=5.0002), output_path=str(part))
    if not made.get('success'):
        # SolidWorks may refuse the exact touch natively: the answer must still name the two cutters.
        case['create'] = text[:2000]
        save()
        return False
    data = made['data']
    case['create'] = {'warnings': data['warnings'], 'mesh_check': data.get('mesh_check'),
                      'timings_ms': data.get('timings_ms')}
    codes = {w['code'] for w in data['warnings']}
    mesh = next((w for w in data['warnings'] if w['code'] == 'MESH_NOT_MANIFOLD'), None)
    save()
    edited, _, text = await shape('edit', document_path=str(part), patch=[{'old': '5.0002, 5.0002, 5', 'new':
                                                                          '5.5, 5.5, 5'}],
                                  expected_revision=data['revision'])
    case['edit'] = {'success': edited.get('success'), 'warnings': (edited.get('data') or {}).get('warnings'),
                    'mesh_check': (edited.get('data') or {}).get('mesh_check')}
    apart = {w['code'] for w in case['edit']['warnings'] or []}
    bad = output / 'bad.SLDPRT'
    made, _, text = await shape('create', code=POCKETS.format(at=5.0002), output_path=str(bad), validation='fast')
    case['fast'] = {'success': made.get('success'), 'mesh_check': (made.get('data') or {}).get('mesh_check')}
    assembly = ("asm = assembly('Two')\nasm.part('Good', 'pockets.SLDPRT', at=(0, 0, 0), fixed=True)\n"
                "asm.part('Bad', 'bad.SLDPRT', at=(100, 0, 0), fixed=True)\n")
    built, _, text = await shape('create', code=assembly, output_path=str(output / 'two.SLDASM'))
    assert built.get('success'), text[:1200]
    looked, _, text = await call('inspect_model', {'document_path': str(output / 'two.SLDASM'), 'expected_revision':
                                                   'current', 'precision': 'tessellation'}, True)
    case['assembly'] = (looked.get('data') or {}).get('tessellation') or text[:1500]
    save()
    named = json.dumps(mesh or {})
    ok = ('MESH_NOT_MANIFOLD' in codes and 'Slot' in named and 'Pocket' in named and
          bool(codes & {'CUTTERS_NEARLY_TOUCH', 'CUTTERS_TOUCH_ALONG_EDGE'}) and
          edited.get('success') and 'MESH_NOT_MANIFOLD' not in apart and not case['fast']['mesh_check'])
    print('mesh_check', 'ok' if ok else 'FAILED', named[:600], str(case['assembly'])[:900], flush=True)
    return ok


async def main(output, report, save):
    known = {'failed_build': failed_build, 'record': record, 'edit_checks': edit_checks, 'mesh_check': mesh_check}
    results = {}
    for name in ONLY or list(known):
        try:
            results[name] = await known[name](output, report, save)
        except Exception as exc:
            results[name] = False
            report[name + '_exception'] = f'{type(exc).__name__}: {exc}'[:2000]
            print(name, 'EXCEPTION', type(exc).__name__, str(exc)[:1500], flush=True)
    report['results'] = results
    report['status'] = 'PASSED' if all(results.values()) else 'FAILED'
    print(json.dumps(results), flush=True)


ONLY = []
if __name__ == '__main__':
    if '--only' in sys.argv:
        place = sys.argv.index('--only')
        ONLY = sys.argv[place + 1].split(',')
        del sys.argv[place:place + 2]
    Path('outputs').mkdir(exist_ok=True)
    run(main, __doc__)
