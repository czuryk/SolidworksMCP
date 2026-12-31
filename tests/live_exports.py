"""Live test of deliveries and of comparisons with several meshes (27.12.2026).

held: another program keeps a file of the finished delivery open until 4 s after its manifest (script S-10): the export
waits and leaves no hidden folder.
assembly: an assembly of three components of two parts, with and without the STEP.
references: a part of two bodies against two meshes, one of which it lacks, and an assembly against a mesh per component.
suspect: a copy of a part whose native box is wrong by 0.02-0.04 mm (--part <absolute path of the copy>): the export at a
chord of 0.02 mm passes with NATIVE_EXTENT_SUSPECT.

    python tests/live_exports.py --output outputs/<new folder> [--only held,assembly,...] [--part <copy.SLDPRT>]
"""
import json
import subprocess
import sys
from pathlib import Path

from live_common import call, run
from live_document_state import CUBE, made
from live_history import make, revision
from live_tree_edits import BOX

HOLDER = """import glob, os, sys, time
folder, hold, wait = sys.argv[1], float(sys.argv[2]), float(sys.argv[3])
end, handle = time.time() + wait, None
manifest = os.path.join(folder, '.solidworks-mcp-delivery-*', 'manifest.json')
while time.time() < end and handle is None:
    for path in glob.glob(os.path.join(folder, '.solidworks-mcp-delivery-*', '**', '*.STEP'), recursive=True):
        try:
            handle = open(path, 'rb')
            break
        except OSError:
            continue
    time.sleep(.01)
if handle is None:
    print('nothing to hold')
    sys.exit(0)
# The 3MF and the picture come after the STEP and take seconds; the folder is renamed right after its manifest.
while time.time() < end and not glob.glob(manifest):
    time.sleep(.01)
time.sleep(hold)
handle.close()
print('held ' + os.path.basename(path), flush=True)
"""


async def export(path, directory, **arguments):
    result, seconds, text = await call('export_model', {'document_path': str(path), 'expected_revision':
                                                        await revision(path), 'directory': str(directory),
                                                        **arguments}, True)
    data = result.get('data') or {}
    return {'success': result.get('success'), 'sec': seconds, 'message': result.get('message'),
            'warnings': data.get('warnings'), 'publish': data.get('publish'), 'files':
            sorted(item.name for item in Path(directory).rglob('*') if item.is_file()) if Path(directory).is_dir()
            else [], 'error': (data.get('error') or {}).get('details') if not result.get('success') else None,
            'text': '' if result.get('success') else text[:1500]}


async def held(output, report, save):
    case = report['held'] = {}
    folder = output / 'held'
    folder.mkdir()
    part = folder / 'block.SLDPRT'
    answer, _, text = await make(part, CUBE.format(size=20))
    assert answer.get('success'), text[:1500]
    holder = subprocess.Popen([sys.executable, '-c', HOLDER, str(folder), '4', '60'], stdout=subprocess.PIPE, text=True)
    try:
        case.update(await export(part, folder / 'delivery'))
        case['holder'] = holder.communicate(timeout=70)[0].strip()
    finally:
        if holder.poll() is None:
            holder.kill()
    case['hidden_left'] = [item.name for item in folder.iterdir() if item.name.startswith('.solidworks-mcp-delivery')]
    save()
    return (case['success'] and case['holder'].startswith('held') and not case['hidden_left'] and
            (case['publish'] or {}).get('waited_sec', 0) > 0)


async def assembly(output, report, save):
    case = report['assembly'] = {}
    folder = output / 'assembly'
    folder.mkdir()
    _, viz = await made(folder)
    case['full'] = await export(viz, folder / 'full')
    case['meshes'] = await export(viz, folder / 'meshes', step=False)
    save()
    kinds = lambda item: {Path(name).suffix.lower() for name in item['files']}
    return (case['full']['success'] and {'.step', '.stl'} <= kinds(case['full']) and case['meshes']['success'] and
            '.stl' in kinds(case['meshes']) and '.step' not in kinds(case['meshes']))


async def references(output, report, save):
    import trimesh
    case = report['references'] = {}
    folder = output / 'references'
    folder.mkdir()
    part = folder / 'two.SLDPRT'
    answer, _, text = await make(part, BOX + "box('Left', 20, 20, 20, -20, 0, 0)\nbox('Right', 20, 20, 20, 20, 0, 0)\n")
    assert answer.get('success'), text[:1500]
    meshes = {}
    for name, x in (('left', -20), ('right', 20), ('absent', 60)):
        meshes[name] = folder / f'{name}.stl'
        trimesh.creation.box((20, 20, 20), trimesh.transformations.translation_matrix((x, 0, 0))).export(str(meshes[name]))

    async def compared(path, **arguments):
        result, seconds, text = await call('compare_mesh', {'document_path': str(path), 'views': [], **arguments}, True)
        data = result.get('data') or {}
        return {'success': result.get('success'), 'sec': seconds, 'references': data.get('references'),
                'passed': data.get('passed'), 'message': result.get('message'),
                'max': (data.get('distance') or {}).get('max'), 'text': '' if result.get('success') else text[:1500]}
    listed = lambda *names: [{'path': str(meshes[name])} for name in names]
    case['both'] = await compared(part, reference_meshes=listed('left', 'right'))
    case['one_absent'] = await compared(part, reference_meshes=listed('left', 'right', 'absent'))
    _, viz = await made(folder)
    centred = folder / 'cube.stl'
    trimesh.creation.box((8, 8, 8), trimesh.transformations.translation_matrix((0, 4, 0))).export(str(centred))
    case['assembly'] = await compared(viz, reference_meshes=[{'path': str(centred), 'component': 'Free'}])
    save()
    return (case['both']['success'] and not (case['both']['references'] or {}).get('not_in_model') and
            'absent' in json.dumps((case['one_absent']['references'] or {}).get('not_in_model')) and
            case['assembly']['success'])


async def suspect(output, report, save):
    case = report['suspect'] = {}
    for deviation in (.02, .03):
        case[str(deviation)] = await export(Path(PART), output / f'suspect_{deviation}', deviation_mm=deviation)
        save()
    return case['0.02']['success'] and case['0.03']['success']


CASES = {'held': held, 'assembly': assembly, 'references': references, 'suspect': suspect}


async def main(output, report, save):
    chosen = [name for name in CASES if (not ONLY or name in ONLY) and (name != 'suspect' or PART)]
    results = {}
    for name in chosen:
        try:
            results[name] = bool(await CASES[name](output, report, save))
        except AssertionError as exc:
            results[name] = False
            report.setdefault('stopped', {})[name] = str(exc)[:1500]
        print(name, 'ok' if results[name] else 'FAILED', json.dumps(report.get(name), default=str)[:2600], flush=True)
    report['results'] = results
    report['status'] = 'PASSED' if all(results.values()) else 'FAILED'


def option(name):
    if name not in sys.argv:
        return None
    at = sys.argv.index(name)
    value = sys.argv[at + 1]
    del sys.argv[at:at + 2]
    return value


ONLY, PART = (), None
if __name__ == '__main__':
    ONLY = tuple((option('--only') or '').split(',')) if '--only' in sys.argv else ()
    PART = option('--part')
    run(main, __doc__)
