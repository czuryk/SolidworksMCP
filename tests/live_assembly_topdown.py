"""Live: top down, a master model and parts edited in place, on SW2026.

    python tests/live_assembly_topdown.py --output D:/.../topdown_a

An assembly program declares the axle diameter (axle_d) and the fit of the wheel on it (fit, diametral) and builds
both parts by their shape programs (axle.py, wheel.py) with asm.part_from_program: the axle with d = axle_d, the
wheel hole with bore = axle_d + fit; two mates on their ports hold the wheel on the axle. create builds the parts
and the assembly (clearance 0.15 mm, no external references); one edit of the parameters (axle_d 4 -> 5 and fit
0.3 -> 0.5) rebuilds the axle and the hole of the wheel, and the clearance in the answer follows (0.25 mm, baseline
names the change); an edit of fit alone rebuilds only the wheel; a contradiction (fit -0.2: the axle larger than the
hole) answers the interference (about 15.39 mm3, the pair in baseline as a new overlap) and revert puts the whole set
back (the assembly, the wheel file and its record, as before the contradiction). The wheel edited by its
own shape program while the assembly is open, and an assembly edit with no change measures again and names the
changed clearance (PART_CHANGED_OUTSIDE). The script helper edit_component makes a plane in the axle in the context
of the assembly and leaves the in-context edit. The report is <output>/report.json.
"""
import hashlib
import json
from pathlib import Path

from live_common import call, expert, run  # noqa: E402

AXLE = """d = model.parameter('d', 4.0)
model.revolve('Axle', [(-5, d / 2), (25, d / 2)])
model.port('shaft', (0, 0, 0), (0, 1, 0))
"""
WHEEL = """bore = model.parameter('bore', 4.3)
model.prism('Hub', [(-10, -10), (10, -10), (10, 10), (-10, 10)], 10, center=(0, 5, 0), axis='Y')
model.revolve('Hole', [(-1, bore / 2), (11, bore / 2)])
model.combine('Wheel', ['Hub', 'Hole'], operation='difference')
model.port('bore', (0, 0, 0), (0, 1, 0))
"""
SET = """asm = assembly('Axle set')
d = asm.parameter('axle_d', 4.0)
fit = asm.parameter('fit', 0.3)
axle = asm.part_from_program('axle', 'axle.py', 'parts/axle.SLDPRT', parameters={'d': d})
wheel = asm.part_from_program('wheel', 'wheel.py', 'parts/wheel.SLDPRT', parameters={'bore': d + fit},
                              at=(0, 5, 0))
asm.mate.concentric(wheel.port('bore'), axle.port('shaft'), name='wheel_on_axle')
asm.mate.distance(axle.port('shaft'), wheel.port('bore'), 5, name='wheel_height')
asm.check.clearance(axle, wheel, min=0.1, max=0.3)
asm.check.no_interference()
"""
REFERENCES = r"""import json
from solidworks_mcp.automation.com_utils import com_get, typed
from solidworks_mcp.automation.external_refs import references
found = {}
for item in components():
    model = typed(com_get(item, 'GetModelDoc2'), 'IModelDoc2')
    found[str(com_get(item, 'Name2'))] = len(references(model)) if model is not None else None
found['assembly'] = len(references(doc))
print(json.dumps(found))
"""
CONTEXT = r"""import json
from solidworks_mcp.automation.com_utils import com_get, typed
with edit_component(ARGS['axle']) as edit:
    top = typed(edit.part, 'IPartDoc').FeatureByName('Top Plane')
    edit.part.ClearSelection2(True)
    typed(top, 'IFeature').Select2(False, 0)
    plane = typed(edit.part.FeatureManager, 'IFeatureManager').InsertRefPlane(8, 0.007, 0, 0, 0, 0)
    name = str(com_get(plane, 'Name')) if plane is not None else None
result = dict(edit.result)
result.pop('references', None)
print(json.dumps({**result, 'plane': name, 'active': str(com_get(sw.ActiveDoc, 'GetTitle')),
                  'target': str(com_get(typed(doc, 'IAssemblyDoc').GetEditTarget(), 'GetTitle'))}))
"""


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def part_hash(path):
    record = json.loads(Path(path).with_suffix('.shape.json').read_text(encoding='utf-8'))
    return (record.get('program') or {}).get('program_hash')


def check(data, kind):
    return next((item for item in (data or {}).get('checks') or [] if item.get('kind') == kind), {})


def changed(data, name):
    return next((item for item in ((data or {}).get('baseline') or {}).get('changed') or []
                 if item.get('check') == name), {})


def actions(data):
    return {item['component']: item['action'] for item in (data or {}).get('parts') or []}


def near(value, expected, tolerance=2e-3):
    return value is not None and abs(value - expected) <= tolerance


async def script(code, target, args=None):
    result, _, text = await expert('execute_python', {'code': code, 'document_path': target, 'args': args or {}})
    if not result.get('success'):
        return {'failed': text[:3000]}
    data = result.get('data') or {}
    # A long output comes clipped, the whole text is in the file the answer names.
    printed = Path(data['stdout_path']).read_text(encoding='utf-8') if data.get('stdout_path') else data.get('stdout', '')
    return json.loads((printed or '{}').strip().splitlines()[-1])


async def revision(path):
    found = (await call('get_model_context', {'document_path': path, 'detail': 'revision'}, quiet=True))[0]
    return (found.get('data') or {}).get('revision')


async def edit(report, save, label, target, **arguments):
    result, seconds, text = await call('execute_model_code', {'mode': 'edit', 'document_path': target,
                                                              'expected_revision': await revision(target),
                                                              **arguments})
    report[label] = {'success': result.get('success'), 'seconds': seconds, 'data': result.get('data'),
                     'text': text[:1500]}
    save()
    return result.get('data') or {}


async def main(output, report, save):
    (output / 'axle.py').write_text(AXLE, encoding='utf-8')
    (output / 'wheel.py').write_text(WHEEL, encoding='utf-8')
    target = str(output / 'set.SLDASM')
    axle_file, wheel_file = output / 'parts' / 'axle.SLDPRT', output / 'parts' / 'wheel.SLDPRT'
    analyzed, _, text = await call('execute_model_code', {'mode': 'analyze', 'code': SET, 'output_path': target})
    report['analyze'] = analyzed.get('data') or text[:2000]
    created, create_sec, text = await call('execute_model_code', {'mode': 'create', 'code': SET,
                                                                  'output_path': target})
    report['create'] = {'success': created.get('success'), 'seconds': create_sec, 'data': created.get('data'),
                        'text': text[:1500]}
    save()
    names = {item['name']: item['component'] for item in (created.get('data') or {}).get('components') or []}
    report['references'] = await script(REFERENCES, target)
    planned, _, text = await call('execute_model_code', {'mode': 'analyze', 'document_path': target,
                                                         'parameters': {'axle_d': 5.0, 'fit': 0.5}})
    report['analyze_edit'] = planned.get('data') or text[:2000]
    save()
    both = await edit(report, save, 'edit_both', target, parameters={'axle_d': 5.0, 'fit': 0.5})
    wheel_only = await edit(report, save, 'edit_fit', target, parameters={'fit': 0.3})
    kept = {'wheel': sha(wheel_file), 'wheel_record': part_hash(wheel_file), 'axle': sha(axle_file),
            'assembly': sha(target)}
    contradiction = await edit(report, save, 'edit_contradiction', target, parameters={'fit': -0.2})
    contradiction_wheel = part_hash(wheel_file)
    reverted, revert_sec, text = await call('execute_model_code', {'mode': 'revert', 'document_path': target,
                                                                   'expected_revision': await revision(target)})
    report['revert'] = {'success': reverted.get('success'), 'seconds': revert_sec, 'data': reverted.get('data'),
                        'text': text[:1500]}
    restored = {'wheel': sha(wheel_file), 'wheel_record': part_hash(wheel_file), 'axle': sha(axle_file),
                'assembly': sha(target)}
    report['files'] = {'kept': kept, 'restored': restored, 'contradiction_wheel_record': contradiction_wheel}
    save()
    again = await edit(report, save, 'edit_again', target)
    # C6: the wheel edited by its own shape program while the assembly is open; the assembly follows.
    wheel_edit, _, text = await call('execute_model_code', {'mode': 'edit', 'document_path': str(wheel_file),
                                                            'expected_revision': await revision(str(wheel_file)),
                                                            'parameters': {'bore': 5.2}, 'observe': False})
    report['wheel_own_edit'] = {'success': wheel_edit.get('success'), 'text': text[:800]}
    outside = await edit(report, save, 'edit_after_part', target)
    report['in_context'] = await script(CONTEXT, target, {'axle': names.get('axle')})
    save()

    create = report['create']['data'] or {}
    draft = report['analyze'] if isinstance(report['analyze'], dict) else {}
    plan = (report['analyze_edit'] or {}).get('edit_plan') if isinstance(report['analyze_edit'], dict) else {}
    context = report['in_context'] if isinstance(report['in_context'], dict) else {}
    warnings = [item.get('code') for item in outside.get('warnings') or []]
    checks = {
        'analyze drafts both part programs (clearance about 0.15 mm)':
            actions(draft) == {'axle': 'build', 'wheel': 'build'} and
            near(check(draft, 'clearance').get('draft_clearance_mm'), 0.15, 0.005),
        'create builds both parts and the assembly: clearance 0.15 mm, mates hold':
            create.get('checks_passed') is True and actions(create) == {'axle': 'built', 'wheel': 'built'} and
            near(check(create, 'clearance').get('clearance_mm'), 0.15) and
            (create.get('mates') or {}).get('holding') == 2,
        'the program makes no external references': report['references'] == {names.get('axle'): 0,
                                                                              names.get('wheel'): 0, 'assembly': 0},
        'analyze with parameters shows the plan: both parts rebuilt':
            (plan or {}).get('parts_rebuild') == ['axle', 'wheel'] and
            (plan or {}).get('parameters') == {'axle_d': [4.0, 5.0], 'fit': [0.3, 0.5]},
        'one edit of the parameters rebuilds the axle and the hole: clearance 0.25 mm':
            report['edit_both']['success'] is True and actions(both) == {'axle': 'rebuilt', 'wheel': 'rebuilt'} and
            near(check(both, 'clearance').get('clearance_mm'), 0.25) and both.get('checks_passed') is True and
            [near(value, expected) for value, expected in
             zip(changed(both, 'clearance axle-wheel').get('clearance_mm') or [], (0.15, 0.25))] == [True, True],
        'an edit of fit alone rebuilds only the wheel':
            (wheel_only.get('plan') or {}).get('parts_rebuild') == ['wheel'] and
            actions(wheel_only) == {'axle': 'kept', 'wheel': 'rebuilt'} and
            near(check(wheel_only, 'clearance').get('clearance_mm'), 0.15),
        'the contradiction answers the interference and the pair':
            report['edit_contradiction']['success'] is True and contradiction.get('checks_passed') is False and
            check(contradiction, 'clearance').get('passed') is False and
            near(check(contradiction, 'clearance').get('overlap_mm3'), 15.39, 0.1) and
            [(item.get('a'), item.get('b')) for item in check(contradiction, 'no_interference').get('overlaps') or []]
            == [('axle', 'wheel')] and
            [(item.get('a'), item.get('b')) for item in changed(contradiction, 'no_interference').get('new_overlaps')
             or []] == [('axle', 'wheel')],
        'revert puts the set back: the assembly, the wheel file and its record':
            report['revert']['success'] is True and
            (report['revert']['data'] or {}).get('parts_restored') == ['wheel.SLDPRT'] and
            restored == kept and contradiction_wheel != kept['wheel_record'],
        'the reverted set measures as before the contradiction':
            near(check(again, 'clearance').get('clearance_mm'), 0.15) and again.get('checks_passed') is True and
            (again.get('baseline') or {}).get('changed') == [],
        'C6: a part edited by its own program, the assembly measures again and names the change':
            report['wheel_own_edit']['success'] is True and near(check(outside, 'clearance').get('clearance_mm'), 0.1)
            and [near(value, expected) for value, expected in
                 zip(changed(outside, 'clearance axle-wheel').get('clearance_mm') or [], (0.15, 0.1))] == [True, True]
            and 'PART_CHANGED_OUTSIDE' in warnings,
        'edit_component edits the axle in context and leaves it again':
            context.get('ok') is True and bool(context.get('plane')) and context.get('references_added') == 0 and
            context.get('part_changed') is True and context.get('target') == 'set.SLDASM',
    }
    report['checks'] = checks
    report['status'] = 'PASSED' if all(checks.values()) else 'FAILED: ' + ', '.join(
        name for name, passed in checks.items() if not passed)
    save()


if __name__ == '__main__':
    run(main, __doc__)
