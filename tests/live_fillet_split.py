"""Live: a variable radius between the vertices of an edge, fillet(..., split_edges=True) (6.46.0rc52), SW2026.

    python tests/live_fillet_split.py --output D:/.../fillet_split_a

SolidWorks takes no radius between vertices through the API (probes f5b and f5e of 13.12.2026: FeatureFillet3's
PointRadiusArray and IVariableFilletFeatureData2.SetControlPointRadiusAtIndex did nothing, no control point), so a
split line across a flat face next to the edge makes the point a vertex first:
- a block 20 x 10 x 10: the top front edge with 1, 2.5 and 1 mm at its start, at 30 % of it and at its end: the radius
  measured next to each vertex within 0.01 mm (probe f5f: 1.0017 / 2.498 / 1.0018), one split, less volume;
- a D-shaped boss (a half cylinder R10): the top arc with 1, 2 and 1 mm at its ends and at 45 degrees: the same;
- a point on none of the edges: POINT_OFF_EDGES, nothing left in the tree;
- without split_edges the point is refused and the refusal names split_edges=True.
The report is <output>/report.json.
"""
import json
import math

from live_common import expert, run  # noqa: E402

SCRIPT = r"""import json, math
from solidworks_mcp.automation.com_utils import com_get
automation.create_new_part()
doc = automation.app.ActiveDoc
automation.save_document(ARGS['part'])
out = {}


def keep(answer):
    return {key: answer.get(key) for key in ('ok', 'reason', 'feature', 'radii', 'split', 'split_note', 'hint',
                                             'part_changed', 'point') if key in answer}


outline('V_SK', 'top', [[(0, 0, -5), (20, 0, -5), (20, 0, 5), (0, 0, 5)]])
extrude_checked('boss', 'V_SK', end='blind', depth=10, toward=(0, 1, 0), name='V')
before = volume('V')
edge = edges('V', near=(10, 10, 5))[0]
out['straight'] = keep(fillet('VAR1', [edge], [((0, 10, 5), 1), ((6, 10, 5), 2.5), ((20, 10, 5), 1)], split_edges=True))
out['straight_removed_mm3'] = round(before - volume('V'), 4)
with sketch('top', 'D_SK') as s:
    s.arc3((30, 0, 0), (40, 0, 10), (50, 0, 0))
    s.line((50, 0, 0), (30, 0, 0))
extrude_checked('boss', 'D_SK', end='blind', depth=10, toward=(0, 1, 0), name='D')
arc = edges('D', near=(40, 10, 10))[0]
at = (40 + 10 * math.cos(math.radians(45)), 10, 10 * math.sin(math.radians(45)))
out['arc'] = keep(fillet('VAR2', [arc], [((30, 10, 0), 1), (at, 2), ((50, 10, 0), 1)], split_edges=True))
count = int(com_get(doc, 'GetFeatureCount'))
edge = edges('V', near=(10, 0, 5))[0]
out['off'] = keep(fillet('VAR3', [edge], [((0, 0, 5), 1), ((6, 3, 5), 2), ((20, 0, 5), 1)], split_edges=True))
out['off_left_nothing'] = int(com_get(doc, 'GetFeatureCount')) == count
try:
    fillet('VAR4', [edge], [((0, 0, 5), 1), ((6, 0, 5), 2), ((20, 0, 5), 1)])
    out['without'] = 'built'
except ValueError as exc:
    out['without'] = str(exc)
automation.save_document(ARGS['part'])
print(json.dumps(out, default=str))
"""


def near(value, expected, tolerance):
    return isinstance(value, (int, float)) and abs(value - expected) <= tolerance


def measured(answer):
    return [item.get('measured_mm') for item in answer.get('radii') or []]


async def main(output, report, save):
    part = str(output / 'fillet_split.SLDPRT')
    result, seconds, text = await expert('execute_python', {'code': SCRIPT, 'args': {'part': part},
                                                            'execution_timeout_sec': 600})
    report['seconds'] = seconds
    if not result.get('success'):
        report.update(status='FAILED', error=text[:4000])
        return
    facts = json.loads((result.get('data') or {})['stdout'].strip().splitlines()[-1])
    report['facts'] = facts
    straight, arc = facts['straight'], facts['arc']
    checks = {
        'straight_point_is_a_vertex_with_its_radius': straight.get('ok') is True and len(straight.get('split') or []) == 1
        and all(near(got, want, .01) for got, want in zip(measured(straight), (1., 2.5, 1.))) and
        len(measured(straight)) == 3,
        'straight_removes_volume': near(facts['straight_removed_mm3'], 14.319, .05),
        'arc_point_is_a_vertex_with_its_radius': arc.get('ok') is True and len(arc.get('split') or []) == 1 and
        len(measured(arc)) == 3 and all(near(got, want, .02) for got, want in zip(measured(arc), (1., 2., 1.))),
        'point_off_the_edges_refused_and_nothing_left': facts['off'].get('reason') == 'POINT_OFF_EDGES' and
        facts['off_left_nothing'] is True,
        'without_split_edges_refused_with_the_way_out': 'split_edges=True' in str(facts['without']),
    }
    report['checks'] = checks
    report['status'] = 'PASSED' if all(checks.values()) else 'FAILED'
    for name, ok in checks.items():
        print(('ok  ' if ok else 'FAIL'), name, flush=True)
    save()


if __name__ == '__main__':
    run(main, __doc__)
