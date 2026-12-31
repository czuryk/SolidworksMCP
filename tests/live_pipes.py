"""Live test of pipes made of straight lines and arcs (28.12.2026).

bar: the bar of the report, plain, with a channel of model.pipe and with the same channel of model.tube: the pipe leaves
planes, cylinders and tori only and adds little to the file; the drafts foretell the faces.
edits: another radius goes into the same features, another path builds the pipe again, revert puts it back.
bends: a pipe that starts with a bend, one that ends with a bend and one in space.
channel: model.channel on the bar: planes and cylinders, the volume and the faces of the draft, a wall named that gets
too thin after an edit.

    python tests/live_pipes.py --output outputs/<new folder> [--only bar,edits,bends,channel]
"""
import sys
import traceback

from live_common import call, run
from live_document_state import script

BAR = "bar = model.prism('Bar', [(-50, -3), (50, -3), (50, 3), (-50, 3)], 20)\n"
POINTS = "way = [(-60, 0, 0), (-44, 0, 0), (-36, 0, 6), (-28, 0, -6), (-20, 0, 6), (-12, 0, -6), (-4, 0, 6), (4, 0, -6), (12, 0, 6), (20, 0, -6), (28, 0, 0), (60, 0, 0)]\n"
PIPE = BAR + POINTS + ("r = model.parameter('r', 0.75)\ncut = model.pipe('Channel', way, r, 2)\n"
                       "model.combine('Body', [bar, cut], operation='difference')\n")
TUBE = BAR + POINTS + ("cut = model.tube('Channel', way, 0.75)\n"
                       "model.combine('Body', [bar, cut], operation='difference')\n")
FACES = """import json
from solidworks_mcp.automation.com_utils import typed
doc = typed(sw.ActiveDoc, 'IModelDoc2')
names = {4001: 'plane', 4002: 'cylinder', 4003: 'cone', 4004: 'sphere', 4005: 'torus', 4006: 'spline'}
found = {}
for body in typed(doc, 'IPartDoc').GetBodies2(0, True) or ():
    for face in typed(body, 'IBody2').GetFaces() or ():
        kind = int(typed(typed(face, 'IFace2').GetSurface(), 'ISurface').Identity())
        found[names.get(kind, kind)] = found.get(names.get(kind, kind), 0) + 1
print(json.dumps(found))
"""


VOLUME = """import json
from solidworks_mcp.automation.com_utils import typed
bodies = typed(typed(sw.ActiveDoc, 'IModelDoc2'), 'IPartDoc').GetBodies2(0, True) or ()
print(json.dumps(round(sum(abs(typed(b, 'IBody2').GetMassProperties(1.)[3]) for b in bodies) * 1e9, 3)))
"""


async def make(output, name, code):
    """(native faces by kind, facts) of a part made from a program."""
    path = output / f'{name}.SLDPRT'
    drafted, _, text = await call('execute_model_code', {'mode': 'analyze', 'code': code}, True)
    assert drafted.get('success'), text[:3000]
    built, seconds, text = await call('execute_model_code', {'mode': 'create', 'code': code, 'output_path': str(path),
                                                             'observe': False}, True)
    assert built.get('success'), text[:3000]
    return path, {'mb': round(path.stat().st_size / 1e6, 3), 'seconds': seconds, 'faces': await script(FACES, path),
                  'draft': drafted['data']['draft'], 'bodies': built['data']['bodies'],
                  'weight': {key: built['data'].get(key) for key in ('file_mb', 'faces')},
                  'warnings': [item['code'] for item in built['data'].get('warnings') or []],
                  'draft_warnings': [item['code'] for item in drafted['data'].get('warnings') or []]}


async def bar(output, report, save):
    case = report['bar'] = {}
    for name, code in (('Plain', BAR), ('Pipe', PIPE), ('Tube', TUBE)):
        case[name] = (await make(output, name, code))[1]
        save()
    plain, pipe, tube = (case[name] for name in ('Plain', 'Pipe', 'Tube'))
    # The bare bar is a file of 57 KB: what the channel adds is compared, not the whole file.
    case['passed'] = (set(pipe['faces']) <= {'plane', 'cylinder', 'torus'} and
                      pipe['mb'] - plain['mb'] <= .3 * (tube['mb'] - plain['mb']) and
                      all(sum(item['faces'].values()) == sum(item['draft']['predicted_faces'].values())
                          for item in (plain, pipe, tube)))


async def edits(output, report, save):
    case = report['edits'] = {}
    path, case['made'] = await make(output, 'Edited', PIPE)

    async def change(**arguments):
        revision = (await call('get_model_context', {'document_path': str(path), 'detail': 'revision'}, True))[0]
        done, seconds, text = await call('execute_model_code', {
            'mode': 'edit', 'document_path': str(path), 'expected_revision': revision['data']['revision'],
            'observe': False, **arguments}, True)
        assert done.get('success'), text[:3000]
        data = done['data']
        return {'seconds': seconds, 'mb': round(path.stat().st_size / 1e6, 3),
                **{key: data.get(key) for key in ('edit_strategy', 'rebuilt_components', 'updated_components',
                                                  'changed_bodies', 'file_mb')},
                'faces': await script(FACES, path), 'native_faces': data.get('faces'),
                'warnings': [item['code'] for item in data.get('warnings') or []]}
    case['radius'] = await change(parameters={'r': 1.0})
    save()
    case['path'] = await change(patch=[{'old': '(28, 0, 0)', 'new': '(28, 0, 5)'}])
    save()
    case['fewer'] = await change(patch=[{'old': '(4, 0, -6), (12, 0, 6), ', 'new': ''}])
    save()
    revision = (await call('get_model_context', {'document_path': str(path), 'detail': 'revision'}, True))[0]
    back, _, text = await call('execute_model_code', {'mode': 'revert', 'document_path': str(path), 'observe': False,
                                                      'expected_revision': revision['data']['revision']}, True)
    assert back.get('success'), text[:3000]
    case['reverted'] = await script(FACES, path)
    case['passed'] = (all(set(case[key]['faces']) <= {'plane', 'cylinder', 'torus'} and
                          case[key]['native_faces']['after'] == sum(case[key]['faces'].values())
                          for key in ('radius', 'path', 'fewer'))
                      and case['reverted'] == case['path']['faces'])


async def bends(output, report, save):
    case = report['bends'] = {}
    for name, code in (
            ('First', "model.pipe('Pipe', [(0, 0, 0), (5, 0, 0), (5, 20, 0)], 1, 5)"),
            ('Last', "model.pipe('Pipe', [(0, 0, 0), (20, 0, 0), (20, 5, 0)], 1, 5)"),
            ('Space', "model.pipe('Pipe', [(0, 0, 0), (20, 0, 0), (20, 15, 0), (20, 15, 18), (40, 22, 30)], 1, 4)")):
        case[name] = (await make(output, name, code))[1]
        save()
    case['passed'] = all(set(case[name]['faces']) <= {'plane', 'cylinder', 'torus'} for name in ('First', 'Last', 'Space'))


async def channel(output, report, save):
    case = report['channel'] = {}
    code = (
        "bar = model.prism('Bar', [(-50, -10), (50, -10), (50, 10), (-50, 10)], 6)\n"
        "wide = model.parameter('wide', 1.6)\ndeep = model.parameter('deep', 2)\n"
        "model.channel('Wire', bar, [(-60, 0, 3), (-20, 0, 3), (-20, 5, 3), (20, 5, 3), (30, -5, 3), (44, -5, 3)], "
        "wide, deep)\n")
    path, case['made'] = await make(output, 'Wire', code)
    save()

    case['volume'] = await script(VOLUME, path)
    revision = (await call('get_model_context', {'document_path': str(path), 'detail': 'revision'}, True))[0]
    done, seconds, text = await call('execute_model_code', {
        'mode': 'edit', 'document_path': str(path), 'expected_revision': revision['data']['revision'], 'observe': False,
        'parameters': {'deep': 5.5, 'wide': 2}}, True)
    assert done.get('success'), text[:3000]
    case['edited'] = {'seconds': seconds, 'mb': round(path.stat().st_size / 1e6, 3), 'faces': await script(FACES, path),
                      'volume': await script(VOLUME, path), 'edit_strategy': done['data'].get('edit_strategy'),
                      'file_mb': done['data'].get('file_mb'), 'native_faces': done['data'].get('faces'),
                      'warnings': [(item['code'], item.get('message')) for item in done['data'].get('warnings') or []]}
    from solidworks_mcp.shape_draft import draft_components
    from solidworks_mcp.shape_program import run_program
    case['draft_volume'] = [round(float(draft_components(run_program(code, values))['Wire']['solid'].volume()), 3)
                            for values in (None, {'deep': 5.5, 'wide': 2})]
    case['passed'] = (set(case['made']['faces']) == {'plane', 'cylinder'} and
                      sum(case['made']['faces'].values()) == sum(case['made']['draft']['predicted_faces'].values()) and
                      any(code == 'WALL_TOO_THIN' for code, _ in case['edited']['warnings']) and
                      all(abs(native - drafted) < 2e-4 * drafted for native, drafted in
                          zip((case['volume'], case['edited']['volume']), case['draft_volume'])))


CASES = {'bar': bar, 'edits': edits, 'bends': bends, 'channel': channel}


async def main(output, report, save):
    outcome = {}
    for name in [name for name in CASES if not ONLY or name in ONLY]:
        folder = output / name
        folder.mkdir()
        try:
            await CASES[name](folder, report, save)
        except Exception as exc:
            report.setdefault(name, {}).update(
                passed=False, error=str(exc) if isinstance(exc, AssertionError) else traceback.format_exc())
        outcome[name] = bool(report[name].get('passed'))
        print(name, 'PASSED' if outcome[name] else 'FAILED', flush=True)
        save()
    report['outcome'] = outcome
    report['status'] = 'PASSED' if all(outcome.values()) else 'FAILED'


ONLY = []
if __name__ == '__main__':
    if '--only' in sys.argv:
        index = sys.argv.index('--only')
        ONLY = sys.argv[index + 1].split(',')
        del sys.argv[index:index + 2]
    run(main, __doc__)
