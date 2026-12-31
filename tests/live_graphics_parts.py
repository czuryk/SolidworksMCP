"""Live test of parts that are meshes (27.12.2026).

A frame of 200 x 200 mm is imported as graphics and its <part>.mesh.stl removed, as in parts imported before rc57; a cube
of 20 mm stands inside it. The checks measure the frame by the mesh SolidWorks gives, the view shows all of it, the
next analyze draws it, and bind_mesh keeps the mesh beside the part.

    python tests/live_graphics_parts.py --output outputs/<new folder>
"""
import json
import os

from live_common import call, expert, run
from live_tree_edits import BOX

ASM = """asm = assembly('Framed')
cube = asm.part('Cube', 'cube.SLDPRT', at=({x}, 0, 0), fixed=True)
frame = asm.part('Frame', 'frame.SLDPRT', at=(0, 0, 0), fixed=True)
asm.check.clearance(cube, frame, min=1)
asm.check.no_interference()
"""


async def main(output, report, save):
    import trimesh
    # The kept meshes of this test only; the journals of the export options need the folder to exist.
    os.environ['LOCALAPPDATA'] = str(output / 'local')
    (output / 'local' / 'SolidworksMCP').mkdir(parents=True)
    ring = trimesh.util.concatenate([trimesh.creation.box((200, 10, 20), trimesh.transformations.translation_matrix(at))
                                     for at in ((0, 95, 0), (0, -95, 0))] +
                                    [trimesh.creation.box((10, 180, 20), trimesh.transformations.translation_matrix(at))
                                     for at in ((95, 0, 0), (-95, 0, 0))])
    ring.export(str(output / 'ring.stl'))
    made, _, text = await expert('import_file', {'path': str(output / 'ring.stl'), 'body': 'graphics',
                                                 'save_as': str(output / 'frame.SLDPRT')}, True)
    assert made.get('success'), text[:1000]
    for name in ('frame.mesh.stl', 'frame.mesh.json'):
        (output / name).unlink()
    made, _, text = await call('execute_model_code', {'mode': 'create', 'observe': False, 'output_path':
                                                      str(output / 'cube.SLDPRT'), 'code': BOX +
                                                      "box('Cube_Body', 20, 20, 20)\n"}, True)
    assert made.get('success'), text[:1000]
    before, _, _ = await call('execute_model_code', {'mode': 'analyze', 'code': ASM.format(x=70), 'output_path':
                                                     str(output / 'framed.SLDASM')}, True)
    built, _, text = await call('execute_model_code', {'mode': 'create', 'observe': False, 'code': ASM.format(x=70),
                                                       'output_path': str(output / 'framed.SLDASM')}, True)
    data = built.get('data') or {}
    after, _, _ = await call('execute_model_code', {'mode': 'analyze', 'code': ASM.format(x=70), 'output_path':
                                                    str(output / 'framed.SLDASM')}, True)
    report.update(before=(before.get('data') or {}).get('warnings'), message=built.get('message'),
                  checks=data.get('checks') or text[:2000], unmeasured=data.get('unmeasured_components'),
                  after=(after.get('data') or {}).get('warnings'))
    save()
    views, seconds, text = await call('observe_model', {'document_path': str(output / 'framed.SLDASM'),
                                                        'expected_revision': 'current', 'views': ['front']}, True)
    seen = views.get('data') or {}
    report['view'] = {'seconds': seconds, 'bbox_mm': seen.get('bbox_mm'), 'components': seen.get('assembly_components'),
                      'images': seen.get('images') or text[:1500]}
    looked, _, text = await call('inspect_model', {'document_path': str(output / 'framed.SLDASM'), 'expected_revision':
                                                   'current', 'motion': {'moving': ['cube-1'], 'axis': {
                                                       'point': [0, 0, 0], 'direction': [1, 0, 0]}, 'travel':
                                                       [0, 5, 10, 25]}}, True)
    report['motion'] = (looked.get('data') or {}).get('motion') or text[:2000]
    report['motion_message'] = looked.get('message')
    wrong, _, _ = await expert('bind_mesh', {'document_path': str(output / 'frame.SLDPRT'), 'stl':
                                             str(output / 'ring.stl'), 'units': 'inch'}, True)
    bound, _, text = await expert('bind_mesh', {'document_path': str(output / 'frame.SLDPRT')}, True)
    report['bound'] = {'wrong_units': wrong.get('message'), 'data': bound.get('data') or text[:1000]}
    save()
    clearance = next(item for item in data.get('checks') or [{}] if item.get('kind') == 'clearance')
    ok = (any(w['code'] == 'COMPONENT_GEOMETRY_UNKNOWN' for w in report['before'] or []) and
          data.get('checks_passed') is True and abs((clearance.get('clearance_mm') or 0) - 10) < .01 and
          not report['unmeasured'] and not report['after'] and
          seen.get('bbox_mm', {}).get('min', [0])[0] == -100 and len(seen.get('assembly_components') or []) == 2 and
          'not measured' not in str(report['motion_message']) and 'scale' in str(report['bound']['wrong_units']) and
          bool(bound.get('success')) and (output / 'frame.mesh.stl').is_file())
    report['status'] = 'PASSED' if ok else 'FAILED'
    print(json.dumps(report, indent=1, default=str)[:4500], flush=True)


if __name__ == '__main__':
    run(main, __doc__)
