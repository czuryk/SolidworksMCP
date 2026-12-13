"""Live: checkpoints of a part for raw-API work.

Builds a cube, takes a checkpoint, adds and saves a boss, restores; repeats with unsaved changes
(refused without discard_unsaved, a SaveAs copy for the checkpoint); runs a failing script with
execute_python(checkpoint=true) and follows its first recommended action. With --large, times a
checkpoint of an existing saved part (its bytes are only read). The checkpoint folder of the test
cube is removed at the end.

    python tests/live_checkpoints.py --output D:\\...\\checkpoints.SLDPRT --report D:\\...\\report.json
        [--large D:\\...\\big_part.SLDPRT]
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
from solidworks_mcp.automation.com_utils import com_get  # noqa: E402
from solidworks_mcp.automation.session_lease import SessionLease  # noqa: E402

CUBE = "model.prism('Box', [(-10, -10), (10, -10), (10, 10), (-10, 10)], 20)"
# A boss beside the cube: one sketch, one extrusion, one new body (raw COM for the sketch: the
# legacy draw_circle refuses when its pixel check of the working view fails).
BOSS = '''
from solidworks_mcp.automation.com_utils import standard_plane_features
doc = automation.app.ActiveDoc
plane = standard_plane_features(automation, doc)['Front']
doc.ClearSelection2(True)
assert plane.Select2(False, 0)
manager = doc.SketchManager
manager.InsertSketch(True)
manager.AddToDB = True
try:
    assert manager.CreateCircleByRadius(.03, 0., 0., .003) is not None
finally:
    manager.AddToDB = False
manager.InsertSketch(True)
made = automation.advanced_extrude(end_condition='blind', depth=5, merge=False, unit='mm')
assert made['success'], made
'''


def state(sw):
    doc = sw.app.ActiveDoc
    return {'features': int(com_get(doc, 'GetFeatureCount')),
            'bodies': sorted(str(com_get(b, 'Name')) for b in sw._get_solid_bodies(doc)),
            'dirty': bool(com_get(doc, 'GetSaveFlag'))}


def ok(answer):
    assert answer.get('success'), answer
    return answer['data']


def add_boss(sw):
    exec(BOSS, {'automation': sw})


def acceptance(path, large=None):
    sw = SolidWorksAutomation()
    ok(sw.execute_model_code(CUBE, mode='create', output_path=str(path), observe=False))
    revision = ok(sw.get_model_context())['revision']
    start = state(sw)
    report = {'start': start}

    first = ok(sw.create_checkpoint(label='live start'))
    report['saved_checkpoint'] = {key: first[key] for key in ('method', 'size_mb', 'elapsed_ms', 'features')}
    assert first['method'] == 'saved_native_bytes'

    add_boss(sw)
    ok(sw.save_document())
    changed = state(sw)
    assert changed['features'] > start['features'] and len(changed['bodies']) == len(start['bodies']) + 1, changed
    restored = ok(sw.restore_checkpoint(first['checkpoint_id']))
    after = state(sw)
    report['restore_after_saved_change'] = {'elapsed_ms': restored['elapsed_ms'], 'state': after,
                                            'revision_back': restored['revision'] == revision,
                                            'replaced_state_checkpoint_id': restored['replaced_state_checkpoint_id']}
    assert after == start, (after, start)
    assert restored['revision'] == revision

    add_boss(sw)
    unsaved = state(sw)
    assert unsaved['dirty']
    copy = ok(sw.create_checkpoint(label='with unsaved boss'))
    assert copy['method'] == 'save_as_copy' and copy['unsaved_changes_included'], copy
    assert state(sw)['dirty'], 'a checkpoint copy must leave the document dirty'
    refused = sw.restore_checkpoint(first['checkpoint_id'])
    assert refused['error_name'] == 'DOCUMENT_DIRTY', refused
    ok(sw.restore_checkpoint(first['checkpoint_id'], discard_unsaved=True))
    assert state(sw) == start
    back = ok(sw.restore_checkpoint(copy['checkpoint_id']))
    report['unsaved_changes'] = {'copy_elapsed_ms': copy['elapsed_ms'], 'refused_without_discard': True,
                                 'restored_copy_bodies': back['bodies']}
    assert sorted(back['bodies']) == unsaved['bodies'], back
    ok(sw.restore_checkpoint(first['checkpoint_id']))

    server.sw_automation = sw
    failed = server._execute_python_fixed(BOSS + 'raise RuntimeError("script failed after the boss")', None, True)
    assert not failed['success'], failed
    action = failed['data']['error']['recommended_actions'][0]
    assert action['arguments']['name'] == 'restore_checkpoint', action
    assert state(sw)['features'] > start['features']
    ok(sw.restore_checkpoint(**action['arguments']['arguments']))
    report['failed_script'] = {'first_action': action, 'state_after_restore': state(sw)}
    assert state(sw) == start

    if large:
        opened = ok(sw.open_document(str(large)))
        timed = time.perf_counter()
        big = ok(sw.create_checkpoint(label='timing'))
        report['large_part'] = {'path': str(large), 'size_mb': big['size_mb'], 'method': big['method'],
                                'elapsed_ms': big['elapsed_ms'],
                                'wall_ms': round((time.perf_counter() - timed) * 1000)}
        part = Path(big['path'])
        for item in (part, checkpoints.manifest_path(part)):
            item.unlink(missing_ok=True)
        try:
            part.parent.rmdir()          # Only when the timing checkpoint was the folder's only one.
        except OSError:
            pass
        sw.app.CloseDoc(opened['name'])

    doc = sw.app.ActiveDoc
    if doc is not None and checkpoints.canonical(sw._get_doc_path(doc)) == checkpoints.canonical(path):
        sw.app.CloseDoc(sw._get_doc_title(doc))
    shutil.rmtree(checkpoints.document_directory(path), ignore_errors=True)
    report['status'] = 'CHECKPOINTS_PASS'
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--output', required=True, help='New .SLDPRT path for the test cube')
    parser.add_argument('--report', required=True, help='JSON report path')
    parser.add_argument('--large', help='Existing saved part to time a checkpoint of (read only)')
    args = parser.parse_args()
    output = Path(args.output).resolve()
    if output.exists():
        raise SystemExit(f'{output} exists; pass a new path')
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(message)s')
    with SessionLease():
        result = acceptance(output, Path(args.large).resolve() if args.large else None)
    Path(args.report).write_text(json.dumps(result, indent=2), encoding='utf-8')
    print(json.dumps(result, indent=2))
