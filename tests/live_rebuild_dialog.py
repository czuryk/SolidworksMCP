"""Live: no What's Wrong dialog in the way of the server.

On the dependency part of tests/live_tree_part.py, with "Show errors every rebuild" as the user has
it (turned on for the test when it is off, and restored):
  1. raw: B_BOX deleted with DeleteSelection2(4) outside the server, then a raw rebuild: does What's
     Wrong appear, when, and does the API keep working (main frame enabled)?
  2. the next server call (feature_health through _call_tool_direct) closes it in its preflight and
     lists it under closed_dialogs with the feature errors;
  3. recover_environment(dialog_policy={"rebuild_error": "close"}) closes one as well;
  4. delete_features and feature_health(rebuild=true) through the server raise no dialog, also in
     the seconds after the call, and leave the option as it was.

    python tests/live_rebuild_dialog.py --output D:\\...\\dialog.SLDPRT --report D:\\...\\report.json
"""
import argparse
import json
import logging
import shutil
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from solidworks_mcp import server  # noqa: E402
from solidworks_mcp.automation import SolidWorksAutomation  # noqa: E402
from solidworks_mcp.automation import checkpoints  # noqa: E402
from solidworks_mcp.automation.com_utils import com_get, detect_modal_dialog, typed  # noqa: E402
from solidworks_mcp.automation.export_options import journal_directory, user_preferences  # noqa: E402
from solidworks_mcp.automation.session_lease import SessionLease  # noqa: E402
from tests.live_tree_part import build, close_active, ok  # noqa: E402

OPTION = 77   # swShowErrorsEveryRebuild


def whats_wrong_open():
    state = detect_modal_dialog()
    blocking = [item for item in state.get('window_details') or [] if item.get('blocking')]
    others = [item['title'] for item in blocking if item.get('classification') != 'rebuild_error']
    assert not others, f'another dialog is open, answer it in SolidWorks: {others}'
    return ([{'title': item['title'], 'class': item['class'], 'confidence': item['confidence']} for item in blocking],
            state.get('main_window_enabled'))


def wait_for_dialog(seconds):
    started = time.perf_counter()
    while time.perf_counter() - started < seconds:
        found, enabled = whats_wrong_open()
        if found:
            return {'appeared': True, 'after_sec': round(time.perf_counter() - started, 2), 'windows': found,
                    'main_window_enabled': enabled}
        time.sleep(0.1)
    return {'appeared': False, 'watched_sec': seconds}


def delete_b_box_raw(sw):
    doc = sw.app.ActiveDoc
    doc.ClearSelection2(True)
    assert sw._find_feature(doc, 'B_BOX').Select2(False, 0)
    assert doc.Extension.DeleteSelection2(4)
    return doc


def call(name, arguments):
    answer = server._call_tool_direct(name, arguments)
    return answer


def roll_back_and_forward(sw, name):
    """AccessSelections rolls the model back to the feature, ReleaseSelectionAccess rebuilds forward."""
    doc = sw.app.ActiveDoc
    data = typed(com_get(sw._find_feature(doc, name), 'GetDefinition'), 'IExtrudeFeatureData2')
    assert data.AccessSelections(doc, None)
    data.ReleaseSelectionAccess()


def raise_dialog(sw, doc):
    """Raw triggers in turn until What's Wrong appears: a rebuild, then a rollback and roll forward."""
    steps = {}
    mark = time.perf_counter()
    doc.ForceRebuild3(False)
    steps['rebuild_sec'] = round(time.perf_counter() - mark, 2)
    steps['after_rebuild'] = wait_for_dialog(4)
    if not steps['after_rebuild']['appeared']:
        mark = time.perf_counter()
        roll_back_and_forward(sw, 'D_UPTO')
        steps['roll_sec'] = round(time.perf_counter() - mark, 2)
        steps['after_roll_forward'] = wait_for_dialog(4)
    steps['appeared'] = any(item.get('appeared') for item in steps.values() if isinstance(item, dict))
    return steps


def option(sw):
    return bool(typed(sw.app, 'ISldWorks').GetUserPreferenceToggle(OPTION))


def acceptance(path):
    sw = SolidWorksAutomation()
    assert sw.connect()['success']
    server.sw_automation = sw
    report = {'option_of_the_user': option(sw)}
    with user_preferences(sw.app, {'swShowErrorsEveryRebuild': True}, purpose='live_rebuild_dialog'):
        doc = build(sw, path)
        base = ok(sw.create_checkpoint(label='live dialog start'))['checkpoint_id']
        assert not whats_wrong_open()[0]

        # 1. Outside the server: raw deletion, then raw rebuilds until What's Wrong appears.
        doc = delete_b_box_raw(sw)
        raw = {'after_delete': wait_for_dialog(4)}
        if not raw['after_delete']['appeared']:
            raw.update(raise_dialog(sw, doc))
        report['raw'] = raw
        appeared = raw['after_delete']['appeared'] or raw.get('appeared')

        # 2. The next server call closes it in its preflight.
        if appeared:
            mark = time.perf_counter()
            answer = call('feature_health', {})
            report['preflight_close'] = {'success': answer['success'], 'sec': round(time.perf_counter() - mark, 2),
                                         'closed_dialogs': (answer.get('data') or {}).get('closed_dialogs'),
                                         'still_open': whats_wrong_open()[0]}
            assert answer['success'], answer
            assert report['preflight_close']['closed_dialogs'], answer
            assert not report['preflight_close']['still_open']

            # 3. recover_environment with the policy, on a dialog raised again.
            again = raise_dialog(sw, sw.app.ActiveDoc)
            report['raised_again'] = again
            if again['appeared']:
                answer = call('recover_environment', {'dialog_policy': {'rebuild_error': 'close'}})
                report['recover_environment'] = {
                    'success': answer['success'], 'actions': (answer.get('data') or {}).get('actions'),
                    'closed': (answer.get('data') or {}).get('closed_dialogs'),
                    'feature_health': (answer.get('data') or {}).get('feature_health'),
                    'still_open': whats_wrong_open()[0]}
                assert answer['success'], answer
                assert not report['recover_environment']['still_open']

        # 4. Through the server nothing appears, also afterwards.
        ok(sw.restore_checkpoint(base, discard_unsaved=True))
        assert not whats_wrong_open()[0]
        mark = time.perf_counter()
        answer = call('delete_features', {'names': ['B_BOX'], 'allow_cascade': True})
        report['server_delete'] = {'success': answer['success'], 'sec': round(time.perf_counter() - mark, 2),
                                   'broken': (answer.get('data') or {}).get('broken'),
                                   'closed_dialogs': (answer.get('data') or {}).get('closed_dialogs'),
                                   'option_after_call': option(sw), 'dialog': wait_for_dialog(4)}
        assert answer['success'], answer
        answer = call('feature_health', {'rebuild': True})
        report['server_rebuild'] = {'success': answer['success'], 'errors': (answer.get('data') or {}).get('error_count'),
                                    'closed_dialogs': (answer.get('data') or {}).get('closed_dialogs'),
                                    'option_after_call': option(sw), 'dialog': wait_for_dialog(4)}
        assert answer['success'], answer
        for item in ('server_delete', 'server_rebuild'):
            assert report[item]['option_after_call'] is True, report[item]
        report['quiet_through_the_server'] = not (report['server_delete']['dialog']['appeared'] or
                                                 report['server_rebuild']['dialog']['appeared'])
        if not report['quiet_through_the_server']:
            # Raised after the call returned: the next call's preflight must still close it.
            answer = call('feature_health', {})
            report['late_dialog_closed_by_next_call'] = bool((answer.get('data') or {}).get('closed_dialogs'))
        ok(sw.restore_checkpoint(base, discard_unsaved=True))
        close_active(sw)
    report['option_restored'] = option(sw) == report['option_of_the_user']
    report['journals_left'] = sorted(p.name for p in journal_directory().glob('*.json')) \
        if journal_directory().is_dir() else []
    assert report['option_restored']
    shutil.rmtree(checkpoints.document_directory(path), ignore_errors=True)
    report['status'] = 'REBUILD_DIALOG_PASS' if report['quiet_through_the_server'] else 'REBUILD_DIALOG_LATE'
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--output', required=True, help='New .SLDPRT path for the test part')
    parser.add_argument('--report', required=True, help='JSON report path')
    args = parser.parse_args()
    output = Path(args.output).resolve()
    if output.exists():
        raise SystemExit(f'{output} exists; pass a new path')
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(message)s')
    with SessionLease():
        result = acceptance(output)
    Path(args.report).write_text(json.dumps(result, indent=2, default=str), encoding='utf-8')
    print(json.dumps(result, indent=2, default=str))
