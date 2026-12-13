"""Live: restart_solidworks opens the documents again, SW2026.

RESTARTS THE SOLIDWORKS OF THE USER: run it only with their consent, with no unsaved document open.

    python tests/live_restart_reopen.py --output D:/.../restart_a

Two saved parts, First and Second, open with First active (and the documents the user has open, saved). The
restart (reopen by default) answers with the new PID, reopened lists First and Second (and the user's saved
documents) in the order they were open with their revisions, equal to those before, and First is active again.
execute_python answers with memory (the private GB of the new process). The report is <output>/report.json.
"""
from live_common import active_path, call, expert, python, run, same_path  # noqa: E402

FIRST = "model.rounded_prism('First', 20, 10, 5, 0, center=(0, 2.5, 0), axis='Y')\n"
SECOND = "model.revolve('Second', [(0, 6), (12, 6)], axis='Z')\n"
OPEN = """import json
from solidworks_mcp.automation.com_utils import com_get
print(json.dumps([{'path': str(com_get(d, 'GetPathName') or ''), 'dirty': bool(com_get(d, 'GetSaveFlag'))}
                  for d in (com_get(sw, 'GetDocuments', default=None) or [])]))
"""


async def main(output, report, save):
    first, second = str(output / 'First.SLDPRT'), str(output / 'Second.SLDPRT')
    revisions = {}
    for path, source in ((first, FIRST), (second, SECOND)):
        created, _, text = await call('execute_model_code', {'mode': 'create', 'output_path': path, 'code': source,
                                                             'observe': False})
        assert created.get('success'), text[:3000]
        revisions[path] = created['data']['revision']
    opened, _, text = await expert('open_document', {'filepath': first})
    assert opened.get('success') and same_path(await active_path(), first), text[:2000]
    before = await python(OPEN)
    report['open_before'] = before
    assert not any(item['dirty'] for item in before), 'an unsaved document is open: the restart would refuse'
    status, _, _ = await call('get_executor_status', {})
    report['pid_before'] = [p['pid'] for p in status['data']['processes']['solidworks']]
    restarted, wall, text = await expert('restart_solidworks', {})
    assert restarted.get('success'), text[:4000]
    data = restarted['data']
    report['restart'] = {key: data.get(key) for key in ('previous_pids', 'new_pids', 'reopened', 'not_reopened',
                                                        'active_document', 'elapsed_sec')}
    report['restart']['wall_sec'] = wall
    save()
    assert data['new_pids'] and set(data['new_pids']).isdisjoint(data['previous_pids']), data
    reopened = {entry['path'].lower(): entry for entry in data['reopened']}
    for path in (first, second):
        assert path.lower() in reopened, (path, data['reopened'])
        assert reopened[path.lower()].get('revision') == revisions[path], (path, reopened[path.lower()])
    order = [entry['path'].lower() for entry in data['reopened']]
    assert order.index(first.lower()) < order.index(second.lower()), order
    assert same_path(data['active_document'], first) and same_path(await active_path(), first), data
    script, _, text = await expert('execute_python', {'code': 'print(1)'})
    assert script.get('success'), text[:2000]
    report['memory_after'] = script['data'].get('memory')
    assert report['memory_after'] and report['memory_after']['solidworks_private_gb'] > 0, script['data']
    report['status'] = 'RESTART_REOPEN_PASS'


if __name__ == '__main__':
    run(main, __doc__)
