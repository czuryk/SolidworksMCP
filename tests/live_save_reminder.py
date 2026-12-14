"""Live: the save reminder of SolidWorks blocks no call (6.46.0rc55).

    python tests/live_save_reminder.py --output D:/.../reminder_a --source <a part last saved over 20 minutes ago>
                                       [--wait 1260]

SolidWorks (System Options, Backup/Recover: "Show reminder if document has not been saved for 20 minutes",
"Automatically dismiss after 5 seconds") shows its reminder on a 20-minute timer: on SW2026 SP2.1 at about 11:44:48,
12:04:48 and 12:24:48 on 14.12.2026, each time with a changed document open whose last save was older than the
interval, for 5-8 s. The popup is an
untitled #32770 at the bottom right of the screen whose static texts keep their template ("Title", "Description",
"Button1"); the main frame stays enabled. 6.46.0rc54 answered every call MODAL_DIALOG_BLOCKING while it showed.

A copy of --source is opened in <output> and changed once (a plane); SolidWorks is then left idle and its windows are
watched for up to --wait seconds (one interval of the timer covers the next reminder). While the popup shows: the
server's full scan finds no modal state and calls the popup a notification, a script through the server succeeds,
and a COM read works; the popup then closes by itself. The copy is closed unsaved. NOT_SEEN means no reminder came in
the wait: nothing was tested. The report is <output>/report.json.
"""
import json
import shutil
import sys
import time

WAIT = 1260
if '--wait' in sys.argv:
    WAIT = float(sys.argv.pop(sys.argv.index('--wait') + 1))
    sys.argv.remove('--wait')
SOURCE = sys.argv.pop(sys.argv.index('--source') + 1)
sys.argv.remove('--source')

from live_common import expert, python, run  # noqa: E402
from solidworks_mcp.automation import com_utils  # noqa: E402

CHANGE = r"""import json
from solidworks_mcp.automation.com_utils import com_get
answer = automation.open_document(ARGS['part'])
doc = automation.app.ActiveDoc
print(json.dumps({'open': answer.get('success'), 'plane': plane('REMINDER_PL', base='Top', offset=7).get('ok'),
                  'dirty': bool(com_get(doc, 'GetSaveFlag'))}))
"""


def popups():
    """[hwnd] of the visible untitled #32770 windows on screen that the SolidWorks main frame owns."""
    import win32gui
    import win32process
    main, pid = com_utils._SW_MAIN_WINDOW_CACHE.get('hwnd'), com_utils._SW_MAIN_WINDOW_CACHE.get('pid')
    found = []

    def collect(hwnd, _):
        try:
            if (hwnd != main and win32gui.IsWindowVisible(hwnd) and win32gui.GetClassName(hwnd) == '#32770'
                    and not win32gui.GetWindowText(hwnd)
                    and win32process.GetWindowThreadProcessId(hwnd)[1] == pid
                    and main in com_utils._window_owner_chain(hwnd, win32gui)
                    and not com_utils.offscreen(list(win32gui.GetWindowRect(hwnd)))):
                found.append(hwnd)
        except Exception:
            pass
        return True
    win32gui.EnumWindows(collect, None)
    return found


def check(report, name, ok, detail=None):
    report.setdefault('checks', []).append({'check': name, 'ok': bool(ok), 'detail': detail})
    print(('PASS ' if ok else 'FAIL ') + name, '' if ok else detail, flush=True)


async def main(output, report, save):
    import win32com.client
    import win32gui
    part = output / 'reminder.SLDPRT'
    shutil.copy2(SOURCE, part)
    report['change'] = await python(CHANGE.replace("ARGS['part']", repr(str(part))))
    report['changed_at'] = time.time()
    check(report, 'the copy is open and changed', report['change'] == {'open': True, 'plane': True, 'dirty': True},
          report['change'])
    com_utils.detect_modal_dialog(include_controls=True)      # finds the main frame for popups()
    save()
    sw = win32com.client.GetActiveObject('SldWorks.Application')
    deadline, hwnd = time.time() + WAIT, None
    while time.time() < deadline and hwnd is None:
        found = popups()
        hwnd = found[0] if found else None
        if hwnd is None:
            time.sleep(0.1)
    if hwnd is None:
        report['status'] = 'NOT_SEEN'
        print('NOT_SEEN: no reminder in', WAIT, 's; nothing was tested', flush=True)
        save()
        return
    seen = time.time()
    report['seen_after_change_s'] = round(seen - report['changed_at'], 1)
    scan = com_utils.detect_modal_dialog(include_controls=True)
    mine = [item for item in scan.get('window_details', []) if item['hwnd'] == hwnd]
    report['scan'] = {'modal': scan.get('modal'), 'state': scan.get('state'),
                      'main_window_enabled': scan.get('main_window_enabled'),
                      'popup': {k: mine[0].get(k) for k in ('bounds', 'blocking', 'classification', 'text')}
                      if mine else None}
    check(report, 'the full scan: no modal state, the popup is a notification',
          scan.get('modal') is False and scan.get('main_window_enabled') is True and mine
          and mine[0]['classification'] == 'notification' and mine[0]['blocking'] is False, report['scan'])
    started = time.perf_counter()
    doc = sw.ActiveDoc
    report['com_read'] = {'title': com_utils.com_get(doc, 'GetTitle'),
                          'features': com_utils.com_get(doc, 'GetFeatureCount'),
                          'ms': round((time.perf_counter() - started) * 1000, 1)}
    check(report, 'a COM read works while it shows', report['com_read']['title'] == 'reminder.SLDPRT',
          report['com_read'])
    result, seconds, _ = await expert('execute_python', {'code': 'print(6)'}, quiet=True)
    report['server_call'] = {'success': result.get('success'), 'error': result.get('error_name'), 'seconds': seconds,
                             'stdout': (result.get('data') or {}).get('stdout'),
                             'popup_still_there': win32gui.IsWindowVisible(hwnd) and hwnd in popups()}
    check(report, 'a script through the server succeeds while it shows (6.46.0rc54: MODAL_DIALOG_BLOCKING)',
          result.get('success') and (report['server_call']['stdout'] or '').strip() == '6', report['server_call'])
    while time.time() - seen < 30 and hwnd in popups():
        time.sleep(0.1)
    report['shown_s'] = round(time.time() - seen, 1)
    check(report, 'the reminder closes by itself', hwnd not in popups(), report['shown_s'])
    report['status'] = 'PASSED' if all(item['ok'] for item in report['checks']) else 'FAILED'
    save()


run(main, __doc__)
