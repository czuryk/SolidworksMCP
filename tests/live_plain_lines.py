"""Live test of constant outlines drawn as plain lines (6.46.0rc68, solidworks_mcp/automation/plain_lines.py).

same_solids: one program built with plain lines and with curves by formula gives the same solids (volume, area, extents,
faces by kind); constant outlines are fully defined sketches of lines, one side bound to a parameter keeps curves.
in_place: changed constants move the corners in the sketch: no component is built again, a fillet, a mirror and a pattern
made from those faces follow, the part equals a fresh create; corners that land where others stood; revert.
beside: an edit that builds one component and takes another away moves single corners of the outlines that stay.
kinds: a constant side that follows a parameter now is built again, the way back stays in place; the parameter works.
by_hand: a corner moved by hand and saved is told before a delivery and stops the next edit.
older_part: a part drawn with curves is edited in place as before; what an edit builds again there gets lines.
crumbs: a cut that leaves a lens of no thickness builds, and an edit after which the lens is gone or comes back does too.
names: the copies of patterns, mirrors and placements and the pieces of a cut have the same names in every build.

    python tests/live_plain_lines.py --output outputs/<new folder> [--only same_solids,in_place,beside,kinds,by_hand,
        older_part,crumbs,names]
"""
import json
import math
import os
import sys

from pathlib import Path

from live_common import call, expert, python, run
from live_tree_edits import shape

SWITCH = 'SOLIDWORKS_MCP_PLAIN_LINES'       # the server runs in this process
FACTS = """import json
from solidworks_mcp import server
from solidworks_mcp.automation.com_utils import com_get, typed
from solidworks_mcp.automation.feature_index import tree_entries
from solidworks_mcp.automation.shape_parametric import read_record
automation, doc = server.sw_automation, sw.ActiveDoc
KINDS = {4001: 'plane', 4002: 'cylinder', 4003: 'cone', 4004: 'sphere', 4005: 'torus', 4006: 'spline'}
bodies = {}
for body in automation._get_solid_bodies(doc):
    body = typed(body, 'IBody2')
    mass, faces = list(body.GetMassProperties(1.0)), {}
    for face in body.GetFaces():
        kind = KINDS.get(int(typed(typed(face, 'IFace2').GetSurface(), 'ISurface').Identity()), 'other')
        faces[kind] = faces.get(kind, 0) + 1
    bodies[str(com_get(body, 'Name'))] = {'volume': mass[3] * 1e9, 'area': mass[4] * 1e6, 'centre': [v * 1000 for v in mass[:3]],
                                          'box': [v * 1000 for v in body.GetBodyBox()], 'faces': faces}
native, sketches = read_record(doc)['native'], {}
for curve in native['curves']:
    row = sketches.setdefault(curve['sketch'], {'curves': 0, 'lines': 0})
    row['curves'] += 1
    row['lines'] += curve.get('entity') == 'line'
for name, row in sketches.items():
    sketch = typed(com_get(automation._find_feature(doc, name), 'GetSpecificFeature2'), 'ISketch')
    drawn = [typed(item, 'ISketchSegment') for item in sketch.GetSketchSegments() or []]
    row['drawn'] = sorted({int(item.GetType()) for item in drawn if not item.ConstructionGeometry})     # 0 line, 3 spline
    row['status'] = int(sketch.GetConstrainedStatus())          # 3 fully defined, 2 under defined
    row['points'] = len(sketch.GetSketchPoints2() or [])
entries = tree_entries(automation, doc, include_sub=True, errors=True)
print(json.dumps({'bodies': bodies, 'sketches': sketches, 'tree': [e.name for e in entries if e.parent is None],
                  'errors': {e.name: e.error[0] for e in entries if e.error and e.error[0]},
                  'ids': native['feature_refs']}))
"""
DRAG = """import json
from solidworks_mcp import server
from solidworks_mcp.automation.com_utils import com_get, typed
doc = sw.ActiveDoc
doc.ClearSelection2(True)
server.sw_automation._find_feature(doc, %r).Select2(False, 0)
typed(doc, 'IModelDoc2').EditSketch()
sketch = typed(doc.SketchManager.ActiveSketch, 'ISketch')
typed(sketch.RelationManager, 'ISketchRelationManager').DeleteAllRelations()
point = typed(sketch.GetSketchPoints2()[0], 'ISketchPoint')
point.SetCoords(point.X + 0.0007, point.Y, point.Z)
doc.SketchManager.Insert3DSketch(True)
print(json.dumps(True))
"""


def star(count=26, outer=20., inner=16.):
    return [(round((outer if i % 2 else inner) * math.cos(2 * math.pi * i / count), 3),
             round((outer if i % 2 else inner) * math.sin(2 * math.pi * i / count), 3)) for i in range(count)]


ALL = f"""R = model.parameter('R', 8)
model.prism('Star', {star()}, 6)
model.prism('Along_X', [(0, 0), (12, 1), (9, 8), (2, 10)], 5, center=(60, 0, 0), axis='X')
model.prism('Along_Y', [(0, 0), (12, 1), (9, 8), (2, 10)], 5, center=(60, 40, 0), axis='Y')
model.loft('Hull', [{{'at': 0, 'points': [(-12, -6), (12, -6), (14, 0), (12, 6), (-12, 6), (-14, 0)]}},
                    {{'at': 15, 'points': [(-10, -5), (11, -4), (13, 1), (10, 6), (-9, 5), (-12, 0)]}},
                    {{'at': 26, 'points': [(-5, -3), (6, -3), (7, 0), (6, 3), (-5, 3), (-6, 0)]}}], origin=(0, 0, 60))
model.revolve('Cup', [(0, 10), (2, 12), (2, 9), (14, 9), (18, 6)], center_xz=(60, 60))
model.revolve('Pin', [(0, 3), (20, 3), (20, 5), (24, 5)], axis='X', origin=(0, 40, 0))
model.revolve('Knob', [(0, 3), (6, 7), (9, 2)], axis='Z', origin=(0, 60, 0))
model.prism('Bound', [(0, 0), (R, 0), (R, 6), (0, 6)], 3, center=(-60, 0, 0))
model.rounded_prism('Round', 20, 12, 4, 2, center=(-60, 40, 0))
model.prism('Plug', [(-3, -3), (3, -3), (3, 3), (-3, 3)], 20)
model.combine('Ring', ['Star', 'Plug'], operation='difference')
"""
CONSTANT = ['Star_Profile', 'Along_X_Profile', 'Along_Y_Profile', 'Hull_Section1', 'Hull_Section2', 'Hull_Section2b',
            'Hull_Section3', 'Cup_Profile', 'Pin_Profile', 'Knob_Profile', 'Plug_Profile']


async def facts(part):
    """What a part is made of, read from this part whatever document is active."""
    answer, _, text = await expert('execute_python', {'code': FACTS, 'document_path': str(part), 'post': []}, True)
    assert answer.get('success'), text[:2000]
    data = answer['data']
    printed = Path(data['stdout_path']).read_text(encoding='utf-8') if data.get('stdout_path') else data['stdout']
    return json.loads(printed.strip().splitlines()[-1])


async def built(output, name, code, lines=True):
    """(facts, answer data, seconds) of a new part."""
    os.environ[SWITCH] = 'on' if lines else 'off'
    try:
        made, seconds, text = await shape('create', code=code, output_path=str(output / f'{name}.SLDPRT'))
    finally:
        os.environ.pop(SWITCH)
    assert made.get('success'), text[:1500]
    return await facts(output / f'{name}.SLDPRT'), made['data'], seconds


async def revision(part):
    context, _, text = await call('get_model_context', {'document_path': str(part), 'detail': 'revision'}, True)
    assert context.get('success'), text[:800]
    return context['data']['revision']


async def edited(part, **arguments):
    """(facts, answer, seconds, text) after an edit."""
    answer, seconds, text = await shape('edit', document_path=str(part), expected_revision=await revision(part), **arguments)
    return await facts(part), answer, seconds, text


def apart(a, b, tight=1e-6):
    """What differs between the bodies of two parts: [] when they are the same solids."""
    found = [f'bodies {sorted(a["bodies"])} and {sorted(b["bodies"])}'] if set(a['bodies']) != set(b['bodies']) else []
    for name in set(a['bodies']) & set(b['bodies']):
        one, two = a['bodies'][name], b['bodies'][name]
        for key in ('volume', 'area'):
            if abs(one[key] - two[key]) > tight * max(abs(one[key]), 1):
                found.append(f'{name} {key} {one[key]:.6f} {two[key]:.6f}')
        for key in ('box', 'centre'):
            if max(abs(p - q) for p, q in zip(one[key], two[key])) > 1e-4:
                found.append(f'{name} {key} {one[key]} {two[key]}')
        if one['faces'] != two['faces']:
            found.append(f"{name} faces {one['faces']} {two['faces']}")
    return found


async def same_solids(output, report, save):
    case = report['same_solids'] = {}
    lines, data, seconds = await built(output, 'lines', ALL)
    curves, old, old_seconds = await built(output, 'curves', ALL, lines=False)
    case.update(seconds=[seconds, old_seconds], apart=apart(lines, curves), sketches=lines['sketches'],
                errors=[lines['errors'], curves['errors']],
                native_create=[data['timings_ms']['native_create'], old['timings_ms']['native_create']],
                components=[data['timings_ms'].get('components'), old['timings_ms'].get('components')],
                faces={name: [lines['bodies'][name]['faces'], curves['bodies'][name]['faces']] for name in lines['bodies']})
    drawn = lines['sketches']
    case['wrong_sketches'] = [name for name, row in drawn.items() if (row['lines'] == row['curves']) != (name in CONSTANT)
                              or (name in CONSTANT) != (row['drawn'] == [0]) or name in CONSTANT and row['status'] != 3]
    case['curves_only'] = not any(row['lines'] for row in curves['sketches'].values())
    ok = not case['apart'] and not case['wrong_sketches'] and case['curves_only'] and not any(case['errors'])
    print('same_solids', 'ok' if ok else 'FAILED', {k: case[k] for k in ('seconds', 'native_create', 'apart', 'wrong_sketches',
                                                                        'errors')}, flush=True)
    save()
    return ok


BLOCK = """model.prism('Block', [(0, 0), (30, 0), (30, 20), (0, 20)], 10)
model.fillet('Block_Round', 'Block', 2)
model.prism('Rib', [(0, 0), (4, 0), (4, 9), (0, 9)], 6, center=(50, 0, 0))
model.mirror('Rib_Image', ['Rib'], plane='Right')
model.pattern('Ribs', ['Rib'], count=3, step=(0, 0, 12))
model.loft('Hull', [{'at': 0, 'points': [(-12, -6), (12, -6), (12, 6), (-12, 6)]},
                    {'at': 15, 'points': [(-10, -5), (11, -4), (10, 6), (-9, 5)]}], origin=(0, 0, 60))
model.revolve('Cup', [(0, 10), (2, 12), (2, 9), (14, 9)], center_xz=(60, 60))
"""
CHANGES = [("[(0, 0), (30, 0), (30, 20), (0, 20)]", "[(0, 0), (30, 0), (34, 21), (0, 24)]"),
           # every corner goes where the next one stood
           ("[(0, 0), (4, 0), (4, 9), (0, 9)]", "[(4, 0), (8, 0), (8, 9), (4, 9)]"),
           ("(-10, -5), (11, -4), (10, 6), (-9, 5)", "(-8, -5), (10, -4.5), (9, 5), (-9, 4)"),
           ("[(0, 10), (2, 12), (2, 9), (14, 9)]", "[(0, 10), (3, 13), (3, 8), (12, 8)]")]


def ribs(part):
    """Where the copies of the pattern stand along Z, by name."""
    return {name: round(body['centre'][2], 3) for name, body in sorted(part['bodies'].items()) if name.startswith('Ribs')}


async def in_place(output, report, save):
    case = report['in_place'] = {}
    part = output / 'block.SLDPRT'
    first, _, _ = await built(output, 'block', BLOCK)
    case['ribs'] = {'created': ribs(first)}
    after, answer, seconds, text = await edited(part, patch=[{'old': old, 'new': new} for old, new in CHANGES])
    assert answer.get('success'), text[:2500]
    data, code = answer['data'], BLOCK
    for old, new in CHANGES:
        code = code.replace(old, new)
    fresh, _, _ = await built(output, 'block_fresh', code)
    case['ribs'].update(edited=ribs(after), fresh=ribs(fresh))
    case.update(seconds=seconds, timings=data.get('timings_ms'), edits=data.get('edits'), rebuilt=data.get('rebuilt_components'),
                updated=data.get('updated_components'), apart=apart(after, fresh), errors=after['errors'],
                same_features=after['ids'] == first['ids'], status={k: v['status'] for k, v in after['sketches'].items()})
    save()
    back, _, text = await shape('revert', document_path=str(part), expected_revision=await revision(part))
    assert back.get('success'), text[:800]
    case['reverted'] = apart(await facts(part), first)
    ok = (not case['apart'] and not case['rebuilt'] and case['same_features'] and not case['errors'] and
          not case['reverted'] and all(value == 3 for name, value in case['status'].items() if '_Path' not in name and
                                       '_Step' not in name and 'Cup' not in name))
    print('in_place', 'ok' if ok else 'FAILED', {k: case[k] for k in case if k != 'edits'}, flush=True)
    save()
    return ok


# One corner each: two sides of four change. Stop is new, the mirror goes.
BESIDE = [("(30, 0), (30, 20), (0, 20)]", "(30, 0), (31, 23), (0, 20)]"), ("(10, 6), (-9, 5)", "(10, 7), (-9, 5)"),
          ("(2, 9), (14, 9)]", "(2.5, 8.5), (14, 9)]"), ("model.mirror('Rib_Image', ['Rib'], plane='Right')\n", ""),
          ("model.revolve('Cup'", "model.prism('Stop', [(0, 0), (3, 0), (3, 3)], 4, center=(-60, 0, 0))\nmodel.revolve('Cup'")]


async def beside(output, report, save):
    case = report['beside'] = {}
    part, code = output / 'beside.SLDPRT', BLOCK
    first, _, _ = await built(output, 'beside', BLOCK)
    after, answer, seconds, text = await edited(part, patch=[{'old': old, 'new': new} for old, new in BESIDE])
    assert answer.get('success'), text[:2500]
    for old, new in BESIDE:
        assert code.count(old) == 1, old
        code = code.replace(old, new)
    fresh, _, _ = await built(output, 'beside_fresh', code)
    data = answer['data']
    case.update(seconds=seconds, rebuilt=data.get('rebuilt_components'), removed=data.get('removed_components'),
                apart=apart(after, fresh), errors=after['errors'],
                other_features=[name for name, number in first['ids'].items() if name in after['ids'] and after['ids'][name] != number],
                gone=sorted(set(first['ids']) - set(after['ids'])))
    ok = (case['rebuilt'] == ['Stop'] and case['removed'] == ['Rib_Image'] and case['gone'] == ['Rib_Image'] and
          not case['apart'] and not case['errors'] and not case['other_features'])
    print('beside', 'ok' if ok else 'FAILED', case, flush=True)
    save()
    return ok


async def kinds(output, report, save):
    case = report['kinds'] = {}
    code = ("W = model.parameter('W', 12)\nmodel.prism('Bar', [(0, 0), (12, 0), (12, 5), (0, 5)], 4)\n"
            "model.prism('Pin', [(-1, -1), (1, -1), (1, 1), (-1, 1)], 12, center=(6, 2, 0))\n"
            "model.combine('Both', ['Bar', 'Pin'])\nmodel.prism('Far', [(0, 0), (3, 0), (0, 3)], 4, center=(40, 0, 0))\n")
    part, wide = output / 'kinds.SLDPRT', "[(0, 0), (W, 0), (W, 5), (0, 5)]"
    first, _, _ = await built(output, 'kinds', code)
    bound, answer, _, text = await edited(part, patch=[{'old': '[(0, 0), (12, 0), (12, 5), (0, 5)]', 'new': wide}])
    assert answer.get('success'), text[:2000]
    case['to_parameter'] = {'rebuilt': answer['data'].get('rebuilt_components'), 'sketch': bound['sketches']['Bar_Profile'],
                            'apart': apart(bound, first)}
    moved, answer, _, text = await edited(part, parameters={'W': 17})
    assert answer.get('success'), text[:2000]
    case['parameter'] = {'rebuilt': answer['data'].get('rebuilt_components'), 'box': moved['bodies']['Both']['box']}
    back, answer, _, text = await edited(part, patch=[{'old': wide, 'new': '[(0, 0), (15, 0), (15, 5), (0, 5)]'}])
    assert answer.get('success'), text[:2000]
    case['to_constant'] = {'rebuilt': answer['data'].get('rebuilt_components'), 'sketch': back['sketches']['Bar_Profile'],
                           'box': back['bodies']['Both']['box']}
    ok = (case['to_parameter']['rebuilt'] == ['Bar', 'Both'] and case['to_parameter']['sketch']['drawn'] == [3] and
          not case['to_parameter']['apart'] and not case['parameter']['rebuilt'] and
          abs(case['parameter']['box'][3] - 17) < 1e-4 and not case['to_constant']['rebuilt'] and
          case['to_constant']['sketch']['lines'] == 0 and abs(case['to_constant']['box'][3] - 15) < 1e-4)
    print('kinds', 'ok' if ok else 'FAILED', case, flush=True)
    save()
    return ok


async def by_hand(output, report, save):
    case = report['by_hand'] = {}
    code = "model.prism('Bar', [(0, 0), (12, 0), (12, 5), (0, 5)], 4)\nmodel.prism('Far', [(0, 0), (3, 0), (0, 3)], 4, center=(40, 0, 0))\n"
    part = output / 'by_hand.SLDPRT'
    await built(output, 'by_hand', code)
    case['dragged'] = await python(DRAG % 'Bar_Profile')
    await expert('save_document', {'document_path': str(part)}, quiet=True)
    delivered, _, text = await call('export_model', {'document_path': str(part), 'step': False, 'print': False,
                                                     'expected_revision': await revision(part),
                                                     'directory': str(output / 'by_hand_files')}, True)
    case['told'] = [item for item in (delivered.get('data') or {}).get('warnings') or []
                    if item['code'] == 'PART_CHANGED_BY_HAND'] or text[:800]
    for name, patch in {'same': [{'old': '(12, 5)', 'new': '(12, 6)'}],
                        'topology': [{'old': "model.prism('Far', [(0, 0), (3, 0), (0, 3)]", 'new':
                                      "model.prism('Far', [(0, 0), (3, 0), (3, 3), (0, 3)]"}]}.items():
        _, stopped, _, text = await edited(part, patch=patch)
        case[name] = ((stopped.get('data') or {}).get('error') or {}).get('code') or text[:600]
    ok = (isinstance(case['told'], list) and case['told'][0].get('curves') == ['Bar_Profile'] and
          case['same'] == case['topology'] == 'NATIVE_MAPPING_STALE')
    print('by_hand', 'ok' if ok else 'FAILED', case, flush=True)
    save()
    return ok


async def older_part(output, report, save):
    case = report['older_part'] = {}
    part = output / 'older.SLDPRT'
    first, _, _ = await built(output, 'older', BLOCK, lines=False)
    after, answer, seconds, text = await edited(part, patch=[{'old': old, 'new': new} for old, new in CHANGES])
    assert answer.get('success'), text[:2500]
    code = BLOCK
    for old, new in CHANGES:
        code = code.replace(old, new)
    fresh, _, _ = await built(output, 'older_fresh', code)
    case.update(seconds=seconds, timings=answer['data'].get('timings_ms'), rebuilt=answer['data'].get('rebuilt_components'),
                apart=apart(after, fresh), lines=sum(row['lines'] for row in after['sketches'].values()))
    more, answer, _, text = await edited(part, patch=[{'old': '(4, 0), (8, 0), (8, 9), (4, 9)', 'new':
                                                       '(4, 0), (8, 0), (9, 5), (8, 9), (4, 9)'}])
    assert answer.get('success'), text[:2500]
    case.update(rebuilt_later=answer['data'].get('rebuilt_components'),
                drawn={name: row['drawn'] for name, row in more['sketches'].items()}, errors=more['errors'])
    ok = (not case['apart'] and not case['rebuilt'] and not case['lines'] and 'Rib' in case['rebuilt_later'] and
          case['drawn']['Rib_Profile'] == [0] and case['drawn']['Block_Profile'] == [3] and not case['errors'])
    print('older_part', 'ok' if ok else 'FAILED', case, flush=True)
    save()
    return ok


CRUMB = """d = model.parameter('d', 0.012, unit='mm')
model.prism('Base', [(0, 0), (20, 0), (20, 10), (0, 10)], 1)
model.prism('Band', [(19.01 - d, 11), (17, 11), (21, 7), (21, 9.01 - d)], 3)
model.combine('Cut', ['Base', 'Band'], operation='difference')
model.prism('Rod', [(0, 0), (4, 0), (4, 4), (0, 4)], 9, center=(8, 5, 0))
model.combine('Whole', ['Cut', 'Rod'], operation='union')
"""


CRUMB_OF_OUTLINE = CRUMB.replace(
    "model.prism('Band', [(19.01 - d, 11), (17, 11), (21, 7), (21, 9.01 - d)], 3)\n"
    "model.combine('Cut', ['Base', 'Band'], operation='difference')\n",
    "band = [(19.01 - d, 11), (17, 11), (21, 7), (21, 9.01 - d)]\n"
    "model.outline('Band', model.plane('Before', origin=(0, 0, 3), normal=(0, 0, 1)), "
    "[('line', band[i - 1], band[i]) for i in range(4)])\n"
    "model.extrude('Cut', 'Band', operation='cut', depth=6, direction=(0, 0, -1), scope=['Base'])\n")


def diagnostics(part, name):
    native = json.loads(part.with_suffix('.shape.json').read_text(encoding='utf-8'))['native']
    return (native['components'][name].get('boolean_diagnostics') or {})


async def crumbs(output, report, save):
    """A cutter that leaves a lens of no thickness: the server takes it out. An edit in place takes it along; one after
    which it is gone or comes back builds that cut anew. Each time the part is the same as a new one."""
    ok, both, all_three = True, ['Cut', 'Whole'], ['Band', 'Cut', 'Whole']
    # {value: (rebuilt, a crumb was deleted, cuts a second run built anew, cuts told of)}; an outline is always built anew.
    expected = {'combine': {'0.0125': ([], True, None, []), '0.005': (both, False, ['Cut'], []),
                            '0.002': ([], False, None, []), '0.012': (both, True, ['Cut'], ['Cut'])},
                'outline': {'0.0125': (all_three, True, None, ['Cut']), '0.005': (all_three, False, None, []),
                            '0.002': (all_three, False, None, []), '0.012': (all_three, True, None, ['Cut'])}}
    for kind, code in (('combine', CRUMB), ('outline', CRUMB_OF_OUTLINE)):
        case = report['crumbs_' + kind] = {}
        part = output / f'crumb_{kind}.SLDPRT'
        first, _, seconds = await built(output, part.stem, code)
        case.update(seconds=seconds, bodies=sorted(first['bodies']), found=diagnostics(part, 'Cut'), errors=first['errors'], edits={})
        for value in map(float, expected[kind]):
            after, answer, seconds, text = await edited(part, parameters={'d': value})
            assert answer.get('success'), f'{kind} d = {value}: {text[:2000]}'
            fresh, _, _ = await built(output, f'{part.stem}_{value}'.replace('.', '_'), code.replace('0.012', str(value)))
            case['edits'][str(value)] = {
                'seconds': seconds, 'rebuilt': answer['data'].get('rebuilt_components'), 'errors': after['errors'],
                'crumbs': diagnostics(part, 'Cut').get('crumbs'), 'apart': apart(after, fresh),
                'built_again': answer['data'].get('built_again'),
                'told': [item['component'] for item in answer['data'].get('warnings') or []
                         if item['code'] == 'BOOLEAN_CRUMB_DELETED']}
            save()
        good = (case['bodies'] == ['Whole'] and case['found'].get('crumbs') and not case['errors'] and
                not any(row['errors'] or row['apart'] for row in case['edits'].values()) and
                {value: (row['rebuilt'], bool(row['crumbs']), row['built_again'], row['told'])
                 for value, row in case['edits'].items()} == expected[kind])
        print('crumbs', kind, 'ok' if good else 'FAILED', case, flush=True)
        ok = ok and bool(good)
        save()
    return ok


NAMES = """W = 9
model.prism('Long', [(0, 0), (W, 0), (W, 3), (0, 3)], 2, center=(20, 0, 0))
model.prism('Short', [(0, 0), (4, 0), (4, 3), (0, 3)], 2, center=(20, 10, 0))
model.pattern('Row', ['Long', 'Short'], count=4, step=(0, 0, 12))
model.pattern('Back', ['Long'], count=4, step=(0, 0, -7))
model.pattern('Turn', ['Short'], count=5, axis='Y')
model.pattern('Fan', ['Short'], count=4, axis='Y', angle=-20)
model.mirror('Twins', ['Short', 'Long'], plane='Right')
model.place('Set', ['Long', 'Short'], frame=model.frame(origin=(0, 40, 0), rotation=(0, 0.5, 0)), keep=True)
model.prism('First', [(0, 0), (W, 0), (W, 3), (0, 3)], 2, center=(0, 80, 0))
model.prism('Second', [(0, 0), (4, 0), (4, 3), (0, 3)], 2, center=(0, 90, 0))
model.place('Put', ['First', 'Second'], frame=model.frame(origin=(0, 40, 0), rotation=(0, 0.5, 0)))
model.prism('Bar', [(0, 0), (40, 0), (40, 5), (0, 5)], 3, center=(0, -60, 0))
model.prism('Slot1', [(0, 0), (3, 0), (3, 9), (0, 9)], 9, center=(8, -62, 0))
model.prism('Slot2', [(0, 0), (3, 0), (3, 9), (0, 9)], 9, center=(22, -62, 0))
model.combine('Pieces', ['Bar', 'Slot1', 'Slot2'], operation='difference', expected_bodies=3)
for n in range(4):
    model.revolve(f'Disc{n}', [(0, 12), (3, 12)], center_xz=(100 + 30 * n, 0))
    model.revolve(f'Groove{n}', [(-1, 5), (4, 5), (4, 7), (-1, 7)], closed=True, center_xz=(100 + 30 * n, 0))
    model.combine(f'Rings{n}', [f'Disc{n}', f'Groove{n}'], operation='difference', expected_bodies=2)
"""


def places(part):
    """{name: (volume, centre)} of the bodies the features named by themselves."""
    return {name: [round(body['volume'], 3), *(round(value, 2) for value in body['centre'])] for name, body in sorted(part['bodies'].items())}


def in_order(found):
    """What is wrong with the names of the copies: a row runs along its step, a turn along its angle, a set in the order
    of its seeds, the pieces of a cut from left to right, a core before the ring round it."""
    def of(name):
        return [row for key, row in sorted(found.items(), key=lambda item: int(item[0].rpartition('_')[2]) if '_' in item[0] else 0)
                if key.startswith(name + '_')]

    def angle(row):
        return math.degrees(math.atan2(row[1], row[3])) % 360
    wrong, volume = [], {name: found[name][0] for name in ('Long', 'Short')}
    row, start = of('Row'), angle(found['Short'])
    if [round(item[3]) for item in row] != [12, 12, 24, 24, 36, 36] or [item[0] for item in row] != [volume['Long'], volume['Short']] * 3:
        wrong.append('Row')
    if [round(item[3]) for item in of('Back')] != [-7, -14, -21]:
        wrong.append('Back')
    if [round((angle(item) - start) % 360) for item in of('Turn')] != [72, 144, 216, 288]:
        wrong.append('Turn')
    if [round((start - angle(item)) % 360) for item in of('Fan')] != [20, 40, 60]:
        wrong.append('Fan')
    if [item[0] for item in of('Twins')] != [volume['Short'], volume['Long']]:
        wrong.append('Twins')
    wrong += [name for name in ('Set', 'Put') if [item[0] for item in of(name)] != [volume['Long'], volume['Short']]]
    across = [item[1] for item in of('Pieces')]
    if len(across) != 3 or across != sorted(across):
        wrong.append('Pieces')
    for name in (f'Rings{number}' for number in range(4)):
        sizes = [item[0] for item in of(name)]
        if len(sizes) != 2 or sizes != sorted(sizes):
            wrong.append(name)
    return wrong


async def names(output, report, save):
    """SolidWorks lists the bodies of a feature in an order that changes from build to build; the names do not."""
    case = report['names'] = {}
    for number in range(3):
        first, _, _ = await built(output, f'names{number}', NAMES)
        case[f'created{number}'] = {'places': places(first), 'wrong': in_order(places(first))}
        after, answer, _, text = await edited(output / f'names{number}.SLDPRT', patch=[{'old': 'W = 9', 'new': 'W = 8'}])
        assert answer.get('success'), text[:2000]
        case[f'edited{number}'] = {'places': places(after), 'wrong': in_order(places(after))}
        save()
    ok = (not any(row['wrong'] for row in case.values()) and case['created0'] == case['created1'] == case['created2'] and
          case['edited0'] == case['edited1'] == case['edited2'])
    print('names', 'ok' if ok else 'FAILED', {name: row['wrong'] for name, row in case.items()}, flush=True)
    save()
    return ok


CASES = {'same_solids': same_solids, 'in_place': in_place, 'beside': beside, 'kinds': kinds, 'by_hand': by_hand,
         'older_part': older_part, 'crumbs': crumbs, 'names': names}
ONLY = None


async def main(output, report, save):
    passed = {}
    for name, case in CASES.items():
        if ONLY and name not in ONLY:
            continue
        try:
            passed[name] = bool(await case(output, report, save))
        except AssertionError as exc:
            passed[name] = False
            report.setdefault('failures', {})[name] = str(exc)
            print(name, 'FAILED', str(exc)[:2500], flush=True)
        save()
    report['passed'] = passed
    report['status'] = 'PASS' if passed and all(passed.values()) else 'FAIL'
    print(json.dumps(passed), flush=True)


if __name__ == '__main__':
    if '--only' in sys.argv:
        at = sys.argv.index('--only')
        ONLY = sys.argv[at + 1].split(',')
        del sys.argv[at:at + 2]
    run(main, __doc__)
