"""Live: the revision of an assembly follows the content of its part files (6.46.0rc12) on SW2026.

    python tests/live_assembly_revision.py --output D:/.../revision_a

Through MCP on 6.46.0rc11 an assembly edit was reverted and the part then edited by its own program: the assembly
got the revision of the reverted state, because the update stamp of a part is saved with it (probe p35) and two
edits from one saved state end on the same stamp. The axle set of tests/live_assembly_topdown.py: the revision stays
the same when the assembly is closed and opened again; an edit, a contradicting edit and its revert bring back the
revision of the content after the first edit; the wheel edited by its own program after the revert gives a revision
that no earlier state had. The report is <output>/report.json.
"""
import json

from live_common import call, expert, run  # noqa: E402
from live_assembly_topdown import AXLE, SET, WHEEL  # noqa: E402

CLOSE = r"""import json
sw.CloseDoc(ARGS['title'])
print(json.dumps({'closed': True}))
"""


async def revision(path):
    found = (await call('get_model_context', {'document_path': path, 'detail': 'revision'}, quiet=True))[0]
    return (found.get('data') or {}).get('revision')


async def edit(target, **arguments):
    result, _, text = await call('execute_model_code', {'mode': 'edit', 'document_path': target,
                                                        'expected_revision': await revision(target), **arguments})
    assert result.get('success'), text[:1500]
    return (result.get('data') or {}).get('revision')


async def main(output, report, save):
    (output / 'axle.py').write_text(AXLE, encoding='utf-8')
    (output / 'wheel.py').write_text(WHEEL, encoding='utf-8')
    target, wheel = str(output / 'set.SLDASM'), str(output / 'parts' / 'wheel.SLDPRT')
    created, _, text = await call('execute_model_code', {'mode': 'create', 'code': SET, 'output_path': target})
    assert created.get('success'), text[:1500]
    revisions = {'created': (created.get('data') or {}).get('revision'), 'read': await revision(target)}
    closed, _, _ = await expert('execute_python', {'code': CLOSE, 'args': {'title': 'set.SLDASM'}})
    report['reopen'] = {'closed': closed.get('success')}
    revisions['reopened'] = await revision(target)          # get_model_context opens it again
    revisions['first_edit'] = await edit(target, parameters={'fit': 0.5})
    revisions['contradiction'] = await edit(target, parameters={'fit': -0.2})
    reverted, _, text = await call('execute_model_code', {'mode': 'revert', 'document_path': target,
                                                          'expected_revision': await revision(target)})
    report['revert'] = (reverted.get('data') or {}).get('parts_restored') or text[:800]
    revisions['reverted'] = (reverted.get('data') or {}).get('revision')
    revisions['reverted_read'] = await revision(target)
    wheel_edit, _, text = await call('execute_model_code', {'mode': 'edit', 'document_path': wheel,
                                                            'expected_revision': await revision(wheel),
                                                            'parameters': {'bore': 5.2}, 'observe': False})
    report['wheel_own_edit'] = wheel_edit.get('success')
    revisions['part_edited'] = await revision(target)
    report['revisions'] = revisions
    save()
    checks = {
        'a create answers the revision get_model_context reads': revisions['created'] == revisions['read'],
        'closing and opening again keeps the revision': report['reopen'].get('closed') is True and
            revisions['reopened'] == revisions['created'],
        'every edit gives a new revision': len({revisions[key] for key in ('created', 'first_edit',
                                                                         'contradiction')}) == 3,
        'revert gives the revision of the content it puts back': report['revert'] == ['wheel.SLDPRT'] and
            revisions['reverted'] == revisions['reverted_read'] == revisions['first_edit'],
        'the part edited by its own program after the revert: a revision no earlier state had':
            report['wheel_own_edit'] is True and revisions['part_edited'] not in
            {revisions[key] for key in ('created', 'first_edit', 'contradiction', 'reverted')},
    }
    report['checks'] = checks
    report['status'] = 'PASSED' if all(checks.values()) else 'FAILED: ' + ', '.join(
        name for name, passed in checks.items() if not passed)
    save()


if __name__ == '__main__':
    run(main, __doc__)
