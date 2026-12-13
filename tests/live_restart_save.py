"""Live: restart_solidworks(save_unsaved=true) keeps unsaved work,
SW2026.

RESTARTS THE SOLIDWORKS OF THE USER: run it only with their consent. It stops before the restart when any document
outside the output folder is unsaved (save_unsaved would save it too).

    python tests/live_restart_save.py --output D:/.../restart_save_a

Two saved parts, First and Second. Second gets an unsaved change (a custom property McpSaveCheck, the save flag
set), First is active. restart_solidworks(save_unsaved=true) answers saved_before_restart with Second, restarts
(a new PID), opens both again in their order with First active and the revision of First unchanged; Second read
from its file after the restart has the property. Before 6.44.0rc4 the same call refused with UNSAVED_DOCUMENTS.
The report is <output>/report.json.
"""
import json
import time

from live_common import active_path, call, expert, python, run, same_path  # noqa: E402

FIRST = "model.rounded_prism('First', 20, 10, 5, 0, center=(0, 2.5, 0), axis='Y')\n"
SECOND = "model.revolve('Second', [(0, 6), (12, 6)], axis='Z')\n"
OPEN = """import json
from solidworks_mcp.automation.com_utils import com_get
print(json.dumps([{'path': str(com_get(d, 'GetPathName') or ''), 'dirty': bool(com_get(d, 'GetSaveFlag'))}
                  for d in (com_get(sw, 'GetDocuments', default=None) or [])]))
"""
MARK = """import json
from solidworks_mcp.automation.com_utils import com_get
from solidworks_mcp.automation.shape_parametric import property_manager
manager = property_manager(doc)
manager.Add3('McpSaveCheck', 30, ARGS['value'], 2)
doc.SetSaveFlag()
print(json.dumps({'path': str(com_get(doc, 'GetPathName')), 'dirty': bool(com_get(doc, 'GetSaveFlag')),
                  'value': manager.Get6('McpSaveCheck', False)[1]}))
"""
READ = """import json
from solidworks_mcp.automation.com_utils import com_get
from solidworks_mcp.automation.shape_parametric import property_manager
print(json.dumps({'path': str(com_get(doc, 'GetPathName')), 'dirty': bool(com_get(doc, 'GetSaveFlag')),
                  'value': property_manager(doc).Get6('McpSaveCheck', False)[1]}))
"""


async def script(code, args=None):
    result, _, text = await expert('execute_python', {'code': code, **({'args': args} if args else {})}, quiet=True)
    assert result.get('success'), text[:3000]
    return json.loads(result['data']['stdout'].strip().splitlines()[-1])


async def main(output, report, save):
    first, second = str(output / 'First.SLDPRT'), str(output / 'Second.SLDPRT')
    revisions = {}
    for path, source in ((first, FIRST), (second, SECOND)):
        created, _, text = await call('execute_model_code', {'mode': 'create', 'output_path': path, 'code': source,
                                                             'observe': False})
        assert created.get('success'), text[:3000]
        revisions[path] = created['data']['revision']
    value = 'saved-' + time.strftime('%H%M%S')
    opened, _, text = await expert('open_document', {'filepath': second})
    assert opened.get('success') and same_path(await active_path(), second), text[:2000]
    report['mark'] = await script(MARK, {'value': value})
    assert report['mark']['dirty'] and report['mark']['value'] == value, report['mark']
    opened, _, text = await expert('open_document', {'filepath': first})
    assert opened.get('success') and same_path(await active_path(), first), text[:2000]
    before = await python(OPEN)
    report['open_before'] = before
    save()
    prefix = str(output).lower()
    foreign = [item for item in before if item['dirty'] and not item['path'].lower().startswith(prefix)]
    assert not foreign, f'unsaved documents of the user are open, the restart would save them: {foreign}'
    ours = {item['path'].lower(): item['dirty'] for item in before if item['path'].lower().startswith(prefix)}
    assert ours == {first.lower(): False, second.lower(): True}, before

    restarted, wall, text = await expert('restart_solidworks', {'save_unsaved': True})
    assert restarted.get('success'), text[:4000]
    data = restarted['data']
    report['restart'] = {key: data.get(key) for key in ('previous_pids', 'new_pids', 'saved_before_restart',
                                                        'discarded_unsaved', 'reopened', 'not_reopened',
                                                        'active_document', 'elapsed_sec')}
    report['restart']['wall_sec'] = wall
    save()
    assert data['new_pids'] and set(data['new_pids']).isdisjoint(data['previous_pids']), data
    assert [item['path'].lower() for item in data['saved_before_restart']] == [second.lower()], data
    assert data['discarded_unsaved'] == [], data
    reopened = {entry['path'].lower(): entry for entry in data['reopened']}
    assert first.lower() in reopened and second.lower() in reopened, data['reopened']
    assert reopened[first.lower()].get('revision') == revisions[first], reopened[first.lower()]
    assert same_path(data['active_document'], first) and same_path(await active_path(), first), data
    opened, _, text = await expert('open_document', {'filepath': second})
    assert opened.get('success'), text[:2000]
    report['second_after'] = await script(READ)
    report['second_revision'] = {'before': revisions[second], 'after': reopened[second.lower()].get('revision')}
    save()
    assert report['second_after']['value'] == value and not report['second_after']['dirty'], report['second_after']
    report['status'] = 'RESTART_SAVE_PASS'


if __name__ == '__main__':
    run(main, __doc__)
