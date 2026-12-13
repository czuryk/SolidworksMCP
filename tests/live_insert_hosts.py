"""Live: insert_and_pocket through two host bodies (6.46.0rc32) on SW2026.

    python tests/live_insert_hosts.py --output D:/.../hosts_a

One part, hosts.SLDPRT, built in <output>: two blocks PanelL (x -20..0) and PanelR (x 0..20), both y 0..20 and
z -10..10, touching at x = 0. A square outline 12 x 12 across the seam on the top plane, floor 5 mm deep: one insert
joined from a piece of each block, a pocket in each block with 0.10 mm at the walls, the checks against both blocks,
both blocks keep their names. The insert is (12 - 2 x 0.03)^2 x 5 mm3, the pockets together (12 - 0.06 + 0.2)^2 x 5.
A second call with an outline that misses PanelR is refused and leaves the part as it was.
The report is <output>/report.json.
"""
import json

from live_common import expert, run  # noqa: E402

SCRIPT = r"""import json
from solidworks_mcp.automation.com_utils import com_get, typed
automation.create_new_part()
doc = automation.app.ActiveDoc
automation.save_document(ARGS['part'])


def vols():
    return {str(com_get(b, 'Name')): round(float(typed(b, 'IBody2').GetMassProperties(1.0)[3]) * 1e9, 4)
            for b in automation._get_solid_bodies(doc) or []}


outline('L_SK', 'top', [[(-20, 0, -10), (0, 0, -10), (0, 0, 10), (-20, 0, 10)]])
extrude_checked('boss', 'L_SK', end='blind', depth=20, toward=(0, 1, 0), name='PanelL')
outline('R_SK', 'top', [[(0, 0, -10), (20, 0, -10), (20, 0, 10), (0, 0, 10)]])
extrude_checked('boss', 'R_SK', end='blind', depth=20, toward=(0, 1, 0), name='PanelR')
out = {'start': vols()}
plane('PL20', axis='y', value=20)
square = [(-6, 20, -6), (6, 20, -6), (6, 20, 6), (-6, 20, 6)]
r = insert_and_pocket(['PanelL', 'PanelR'], square, 'PL20', 5, names={'insert': 'Plug', 'pocket': 'Seat'})
keep = ('ok', 'reason', 'step', 'insert', 'pocket', 'host', 'hosts', 'volumes', 'features', 'part_changed', 'hint',
        'hosts_missed')
out['two'] = {k: r.get(k) for k in keep if k in r}
checks = r.get('checks') or {}
out['checks'] = {k: checks.get(k) for k in ('passed', 'failed', 'overlap_mm3', 'insertion', 'walls', 'thickness',
                                            'hosts')}
out['after'] = vols()
# An outline that lies over PanelL only, named as if it crossed both: the piece of PanelR is empty.
before = vols()
r = insert_and_pocket(['PanelL', 'PanelR'], [(-16, 20, -3), (-10, 20, -3), (-10, 20, 3), (-16, 20, 3)], 'PL20', 5,
                      names={'insert': 'Plug2', 'pocket': 'Seat2'})
out['misses_one'] = {k: r.get(k) for k in keep if k in r}
out['misses_one_unchanged'] = vols() == before
automation.save_document(ARGS['part'])
print(json.dumps(out, default=str))
"""


def ok(report, label, condition, detail=None):
    report.setdefault('checks', {})[label] = bool(condition)
    if not condition:
        report.setdefault('failed', []).append({'check': label, 'detail': detail})


async def main(output, report, save):
    part = str(output / 'hosts.SLDPRT')
    result, seconds, text = await expert('execute_python', {'code': SCRIPT, 'args': {'part': part}}, True)
    report['seconds'] = seconds
    assert result.get('success'), text[:3000]
    out = json.loads((result.get('data') or {}).get('stdout', '').strip().splitlines()[-1])
    report['result'] = out
    two, checks = out['two'], out['checks']
    insert = (12 - .06) ** 2 * 5
    pocket = (12 - .06 + .2) ** 2 * 5
    volumes = two.get('volumes') or {}
    ok(report, 'built', two.get('ok') and two.get('hosts') == ['PanelL', 'PanelR'], two)
    ok(report, 'insert_volume', abs((volumes.get('insert_mm3') or 0) - insert) < .01, volumes)
    ok(report, 'pockets_volume', abs((volumes.get('host_removed_mm3') or 0) - pocket) < .01, volumes)
    ok(report, 'checks_passed', checks.get('passed') and checks.get('hosts') == ['PanelL', 'PanelR'], checks)
    walls = checks.get('walls') or {}
    ok(report, 'clearance', abs((walls.get('gap_min_mm') or 0) - .1) < .002 and not walls.get('misses'), walls)
    ok(report, 'names_kept', {'PanelL', 'PanelR', 'Plug'} <= set(out['after']), out['after'])
    ok(report, 'one_insert', len(out['after']) == 3, out['after'])
    ok(report, 'miss_refused', out['misses_one'].get('reason') == 'HOST_NOT_UNDER_OUTLINE' and
       out['misses_one'].get('hosts_missed') == ['PanelR'] and out['misses_one_unchanged'], out['misses_one'])
    report['status'] = 'PASSED' if not report.get('failed') else 'FAILED'
    save()


if __name__ == '__main__':
    run(main, __doc__)
