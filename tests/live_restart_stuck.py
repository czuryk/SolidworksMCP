"""Live: restart_solidworks(force=true) ends a SolidWorks that a call holds.

ENDS AND RESTARTS THE SOLIDWORKS OF THE USER: run it only with their consent, with no unsaved document open.

    python tests/live_restart_stuck.py --output D:/.../stuck_a

A saved part Stuck is open. Two held calls, each with min_stuck_sec=30 (the smallest the tool takes):
- idle: execute_python sleeps 120 s; SolidWorks has no call in flight and uses no CPU (6.46.0rc49 through MCP
  answered NOT_STUCK after 47 s: its CPU time never advanced, so seconds_without_cpu stayed null);
- dialog: execute_python waits on a message box (sw.SendMsgToUser2) nobody answers (6.46.0rc49: NOT_STUCK, a dialog
  was no sign while a call ran).
For each: the forced restart answers NOT_STUCK with the numbers at once and another CAD call waits in the queue
(QUEUED; CAD_SESSION_BUSY before 6.46.0rc68); after
30 s it ends the SolidWorks process the call started on (PID and start time), the call is answered
SOLIDWORKS_TERMINATED, the journal says TERMINATED without quarantine, SolidWorks starts again with Stuck open and
active again (6.46.0rc49 opened nothing: a part opened by open_document was not noted), the answer comes in under
60 s and the next call reads the part. The report is <output>/report.json.
"""
import asyncio
import time

from live_common import active_path, call, expert, once, run, same_path  # noqa: E402

PART = "model.rounded_prism('Stuck', 20, 10, 5, 0, center=(0, 2.5, 0), axis='Y')\n"
HOLDS = {
    'idle': 'import time\ntime.sleep(120)\n',
    'dialog': ("sw.SendMsgToUser2('Live test of restart_solidworks(force=true): the test closes this message box "
               "within a minute; do not answer it', 1, 2)\n"),
}
THRESHOLD = 30


def solidworks_pids(status):
    return [p['pid'] for p in ((status.get('data') or {}).get('processes') or {}).get('solidworks') or []]


async def hold(name, code, part, report):
    facts = report.setdefault(name, {})
    opened, _, text = await expert('open_document', {'filepath': part}, True)
    assert opened.get('success'), text[:2000]
    status, _, _ = await call('get_executor_status', {}, True)
    facts['pid_before'] = solidworks_pids(status)
    started = time.monotonic()
    # One call, not collected: live_common.call waits a RUNNING answer out, and this call is meant to hang.
    rendered = await once('expert_tools', {'action': 'call', 'name': 'execute_python',
                                           'arguments': {'code': code, 'execution_timeout_sec': 5}})
    held = getattr(rendered, 'structuredContent', None) or {}
    text = rendered.content[0].text if getattr(rendered, 'content', None) else ''
    data = held.get('data') or {}
    operation = data.get('operation_id')
    facts['held'] = {'status': data.get('status'), 'solidworks': data.get('solidworks')}
    assert data.get('status') == 'RUNNING' and operation, text[:2000]
    early, _, _ = await expert('restart_solidworks', {'force': True, 'min_stuck_sec': THRESHOLD}, True)
    facts['early'] = {'error': early.get('error_name'), 'operation': (early.get('data') or {}).get('operation')}
    # Not collected: it stays behind the stuck call until the restart.
    queued = await once('get_model_context', {'detail': 'revision'})
    facts['busy'] = ((getattr(queued, 'structuredContent', None) or {}).get('data') or {}).get('status')
    await asyncio.sleep(max(0., THRESHOLD + 4 - (time.monotonic() - started)))
    ended, seconds, text = await expert('restart_solidworks', {'force': True, 'min_stuck_sec': THRESHOLD}, True)
    data = ended.get('data') or {}
    terminated = data.get('terminated') or {}
    facts['forced'] = {'success': ended.get('success'), 'seconds': seconds, 'message': ended.get('message'),
                       'error': ended.get('error_name'), 'ended_pids': terminated.get('ended_pids'),
                       'operation': terminated.get('operation'), 'signs': terminated.get('signs'),
                       'reopened': [item.get('path') for item in data.get('reopened') or []],
                       'not_reopened': data.get('not_reopened'), 'new_pids': data.get('new_pids'),
                       'text': None if ended.get('success') else text[:3000]}
    status, _, _ = await call('get_executor_status', {'operation_id': operation}, True)
    status_data = status.get('data') or {}
    record = status_data.get('operation') or {}
    facts['journal'] = {'status': record.get('status'),
                        'result': (record.get('result_summary') or {}).get('error_name'),
                        'quarantined': status_data.get('quarantined')}
    facts['pid_after'] = solidworks_pids(status)
    context, _, _ = await call('get_model_context', {'document_path': part, 'detail': 'revision'}, True)
    facts['next_call'] = context.get('success')
    facts['active_after'] = await active_path()
    return facts


def verdict(name, facts, part):
    forced = facts.get('forced') or {}
    signs = forced.get('signs') or {}
    operation = signs.get('operation') or {}
    if name == 'idle':
        sign = (operation.get('seconds_without_cpu') or 0) >= THRESHOLD
    else:
        sign = bool((signs.get('solidworks') or {}).get('dialogs'))
    return {
        f'{name}_not_stuck_before_the_threshold': (facts.get('early') or {}).get('error') == 'NOT_STUCK',
        f'{name}_cad_tools_wait': facts.get('busy') == 'QUEUED',
        f'{name}_ended_after_the_threshold': forced.get('success') is True and signs.get('stuck') is True and sign,
        f'{name}_process_of_the_call_ended': bool(facts.get('pid_before')) and
        forced.get('ended_pids') == facts.get('pid_before'),
        f'{name}_call_terminated_without_quarantine': (forced.get('operation') or {}).get('status') == 'TERMINATED' and
        (facts.get('journal') or {}).get('status') == 'TERMINATED' and
        (facts.get('journal') or {}).get('result') == 'SOLIDWORKS_TERMINATED' and
        (facts.get('journal') or {}).get('quarantined') is False,
        f'{name}_part_open_again_and_active': any(same_path(path, part) for path in forced.get('reopened') or []) and
        same_path(facts.get('active_after'), part),
        f'{name}_answer_under_60_s': isinstance(forced.get('seconds'), (int, float)) and forced['seconds'] < 60,
        f'{name}_new_process_and_next_call': bool(facts.get('pid_after')) and
        not set(facts.get('pid_after')) & set(facts.get('pid_before') or []) and facts.get('next_call') is True,
    }


async def main(output, report, save):
    part = str(output / 'Stuck.SLDPRT')
    created, _, text = await call('execute_model_code', {'mode': 'create', 'output_path': part, 'code': PART,
                                                         'observe': False})
    assert created.get('success'), text[:3000]
    checks = {}
    for name, code in HOLDS.items():
        facts = await hold(name, code, part, report)
        checks.update(verdict(name, facts, part))
        save()
    report['checks'] = checks
    report['status'] = 'PASSED' if all(checks.values()) else 'FAILED'
    for name, ok in checks.items():
        print(('ok  ' if ok else 'FAIL'), name, flush=True)
    save()


if __name__ == '__main__':
    run(main, __doc__)
