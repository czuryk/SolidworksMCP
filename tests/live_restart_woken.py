"""Live: after a real forced restart the woken thread of the ended call leaves the next script alone (6.46.0rc53).

ENDS AND RESTARTS THE SOLIDWORKS OF THE USER: run it only with their consent, with no unsaved document open.

    python tests/live_restart_woken.py --output D:/.../woken_a

The MCP check of 6.46.0rc50 (14.12.2026): restart_solidworks(force=true) ended SolidWorks under a script that slept;
the script's thread woke 120 s later during the next script, put the process-wide sys.stdout back, and that script's
print reached the MCP stdio stream (the client restarted the server). Here a saved part Woken is open; script A prints
LBW-A-before, sleeps 75 s, notes when it woke and prints LBW-A-after; after 34 s restart_solidworks(force=true,
min_stuck_sec=30) ends SolidWorks (A's thread does not return within the 15 s the reset waits: it is left behind),
starts it again and opens Woken again; script B then prints LBW-B-line-0..29 a second apart and LBW-B-done, so A wakes
while B runs. Checks: the restart ended the process of the call and answered it TERMINATED with A left behind; A woke
while B ran; B's answer holds its 31 lines and nothing else; no LBW line reached the real stdout of this process (a
recorder stands in for it); no thread is left marked at the end; swShowErrorsEveryRebuild, read outside any server
call, holds the value the user had; no preference journal is left; the next call reads the part. The report is
<output>/report.json.
"""
import asyncio
import json
import sys
import time

from live_common import call, expert, run, same_path, server  # noqa: E402
from live_left_behind_thread import Recorder, option_outside  # noqa: E402
from solidworks_mcp.automation import abandoned  # noqa: E402
from solidworks_mcp.automation.export_options import journal_directory  # noqa: E402

PART = "model.rounded_prism('Woken', 20, 10, 5, 0, center=(0, 2.5, 0), axis='Y')\n"
A = ("import time\nprint('LBW-A-before')\ntime.sleep(75)\n"
     "open(ARGS['wake_file'], 'w').write(repr(time.time()))\nprint('LBW-A-after')\n")
B = ("import time\nfor index in range(30):\n    print(f'LBW-B-line-{index}')\n    time.sleep(1)\n"
     "print('LBW-B-done')\n")
EXPECTED_B = ''.join(f'LBW-B-line-{index}\n' for index in range(30)) + 'LBW-B-done\n'
THRESHOLD = 30


def pids(status):
    return [p['pid'] for p in ((status.get('data') or {}).get('processes') or {}).get('solidworks') or []]


async def main(output, report, save):
    recorder = Recorder(sys.stdout)
    sys.stdout = recorder
    part, wake_file = str(output / 'Woken.SLDPRT'), output / 'a_woke.txt'
    created, _, text = await call('execute_model_code', {'mode': 'create', 'output_path': part, 'code': PART,
                                                         'observe': False}, True)
    assert created.get('success'), text[:2000]
    report['option_before'] = await asyncio.to_thread(option_outside)
    status, _, _ = await call('get_executor_status', {}, True)
    report['pid_before'] = pids(status)
    started = time.monotonic()
    rendered = await server._dispatch_tool('expert_tools', {'action': 'call', 'name': 'execute_python', 'arguments': {
        'code': A, 'args': {'wake_file': str(wake_file)}, 'execution_timeout_sec': 3}})
    held = getattr(rendered, 'structuredContent', None) or {}
    operation = (held.get('data') or {}).get('operation_id')
    report['a_answer'] = (held.get('data') or {}).get('status')
    await asyncio.sleep(max(0., THRESHOLD + 4 - (time.monotonic() - started)))
    ended, seconds, text = await expert('restart_solidworks', {'force': True, 'min_stuck_sec': THRESHOLD}, True)
    data = ended.get('data') or {}
    terminated = data.get('terminated') or {}
    report['forced'] = {'success': ended.get('success'), 'seconds': seconds, 'message': ended.get('message'),
                        'ended_pids': terminated.get('ended_pids'), 'operation': terminated.get('operation'),
                        'reopened': [item.get('path') for item in data.get('reopened') or []],
                        'new_pids': data.get('new_pids'), 'text': None if ended.get('success') else text[:3000]}
    report['marked_after_restart'] = len(abandoned.abandoned_threads())
    b_started = time.time()
    answer, b_seconds, text = await call('expert_tools', {'action': 'call', 'name': 'execute_python', 'arguments': {
        'code': B, 'execution_timeout_sec': 90}}, True)
    b_finished = time.time()
    report['b'] = {'success': answer.get('success'), 'stdout': (answer.get('data') or {}).get('stdout'),
                   'seconds': b_seconds, 'message': None if answer.get('success') else text[:2000]}
    a_woke = float(wake_file.read_text()) if wake_file.is_file() else None
    report['times'] = {'b_started': b_started, 'a_woke': a_woke, 'b_finished': b_finished}
    status, _, _ = await call('get_executor_status', {'operation_id': operation}, True)
    status_data = status.get('data') or {}
    record = status_data.get('operation') or {}
    report['a_journal'] = {'status': record.get('status'), 'result': (record.get('result_summary') or {}).get(
        'error_name'), 'quarantined': status_data.get('quarantined')}
    await asyncio.sleep(1)
    report['marked_at_end'] = abandoned.abandoned_threads()
    report['option_after'] = await asyncio.to_thread(option_outside)
    directory = journal_directory()
    report['journals_left'] = sorted(path.name for path in directory.glob('*.json')) if directory.is_dir() else []
    context, _, _ = await call('get_model_context', {'document_path': part, 'detail': 'revision'}, True)
    report['next_call'] = context.get('success')
    report['leaked_to_stdout'] = [line for line in ''.join(recorder.text).splitlines() if 'LBW-' in line]
    forced = report['forced']
    checks = {
        'forced_restart_ended_the_call_and_left_its_thread': forced['success'] is True and
        forced['ended_pids'] == report['pid_before'] and (forced['operation'] or {}).get('status') == 'TERMINATED' and
        (forced['operation'] or {}).get('returned') is False and report['marked_after_restart'] == 1,
        'part_open_again': any(same_path(path, part) for path in forced['reopened']),
        'a_woke_while_b_ran': a_woke is not None and b_started < a_woke < b_finished,
        'b_kept_all_its_output': report['b']['success'] is True and report['b']['stdout'] == EXPECTED_B,
        'nothing_reached_the_real_stdout': report['leaked_to_stdout'] == [],
        'a_terminated_without_quarantine': report['a_journal'] == {'status': 'TERMINATED',
                                                                   'result': 'SOLIDWORKS_TERMINATED',
                                                                   'quarantined': False},
        'no_thread_left_marked': report['marked_at_end'] == [],
        'the_option_is_the_users': report['option_after'] == report['option_before'],
        'no_preference_journal_left': report['journals_left'] == [],
        'the_next_call_works': report['next_call'] is True,
    }
    report['checks'] = checks
    report['status'] = 'PASSED' if all(checks.values()) else 'FAILED'
    sys.stdout = recorder.stream
    for name, ok in checks.items():
        print(('ok  ' if ok else 'FAIL'), name, flush=True)
    save()


if __name__ == '__main__':
    run(main, __doc__)
