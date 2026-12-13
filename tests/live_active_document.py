"""Live: the active document on SW2026 with two open parts.

    python tests/live_active_document.py --output D:/.../active_a

Parts Body and Wheel are built and stay open; Body is made active. Then every read-only tool addressed to Wheel
answers for Wheel and leaves Body active (activated: true, active_restored: Body): get_model_context(document_path),
probe_model rays, section_reference with the STL of Wheel, compare_mesh against it, observe_model and inspect_model.
An edit and a revert of Wheel by document_path give Body back as well (6.46.0rc21);
an edit of the active Wheel leaves it active. The report is <output>/report.json.
"""
from live_common import active_path, call, expert, run, same_path  # noqa: E402

BODY = "model.rounded_prism('Body', 40, 20, 10, 0, center=(0, 5, 0), axis='Y')\n"
WHEEL = "model.revolve('Wheel', [(0, 12), (8, 12)], axis='Z')\n"


async def main(output, report, save):
    body, wheel = str(output / 'Body.SLDPRT'), str(output / 'Wheel.SLDPRT')
    revisions = {}
    for path, source in ((body, BODY), (wheel, WHEEL)):
        created, _, text = await call('execute_model_code', {'mode': 'create', 'output_path': path, 'code': source,
                                                             'observe': False})
        assert created.get('success'), text[:3000]
        revisions[path] = created['data']['revision']
    exported, _, text = await call('export_model', {'document_path': wheel, 'expected_revision': revisions[wheel],
                                                    'directory': str(output / 'wheel_export')})
    assert exported.get('success'), text[:3000]
    stl = str(output / 'wheel_export' / 'stl' / 'Wheel.stl')
    opened, _, text = await expert('open_document', {'filepath': body})
    assert opened.get('success') and same_path(await active_path(), body), text[:2000]
    checks = {}

    async def check(label, name, arguments, described=None):
        result, wall, text = await call(name, arguments)
        assert result.get('success'), text[:3000]
        data = result.get('data') or {}
        now = await active_path()
        checks[label] = {'wall_sec': wall, 'activated': data.get('activated'),
                         'active_restored': data.get('active_restored'), 'active_after': now}
        save()
        assert same_path(now, body), (label, now)
        assert data.get('activated') is True and same_path(data.get('active_restored'), body), (label, checks[label])
        if described is not None:
            assert same_path(described(data), wheel), (label, described(data))
        return data

    await check('get_model_context', 'get_model_context', {'document_path': wheel},
                described=lambda data: (data.get('document') or {}).get('path'))
    rays = await check('probe_model', 'probe_model', {
        'mode': 'rays', 'document_path': wheel, 'rays': [{'origin': [0, 50, 4], 'direction': [0, -1, 0]}]})
    assert abs(rays['rays'][0]['hit']['point'][1] - 12) < 1e-3, rays['rays']
    await check('section_reference', 'section_reference', {'document_path': wheel, 'reference_mesh': stl,
                                                           'plane': {'axis': 'Z', 'offset_mm': 4}})
    await check('compare_mesh', 'compare_mesh', {'document_path': wheel, 'reference_mesh': stl, 'views': []})
    await check('observe_model', 'observe_model', {'document_path': wheel, 'expected_revision': revisions[wheel],
                                                   'views': ['front'], 'return_images': 'paths'})
    await check('inspect_model', 'inspect_model', {'document_path': wheel, 'expected_revision': revisions[wheel],
                                                   'bodies': ['Wheel']})
    report['read_only'] = checks
    # 6.46.0rc21: an edit and a revert by document_path give Body back as well.
    edited, _, text = await call('execute_model_code', {
        'mode': 'edit', 'document_path': wheel, 'expected_revision': revisions[wheel], 'observe': False,
        'patch': [{'old': '(8, 12)', 'new': '(9, 12)'}]})
    assert edited.get('success'), text[:3000]
    now = await active_path()
    report['edit'] = {'active_after': now, 'activated': (edited.get('data') or {}).get('activated'),
                      'active_restored': (edited.get('data') or {}).get('active_restored')}
    save()
    assert same_path(now, body) and same_path(report['edit']['active_restored'], body), report['edit']
    reverted, _, text = await call('execute_model_code', {
        'mode': 'revert', 'document_path': wheel, 'expected_revision': edited['data']['revision'], 'observe': False})
    assert reverted.get('success'), text[:3000]
    now = await active_path()
    report['revert'] = {'active_after': now, 'active_restored': (reverted.get('data') or {}).get('active_restored')}
    save()
    assert same_path(now, body), report['revert']
    # Without document_path switching nothing, nothing is restored: the edited part is the active one.
    opened, _, text = await expert('open_document', {'filepath': wheel})
    assert opened.get('success') and same_path(await active_path(), wheel), text[:2000]
    again, _, text = await call('execute_model_code', {
        'mode': 'edit', 'document_path': wheel, 'expected_revision': reverted['data']['revision'], 'observe': False,
        'patch': [{'old': '(8, 12)', 'new': '(10, 12)'}]})
    assert again.get('success'), text[:3000]
    report['edit_active'] = {'active_after': await active_path(),
                             'active_restored': (again.get('data') or {}).get('active_restored')}
    save()
    assert same_path(report['edit_active']['active_after'], wheel) and not report['edit_active']['active_restored']
    report['status'] = 'ACTIVE_DOCUMENT_PASS'


if __name__ == '__main__':
    run(main, __doc__)
