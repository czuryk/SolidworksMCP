"""Live: the F3 surface helpers on SW2026 (6.46.0rc46; split_line, skin_from_rays, move_face up to a surface, and the
acceptance of a skin through five curves, an offset of 0.3 mm with its side
checked, a split line and a deleted face patched).

    python tests/live_build_surfaces.py --output D:/.../surfaces_a

One part, surfaces.SLDPRT, built in <output>:
- split_line: a circle R6 on a plane above the box Box splits its top (6 -> 7 faces, the disc pi 36 = 113.0973 mm2);
  a window 10 x 10 sketched beside the cylinder Cyl found by rays (body=) splits it on both sides (3 -> 5 faces);
- skin_from_rays over the top of the rod Rod (R10 about Z) from x -6..6, z 2..28 in steps of 2: every hit point on
  the sheet, the sheet within 0.03 mm of the rod between the rays, area 334.4 mm2 (the arc 2 asin 0.6 x 10 = 12.87 mm
  x 26 = 334.6); offset 0.5 mm: within 0.06 mm, area 351.1 mm2; a box past the rod names the rays that miss;
- move_face up_to: the top of the block Mover (y 10) to the plane TARGET (y 17): +2800 mm3; up to the sheet Lid
  (y 19) with offset 2: +2800 mm3 (y 17); up to a tilted plane: +3600 mm3 (the mean height 19);
- the plan's acceptance: skin through five curves (a sheet), offset_surface 0.3 toward a point (the side checked by a
  ray: 0.3 mm above it along the vertical at its ridge), the split disc deleted with a patch (delete_face, the box
  keeps its volume 24000 mm3).
The report is <output>/report.json.
"""
import json
import math

from live_common import expert, run  # noqa: E402

SCRIPT = r"""import json, math
from solidworks_mcp.automation.com_utils import com_get, typed
out = {}
automation.create_new_part()
doc = automation.app.ActiveDoc
automation.save_document(ARGS['part'])


def keep(answer):
    keys = ('ok', 'reason', 'feature', 'faces_split', 'bodies', 'new_faces', 'rows', 'columns', 'fit', 'sheets',
            'area_mm2', 'missed', 'up_to', 'measured', 'hint', 'offset', 'mode')
    return {k: answer.get(k) for k in keys if k in answer}


def block(name, corners, depth, on='top'):
    outline(name + '_SK', on, [corners])
    return extrude_checked('boss', name + '_SK', end='blind', depth=depth, toward=(0, 1, 0), name=name).get('ok')


out['box'] = block('Box', [(-20, 0, -15), (20, 0, -15), (20, 0, 15), (-20, 0, 15)], 20)
plane('ABOVE', axis='y', value=25)
outline('LENS_SK', 'ABOVE', [[{'circle': [(0, 25, 0), 6]}]])
top = ray_cast([(0, 50, 10)], [0, -1, 0], faces=True)[0]
out['split_faces'] = keep(split_line('LENS', 'LENS_SK', faces=[top]))
disc = ray_cast([(0, 50, 0)], [0, -1, 0], faces=True)[0]['face']
out['disc_area'] = round(area(disc), 4)
outline('CYL_SK', 'top', [[{'circle': [(60, 0, 0), 10]}]])
extrude_checked('boss', 'CYL_SK', end='blind', depth=30, toward=(0, 1, 0), name='Cyl')
plane('BESIDE', axis='z', value=20)
outline('WIN_SK', 'BESIDE', [[(55, 10, 20), (65, 10, 20), (65, 20, 20), (55, 20, 20)]])
out['split_body'] = keep(split_line('WINDOW', 'WIN_SK', body='Cyl'))

outline('ROD_SK', 'front', [[{'circle': [(0, -40, 0), 10]}]])
extrude_checked('boss', 'ROD_SK', end='blind', depth=30, toward=(0, 0, 1), name='Rod')
frame = {'origin': [0, 0, 0], 'u': [1, 0, 0], 'v': [0, 0, 1], 'direction': [0, -1, 0]}
out['skin0'] = keep(skin_from_rays('SKIN0', 'Rod', frame, [-6, 6, 2, 28], 2))
out['skin_offset'] = keep(skin_from_rays('SKIN1', 'Rod', frame, [-6, 6, 2, 28], 2, offset=0.5))
out['skin_miss'] = keep(skin_from_rays('SKIN2', 'Rod', frame, [-12, 6, 2, 28], 2))

block('Mover', [(100, 0, -10), (120, 0, -10), (120, 0, 10), (100, 0, 10)], 10)
plane('TARGET', axis='y', value=17)


def mover_top():
    return ray_cast([(110, 50, 0)], [0, -1, 0], faces=True, bodies=['Mover'])[0]


before = volume('Mover')
out['up_to_plane'] = keep(move_face('LIFT', [mover_top()], up_to='TARGET'))
out['up_to_plane_delta'] = round(volume('Mover') - before, 4)
suppress('LIFT')
plane('P19', axis='y', value=19)
outline('LID_SK', 'P19', [[(95, 19, -15), (125, 19, -15), (125, 19, 15), (95, 19, 15)]])
planar_surface('Lid', outline='LID_SK')
before = volume('Mover')
out['up_to_sheet'] = keep(move_face('LIFT2', [mover_top()], up_to='Lid', offset=2))
out['up_to_sheet_delta'] = round(volume('Mover') - before, 4)
suppress('LIFT2')
plane('TILT', origin=(100, 17, 0), normal=(-0.2, 1, 0))
before = volume('Mover')
out['up_to_tilt'] = keep(move_face('LIFT3', [mover_top()], up_to='TILT'))
out['up_to_tilt_delta'] = round(volume('Mover') - before, 4)

# The plan's acceptance of F3: a skin through five curves, an offset of 0.3 with its side, a patched face.
for i in range(5):
    curve(f'K{i}', [(-20, 100 + 2 * math.sin(i), 40 + 5 * i), (0, 106, 40 + 5 * i), (20, 100, 40 + 5 * i)], hide=True)
out['skin5'] = keep(skin('Skin5', [f'K{i}' for i in range(5)]))
out['offset'] = keep(offset_surface('Skin5Up', 'Skin5', 0.3, toward=(0, 150, 50)))
probe = [0, 150, 50]
on_skin = ray_cast([probe], [0, -1, 0], kind='sheet', bodies=['Skin5'])[0]
on_offset = ray_cast([probe], [0, -1, 0], kind='sheet', bodies=['Skin5Up'])[0]
out['offset_gap'] = round(on_skin['distance'] - on_offset['distance'], 4) if on_skin and on_offset else None
before = volume('Box')
disc = ray_cast([(0, 50, 0)], [0, -1, 0], faces=True, bodies=['Box'])[0]['face']
out['patch'] = keep(delete_face([disc], mode='patch'))
out['box_after_patch'] = round(volume('Box'), 4)
out['box_faces'] = int(typed(body('Box'), 'IBody2').GetFaceCount())
automation.save_document(ARGS['part'])
print(json.dumps(out, default=str))
"""


def close(value, expected, tolerance):
    return value is not None and abs(float(value) - expected) <= tolerance


async def main(output, report, save):
    part = str(output / 'surfaces.SLDPRT')
    result, seconds, text = await expert('execute_python', {'code': SCRIPT, 'args': {'part': part},
                                                            'execution_timeout_sec': 600})
    data = result.get('data') or {}
    report['seconds'] = seconds
    if not result.get('success'):
        report.update(status='FAILED', error=text[:4000])
        return
    facts = json.loads(data['stdout'].strip().splitlines()[-1])
    report['facts'] = facts
    arc = 2 * math.asin(.6) * 10
    checks = {
        'split_top_disc': facts['split_faces'].get('ok') is True and facts['split_faces'].get('new_faces') == 1 and
        close(facts['disc_area'], math.pi * 36, 1e-3),
        'split_cylinder_by_body_both_sides': facts['split_body'].get('ok') is True and
        facts['split_body'].get('bodies') == {'Cyl': {'faces_before': 3, 'faces_after': 5}},
        'skin_on_the_rod': facts['skin0'].get('ok') is True and facts['skin0']['fit']['grid_max_mm'] <= 1e-4 and
        facts['skin0']['fit']['between_max_mm'] <= 0.03 and close(facts['skin0'].get('area_mm2'), arc * 26, 0.5),
        'skin_offset': facts['skin_offset'].get('ok') is True and facts['skin_offset']['fit']['between_max_mm'] <= 0.06
        and close(facts['skin_offset'].get('area_mm2'), arc * 1.05 * 26, 1.),
        'skin_rays_missed': facts['skin_miss'].get('reason') == 'SKIN_RAYS_MISSED' and facts['skin_miss'].get('missed'),
        'up_to_plane': facts['up_to_plane'].get('ok') is True and close(facts['up_to_plane_delta'], 2800, 1e-3),
        'up_to_sheet_offset': facts['up_to_sheet'].get('ok') is True and close(facts['up_to_sheet_delta'], 2800, 1e-3),
        'up_to_tilted_plane': facts['up_to_tilt'].get('ok') is True and close(facts['up_to_tilt_delta'], 3600, 1e-3),
        'skin_through_five_curves': facts['skin5'].get('ok') is True and bool(facts['skin5'].get('sheets')),
        'offset_0_3_on_its_side': facts['offset'].get('ok') is True and close(facts['offset_gap'], 0.3, 1e-3),
        'split_disc_patched': facts['patch'].get('ok') is True and close(facts['box_after_patch'], 24000, 1e-3),
    }
    report['checks'] = checks
    report['status'] = 'PASSED' if all(checks.values()) else 'FAILED'
    for name, ok in checks.items():
        print(('ok  ' if ok else 'FAIL'), name, flush=True)
    save()


if __name__ == '__main__':
    run(main, __doc__)
