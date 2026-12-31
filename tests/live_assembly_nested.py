"""Live: export_model of an assembly with subassemblies and set_flexible (6.46.0rc33) on SW2026.

    python tests/live_assembly_nested.py --output D:/.../nested_a

Built in <output>: three parts (block 20 x 10 x 20, wheel R10 x 6, pin R2 x 10), a subassembly wheelsub of a wheel and
a pin, and car.SLDASM with the block and two instances of wheelsub 30 mm to either side. export_model of car writes a
STEP with 3 solids and 5 instance records (3 at the top, 2 inside the one subassembly definition), one STL per part in
its own coordinates (block, wheel, pin: the volumes of the parts) and a manifest of the 5 part instances with their
nested names. set_flexible makes wheelsub-2 flexible (wheelsub-1 stays rigid; get_model_context says so), refuses a
part, and turns it rigid again.
6.46.0rc38 (review fixes): set_flexible keeps the referenced configuration of the component as it was
(UseNamedConfiguration and ReferencedConfiguration read before and after), the revision of the assembly changes when
wheelsub-2 turns flexible, and the saved assembly with one rigid and one flexible instance is delivered: its STEP holds
7 instance records (the flexible instance is a definition of its own).
6.46.0rc41: rigid again, wheelsub-2 and its parts read the constrained status they had before the round trip (under
defined: no mate ties the instance; SolidWorks left it 'no solution' until set_flexible solved it again in place), the
answer names it (constrained), and feature_health of the assembly is healthy.
The report is <output>/report.json.
"""
import json
from pathlib import Path

from live_common import call, expert, run  # noqa: E402

BUILD = r"""import json, os
import pythoncom
from win32com.client import VARIANT
from solidworks_mcp.automation.com_utils import com_get, typed
folder = ARGS['folder']
app = typed(sw, 'ISldWorks')
R8, BSTR = pythoncom.VT_ARRAY | pythoncom.VT_R8, pythoncom.VT_ARRAY | pythoncom.VT_BSTR
out = {}


def part(name, loops, depth):
    automation.create_new_part()
    path = os.path.join(folder, name + '.SLDPRT')
    automation.save_document(path)
    outline(name + '_SK', 'top', loops)
    extrude_checked('boss', name + '_SK', end='blind', depth=depth, toward=(0, 1, 0), name=name)
    hide('all_reference')
    automation.save_document(path)
    d = automation.app.ActiveDoc
    out[name] = round(sum(float(typed(b, 'IBody2').GetMassProperties(1.0)[3]) * 1e9
                          for b in automation._get_solid_bodies(d) or []), 4)
    sw.CloseDoc(str(com_get(d, 'GetTitle')))
    return path


block = part('block', [[(-10, 0, -10), (10, 0, -10), (10, 0, 10), (-10, 0, 10)]], 10)
wheel = part('wheel', [[{'circle': [(0, 0, 0), 10]}]], 6)
pin = part('pin', [[{'circle': [(0, 0, 0), 2]}]], 10)


def matrix(at=(0, 0, 0)):
    return [1., 0., 0., 0., 1., 0., 0., 0., 1.] + [v / 1000. for v in at] + [1., 0., 0., 0.]


def assembly(path, files, places, fixed):
    doc = app.NewDocument(app.GetUserPreferenceStringValue(9), 0, 0.0, 0.0)
    md, asm = typed(doc, 'IModelDoc2'), typed(doc, 'IAssemblyDoc')
    md.Extension.SaveAs3(path, 0, 1, None, None, 0, 0)
    got = asm.AddComponents3(VARIANT(BSTR, files), VARIANT(R8, [v for p in places for v in matrix(p)]),
                             VARIANT(BSTR, [''] * len(files)))
    for c in list(got)[:fixed]:
        md.ClearSelection2(True)
        typed(c, 'IComponent2').Select4(False, com_get(md.SelectionManager, 'CreateSelectData'), False)
        asm.FixComponent()
    md.ClearSelection2(True)
    md.EditRebuild3()
    md.Save3(1, 0, 0)
    return doc


sub = os.path.join(folder, 'wheelsub.SLDASM')
sub_doc = assembly(sub, [wheel, pin], [(0, 0, 0), (0, 6, 5)], 2)
car = os.path.join(folder, 'car.SLDASM')
assembly(car, [block, sub, sub], [(0, 0, 0), (30, 0, 0), (-30, 0, 0)], 1)
sw.CloseDoc(str(com_get(sub_doc, 'GetTitle')))
out['car'] = car
print(json.dumps(out))
"""

FLEX = r"""import json
from solidworks_mcp.automation.com_utils import com_get, typed
from solidworks_mcp.automation.build_assembly import constrained_states, find_component
doc = automation.app.ActiveDoc


def config(name):
    item = find_component(doc, name)
    return [bool(com_get(item, 'UseNamedConfiguration')), str(com_get(item, 'ReferencedConfiguration'))]
out = {'config_before': config('wheelsub-2'), 'status_before': constrained_states(find_component(doc, 'wheelsub-2'))}
out.update({'flex': set_flexible('wheelsub-2'), 'part': set_flexible('block-1')})
out['config_after'] = config('wheelsub-2')
typed(doc, 'IModelDoc2').Save3(1, 0, 0)
out['dirty'] = bool(com_get(doc, 'GetSaveFlag'))
print(json.dumps(out, default=str))
"""
RIGID = r"""import json
from solidworks_mcp.automation.build_assembly import constrained_states, find_component
back = set_flexible('wheelsub-2', False)
doc = automation.app.ActiveDoc
print(json.dumps({'back': back, 'status_after': constrained_states(find_component(doc, 'wheelsub-2'))}, default=str))
"""
CONSTRAINED = {2: 'under_defined', 3: 'fully_defined'}


def ok(report, label, condition, detail=None):
    report.setdefault('checks', {})[label] = bool(condition)
    if not condition:
        report.setdefault('failed', []).append({'check': label, 'detail': detail})


async def script(code, args=None, path=None):
    arguments = {'code': code, **({'args': args} if args else {}), **({'document_path': path} if path else {})}
    result, _, text = await expert('execute_python', arguments, True)
    assert result.get('success'), text[:3000]
    data = result.get('data') or {}
    # A long output comes clipped, the whole text is in the file the answer names.
    printed = Path(data['stdout_path']).read_text(encoding='utf-8') if data.get('stdout_path') else data.get('stdout', '')
    return json.loads(printed.strip().splitlines()[-1])


async def main(output, report, save):
    built = await script(BUILD, {'folder': str(output)})
    report['built'] = built
    car = built['car']
    context, _, text = await call('get_model_context', {'document_path': car, 'detail': 'revision'}, True)
    assert context.get('success'), text[:2000]
    revision = context['data']['revision']
    delivery = output / 'delivery'
    result, seconds, text = await call('export_model', {'document_path': car, 'expected_revision': revision,
                                                        'directory': str(delivery)}, True)
    report['export'] = {'success': result.get('success'), 'seconds': seconds, 'message': result.get('message'),
                        'error': (result.get('data') or {}).get('error')}
    ok(report, 'exported', result.get('success'), text[:2000])
    if result.get('success'):
        manifest = json.loads((delivery / 'manifest.json').read_text(encoding='utf-8'))
        step = next((f for f in manifest['files'] if f.get('kind') == 'step'), {})
        inspection = step.get('inspection') or {}
        report['step'] = {key: inspection.get(key) for key in ('solid_body_count', 'instances')}
        ok(report, 'step_records', inspection.get('solid_body_count') == 3 and inspection.get('instances') == 5,
           report['step'])
        parts = {Path(part['file']).stem: part for part in manifest['parts']}
        report['parts'] = {name: {key: part.get(key) for key in ('volume_mm3', 'instances', 'stl')}
                           for name, part in parts.items()}
        ok(report, 'one_stl_per_part', sorted(parts) == ['block', 'pin', 'wheel'] and
           all((delivery / part['stl']).is_file() for part in parts.values()), report['parts'])
        ok(report, 'instances', parts.get('wheel', {}).get('instances') == 2 and
           parts.get('pin', {}).get('instances') == 2 and parts.get('block', {}).get('instances') == 1, report['parts'])
        ok(report, 'volumes', all(abs(parts[name]['volume_mm3'] - built[name]) < 1e-3 for name in parts),
           {name: (parts[name]['volume_mm3'], built[name]) for name in parts})
        names = sorted(component['name'] for component in manifest['components'])
        report['components'] = names
        ok(report, 'nested_names', names == ['block-1', 'wheelsub-1/pin-1', 'wheelsub-1/wheel-1', 'wheelsub-2/pin-1',
                                             'wheelsub-2/wheel-1'], names)
    flex = await script(FLEX, path=car)
    report['flex'] = flex
    ok(report, 'flexible', flex['flex'].get('ok') and flex['flex'].get('solving') == 'flexible', flex['flex'])
    ok(report, 'part_refused', flex['part'].get('reason') == 'NOT_A_SUBASSEMBLY', flex['part'])
    ok(report, 'configuration_kept', flex['config_before'] == flex['config_after'], flex)
    context, _, text = await call('get_model_context', {'document_path': car, 'detail': 'revision'}, True)
    flexible_revision = (context.get('data') or {}).get('revision')
    report['revisions'] = {'rigid': revision, 'flexible': flexible_revision}
    ok(report, 'revision_follows_flexibility', flexible_revision and flexible_revision != revision,
       report['revisions'])
    delivery_flex = output / 'delivery_flexible'
    result, seconds, text = await call('export_model', {'document_path': car, 'expected_revision': flexible_revision,
                                                        'directory': str(delivery_flex)}, True)
    report['export_flexible'] = {'success': result.get('success'), 'seconds': seconds,
                                 'error': (result.get('data') or {}).get('error')}
    if result.get('success'):
        manifest = json.loads((delivery_flex / 'manifest.json').read_text(encoding='utf-8'))
        step = next((f for f in manifest['files'] if f.get('kind') == 'step'), {})
        report['export_flexible']['step'] = {key: (step.get('inspection') or {}).get(key)
                                             for key in ('solid_body_count', 'instances')}
    ok(report, 'flexible_instance_delivered', result.get('success') and
       report['export_flexible'].get('step') == {'solid_body_count': 3, 'instances': 7}, report['export_flexible'])
    context, _, text = await call('get_model_context', {'document_path': car}, True)
    data = context.get('data') or {}
    rows = data.get('components') or (data.get('assembly') or {}).get('components') or []
    report['context_components'] = rows
    solving = {row.get('name'): row.get('solving') for row in rows}
    ok(report, 'context_names_flexible', solving.get('wheelsub-2') == 'flexible' and not solving.get('wheelsub-1'),
       solving)
    back = await script(RIGID, path=car)
    report['back'] = back
    ok(report, 'rigid_again', back['back'].get('ok') and back['back'].get('solving') == 'rigid', back['back'])
    before = flex['status_before']
    ok(report, 'status_after_round_trip', back['status_after'] == before and
       set(before.values()) <= set(CONSTRAINED), {'before': before, 'after': back['status_after']})
    ok(report, 'constrained_named', back['back'].get('constrained') == CONSTRAINED.get(before.get('wheelsub-2')),
       back['back'])
    health, _, text = await expert('feature_health', {'document_path': car}, True)
    data = health.get('data') or {}
    report['health_after_round_trip'] = {'healthy': data.get('healthy'), 'assembly': data.get('assembly')}
    ok(report, 'healthy_after_round_trip', health.get('success') and data.get('healthy') is True and
       not (data.get('assembly') or {}).get('no_solution'), report['health_after_round_trip'] or text[:2000])
    report['status'] = 'PASSED' if not report.get('failed') else 'FAILED'
    save()


if __name__ == '__main__':
    run(main, __doc__)
