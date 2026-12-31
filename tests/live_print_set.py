"""Live test of the print set, the versions in a print file and Pack and Go (28.12.2026).

set: two parts, one with a print group and rules, into one folder; one part changes and the call is repeated: the new
version is there, the old one in Obsolete, the second file and a foreign file untouched; identify_print names the versions
of the files, of a file of the set itself too; the parts of an assembly, by the set and by export_model without STEP.
retry: the first mesh of a part of an open assembly is refused (by a patch of the check): its STL is written from a file of
its own, and the part has no window afterwards.
pack: an assembly with a subassembly into another folder: the references of the copy point to its files, the originals are
unchanged; the copy is edited by its program and the originals stay as they were; the same with the originals open and
another document in front (SolidWorks packs the active one, whichever is asked for: found through MCP on 29.12.2026).

    python tests/live_print_set.py --output outputs/<new folder> [--only set,retry,pack]
"""
import json
import shutil
import sys
import traceback
from pathlib import Path

from live_common import ACTIVE, CLOSE, call, expert, python, run, same_path
from live_history import make

ARM = """w = model.parameter('w', 40)
model.prism('Body', [(0, 0), (w, 0), (w, 12), (0, 12)], 8)
model.tube('Bore', [(10, 6, -10), (10, 6, 10)], 2.5)
model.combine('Arm', ['Body', 'Bore'], operation='difference')
"""
FACE = """model.rounded_prism('Plate', 60, 40, 4, 5)
model.prism('Badge', [(-8, -5), (8, -5), (8, 5), (-8, 5)], 1.2, center=(0, 0, 2.6))
model.tube('Pin', [(40, 0, 0), (40, 0, 30)], 3)
model.print_group('Face', ['Plate', 'Badge'], down=(0, 0, -1))
model.print_settings('Pin', down=(1, 0, 0), brim_mm=4)
"""
UNIT = """asm = assembly('Unit')
a = asm.part('Left', 'Parts/Arm.SLDPRT', fixed=True)
b = asm.part('Right', 'Parts/Arm.SLDPRT', at=(0, 30, 0), fixed=True)
"""
SHOW = """asm = assembly('Show')
u = asm.part('Unit', 'Unit.SLDASM', fixed=True)
f = asm.part('Face', 'Parts/Face.SLDPRT', at=(0, 80, 0), fixed=True)
asm.check.clearance(u, f, 5)
"""


FRONT = """import json
typed(sw, 'ISldWorks').ActivateDoc3(%r, False, 2, 0)
print(json.dumps(str(com_get(sw.ActiveDoc, 'GetPathName') or '')))
"""
WINDOWS = """import json
print(json.dumps(sorted(str(com_get(item, 'GetPathName') or '') for item in com_get(sw, 'GetDocuments') or []
                        if com_get(item, 'Visible'))))
"""


async def tool(name, **arguments):
    answer, seconds, text = await expert(name, arguments, True)
    assert answer.get('success'), text[:3500]
    return {'seconds': seconds, 'message': answer.get('message'), **answer['data']}


async def parts(folder):
    (folder / 'Parts').mkdir(parents=True, exist_ok=True)
    for name, code in (('Arm', ARM), ('Face', FACE)):
        answer, _, text = await make(folder / 'Parts' / f'{name}.SLDPRT', code)
        assert answer.get('success'), text[:2500]
    return folder / 'Parts' / 'Arm.SLDPRT', folder / 'Parts' / 'Face.SLDPRT'


async def assemblies(folder):
    for name, code in (('Unit', UNIT), ('Show', SHOW)):
        answer, _, text = await call('execute_model_code', {'mode': 'create', 'code': code, 'observe': False,
                                                            'output_path': str(folder / f'{name}.SLDASM')}, True)
        assert answer.get('success'), text[:2500]
    return folder / 'Show.SLDASM'


async def edit(path, patch):
    """Change a part or an assembly by its program."""
    now, _, text = await call('get_model_context', {'document_path': str(path), 'detail': 'revision'}, True)
    assert now.get('success'), text[:800]
    answer, seconds, text = await call('execute_model_code', {
        'mode': 'edit', 'document_path': str(path), 'expected_revision': now['data']['revision'], 'patch': patch, 'observe': False}, True)
    assert answer.get('success'), text[:2500]
    return seconds


def sha(path):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from solidworks_mcp.print_identity import file_sha
    return file_sha(path)


async def close(*paths):
    for path in paths:
        await expert('close_document', {'document_path': str(path)}, True)


async def case_set(output, case):
    folder, out = output / 'set', output / 'set' / 'Print'
    arm, face = await parts(folder)
    items = [{'document_path': str(arm), 'up': 'Z', 'quantity': 2}, {'document_path': str(face)}]
    case['first'] = await tool('export_print_set', directory=str(out), items=items)
    (out / 'print_set.3mf').write_bytes(b'of the slicer')
    before = {path.name: (sha(path), path.stat().st_mtime_ns) for path in out.glob('*.stl')}
    case['same'] = await tool('export_print_set', directory=str(out), items=items)
    case['edit_sec'] = await edit(arm, [{'old': "'w', 40", 'new': "'w', 44"}])
    case['asked'] = await tool('export_print_set', directory=str(out), items=items, dry_run=True)
    case['second'] = await tool('export_print_set', directory=str(out), items=items)
    after = {path.name: (sha(path), path.stat().st_mtime_ns) for path in out.glob('*.stl')}
    case['kept'] = sorted(name for name in before if after[name] == before[name])
    old = next((out / 'Obsolete').glob('Arm_*.stl'))
    case['obsolete_is_the_old_file'] = sha(old) == before['Arm.stl'][0]
    shutil.copy(old, folder / 'printed.stl')
    case['identified'] = await tool('identify_print', file=str(folder / 'printed.stl'), directories=[str(out)])
    case['own'] = [await tool('identify_print', file=str(file)) for file in (out / 'Arm.stl', old)]
    show = await assemblies(folder)
    case['of_assembly'] = await tool('export_print_set', directory=str(output / 'set' / 'All'), assembly=str(show), frame='part')
    case['one'] = await tool('export_print_set', directory=str(output / 'set' / 'All'), assembly=str(show), parts=['Face'], frame='part')
    delivery, seconds, text = await call('export_model', {
        'document_path': str(show), 'directory': str(output / 'set' / 'delivery'), 'step': False, 'print': False,
        'expected_revision': (await call('get_model_context', {'document_path': str(show), 'detail': 'revision'}, True))[0]['data']['revision']}, True)
    case['delivery'] = {'seconds': seconds, 'files': [item['path'] for item in (delivery.get('data') or {}).get('files') or []]} \
        if delivery.get('success') else text[:800]
    names = {row['name']: row['status'] for row in case['first']['files']}
    second = {row['name']: row['status'] for row in case['second']['files']}
    case['passed'] = (
        names == {'Arm': 'new', 'Face_Face': 'new', 'Face_Pin': 'new'} and second == {'Arm': 'replaced'} and
        case['same']['counts']['unchanged'] == 3 and case['kept'] == ['Face_Face.stl', 'Face_Pin.stl'] and
        case['obsolete_is_the_old_file'] and (out / 'print_set.3mf').read_bytes() == b'of the slicer' and
        [item['part'] for item in case['asked']['to_write']] == ['Arm'] and
        case['identified']['objects'][0]['state'] == 'retired' and case['identified']['objects'][0]['name'] == 'Arm' and
        [answer['objects'][0]['state'] for answer in case['own']] == ['current', 'retired'] and
        {row['name']: row['quantity'] for row in case['of_assembly']['files']} == {'Arm': 2, 'Face_Face': 1, 'Face_Pin': 1} and
        case['one']['counts'] == {'unchanged': 2} and
        case['delivery']['files'] == ['stl/Arm.stl', 'stl/Face.stl'])


async def case_retry(output, case):
    from solidworks_mcp import mesh_acceptance
    folder = output / 'retry'
    await python(CLOSE % str(output / 'set').lower())
    arm, face = await parts(folder)
    show = await assemblies(folder)
    await close(arm, face, folder / 'Unit.SLDASM')
    case['windows'] = [await python(WINDOWS)]
    genuine, refused = mesh_acceptance.inspect_mesh, []

    def first_refused(triangles, volume, *given, **named):
        found = genuine(triangles, volume, *given, **named)
        if volume not in refused:
            refused.append(volume)
            return {**found, 'passed': False}
        return found
    mesh_acceptance.inspect_mesh = first_refused
    try:
        case['written'] = await tool('export_print_set', directory=str(folder / 'Print'), assembly=str(show))
    finally:
        mesh_acceptance.inspect_mesh = genuine
    case['windows'].append(await python(WINDOWS))
    case['refused_first'] = len(refused)
    case['active'] = await python(ACTIVE)
    # Documents of others may be open: of this case only the assembly has a window, before and after.
    before, after = case['windows']
    case['passed'] = (case['written']['counts'] == {'new': 3, 'unchanged': 0} and case['refused_first'] == 4 and
                      before == after and [path for path in after if str(folder).lower() in path.lower()] == [str(show)] and
                      same_path(case['active'], show))


async def case_pack(output, case):
    folder = output / 'pack' / 'SW'
    # The cases before left parts and assemblies of the same names open.
    for name in ('set', 'retry'):
        await python(CLOSE % str(output / name).lower())
    arm, _ = await parts(folder)
    show = await assemblies(folder)
    (folder / 'Programs').mkdir()
    (folder / 'Programs' / 'note.py').write_text('# a program\n', encoding='utf-8')
    originals = {path: sha(path) for path in folder.rglob('*.SLD*') if not path.name.startswith('~')}
    copy = output / 'pack' / 'Copy'
    case['in_front'] = [await python(FRONT % str(arm))]
    case['planned'] = await tool('pack_and_go', document_path=str(show), directory=str(copy), dry_run=True)
    case['with_open_originals'] = await tool('pack_and_go', document_path=str(show), directory=str(output / 'pack' / 'Open'))
    case['in_front'].append(await python(ACTIVE))
    await close(show, folder / 'Unit.SLDASM', folder / 'Parts' / 'Arm.SLDPRT', folder / 'Parts' / 'Face.SLDPRT')
    case['packed'] = await tool('pack_and_go', document_path=str(show), directory=str(copy), also=['Programs'])
    case['tree'] = sorted(str(path.relative_to(copy)) for path in copy.rglob('*') if path.is_file())
    case['originals_same'] = all(sha(path) == value for path, value in originals.items())
    record = json.loads((copy / 'Show.shape.json').read_text(encoding='utf-8'))
    case['record_paths'] = [item['path'] for item in record['program']['components']]
    case['edit_sec'] = await edit(copy / 'Show.SLDASM', [{'old': 'at=(0, 80, 0)', 'new': 'at=(0, 90, 0)'}])
    case['part_edit_sec'] = await edit(copy / 'Parts' / 'Arm.SLDPRT', [{'old': "'w', 40", 'new': "'w', 44"}])
    case['originals_same_after_edit'] = all(sha(path) == value for path, value in originals.items())
    loaded, _, _ = await expert('list_open_documents', {}, True)
    case['open_after'] = sorted(str(item.get('path') or item) for item in (loaded.get('data') or {}).get('documents') or [])
    case['passed'] = (
        [case[name]['count'] for name in ('planned', 'with_open_originals')] == [4, 4] and
        Path(case['with_open_originals']['copy']).name == 'Show.SLDASM' and
        all(same_path(path, arm) for path in case['in_front']) and case['packed']['count'] == 4 and case['packed']['references'] == {'checked': 2} and case['packed']['records'] == 4 and
        case['packed']['originals_unchanged'] and case['packed']['also'] == 1 and case['originals_same'] and
        'not_checked' in case['with_open_originals']['references'] and
        all(path.lower().startswith(str(copy).lower()) for path in case['record_paths']) and
        {'Show.SLDASM', 'Unit.SLDASM', 'Parts\\Arm.SLDPRT', 'Parts\\Face.SLDPRT', 'Programs\\note.py'} <= set(case['tree']) and
        case['originals_same_after_edit'])


CASES = {'set': case_set, 'retry': case_retry, 'pack': case_pack}


async def main(output, report, save):
    good = []
    for name in [name for name in ONLY.split(',') if name] or list(CASES):
        report[name] = {}
        try:
            await CASES[name](output, report[name])
        except Exception:
            report[name].update(error=traceback.format_exc()[-3000:], passed=False)
        good.append(bool(report[name].get('passed')))
        print(name, 'PASSED' if good[-1] else 'FAILED', flush=True)
        save()
    report['status'] = 'PASSED' if all(good) else 'FAILED'


if __name__ == '__main__':
    ONLY = ''
    if '--only' in sys.argv:                    # run() knows --output alone
        AT = sys.argv.index('--only')
        ONLY = sys.argv[AT + 1]
        del sys.argv[AT:AT + 2]
    run(main, __doc__)
