"""Opt-in live check of surface_panel on SolidWorks: native sweeps against the draft, an in-place edit,
and the same panels built by hand as ring/sector intersections for comparison.

Runs the server dispatcher in this process (its own STA executor) and writes only into a NEW folder.

    python tests/live_surface_panel.py --output D:/TMP/ReverseStl/Robot/mcp_bench/panel_native

The report is <output>/panel.json.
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
from solidworks_mcp.shape_draft import draft_components  # noqa: E402
from solidworks_mcp.shape_program import run_program  # noqa: E402

PANELS = """body = model.revolve('Body', [(40, 35.5), (120, 35.5)])
recess = model.surface_panel('Recess', radius=35.5, angles=(40, 70), heights=(90, 100), depth=0.5)
lines = model.surface_panel('Lines', radius=35.5, angles=(-20, 20), heights=(60, 80), depth=0.35, outline='frame', line_width=0.6)
plate = model.surface_panel('Plate', radius=35.5, angles=(150, 190), heights=(50, 70), depth=0.6, mode='raise')
shell = model.combine('Shell', [body, recess, lines], operation='difference')
model.combine('Hull', [shell, plate], operation='union')
head = model.ellipsoid('Head', (30, 30, 30), center=(0, 160, 0))
eye = model.surface_panel('Eye', radius=30, angles=(-15, 15), heights=(5, 15), depth=0.4, host='sphere', origin=(0, 160, 0))
model.combine('Dome', [head, eye], operation='difference')
arm = model.revolve('Arm', [(0, 8), (30, 8)], axis='X', origin=(50, 100, 0))
slot = model.surface_panel('ArmSlot', radius=8, angles=(60, 120), heights=(10, 20), depth=0.5, axis='X', origin=(50, 100, 0))
model.combine('ArmCut', [arm, slot], operation='difference')
"""
EDIT = [{'old': "angles=(40, 70), heights=(90, 100)", 'new': "angles=(45, 80), heights=(88, 102)"},
        {'old': "angles=(-20, 20), heights=(60, 80)", 'new': "angles=(-25, 25), heights=(58, 80)"}]


def hand_made():
    """The same cylinder panels as ring/sector intersections, the way they were written by hand."""
    def fan(a0, a1, far=40.):
        steps = max(1, math.ceil((a1 - a0) / 25))
        points = [(0., 0.)] + [(round(far * math.sin(math.radians(a0 + (a1 - a0) * k / steps)), 9),
                                round(far * math.cos(math.radians(a0 + (a1 - a0) * k / steps)), 9))
                               for k in range(steps + 1)]
        return points
    half = .3
    delta = math.degrees(half / 35.5)
    lines = [
        "body = model.revolve('Body', [(40, 35.5), (120, 35.5)])",
        "def ring(n, a, b, h0, h1): return model.revolve(n, [(h0, a), (h0, b), (h1, b), (h1, a)], closed=True)",
        "def sector(n, pts, h0, h1): return model.prism(n, pts, (h1 - h0) + 2, center=(0, (h0 + h1) / 2, 0), axis='Y')",
        f"recess = model.combine('Recess', [ring('RecessBand', 35, 36.5, 90, 100), sector('RecessSector', {fan(40, 70)}, 90, 100)], operation='intersection')",
        f"outer = model.combine('LinesOuter', [ring('LinesOuterBand', 35.15, 36.5, {60 - half}, {80 + half}), sector('LinesOuterSector', {fan(-20 - delta, 20 + delta)}, {60 - half}, {80 + half})], operation='intersection')",
        f"opening = model.combine('LinesOpening', [ring('LinesOpeningBand', 34.65, 37.0, {60 + half}, {80 - half}), sector('LinesOpeningSector', {fan(-20 + delta, 20 - delta)}, {60 + half}, {80 - half})], operation='intersection')",
        "lines = model.combine('Lines', [outer, opening], operation='difference')",
        f"plate = model.combine('Plate', [ring('PlateBand', 35.2, 36.1, 50, 70), sector('PlateSector', {fan(150, 190)}, 50, 70)], operation='intersection')",
        "shell = model.combine('Shell', [body, recess, lines], operation='difference')",
        "model.combine('Hull', [shell, plate], operation='union')",
    ]
    return '\n'.join(lines) + '\n'


async def call(name, arguments):
    started = time.perf_counter()
    rendered = await server._dispatch_tool(name, arguments)
    result = rendered.structuredContent
    while result and result.get('success') and (result.get('data') or {}).get('status') == 'RUNNING':
        rendered = await server._dispatch_tool('wait_operation', {'operation_id': result['data']['operation_id'],
                                                                  'wait_sec': 45})
        result = rendered.structuredContent
    text = rendered.content[0].text if getattr(rendered, 'content', None) else ''
    return result, round(time.perf_counter() - started, 2), text


def draft_volumes(code):
    drafted = draft_components(run_program(code))
    return {name: round(item['solid'].volume(), 3) for name, item in drafted.items()
            if item.get('consumed_by') is None and item.get('solid') is not None}


async def native_facts(path, revision):
    inspected, _, text = await call('inspect_model', {'document_path': path, 'expected_revision': revision})
    bodies = (inspected.get('data') or {}).get('bodies') or []
    info, _, _ = await call('expert_tools', {'action': 'call', 'name': 'get_document_info', 'arguments': {}})
    data = info.get('data') or {}
    return ({b['name']: b.get('volume') for b in bodies},
            {b['name']: b.get('bbox') for b in bodies},
            {k: data.get(k) for k in ('feature_count', 'body_count', 'solid_body_count') if k in data},
            None if inspected.get('success') else text[:600])


async def main(options):
    output = Path(options.output)
    if output.exists():
        raise SystemExit('Output folder already exists: ' + str(output))
    output.mkdir(parents=True)
    report = {'started_at': time.time()}

    def save():
        (output / 'panel.json').write_text(json.dumps(report, indent=2, default=str), encoding='utf-8')

    for label, code in (('panels', PANELS), ('hand_made', hand_made())):
        path = str(output / f'{label}.SLDPRT')
        result, wall, text = await call('execute_model_code', {'mode': 'create', 'output_path': path,
                                                               'observe': False, 'code': code})
        data = result.get('data') or {}
        entry = {'wall_sec': wall, 'success': result.get('success'), 'timings_ms': data.get('timings_ms'),
                 'component_count': data.get('component_count'), 'warnings': data.get('warnings'),
                 'error': None if result.get('success') else text[:1500]}
        if result.get('success'):
            volumes, boxes, counts, error = await native_facts(path, data['revision'])
            entry.update(native_volumes=volumes, native_boxes=boxes, document=counts, inspect_error=error,
                         draft_volumes=draft_volumes(code))
            entry['volume_delta'] = {name: round(volumes[name] - entry['draft_volumes'][name], 3)
                                     for name in volumes if name in entry['draft_volumes'] and volumes[name] is not None}
        report[label] = entry
        save()
        print(label, json.dumps(entry, default=str)[:2500], flush=True)
        if label == 'panels' and result.get('success'):
            revision = data['revision']
            edited, wall, text = await call('execute_model_code', {
                'mode': 'edit', 'document_path': path, 'expected_revision': revision, 'patch': EDIT,
                'observe': False})
            data = edited.get('data') or {}
            entry = {'wall_sec': wall, 'success': edited.get('success'), 'timings_ms': data.get('timings_ms'),
                     'edit_strategy': data.get('edit_strategy'), 'rebuilt_components': data.get('rebuilt_components'),
                     'updated_components': data.get('updated_components'),
                     'changed_bodies': data.get('changed_bodies'),
                     'error': None if edited.get('success') else text[:1500]}
            if edited.get('success'):
                code = PANELS
                for item in EDIT:
                    code = code.replace(item['old'], item['new'])
                volumes, boxes, counts, error = await native_facts(path, data['revision'])
                drafted = draft_volumes(code)
                entry.update(native_volumes=volumes, draft_volumes=drafted, inspect_error=error,
                             volume_delta={name: round(volumes[name] - drafted[name], 3)
                                           for name in volumes if name in drafted and volumes[name] is not None})
            report['edit'] = entry
            save()
            print('edit', json.dumps(entry, default=str)[:2500], flush=True)
        closed, _, _ = await call('expert_tools', {'action': 'call', 'name': 'close_document',
                                                   'arguments': {'document_path': path, 'save': False}})
    entries = [report.get(label) or {} for label in ('panels', 'edit', 'hand_made')]
    # The draft within 1 % of every native body.
    good = all(entry.get('success') and not entry.get('inspect_error') and entry.get('volume_delta')
               and all(abs(delta) < .01 * entry['native_volumes'][name] for name, delta in entry['volume_delta'].items())
               for entry in entries)
    report['status'] = 'SURFACE_PANEL_PASS' if good else 'SURFACE_PANEL_FAIL'
    report['finished_at'] = time.time()
    save()
    print(report['status'], flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--output', required=True, help='New folder; must not exist')
    try:
        asyncio.run(main(parser.parse_args()))
    finally:
        server.cad_executor.close()
