"""Live: loft_checked (F4 p. 5), sweep_checked along curve features and the own name of a new extruded body
(6.46.0rc31) on SW2026.

    python tests/live_loft_checked.py --output D:/.../loft_a

One part, loft.SLDPRT, built in <output>:
- lofts through profiles on parallel planes: a square 20 to a circle R6 (about 1.0033 of the frustum), a circle R10
  to R5 named Cone (the frustum within 0.01 %, a body of its own name that keeps it through a later cut), three
  sections; a square to the same square turned 45 degrees refused as twisted (VOLUME_OFF_SECTIONS, the part as
  before) and accepted with volume_tolerance=0.15; a scoped loft cut through a block (exactly its frustum, the block
  keeps its name); an open profile refused before anything changes (PROFILE_NOT_CLOSED);
- sweeps with a round profile of 2 mm along a curve through XYZ points and a helix R5, pitch 6, three turns (the
  helix about 3 x hypot(10 pi, 6) x pi mm3);
- extrude_checked(..., name='Blk') gives the new body the name as its own: a cut through it leaves it Blk.
6.46.0rc35 (review fixes): a rectangle 40 x 10 to a square 10 x 10 over 20 mm lofts to 5000 mm3, 1.0714 of the frustum
(accepted: the frustum is a lower bound between dissimilar sections), and a 2D square lofts to a closed square of a 3D
sketch (its contour selected, no estimate).
The report is <output>/report.json.
"""
import json

from live_common import expert, run  # noqa: E402

SCRIPT = r"""import json, math
from solidworks_mcp.automation.com_utils import com_get, typed
out = {}
automation.create_new_part()
doc = automation.app.ActiveDoc
automation.save_document(ARGS['part'])
md = typed(doc, 'IModelDoc2')
ext = typed(doc.Extension, 'IModelDocExtension')


def vols():
    return {str(com_get(b, 'Name')): round(float(typed(b, 'IBody2').GetMassProperties(1.0)[3]) * 1e9, 4)
            for b in automation._get_solid_bodies(doc) or []}


def keep(answer):
    keys = ('ok', 'reason', 'feature', 'expected_volume_mm3', 'volume_delta_mm3', 'measured', 'checks',
            'result_body', 'problems', 'diagnosis', 'estimate_skipped', 'part_changed', 'path_length_mm', 'selection',
            'scope_names', 'body_rename')
    return {k: answer.get(k) for k in keys if k in answer}


plane('P0', axis='y', value=0)
plane('P20', axis='y', value=20)
plane('P40', axis='y', value=40)
outline('A_SQ', 'P0', [[(-10, 0, -10), (10, 0, -10), (10, 0, 10), (-10, 0, 10)]])
outline('A_CI', 'P20', [[{'circle': [(0, 20, 0), 6]}]])
out['square_circle'] = keep(loft_checked('boss', ['A_SQ', 'A_CI']))
outline('B_C1', 'P0', [[{'circle': [(60, 0, 0), 10]}]])
outline('B_C2', 'P20', [[{'circle': [(60, 20, 0), 5]}]])
out['cone'] = keep(loft_checked('boss', ['B_C1', 'B_C2'], name='Cone'))
outline('B_CUT', 'P20', [[(58, 20, -2), (62, 20, -2), (62, 20, 2), (58, 20, 2)]])
out['cone_cut'] = keep(extrude_checked('cut', 'B_CUT', end='blind', depth=3, toward=(0, -1, 0), scope=['Cone']))
out['after_cone_cut'] = sorted(vols())
outline('C_S1', 'P0', [[(110, 0, -10), (130, 0, -10), (130, 0, 10), (110, 0, 10)]])
r = 10 * math.sqrt(2)
outline('C_S2', 'P20', [[(120 + r, 20, 0), (120, 20, r), (120 - r, 20, 0), (120, 20, -r)]])
before = vols()
out['twisted'] = keep(loft_checked('boss', ['C_S1', 'C_S2']))
out['twisted_unchanged'] = vols() == before
out['twisted_accepted'] = keep(loft_checked('boss', ['C_S1', 'C_S2'], volume_tolerance=0.15, name='Twist'))
outline('D_S1', 'P0', [[(170, 0, -10), (190, 0, -10), (190, 0, 10), (170, 0, 10)]])
outline('D_C', 'P20', [[{'circle': [(180, 20, 0), 8]}]])
outline('D_S3', 'P40', [[(175, 40, -5), (185, 40, -5), (185, 40, 5), (175, 40, 5)]])
out['three'] = keep(loft_checked('boss', ['D_S1', 'D_C', 'D_S3']))
outline('E_BLK', 'P0', [[(230, 0, -15), (270, 0, -15), (270, 0, 15), (230, 0, 15)]])
out['block'] = keep(extrude_checked('boss', 'E_BLK', end='blind', depth=30, toward=(0, 1, 0), name='EBlock'))
outline('E_C1', 'P0', [[{'circle': [(250, 0, 0), 8]}]])
outline('E_C2', 'P20', [[{'circle': [(250, 20, 0), 4]}]])
out['cut'] = keep(loft_checked('cut', ['E_C1', 'E_C2'], scope=['EBlock']))
# An open profile: one line on P20.
from solidworks_mcp.automation.shape_native import NativeCompiler
c = NativeCompiler(automation, doc)
doc.ClearSelection2(True)
typed(feature('P20'), 'IFeature').Select2(False, 0)
sm = doc.SketchManager
sm.InsertSketch(True)
sm.AddToDB = True
sm.CreateLine(300 / 1000., 20 / 1000., 0, 310 / 1000., 20 / 1000., 0)
sm.AddToDB = False
sm.InsertSketch(True)
typed(ext.GetLastFeatureAdded(), 'IFeature').Name = 'F_OPEN'
outline('F_SQ', 'P0', [[(300, 0, -5), (310, 0, -5), (310, 0, 5), (300, 0, 5)]])
before = vols()
out['open'] = keep(loft_checked('boss', ['F_SQ', 'F_OPEN']))
out['open_unchanged'] = vols() == before
# 6.46.0rc35: a loft between dissimilar sections is larger than the frustum (5000 mm3 against 4666.7).
outline('H_RECT', 'P0', [[(680, 0, -5), (720, 0, -5), (720, 0, 5), (680, 0, 5)]])
outline('H_SQ', 'P20', [[(695, 20, -5), (705, 20, -5), (705, 20, 5), (695, 20, 5)]])
out['dissimilar'] = keep(loft_checked('boss', ['H_RECT', 'H_SQ'], name='Wedge'))
# A profile of a 3D sketch: its one closed contour.
doc.ClearSelection2(True)
sm.Insert3DSketch(True)
sm.AddToDB = True
corners = [(795, 20, -5), (805, 20, -5), (805, 20, 5), (795, 20, 5)]
for a, b in zip(corners, corners[1:] + corners[:1]):
    sm.CreateLine(*(v / 1000. for v in a), *(v / 1000. for v in b))
sm.AddToDB = False
sm.Insert3DSketch(True)
typed(ext.GetLastFeatureAdded(), 'IFeature').Name = 'I_3D'
outline('I_SQ', 'P0', [[(790, 0, -10), (810, 0, -10), (810, 0, 10), (790, 0, 10)]])
out['three_d'] = keep(loft_checked('boss', ['I_SQ', 'I_3D']))
# Sweeps along curve features: a curve through XYZ points and a helix on a circle R5 of a Top sketch.
md.InsertCurveFileBegin()
for x, y, z in [(400, 0, 0), (410, 5, 0), (420, 5, 10), (430, 0, 10)]:
    md.InsertCurveFilePoint(x / 1000., y / 1000., z / 1000.)
md.InsertCurveFileEnd()
typed(ext.GetLastFeatureAdded(), 'IFeature').Name = 'XYZ'
out['sweep_xyz'] = keep(sweep_checked('boss', 'XYZ', diameter=2, name='XyzTube'))
doc.ClearSelection2(True)
typed(c.standard_plane('Top'), 'IFeature').Select2(False, 0)
sm.InsertSketch(True)
sm.AddToDB = True
sm.CreateCircleByRadius(500 / 1000., 0, 0, 5 / 1000.)
sm.AddToDB = False
sm.InsertSketch(True)
circle = typed(ext.GetLastFeatureAdded(), 'IFeature')
doc.ClearSelection2(True)
circle.Select2(False, 0)
md.InsertHelix(False, False, False, False, 0, 0.0, 6 / 1000., 3.0, 0.0, 0.0)
typed(ext.GetLastFeatureAdded(), 'IFeature').Name = 'Coil'
out['sweep_helix'] = keep(sweep_checked('boss', 'Coil', diameter=2, name='Spring'))
out['helix_expected'] = round(3 * math.hypot(10 * math.pi, 6) * math.pi, 4)
# The own name of a new extruded body.
outline('G_SQ', 'top', [[(600, 0, -5), (610, 0, -5), (610, 0, 5), (600, 0, 5)]])
out['blk'] = keep(extrude_checked('boss', 'G_SQ', end='blind', depth=10, toward=(0, 1, 0), name='Blk'))
plane('P10', axis='y', value=10)
outline('G_CUT', 'P10', [[(603, 10, -2), (607, 10, -2), (607, 10, 2), (603, 10, 2)]])
out['blk_cut'] = keep(extrude_checked('cut', 'G_CUT', end='blind', depth=4, toward=(0, -1, 0), scope=['Blk']))
out['bodies'] = vols()
automation.save_document(ARGS['part'])
print(json.dumps(out, default=str))
"""


def ok(report, label, condition, detail=None):
    report.setdefault('checks', {})[label] = bool(condition)
    if not condition:
        report.setdefault('failed', []).append({'check': label, 'detail': detail})


async def main(output, report, save):
    part = str(output / 'loft.SLDPRT')
    result, seconds, text = await expert('execute_python', {'code': SCRIPT, 'args': {'part': part}}, True)
    report['seconds'] = seconds
    assert result.get('success'), text[:3000]
    out = json.loads((result.get('data') or {}).get('stdout', '').strip().splitlines()[-1])
    report['result'] = out
    sq, cone = out['square_circle'], out['cone']
    ok(report, 'square_circle', sq['ok'] and abs(sq['measured']['ratio'] - 1.0033) < 0.003, sq)
    ok(report, 'cone_frustum', cone['ok'] and abs(cone['measured']['ratio'] - 1.) < 0.001 and
       cone.get('result_body') == 'Cone', cone)
    ok(report, 'cone_keeps_its_name', out['cone_cut']['ok'] and 'Cone' in out['after_cone_cut'], out['after_cone_cut'])
    ok(report, 'twisted_refused', out['twisted'].get('reason') == 'VOLUME_OFF_SECTIONS' and out['twisted_unchanged'],
       out['twisted'])
    ok(report, 'twisted_accepted', out['twisted_accepted']['ok'], out['twisted_accepted'])
    ok(report, 'three_sections', out['three']['ok'] and abs(out['three']['measured']['ratio'] - 0.9913) < 0.01,
       out['three'])
    cut = out['cut']
    ok(report, 'scoped_cut', cut['ok'] and abs(cut['volume_delta_mm3'] + 2345.6776) < 0.05 and
       'EBlock' in out['bodies'], cut)
    ok(report, 'open_profile', out['open'].get('reason') == 'PROFILE_NOT_CLOSED' and out['open_unchanged'], out['open'])
    wedge = out['dissimilar']
    ok(report, 'dissimilar_sections', wedge['ok'] and abs(wedge['measured']['ratio'] - 1.0714) < 0.001 and
       wedge.get('result_body') == 'Wedge' and 'body_rename' not in wedge, wedge)
    three_d = out['three_d']
    ok(report, 'three_d_profile', three_d['ok'] and abs(three_d['volume_delta_mm3'] - 4666.6667) < 0.01 and
       '3D' in (three_d.get('estimate_skipped') or ''), three_d)
    xyz = out['sweep_xyz']
    ok(report, 'sweep_xyz_curve', xyz['ok'] and xyz.get('selection') == 'curve_feature' and
       xyz.get('result_body') == 'XyzTube', xyz)
    helix = out['sweep_helix']
    ok(report, 'sweep_helix', helix['ok'] and abs(helix['volume_delta_mm3'] - out['helix_expected']) <
       out['helix_expected'] * 0.01, helix)
    ok(report, 'extrude_own_name', out['blk'].get('result_body') == 'Blk' and out['blk_cut']['ok'] and
       'Blk' in out['bodies'], {'blk': out['blk'], 'bodies': out['bodies']})
    report['status'] = 'PASSED' if not report.get('failed') else 'FAILED'
    save()


if __name__ == '__main__':
    run(main, __doc__)
