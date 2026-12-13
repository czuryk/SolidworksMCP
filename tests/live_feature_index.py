"""Live: feature_index and insert_at on SW2026.

    python tests/live_feature_index.py --output D:/.../index_a

A plate with about 400 sketched pins (raw COM, about 800 features). In execute_python:
- feature_index() reads the tree (names, types, ids) under 1 s, compared with the walk through ordinary attribute
  reads; a second call returns the kept index;
- insert_at(before='PIN200') adds a sketch and a pin there: made.names are exactly those two, at the place of
  PIN200, and the rollback bar is back at the end (the last feature is not rolled back);
- after an error inside the block the bar is back at the end too.
The report is <output>/report.json.
"""
import json

from live_common import expert, run  # noqa: E402

PINS = 400
BUILD = r"""import json, time
from solidworks_mcp.automation.com_utils import com_get, standard_plane_features, typed
from tests.live_tree_part import ok
started = time.perf_counter()
ok(automation.create_new_part())
doc = automation.app.ActiveDoc
planes = standard_plane_features(automation, doc)
fm = typed(doc.FeatureManager, 'IFeatureManager')
manager = doc.SketchManager


def last():
    return doc.FeatureByPositionReverse(0)


def pin(name, x, y, depth):
    doc.ClearSelection2(True)
    assert planes['Top'].Select2(False, 0)
    manager.InsertSketch(True)
    manager.AddToDB = True
    manager.CreateCircleByRadius(x, y, 0, .0008)
    manager.AddToDB = False
    manager.InsertSketch(True)
    sketch = last()
    sketch.Name = 'SK_' + name
    doc.ClearSelection2(True)
    assert sketch.Select2(False, 0)
    # Merge=False: a pin of its own (merging every pin into the plate took 12.5 min for 400 pins).
    feature = fm.FeatureExtrusion3(True, False, False, 0, 0, depth, 0., False, False, False, False, 0., 0.,
                                   False, False, False, False, False, True, True, 0, 0., False)
    assert feature is not None, name
    feature.Name = name
    doc.ClearSelection2(True)


doc.ClearSelection2(True)
assert planes['Top'].Select2(False, 0)
manager.InsertSketch(True)
manager.AddToDB = True
manager.CreateCornerRectangle(-.05, -.05, 0, .05, .05, 0)
manager.AddToDB = False
manager.InsertSketch(True)
last().Name = 'PLATE_SK'
assert last().Select2(False, 0)
plate = fm.FeatureExtrusion3(True, False, False, 0, 0, .002, 0., False, False, False, False, 0., 0.,
                             False, False, False, False, False, True, True, 0, 0., False)
plate.Name = 'PLATE'
for i in range(ARGS['pins']):
    pin(f'PIN{i}', -.045 + (i % 20) * .0047, -.045 + (i // 20) * .0047, .004)
ok(automation.save_document(ARGS['path']))
print(json.dumps({'features': int(com_get(doc, 'GetFeatureCount')), 'build_sec': round(time.perf_counter() - started, 1)}))
"""
OPEN = r"""import json
from solidworks_mcp.automation.com_utils import com_get
from tests.live_tree_part import ok
ok(automation.open_document(ARGS['path']))
doc = automation.app.ActiveDoc
print(json.dumps({'features': int(com_get(doc, 'GetFeatureCount')), 'reused': ARGS['path']}))
"""
PART = None             # --part: an index part built before (the build takes minutes)
MEASURE = r"""import json, time
from solidworks_mcp.automation.com_utils import com_get, read_scope
started = time.perf_counter()
index = feature_index(refresh=True)
index_ms = (time.perf_counter() - started) * 1000
started = time.perf_counter()
with read_scope(automation):
    walked = [(str(com_get(f, 'Name')), str(com_get(f, 'GetTypeName2'))) for f in automation._walk_features(doc, include_sub=False)]
walk_ms = (time.perf_counter() - started) * 1000
started = time.perf_counter()
again = feature_index()
cached_ms = (time.perf_counter() - started) * 1000
print(json.dumps({'index': index.summary(), 'index_ms': round(index_ms, 1), 'walk_ms': round(walk_ms, 1),
                  'cached_ms': round(cached_ms, 2), 'same_object': again is index,
                  'same_names': index.names == [name for name, _ in walked],
                  'same_types': [e['type'] for e in index.entries] == [kind for _, kind in walked],
                  'ids_unique': len(index.ids()) == len(index), 'pin200': index.position('PIN200')}))
"""
INSERT = r"""import json
from solidworks_mcp.automation.com_utils import com_get, standard_plane_features, typed
planes = standard_plane_features(automation, doc)
fm = typed(doc.FeatureManager, 'IFeatureManager')
manager = doc.SketchManager
with insert_at(before='PIN200') as made:
    doc.ClearSelection2(True)
    assert planes['Top'].Select2(False, 0)
    manager.InsertSketch(True)
    manager.AddToDB = True
    manager.CreateCircleByRadius(.048, .048, 0, .0008)
    manager.AddToDB = False
    manager.InsertSketch(True)
    # While the bar is rolled back FeatureByPositionReverse(0) is the end of the tree, not the new sketch.
    sketch = com_get(doc.Extension, 'GetLastFeatureAdded')
    sketch.Name = 'SK_INSERTED'
    assert sketch.Select2(False, 0)
    feature = fm.FeatureExtrusion3(True, False, False, 0, 0, .003, 0., False, False, False, False, 0., 0.,
                                   False, False, False, False, True, True, True, 0, 0., False)
    feature.Name = 'INSERTED'
index = feature_index()
last = index.feature(index.names[-1])
print(json.dumps({'made': made.features, 'timings_ms': made.timings_ms, 'rolled_forward': made.rolled_forward,
                  'pin200': index.position('PIN200'), 'last': index.names[-1],
                  'last_rolled_back': bool(typed(last, 'IFeature').IsRolledBack())}))
"""
FAILING = r"""import json
from solidworks_mcp.automation.com_utils import typed
try:
    with insert_at(before='PIN100') as made:
        raise RuntimeError('a failed step inside the block')
except RuntimeError as exc:
    error = str(exc)
index = feature_index()
print(json.dumps({'error': error, 'made': made.names,
                  'last_rolled_back': bool(typed(index.feature(index.names[-1]), 'IFeature').IsRolledBack())}))
"""


async def script(code, args=None):
    result, wall, text = await expert('execute_python', {'code': code, **({'args': args} if args else {})},
                                      quiet=True)
    assert result.get('success'), text[:4000]
    return json.loads(result['data']['stdout'].strip().splitlines()[-1]), wall


async def main(output, report, save):
    if PART:
        report['build'], _ = await script(OPEN, {'path': PART})
        try:
            await checks(report, save)
        finally:
            # The reused part is not under the output folder: close it without saving the inserted pins.
            closed, _, _ = await expert('close_document', {'save': False}, quiet=True)
            report['closed_reused'] = bool(closed.get('success'))
        return
    report['build'], _ = await script(BUILD, {'path': str(output / 'index.SLDPRT'), 'pins': PINS})
    await checks(report, save)


async def checks(report, save):
    save()
    assert report['build']['features'] >= 800, report['build']
    report['measure'], _ = await script(MEASURE)
    save()
    measure = report['measure']
    assert measure['index']['method'] == 'FirstFeature/GetNextFeature through IDispatch.Invoke', measure
    assert measure['index_ms'] < 1000, measure
    assert measure['same_object'] and measure['same_names'] and measure['same_types'] and measure['ids_unique'], measure
    report['insert'], wall = await script(INSERT)
    report['insert']['wall_sec'] = wall
    save()
    insert = report['insert']
    assert [item['name'] for item in insert['made']] == ['SK_INSERTED', 'INSERTED'], insert
    # The bar before PIN200 is also before the sketch it absorbed (SK_PIN200, the feature before it at the top of
    # the tree): the new features land before that sketch.
    assert [item['position'] for item in insert['made']] == [measure['pin200'] - 1, measure['pin200']], insert
    assert insert['pin200'] == measure['pin200'] + 2, insert
    assert insert['rolled_forward'] and not insert['last_rolled_back'], insert
    report['failing'], _ = await script(FAILING)
    save()
    assert report['failing']['made'] == [] and not report['failing']['last_rolled_back'], report['failing']
    report['status'] = 'FEATURE_INDEX_PASS'


if __name__ == '__main__':
    import sys
    if '--part' in sys.argv:
        at = sys.argv.index('--part')
        PART = sys.argv[at + 1]
        del sys.argv[at:at + 2]
    run(main, __doc__)
