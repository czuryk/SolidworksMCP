"""Live test of files of the same name in two folders (28.12.2026; solidworks_mcp/automation/same_name.py).

SolidWorks takes an open document by its file name alone. A project stands beside its copy: every folder here has a
Part.SLDPRT of another size, so the volume of a component tells whose file it shows.

create: an assembly is refused while the part of another folder is open, and nothing is left; the recommended call helps.
open: a good assembly is not opened beside that part, neither by open_document nor by the context.
edit: an edit that rebuilds a part (the assembly is closed meanwhile) and a revert are refused in the same way.
copied: an assembly copied with its folder (parts beside it, in a subfolder, under a subassembly): whose parts it shows, and
that the context names them when they are those of the original.
byhand: an assembly opened in SolidWorks itself beside that part: named, no edit and no export; the recommended calls help.
swap: a component exchanged for a file of the same name goes through replace, two files of one name in one program do not.
active: of two open parts of one name every call works on the one it names.

    python tests/live_same_name.py --output outputs/<new folder> [--only create,open,...]
"""
import json
import shutil
import sys
import traceback

from live_common import call, expert, run

UNIT = "asm = assembly('Unit')\na = asm.part('body', '{file}', fixed=True)\n"
CUBE = "s = model.parameter('s', {size})\nmodel.rounded_prism('Body', s, s, s, 0)\n"

VOLUME = """import json
from solidworks_mcp.automation.com_utils import com_get, typed
if int(com_get(doc, 'GetType')) == 2:
    parts = list((typed(doc, 'IAssemblyDoc') or doc).GetComponents(True) or [])
    found = [body for item in parts for body in bodies_of(com_get(item, 'Name2'), doc=doc)]
else:
    found = list((typed(doc, 'IPartDoc') or doc).GetBodies2(0, True) or [])
print(json.dumps(round(sum(volume(body) for body in found), 1)))
"""


def error(answer):
    return (answer.get('data') or {}).get('error') or {}


def told(answer):
    """The code of a refusal, the documents it wants closed and the calls it recommends."""
    found = error(answer)
    return {'code': found.get('code'), 'close': [item['document_path'] for item in (found.get('details') or {}).get('close') or []],
            'next': [[item['arguments'].get('name') or item['tool'], item['arguments']] for item in
                     found.get('recommended_actions') or []], 'text': str(answer.get('message'))[:400]}


async def create(path, code, **options):
    return (await call('execute_model_code', {'mode': 'create', 'code': code, 'output_path': str(path), 'observe': False,
                                              **options}, True))[0]


async def cube(folder, size):
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / 'Part.SLDPRT'
    made = await create(path, CUBE.format(size=size))
    assert made.get('success'), str(made)[:2000]
    return path


async def close(*paths):
    for path in paths:
        await expert('close_document', {'document_path': str(path)}, True)


async def context(path):
    return (await call('get_model_context', {'document_path': str(path)}, True))[0]


async def volume(path):
    """The volume in mm3 of the solids a document shows (an assembly: of the bodies of its components)."""
    result, _, text = await expert('execute_python', {'code': VOLUME, 'document_path': str(path), 'post': []}, True)
    return json.loads(result['data']['stdout'].strip().splitlines()[-1]) if result.get('success') else text[:600]


async def do(actions):
    """The recommended calls, as written."""
    for name, arguments in actions:
        if name in ('close_document', 'open_document'):
            answer = (await expert(name, arguments['arguments'], True))[0]
            assert answer.get('success'), str(answer)[:1500]


async def case_create(folder, case):
    other = await cube(folder / 'A', 10)
    own = await cube(folder / 'B', 20)
    await close(own)
    unit = folder / 'B' / 'Unit.SLDASM'
    refused = await create(unit, UNIT.format(file='Part.SLDPRT'))
    case['refused'] = told(refused)
    case['left'] = sorted(path.name for path in (folder / 'B').iterdir() if not path.name.startswith('.'))
    await do(case['refused']['next'])
    made = await create(unit, UNIT.format(file='Part.SLDPRT'))
    case['made'], case['volume'] = made.get('success'), await volume(unit)
    await close(unit)
    return (not refused.get('success') and case['refused']['code'] == 'DOCUMENT_NAME_TAKEN' and
            case['refused']['close'] == [str(other)] and case['left'] == ['Part.SLDPRT', 'Part.shape.json'] and
            made.get('success') and case['volume'] == 8000.)


async def case_open(folder, case):
    own = await cube(folder / 'B', 20)
    unit = folder / 'B' / 'Unit.SLDASM'
    assert (await create(unit, UNIT.format(file='Part.SLDPRT'))).get('success')
    await close(unit, own)
    other = await cube(folder / 'A', 10)
    case['open'] = told((await expert('open_document', {'filepath': str(unit)}, True))[0])
    case['context'] = told(await context(unit))
    # The part itself: SolidWorks opens one document of a name.
    case['part'] = told((await expert('open_document', {'filepath': str(own)}, True))[0])
    await do(case['open']['next'])
    case['volume'] = await volume(unit)
    # And the other way round: the assembly holds its part, the other one is opened. Closing means the assembly.
    case['back'] = told((await expert('open_document', {'filepath': str(other)}, True))[0])
    await close(unit)
    return ([case[key]['code'] for key in ('open', 'context', 'part', 'back')] == ['DOCUMENT_NAME_TAKEN'] * 4 and
            case['open']['close'] == [str(other)] and case['back']['close'] == [str(unit)] and case['volume'] == 8000.)


DRIVEN = """asm = assembly('Unit')
size = asm.parameter('size', 20)
a = asm.part_from_program('body', code={code!r}, output_path='Part.SLDPRT', parameters={{'s': size}}, fixed=True)
"""


async def case_edit(folder, case):
    (folder / 'B').mkdir(parents=True)
    unit = folder / 'B' / 'Unit.SLDASM'
    assert (await create(unit, DRIVEN.format(code=CUBE.format(size=20)))).get('success')
    # A new part of that name in another folder: both are in memory now, and the assembly shows its own.
    other = await cube(folder / 'A', 10)
    case['before'] = await volume(unit)

    async def edit(**arguments):
        return (await call('execute_model_code', {'mode': 'edit', 'document_path': str(unit), 'expected_revision': 'current',
                                                  'observe': False, **arguments}, True))[0]
    revision = (await context(unit))['data']['revision']
    refused = await edit(expected_revision=revision, parameters={'size': 22})
    case['refused'] = told(refused)
    case['after_refusal'] = await volume(unit)
    await do(case['refused']['next'])
    edited = await edit(expected_revision=revision, parameters={'size': 22})
    case['edited'], case['volume'] = edited.get('success') or str(edited)[:1500], await volume(unit)
    other = await cube(folder / 'C', 12)
    revision = (await context(unit))['data']['revision']
    back = {'mode': 'revert', 'document_path': str(unit), 'expected_revision': revision}
    case['revert'] = told((await call('execute_model_code', back, True))[0])
    case['kept'] = await volume(unit)
    await close(other)
    reverted = (await call('execute_model_code', back, True))[0]
    case['reverted'], case['at_last'] = reverted.get('success') or str(reverted)[:1500], await volume(unit)
    await close(unit)
    return ((case['refused']['code'], case['revert']['code']) == ('DOCUMENT_NAME_TAKEN',) * 2 and
            (case['before'], case['after_refusal'], case['volume'], case['kept'], case['at_last']) ==
            (8000., 8000., 10648., 10648., 8000.))


async def case_copied(folder, case):
    good = []
    for layout, file in (('beside', 'Part.SLDPRT'), ('subfolder', 'Parts/Part.SLDPRT'), ('nested', 'Parts/Part.SLDPRT')):
        row, base = case.setdefault(layout, {}), folder / layout
        own = await cube((base / 'B' / file).parent, 20)
        unit, inner = base / 'B' / 'Unit.SLDASM', base / 'B' / 'Sub' / 'Inner.SLDASM'
        if layout == 'nested':
            inner.parent.mkdir()
            assert (await create(inner, UNIT.format(file='../' + file).replace("'Unit'", "'Inner'"))).get('success')
            await close(inner, own)
            file_of_unit = 'Sub/Inner.SLDASM'
        else:
            file_of_unit = file
        assert (await create(unit, UNIT.format(file=file_of_unit))).get('success')
        await close(unit, inner, own)
        shutil.copytree(base / 'B', base / 'Copy')
        copy, part = base / 'Copy' / 'Unit.SLDASM', base / 'Copy' / file
        # The part of the copy gets another size, so what the copied assembly shows can be told.
        edited = (await call('execute_model_code', {
            'mode': 'edit', 'document_path': str(part), 'observe': False, 'parameters': {'s': 30},
            'expected_revision': (await context(part))['data']['revision']}, True))[0]
        assert edited.get('success'), str(edited)[:1500]
        await close(part)
        opened = (await expert('open_document', {'filepath': str(copy)}, True))[0]
        row['opened'] = [opened.get('message'), [item['code'] for item in (opened.get('data') or {}).get('warnings') or []]]
        row['warnings'] = [item['code'] for item in (await context(copy))['data'].get('warnings') or []]
        row['shown'] = await volume(copy)
        if row['shown'] != 27000.:
            await close(copy)
            anew = await create(copy, UNIT.format(file=file_of_unit), replace=True)
            row['anew'], row['volume'] = anew.get('success') or str(anew)[:1500], await volume(copy)
            row['warnings_after'] = [item['code'] for item in (await context(copy))['data'].get('warnings') or []]
        await close(copy, base / 'Copy' / 'Sub' / 'Inner.SLDASM', part)
        named = 'COMPONENT_OTHER_FILE' in row['warnings'] and 'COMPONENT_OTHER_FILE' in row['opened'][1]
        good.append(row['shown'] == 27000. and not named or row['shown'] == 8000. and named and row['volume'] == 27000. and
                    'COMPONENT_OTHER_FILE' not in row['warnings_after'])
    return all(good)


BY_HAND = """import pythoncom
from win32com.client import VARIANT
errors, warnings = (VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0) for _ in range(2))
found = sw.OpenDoc6(ARGS['path'], 2, 1, '', errors, warnings)
print(found is not None, errors.value, warnings.value)
"""


async def case_byhand(folder, case):
    own = await cube(folder / 'B', 20)
    unit = folder / 'B' / 'Unit.SLDASM'
    assert (await create(unit, UNIT.format(file='Part.SLDPRT'))).get('success')
    await close(unit, own)
    other = await cube(folder / 'A', 10)
    opened, _, text = await expert('execute_python', {'code': BY_HAND, 'args': {'path': str(unit)}, 'post': []}, True)
    assert opened.get('success'), text[:1500]
    seen = await context(unit)
    case['warnings'] = [item['code'] for item in seen['data'].get('warnings') or []]
    case['shown'] = await volume(unit)
    case['edit'] = told((await call('execute_model_code', {
        'mode': 'edit', 'document_path': str(unit), 'expected_revision': seen['data']['revision'], 'observe': False,
        'patch': [{'old': 'fixed=True', 'new': 'at=(5, 0, 0), fixed=True'}]}, True))[0])
    case['export'] = told((await call('export_model', {
        'document_path': str(unit), 'expected_revision': seen['data']['revision'], 'directory': str(folder / 'Delivery'),
        'step': False}, True))[0])
    steps = case['edit']['next']
    # Close it without saving, open it again: the other part is still open, so that answers which document to close.
    await do(steps[:1])
    again = told((await expert('open_document', steps[1][1]['arguments'], True))[0])
    case['again'] = again
    await do(again['next'])
    await do(steps[1:2])
    case['volume'] = await volume(unit)
    case['warnings_after'] = [item['code'] for item in (await context(unit))['data'].get('warnings') or []]
    await close(unit)
    return (case['shown'] == 1000. and 'COMPONENT_OTHER_FILE' in case['warnings'] and case['volume'] == 8000. and
            (case['edit']['code'], case['export']['code']) == ('COMPONENT_OTHER_FILE',) * 2 and
            [name for name, _ in steps] == ['close_document', 'open_document', 'execute_model_code'] and
            again['close'] == [str(other)] and 'COMPONENT_OTHER_FILE' not in case['warnings_after'])


async def case_swap(folder, case):
    first, second = await cube(folder / 'B' / 'v1', 20), await cube(folder / 'B' / 'v2', 24)
    unit = folder / 'B' / 'Unit.SLDASM'
    await close(first, second)
    assert (await create(unit, UNIT.format(file='v1/Part.SLDPRT'))).get('success')
    revision = (await context(unit))['data']['revision']
    refused = (await call('execute_model_code', {'mode': 'edit', 'document_path': str(unit), 'expected_revision': revision,
                                                 'patch': [{'old': 'v1/', 'new': 'v2/'}], 'observe': False}, True))[0]
    case['refused'], case['kept'] = told(refused), await volume(unit)
    anew = await create(unit, UNIT.format(file='v2/Part.SLDPRT'), replace=True)
    case['anew'], case['volume'] = anew.get('success') or str(anew)[:1500], await volume(unit)
    twice = (await call('execute_model_code', {
        'mode': 'analyze', 'output_path': str(folder / 'B' / 'Both.SLDASM'), 'code': UNIT.format(file='v1/Part.SLDPRT') +
        "b = asm.part('other', 'v2/Part.SLDPRT', at=(50, 0, 0), fixed=True)\n"}, True))[0]
    case['twice'] = told(twice)
    await close(unit)
    return (case['refused']['code'] == 'DOCUMENT_NAME_TAKEN' and case['kept'] == 8000. and case['volume'] == 13824. and
            case['refused']['next'][0][1].get('replace') is True and case['twice']['code'] == 'FILE_NAME_TWICE')


async def case_active(folder, case):
    paths = [await cube(folder / name, size) for name, size in (('A', 10), ('B', 20), ('C', 30))]
    case['volumes'] = [await volume(path) for path in (paths[1], paths[0], paths[2], paths[0])]
    seen = [(await context(path))['data']['document']['path'] for path in paths]
    case['contexts'] = [found == str(path) for found, path in zip(seen, paths)]
    await close(*paths)
    return case['volumes'] == [8000., 1000., 27000., 1000.] and all(case['contexts'])


CASES = {'create': case_create, 'open': case_open, 'edit': case_edit, 'copied': case_copied, 'byhand': case_byhand,
         'swap': case_swap, 'active': case_active}


async def main(output, report, save):
    good = []
    for name in [name for name in ONLY.split(',') if name] or list(CASES):
        report[name] = {}
        try:
            good.append(bool(await CASES[name](output / name, report[name])))
        except Exception:
            report[name]['error'] = traceback.format_exc()[-3000:]
            good.append(False)
        print(name, 'PASSED' if good[-1] else 'FAILED', flush=True)
        save()
    report['status'] = 'PASSED' if all(good) else 'FAILED'


ONLY = ''
if __name__ == '__main__':
    if '--only' in sys.argv:                    # run() knows --output alone
        AT = sys.argv.index('--only')
        ONLY = sys.argv[AT + 1]
        del sys.argv[AT:AT + 2]
    run(main, __doc__)
