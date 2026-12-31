"""Live: execute_python runs a script inside ISldWorks.CommandInProgress (6.44.0rc6) on SW2026.

    python tests/live_script_scope.py --output D:/.../script_scope_a [--part <index.SLDPRT of tests/live_feature_index.py>]

On a copy of the 819-feature part of tests/live_feature_index.py (built when --part is not given, which takes minutes):
- the same walk with ordinary reads in a script: in the scope (the default) and with command_in_progress=false; the
  same names, the default many times faster;
- a script that leaves the 819 feature objects in its globals: released inside the scope, the call stays short.
On a new part, a script in the default scope makes sketches and bosses, rebuilds, selects a face by a ray, captures
two views and saves; the same views captured by a script with command_in_progress=false are the same pixels. A failed
script leaves no command in progress.
The report is <output>/report.json; the parts are closed without saving and deleted.
"""
import json
import shutil
from pathlib import Path

from live_common import expert, run  # noqa: E402
from live_feature_index import BUILD, PINS  # noqa: E402

PART = None             # --part: the part of tests/live_feature_index.py, copied first
OPEN = r"""import json
from solidworks_mcp.automation.com_utils import com_get
from tests.live_tree_part import ok
ok(automation.open_document(ARGS['path']))
print(json.dumps({'features': int(com_get(sw.ActiveDoc, 'GetFeatureCount'))}))
"""
WALK = r"""import json, time
from solidworks_mcp.automation.com_utils import com_get, typed
started = time.perf_counter()
names = [str(com_get(feature, 'Name')) for feature in automation._walk_features(doc, include_sub=False)]
print(json.dumps({'ms': round((time.perf_counter() - started) * 1000), 'names': names,
                  'in_progress': bool(typed(sw, 'ISldWorks').CommandInProgress)}))
"""
KEEP = r"""import json
kept = list(automation._walk_features(doc, include_sub=False))     # COM objects left in the globals
print(json.dumps({'kept': len(kept)}))
"""
GEOMETRY = r"""import json
from solidworks_mcp.automation.com_utils import com_get, select_by_ray, standard_plane_features, typed
from tests.live_tree_part import ok
ok(automation.create_new_part())
doc = sw.ActiveDoc
planes = standard_plane_features(automation, doc)
manager = doc.SketchManager
features = typed(doc.FeatureManager, 'IFeatureManager')
active = []
for index in range(6):
    doc.ClearSelection2(True)
    assert planes['Top'].Select2(False, 0)
    manager.InsertSketch(True)
    active.append(manager.ActiveSketch is not None)
    manager.AddToDB = True
    manager.CreateCircleByRadius(index * .006, 0, 0, .002)
    manager.AddToDB = False
    manager.InsertSketch(True)
    sketch = doc.FeatureByPositionReverse(0)
    doc.ClearSelection2(True)
    assert sketch.Select2(False, 0)
    assert features.FeatureExtrusion3(True, False, False, 0, 0, .005, 0., False, False, False, False, 0., 0., False,
                                      False, False, False, False, True, True, 0, 0., False) is not None
    doc.ClearSelection2(True)
rebuilt = bool(doc.ForceRebuild3(False))
selected = bool(select_by_ray(doc, (0., .05, 0.), (0., -1., 0.), sel_type=2, append=False, mark=0))
doc.ClearSelection2(True)
shots = [bool(automation.take_screenshot(ARGS['folder'] + '/' + name + '_in.png', orientation=name).get('success'))
         for name in ('front', 'top')]
ok(automation.save_document(ARGS['path']))
print(json.dumps({'in_progress': bool(typed(sw, 'ISldWorks').CommandInProgress), 'active_sketch': active,
                  'rebuilt': rebuilt, 'selected': selected, 'shots': shots,
                  'features': int(com_get(doc, 'GetFeatureCount'))}))
"""
SHOTS = r"""import json
from solidworks_mcp.automation.com_utils import typed
shots = [bool(automation.take_screenshot(ARGS['folder'] + '/' + name + '_out.png', orientation=name).get('success'))
         for name in ('front', 'top')]
print(json.dumps({'in_progress': bool(typed(sw, 'ISldWorks').CommandInProgress), 'shots': shots}))
"""
STATE = r"""import json
from solidworks_mcp.automation.com_utils import typed
print(json.dumps({'in_progress': bool(typed(sw, 'ISldWorks').CommandInProgress)}))
"""


async def script(code, args=None, **options):
    result, wall, text = await expert('execute_python', {'code': code, **({'args': args} if args else {}), **options},
                                      quiet=True)
    assert result.get('success'), text[:4000]
    data = result['data']
    # The names of 819 features are more than an answer carries: the whole output is in the file then.
    printed = Path(data['stdout_path']).read_text(encoding='utf-8') if data.get('stdout_path') else data['stdout']
    return json.loads(printed.strip().splitlines()[-1]), {'wall_sec': wall, 'server_ms': data.get('server_elapsed_ms')}


def same_pixels(first, second):
    from PIL import Image, ImageChops
    with Image.open(first) as a, Image.open(second) as b:
        a, b = a.convert('RGB'), b.convert('RGB')
        return a.size == b.size and ImageChops.difference(a, b).getbbox() is None


async def close_and_delete(report, save, label, *paths):
    closed, _, _ = await expert('close_document', {'save': False}, quiet=True)
    report[label + '_closed'] = bool(closed.get('success'))
    if report[label + '_closed']:
        for path in paths:
            path.unlink(missing_ok=True)
        shutil.rmtree(paths[0].parent / '.solidworks-mcp-history', ignore_errors=True)
    save()


async def main(output, report, save):
    path = output / 'walks.SLDPRT'
    if PART:
        shutil.copy2(PART, path)
        report['part'], _ = await script(OPEN, {'path': str(path)})
    else:
        report['part'], _ = await script(BUILD, {'path': str(path), 'pins': PINS})
    save()
    try:
        inside, inside_time = await script(WALK)
        outside, outside_time = await script(WALK, command_in_progress=False)
        report['walk'] = {'inside': {**inside_time, 'ms': inside['ms'], 'in_progress': inside['in_progress']},
                          'outside': {**outside_time, 'ms': outside['ms'], 'in_progress': outside['in_progress']},
                          'count': len(inside['names']), 'same_names': inside['names'] == outside['names']}
        save()
        walk = report['walk']
        assert walk['count'] >= 800 and walk['same_names'], walk
        assert walk['inside']['in_progress'] and not walk['outside']['in_progress'], walk
        assert walk['inside']['ms'] * 5 < walk['outside']['ms'], walk
        kept_inside, kept_inside_time = await script(KEEP)
        kept_outside, kept_outside_time = await script(KEEP, command_in_progress=False)
        report['keep'] = {'kept': kept_inside['kept'], 'inside': kept_inside_time, 'outside': kept_outside_time}
        save()
        assert report['keep']['kept'] >= 800, report['keep']
        assert kept_inside_time['server_ms'] * 3 < kept_outside_time['server_ms'], report['keep']
    finally:
        await close_and_delete(report, save, 'part', path)

    made = output / 'scope.SLDPRT'
    try:
        report['geometry'], report['geometry_time'] = await script(GEOMETRY, {'path': str(made),
                                                                              'folder': str(output)})
        report['shots_outside'], _ = await script(SHOTS, {'folder': str(output)}, command_in_progress=False)
        geometry = report['geometry']
        report['same_views'] = {name: same_pixels(output / (name + '_in.png'), output / (name + '_out.png'))
                                for name in ('front', 'top')}
        report['front_differs_from_top'] = not same_pixels(output / 'front_in.png', output / 'top_in.png')
        save()
        assert geometry['in_progress'] and all(geometry['active_sketch']) and geometry['rebuilt'], geometry
        assert geometry['selected'] and all(geometry['shots']) and geometry['features'] >= 29, geometry
        assert not report['shots_outside']['in_progress'] and all(report['shots_outside']['shots']), report
        assert all(report['same_views'].values()) and report['front_differs_from_top'], report
        failed, _, text = await expert('execute_python', {'code': "raise RuntimeError('a failed step')"}, quiet=True)
        report['failed_script'] = {'success': failed.get('success'), 'text': text[:200]}
        report['after_failure'], _ = await script(STATE, command_in_progress=False)
        save()
        assert report['failed_script']['success'] is False, report['failed_script']
        assert report['after_failure']['in_progress'] is False, report['after_failure']
        report['status'] = 'SCRIPT_SCOPE_PASS'
    finally:
        await close_and_delete(report, save, 'scope', made, *(output / (name + '_' + side + '.png')
                                                                for name in ('front', 'top') for side in ('in', 'out')))


if __name__ == '__main__':
    import sys
    if '--part' in sys.argv:
        at = sys.argv.index('--part')
        PART = sys.argv[at + 1]
        del sys.argv[at:at + 2]
    run(main, __doc__)
