"""Live: a composite curve as a sweep path (6.46.0rc47)
on SW2026.

    python tests/live_composite_sweep.py --output D:/.../composite_a

One part, composite.SLDPRT, built in <output>:
- composite_curve from two sketches (a line 20 mm, then an arc R10 a quarter turn: 20 + 5 pi = 35.708 mm), from the
  two segments of one sketch, and from two edges of a box (40 mm), all on mark 1; of two sketches that do not meet
  SolidWorks kept one without an error: the curve is shorter than its pieces, PIECES_DROPPED deletes it;
- sweep_checked along each curve with a round profile of 2 mm builds a tube of pi x length (112.1799 mm3 along the
  line and arc, 125.6637 mm3 along the edges) and checks that the path runs inside it: before this release the path
  of a curve feature was sampled with ICurve.Evaluate2 of the edge curves, which ran past the ends of lines, and
  these sweeps were deleted again as OFF_PATH.
The report is <output>/report.json.
"""
import json
import math

from live_common import expert, run  # noqa: E402

SCRIPT = r"""import json
from solidworks_mcp.automation.com_utils import com_get, typed
from solidworks_mcp.automation.feature_health import native
from solidworks_mcp.automation.shape_native import NativeCompiler
out = {}
automation.create_new_part()
doc = automation.app.ActiveDoc
automation.save_document(ARGS['part'])
c = NativeCompiler(automation, doc)
sm = doc.SketchManager


def keep(answer):
    keys = ('ok', 'reason', 'feature', 'pieces', 'segments', 'length_mm', 'hint', 'expected_volume_mm3', 'measured',
            'problems', 'selection', 'path_length_mm', 'result_body', 'pieces_length_mm', 'part_changed')
    return {k: answer.get(k) for k in keys if k in answer}


def front_sketch(name, build):
    doc.ClearSelection2(True)
    typed(c.standard_plane('Front'), 'IFeature').Select2(False, 0)
    sm.InsertSketch(True)
    sm.AddToDB = True
    build()
    sm.AddToDB = False
    sm.InsertSketch(True)
    typed(last_feature(), 'IFeature').Name = name


front_sketch('P_LINE', lambda: sm.CreateLine(0, 0, 0, .02, 0, 0))
front_sketch('P_ARC', lambda: sm.CreateArc(.02, .01, 0, .02, 0, 0, .03, .01, 0, 1))
out['two_sketches'] = keep(composite_curve('CC_SKETCHES', ['P_LINE', 'P_ARC']))


def one_sketch():
    sm.CreateLine(0, .04, 0, .02, .04, 0)
    sm.CreateArc(.02, .05, 0, .02, .04, 0, .03, .05, 0, 1)


front_sketch('P_ONE', one_sketch)
segments = list(typed(native(feature('P_ONE'), 'IFeature').GetSpecificFeature2(), 'ISketch').GetSketchSegments())
out['segments'] = keep(composite_curve('CC_SEGMENTS', segments))
outline('BOX_SK', 'top', [[(100, 0, -10), (120, 0, -10), (120, 0, 10), (100, 0, 10)]])
extrude_checked('boss', 'BOX_SK', end='blind', depth=10, toward=(0, 1, 0), name='Box')
out['edges'] = keep(composite_curve('CC_EDGES', [edges('Box', near=(110, 10, 10))[0],
                                                  edges('Box', near=(120, 10, 0))[0]]))
front_sketch('P_FAR', lambda: sm.CreateLine(.06, 0, 0, .07, 0, 0))
out['apart'] = keep(composite_curve('CC_APART', ['P_LINE', 'P_FAR']))
out['tubes'] = {}
for label in ('CC_SKETCHES', 'CC_SEGMENTS', 'CC_EDGES'):
    out['tubes'][label] = keep(sweep_checked('boss', label, diameter=2, name='T_' + label))
automation.save_document(ARGS['part'])
print(json.dumps(out, default=str))
"""


def close(value, expected, tolerance):
    return value is not None and abs(float(value) - expected) <= tolerance


async def main(output, report, save):
    part = str(output / 'composite.SLDPRT')
    result, seconds, text = await expert('execute_python', {'code': SCRIPT, 'args': {'part': part},
                                                            'execution_timeout_sec': 600})
    data = result.get('data') or {}
    report['seconds'] = seconds
    if not result.get('success'):
        report.update(status='FAILED', error=text[:4000])
        return
    facts = json.loads(data['stdout'].strip().splitlines()[-1])
    report['facts'] = facts
    arc_path = 20 + 5 * math.pi
    tubes = facts['tubes']

    def tube(label, length):
        item = tubes.get(label) or {}
        delta = (item.get('measured') or {}).get('volume_delta_mm3')
        return item.get('ok') is True and close(delta, math.pi * length, math.pi * length * 0.01)
    checks = {
        'curve_from_two_sketches': facts['two_sketches'].get('ok') is True and
        close(facts['two_sketches'].get('length_mm'), arc_path, 1e-3) and facts['two_sketches'].get('segments') == 2,
        'curve_from_segments': facts['segments'].get('ok') is True and close(facts['segments'].get('length_mm'),
                                                                             arc_path, 1e-3),
        'curve_from_edges': facts['edges'].get('ok') is True and close(facts['edges'].get('length_mm'), 40, 1e-3),
        'pieces_apart_refused': facts['apart'].get('reason') in ('PIECES_DROPPED', 'NO_FEATURE') and
        facts['apart'].get('part_changed') is False,
        'tube_along_sketches': tube('CC_SKETCHES', arc_path),
        'tube_along_segments': tube('CC_SEGMENTS', arc_path),
        'tube_along_edges': tube('CC_EDGES', 40),
    }
    report['checks'] = checks
    report['status'] = 'PASSED' if all(checks.values()) else 'FAILED'
    for name, ok in checks.items():
        print(('ok  ' if ok else 'FAIL'), name, flush=True)
    save()


if __name__ == '__main__':
    run(main, __doc__)
