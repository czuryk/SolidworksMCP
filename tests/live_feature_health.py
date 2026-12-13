"""Live: feature_health on SW2026.

Builds the dependency part of tests/live_tree_part.py, reads its health clean, then deletes B_BOX
alone (swDelete_Advanced: its dependents stay) and reads it before and after a rebuild: the broken
features must be listed before the rebuild, the end-condition references of the extrudes up to
B_BOX must be missing, the option "Show errors every rebuild" must be the user's again after the
rebuild and no dialog may be open. With --large the health of a big part is timed on a copy.

    python tests/live_feature_health.py --output D:\\...\\health.SLDPRT --report D:\\...\\report.json
        [--large D:\\...\\big_part.SLDPRT]
"""
import argparse
import json
import logging
import shutil
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from solidworks_mcp.automation import SolidWorksAutomation  # noqa: E402
from solidworks_mcp.automation import checkpoints  # noqa: E402
from solidworks_mcp.automation.com_utils import detect_modal_dialog, typed  # noqa: E402
from solidworks_mcp.automation.rebuild_dialogs import rebuild_dialogs_suppressed  # noqa: E402
from solidworks_mcp.automation.session_lease import SessionLease  # noqa: E402
from tests.live_tree_part import build, close_active, ok  # noqa: E402
from tests.live_referenced_dialog import ReferencedDocumentsAnswer  # noqa: E402

DEPENDENTS = {'A_UPTO', 'C_SURF', 'B_MIRROR', 'BB_JOIN', 'D_UPTO', 'E_SK', 'F_FILLET'}


def brief(report):
    return {key: report.get(key) for key in ('healthy', 'error_count', 'warning_count', 'feature_count',
                                             'end_refs_checked', 'timings_ms')} | {
        'errors': [(item['feature'], item['code'], item.get('code_name')) for item in report['errors']],
        'missing_refs': report['missing_refs']}


def show_errors(sw):
    return bool(typed(sw.app, 'ISldWorks').GetUserPreferenceToggle(77))


def acceptance(path, large=None):
    sw = SolidWorksAutomation()
    assert sw.connect()['success']
    report = {'show_errors_every_rebuild': show_errors(sw)}
    started = time.perf_counter()
    doc = build(sw, path)
    report['build_sec'] = round(time.perf_counter() - started, 1)
    first = ok(sw.create_checkpoint(label='live health start'))

    clean = ok(sw.feature_health(end_refs=True, sketch_relations=True))
    report['clean'] = brief(clean)
    assert clean['healthy'] and clean['end_refs_checked'] == 3, clean

    # Only B_BOX goes; everything that depends on it stays in the tree (no What's Wrong: A3).
    doc.ClearSelection2(True)
    assert sw._find_feature(doc, 'B_BOX').Select2(False, 0)
    with rebuild_dialogs_suppressed(sw):
        assert doc.Extension.DeleteSelection2(4)
    before = ok(sw.feature_health(end_refs=True))
    report['before_rebuild'] = brief(before)
    listed = {item['feature'] for item in before['errors'] + before['warnings']}
    assert DEPENDENTS <= listed, (sorted(DEPENDENTS - listed), before)
    missing = {item['feature'] for item in before['missing_refs']}
    report['missing_ref_features'] = sorted(missing)

    after = ok(sw.feature_health(rebuild=True, end_refs=True))
    report['after_rebuild'] = brief(after)
    assert after.get('rebuilt')
    report['dialog_after_rebuild'] = detect_modal_dialog().get('modal')
    report['show_errors_every_rebuild_after'] = show_errors(sw)
    assert not report['dialog_after_rebuild']
    assert report['show_errors_every_rebuild_after'] == report['show_errors_every_rebuild']

    scoped = ok(sw.feature_health(scope={'after': 'BB_JOIN'}))
    report['scope_after_BB_JOIN'] = sorted(item['feature'] for item in scoped['errors'] + scoped['warnings'])
    assert 'A_UPTO' not in report['scope_after_BB_JOIN'] and 'D_UPTO' in report['scope_after_BB_JOIN']

    ok(sw.restore_checkpoint(first['checkpoint_id'], discard_unsaved=True))
    report['restored_healthy'] = ok(sw.feature_health())['healthy']
    assert report['restored_healthy']
    close_active(sw)
    shutil.rmtree(checkpoints.document_directory(path), ignore_errors=True)

    if large:
        copy = Path(tempfile.mkdtemp(prefix='mcp-health-')) / ('health_' + Path(large).name)
        shutil.copyfile(large, copy)
        try:
            with ReferencedDocumentsAnswer():
                opened = sw.open_document(str(copy))
            assert opened.get('success'), opened
            timings = {}
            for label, options in (('whats_wrong', {}), ('end_refs', {'end_refs': True}),
                                   ('sketch_relations', {'sketch_relations': True})):
                wall = time.perf_counter()
                data = ok(sw.feature_health(**options))
                timings[label] = {'wall_ms': round((time.perf_counter() - wall) * 1000), **data['timings_ms'],
                                  'errors': data['error_count'], 'warnings': data['warning_count'],
                                  'missing_refs': len(data['missing_refs']),
                                  **({'end_refs_checked': data['end_refs_checked']} if 'end_refs_checked' in data else {})}
            report['large_part'] = {'path': str(large), 'features': data['feature_count'],
                                    'bodies': data['bodies']['count'], 'timings': timings}
        finally:
            close_active(sw)
            shutil.rmtree(copy.parent, ignore_errors=True)
            shutil.rmtree(checkpoints.document_directory(copy), ignore_errors=True)
    report['status'] = 'FEATURE_HEALTH_PASS'
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--output', required=True, help='New .SLDPRT path for the test part')
    parser.add_argument('--report', required=True, help='JSON report path')
    parser.add_argument('--large', help='Existing part to time feature_health on (a copy is opened)')
    args = parser.parse_args()
    output = Path(args.output).resolve()
    if output.exists():
        raise SystemExit(f'{output} exists; pass a new path')
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(message)s')
    with SessionLease():
        result = acceptance(output, Path(args.large).resolve() if args.large else None)
    Path(args.report).write_text(json.dumps(result, indent=2), encoding='utf-8')
    print(json.dumps(result, indent=2))
