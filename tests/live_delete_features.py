"""Live: delete_features without a cascade on SW2026.

On the dependency part of tests/live_tree_part.py, through the server dispatch (_call_tool_direct:
rebuild dialogs suppressed, UI preflight and postflight) as an MCP call would run it:
  1. delete_features(["B_BOX"]) refuses and lists the mirror, the combine, the extrudes up to B_BOX,
     the fillet and the sketch on its face; nothing changes, no checkpoint is taken;
  2. dry_run lists the same;
  3. allow_cascade=true deletes B_BOX and its sketch only, the dependents stay with errors, the
     answer has a checkpoint and an undo call; the undo puts features and bodies back;
  4. naming the dependents as well (the first recommended action) deletes the whole chain;
  5. the public delete_feature refuses B_MIRROR (BB_JOIN depends on it) and deletes F_FILLET;
  6. the internal delete_feature(delete_absorbed=True), used by rollbacks, deletes E_BOSS and its
     sketch and nothing else (swDelete_Advanced | swDelete_Absorbed).

    python tests/live_delete_features.py --output D:\\...\\delete.SLDPRT --report D:\\...\\report.json
"""
import argparse
import json
import logging
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from solidworks_mcp import server  # noqa: E402
from solidworks_mcp.automation import SolidWorksAutomation  # noqa: E402
from solidworks_mcp.automation import checkpoints  # noqa: E402
from solidworks_mcp.automation.com_utils import com_get, detect_modal_dialog  # noqa: E402
from solidworks_mcp.automation.session_lease import SessionLease  # noqa: E402
from tests.live_tree_part import build, close_active, feature_names, ok  # noqa: E402

DEPENDENTS = {'A_UPTO', 'C_SURF', 'B_MIRROR', 'BB_JOIN', 'D_UPTO', 'E_SK', 'E_BOSS', 'F_FILLET'}


def state(sw):
    doc = sw.app.ActiveDoc
    return {'features': feature_names(sw, doc),
            'bodies': sorted(str(com_get(body, 'Name')) for body in sw._get_solid_bodies(doc)),
            'dirty': bool(com_get(doc, 'GetSaveFlag'))}


def call(name, arguments):
    return server._call_tool_direct(name, arguments)


def acceptance(path):
    sw = SolidWorksAutomation()
    assert sw.connect()['success']
    server.sw_automation = sw
    build(sw, path)
    start = state(sw)
    report = {'features': len(start['features']), 'bodies': start['bodies']}
    store = checkpoints.document_directory(path)

    refused = call('delete_features', {'names': ['B_BOX']})
    error = refused['data']['error']
    listed = {item['feature'] for item in error['details']['would_break']}
    report['refused'] = {'code': refused['error_name'], 'would_break': sorted(listed),
                         'absorbed': error['details']['absorbed'], 'planning_ms': error['details']['planning_ms'],
                         'actions': [item['why'] for item in error['recommended_actions']]}
    assert refused['error_name'] == 'DELETE_CASCADE_REFUSED', refused
    assert DEPENDENTS <= listed, sorted(DEPENDENTS - listed)
    assert state(sw) == start and not store.exists(), 'a refused call changes nothing'

    dry = ok(call('delete_features', {'names': ['B_BOX'], 'dry_run': True}))
    report['dry_run'] = {'would_refuse': dry['would_refuse'],
                         'same_list': {item['feature'] for item in dry['would_break']} == listed}
    assert dry['would_refuse'] and report['dry_run']['same_list'] and state(sw) == start

    cascade = ok(call('delete_features', {'names': ['B_BOX'], 'allow_cascade': True}))
    after = state(sw)
    report['allow_cascade'] = {key: cascade.get(key) for key in ('deleted', 'broken', 'unexpected_breaks',
                                                                  'bodies_removed', 'bodies_added', 'timings_ms')}
    report['allow_cascade']['checkpoint'] = cascade['checkpoint']
    assert sorted(cascade['deleted']) == ['B_BOX', 'B_SK'], cascade['deleted']
    assert set(start['features']) - set(after['features']) == {'B_BOX', 'B_SK'}
    assert not cascade['unexpected_breaks'], cascade
    undo = cascade['undo']['arguments']
    restored = call(undo['name'], undo['arguments'])
    assert restored['success'], restored
    report['undo'] = {'elapsed_ms': restored['data']['elapsed_ms'], 'back': state(sw) == start}
    assert report['undo']['back'], (state(sw), start)

    chain = refused['data']['error']['recommended_actions'][0]['arguments']['arguments']
    whole = ok(call('delete_features', chain))
    remaining = state(sw)
    report['whole_chain'] = {'names': chain['names'], 'deleted': len(whole['deleted']),
                             'healthy': whole['health']['healthy'], 'bodies': remaining['bodies']}
    assert whole['health']['healthy'] and 'G_FREE' in remaining['bodies'], whole
    ok(call('restore_checkpoint', {'checkpoint_id': whole['checkpoint']['checkpoint_id'], 'discard_unsaved': True}))
    assert state(sw) == start

    public = call('delete_feature', {'name': 'B_MIRROR'})
    report['public_delete_feature_refused'] = public['error_name']
    assert public['error_name'] == 'DELETE_CASCADE_REFUSED', public
    fillet = ok(call('delete_feature', {'name': 'F_FILLET'}))
    report['public_delete_feature_leaf'] = fillet['deleted']
    assert fillet['deleted'] == ['F_FILLET'] and fillet['health']['healthy'], fillet
    ok(call('restore_checkpoint', {'checkpoint_id': fillet['checkpoint']['checkpoint_id'], 'discard_unsaved': True}))

    before = state(sw)['features']
    legacy = sw.delete_feature('E_BOSS', delete_absorbed=True)
    gone = sorted(set(before) - set(state(sw)['features']))
    report['internal_delete_feature'] = {'success': legacy['success'], 'removed': gone}
    assert legacy['success'] and gone == ['E_BOSS', 'E_SK'], gone

    report['dialog_open'] = detect_modal_dialog().get('modal')
    assert not report['dialog_open']
    close_active(sw)
    shutil.rmtree(store, ignore_errors=True)
    report['status'] = 'DELETE_FEATURES_PASS'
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
