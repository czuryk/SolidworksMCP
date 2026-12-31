"""Live test of arranged pictures (27.12.2026): components hidden, moved, cut, named and coloured in the pictures only,
and two models with one camera. After every call the assembly has nothing to save and the revision it had.

    python tests/live_pictures.py --output outputs/<new folder> [--only arranged,compared,driven,part]
"""
import sys
from pathlib import Path

from PIL import Image, ImageStat

from live_common import call, python, run
from live_document_state import script
from live_positions import DIRTY, block, part

BOX = """model.prism('Box', [(-40, -30), (40, -30), (40, 30), (-40, 30)], 40, center=(0, 0, 20))
model.prism('Room', [(-36, -26), (36, -26), (36, 26), (-36, 26)], 40, center=(0, 0, 24))
model.combine('Case', ['Box', 'Room'], operation='difference')
model.port('hinge', (0, 30, 40), (1, 0, 0))
"""
LID = """model.prism('Plate', [(-40, -60), (40, -60), (40, 0), (-40, 0)], 4, center=(0, 0, 2))
model.port('hinge', (0, 0, 0), (1, 0, 0))
"""
CORE = "model.prism('Core', [(-10, -10), (10, -10), (10, 10), (-10, 10)], 20, center=(0, 0, 10))\n"
PEG = "model.prism('Peg', [(-5, -5), (5, -5), (5, 5), (-5, 5)], 20, center=(0, 0, 10))\n"

CODE = ("asm = assembly('Case')\n" + part('case', BOX, 'PIC_Case.SLDPRT', fixed=True) +
        part('lid', LID, 'PIC_Lid.SLDPRT', at=(0, 30, 40)) +
        part('core', CORE, 'PIC_Core.SLDPRT', at=(0, 0, 4), fixed=True) +
        part('peg', PEG, 'PIC_Peg.SLDPRT', at=(25, 10, 4), fixed=True) + """
asm.mate.concentric(lid.port('hinge'), case.port('hinge'))
asm.mate.coincident(lid.plane('Right'), case.plane('Right'))
asm.joint('open', lid, case.port('hinge'), kind='turn')
asm.pose('opened', {'open': -100})
""")


def shown(path, box):
    """The mean colour of a window of a picture, as shares of its size."""
    with Image.open(path) as image:
        image = image.convert('RGB')
        w, h = image.size
        crop = image.crop((int(box[0] * w), int(box[1] * h), int(box[2] * w), int(box[3] * h)))
        return [round(value, 1) for value in ImageStat.Stat(crop).mean]


async def observed(document, folder, **options):
    answer, seconds, text = await call('observe_model', {'document_path': str(document), 'directory': str(folder), **options},
                                       True)
    assert answer.get('success'), text[:3000]
    data = answer['data']
    print(f"   {Path(folder).name}: {seconds:.1f} s, {[Path(image['path']).name for image in data['images']]}")
    return data


async def untouched(document, revision, what):
    dirty = await script(DIRTY, document, path=str(document))
    context, _, text = await call('get_model_context', {'document_path': str(document), 'detail': 'revision'}, True)
    assert context.get('success'), text[:2000]
    now = context['data']['revision']
    assert dirty is False, f'{what}: the assembly has unsaved changes'
    assert now == revision, f'{what}: another revision'


async def arranged(output, report, save):
    path = output / 'PIC_Case.SLDASM'
    built, _, text = await call('execute_model_code', {'mode': 'create', 'code': CODE, 'output_path': str(path)}, True)
    assert built.get('success'), text[:4000]
    context, _, _ = await call('get_model_context', {'document_path': str(path), 'detail': 'revision'}, True)
    revision = context['data']['revision']
    plain = await observed(path, output / 'plain', views=['front', 'isometric'])
    assert plain['revision'] == revision, plain['revision']
    result = report['arranged'] = {}
    # The lid hidden: the core inside is seen.
    hidden = await observed(path, output / 'hidden', views=['front'], hide=['lid'], labels={'*': ''})
    await untouched(path, revision, 'hide')
    labels = {item['component']: item for item in hidden['images'][0]['labels']}
    result['hidden'] = {'labels': sorted(item['text'] for item in labels.values()), 'arranged': hidden['arranged']}
    assert result['hidden']['labels'] == ['case', 'core', 'peg'], labels
    mapping = hidden['images'][0]['mapping']
    for component, point in (('core', (0, 0)), ('peg', (25, 10))):
        name = next(name for name in labels if labels[name]['text'] == component)
        x = mapping['centre_px'][0] + mapping['px_per_mm'] * (point[0] - mapping['centre_mm'][0])
        y = mapping['centre_px'][1] - mapping['px_per_mm'] * (point[1] - mapping['centre_mm'][1])
        off = [abs(x - labels[name]['at_px'][0]), abs(y - labels[name]['at_px'][1])]
        assert max(off) < 12, (component, off, labels[name])
    # Moved apart, in a pose, cut.
    exploded = await observed(path, output / 'exploded', views=['isometric'], explode={'lid': [0, 0, 60]}, labels={
        'lid': 'Κάλυμμα', 'core': 'Πυρήνας', 'case': 'Κέλυφος'})
    await untouched(path, revision, 'explode')
    assert exploded['bbox_mm']['max'][2] > 103, exploded['bbox_mm']
    posed = await observed(path, output / 'posed', views=['right', 'isometric'], pose={'name': 'opened'})
    await untouched(path, revision, 'pose')
    result['posed'] = {'bbox': posed['bbox_mm'], 'arranged': posed['arranged']}
    cut = await observed(path, output / 'cut', views=['right', 'isometric'], section={'axis': 'X', 'offset_mm': 0},
                         labels={'*': ''})
    await untouched(path, revision, 'section')
    result['cut'] = [image.get('section') for image in cut['images']]
    assert result['cut'][0]['removed'] == '+', result['cut']
    # Everything at once, and the camera of a component where it is shown.
    both = await observed(path, output / 'both', views=['isometric'], hide=['peg'], pose={'open': -60},
                          section={'axis': 'Y', 'offset_mm': 0}, cameras=[
                              {'name': 'lid', 'direction': [0, -1, -1], 'fit': ['lid']}])
    await untouched(path, revision, 'all at once')
    result['both'] = [image.get('frame_box_mm') for image in both['images']]
    # Coloured from the tessellation.
    coloured = await observed(path, output / 'coloured', views=['isometric'], color_by='body', section={'axis': 'X',
                                                                                                       'offset_mm': 0})
    drawn = [image for image in coloured['images'] if image['view'].startswith('components')]
    result['coloured'] = sorted(item['text'] for item in drawn[0]['labels'])
    # The peg stands behind the walls of the isometric view: named in the front view, not visible in the other one.
    marked = await observed(path, output / 'marked', views=['front', 'isometric'], highlight=['peg'], hide=['lid'])
    drawn = {image['view']: image for image in marked['images'] if image['view'].startswith('highlight')}
    result['marked'] = [item['text'] for item in drawn['highlight_front']['labels']]
    assert result['marked'] == ['peg'], drawn
    assert drawn['highlight_isometric'].get('labels_not_visible') == ['PIC_Peg-1'], drawn
    await untouched(path, revision, 'colours')
    # Glass that has to be seen as a solid: the only option that touches an appearance.
    glass = await script(GLASS, path, path=str(path))
    context, _, _ = await call('get_model_context', {'document_path': str(path), 'detail': 'revision'}, True)
    revision = context['data']['revision']
    clear = await observed(path, output / 'clear', views=['front'])
    solid = await observed(path, output / 'solid', views=['front'], opaque=['lid'])
    await untouched(path, revision, 'opaque')
    result['opaque'] = {'before': glass, 'clear': shown(clear['images'][0]['path'], (.45, .45, .55, .55)),
                        'solid': shown(solid['images'][0]['path'], (.45, .45, .55, .55)), 'arranged': solid['arranged']}
    after = await script(LOOK, path, path=str(path))
    result['opaque']['after'] = after
    assert after == glass, (glass, after)
    return True


GLASS = """import json
from solidworks_mcp.automation.com_utils import typed, array_r8
from solidworks_mcp.automation.assembly_reading import components
doc = sw.GetOpenDocumentByName(ARGS['path'])
item = next(typed(c, 'IComponent2') for c in components(automation, doc) if str(typed(c, 'IComponent2').Name2).startswith('PIC_Lid'))
item.SetMaterialPropertyValues2(array_r8([0.2, 0.4, 0.9, 1., 1., .5, .4, .75, 0.]), 1, None)
typed(doc, 'IModelDoc2').Save3(1, 0, 0)
print(json.dumps([round(v, 3) for v in item.GetMaterialPropertyValues2(1, None)]))
"""
LOOK = GLASS.replace("item.SetMaterialPropertyValues2(array_r8([0.2, 0.4, 0.9, 1., 1., .5, .4, .75, 0.]), 1, None)\n", '').replace(
    "typed(doc, 'IModelDoc2').Save3(1, 0, 0)\n", '')


async def compared(output, report, save):
    first, second = output / 'PIC_One.SLDPRT', output / 'PIC_Two.SLDPRT'
    small, large = block(0, 0, 0, 20, 20, 10, name='Body'), block(0, 0, 0, 50, 20, 10, name='Body')
    for path, code in ((first, small), (second, large)):
        built, _, text = await call('execute_model_code', {'mode': 'create', 'code': code, 'output_path': str(path)}, True)
        assert built.get('success'), text[:3000]
    result = report['compared'] = {}
    data = await observed(first, output / 'pair', views=['front'], compare_with=str(second), flat=True)
    result['pair'] = {'file': data['images'][0]['path'], 'compared': data['compared'], 'size': data['images'][0]['size_px']}
    assert Path(data['images'][0]['path']).name == 'front.png'
    # The mapping holds for the left side, and the right one has the same scale.
    frame = data['images'][0]
    with Image.open(frame['path']) as image:
        image = image.convert('RGB')
        scale, (cx, cy), (x0, y0, _) = frame['mapping']['px_per_mm'], frame['mapping']['centre_px'], frame['mapping']['centre_mm']
        shift = frame['right_side']['offset_px'][0]
        for x, left, right in ((10, True, True), (35, False, True), (56, False, False)):
            at = int(cx + scale * (x - x0)), int(cy - scale * (10 - y0))
            for side, there in ((0, left), (shift, right)):
                # The background is a gradient: against the pixel just above the model.
                background = image.getpixel((at[0] + side, int(cy - scale * (24 - y0))))
                pixel = image.getpixel((at[0] + side, at[1]))
                assert (sum(abs(a - b) for a, b in zip(pixel, background)) > 45) == there, (x, side, pixel, background)
    # Against the program that would be built, and against what the last edit replaced.
    program = output / 'larger.py'
    program.write_text(large, encoding='utf-8')
    data = await observed(first, output / 'program', views=['front', 'isometric'], compare_with=str(program))
    result['program'] = data['compared']
    context, _, _ = await call('get_model_context', {'document_path': str(first), 'detail': 'revision'}, True)
    edited, _, text = await call('execute_model_code', {'mode': 'edit', 'document_path': str(first), 'code': large,
                                                        'expected_revision': context['data']['revision']}, True)
    assert edited.get('success'), text[:3000]
    data = await observed(first, output / 'before', views=['front'], compare_with='previous')
    result['previous'] = data['compared']
    assert abs(data['compared']['bbox_mm']['max'][0] - 20) < .1, data['compared']
    open_now = await python("""import json
from solidworks_mcp.automation.com_utils import com_get
print(json.dumps([str(com_get(doc, 'GetPathName') or '') for doc in com_get(sw, 'GetDocuments') or ()]))
""")
    assert not any('sw-compare-' in name for name in open_now), open_now
    return True


async def driven(output, report, save):
    """A four-bar linkage moved by its angle mate for a picture, put back, and left at a value."""
    from live_positions import four_bar
    from live_common import expert
    path = output / 'Linkage.SLDASM'
    built, _, text = await call('execute_model_code', {'mode': 'create', 'code': four_bar(''), 'output_path': str(path)}, True)
    assert built.get('success'), text[:3000]
    context, _, _ = await call('get_model_context', {'document_path': str(path), 'detail': 'revision'}, True)
    revision = context['data']['revision']
    case = report['driven'] = {}

    async def drive(**options):
        answer, seconds, text = await expert('drive_mate', {'document_path': str(path), 'mate': 'swing', **options}, True)
        return answer, seconds, text
    answer, case['seconds'], text = await drive(values=[60, 90, 120], views=['front', 'isometric'],
                                                directory=str(output / 'drive'), hide=['peg'])
    assert answer.get('success'), text[:3000]
    data = case['answer'] = answer['data']
    save()
    crank = [next((item for item in row['moved'] if item['component'] == 'crank'), None) for row in data['positions']]
    assert crank[0] is None and abs(crank[1]['deg'] - 30) < .01 and abs(crank[2]['deg'] - 60) < .01, crank
    assert data['complete'] and not data['unsaved'] and data['revision'] == revision, data
    assert len(data['frames']) == 6 and all(Path(item['path']).is_file() for item in data['frames'])
    assert Path(data['images'][0]['path']).is_file()
    await untouched(path, revision, 'drive_mate')
    for options, code in (({'values': [200]}, 'OUT_OF_RANGE'), ({'values': [60], 'mate': 'no such'}, 'MATE_NOT_FOUND'),
                          ({'values': []}, 'INVALID_ARGUMENT')):
        refused, _, _ = await drive(**options)
        assert refused.get('error_name') == code, (options, refused)
    kept, _, text = await drive(values=[100], keep=True)
    case['kept'] = kept['data']
    assert kept['data']['stands_at'] == 100 and kept['data']['unsaved'], text[:2000]
    back, _, text = await drive(values=[60], keep=True)
    assert back.get('success'), text[:2000]
    return True


async def section_of_a_part(output, report, save):
    path = output / 'PIC_Box.SLDPRT'
    built, _, text = await call('execute_model_code', {'mode': 'create', 'code': BOX, 'output_path': str(path)}, True)
    assert built.get('success'), text[:3000]
    data = await observed(path, output / 'part_cut', views=['right', 'isometric'], section={'axis': 'X', 'offset_mm': 0})
    refused, _, _ = await call('observe_model', {'document_path': str(path), 'hide': ['Box']}, True)
    assert refused['data']['error']['code'] == 'ASSEMBLY_REQUIRED', refused
    assert await script(DIRTY, path, path=str(path)) is False
    report['part'] = {'sections': [image['section'] for image in data['images']]}
    return True


CASES = {'arranged': arranged, 'compared': compared, 'driven': driven, 'part': section_of_a_part}


async def main(output, report, save):
    outcome = {}
    for name in [name for name in CASES if not ONLY or name in ONLY]:
        folder = output / name
        folder.mkdir()
        try:
            outcome[name] = bool(await CASES[name](folder, report, save))
        except AssertionError as exc:
            outcome[name] = False
            report[f'{name}_error'] = str(exc)
            print('   ', str(exc)[:1500], flush=True)
        print(name, 'PASSED' if outcome[name] else 'FAILED', flush=True)
        save()
    report['outcome'] = outcome
    report['status'] = 'PASSED' if all(outcome.values()) else 'FAILED'


if __name__ == '__main__':
    ONLY = []
    if '--only' in sys.argv:
        index = sys.argv.index('--only')
        ONLY = sys.argv[index + 1].split(',')
        del sys.argv[index:index + 2]
    run(main, __doc__)
