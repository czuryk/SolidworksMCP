"""Live: trim_mutual and the trim pick seen face-on (6.46.0rc51), SW2026.

    python tests/live_trim_mutual.py --output D:/.../trim_mutual_a

One part, groups of 40 x 40 mm sheets apart along Y (A in the plane z = 0, B in x = 0, C in y = const):
- sew: A1 and B1, keeping x > 0 and z > 0: one sheet MUT1 of 1600 mm2 with 2 faces and 7 edges (the two halves share
  the edge where they crossed), as SolidWorks' mutual trim gives (probe t1b of 13.12.2026);
- apart: A2 and B2 with sew=False: A2 and B2 of 800 mm2 with 4 edges each;
- corner: A3, B3 and C3 keep a quarter each: one sheet CORNER of 1200 mm2, 3 faces, 9 edges;
- refusals on A4 and B4: a point off its sheet (POINT_OFF_SHEET), a point where they cross (POINT_ON_THE_CUT), a name
  in use (NAME_TAKEN), each before any feature;
- hidden: A5 and B5 hidden give a hidden result;
- the view: B6 (in x = 0, edge-on in the Front view) trimmed by A6 in the Front view keeps 800 mm2 (6.46.0rc50 and
  earlier made no feature there).
The report is <output>/report.json.
"""
import json
import math

from live_common import expert, run  # noqa: E402

SCRIPT = r"""import json
from solidworks_mcp.automation.com_utils import com_get, typed
from solidworks_mcp.automation.feature_health import native
automation.create_new_part()
doc = automation.app.ActiveDoc
automation.save_document(ARGS['part'])
out = {}


def pair(tag, y, third=False):
    outline('A' + tag + '_SK', 'front', [[(-20, y - 20, 0), (20, y - 20, 0), (20, y + 20, 0), (-20, y + 20, 0)]])
    planar_surface('A' + tag, outline='A' + tag + '_SK')
    outline('B' + tag + '_SK', 'right', [[(0, y - 20, -20), (0, y + 20, -20), (0, y + 20, 20), (0, y - 20, 20)]])
    planar_surface('B' + tag, outline='B' + tag + '_SK')
    if third:
        plane('Y' + tag, base='Top', offset=y)
        outline('C' + tag + '_SK', 'Y' + tag, [[(-20, y, -20), (20, y, -20), (20, y, 20), (-20, y, 20)]])
        planar_surface('C' + tag, outline='C' + tag + '_SK')


def sheet_facts(name):
    item = native(body(name, 'any'), 'IBody2')
    return {'area_mm2': round(area(name), 4), 'faces': int(item.GetFaceCount()), 'edges': int(item.GetEdgeCount()),
            'visible': bool(com_get(item, 'Visible', default=True))}


def short(answer):
    return {key: answer.get(key) for key in ('ok', 'reason', 'sheets', 'sewn', 'hidden_again', 'names', 'sheet',
                                             'crossing', 'part_changed') if key in answer}


pair('1', 0)
out['sew'] = short(trim_mutual('MUT1', ['A1', 'B1'], [(10, 0, 0), (0, 0, 10)]))
out['sew_sheet'] = sheet_facts('MUT1')
pair('2', 100)
out['apart'] = short(trim_mutual('MUT2', ['A2', 'B2'], [(10, 100, 0), (0, 100, 10)], sew=False))
out['apart_sheets'] = {name: sheet_facts(name) for name in ('A2', 'B2')}
pair('3', 200, third=True)
out['corner'] = short(trim_mutual('CORNER', ['A3', 'B3', 'C3'], [(10, 210, 0), (0, 210, 10), (10, 200, 10)]))
out['corner_sheet'] = sheet_facts('CORNER')
pair('4', 300)
count = int(com_get(doc, 'GetFeatureCount'))
out['off'] = short(trim_mutual('MUT4', ['A4', 'B4'], [(10, 300, 0), (0, 300, 50)]))
out['cut'] = short(trim_mutual('MUT4', ['A4', 'B4'], [(0, 300, 0), (0, 300, 10)]))
out['taken'] = short(trim_mutual('A4', ['A4', 'B4'], [(10, 300, 0), (0, 300, 10)]))
out['features_unchanged'] = int(com_get(doc, 'GetFeatureCount')) == count
pair('5', 400)
for name in ('A5', 'B5'):
    native(body(name, 'any'), 'IBody2').HideBody(True)
out['hidden'] = short(trim_mutual('MUT5', ['A5', 'B5'], [(10, 400, 0), (0, 400, 10)]))
out['hidden_sheet'] = sheet_facts('MUT5')
pair('6', 500)
doc.ShowNamedView2('*Front', -1)
answer = trim_surface('TB6', 'B6', 'A6', keep=(0, 500, 10))
out['edge_on'] = {key: answer.get(key) for key in ('ok', 'reason', 'measured')}
automation.save_document(ARGS['part'])
print(json.dumps(out, default=str))
"""


def close(value, expected, tolerance=1e-3):
    return isinstance(value, (int, float)) and math.isclose(value, expected, abs_tol=tolerance)


async def main(output, report, save):
    part = str(output / 'trim_mutual.SLDPRT')
    result, seconds, text = await expert('execute_python', {'code': SCRIPT, 'args': {'part': part},
                                                            'execution_timeout_sec': 600})
    report['seconds'] = seconds
    if not result.get('success'):
        report.update(status='FAILED', error=text[:4000])
        return
    facts = json.loads((result.get('data') or {})['stdout'].strip().splitlines()[-1])
    report['facts'] = facts
    sew, apart, corner = facts['sew_sheet'], facts['apart_sheets'], facts['corner_sheet']
    edge_on = (((facts['edge_on'].get('measured') or {}).get('after') or {}).get('B6') or {}).get('area_mm2')
    checks = {
        'sew_one_sheet_as_a_mutual_trim': facts['sew'].get('ok') is True and facts['sew'].get('sewn') is True and
        close(sew['area_mm2'], 1600) and (sew['faces'], sew['edges']) == (2, 7),
        'apart_two_halves_keep_their_names': facts['apart'].get('ok') is True and
        facts['apart'].get('sheets') == ['A2', 'B2'] and
        all(close(item['area_mm2'], 800) and item['edges'] == 4 for item in apart.values()),
        'corner_of_three_sheets': facts['corner'].get('ok') is True and close(corner['area_mm2'], 1200) and
        (corner['faces'], corner['edges']) == (3, 9),
        'point_off_its_sheet_refused': facts['off'].get('reason') == 'POINT_OFF_SHEET',
        'point_on_the_cut_refused': facts['cut'].get('reason') == 'POINT_ON_THE_CUT' and
        facts['cut'].get('crossing') == ['B4'],
        'name_in_use_refused': facts['taken'].get('reason') == 'NAME_TAKEN',
        'refusals_make_no_feature': facts['features_unchanged'] is True,
        'hidden_sheets_give_a_hidden_result': facts['hidden'].get('ok') is True and
        facts['hidden'].get('hidden_again') is True and facts['hidden_sheet']['visible'] is False,
        'edge_on_sheet_trimmed_in_the_front_view': facts['edge_on'].get('ok') is True and close(edge_on, 800),
    }
    report['checks'] = checks
    report['status'] = 'PASSED' if all(checks.values()) else 'FAILED'
    for name, ok in checks.items():
        print(('ok  ' if ok else 'FAIL'), name, flush=True)
    save()


if __name__ == '__main__':
    run(main, __doc__)
