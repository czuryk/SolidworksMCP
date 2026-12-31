"""Live test of the colour of whole parts (28.12.2026).

program: model.part_color paints a new part; an edit that changes only the colour rebuilds nothing and keeps the
revision; a create with replace=true keeps the colour set_part_color gave.
assembly: three parts of one colour, a fourth with colours of its own; one component is shown 75 % transparent by the
assembly, another in red. set_part_color paints the three and the transparent component, saves, and nothing else
changes: the shapes, the revisions, the records (analyze with patch); the picture shows the new colour.
closed: parts by path, closed before and after.

    python tests/live_part_color.py --output outputs/<new folder> [--only program,assembly,closed]
"""
import sys
import traceback

from live_common import call, expert, run
from live_document_state import script
from live_history import make, revision

BLOCK = "model.prism('{0}_Body', [({1}, 0), ({2}, 0), ({2}, 20), ({1}, 20)], 10)\n"
OWN = "model.appearance('D_Body', '#2040a0')\n"
SHOW = """asm = assembly('Show')
a1 = asm.part('A1', 'PC_A.SLDPRT', fixed=True)
a2 = asm.part('A2', 'PC_A.SLDPRT', at=(0, 30, 0), fixed=True)
b = asm.part('B', 'PC_B.SLDPRT', fixed=True)
c = asm.part('C', 'PC_C.SLDPRT', fixed=True)
d = asm.part('D', 'PC_D.SLDPRT', fixed=True)
asm.check.no_interference()
"""
WHITE, BROWN = '#e4e4e4', '#7d6556'
LOOK = """import json
from solidworks_mcp.automation.com_utils import array_r8, com_get, typed
doc = typed(sw.ActiveDoc, 'IModelDoc2')
extension = typed(doc.Extension, 'IModelDocExtension')
done = []
for name, colour, clear in ARGS['looks']:
    material = typed(extension.CreateRenderMaterial(
        r'C:\\Program Files\\SOLIDWORKS Corp\\SOLIDWORKS\\data\\graphics\\Materials\\plastic\\low gloss\\white low gloss plastic.p2m'),
        'IRenderMaterial')
    item = typed(component(name), 'IComponent2')
    material.AddEntity(item)
    material.Transparency = clear
    answer = extension.AddDisplayStateSpecificRenderMaterial(material, 1, None, 0, 0)
    item.SetMaterialPropertyValues2(array_r8([(int(colour[i:i + 2], 16) + .25) / 255. for i in (1, 3, 5)] +
                                             [1., 1., .5, .4, clear, 0.]), 1, None)
    done.append([name, bool(answer[0] if isinstance(answer, tuple) else answer)])
doc.GraphicsRedraw2()
doc.SetSaveFlag()
print(json.dumps(done))
"""


def redder(colour):
    return int(colour[1:3], 16) > 2 * int(colour[3:5], 16)


async def paint(**arguments):
    answer, seconds, text = await expert('set_part_color', arguments, True)
    assert answer.get('success'), text[:2500]
    return {'seconds': seconds, 'message': answer.get('message'), **answer['data']}


async def context(path):
    answer, _, text = await call('get_model_context', {'document_path': str(path)}, True)
    assert answer.get('success'), text[:800]
    return answer['data']


async def pixels(path, folder, places):
    """{name: '#rrggbb'} at places (x, y) mm of the front view of a document."""
    from PIL import Image
    seen, _, text = await call('observe_model', {'document_path': str(path), 'directory': str(folder), 'views': ['front'],
                                                 'display': 'shaded', 'width': 900, 'expected_revision': 'current',
                                                 'return_images': 'paths'}, True)
    assert seen.get('success'), text[:1500]
    frame = seen['data']['images'][0]
    picture, mapping, found = Image.open(frame['path']).convert('RGB'), frame['mapping'], {}
    scale, (cx, cy), (x0, y0, _) = mapping['px_per_mm'], mapping['centre_px'], mapping['centre_mm']
    for name, (x, y) in places.items():
        found[name] = '#%02x%02x%02x' % picture.getpixel((int(cx + scale * (x - x0)), int(cy - scale * (y - y0))))
    return found


async def program(output, report, save):
    case = report['program'] = {}
    path, body = output / 'PC_One.SLDPRT', BLOCK.format('One', 0, 20)
    made, _, text = await make(path, body + "model.part_color('#e4e4e4', look='matte')\n")
    assert made.get('success'), text[:2000]
    case['made'] = {'answer': made['data'].get('part_color'), 'context': (await context(path)).get('part_color')}
    before = await revision(path)
    edited, case['edit_sec'], text = await call('execute_model_code', {
        'mode': 'edit', 'document_path': str(path), 'expected_revision': before, 'observe': False,
        'patch': [{'old': "'#e4e4e4', look='matte'", 'new': "(125, 101, 86), transparency=0.25"}]}, True)
    assert edited.get('success'), text[:2000]
    case['edited'] = {'answer': edited['data'].get('part_color'), 'context': (await context(path)).get('part_color'),
                      **{key: edited['data'].get(key) for key in ('rebuilt_components', 'updated_components',
                                                                  'edit_strategy')},
                      'same_shape': edited['data']['bodies']}
    save()
    case['painted'] = await paint(rgb='#204060', transparency=0, parts=[str(path)])
    replaced, _, text = await make(path, BLOCK.format('One', 0, 25), replace=True)
    assert replaced.get('success'), text[:2000]
    case['replaced'] = {'answer': replaced['data'].get('part_color'), 'context': (await context(path)).get('part_color'),
                        'parked': (replaced['data'].get('replaced') or {}).get('part_color', 'left out')}
    case['passed'] = (case['made']['context'] == {'rgb': WHITE} and case['made']['answer'] == {'rgb': WHITE} and
                      case['edited']['context'] == {'rgb': BROWN, 'transparency': .25} and
                      not case['edited']['rebuilt_components'] and
                      [item['code'] for item in case['painted']['warnings']] == ['PROGRAM_PART_COLOR'] and
                      case['replaced']['context'] == {'rgb': '#204060'} and
                      case['replaced']['answer'] == {'rgb': '#204060', 'from': 'replaced_part'})


async def built(output):
    show = output / 'show.SLDASM'
    if not show.exists():
        for name, left, more in (('A', 0, ''), ('B', 30, ''), ('C', 60, ''), ('D', 90, OWN)):
            answer, _, text = await make(output / f'PC_{name}.SLDPRT', BLOCK.format(name, left, left + 20) + more)
            assert answer.get('success'), text[:1500]
        answer, _, text = await make(show, SHOW)
        assert answer.get('success'), text[:1500]
    return show


async def assembly(output, report, save):
    case = report['assembly'] = {}
    show = await built(output)
    parts = {name: output / f'PC_{name}.SLDPRT' for name in 'ABCD'}
    # The start: all parts white, B as the user's roof (75 % transparent), A2 red.
    case['white'] = await paint(rgb=WHITE, look='matte', assembly=str(show))
    case['looks'] = await script(LOOK, show, looks=[['PC_B-1', WHITE, .75], ['PC_A-2', '#c02020', 0.]])
    saved, _, text = await expert('save_document', {'document_path': str(show)}, True)
    assert saved.get('success'), text[:800]
    places = {'A1': (10, 10), 'A2': (10, 40), 'B': (40, 10), 'C': (70, 10), 'D': (100, 10)}
    case['seen_before'] = await pixels(show, output / 'before', places)
    save()
    revisions = {name: await revision(path) for name, path in {**parts, 'show': show}.items()}
    case['read'] = await paint(assembly=str(show), dry_run=True)
    case['brown'] = await paint(rgb=BROWN, look='matte', assembly=str(show))
    save()
    case['again'] = await paint(assembly=str(show), dry_run=True)
    case['seen_after'] = await pixels(show, output / 'after', places)
    case['same_revisions'] = {name: await revision(path) == revisions[name] for name, path in
                              {**parts, 'show': show}.items()}
    for path in (show, *parts.values()):
        await expert('close_document', {'document_path': str(path)}, True)
    planned = {}
    for name in 'AC':
        answer, _, text = await call('execute_model_code', {
            'mode': 'analyze', 'document_path': str(parts[name]), 'patch': [{'old': '20)], 10)', 'new': '20)], 12)'}]}, True)
        planned[name] = [answer.get('success'), (answer.get('data') or {}).get('plan', {}).get('rebuild_components') or
                         text[:300]]
    case['planned'] = planned
    case['reopened'] = await paint(assembly=str(show), dry_run=True)
    listed = {tuple(item['components']): item for item in case['reopened']['components']}
    case['passed'] = (
        case['brown']['painted'] == 3 and [item['part'] for item in case['brown']['kept']] == ['PC_D'] and
        listed[('PC_B-1',)]['rgb'] == BROWN and listed[('PC_B-1',)]['transparency'] == .75 and
        listed[('PC_A-2',)]['rgb'] == '#c02020' and all(case['same_revisions'].values()) and
        all(value[0] for value in planned.values()) and not case['brown'].get('unsaved') and
        redder(case['seen_before']['A2']) and case['seen_after']['A2'] == case['seen_before']['A2'] and
        case['seen_after']['B'] != case['seen_before']['B'] and case['seen_after']['A1'] == case['seen_after']['C'] and
        case['reopened']['colours'].get(BROWN) == ['PC_A', 'PC_B', 'PC_C'])


async def closed(output, report, save):
    case = report['closed'] = {}
    await built(output)
    paths = [str(output / f'PC_{name}.SLDPRT') for name in 'ABC']
    for path in (output / 'show.SLDASM', *paths):
        await expert('close_document', {'document_path': str(path)}, True)
    case['painted'] = await paint(rgb=[10, 200, 30], parts=paths)
    listed, _, _ = await expert('list_open_documents', {}, True)
    case['open_after'] = [item.get('path') for item in (listed.get('data') or {}).get('documents') or []]
    case['read'] = await paint(parts=paths, dry_run=True)
    case['passed'] = (case['painted']['painted'] == 3 and case['painted']['saved'] == 3 and
                      case['read']['colours'] == {'#0ac81e': ['PC_A', 'PC_B', 'PC_C']} and
                      not any(str(path) in paths for path in case['open_after']))


CASES = {'program': program, 'assembly': assembly, 'closed': closed}


async def main(output, report, save):
    wanted = [name for name in ONLY.split(',') if name] or list(CASES)
    good = []
    for name in wanted:
        try:
            await CASES[name](output, report, save)
            good.append(bool(report[name].get('passed')))
        except Exception:
            report.setdefault(name, {})['error'] = traceback.format_exc()
            good.append(False)
        print(name, 'PASSED' if good[-1] else 'FAILED', flush=True)
        save()
    report['status'] = 'PASSED' if all(good) else 'FAILED'


if __name__ == '__main__':
    ONLY = ''
    if '--only' in sys.argv:
        at = sys.argv.index('--only')
        ONLY = sys.argv[at + 1]
        del sys.argv[at:at + 2]
    run(main, __doc__)
