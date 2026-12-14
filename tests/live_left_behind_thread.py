"""Live: a thread a forced restart left behind wakes during the next script and touches nothing shared (6.46.0rc53).

DOES NOT END SOLIDWORKS: the operation is answered with cad_executor.force_reset, as restart_solidworks(force=true)
does once it has ended the process, and the server connects again as after a restart; the SolidWorks stays.

    python tests/live_left_behind_thread.py --output D:/.../left_behind_a

A saved part Left is open. Script A prints LBT-A-before, sleeps 15 s, notes when it woke and prints LBT-A-after (it
runs without a command scope: its thread writes nothing when it wakes, and the SolidWorks here was not ended). It is
answered RUNNING after 3 s and force_reset(join_sec=1) answers it TERMINATED; script B then prints LBT-B-line-0..19 a
second apart and LBT-B-done, so A wakes in the middle of B (the MCP check of 14.12.2026: A's cleanup put sys.stdout
back, B's print reached the MCP stdio stream and the client restarted the server). Checks: B's stdout holds its 21
lines and nothing else; no LBT line reached the real stdout of this process (a recorder stands in for it); A woke while
B ran; A's journal says TERMINATED (no quarantine) and its late result is dropped; no thread is left marked;
swShowErrorsEveryRebuild, read outside any server call, holds the value it had before; no preference journal is left;
the next call reads the part. The report is <output>/report.json.
"""
import asyncio
import json
import sys
import time
from pathlib import Path

from live_common import call, run, server  # noqa: E402
from solidworks_mcp.automation import abandoned  # noqa: E402
from solidworks_mcp.automation.export_options import journal_directory  # noqa: E402

PART = "model.rounded_prism('Left', 20, 10, 5, 0, center=(0, 2.5, 0), axis='Y')\n"
A = ("import time\nprint('LBT-A-before')\ntime.sleep(15)\n"
     "open(ARGS['wake_file'], 'w').write(repr(time.time()))\nprint('LBT-A-after')\n")
B = ("import time\nfor index in range(20):\n    print(f'LBT-B-line-{index}')\n    time.sleep(1)\n"
     "print('LBT-B-done')\n")
EXPECTED_B = ''.join(f'LBT-B-line-{index}\n' for index in range(20)) + 'LBT-B-done\n'


class Recorder:
    """The real stdout of this process: writes go on and are kept, so a line that escaped a capture is seen."""

    def __init__(self, stream):
        self.stream, self.text = stream, []

    def write(self, text):
        self.text.append(str(text))
        return self.stream.write(text)

    def flush(self):
        self.stream.flush()

    def __getattr__(self, name):
        return getattr(self.stream, name)


def option_outside():
    """swShowErrorsEveryRebuild through a COM connection of a thread of its own, outside any server call."""
    import pythoncom
    import win32com.client
    pythoncom.CoInitialize()
    try:
        return bool(win32com.client.GetActiveObject('SldWorks.Application').GetUserPreferenceToggle(77))
    finally:
        pythoncom.CoUninitialize()


async def main(output, report, save):
    recorder = Recorder(sys.stdout)
    sys.stdout = recorder
    part, wake_file = str(output / 'Left.SLDPRT'), output / 'a_woke.txt'
    created, _, text = await call('execute_model_code', {'mode': 'create', 'output_path': part, 'code': PART,
                                                         'observe': False}, True)
    assert created.get('success'), text[:2000]
    report['option_before'] = await asyncio.to_thread(option_outside)
    rendered = await server._dispatch_tool('expert_tools', {'action': 'call', 'name': 'execute_python', 'arguments': {
        'code': A, 'args': {'wake_file': str(wake_file)}, 'execution_timeout_sec': 3, 'command_in_progress': False}})
    held = getattr(rendered, 'structuredContent', None) or {}
    operation = (held.get('data') or {}).get('operation_id')
    report['a_answer'] = (held.get('data') or {}).get('status')
    report['reset'] = await asyncio.to_thread(server.cad_executor.force_reset, 'LIVE_LEFT_BEHIND', 1.)
    report['marked_after_reset'] = len(abandoned.abandoned_threads())
    # As start_after_termination does after a forced restart: the next STA thread connects again.
    server.sw_automation._sw_app = None
    server.sw_automation._connected = False
    b_started = time.time()
    answer, seconds, text = await call('expert_tools', {'action': 'call', 'name': 'execute_python', 'arguments': {
        'code': B, 'execution_timeout_sec': 60}}, True)
    b_finished = time.time()
    data = answer.get('data') or {}
    report['b'] = {'success': answer.get('success'), 'stdout': data.get('stdout'), 'seconds': seconds,
                   'executor': data.get('executor'), 'message': None if answer.get('success') else text[:2000]}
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
    leaked = [line for line in ''.join(recorder.text).splitlines() if 'LBT-' in line]
    report['leaked_to_stdout'] = leaked
    checks = {
        'a_answered_running_then_terminated': report['a_answer'] == 'RUNNING' and
        report['reset'].get('returned') is False and report['reset'].get('status') == 'TERMINATED',
        'the_thread_was_marked': report['marked_after_reset'] == 1,
        'a_woke_while_b_ran': a_woke is not None and b_started < a_woke < b_finished,
        'b_kept_all_its_output': report['b']['success'] is True and report['b']['stdout'] == EXPECTED_B,
        'nothing_reached_the_real_stdout': leaked == [],
        'a_terminated_without_quarantine': report['a_journal'] == {'status': 'TERMINATED',
                                                                   'result': 'SOLIDWORKS_TERMINATED',
                                                                   'quarantined': False},
        'no_thread_left_marked': report['marked_at_end'] == [],
        'the_option_is_the_users_again': report['option_after'] == report['option_before'],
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
