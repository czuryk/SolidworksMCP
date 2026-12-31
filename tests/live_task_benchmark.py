"""Opt-in live benchmark of the fixes from the robot figure test run (export, edit, checks, mesh comparison).

Runs the server dispatcher in this process (new code, its own STA executor) on a COPY of a saved
shape part in a NEW folder; the source part and earlier deliveries are never touched. Every call
waits until its operation finishes, so the timings are those of the operation itself.

    python tests/live_task_benchmark.py --part D:/TMP/ReverseStl/Robot/Robot_rebuild.SLDPRT ^
        --output D:/TMP/ReverseStl/Robot/mcp_bench/after_fix --reference D:/TMP/ReverseStl/Robot/robot_simple.stl ^
        --front D:/TMP/ReverseStl/Robot/mcp_bench/ref_front.png

Steps can be chosen with --steps; the report is <output>/benchmark.json.
"""
import argparse
import asyncio
import json
import os
import shutil
import sys
import time
import traceback
from pathlib import Path

os.environ.setdefault('SOLIDWORKS_MCP_LONG_WAIT', '1')
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from solidworks_mcp import server  # noqa: E402

PATCH = {'old': 'center=(11.9, 5.7, 2.5)', 'new': 'center=(11.95, 5.7, 2.5)'}
# Four small changes in CenterLeg, MainBody and the legs: the overhead of a multi-line patch.
MULTI_PATCH = [PATCH,
               {'old': "'PortCrossV', 1.6, 8.4", 'new': "'PortCrossV', 1.65, 8.4"},
               {'old': 'center=(30.5, 32.2, -36.9)', 'new': 'center=(30.5, 32.25, -36.9)'},
               {'old': "'AnkleTabFront', 3.6, 4.3", 'new': "'AnkleTabFront', 3.55, 4.3"}]
OLD_WINDOW = ("model.rounded_prism('ArchWindow', 1.8, 1.8, 4.2, 0, center=(11.9, 5.7, 2.5))",
              "model.rounded_prism('ArchWindow', 1.2, 1.8, 4.2, 0, center=(11.6, 5.7, 2.5))")
ROBOT_TRANSFORM = {'rotate_deg': [-90, 0, 0], 'translate': [-52.064, 0, 25.119]}
STEPS = ['context', 'edit', 'edit_multi', 'inspect', 'delivery', 'silhouette', 'export', 'export_again', 'mesh', 'section',
         'draft', 'dirty', 'manual', 'revolve_step', 'panel']


class Bench:
    def __init__(self, output):
        self.output = Path(output)
        self.report = {'started_at': time.time(), 'steps': {}}

    def save(self):
        (self.output / 'benchmark.json').write_text(json.dumps(self.report, indent=2, default=str), encoding='utf-8')

    async def call(self, name, arguments):
        started = time.perf_counter()
        rendered = await server._dispatch_tool(name, arguments)
        result = rendered.structuredContent if hasattr(rendered, 'structuredContent') else None
        while result and result.get('success') and (result.get('data') or {}).get('status') == 'RUNNING':
            rendered = await server._dispatch_tool('wait_operation', {'operation_id': result['data']['operation_id'],
                                                                      'wait_sec': 600})
            result = rendered.structuredContent
        text = rendered.content[0].text if getattr(rendered, 'content', None) else ''
        return result, round(time.perf_counter() - started, 2), text

    def record(self, step, **facts):
        self.report['steps'].setdefault(step, {}).update(facts)
        self.save()
        print(step, json.dumps(facts, default=str)[:1500], flush=True)


def timings(result):
    return ((result or {}).get('data') or {}).get('timings_ms')


def overhead_sec(spent):
    """Seconds of an edit outside the rebuild and the native update."""
    if not spent or 'total' not in spent:
        return None
    native = sum(spent.get(name, 0) for name in ('rebuild', 'delete', 'native_update'))
    return round((spent['total'] - native) / 1000, 2)


async def main(options):
    output = Path(options.output)
    if output.exists():
        raise SystemExit('Output folder already exists: ' + str(output))
    output.mkdir(parents=True)
    bench = Bench(output)
    part = output / 'Robot_bench.SLDPRT'
    shutil.copyfile(options.part, part)
    sidecar = Path(options.part).with_suffix('.shape.json')
    if sidecar.is_file():
        shutil.copyfile(sidecar, part.with_suffix('.shape.json'))
    steps = options.steps or STEPS
    path = str(part)

    async def context():
        opened, wall, _ = await bench.call('expert_tools', {'action': 'call', 'name': 'open_document',
                                                            'arguments': {'filepath': path}})
        result, wall, _ = await bench.call('get_model_context', {})
        return result['data']['revision'], result, wall

    revision, ctx, wall = await context()
    bench.record('context', wall_sec=wall, revision=revision,
                 bodies=[{k: b[k] for k in ('name', 'bbox', 'face_count')} for b in ctx['data']['bodies']])

    if 'edit' in steps:
        for label, patch in (('forward', PATCH), ('back', {'old': PATCH['new'], 'new': PATCH['old']})):
            result, wall, text = await bench.call('execute_model_code', {
                'mode': 'edit', 'document_path': path, 'expected_revision': revision, 'patch': [patch],
                'observe': False})
            data = result.get('data') or {}
            revision = data.get('revision') or revision
            bench.record('edit_' + label, wall_sec=wall, success=result.get('success'), timings_ms=timings(result),
                         updated_components=data.get('updated_components'),
                         changed_bodies=data.get('changed_bodies'), bodies=data.get('bodies'),
                         error=None if result.get('success') else text[:600])

    if 'edit_multi' in steps:
        back = [{'old': item['new'], 'new': item['old']} for item in MULTI_PATCH]
        for label, patch in (('forward', MULTI_PATCH), ('back', back)):
            result, wall, text = await bench.call('execute_model_code', {
                'mode': 'edit', 'document_path': path, 'expected_revision': revision, 'patch': patch,
                'observe': False})
            data = result.get('data') or {}
            revision = data.get('revision') or revision
            spent = timings(result)
            bench.record('edit_multi_' + label, wall_sec=wall, success=result.get('success'), timings_ms=spent,
                         overhead_sec=overhead_sec(spent), updated_components=data.get('updated_components'),
                         changed_bodies=data.get('changed_bodies'),
                         error=None if result.get('success') else text[:600])

    if 'inspect' in steps:
        pairs = [{'id': leg, 'a': {'body': 'MainBody'}, 'b': {'body': leg}} for leg in ('LegRight', 'LegLeft', 'CenterLeg')]
        result, wall, text = await bench.call('inspect_model', {'document_path': path, 'expected_revision': revision,
                                                                'body_pairs': pairs, 'printability': True})
        data = result.get('data') or {}
        printability = data.get('printability') or {}
        bench.record('inspect_pairs_printability', wall_sec=wall, success=result.get('success'),
                     bbox_method=data.get('bbox_method'),
                     bodies=[{k: b.get(k) for k in ('name', 'bbox', 'surface_types')} for b in data.get('bodies', [])],
                     support=printability.get('support'),
                     walls=[{k: w.get(k) for k in ('body', 'min_thickness_mm', 'at_mm', 'thin_spots', 'sharp_edge_area_mm2',
                                                   'sharpest_edge', 'passed')} for w in printability.get('walls', [])],
                     error=None if result.get('success') else text[:600])
        result, wall, text = await bench.call('inspect_model', {
            'document_path': path, 'expected_revision': revision,
            'printability': {'contact_tolerance_mm': .25, 'accept': [{'body': 'MainBody', 'min_mm': .3}]}})
        printability = (result.get('data') or {}).get('printability') or {}
        bench.record('inspect_tolerance_accept', wall_sec=wall, success=result.get('success'),
                     support=printability.get('support'),
                     walls=[{k: w.get(k) for k in ('body', 'thin_spots', 'accepted_spots', 'passed')}
                            for w in printability.get('walls', [])],
                     error=None if result.get('success') else text[:600])

    if 'delivery' in steps:
        result, wall, text = await bench.call('inspect_model', {'document_path': path, 'expected_revision': revision,
                                                                'precision': 'delivery'})
        bench.record('inspect_delivery', wall_sec=wall, success=result.get('success'),
                     delivery_check=(result.get('data') or {}).get('delivery_check'),
                     error=None if result.get('success') else text[:600])

    if 'silhouette' in steps and options.front:
        result, wall, text = await bench.call('compare_reference', {
            'image_path': options.front, 'view': 'front', 'document_path': path, 'source': 'native',
            'height_mm': 152.4, 'directory': str(output / 'compare')})
        bench.record('compare_reference_native', wall_sec=wall, success=result.get('success'),
                     iou=(result.get('data') or {}).get('iou'), error=None if result.get('success') else text[:600])
        if options.reference:
            result, wall, text = await bench.call('compare_reference', {
                'image_path': options.reference, 'transform': ROBOT_TRANSFORM, 'view': 'front', 'document_path': path,
                'source': 'native', 'directory': str(output / 'compare')})
            data = result.get('data') or {}
            bench.record('compare_reference_mesh', wall_sec=wall, success=result.get('success'), iou=data.get('iou'),
                         levels=data.get('levels'), align=data.get('align'),
                         error=None if result.get('success') else text[:600])

    for label in ('export', 'export_again'):
        if label in steps:
            result, wall, text = await bench.call('export_model', {'document_path': path, 'expected_revision': revision,
                                                                   'directory': str(output / label)})
            data = result.get('data') or {}
            bench.record(label, wall_sec=wall, success=result.get('success'), timings_ms=data.get('timings_ms'),
                         preflight_cache=data.get('preflight_cache'), error=None if result.get('success') else text[:600])

    if 'mesh' in steps and options.reference:
        result, wall, text = await bench.call('compare_mesh', {
            'document_path': path, 'reference_mesh': options.reference, 'transform': ROBOT_TRANSFORM,
            'tolerance_mm': .5, 'directory': str(output / 'mesh')})
        data = result.get('data') or {}
        bench.record('compare_mesh', wall_sec=wall, success=result.get('success'), timings_ms=data.get('timings_ms'),
                     stats={k: data.get(k) for k in ('model_to_reference', 'reference_to_model', 'cluster_counts',
                                                    'within_tolerance_share')},
                     clusters=[{k: c.get(k) for k in ('number', 'kind', 'center_mm', 'area_mm2', 'max_depth_mm', 'body',
                                                      'surface_components', 'nearby_components')}
                               for c in data.get('clusters', [])[:12]],
                     error=None if result.get('success') else text[:600])

    if 'section' in steps and options.reference:
        result, wall, text = await bench.call('section_reference', {
            'document_path': path, 'reference_mesh': options.reference, 'transform': ROBOT_TRANSFORM,
            'plane': {'axis': 'Y', 'offset_mm': 100}, 'directory': str(output / 'mesh')})
        data = result.get('data') or {}
        bench.record('section_reference', wall_sec=wall, success=result.get('success'),
                     facts={k: data.get(k) for k in ('model_segments', 'reference_segments', 'model_to_reference',
                                                    'reference_to_model')},
                     error=None if result.get('success') else text[:600])

    if 'draft' in steps:
        source = json.loads(part.with_suffix('.shape.json').read_text(encoding='utf-8'))['source']
        started = time.perf_counter()
        result, wall, _ = await bench.call('execute_model_code', {'code': source, 'mode': 'analyze'})
        draft = (result.get('data') or {}).get('draft') or {}
        old = source.replace(*OLD_WINDOW)
        warned, _, _ = await bench.call('execute_model_code', {'code': old, 'mode': 'analyze'})
        bench.record('draft', wall_sec=wall, bodies=draft.get('bodies'), estimated=draft.get('estimated'),
                     method=draft.get('method'),
                     old_window_warnings=[w for w in (warned.get('data') or {}).get('warnings', [])
                                          if w.get('code') == 'NEAR_COINCIDENT_CUT'])

    if 'dirty' in steps:
        # Rotate the view and change the display: the revision stays, the edit saves first and runs.
        from solidworks_mcp.automation.com_utils import com_get

        def touch():
            doc = server.sw_automation.app.ActiveDoc
            doc.ShowNamedView2('*Isometric', 7)
            doc.ViewZoomtofit2()
            doc.ViewDisplayHiddenremoved()
            doc.ViewDisplayShaded()
            body = server.sw_automation._get_solid_bodies(doc)[0]
            # An appearance change marks the part as modified, like the user's session did.
            server.sw_automation.set_body_color(str(com_get(body, 'Name')), [200, 40, 40])
            return bool(com_get(doc, 'GetSaveFlag'))
        dirty = server.cad_executor.submit('bench_touch', {}, lambda: {'success': True, 'data': {'dirty': touch()}})
        touched = await server.cad_executor.wait(dirty, 120)
        result, wall, text = await bench.call('execute_model_code', {
            'mode': 'edit', 'document_path': path, 'expected_revision': revision, 'patch': [PATCH], 'observe': False})
        data = result.get('data') or {}
        revision = data.get('revision') or revision
        bench.record('dirty_display_edit', dirty_before=touched.get('data', {}).get('dirty'), wall_sec=wall,
                     success=result.get('success'), auto_saved=data.get('auto_saved'),
                     error=None if result.get('success') else text[:800])
        result, wall, text = await bench.call('execute_model_code', {
            'mode': 'edit', 'document_path': path, 'expected_revision': revision,
            'patch': [{'old': PATCH['new'], 'new': PATCH['old']}], 'observe': False})
        revision = (result.get('data') or {}).get('revision') or revision
        bench.record('dirty_display_edit_back', wall_sec=wall, success=result.get('success'))

    if 'manual' in steps:
        # A feature changed by hand (unsaved) must still block the edit, with one diagnosis.
        from solidworks_mcp.automation.com_utils import com_get, typed

        def change():
            doc = server.sw_automation.app.ActiveDoc
            manager = typed(com_get(doc, 'GetEquationMgr'), 'IEquationMgr')
            for index in range(int(com_get(manager, 'GetCount'))):
                if manager.Equation(index).replace(' ', '').startswith('"Clr"='):
                    manager.SetEquation(index, '"Clr" = 0.3mm')
                    break
            doc.ForceRebuild3(False)
            return bool(com_get(doc, 'GetSaveFlag'))
        op = server.cad_executor.submit('bench_manual', {}, lambda: {'success': True, 'data': {'dirty': change()}})
        changed = await server.cad_executor.wait(op, 300)
        result, wall, text = await bench.call('execute_model_code', {
            'mode': 'edit', 'document_path': path, 'expected_revision': revision, 'patch': [PATCH], 'observe': False})
        bench.record('manual_feature_change', dirty=changed.get('data', {}).get('dirty'), blocked=not result.get('success'),
                     error_name=result.get('error_name'), text=text[:900])
        # Drop the manual change: close without saving and read the saved part again.
        op = server.cad_executor.submit('bench_close', {}, lambda: {'success': True, 'data': {
            'closed': server.sw_automation.app.CloseDoc(server.sw_automation._get_doc_title(server.sw_automation.app.ActiveDoc))}})
        await server.cad_executor.wait(op, 120)
        revision, _, _ = await context()

    if 'revolve_step' in steps:
        result, wall, text = await bench.call('execute_model_code', {
            'mode': 'create', 'output_path': str(output / 'RevolveStep.SLDPRT'), 'observe': False,
            'code': "model.revolve('Step', [(0, 5), (10, 5), (10, 8), (20, 8)])"})
        data = result.get('data') or {}
        bench.record('revolve_step', wall_sec=wall, success=result.get('success'), bodies=data.get('bodies'),
                     error=None if result.get('success') else text[:800])

    if 'panel' in steps:
        code = ("body = model.revolve('Body', [(50, 35.5), (90, 35.5)])\n"
                "frame = model.surface_panel('Frame', radius=35.5, angles=(-20, 20), heights=(60, 80), depth=0.35, "
                "outline='frame', line_width=0.6)\n"
                "model.combine('Shell', [body, frame], operation='difference')\n")
        result, wall, text = await bench.call('execute_model_code', {
            'mode': 'create', 'output_path': str(output / 'PanelFrame.SLDPRT'), 'observe': False, 'code': code})
        data = result.get('data') or {}
        bench.record('surface_panel', wall_sec=wall, success=result.get('success'), bodies=data.get('bodies'),
                     component_count=data.get('component_count'), error=None if result.get('success') else text[:800])
        if result.get('success'):
            inspected, _, _ = await bench.call('inspect_model', {'document_path': str(output / 'PanelFrame.SLDPRT'),
                                                                 'expected_revision': data['revision']})
            bench.record('surface_panel', native_volume=[b.get('volume') for b in (inspected.get('data') or {}).get('bodies', [])])
    bench.report['finished_at'] = time.time()
    bench.save()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--part', required=True)
    parser.add_argument('--output', required=True, help='New folder; must not exist')
    parser.add_argument('--reference', help='Reference mesh in the coordinates given by ROBOT_TRANSFORM')
    parser.add_argument('--front', help='Front reference silhouette (height 152.4 mm)')
    parser.add_argument('--steps', nargs='+', choices=STEPS)
    options = parser.parse_args()
    try:
        asyncio.run(main(options))
    except Exception:
        traceback.print_exc()
        raise
    finally:
        server.cad_executor.close()
