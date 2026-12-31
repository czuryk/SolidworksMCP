"""Live: a master part that holds the skeleton of an assembly (asm.master; 6.46.0rc16) on SW2026.

    python tests/live_assembly_master.py --output D:/.../master_a

The skeleton is a shape program without a solid: the shared parameters (axle diameter, fit, wheel height), the port
'hub' at the wheel height and a ground plane. The assembly program places it fixed at the origin, builds the axle and
the wheel from its parameters, places the wheel on the hub point and mates the wheel to the hub port. Raising the
wheel height rebuilds only the skeleton: its port is rebuilt, the mates on it break (probe p41) and are made again,
and the wheel stands at the new height. Changing the shared diameters rebuilds the skeleton, the axle and the wheel,
and the clearance follows. revert puts the whole set back. The skeleton edited by its own program with the assembly
closed: an edit of the assembly with nothing changed makes the broken mates again and the wheel
follows the port (PART_CHANGED_OUTSIDE). The report is <output>/report.json.
"""
import json

from live_common import call, expert, run  # noqa: E402
from live_assembly_topdown import AXLE, WHEEL  # noqa: E402

SKELETON = """axle_d = model.parameter('axle_d', 4.0)
fit = model.parameter('fit', 0.3)
height = model.parameter('wheel_height', 5.0)
model.port('hub', (0, height, 0), (0, 1, 0))
model.plane('ground', points=((0, 0, 0), (1, 0, 0), (0, 0, 1)))
"""
MASTER = """asm = assembly('Master set')
m = asm.master('skeleton', 'skeleton.py', 'parts/skeleton.SLDPRT')
d, fit = m.parameter('axle_d'), m.parameter('fit')
axle = asm.part_from_program('axle', 'axle.py', 'parts/axle.SLDPRT', parameters={'d': d})
wheel = asm.part_from_program('wheel', 'wheel.py', 'parts/wheel.SLDPRT', parameters={'bore': d + fit},
                              at=m.point('hub'))
asm.mate.concentric(wheel.port('bore'), m.port('hub'), name='wheel_on_hub')
asm.mate.coincident(wheel.port('bore'), m.port('hub'), name='wheel_at_hub')
asm.check.clearance(axle, wheel, min=0.1, max=0.3)
asm.check.no_interference()
"""
CLOSE = r"""import json
for title in ARGS['titles']:
    sw.CloseDoc(title)
print(json.dumps(True))
"""


def check(data, kind):
    return next((item for item in (data or {}).get('checks') or [] if item.get('kind') == kind), {})


def at(data, name):
    return next((item.get('at') for item in (data or {}).get('components') or [] if item.get('name') == name), None)


def actions(data):
    return {item['component']: item['action'] for item in (data or {}).get('parts') or []}


def near(value, expected, tolerance=2e-3):
    return value is not None and abs(value - expected) <= tolerance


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
    for name, text in (('skeleton', SKELETON), ('axle', AXLE), ('wheel', WHEEL)):
        (output / f'{name}.py').write_text(text, encoding='utf-8')
    target = str(output / 'set.SLDASM')
    analyzed, _, text = await call('execute_model_code', {'mode': 'analyze', 'code': MASTER, 'output_path': target})
    report['analyze'] = analyzed.get('data') or text[:2000]
    created, create_sec, text = await call('execute_model_code', {'mode': 'create', 'code': MASTER,
                                                                  'output_path': target})
    report['create'] = {'success': created.get('success'), 'seconds': create_sec, 'data': created.get('data'),
                        'text': text[:1500]}
    save()
    facts, _, _ = await call('inspect_model', {'document_path': target, 'expected_revision': 'current'})
    report['facts'] = {item['name']: item.get('bodies') for item in (facts.get('data') or {}).get('components') or []}
    raised = await edit(report, save, 'edit_height', target, parameters={'wheel_height': 8})
    shared = await edit(report, save, 'edit_shared', target, parameters={'axle_d': 5, 'fit': 0.5})
    reverted, revert_sec, text = await call('execute_model_code', {'mode': 'revert', 'document_path': target,
                                                                   'expected_revision': await revision(target)})
    report['revert'] = {'success': reverted.get('success'), 'seconds': revert_sec, 'data': reverted.get('data'),
                        'text': text[:1500]}
    again = await edit(report, save, 'edit_again', target)
    # C6: the skeleton edited by its own program with the assembly closed.
    await expert('execute_python', {'code': CLOSE, 'args': {'titles': ['set.SLDASM']}})
    skeleton = str(output / 'parts' / 'skeleton.SLDPRT')
    own, _, text = await call('execute_model_code', {'mode': 'edit', 'document_path': skeleton,
                                                     'expected_revision': await revision(skeleton),
                                                     'parameters': {'wheel_height': 10}, 'observe': False})
    report['skeleton_own_edit'] = {'success': own.get('success'), 'text': text[:600]}
    await expert('execute_python', {'code': CLOSE, 'args': {'titles': ['skeleton.SLDPRT']}})
    outside = await edit(report, save, 'edit_after_skeleton', target)

    create = report['create']['data'] or {}
    draft = report['analyze'] if isinstance(report['analyze'], dict) else {}
    plan_raised, plan_outside = raised.get('plan') or {}, outside.get('plan') or {}
    pairs = ['wheel_on_hub', 'wheel_at_hub']
    holding = lambda data: (data.get('mates') or {}).get('holding') == 2
    checks = {
        'analyze: the skeleton has no box, the wheel stands on the hub point, the mates meet':
            draft.get('parameters') == {'axle_d': 4.0, 'fit': 0.3, 'wheel_height': 5.0} and
            at(draft, 'wheel') == [0.0, 5.0, 0.0] and
            [(item['name'], item['satisfied']) for item in draft.get('mates') or []] == [(name, True) for name in pairs],
        'create builds the skeleton, the axle and the wheel; clearance 0.15 mm, mates hold':
            created.get('success') is True and actions(create) == {'skeleton': 'built', 'axle': 'built',
                                                                    'wheel': 'built'} and
            near(check(create, 'clearance').get('clearance_mm'), 0.15) and holding(create),
        'the skeleton component has no bodies': report['facts'].get((create.get('components') or [{}])[0].get(
            'component')) == 0,
        # H-04 (18.12.2026): the mates of a component the edit moves are planned to be made again, broken or not.
        'the wheel height rebuilds only the skeleton, makes the mates again, the wheel follows':
            report['edit_height']['success'] is True and plan_raised.get('parts_rebuild') == ['skeleton'] and
            plan_raised.get('move') == ['wheel'] and sorted(plan_raised.get('mates_add') or []) == sorted(pairs)
            and at(raised, 'wheel') == [0.0, 8.0, 0.0] and holding(raised) and
            near(check(raised, 'clearance').get('clearance_mm'), 0.15),
        'the shared diameters rebuild the skeleton, the axle and the wheel; clearance 0.25 mm':
            report['edit_shared']['success'] is True and
            actions(shared) == {'skeleton': 'rebuilt', 'axle': 'rebuilt', 'wheel': 'rebuilt'} and
            near(check(shared, 'clearance').get('clearance_mm'), 0.25) and holding(shared) and
            at(shared, 'wheel') == [0.0, 8.0, 0.0],
        'revert puts the set back (the wheel at 8 mm, clearance 0.15 mm)':
            report['revert']['success'] is True and
            sorted((report['revert']['data'] or {}).get('parts_restored') or []) ==
            ['axle.SLDPRT', 'skeleton.SLDPRT', 'wheel.SLDPRT'] and
            near(check(again, 'clearance').get('clearance_mm'), 0.15) and at(again, 'wheel') == [0.0, 8.0, 0.0] and
            holding(again),
        'C6: the skeleton edited by its own program; the edit makes the broken mates again, the wheel follows':
            report['skeleton_own_edit']['success'] is True and report['edit_after_skeleton']['success'] is True and
            sorted(plan_outside.get('mates_made_again') or []) == sorted(pairs) and
            at(outside, 'wheel') == [0.0, 10.0, 0.0] and holding(outside) and
            'PART_CHANGED_OUTSIDE' in [item.get('code') for item in outside.get('warnings') or []],
    }
    report['checks'] = checks
    report['status'] = 'PASSED' if all(checks.values()) else 'FAILED: ' + ', '.join(
        name for name, passed in checks.items() if not passed)
    save()


if __name__ == '__main__':
    run(main, __doc__)
