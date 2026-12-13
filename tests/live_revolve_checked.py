"""Live: revolve_checked with nested contours and a revolved cut under 360 degrees (6.46.0rc36, the review of
6.46.0rc21) on SW2026.

    python tests/live_revolve_checked.py --output D:/.../revolve_a

One part, revolve.SLDPRT, built in <output>:
- two concentric circles R10 and R5 20 mm from a centerline revolve to the ring only (75 pi x 2 pi x 20 =
  29608.8132 mm3; before the fix Pappus summed the disk too and refused the revolve as VOLUME_OFF_AXIS), and a square
  20 with a square hole 10 at 30 mm to 300 x 2 pi x 30 = 56548.6678 mm3; both name one hole region;
- 10 x 10 profiles revolved 90 degrees as cuts through two blocks 50 mm high: BlockA behind the sketch plane holds
  the probe point turned one way, the thin Slab in front of it does not hold the other one. The cut at y 5..15 goes
  through BlockA and empties its probe point (about_axis checked); the cut at y 30..40, reversed, goes through Slab
  and leaves the point in BlockA where it was (about_axis_skipped; before the fix that cut was refused as OFF_AXIS).
The report is <output>/report.json.
"""
import json
import math

from live_common import expert, run  # noqa: E402

SCRIPT = r"""import json, math
from solidworks_mcp.automation.com_utils import com_get, typed
from solidworks_mcp.automation.shape_native import NativeCompiler
out = {}
automation.create_new_part()
doc = automation.app.ActiveDoc
automation.save_document(ARGS['part'])
ext = typed(doc.Extension, 'IModelDocExtension')
sm = doc.SketchManager
c = NativeCompiler(automation, doc)


def keep(answer):
    keys = ('ok', 'reason', 'feature', 'expected_volume_mm3', 'volume_delta_mm3', 'measured', 'checks', 'hole_regions',
            'result_body', 'problems', 'diagnosis', 'part_changed', 'hint', 'body_rename')
    return {k: answer.get(k) for k in keys if k in answer}


def front_sketch(name, build):
    doc.ClearSelection2(True)
    typed(c.standard_plane('Front'), 'IFeature').Select2(False, 0)
    sm.InsertSketch(True)
    sm.AddToDB = True
    build()
    sm.AddToDB = False
    sm.InsertSketch(True)
    typed(ext.GetLastFeatureAdded(), 'IFeature').Name = name


def ring():
    sm.CreateCircleByRadius(0.300, 0.05, 0, 0.010)
    sm.CreateCircleByRadius(0.300, 0.05, 0, 0.005)
    sm.CreateCenterLine(0.280, 0.030, 0, 0.280, 0.070, 0)
front_sketch('N_RING', ring)
out['ring'] = keep(revolve_checked('boss', 'N_RING', name='Tube'))


def framed():
    for size in (10., 5.):
        x0, x1, y0, y1 = 0.500 - size / 1000., 0.500 + size / 1000., 0.050 - size / 1000., 0.050 + size / 1000.
        sm.CreateLine(x0, y0, 0, x1, y0, 0)
        sm.CreateLine(x1, y0, 0, x1, y1, 0)
        sm.CreateLine(x1, y1, 0, x0, y1, 0)
        sm.CreateLine(x0, y1, 0, x0, y0, 0)
    sm.CreateCenterLine(0.470, 0.030, 0, 0.470, 0.070, 0)
front_sketch('N_FRAME', framed)
out['frame'] = keep(revolve_checked('boss', 'N_FRAME'))
# Two blocks about the Y axis: BlockA behind the Front plane (z -40..0), the thin Slab in front of it (z 0..5).
outline('A_SK', 'top', [[(0, 0, -40), (40, 0, -40), (40, 0, 0), (0, 0, 0)]])
extrude_checked('boss', 'A_SK', end='blind', depth=50, toward=(0, 1, 0), name='BlockA')
outline('S_SK', 'top', [[(0, 0, 0), (40, 0, 0), (40, 0, 5), (0, 0, 5)]])
extrude_checked('boss', 'S_SK', end='blind', depth=50, toward=(0, 1, 0), name='Slab')


def profile(y0):
    def build():
        a, b = y0 / 1000., (y0 + 10) / 1000.
        sm.CreateLine(0.020, a, 0, 0.030, a, 0)
        sm.CreateLine(0.030, a, 0, 0.030, b, 0)
        sm.CreateLine(0.030, b, 0, 0.020, b, 0)
        sm.CreateLine(0.020, b, 0, 0.020, a, 0)
        sm.CreateCenterLine(0, 0, 0, 0, 0.050, 0)
    return build
front_sketch('P_ONE', profile(5))
out['cut_one'] = keep(revolve_checked('cut', 'P_ONE', angle=90, scope=['BlockA', 'Slab'], name='CutOne'))
front_sketch('P_TWO', profile(30))
out['cut_two'] = keep(revolve_checked('cut', 'P_TWO', angle=90, scope=['BlockA', 'Slab'], reverse=True, name='CutTwo'))
out['bodies'] = sorted(str(com_get(b, 'Name')) for b in automation._get_solid_bodies(doc) or [])
automation.save_document(ARGS['part'])
print(json.dumps(out, default=str))
"""


def ok(report, label, condition, detail=None):
    report.setdefault('checks', {})[label] = bool(condition)
    if not condition:
        report.setdefault('failed', []).append({'check': label, 'detail': detail})


async def main(output, report, save):
    part = str(output / 'revolve.SLDPRT')
    result, seconds, text = await expert('execute_python', {'code': SCRIPT, 'args': {'part': part}}, True)
    report['seconds'] = seconds
    assert result.get('success'), text[:3000]
    out = json.loads((result.get('data') or {}).get('stdout', '').strip().splitlines()[-1])
    report['result'] = out
    tube, frame = out['ring'], out['frame']
    ring_volume = 75 * math.pi * 2 * math.pi * 20
    ok(report, 'ring_is_the_ring', tube['ok'] and abs(tube['volume_delta_mm3'] - ring_volume) < 0.05 and
       abs(tube['expected_volume_mm3'] - ring_volume) < ring_volume * 0.01 and tube.get('hole_regions') == 1 and
       tube.get('result_body') == 'Tube', tube)
    frame_volume = 300 * 2 * math.pi * 30
    ok(report, 'frame_with_hole', frame['ok'] and abs(frame['volume_delta_mm3'] - frame_volume) < 0.05 and
       frame.get('hole_regions') == 1, frame)
    cuts = [out['cut_one'], out['cut_two']]
    ok(report, 'both_cuts_pass', all(cut['ok'] for cut in cuts), cuts)
    checked = [cut for cut in cuts if 'about_axis' in (cut.get('checks') or [])]
    skipped = [cut for cut in cuts if 'side' in ((cut.get('measured') or {}).get('about_axis_skipped') or '')]
    ok(report, 'one_way_checked_one_way_skipped', len(checked) == 1 and len(skipped) == 1,
       [(cut.get('feature'), cut.get('checks'), (cut.get('measured') or {}).get('about_axis_skipped')) for cut in cuts])
    ok(report, 'names_kept', {'BlockA', 'Slab', 'Tube'} <= set(out['bodies']), out['bodies'])
    report['status'] = 'PASSED' if not report.get('failed') else 'FAILED'
    save()


if __name__ == '__main__':
    run(main, __doc__)
