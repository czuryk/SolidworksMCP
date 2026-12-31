"""Live: surfaces of shape programs.

Runs the server dispatcher in this process (its own STA executor) and writes only into a NEW folder.

    python tests/live_shape_surfaces.py --output D:/.../surfaces_live

One part, built once and edited once:
- the pod of examples.surfaces: a boundary surface through three closed curves, two caps, a knit into a solid, cut
  by a flat sheet keeping the lower side (the sheet stays);
- a capsule: a half skin through open curves, its mirror, a knit of both into one sheet, two caps on its open
  loops and a knit into a solid: volume within 1 % of the draft;
- a wall: a tube skin thickened 0.8 mm toward its axis: 0.8 +- 0.01 along rays at four angles;
- an arch through three lines cuts a block keeping the lower side (top 4 mm at the middle, volume as drafted) and
  is offset 2 mm upward (rays: 2 +- 0.01 above the arch);
- the sheets left at the end are hidden (the part has solids) and listed in get_model_context
  body_state.surface_bodies;
- an edit of one point of the middle pod curve rebuilds only that curve, the skin, its caps, the knit and the cut,
  with the preserved (hidden) curve sketches selected again and the hidden cutting sheet shown for the cut;
- delivery precision and export of the four solids with the hidden sheets present; a sheet shown by hand and saved
  is refused with VISIBLE_SURFACE_BODIES (then hidden and saved again).
The report is <output>/surfaces.json.
"""
import argparse
import asyncio
import json
import math
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from solidworks_mcp import server  # noqa: E402
from solidworks_mcp.automation.shape_service import API  # noqa: E402
from solidworks_mcp.shape_draft import draft_components, draft_extents  # noqa: E402
from solidworks_mcp.shape_program import run_program  # noqa: E402


def ring(name, x, r, count=16):
    points = [(x, round(r * math.cos(2 * math.pi * k / count), 6), round(r * math.sin(2 * math.pi * k / count), 6))
              for k in range(count)]
    return f"model.curve('{name}', {points!r}, closed=True)\n"


def half(name, x, r):
    """An open half ring in z >= 0 from y = +r to y = -r: its ends lie on the Front plane (z = 0)."""
    points = [(x, round(r * math.sin(math.radians(a)), 6), round(r * math.cos(math.radians(a)), 6))
              for a in (90, 45, 0, -45, -90)]
    return f"model.curve('{name}', {points!r})\n"


POD = API['examples']['surfaces'] + '\n'
SOURCE = POD + half('H1', 50, 8) + half('H2', 65, 10) + half('H3', 80, 8) + """
half = model.boundary_surface('Half', ['H1', 'H2', 'H3'])
other = model.mirror('Other', [half], plane='Front')
shell = model.knit('Shell', [half, other], solid=False)
end_a = model.planar_surface('EndA', shell, at=(50, 0, 0))
end_b = model.planar_surface('EndB', shell, at=(80, 0, 0))
model.knit('Capsule', [shell, end_a, end_b])
""" + ring('W1', 100, 8) + ring('W2', 115, 8) + ring('W3', 130, 8) + """
tube = model.boundary_surface('Tube', ['W1', 'W2', 'W3'])
model.thicken('Wall', tube, 0.8, toward=(115, 0, 0))
block = model.rounded_prism('Block', 30, 20, 20, 0, center=(165, 0, 0))
model.curve('R1', [(145, 0, -15), (145, 0, 15)])
model.curve('R2', [(165, 4, -15), (165, 4, 15)])
model.curve('R3', [(185, 0, -15), (185, 0, 15)])
arch = model.boundary_surface('Arch', ['R1', 'R2', 'R3'])
model.cut_with_surface('Carved', block, arch, keep=(165, -5, 0))
model.offset_surface('ArchUp', arch, 2, toward=(165, 10, 0))
"""
C2_EDIT = [{'old': "(15, 8, 0), (15, 0, 5), (15, -8, 0)", 'new': "(15, 9, 0), (15, 0, 5), (15, -9, 0)"}]
SOLIDS = ['Capsule', 'Carved', 'Hull', 'Wall']
SHEETS = ['ArchUp', 'Arch']            # the last cut that uses the blade removes it; the arch has an offset after its cut
EDIT_REBUILT = ['C2', 'Skin', 'CapA', 'CapB', 'Pod', 'Hull']


async def call(name, arguments):
    started = time.perf_counter()
    rendered = await server._dispatch_tool(name, arguments)
    result = rendered.structuredContent
    while result and result.get('success') and (result.get('data') or {}).get('status') == 'RUNNING':
        rendered = await server._dispatch_tool('wait_operation', {'operation_id': result['data']['operation_id'],
                                                                  'wait_sec': 45})
        result = rendered.structuredContent
    text = rendered.content[0].text if getattr(rendered, 'content', None) else ''
    print(name, result.get('success'), round(time.perf_counter() - started, 1), 's', text[:300].replace('\n', ' '),
          flush=True)
    return result, round(time.perf_counter() - started, 2), text


async def python(code):
    result, _, text = await call('expert_tools', {'action': 'call', 'name': 'execute_python',
                                                  'arguments': {'code': code}})
    assert result.get('success'), text[:2000]
    data = result.get('data') or {}
    # A long output comes clipped, the whole text is in the file the answer names.
    printed = Path(data['stdout_path']).read_text(encoding='utf-8') if data.get('stdout_path') else data.get('stdout', '')
    return json.loads(printed.strip().splitlines()[-1])


RAYS = """import json
from solidworks_mcp.automation.com_utils import com_get, typed
wanted = %s
bodies = [b for b in (typed(doc, 'IPartDoc').GetBodies2(%d, False) or []) if str(com_get(b, 'Name')) in wanted]
hits = ray_cast(%s, %s, bodies=bodies)
print(json.dumps([None if h is None else h['distance'] for h in hits]))
"""
SHEET_NAMES = """import json
from solidworks_mcp.automation.com_utils import com_get, typed
sheets = typed(doc, 'IPartDoc').GetBodies2(1, False) or []
print(json.dumps({'names': sorted(str(com_get(b, 'Name')) for b in sheets),
                  'visible': sorted(str(com_get(b, 'Name')) for b in sheets if com_get(b, 'Visible'))}))
"""
CLOSE = """import json
from solidworks_mcp.automation.com_utils import com_get
closed = []
for _ in range(8):
    active = sw.ActiveDoc
    path = str(com_get(active, 'GetPathName') or '') if active is not None else ''
    if not path.lower().startswith(%r):
        break
    closed.append(path)
    sw.CloseDoc(str(com_get(active, 'GetTitle')))
print(json.dumps(closed))
"""


async def rays(origins, direction, names, sheets=False):
    return await python(RAYS % (json.dumps(names), 1 if sheets else 0, json.dumps(origins), json.dumps(direction)))


def box_of(item):
    box = item.get('bbox')
    if isinstance(box, dict):
        return list(box['min']) + list(box['max'])
    return list(box)


def drafted_facts(code):
    program = run_program(code)
    drafted = draft_components(program)
    extents = draft_extents(program, drafted)
    volumes = {name: round(item['solid'].volume(), 3) for name, item in drafted.items()
               if item.get('solid') is not None and item.get('consumed_by') is None}
    return extents, volumes, drafted


async def main(args):
    output = Path(args.output).resolve()
    if output.exists():
        raise SystemExit('Output folder already exists: ' + str(output))
    output.mkdir(parents=True)
    report = {'started_at': time.time()}

    def save():
        (output / 'surfaces.json').write_text(json.dumps(report, indent=2, default=str), encoding='utf-8')

    prefix = str(output.parent / 'surfaces_')
    report['closed_before'] = await python(CLOSE % prefix.lower())
    try:
        await run(output, report, save)
    finally:
        report['closed_after'] = await python(CLOSE % prefix.lower())
        report['finished_at'] = time.time()
        save()
    print(report.get('status'), flush=True)


async def inspect(path, revision, report, key):
    inspected, _, text = await call('inspect_model', {'document_path': path, 'expected_revision': revision,
                                                      'bodies': SOLIDS})
    assert inspected.get('success'), text[:2000]
    bodies = {item['name']: item for item in inspected['data'].get('bodies') or []}
    report[key] = {name: {'volume': item.get('volume'), 'bbox': box_of(item)} for name, item in bodies.items()}
    assert sorted(bodies) == SOLIDS, sorted(bodies)
    return bodies


async def run(output, report, save):
    extents, volumes, drafted = drafted_facts(SOURCE)
    report['draft'] = {'bodies': extents['bodies'], 'sheets': extents.get('sheets'), 'estimated': extents['estimated'],
                       'volumes': volumes, 'failed': drafted.meta['failed']}
    save()
    assert sorted(extents['bodies']) == SOLIDS, extents['bodies']
    assert sorted(extents.get('sheets') or {}) == sorted(SHEETS), extents.get('sheets')
    assert not drafted.meta['failed'], drafted.meta['failed']
    path = str(output / 'surfaces.SLDPRT')
    analyzed, _, text = await call('execute_model_code', {'mode': 'analyze', 'code': SOURCE})
    report['analyze_warnings'] = (analyzed.get('data') or {}).get('warnings')
    assert analyzed.get('success') and not report['analyze_warnings'], text[:2000]
    created, wall, text = await call('execute_model_code', {'mode': 'create', 'output_path': path, 'code': SOURCE,
                                                            'observe': False})
    report['create'] = {'wall_sec': wall, 'success': created.get('success'),
                        'warnings': (created.get('data') or {}).get('warnings'),
                        'error': None if created.get('success') else text[:4000]}
    save()
    assert created.get('success'), text[:4000]
    revision = created['data']['revision']
    context, _, _ = await call('get_model_context', {'detail': 'full'})
    components = context['data']['components']
    report['components'] = {name: {key: value for key, value in item.items()
                                   if key in ('bodies', 'sheets', 'consumed_by', 'output', 'area_mm2', 'volume_mm3',
                                              'thicken', 'cut', 'offset', 'open_edges', 'loop_edges')}
                            for name, item in components.items() if item.get('kind') not in ('curve', 'plane')}
    state = context['data'].get('body_state') or {}
    report['context_bodies'] = {'solids': sorted(item['name'] for item in state.get('bodies') or []),
                                'surfaces': state.get('surface_bodies')}
    report['sheet_bodies'] = await python(SHEET_NAMES)
    save()
    for key in ('Skin', 'CapA', 'CapB'):
        assert components[key]['consumed_by'] == 'Pod', (key, components[key])
    assert components['Pod']['consumed_by'] == 'Hull' and components['Hull']['bodies'] == ['Hull']
    assert components['Blade']['consumed_by'] == 'Hull' and not components['Blade']['sheets'], components['Blade']
    assert components['Arch']['sheets'] == ['Arch'] and components['Arch'].get('consumed_by') is None, components['Arch']
    assert components['Shell']['consumed_by'] == 'Capsule' and components['Capsule']['bodies'] == ['Capsule']
    assert components['Tube']['consumed_by'] == 'Wall' and components['Block']['consumed_by'] == 'Carved'
    # The sheets left at the end are hidden once the part has solids (STEP and STL hold the solids).
    assert report['sheet_bodies'] == {'names': sorted(SHEETS), 'visible': []}, report['sheet_bodies']
    assert report['context_bodies']['solids'] == SOLIDS, report['context_bodies']
    assert sorted(item['name'] for item in report['context_bodies']['surfaces'] or []) == sorted(SHEETS) and \
        not any(item['visible'] for item in report['context_bodies']['surfaces']), report['context_bodies']
    bodies = await inspect(path, revision, report, 'inspect')
    save()
    for name in SOLIDS:
        native, draft = bodies[name]['volume'], volumes[name]
        assert abs(native - draft) < .01 * draft, (name, native, draft)
        assert max(abs(a - b) for a, b in zip(box_of(bodies[name]), extents['bodies'][name])) < .1, \
            (name, box_of(bodies[name]), extents['bodies'][name])
    # The wall: 0.8 mm along rays at four angles, from outside inward and from the axis outward.
    angles = [0, 50, 135, 250]
    outside = [[115, 20 * math.cos(math.radians(a)), 20 * math.sin(math.radians(a))] for a in angles]
    inward = [[[0, -math.cos(math.radians(a)), -math.sin(math.radians(a))]] for a in angles]
    outer = [20 - (await rays([p], d[0], ['Wall']))[0] for p, d in zip(outside, inward)]
    inner = [(await rays([[115, 0, 0]], [0, math.cos(math.radians(a)), math.sin(math.radians(a))], ['Wall']))[0]
             for a in angles]
    report['wall'] = {'outer': outer, 'inner': inner, 'thickness': [o - i for o, i in zip(outer, inner)]}
    save()
    assert all(abs(t - .8) < .01 for t in report['wall']['thickness']), report['wall']
    # The arch: the carved block ends 4 mm high in the middle, the offset sheet is 2 mm above the arch.
    top = (await rays([[165, 20, 0]], [0, -1, 0], ['Carved']))[0]
    arch = await rays([[165, 20, 0], [152, 20, 3]], [0, -1, 0], ['Arch'], sheets=True)
    up = await rays([[165, 20, 0], [152, 20, 3]], [0, -1, 0], ['ArchUp'], sheets=True)
    report['arch'] = {'carved_top': 20 - top, 'arch': arch, 'arch_up': up}
    save()
    assert abs(20 - top - 4) < .01, report['arch']
    assert abs(arch[0] - up[0] - 2) < .01, report['arch']
    # Off the middle the arch is inclined: the offset along the normal is 2 mm, vertically a little more.
    assert 2 - .01 < arch[1] - up[1] < 2.3, report['arch']
    # The pod: cut flat at y = 3, the bottom of the middle curve at -8.
    hull = box_of(bodies['Hull'])
    assert abs(hull[4] - 3) < .01 and abs(hull[1] + 8) < .02, hull
    # An edit of one point of the middle pod curve: that curve, its skin, caps, knit and cut are built again.
    edited_source = SOURCE.replace(C2_EDIT[0]['old'], C2_EDIT[0]['new'])
    new_extents, new_volumes, _ = drafted_facts(edited_source)
    edited, wall, text = await call('execute_model_code', {'mode': 'edit', 'document_path': path,
                                                           'expected_revision': revision, 'patch': C2_EDIT,
                                                           'observe': False})
    data = edited.get('data') or {}
    report['edit'] = {'wall_sec': wall, 'success': edited.get('success'), 'rebuilt': data.get('rebuilt_components'),
                      'updated': data.get('updated_components'), 'changed_bodies': data.get('changed_bodies'),
                      'warnings': data.get('warnings'), 'error': None if edited.get('success') else text[:4000]}
    save()
    assert edited.get('success'), text[:4000]
    assert data.get('rebuilt_components') == EDIT_REBUILT, report['edit']
    revision = data['revision']
    bodies = await inspect(path, revision, report, 'inspect_after_edit')
    hull = box_of(bodies['Hull'])
    report['hull_after_edit'] = {'native': hull, 'draft': new_extents['bodies']['Hull'],
                                 'volume': bodies['Hull']['volume'], 'draft_volume': new_volumes['Hull']}
    save()
    assert abs(hull[1] + 9) < .02 and abs(bodies['Hull']['volume'] - new_volumes['Hull']) < .01 * new_volumes['Hull'], \
        report['hull_after_edit']
    report['sheet_bodies_after_edit'] = await python(SHEET_NAMES)
    assert report['sheet_bodies_after_edit'] == {'names': sorted(SHEETS), 'visible': []}, \
        report['sheet_bodies_after_edit']
    # Delivery with the sheets present: kernel and feature health, then the four solids exported.
    delivery, _, text = await call('inspect_model', {'document_path': path, 'expected_revision': revision,
                                                     'precision': 'delivery'})
    report['delivery'] = {'success': delivery.get('success'), 'text': text[:1500]}
    save()
    assert delivery.get('success'), text[:3000]
    exported, wall, text = await call('export_model', {'document_path': path, 'expected_revision': revision,
                                                       'directory': str(output / 'export')})
    files = sorted(p.name for p in (output / 'export' / 'stl').glob('*.stl')) if (output / 'export' / 'stl').exists() \
        else []
    report['export'] = {'success': exported.get('success'), 'wall_sec': wall, 'stl': files, 'text': text[:2000]}
    save()
    assert exported.get('success'), text[:3000]
    assert files == [name + '.stl' for name in SOLIDS], files
    # A visible sheet (shown by hand and saved) is refused before the STEP turns every body into surfaces.
    shown, _, text = await call('expert_tools', {'action': 'call', 'name': 'show_body', 'arguments': {'name': 'Arch'}})
    assert shown.get('success'), text[:2000]
    saved, _, text = await call('expert_tools', {'action': 'call', 'name': 'save_document', 'arguments': {}})
    assert saved.get('success'), text[:2000]
    context, _, _ = await call('get_model_context', {})
    revision = context['data']['revision']
    refused, _, text = await call('export_model', {'document_path': path, 'expected_revision': revision,
                                                   'directory': str(output / 'export_visible')})
    error = ((refused.get('data') or {}).get('error') or {})
    report['visible_sheet_export'] = {'success': refused.get('success'), 'code': error.get('code'),
                                      'details': error.get('details')}
    save()
    assert not refused.get('success') and error.get('code') == 'VISIBLE_SURFACE_BODIES', text[:2000]
    assert (error.get('details') or {}).get('surface_bodies') == ['Arch'], error
    hidden, _, text = await call('expert_tools', {'action': 'call', 'name': 'hide_body', 'arguments': {'name': 'Arch'}})
    assert hidden.get('success'), text[:2000]
    saved, _, text = await call('expert_tools', {'action': 'call', 'name': 'save_document', 'arguments': {}})
    assert saved.get('success'), text[:2000]
    report['status'] = 'SHAPE_SURFACES_PASS'


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--output', required=True, help='New folder; must not exist')
    try:
        asyncio.run(main(parser.parse_args()))
    finally:
        server.cad_executor.close()
