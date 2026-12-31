"""Live: sweep_checked, extrude_checked with merge=<body> and its guard (F4), and the tree commands of expert_tools on
SW2026.

    python tests/live_sweep_tree.py --output D:/.../sweep_tree_a

Three parts built in <output>:
- sweep.SLDPRT: two named blocks, a 2D path (line, tangent arc R10, line), a 3D spline with two bends and a hairpin. A
  round tube along the spline equals path length x 4 pi; a scoped cut along the 2D path takes exactly 65.708 mm x 4 pi
  of Block1 and nothing of Block2; a rod merged into Block2 only leaves Block1 as it was; the raw sweep of the incident
  (another sketch selected, the path set through ISweepFeatureData.Path) runs along the wrong sketch and the volume
  check names it; the hairpin under a 4 mm tube makes no feature and the answer names the bend and the pieces that do
  not build; extrude_checked merges a post into one of two blocks, and its guard refuses a merge with a body the boss
  does not touch and a scoped cut that splits its body (the part as before), unless expect gives the count;
  create_swept_member still builds through the shared sweep;
- tree.SLDPRT: suppress_features (a cut; a boss with its dependent cut; back with dependents=true and the body name
  given back), set_sketch_plane (a plane at the same place; one 5 mm higher refused with GEOMETRY_CHANGED and put
  back; a sketch whose plane was deleted repaired), group_features (a folder around two features with another between
  them), reorder_feature (a free move, a move before a parent refused, a move that changes the geometry undone from
  the checkpoint with keep_geometry), rollback_to and back;
- tube.SLDPRT: model.tube of a shape program (its sweep is the shared one).
The report is <output>/report.json.
"""
import asyncio
import json
import math
from pathlib import Path

import live_common
from live_common import run  # noqa: E402

_call = live_common.call


async def call(name, arguments, quiet=False):
    """live_common.call that waits while another session holds SolidWorks (SESSION_LEASED; before 6.46.0rc68
    CAD_SESSION_BUSY): other sessions may share SolidWorks, so every step below also names its document."""
    for _ in range(200):
        result, seconds, text = await _call(name, arguments, quiet)
        if result.get('error_name') not in ('CAD_SESSION_BUSY', 'SESSION_LEASED'):
            return result, seconds, text
        await asyncio.sleep(3)
    return result, seconds, text


live_common.call = call


async def expert(name, arguments, quiet=False):
    return await call('expert_tools', {'action': 'call', 'name': name, 'arguments': arguments}, quiet)


async def python(code, path=None):
    """The last stdout line of a script on the part at path (activated first), read as JSON."""
    arguments = {'code': code, **({'document_path': str(path)} if path else {})}
    result, _, text = await expert('execute_python', arguments, True)
    assert result.get('success'), text[:3000]
    data = result.get('data') or {}
    # A long output comes clipped, the whole text is in the file the answer names.
    printed = Path(data['stdout_path']).read_text(encoding='utf-8') if data.get('stdout_path') else data.get('stdout', '')
    return json.loads(printed.strip().splitlines()[-1])

SWEEP = r"""import json, math
from tests.live_tree_part import ok
from solidworks_mcp.automation.com_utils import com_get, typed
from solidworks_mcp.automation import sweep_checked as sc

ok(automation.create_new_part())
doc = automation.app.ActiveDoc
ok(automation.save_document(ARGS['path']))
out = {}


def short(answer):
    keep = ('ok', 'reason', 'feature', 'path_length_mm', 'expected_volume_mm3', 'volume_delta_mm3', 'checks',
            'result_body', 'part_changed', 'selection', 'hint', 'tried', 'merge_with', 'scope_names')
    found = {key: answer.get(key) for key in keep if key in answer}
    if answer.get('problems'):
        found['problems'] = [item.get('check') for item in answer['problems']]
    if answer.get('attempts'):
        found['attempts'] = [item.get('reason') for item in answer['attempts']]
    if answer.get('diagnosis'):
        d = answer['diagnosis']
        found['diagnosis'] = {key: d.get(key) for key in ('cause', 'tightest_bend', 'profile_radius_mm',
                                                          'failed_pieces', 'pieces_build')}
        found['pieces'] = [{key: p.get(key) for key in ('index', 'built', 'min_bend_radius_mm')}
                           for p in d.get('pieces') or []]
    return found


def solids():
    return {name: round(volume(name), 4) for name in sorted(b.Name for b in bodies())}


def sketch2d(name, plane_name, items):
    from solidworks_mcp.automation.shape_native import NativeCompiler
    pl = NativeCompiler(automation, doc).standard_plane(plane_name)
    doc.ClearSelection2(True)
    assert typed(pl, 'IFeature').Select2(False, 0)
    sm = doc.SketchManager
    sm.InsertSketch(True)
    sm.AddToDB = True
    for item in items:
        if item[0] == 'line':
            (x1, y1), (x2, y2) = item[1], item[2]
            sm.CreateLine(x1 / 1e3, y1 / 1e3, 0., x2 / 1e3, y2 / 1e3, 0.)
        else:
            (cx, cy), (sx, sy), (ex, ey), d = item[1], item[2], item[3], item[4]
            sm.CreateArc(cx / 1e3, cy / 1e3, 0., sx / 1e3, sy / 1e3, 0., ex / 1e3, ey / 1e3, 0., d)
    sm.AddToDB = False
    sm.InsertSketch(True)
    typed(last_feature(), 'IFeature').Name = name


outline('B1', 'front', [[(10, -10, 0), (45, -10, 0), (45, 50, 0), (10, 50, 0)]])
extrude_checked('boss', 'B1', end='mid_plane', depth=20, name='B1Boss')
rename_body('B1Boss', 'Block1')
outline('B2', 'front', [[(-5, -5, 0), (5, -5, 0), (5, 5, 0), (-5, 5, 0)]])
extrude_checked('boss', 'B2', end='mid_plane', depth=10, name='B2Boss')
rename_body('B2Boss', 'Block2')
sketch2d('Path2D', 'Front', [('line', (-20, 0), (30, 0)), ('arc', (30, 10), (30, 0), (40, 10), 1),
                             ('line', (40, 10), (40, 40))])
curve('PathA', [(0, 0, 80), (20, 0, 80), (35, 5, 80), (45, 18, 80), (50, 35, 85), (52, 55, 92)])
curve('Wrong', [(0, -40, 30), (0, -30, 30)])
curve('PathTight', [(100, 0, 0), (110, 0, 0), (111.5, 1.5, 0), (110, 3, 0), (100, 3, 0)])
out['start'] = solids()

out['tube'] = short(sweep_checked('boss', 'PathA', diameter=4, name='Tube'))
out['after_tube'] = solids()
out['channel'] = short(sweep_checked('cut', 'Path2D', diameter=4, scope=['Block1'], name='Channel'))
out['after_channel'] = solids()
out['rod'] = short(sweep_checked('boss', 'Path2D', diameter=3, merge='Block2', name='Rod'))
out['after_rod'] = solids()
features = int(com_get(doc, 'GetFeatureCount'))
out['tight'] = short(sweep_checked('boss', 'PathTight', diameter=4, piece_mm=8, name='Hairpin'))
out['after_tight'] = [solids(), int(com_get(doc, 'GetFeatureCount')) - features]
out['taken'] = short(sweep_checked('boss', 'PathA', diameter=2, name='Tube'))

# Raw: another sketch selected, the path only through ISweepFeatureData.Path.
doc.ClearSelection2(True)
typed(feature('Wrong'), 'IFeature').Select2(False, 0)
manager = typed(doc.FeatureManager, 'IFeatureManager')
data = manager.CreateDefinition(17)
data.Path = typed(feature('PathA'), 'IFeature')
data.CircularProfile = True
data.CircularProfileDiameter = 0.004
data.Merge = False
data.FeatureScope = True
data.AutoSelect = True
before = sum(solids().values())
raw = manager.CreateFeature(data)
doc.ClearSelection2(True)
made = sum(solids().values()) - before
geometry = sc.path_geometry(feature('PathA'))
out['cur09'] = {'made_mm3': round(made, 4), 'path_mm': round(geometry['length_mm'], 4),
                'problem': sc.volume_problem('boss', False, made, geometry['length_mm'] * math.pi * 4)}
if raw is not None:
    automation._delete_feature_object(doc, raw, str(com_get(raw, 'Name')))
out['after_cur09'] = solids()

# extrude_checked: merge with one body, the guard.
# The post stands on the top of Block2 (z = 5) and reaches into Block1 (x 10..15): it touches both.
plane('PL5', axis='z', value=5)
outline('POST', 'PL5', [[(0, 1, 5), (15, 1, 5), (15, 4, 5), (0, 4, 5)]])
out['merge_one'] = short(extrude_checked('boss', 'POST', end='blind', depth=3, toward=(0, 0, 1), merge='Block1',
                                         name='PostBoss'))
out['after_merge_one'] = solids()
outline('FAR', 'PL5', [[(70, 20, 5), (80, 20, 5), (80, 30, 5), (70, 30, 5)]])
out['merge_far'] = short(extrude_checked('boss', 'FAR', end='blind', depth=3, toward=(0, 0, 1), merge='Block1',
                                         name='FarBoss'))
out['after_merge_far'] = solids()
plane('PL_SLOT', axis='z', value=12)
outline('SLOT', 'PL_SLOT', [[(26, -12, 12), (28, -12, 12), (28, 52, 12), (26, 52, 12)]])
out['split'] = short(extrude_checked('cut', 'SLOT', end='through_all', toward=(0, 0, -1), scope=['Block1'],
                                     name='Slot'))
out['after_split'] = solids()
out['split_allowed'] = short(extrude_checked('cut', 'SLOT', end='through_all', toward=(0, 0, -1),
                                             scope=['Block1'], expect={'bodies': 4}, name='Slot2'))
out['after_split_allowed'] = solids()

# create_swept_member through the shared sweep: a path on Front starting at the origin along +X.
sketch2d('PathM', 'Front', [('line', (0, 70), (30, 70)), ('arc', (30, 80), (30, 70), (40, 80), 1)])
ok(automation.save_document())
member = automation.create_swept_member(path_sketch='PathM', body_name='Member', checkpoint=False,
                                        profile={'type': 'circle', 'diameter': 3, 'plane': 'Right',
                                                 'center': [0, 70]})
out['member'] = {'success': member.get('success'), 'message': (member.get('message') or '')[:300],
                 'contract': (member.get('data') or {}).get('selection_contract')}
out['after_member'] = solids()
out['path_m'] = round(sc.path_geometry(feature('PathM'))['length_mm'], 4)
ok(automation.save_document())
print(json.dumps(out, default=str))
"""

TREE = r"""import json
from tests.live_tree_part import ok

ok(automation.create_new_part())
doc = automation.app.ActiveDoc
ok(automation.save_document(ARGS['path']))
outline('SK_A', 'top', [[(-20, 0, -20), (20, 0, -20), (20, 0, 20), (-20, 0, 20)]])
extrude_checked('boss', 'SK_A', end='blind', depth=10, toward=(0, 1, 0), name='BossA')
rename_body('BossA', 'BlockA')
plane('PL_HIGH', axis='y', value=10)
outline('SK_C', 'PL_HIGH', [[(-5, 10, -5), (5, 10, -5), (5, 10, 5), (-5, 10, 5)]])
extrude_checked('cut', 'SK_C', end='blind', depth=4, toward=(0, -1, 0), name='CutA')
plane('PL_COPY', axis='y', value=0)
plane('PL_UP', axis='y', value=5)
plane('PL_TMP', axis='y', value=0)
outline('SK_B', 'PL_TMP', [[(30, 0, -5), (40, 0, -5), (40, 0, 5), (30, 0, 5)]])
extrude_checked('boss', 'SK_B', end='blind', depth=6, toward=(0, 1, 0), name='BossB')
rename_body('BossB', 'BlockB')
for index, x in enumerate((60, 80, 100), start=1):
    outline(f'S{index}', 'top', [[(x, 0, 0), (x + 10, 0, 0), (x + 10, 0, 10), (x, 0, 10)]])
    extrude_checked('boss', f'S{index}', end='blind', depth=5, toward=(0, 1, 0), name=f'E{index}')
    rename_body(f'E{index}', f'Pad{index}')
# A slot through Pad2 (scope Pad2), then a post merged into Pad2 across the slot: 440 + 64 - 20 = 484 mm3. Moved before
# the slot, the post is cut by it: 524 - 72 = 452 mm3.
outline('SK_T', 'top', [[(82, 0, 2), (88, 0, 2), (88, 0, 4), (82, 0, 4)]])
extrude_checked('cut', 'SK_T', end='through_all', toward=(0, 1, 0), scope=['Pad2'], name='CutT')
outline('SK_P', 'top', [[(84, 0, 1), (86, 0, 1), (86, 0, 5), (84, 0, 5)]])
extrude_checked('boss', 'SK_P', end='blind', depth=8, toward=(0, 1, 0), merge='Pad2', name='PostP')
ok(automation.save_document())
print(json.dumps({name: round(volume(name), 4) for name in sorted(b.Name for b in bodies())}))
"""

STATE = r"""import json
from solidworks_mcp.automation.com_utils import com_get
names = sorted(b.Name for b in bodies())
out = {'bodies': {name: round(volume(name), 4) for name in names},
       'boxes': {name: [round(v, 3) for v in bbox(name)['min'] + bbox(name)['max']] for name in names},
       'errors': {name: list(error_code(name)) for name in ('SK_B', 'BossB') if exists(name)},
       'path': str(com_get(doc, 'GetPathName'))}
print(json.dumps(out))
"""

DELETE_PLANE = r"""import json
from solidworks_mcp.automation.com_utils import typed
doc.ClearSelection2(True)
typed(feature('PL_TMP'), 'IFeature').Select2(False, 0)
done = bool(typed(doc.Extension, 'IModelDocExtension').DeleteSelection2(4))
doc.ClearSelection2(True)
print(json.dumps({'deleted': done, 'errors': [list(error_code('SK_B')), list(error_code('BossB'))]}))
"""

TUBE = "model.tube('Pipe', [(0, 0, 0), (20, 0, 0), (35, 8, 0), (45, 20, 4)], 2)\n"


def near(a, b, tol=1e-3):
    return a is not None and b is not None and abs(a - b) <= tol


def brief(result):
    data = result.get('data') or {}
    error = data.get('error') or {}
    keep = ('ok', 'reason', 'changed', 'unchanged', 'also_changed', 'failed', 'not_found', 'bodies', 'names_kept',
            'plane', 'previous', 'reverted', 'document_restored', 'geometry_changed', 'folder', 'created', 'members',
            'moved', 'not_moved', 'position', 'at', 'part_changed', 'undo', 'checkpoint', 'changes')
    found = {key: data.get(key) for key in keep if key in data}
    found['success'] = result.get('success')
    found['code'] = error.get('code') if error else None
    found['error_restored'] = error.get('document_restored') if error else None
    found['message'] = (result.get('message') or '')[:300]
    health = data.get('health') or {}
    found['health'] = {key: health.get(key) for key in ('healthy', 'error_count', 'new_count', 'new_errors',
                                                        'new_warnings') if key in health}
    return found


async def main(output, report, save):
    sweep = await python(SWEEP.replace("ARGS['path']", repr(str(output / 'sweep.SLDPRT'))))
    report['sweep'] = sweep
    tree = output / 'tree.SLDPRT'
    tree_start = await python(TREE.replace("ARGS['path']", repr(str(tree))))
    steps = {'start': {'bodies': tree_start}}

    async def step(label, name, arguments):
        result, seconds, _ = await expert(name, {**arguments, 'document_path': str(tree)})
        steps[label] = brief(result)
        steps[label]['sec'] = seconds
        steps[label]['state'] = await python(STATE, tree)

    await step('sup_cut', 'suppress_features', {'names': ['CutA']})
    await step('unsup_cut', 'suppress_features', {'names': ['CutA'], 'state': 'unsuppressed'})
    await step('sup_boss', 'suppress_features', {'names': ['BossA']})
    await step('unsup_boss', 'suppress_features', {'names': ['BossA'], 'state': 'unsuppressed', 'dependents': True})
    await step('plane_same', 'set_sketch_plane', {'sketch': 'SK_A', 'plane': 'PL_COPY'})
    await step('plane_up', 'set_sketch_plane', {'sketch': 'SK_A', 'plane': 'PL_UP'})
    steps['delete_plane'] = await python(DELETE_PLANE, tree)
    await step('repair', 'set_sketch_plane', {'sketch': 'SK_B', 'plane': 'PL_COPY'})
    await step('group', 'group_features', {'names': ['E1', 'E3'], 'folder': 'Pads'})
    await step('reorder_free', 'reorder_feature', {'name': 'E2', 'target': 'BossB', 'where': 'after'})
    await step('reorder_refused', 'reorder_feature', {'name': 'CutA', 'target': 'PL_HIGH', 'where': 'before'})
    await step('reorder_geometry', 'reorder_feature', {'name': 'PostP', 'target': 'CutT', 'where': 'before',
                                                       'keep_geometry': True})
    await step('rollback', 'rollback_to', {'feature': 'CutA'})
    await step('rollback_end', 'rollback_to', {'feature': 'end'})
    report['tree'] = steps
    tube, seconds, text = await call('execute_model_code', {'mode': 'create', 'code': TUBE,
                                                            'output_path': str(output / 'tube.SLDPRT'),
                                                            'observe': False})
    report['tube'] = {'success': tube.get('success'), 'sec': seconds, 'text': text[:400],
                      'state': await python(STATE, output / 'tube.SLDPRT') if tube.get('success') else None}
    s, t = sweep, steps
    area4, area3 = 4 * math.pi, 2.25 * math.pi
    path2d = 50 + 5 * math.pi + 30
    checks = {
        'sweep: a round tube along the 3D spline is its length x 4 pi and the body takes the name Tube':
            s['tube']['ok'] is True and near(s['tube']['volume_delta_mm3'], s['tube']['path_length_mm'] * area4, .05)
            and s['after_tube'].get('Tube') is not None and s['tube']['selection'] == 'sketch_feature' and
            set(s['tube']['checks']) >= {'volume_path', 'along_path', 'guard'},
        'sweep: a scoped cut along the 2D path takes 65.708 mm x 4 pi of Block1 and nothing of Block2':
            s['channel']['ok'] is True and near(s['channel']['path_length_mm'], path2d, .001) and
            near(s['after_channel']['Block1'], 42000 - (20 + 5 * math.pi + 30) * area4, .01) and
            s['after_channel']['Block2'] == 1000.0,
        'sweep: a rod merged into Block2 only: Block2 grows by the rod outside it, Block1 stays':
            s['rod']['ok'] is True and s['rod']['merge_with'] == ['Block2'] and
            near(s['after_rod']['Block2'], 1000 + path2d * area3 - 10 * area3, .05) and
            s['after_rod']['Block1'] == s['after_channel']['Block1'] and 'Rod' not in s['after_rod'],
        'sweep: the hairpin under a 4 mm tube makes no feature; the answer names the bend and the failing pieces':
            s['tight']['ok'] is False and s['tight']['reason'] == 'NO_FEATURE' and
            s['tight']['diagnosis']['cause'] == 'BEND_TIGHTER_THAN_PROFILE' and
            s['tight']['diagnosis']['tightest_bend']['radius_mm'] < 2 and bool(s['tight']['diagnosis']['failed_pieces'])
            and s['after_tight'][0] == s['after_rod'] and s['after_tight'][1] == 0,
        'sweep: a feature name in use is refused before anything is built': s['taken']['reason'] == 'NAME_TAKEN',
        'sweep: the raw sweep runs along the selected sketch (10 mm x 4 pi) and the volume check names it':
            near(s['cur09']['made_mm3'], 10 * area4, .01) and s['cur09']['problem'] is not None and
            s['after_cur09'] == s['after_rod'],
        'extrude_checked: merge=Block1 joins the post to Block1 only':
            s['merge_one']['ok'] is True and s['after_merge_one']['Block2'] == s['after_rod']['Block2'] and
            s['after_merge_one']['Block1'] > s['after_rod']['Block1'],
        'extrude_checked: a merge with a body the boss does not touch is refused (NEW_BODIES), the part as before':
            s['merge_far']['ok'] is False and set(s['merge_far']['attempts']) <= {'NEW_BODIES', 'NO_FEATURE'} and
            'NEW_BODIES' in s['merge_far']['attempts'] and s['after_merge_far'] == s['after_merge_one'],
        'extrude_checked: a scoped cut that splits its body is refused, and accepted with expect bodies':
            s['split']['ok'] is False and 'NEW_BODIES' in s['split']['attempts'] and
            s['after_split'] == s['after_merge_one'] and s['split_allowed']['ok'] is True and
            len(s['after_split_allowed']) == 4,
        'create_swept_member builds through the shared sweep (the path feature selected, mark 4)':
            s['member']['success'] is True and (s['member']['contract'] or {}).get('path_selection') ==
            'sketch_feature' and near(s['after_member'].get('Member'), s['path_m'] * area3, .05),
        'suppress_features: a cut suppressed and back, the body keeps its name':
            t['sup_cut']['success'] and t['sup_cut']['changed'] == ['CutA'] and
            t['sup_cut']['state']['bodies'].get('BlockA') == 16000.0 and t['unsup_cut']['success'] and
            t['unsup_cut']['state']['bodies'].get('BlockA') == 15600.0 and bool(t['sup_cut'].get('undo')),
        'suppress_features: a boss takes its dependent cut along; back with dependents, BlockA has its name again':
            t['sup_boss']['success'] and t['sup_boss'].get('also_changed') == ['CutA'] and
            'BlockA' not in t['sup_boss']['state']['bodies'] and t['unsup_boss']['success'] and
            t['unsup_boss']['state']['bodies'].get('BlockA') == 15600.0,
        'set_sketch_plane: a plane at the same place keeps the geometry':
            t['plane_same']['success'] and t['plane_same']['state']['bodies'] == t['unsup_boss']['state']['bodies'],
        'set_sketch_plane: a plane 5 mm higher is refused (GEOMETRY_CHANGED) and the sketch put back':
            t['plane_up']['code'] == 'GEOMETRY_CHANGED' and t['plane_up'].get('part_changed') is False and
            t['plane_up']['state']['boxes'] == t['plane_same']['state']['boxes'],
        'set_sketch_plane: a sketch whose plane was deleted is repaired, its errors gone, the body the same':
            steps['delete_plane']['deleted'] and steps['delete_plane']['errors'][0][0] != 0 and
            t['repair']['success'] and t['repair']['state']['errors'] == {'SK_B': [0, False], 'BossB': [0, False]}
            and t['repair']['state']['bodies'] == t['plane_up']['state']['bodies'],
        'group_features: E1 and E3 with E2 between them end in one folder, the geometry the same':
            t['group']['success'] and t['group']['created'] and set(t['group']['members']) >= {'E1', 'E3'} and
            'E2' not in t['group']['members'] and t['group']['state']['bodies'] == t['repair']['state']['bodies'],
        'reorder_feature: a free move is made; a move before its plane is refused and changes nothing':
            t['reorder_free']['success'] and t['reorder_refused']['code'] == 'REFUSED' and
            t['reorder_refused']['state']['bodies'] == t['reorder_free']['state']['bodies'],
        'reorder_feature: a move that cuts the post is undone from the checkpoint with keep_geometry':
            t['reorder_geometry']['code'] == 'GEOMETRY_CHANGED' and t['reorder_geometry'].get('document_restored')
            is True and t['reorder_geometry'].get('error_restored') is True and
            t['reorder_geometry']['state']['bodies'] == t['reorder_refused']['state']['bodies'],
        'rollback_to: before the cut BlockA is whole; back at the end it is cut again':
            t['rollback']['success'] and t['rollback']['state']['bodies'].get('BlockA') == 16000.0 and
            t['rollback_end']['success'] and t['rollback_end']['state']['bodies'].get('BlockA') == 15600.0,
        'model.tube builds through the shared sweep': report['tube']['success'] is True,
    }
    report['checks'] = checks
    report['status'] = 'PASSED' if all(checks.values()) else 'FAILED: ' + ', '.join(
        name for name, value in checks.items() if not value)
    save()


if __name__ == '__main__':
    run(main, __doc__)
