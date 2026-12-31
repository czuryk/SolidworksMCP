"""Live: the server's own walks of the feature tree through feature_index.tree_entries (6.44.0rc5) on SW2026.

    python tests/live_tree_walks.py --output D:/.../walks_a [--part <index.SLDPRT of tests/live_feature_index.py>]

A copy of the 819-feature part of tests/live_feature_index.py (built when --part is not given, which takes minutes):
- the walks as they were before (kept in this file) against the new ones: feature_inventory, all_names,
  feature_issues and the tree of feature_health answer the same, faster;
- tree_rolled_back reads FeatureByPositionReverse(0): False with the bar at the end, True with it before PIN200,
  milliseconds where the old walk outside a command scope took seconds;
- the expert list_features answers what the old loop answered;
- delete_features of PIN398 deletes it and its sketch.
The dependency part of tests/live_tree_part.py with B_BOX deleted (allow_cascade): E_SK on its face is broken and
absorbed by E_BOSS, so the old walk named it twice; feature_issues and rebuild_failures name every broken feature
once, as GetWhatsWrong does, and feature_health lists a dangling sketch once.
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
doc = automation.app.ActiveDoc
print(json.dumps({'features': int(com_get(doc, 'GetFeatureCount')), 'path': ARGS['path']}))
"""
OLD = r"""
# The walks as they were before 6.44.0rc5.
def old_inventory():
    return {str(com_get(f, 'Name')): str(com_get(f, 'GetTypeName2')) for f in automation._walk_features(doc)}


def old_issues():
    issues = []
    for feature in automation._walk_features(doc):
        code, warning = typed(feature, 'IFeature').GetErrorCode2()
        if code:
            issues.append({'feature': str(com_get(feature, 'Name')), 'code': code, 'warning': bool(warning)})
    return issues


def old_names():
    return list(dict.fromkeys(str(com_get(f, 'Name')) for f in automation._walk_features(doc)))


def old_tree():
    return [(str(com_get(f, 'Name')), str(com_get(f, 'GetTypeName2', default='') or ''))
            for f in automation._walk_features(doc, include_sub=False)]


def old_rolled_back():
    last = None
    for feature in automation._walk_features(doc, include_sub=False):
        last = feature
    return bool(typed(last, 'IFeature').IsRolledBack())
"""
MEASURE = r"""import json, time
from solidworks_mcp.automation import feature_graph, feature_health
from solidworks_mcp.automation.com_utils import com_get, read_scope, typed
from solidworks_mcp.automation.delivery_check import feature_issues
from solidworks_mcp.automation.feature_index import tree_entries
from solidworks_mcp.automation.shape_parametric import feature_inventory
doc = sw.ActiveDoc
out = {'feature_count': int(com_get(doc, 'GetFeatureCount'))}


def timed(label, function):
    started = time.perf_counter()
    value = function()
    out[label + '_ms'] = round((time.perf_counter() - started) * 1000, 1)
    return value
""" + OLD + r"""
with read_scope(automation):
    old = {'inventory': timed('old_inventory', old_inventory), 'issues': timed('old_issues', old_issues),
           'names': timed('old_names', old_names), 'tree': timed('old_tree', old_tree)}
    new = {'inventory': timed('new_inventory', lambda: feature_inventory(automation, doc)),
           'issues': timed('new_issues', lambda: feature_issues(automation, doc)),
           'names': timed('new_names', lambda: feature_graph.all_names(automation, doc)),
           'tree': timed('new_tree', lambda: [(name, kind) for name, _, kind in feature_health.tree(automation, doc)[0]])}
for key in old:
    out[key + '_same'] = old[key] == new[key]
out['inventory_order_same'] = list(old['inventory']) == list(new['inventory'])
out['inventory_size'] = len(new['inventory'])
entries = tree_entries(automation, doc)
out.update(method=entries.method, entries=len(entries), sub_entries=sum(1 for e in entries if e.parent is not None),
           walk_ms=entries.elapsed_ms)
del entries
# feature_health with the sketch relations: 8.5 s in all on this part before 6.44.0rc5 (outputs/mcp644b3/probe_a).
health = timed('health_sketch_relations', lambda: feature_health.feature_health(automation, doc, sketch_relations=True))
out['health_timings'] = health['timings_ms']
# Outside a command scope, as delete_features asks it.
out['old_rolled_back'] = timed('old_rolled_back_outside_scope', old_rolled_back)
out['new_rolled_back'] = timed('new_rolled_back_outside_scope', lambda: feature_graph.tree_rolled_back(automation, doc))
print(json.dumps(out))
"""
ROLLED = r"""import json
from solidworks_mcp.automation import feature_graph
from solidworks_mcp.automation.com_utils import com_get, typed
doc = sw.ActiveDoc
fm = typed(doc.FeatureManager, 'IFeatureManager')
out = {'at_end': feature_graph.tree_rolled_back(automation, doc)}
assert fm.EditRollback(3, 'PIN200')
try:
    out['rolled'] = feature_graph.tree_rolled_back(automation, doc)
    out['last_name'] = str(com_get(com_get(doc, 'FeatureByPositionReverse', 0), 'Name'))
finally:
    out['forward'] = bool(fm.EditRollback(1, ''))
out['after'] = feature_graph.tree_rolled_back(automation, doc)
print(json.dumps(out))
"""
OLD_LIST = r"""import json, time
from solidworks_mcp.automation.com_utils import com_get
doc = sw.ActiveDoc
# The loop of the list_features tool before 6.44.0rc5, outside a command scope as it ran.
started = time.perf_counter()
features = []
feat = com_get(doc, 'FirstFeature', default=None)
while feat is not None:
    kind = com_get(feat, 'GetTypeName2', default=None)
    features.append({'name': com_get(feat, 'Name', default='<unknown>'), 'type': kind,
                     'suppressed': bool(com_get(feat, 'IsSuppressed', default=False))})
    feat = com_get(feat, 'GetNextFeature', default=None)
print(json.dumps({'old_ms': round((time.perf_counter() - started) * 1000), 'features': features}))
"""
TREE = r"""import json
from solidworks_mcp.automation.com_utils import com_get
from tests.live_tree_part import build
doc = build(automation, ARGS['path'])
print(json.dumps({'features': int(com_get(doc, 'GetFeatureCount')), 'path': ARGS['path']}))
"""
ISSUES = r"""import json
from solidworks_mcp.automation.com_utils import com_get, read_scope, typed
from solidworks_mcp.automation.delivery_check import feature_issues
from solidworks_mcp.automation.feature_health import feature_health, whats_wrong
from solidworks_mcp.automation.shape_parametric import rebuild_failures
doc = sw.ActiveDoc
""" + OLD + r"""

def old_failures():
    found = []
    for feature in automation._walk_features(doc):
        code, warning = typed(feature, 'IFeature').GetErrorCode2()
        if code:
            found.append([str(com_get(feature, 'Name')), str(com_get(feature, 'GetTypeName2', default=''))])
    return found


with read_scope(automation):
    out = {'old': old_issues(), 'new': feature_issues(automation, doc),
           'whats_wrong': [item['feature'] for item in whats_wrong(automation, doc)],
           'old_failures': old_failures(),
           'new_failures': [[item['feature'], item['type']] for item in rebuild_failures(automation, doc, limit=50)]}
health = feature_health(automation, doc, sketch_relations=True)
scoped = feature_health(automation, doc, scope={'names': ['E_BOSS']})
out.update(dangling=[item['feature'] for item in health['missing_refs'] if item['kind'] == 'dangling_relations'],
           scoped_errors=[item['feature'] for item in scoped['errors'] + scoped['warnings']])
print(json.dumps(out))
"""


async def script(code, args=None):
    result, wall, text = await expert('execute_python', {'code': code, **({'args': args} if args else {})},
                                      quiet=True)
    assert result.get('success'), text[:4000]
    data = result['data']
    # A list of 800 features is more than an answer carries: the whole output is in the file then.
    printed = Path(data['stdout_path']).read_text(encoding='utf-8') if data.get('stdout_path') else data['stdout']
    return json.loads(printed.strip().splitlines()[-1]), wall


async def main(output, report, save):
    path = output / 'walks.SLDPRT'
    if PART:
        shutil.copy2(PART, path)
        report['part'], _ = await script(OPEN, {'path': str(path)})
    else:
        report['part'], _ = await script(BUILD, {'path': str(path), 'pins': PINS})
    save()
    try:
        await large_tree(report, save)
    finally:
        await close_and_delete(report, save, 'part', path)
    tree = output / 'tree.SLDPRT'
    report['tree'], _ = await script(TREE, {'path': str(tree)})
    save()
    try:
        await broken_tree(report, save)
    finally:
        await close_and_delete(report, save, 'tree', tree)
    report['status'] = 'TREE_WALKS_PASS'


async def close_and_delete(report, save, label, path):
    """Close the active part without saving, then delete its file and history."""
    closed, _, _ = await expert('close_document', {'save': False}, quiet=True)
    report[label + '_closed'] = bool(closed.get('success'))
    if report[label + '_closed']:
        path.unlink(missing_ok=True)
        shutil.rmtree(path.parent / '.solidworks-mcp-history', ignore_errors=True)
        report[label + '_deleted'] = not path.exists()
    save()


async def large_tree(report, save):
    assert report['part']['features'] >= 800, report['part']
    report['measure'], _ = await script(MEASURE)
    save()
    measure = report['measure']
    assert measure['method'] == 'FirstFeature/GetNextFeature through IDispatch.Invoke', measure
    assert all(measure[key + '_same'] for key in ('inventory', 'issues', 'names', 'tree')), measure
    assert measure['inventory_order_same'] and measure['sub_entries'] > 400, measure
    for key in ('inventory', 'issues', 'names', 'tree'):
        assert measure[f'new_{key}_ms'] < measure[f'old_{key}_ms'], (key, measure)
    assert measure['health_sketch_relations_ms'] < 8500, measure
    assert measure['old_rolled_back'] is False and measure['new_rolled_back'] is False, measure
    assert measure['new_rolled_back_outside_scope_ms'] < 100, measure

    report['rolled'], _ = await script(ROLLED)
    save()
    rolled = report['rolled']
    assert rolled == {'at_end': False, 'rolled': True, 'last_name': 'PIN399', 'forward': True, 'after': False}, rolled

    old_list, _ = await script(OLD_LIST)
    listed, wall, text = await expert('list_features', {}, quiet=True)
    assert listed.get('success'), text[:2000]
    new_list = listed['data']['features']
    report['list_features'] = {'old_ms': old_list['old_ms'], 'tool_wall_sec': wall, 'count': len(new_list),
                               'same': [{**item, 'type': item['type'] or '<unknown>'} for item in old_list['features']]
                               == new_list}
    save()
    assert report['list_features']['same'] and len(new_list) == measure['feature_count'], report['list_features']

    leaf, wall, text = await expert('delete_features', {'names': ['PIN398'], 'checkpoint': False}, quiet=True)
    assert leaf.get('success'), text[:3000]
    report['delete_leaf'] = {'deleted': leaf['data']['deleted'], 'broken_count': leaf['data']['broken_count'],
                             'timings_ms': leaf['data']['timings_ms'], 'wall_sec': wall}
    save()
    assert sorted(report['delete_leaf']['deleted']) == ['PIN398', 'SK_PIN398'], report['delete_leaf']
    assert report['delete_leaf']['broken_count'] == 0, report['delete_leaf']


async def broken_tree(report, save):
    deleted, wall, text = await expert('delete_features', {'names': ['B_BOX'], 'allow_cascade': True,
                                                           'checkpoint': False}, quiet=True)
    assert deleted.get('success'), text[:3000]
    report['delete_box'] = {key: deleted['data'][key] for key in ('deleted', 'broken', 'timings_ms')}
    report['delete_box']['wall_sec'] = wall
    save()
    assert report['delete_box']['broken'], report['delete_box']
    report['issues'], _ = await script(ISSUES)
    issues = report['issues']
    names = [item['feature'] for item in issues['new']]
    # What the old walk named twice: an absorbed sketch with an error or a warning (listed, not required).
    issues['old_repeats'] = len(issues['old']) - len(list(dict.fromkeys(item['feature'] for item in issues['old'])))
    save()
    # The same features as the old walk, in tree order, each once: E_SK (a warning, its face is gone) came twice.
    assert names == list(dict.fromkeys(item['feature'] for item in issues['old'])), issues
    assert issues['old_repeats'] == 1 and names.count('E_SK') == 1, issues
    assert set(report['delete_box']['broken']) <= set(names), issues
    # What's Wrong lists them too, but not a warning a feature inherits from its sketch (E_BOSS from E_SK).
    issues['not_in_whats_wrong'] = sorted(set(names) - set(issues['whats_wrong']))
    save()
    assert set(issues['whats_wrong']) <= set(names), issues
    assert [tuple(item) for item in issues['new_failures']] == list(dict.fromkeys(
        tuple(item) for item in issues['old_failures'])), issues
    assert len(issues['dangling']) == len(set(issues['dangling'])), issues
    # The scope of E_BOSS holds the sketch it absorbed.
    assert issues['scoped_errors'] == ['E_SK'], issues


if __name__ == '__main__':
    import sys
    if '--part' in sys.argv:
        at = sys.argv.index('--part')
        PART = sys.argv[at + 1]
        del sys.argv[at:at + 2]
    run(main, __doc__)
