"""Live: colour rules read only the bodies they can colour, and an outline rule decides again what a change uncovered
(6.46.0rc45) on SW2026.

    python tests/live_colour_scope.py --output D:/.../scope_a

One part, scope.SLDPRT, built in <output>: 30 blocks B00..B29 (6 faces each) in a row at z 60, and two stacks of
separate bodies, Plate (40 x 40 x 5) under Block (40 x 40 x 10) at x 0 and Plate2 under Block2 at x 100.
- set_face_colors reads only the bodies its rules can colour: a rule with body B07 reads 6 faces, a bbox over B10..B13
  24, a rule with neither (normal_dir) every face of the part (204); each colours the faces it should;
- a kept inside_outline rule looking down through a polygon over both stacks colours the tops of Block and Block2
  (the plates' tops are hidden under them);
- execute_python deletes Block (delete_bodies): Plate was not touched by the script, but its top is now seen
  through the outline: the answer's colour_rules names Plate and its top is red (before 6.46.0rc45 the "changed" mode
  painted nothing: no body was added or changed);
- delete_features deletes the feature that made Block2: Plate2's top is red the same way.
The report is <output>/report.json.
"""
import json

from live_common import expert, run  # noqa: E402

RED, GREEN, BLUE, AMBER = [255, 0, 0], [0, 160, 0], [0, 0, 255], [255, 170, 0]
OUTLINE = {'plane': {'axis': 'Y', 'offset_mm': 60},
           'polygon': [[-21, 60, -21], [121, 60, -21], [121, 60, 21], [-21, 60, 21]], 'direction': [0, -1, 0]}
BUILD = r"""import json
from solidworks_mcp.automation.com_utils import com_get, typed
automation.create_new_part()
doc = automation.app.ActiveDoc
automation.save_document(ARGS['part'])


def block(name, x0, x1, z0, z1, y0, h, feature_name=None):
    plane_name = 'top' if y0 == 0 else 'P%d' % y0
    if y0 and feature(plane_name) is None:
        plane(plane_name, axis='y', value=y0)
    outline(name + '_SK', plane_name, [[(x0, y0, z0), (x1, y0, z0), (x1, y0, z1), (x0, y0, z1)]])
    answer = extrude_checked('boss', name + '_SK', end='blind', depth=h, toward=(0, 1, 0), name=name)
    return answer.get('ok')


made = [block('B%02d' % i, i * 10, i * 10 + 6, 60, 66, 0, 4) for i in range(30)]
made += [block('Plate', -20, 20, -20, 20, 0, 5), block('Block', -20, 20, -20, 20, 5, 10),
         block('Plate2', 80, 120, -20, 20, 0, 5), block('Block2', 80, 120, -20, 20, 5, 10)]
automation.save_document(ARGS['part'])
print(json.dumps({'made': all(made), 'bodies': len(bodies('solid')),
                  'faces': sum(len(typed(b, 'IBody2').GetFaces()) for b in bodies('solid'))}))
"""
TOPS = r"""import json
from solidworks_mcp.automation.com_utils import com_get, typed
out = {}
for name in ARGS['names']:
    item = body(name)
    if item is None:
        out[name] = None
        continue
    top = max((typed(f, 'IFace2') for f in typed(item, 'IBody2').GetFaces()),
              key=lambda f: float(list(f.GetBox())[4]) + float(list(f.GetBox())[1]))
    values = list(com_get(top, 'MaterialPropertyValues', default=None) or [])
    out[name] = [round(v * 255) for v in values[:3]] if values else None
print(json.dumps(out))
"""
DELETE_BLOCK = """import json
print(json.dumps(delete_bodies(['Block'])))
"""


async def script(code, args=None):
    result, seconds, text = await expert('execute_python', {'code': code, 'args': args or {},
                                                            'execution_timeout_sec': 600})
    if not result.get('success'):
        raise RuntimeError(text[:4000])
    data = result.get('data') or {}
    return json.loads(data['stdout'].strip().splitlines()[-1]), data, seconds


async def colours(rules, keep=False):
    result, seconds, text = await expert('set_face_colors', {'rules': rules, 'keep': keep})
    return {'success': result.get('success'), 'seconds': seconds, **(result.get('data') or {})}


async def main(output, report, save):
    part = str(output / 'scope.SLDPRT')
    try:
        built, _, _ = await script(BUILD, {'part': part})
        report['built'] = built
        one = await colours([{'rgb': GREEN, 'body': 'B07'}])
        box = await colours([{'rgb': BLUE, 'bbox': [[99, -1, 59], [137, 5, 67]]}])
        every = await colours([{'rgb': AMBER, 'normal_dir': [0, 0, -1], 'normal_tolerance_deg': 1}])
        kept = await colours([{'rgb': RED, 'inside_outline': OUTLINE, 'label': 'tops'}], keep=True)
        tops_before, _, _ = await script(TOPS, {'names': ['Plate', 'Block', 'Plate2', 'Block2']})
        deleted, deleted_data, _ = await script(DELETE_BLOCK)
        tops_after_script, _, _ = await script(TOPS, {'names': ['Plate', 'Plate2']})
        result, _, text = await expert('delete_features', {'names': ['Block2']})
        tops_after_delete, _, _ = await script(TOPS, {'names': ['Plate2']})
        green, _, _ = await script(TOPS, {'names': ['B07', 'B06']})
    except RuntimeError as exc:
        report.update(status='FAILED', error=str(exc))
        return
    delete_data = result.get('data') or {}
    report.update(one=one, box=box, every=every, kept=kept, tops_before=tops_before, deleted=deleted,
                  script_colours=deleted_data.get('colour_rules'), script_changes=deleted_data.get('changes'),
                  tops_after_script=tops_after_script, delete_features=delete_data.get('colour_rules'),
                  delete_success=result.get('success'), tops_after_delete=tops_after_delete, green=green)
    checks = {
        'built': built['made'] and built['bodies'] == 34 and built['faces'] == 204,
        'body_rule_reads_one_body': one['success'] and one.get('bodies') == ['B07'] and one.get('faces_total') == 6 and
        one.get('faces_painted') == 6 and green['B07'] == GREEN and green['B06'] != GREEN,
        'bbox_rule_reads_four_bodies': box.get('bodies') == ['B10', 'B11', 'B12', 'B13'] and
        box.get('faces_total') == 24 and box.get('faces_painted') == 24,
        'unplaced_rule_reads_every_body': 'bodies' not in every and every.get('faces_total') == 204,
        'outline_colours_the_block_tops': kept.get('kept_rules') == 1 and tops_before['Block'] == RED and
        tops_before['Block2'] == RED and tops_before['Plate'] != RED,
        'script_uncovers_the_plate': deleted.get('ok') is True and
        'Plate' in ((deleted_data.get('colour_rules') or {}).get('bodies') or []) and tops_after_script['Plate'] == RED,
        'delete_features_uncovers_plate2': result.get('success') is True and
        'Plate2' in ((delete_data.get('colour_rules') or {}).get('bodies') or []) and tops_after_delete['Plate2'] == RED,
    }
    report['checks'] = checks
    report['status'] = 'PASSED' if all(checks.values()) else 'FAILED'
    for name, ok in checks.items():
        print(('ok  ' if ok else 'FAIL'), name, flush=True)
    save()


if __name__ == '__main__':
    run(main, __doc__)
