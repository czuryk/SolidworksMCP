"""Live: body names kept through Booleans, copies and mirrors, and names lost to features reported (6.46.0rc44) on
SW2026.

    python tests/live_body_names.py --output D:/.../names_a

One part, names.SLDPRT, built in <output> by three scripts:
- the plan's acceptance: a tube R3 through the named block Shell 40 x 20 x 30, subtracted with combine(keep_name=True):
  Shell keeps its name and loses pi 9 x 30 = 848.2300 mm3; copy_body gives the copy its name (ShellCopy, the same
  volume);
- mirror_bodies about Right: two blocks become Left_mirror and Far_mirror with their volumes (SolidWorks names
  the mirrors Mirror1[1] and [2] in an order of its own); a block touching Right merges and doubles under its own
  name; a mirror about the top face of Left (y 10) lies at y 15..20; the default names taken are refused before
  anything is built; with merge a mirror off its source is NO_FEATURE;
- the second script names a raw boss Raw (IBody2.Name), the third suppresses and unsuppresses that boss (raw
  EditSuppress2, EditUnsuppressDependent2) and its cut: the server's changes name the lost name
  (name_lost [{was: Raw, now: Cut-Extrude1}]) and say how to give it back.
The report is <output>/report.json.
"""
import json
import math

from live_common import expert, run  # noqa: E402

BUILD = r"""import json
from solidworks_mcp.automation.com_utils import com_get, typed
out = {}
automation.create_new_part()
doc = automation.app.ActiveDoc
automation.save_document(ARGS['part'])


def keep(answer):
    keys = ('ok', 'reason', 'feature', 'mirrors', 'merged', 'volumes_mm3', 'names', 'hint', 'result_body', 'bodies',
            'name_kept')
    return {k: answer.get(k) for k in keys if k in answer}


def block(name, x0, x1, z0, z1, h):
    outline(name + '_SK', 'top', [[(x0, 0, z0), (x1, 0, z0), (x1, 0, z1), (x0, 0, z1)]])
    return extrude_checked('boss', name + '_SK', end='blind', depth=h, toward=(0, 1, 0), name=name).get('ok')


out['shell'] = block('Shell', -20, 20, -15, 15, 20)
outline('TUBE_SK', 'front', [[{'circle': [(0, 10, 0), 3]}]])
out['tube'] = extrude_checked('boss', 'TUBE_SK', end='mid_plane', depth=40, toward=(0, 0, 1), name='Tube').get('ok')
out['tube_volume'] = round(volume('Tube'), 4)
before = volume('Shell')
out['subtract'] = keep(combine('subtract', ['Shell', 'Tube'], keep_name=True))
out['shell_removed_mm3'] = round(before - volume('Shell'), 4) if body('Shell') is not None else None
out['copy'] = keep(copy_body('Shell', 'ShellCopy', translate=(0, 0, 80)))
out['copy_volume'] = round(volume('ShellCopy'), 4) if body('ShellCopy') is not None else None
out['blocks'] = [block('Left', -60, -40, 30, 40, 10), block('Far', -90, -70, 50, 60, 5),
                 block('Touch', -10, 0, 50, 70, 4), block('Gap', -60, -50, 80, 90, 3)]
out['two'] = keep(mirror_bodies(['Left', 'Far'], 'Right'))
out['merge'] = keep(mirror_bodies('Touch', 'Right', merge=True))
out['merge_off'] = keep(mirror_bodies('Gap', 'Right', merge=True))
hit = ray_cast([(-50, 50, 35)], [(0, -1, 0)], faces=True, bodies=['Left'])[0]
out['face'] = keep(mirror_bodies('Far', hit, names=['FarUp'], name='MIRROR_UP'))
out['far_up_box'] = bbox('FarUp') if body('FarUp') is not None else None
out['taken'] = keep(mirror_bodies('Left', 'Right'))
out['bodies'] = {str(com_get(b, 'Name')): round(volume(b), 4) for b in bodies('solid')}
automation.save_document(ARGS['part'])
print(json.dumps(out, default=str))
"""
RAW = r"""import json
from solidworks_mcp.automation.com_utils import com_get, typed
from solidworks_mcp.automation.feature_health import native
doc = automation.app.ActiveDoc
fm = native(doc.FeatureManager, 'IFeatureManager')
outline('RAW_SK', 'top', [[(100, 0, -5), (120, 0, -5), (120, 0, 5), (100, 0, 5)]])
doc.ClearSelection2(True)
native(feature('RAW_SK'), 'IFeature').Select2(False, 0)
boss = fm.FeatureExtrusion3(True, False, False, 0, 0, 0.01, 0.0, False, False, False, False, 0.0, 0.0, False, False,
                            False, False, False, True, True, 0, 0.0, False)
typed(boss, 'IFeature').Name = 'RAW_BOSS'
outline('RAWCUT_SK', 'top', [[(108, 0, -2), (112, 0, -2), (112, 0, 2), (108, 0, 2)]])
doc.ClearSelection2(True)
native(feature('RAWCUT_SK'), 'IFeature').Select2(False, 0)
cut = fm.FeatureCut4(True, False, False, 6, 0, 0.04, 0.0, False, False, False, False, 0.0, 0.0, False, False,
                     False, False, False, False, True, False, False, False, 0, 0.0, False, False)
doc.ClearSelection2(True)
raw = [str(com_get(b, 'Name')) for b in bodies('solid') if str(com_get(b, 'Name')) not in ARGS['known']]
typed(body(raw[0]), 'IBody2').Name = 'Raw'
automation.save_document(ARGS['part'])
print(json.dumps({'cut': str(com_get(cut, 'Name')), 'was': raw}))
"""
ROUND_TRIP = r"""import json
from solidworks_mcp.automation.com_utils import com_get, typed
from solidworks_mcp.automation.feature_health import native
doc = automation.app.ActiveDoc
model = typed(doc, 'IModelDoc2')
for unsuppress in (False, True):
    doc.ClearSelection2(True)
    native(feature('RAW_BOSS'), 'IFeature').Select2(False, 0)
    model.EditUnsuppressDependent2() if unsuppress else model.EditSuppress2()
doc.ClearSelection2(True)
automation.save_document(ARGS['part'])
print(json.dumps({'bodies': sorted(str(com_get(b, 'Name')) for b in bodies('solid'))}))
"""


def close(value, expected, tolerance):
    return value is not None and abs(float(value) - expected) <= tolerance


async def script(code, args):
    result, seconds, text = await expert('execute_python', {'code': code, 'args': args, 'execution_timeout_sec': 600})
    data = result.get('data') or {}
    if not result.get('success'):
        raise RuntimeError(text[:4000])
    return json.loads(data['stdout'].strip().splitlines()[-1]), data.get('changes') or {}, text, seconds


async def main(output, report, save):
    part = str(output / 'names.SLDPRT')
    try:
        facts, _, _, seconds = await script(BUILD, {'part': part})
        raw, raw_changes, _, _ = await script(RAW, {'part': part, 'known': sorted(facts['bodies'])})
        trip, changes, text, _ = await script(ROUND_TRIP, {'part': part})
    except RuntimeError as exc:
        report.update(status='FAILED', error=str(exc))
        return
    report.update(seconds=seconds, facts=facts, raw=raw, raw_changes=raw_changes, trip=trip, changes=changes)
    two = facts['two'].get('mirrors') or []
    checks = {
        'tube_subtracted_name_kept': facts['subtract'].get('ok') is True and 'Shell' in facts['bodies'] and
        'Tube' not in facts['bodies'] and close(facts['shell_removed_mm3'], math.pi * 9 * 30, 0.01),
        'copy_named': facts['copy'].get('ok') is True and facts['copy'].get('result_body') == 'ShellCopy' and
        close(facts['copy_volume'], facts['bodies'].get('Shell'), 1e-4),
        'two_mirrors_named': sorted((item['source'], item['body'], item['volume_mm3']) for item in two) ==
        [('Far', 'Far_mirror', 1000.0), ('Left', 'Left_mirror', 2000.0)],
        'merge_doubles_under_its_name': facts['merge'].get('merged') == ['Touch'] and
        facts['merge'].get('volumes_mm3') == {'Touch': 1600.0},
        'merge_off_source_refused': facts['merge_off'].get('reason') == 'NO_FEATURE' and
        'touch' in (facts['merge_off'].get('hint') or ''),
        'mirror_about_a_face': facts['face'].get('ok') is True and facts['face'].get('feature') == 'MIRROR_UP' and
        facts['far_up_box'] is not None and close(facts['far_up_box']['min'][1], 15, 1e-4) and
        close(facts['far_up_box']['max'][1], 20, 1e-4),
        'default_names_taken_refused': facts['taken'].get('reason') == 'NAME_TAKEN' and
        facts['taken'].get('names') == ['Left_mirror'],
        'raw_name_is_no_loss': 'name_lost' not in raw_changes,
        'round_trip_names_the_lost_name': changes.get('name_lost') == [{'was': 'Raw', 'now': raw.get('cut')}] and
        'lost its own name' in text,
    }
    report['checks'] = checks
    report['status'] = 'PASSED' if all(checks.values()) else 'FAILED'
    for name, ok in checks.items():
        print(('ok  ' if ok else 'FAIL'), name, flush=True)
    save()


if __name__ == '__main__':
    run(main, __doc__)
