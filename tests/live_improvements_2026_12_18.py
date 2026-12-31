"""Live: the fixes of 6.46.0rc56 on SW2026 (the server dispatcher in this process, code on disk).

    python tests/live_improvements_2026_12_18.py --output C:/Tests/imp1218_a

Parts (shape programs, <output>/parts):
- R-01: a 200 mm bar cut by model.plane_cut without size: nothing of it is left above the plane, at any x.
- H-06: a part with a port edited by a whole program that rebuilds its combine (was "Edited feature has no faces").
- R-02: the joint cut over a window and the 45 degree join under a platform: built natively (were END_MISMATCH).
- H-05: a create from code_path, the file changed, the same call again: not answered from the old receipt.
- H-01: close_document(document_path) closes that document, not the active one; save_document with an assembly
  path while a part is active is refused.
Assemblies (<output>):
- H-03: a component that is a mesh imported as graphics, without a mesh file: since 6.46.0rc68 its mesh is read from
  SolidWorks, so the clearance is measured (10 mm) and no_interference names it in measured_by_mesh; before, both failed as
  UNMEASURED. exclude=[mesh] passes no_interference without it.
- H-04 p. 1: a component locked to the base moved by an edit of its at: it ends at the new at (the lock is made
  again), the mate holds.
- H-02: the base part edited by its program while the assembly is open, the assembly rebuilt (SolidWorks marks it
  changed): the next assembly edit saves it itself (auto_saved referenced_parts_rebuilt) instead of DOCUMENT_DIRTY.
- H-22, H-23: get_model_context of the assembly: document_editable true, include_source gives its program.
The report is <output>/report.json.
"""
import json
import os
import struct
from pathlib import Path

os.environ.setdefault('SOLIDWORKS_MCP_AUTO_RESTART_ABOVE_GB', 'off')

from live_common import call, expert, run  # noqa: E402

BAR = """bar = model.prism('Bar', [(-100, -5), (100, -5), (100, 5), (-100, 5)], 10, axis='Y')
model.plane_cut('BarFlat', bar, (0, 4, 0), (0, 1, 0))
"""

PORTED = """T = model.parameter('Thk', 10)
a = model.rounded_prism('A', 40, 40, T, 2, center=(0, 0, 0), axis='Z')
h = model.tube('Hole', [(0, 0, 10), (0, 0, -10)], 2)
model.combine('Body', [a, h], operation='difference')
model.port('P1', (0, 0, 5), (0, 0, 1))
"""

JOINT = """box = model.prism('Box', [(0, 0), (40, 0), (40, 20), (0, 20)], 30, center=(0, 0, 15), axis='Z')
chan = model.prism('Chan', [(-1, 3), (41, 3), (41, 17), (-1, 17)], 27, center=(0, 0, 16.5), axis='Z')
win = model.prism('Win', [(15, -1), (25, -1), (25, 4), (15, 4)], 10, center=(0, 0, 15), axis='Z')
body = model.combine('Body', [box, chan, win], operation='difference')
face = model.plane('FrontFace', origin=(0, 0, 0), normal=(0, -1, 0), x_dir=(1, 0, 0))
joint = model.outline('Joint', face, [('line', (1, 14.5), (39, 14.5)), ('line', (39, 14.5), (39, 15.5)),
                                      ('line', (39, 15.5), (1, 15.5)), ('line', (1, 15.5), (1, 14.5))])
model.extrude('JointCut', joint, operation='cut', direction=(0, 1, 0), depth=0.5, scope=[body])
"""

BEVEL = """blk = model.prism('Blk', [(0, 0), (20, 0), (20, 20), (0, 20)], 20, center=(0, 0, 10), axis='Z')
top = model.prism('TopPlate', [(-5, -5), (25, -5), (25, 25), (-5, 25)], 4, center=(0, 0, 22), axis='Z')
u = model.combine('U', [blk, top], operation='union')
under = model.plane('Under', origin=(0, 0, 20), normal=(0, 0, -1), x_dir=(1, 0, 0))
ol = model.outline('Bev', under, [('line', (-5, -5, 20), (25, -5, 20)), ('line', (25, -5, 20), (25, 25, 20)),
                                  ('line', (25, 25, 20), (-5, 25, 20)), ('line', (-5, 25, 20), (-5, -5, 20))],
                   coords='model')
model.extrude('Bevel', ol, operation='join', direction=(0, 0, -1), depth=4, draft=(45, 'inward'), scope=[u])
"""

BASE = """H = model.parameter('H', 20)
model.prism('Base', [(-20, -20), (20, -20), (20, 20), (-20, 20)], H, center=(0, H / 2, 0), axis='Y')
"""
BOX = """model.prism('Box', [(-5, -5), (5, -5), (5, 5), (-5, 5)], 10, center=(0, 5, 0), axis='Y')
"""

UNMEASURED = """asm = assembly('Unmeasured')
base = asm.part('base', 'parts/base.SLDPRT', fixed=True)
mesh = asm.part('mesh', 'parts/mesh.SLDPRT', at=(-5, 30, -5), fixed=True)
asm.check.clearance(base, mesh, min=1)
asm.check.no_interference()
"""

LOCKED = """asm = assembly('Locked')
base = asm.part('base', 'parts/base.SLDPRT', fixed=True)
box = asm.part('box', 'parts/box.SLDPRT', at=(60, 0, 0), fixed=False)
asm.mate.lock(box, base, name='box_on_base')
asm.check.no_interference()
"""

GRAPHICS = r"""import json
from solidworks_mcp.automation.com_utils import typed
app = typed(sw, 'ISldWorks')
before = app.GetUserPreferenceIntegerValue(208)           # swImportStlVrmlModelType
saved = False
try:
    app.SetUserPreferenceIntegerValue(208, 0)             # graphics body
    answer = app.LoadFile4(ARGS['stl'], 'r', app.GetImportFileData(ARGS['stl']), 0)
    made = typed(answer[0] if isinstance(answer, tuple) else answer, 'IModelDoc2')
    saved = bool(made.SaveAs(ARGS['out']))
    app.CloseDoc(made.GetTitle())
finally:
    app.SetUserPreferenceIntegerValue(208, before)
print(json.dumps({'saved': saved, 'preference_restored': app.GetUserPreferenceIntegerValue(208) == before}))
"""


def cube_stl(path, size=10.):
    """A binary STL of a cube with outward normals (probe p1 of the 18.12 fixes)."""
    v = [(0, 0, 0), (size, 0, 0), (size, size, 0), (0, size, 0), (0, 0, size), (size, 0, size), (size, size, size),
         (0, size, size)]
    faces = [((0, 0, -1), (0, 2, 1)), ((0, 0, -1), (0, 3, 2)), ((0, 0, 1), (4, 5, 6)), ((0, 0, 1), (4, 6, 7)),
             ((0, -1, 0), (0, 1, 5)), ((0, -1, 0), (0, 5, 4)), ((0, 1, 0), (3, 7, 6)), ((0, 1, 0), (3, 6, 2)),
             ((-1, 0, 0), (0, 4, 7)), ((-1, 0, 0), (0, 7, 3)), ((1, 0, 0), (1, 2, 6)), ((1, 0, 0), (1, 6, 5))]
    with open(path, 'wb') as stream:
        stream.write(b'live cube'.ljust(80, b' ') + struct.pack('<I', len(faces)))
        for normal, corners in faces:
            stream.write(struct.pack('<3f', *normal))
            for index in corners:
                stream.write(struct.pack('<3f', *v[index]))
            stream.write(b'\0\0')


def near(a, b, tolerance=1e-3):
    return a is not None and b is not None and len(a) == len(b) and all(abs(x - y) <= tolerance for x, y in zip(a, b))


async def create(path, code=None, **extra):
    answer, seconds, text = await call('execute_model_code', {'mode': 'create', 'observe': False,
                                                              'output_path': str(path),
                                                              **({'code': code} if code else {}), **extra})
    return answer, seconds, text


async def revision(path):
    context, _, _ = await call('get_model_context', {'document_path': str(path), 'detail': 'revision'}, quiet=True)
    return (context.get('data') or {}).get('revision')


async def body_box(path, body):
    found, _, text = await call('inspect_model', {'document_path': str(path), 'expected_revision': 'current',
                                                  'precision': 'delivery', 'bodies': [body]}, quiet=True)
    for item in (found.get('data') or {}).get('bodies') or []:
        if item.get('name') == body:
            box = item.get('bbox') or item.get('box_mm') or {}
            return box
    return text[:500]


async def main(output, report, save):
    parts = output / 'parts'
    parts.mkdir()
    checks = {}

    # R-01: the cut covers the whole bar.
    bar = parts / 'bar.SLDPRT'
    made, seconds, text = await create(bar, BAR)
    report['r01'] = {'success': made.get('success'), 'seconds': seconds, 'text': text[:600],
                     'box': await body_box(bar, 'BarFlat')}
    box = report['r01']['box'] if isinstance(report['r01']['box'], dict) else {}
    checks['R-01 plane_cut without size cuts the whole bar'] = bool(made.get('success')) and \
        near(box.get('max'), [100, 4, 5], 1e-2) and near(box.get('min'), [-100, -5, -5], 1e-2)
    save()

    # H-06: an edit by the whole program with a port.
    ported = parts / 'ported.SLDPRT'
    made, _, text = await create(ported, PORTED)
    edited, seconds, text = await call('execute_model_code', {
        'mode': 'edit', 'document_path': str(ported), 'expected_revision': await revision(ported), 'observe': False,
        'code': PORTED.replace("'A', 40, 40", "'A', 50, 50")})
    report['h06'] = {'create': made.get('success'), 'edit': edited.get('success'), 'seconds': seconds,
                     'text': text[:800], 'rebuilt': (edited.get('data') or {}).get('rebuilt_components')}
    checks['H-06 a whole-program edit of a part with a port'] = bool(made.get('success') and edited.get('success'))
    save()

    # R-02: both reproductions are built.
    for label, code in (('joint', JOINT), ('bevel', BEVEL)):
        path = parts / f'{label}.SLDPRT'
        made, seconds, text = await create(path, code)
        context, _, _ = await call('get_model_context', {'document_path': str(path), 'detail': 'full'}, quiet=True)
        components = (context.get('data') or {}).get('components') or {}
        extrude = (components.get('JointCut' if label == 'joint' else 'Bevel') or {}).get('extrude') or {}
        report[f'r02_{label}'] = {'success': made.get('success'), 'seconds': seconds, 'text': text[:800],
                                  'attempts': extrude.get('attempts')}
        attempts = extrude.get('attempts') or []
        checks[f'R-02 {label} is built with its first variant'] = bool(made.get('success')) and len(attempts) == 1
        save()

    # H-05: a changed code_path file is a new request.
    source = parts / 'box_from_file.py'
    source.write_text(BOX, encoding='utf-8')
    from_file = parts / 'from_file.SLDPRT'
    first, _, _ = await create(from_file, code_path=str(source))
    source.write_text(BOX.replace('10, center', '12, center'), encoding='utf-8')
    second, _, text = await create(from_file, code_path=str(source))
    receipt = (second.get('data') or {}).get('request_receipt') or {}
    report['h05'] = {'first': first.get('success'), 'second': second.get('error_name'), 'text': text[:500],
                     'replayed': receipt.get('replayed')}
    checks['H-05 an edited code_path is not answered from the old receipt'] = bool(first.get('success')) and \
        second.get('error_name') == 'OUTPUT_EXISTS' and not receipt.get('replayed')
    save()

    # Fixture parts of the assemblies, a mesh imported as graphics among them.
    base, box_part, mesh = parts / 'base.SLDPRT', parts / 'box.SLDPRT', parts / 'mesh.SLDPRT'
    for path, code in ((base, BASE), (box_part, BOX)):
        made, _, text = await create(path, code)
        assert made.get('success'), text[:2000]
    stl = parts / 'cube10.stl'
    cube_stl(stl)
    graphics, _, text = await expert('execute_python', {'code': GRAPHICS,
                                                        'args': {'stl': str(stl), 'out': str(mesh)}})
    report['graphics_part'] = ((graphics.get('data') or {}).get('stdout') or text)[:400]
    save()

    # H-01: close_document and save_document of a named document.
    await expert('open_document', {'filepath': str(box_part)}, quiet=True)
    await expert('open_document', {'filepath': str(base)}, quiet=True)          # base is active
    # SolidWorks makes another window active after CloseDoc of a document that is not active (probe p3): the answer
    # names the active document, the one that was.
    closed, _, text = await expert('close_document', {'document_path': str(box_part)})
    info, _, _ = await expert('get_document_info', {}, quiet=True)
    refused, _, refused_text = await expert('save_document', {'filepath': str(output / 'wrong.SLDASM')})
    report['h01'] = {'closed': (closed.get('data') or {}), 'active_after': (info.get('data') or {}).get('path'),
                     'save_as_assembly': refused.get('error_name'), 'text': refused_text[:400]}
    checks['H-01 close_document closes the named document, the active one stays'] = \
        (closed.get('data') or {}).get('document') == 'box.SLDPRT' and \
        str((info.get('data') or {}).get('path') or '').lower() == str(base).lower()
    checks['H-01 Save As of a part under an assembly path is refused'] = \
        refused.get('error_name') == 'INVALID_TARGET' and not (output / 'wrong.SLDASM').exists()
    save()

    # H-03: a mesh component without a mesh file was unmeasured; 6.46.0rc68 reads its mesh from SolidWorks.
    unmeasured_path = output / 'unmeasured.SLDASM'
    made, seconds, text = await create(unmeasured_path, UNMEASURED)
    data = made.get('data') or {}
    checks_by_kind = {item['kind']: item for item in data.get('checks') or []}
    report['h03'] = {'success': made.get('success'), 'seconds': seconds, 'text': text[:600],
                     'unmeasured_components': data.get('unmeasured_components'), 'checks': data.get('checks'),
                     'checks_passed': data.get('checks_passed')}
    clearance = checks_by_kind.get('clearance', {})
    checks['H-03: a mesh component is measured by the mesh read from SolidWorks'] = bool(made.get('success')) and \
        data.get('checks_passed') is True and not data.get('unmeasured_components') and \
        clearance.get('method') == 'mesh' and abs((clearance.get('clearance_mm') or 0.) - 10.) < .001 and \
        [item['component'] for item in checks_by_kind.get('no_interference', {}).get('measured_by_mesh') or []] == ['mesh']
    excluded, _, text = await call('execute_model_code', {
        'mode': 'edit', 'document_path': str(unmeasured_path), 'expected_revision': await revision(unmeasured_path),
        'patch': [{'old': 'asm.check.clearance(base, mesh, min=1)\nasm.check.no_interference()',
                   'new': 'asm.check.no_interference(exclude=[mesh])'}]})
    report['h03_exclude'] = {'success': excluded.get('success'), 'text': text[:600],
                             'checks': (excluded.get('data') or {}).get('checks'),
                             'checks_passed': (excluded.get('data') or {}).get('checks_passed')}
    checks['H-03 exclude leaves the mesh out on purpose'] = (excluded.get('data') or {}).get('checks_passed') is True
    save()

    # H-04 p. 1: a locked component moved by its at.
    locked_path = output / 'locked.SLDASM'
    made, _, text = await create(locked_path, LOCKED)
    report['h04_create'] = {'success': made.get('success'), 'text': text[:600],
                            'mates': (made.get('data') or {}).get('mates')}
    moved, seconds, text = await call('execute_model_code', {
        'mode': 'edit', 'document_path': str(locked_path), 'expected_revision': await revision(locked_path),
        'patch': [{'old': 'at=(60, 0, 0)', 'new': 'at=(60, 0, 20)'}]})
    data = moved.get('data') or {}
    box_entry = next((item for item in data.get('components') or [] if item['name'] == 'box'), {})
    report['h04_move'] = {'success': moved.get('success'), 'seconds': seconds, 'text': text[:600],
                          'plan': data.get('plan'), 'box': box_entry, 'mates': data.get('mates'),
                          'placement_drift': data.get('placement_drift')}
    checks['H-04 the lock of a moved component is made again'] = bool(moved.get('success')) and \
        'box_on_base' in ((data.get('plan') or {}).get('mates_add') or []) and \
        near(box_entry.get('at'), [60, 0, 20]) and (data.get('mates') or {}).get('holding') == 1
    save()

    # H-02: the base edited by its program while the assembly is open; the next assembly edit saves it itself.
    rebuilt, _, text = await call('execute_model_code', {'mode': 'edit', 'document_path': str(base),
                                                         'expected_revision': await revision(base),
                                                         'parameters': {'H': 22}, 'observe': False})
    report['h02_part_edit'] = {'success': rebuilt.get('success'), 'text': text[:400]}
    # SolidWorks marks the open assembly changed once it rebuilds with the edited part (probe p4 of 18.12.2026: the
    # part edit alone left it clean), as an activation with a rebuild did in the AMS session.
    dirty, _, _ = await expert('execute_python', {'document_path': str(locked_path), 'code': (
        "import json\nfrom solidworks_mcp.automation.com_utils import com_get\ncom_get(doc, 'EditRebuild3')\n"
        "print(json.dumps(bool(com_get(doc, 'GetSaveFlag'))))")}, quiet=True)
    report['h02_assembly_dirty'] = ((dirty.get('data') or {}).get('stdout') or '').strip()
    again, _, text = await call('execute_model_code', {
        'mode': 'edit', 'document_path': str(locked_path), 'expected_revision': await revision(locked_path),
        'patch': [{'old': 'at=(60, 0, 20)', 'new': 'at=(60, 0, 25)'}]})
    report['h02_assembly_edit'] = {'success': again.get('success'), 'error': again.get('error_name'),
                                   'text': text[:800], 'auto_saved': (again.get('data') or {}).get('auto_saved'),
                                   'dirty_reason': (again.get('data') or {}).get('dirty_reason')}
    checks['H-02 the assembly changed by a rebuilt part is saved by the edit'] = bool(again.get('success')) and \
        report['h02_assembly_dirty'] == 'true' and \
        ((again.get('data') or {}).get('auto_saved') or {}).get('reason') == 'referenced_parts_rebuilt'
    save()

    # H-22 and H-23: an assembly with a program is editable, and its program is its source.
    context, _, _ = await call('get_model_context', {'document_path': str(locked_path), 'detail': 'revision'},
                               quiet=True)
    full, _, _ = await call('get_model_context', {'document_path': str(locked_path), 'detail': 'full',
                                                  'include_source': True}, quiet=True)
    report['h22'] = {key: (context.get('data') or {}).get(key) for key in ('document_editable',
                                                                          'document_editable_meaning')}
    report['h23_source'] = str((full.get('data') or {}).get('source') or '')[:120]
    checks['H-22 an assembly with a program is document_editable'] = \
        report['h22'] == {'document_editable': True, 'document_editable_meaning': 'assembly_program'}
    checks['H-23 include_source gives the program of an assembly'] = report['h23_source'].startswith(
        "asm = assembly('Locked')")
    save()

    report['checks'] = checks
    report['status'] = 'PASSED' if all(checks.values()) else 'FAILED: ' + ', '.join(
        name for name, passed in checks.items() if not passed)
    save()


if __name__ == '__main__':
    run(main, __doc__)
