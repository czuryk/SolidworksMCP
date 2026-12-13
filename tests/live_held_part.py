"""Live: a part that an open assembly holds is edited and reverted by its shape program (6.46.0rc13) on SW2026.

    python tests/live_held_part.py --output D:/.../held_a

On 6.46.0rc12 (probe p35) the revert of such a part could not replace its file (the open assembly holds it locked),
answered document_restored: false and left the session quarantined; a failed edit of it took the same path. A block
with a rounded rim (the fillet of tests/live_changes_acceptance.py, R 2 mm) and a peg are placed by an assembly
program, which stays open. An edit to R 6 fails in SolidWorks: the part is read again from its file (forced: it
held the failed state while it counted as unchanged), its revision is the one before, the answer says
document_restored: true and the session is not quarantined. An edit to R 3 works in place; the revert of the
part puts its file back byte for byte with the assembly still open, and the assembly shows the part as it was. The
report is <output>/report.json.
"""
import hashlib
import json
from pathlib import Path

from live_common import call, expert, run  # noqa: E402

RIM = ('R = model.parameter("R", 2)\n'
       'block = model.rounded_prism("Block", 10, 10, 10, 0, center=(0, 0, 5))\n'
       'model.fillet("Rim", block, R, edges={"planar_loop": {"axis": "Z", "side": "max"}})\n')
PEG = "model.revolve('Peg', [(0, 1.5), (10, 1.5)])\n"
HOLDER = """asm = assembly('Holder')
asm.part('rim', 'rim.SLDPRT')
asm.part('peg', 'peg.SLDPRT', at=(20, 0, 0))
asm.check.no_interference()
"""
CLOSE = r"""import json
for title in ARGS['titles']:
    sw.CloseDoc(title)
print(json.dumps({'closed': ARGS['titles']}))
"""
VOLUME = r"""import json
from solidworks_mcp.automation.com_utils import com_get
volume_of = volume
rim = component(ARGS['rim'])
titles = [str(com_get(item, 'GetTitle')) for item in list(com_get(sw, 'GetDocuments', default=None) or [])]
print(json.dumps({'volume_mm3': round(sum(volume_of(b) for b in bodies_of(rim)), 4), 'documents': titles}))
"""


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


async def revision(path):
    found = (await call('get_model_context', {'document_path': path, 'detail': 'revision'}, quiet=True))[0]
    return (found.get('data') or {}).get('revision')


async def quarantined():
    status = (await call('get_executor_status', {}, quiet=True))[0]
    return (status.get('data') or {}).get('quarantined')


async def script(code, target, args):
    result, _, text = await expert('execute_python', {'code': code, 'document_path': target, 'args': args})
    if not result.get('success'):
        return {'failed': text[:2000]}
    return json.loads(((result.get('data') or {}).get('stdout') or '{}').strip().splitlines()[-1])


async def main(output, report, save):
    rim, peg, target = str(output / 'rim.SLDPRT'), str(output / 'peg.SLDPRT'), str(output / 'holder.SLDASM')
    for path, code in ((rim, RIM), (peg, PEG)):
        made, _, text = await call('execute_model_code', {'mode': 'create', 'code': code, 'observe': False,
                                                          'output_path': path})
        assert made.get('success'), text[:1500]
    await expert('execute_python', {'code': CLOSE, 'args': {'titles': ['rim.SLDPRT', 'peg.SLDPRT']}})
    created, _, text = await call('execute_model_code', {'mode': 'create', 'code': HOLDER, 'output_path': target})
    assert created.get('success'), text[:1500]
    names = {item['name']: item['component'] for item in (created.get('data') or {}).get('components') or []}
    report['start'] = await script(VOLUME, target, {'rim': names['rim']})
    before = {'revision': await revision(rim), 'sha': sha(rim)}
    report['before'] = before
    failed, _, text = await call('execute_model_code', {'mode': 'edit', 'document_path': rim,
                                                        'expected_revision': before['revision'],
                                                        'parameters': {'R': 6}, 'observe': False})
    error = (failed.get('data') or {}).get('error') or {}
    report['failed_edit'] = {'success': failed.get('success'), 'code': error.get('code'),
                             'document_restored': error.get('document_restored'), 'text': text[:600],
                             'quarantined': await quarantined(), 'revision_after': await revision(rim),
                             'sha_after': sha(rim)}
    save()
    edited, _, text = await call('execute_model_code', {'mode': 'edit', 'document_path': rim,
                                                        'expected_revision': await revision(rim),
                                                        'parameters': {'R': 3}, 'observe': False})
    report['edit'] = {'success': edited.get('success'), 'text': text[:400]}
    report['edited'] = await script(VOLUME, target, {'rim': names['rim']})
    reverted, _, text = await call('execute_model_code', {'mode': 'revert', 'document_path': rim,
                                                          'expected_revision': await revision(rim),
                                                          'observe': False})
    report['revert'] = {'success': reverted.get('success'), 'status': (reverted.get('data') or {}).get('status'),
                        'text': text[:600], 'quarantined': await quarantined(), 'sha_after': sha(rim)}
    report['reverted'] = await script(VOLUME, target, {'rim': names['rim']})
    save()
    start, edited_volume, reverted_volume = (report[key].get('volume_mm3') for key in ('start', 'edited', 'reverted'))
    checks = {
        'the assembly holds the part while it is edited': 'holder.SLDASM' in (report['start'].get('documents') or []),
        'a failed edit of the held part reads it again: restored, no quarantine':
            report['failed_edit']['success'] is False and report['failed_edit']['code'] == 'NATIVE_REBUILD_FAILED'
            and report['failed_edit']['document_restored'] is True and report['failed_edit']['quarantined'] is False
            and report['failed_edit']['revision_after'] == before['revision'] and
            report['failed_edit']['sha_after'] == before['sha'],
        'an edit of the held part works in place': report['edit']['success'] is True and
            edited_volume is not None and start is not None and abs(edited_volume - start) > 1,
        'the revert of the held part puts its file back, no quarantine':
            report['revert']['success'] is True and report['revert']['status'] == 'NATIVE_GEOMETRY_REVERTED' and
            report['revert']['quarantined'] is False and report['revert']['sha_after'] == before['sha'],
        'the assembly shows the reverted part': reverted_volume is not None and abs(reverted_volume - start) < 1e-3
            and 'holder.SLDASM' in (report['reverted'].get('documents') or []),
    }
    report['checks'] = checks
    report['status'] = 'PASSED' if all(checks.values()) else 'FAILED: ' + ', '.join(
        name for name, passed in checks.items() if not passed)
    save()


if __name__ == '__main__':
    run(main, __doc__)
