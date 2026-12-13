"""Live: the F2 helpers on SW2026 (6.46.0rc43).

    python tests/live_build_sketch.py --output D:/.../sketch_a

One part, sketch.SLDPRT, built in <output>:
- plane through three points (0, 10, 0), (10, 10, 0), (0, 20, -10): the plane y + z = 10, hidden with its points
  sketch; an outline on it with a semicircle R5 and a spline through three points in a line (20 x 10 + pi 25 / 2 =
  239.2699 mm2) extruded 4 mm along its normal by extrude_checked: 957.0796 mm3;
- planes offset from Top by +15 and -5 (y 15 and -5) and from the top face of a block (y 20) by 5 (y 25), read back;
- with sketch('UP15', ...) a square 20 x 20 and s.offset(-3) inward: two regions, a frame 400 - 196 = 204 mm2
  extruded 5 mm: 1020 mm3; with sketch('Front', ...) an ellipse 6 x 3 extruded 2 mm: pi 18 x 2 = 113.0973 mm3 (it
  reads 113.1393, 0.04 % more: the face of an ellipse is a spline); an open chain names its two open ends; a point off the plane raises, deletes the sketch, and the name is free again;
- 20 curves in one curves() call, hidden: faster than 40 s, each sketch hidden.
The report is <output>/report.json.
"""
import json
import math

from live_common import expert, run  # noqa: E402

SCRIPT = r"""import json, math, time
from solidworks_mcp.automation.com_utils import com_get, typed
from solidworks_mcp.automation.build_surfaces import _plane_frame
out = {}
automation.create_new_part()
doc = automation.app.ActiveDoc
automation.save_document(ARGS['part'])


def keep(answer):
    keys = ('ok', 'reason', 'feature', 'origin', 'normal', 'flipped', 'hidden', 'regions', 'contours', 'open_ends',
            'entities', 'plane', 'hint')
    return {k: answer.get(k) for k in keys if k in answer}


def visible(name):
    return int(com_get(typed(feature(name), 'IFeature'), 'Visible'))


# 1) A plane through three points and an outline with an arc and a spline on it, extruded along its normal.
out['tilt'] = keep(plane('TILT', points=((0, 10, 0), (10, 10, 0), (0, 20, -10))))
out['tilt_hidden'] = [visible('TILT'), visible('TILT_Points')]
e1, e2 = (1, 0, 0), (0, math.sqrt(.5), -math.sqrt(.5))


def on_tilt(a, b):
    return [0 + a * e1[i] + b * e2[i] + (0, 10, 0)[i] for i in range(3)]


loop = [{'line': [on_tilt(0, 0), on_tilt(20, 0)]},
        {'arc': [on_tilt(20, 0), on_tilt(25, 5), on_tilt(20, 10)]},
        {'spline': [on_tilt(20, 10), on_tilt(10, 10), on_tilt(0, 10)]},
        {'line': [on_tilt(0, 10), on_tilt(0, 0)]}]
out['tilt_outline'] = keep(outline('TILT_SK', 'TILT', [loop]))
normal = (0, math.sqrt(.5), math.sqrt(.5))
out['tilt_boss'] = keep(extrude_checked('boss', 'TILT_SK', end='blind', depth=4, toward=normal, name='Tilted'))
out['tilt_volume'] = round(volume('Tilted'), 4)

# 2) Offset planes from Top and from the top face of a block.
out['up15'] = keep(plane('UP15', base='Top', offset=15))
out['down5'] = keep(plane('DOWN5', base='Top', offset=-5))
outline('BLOCK_SK', 'top', [[(-80, 0, -10), (-60, 0, -10), (-60, 0, 10), (-80, 0, 10)]])
extrude_checked('boss', 'BLOCK_SK', end='blind', depth=20, toward=(0, 1, 0), name='Block')
top = ray_cast([(-70, 50, 0)], [(0, -1, 0)], faces=True)[0]
out['face5'] = keep(plane('FACE5', base=top, offset=5))
out['read_back'] = {name: [round(v, 4) for v in _plane_frame(feature(name))[0]] for name in ('UP15', 'DOWN5', 'FACE5')}
out['offset_hidden'] = [visible(name) for name in ('UP15', 'DOWN5', 'FACE5')]

# 3) Sketches as a context: a square and its inward offset on UP15, an ellipse on Front, an open chain, a failure.
with sketch('UP15', 'FRAME_SK') as s:
    square = s.polyline([(50, 15, -10), (70, 15, -10), (70, 15, 10), (50, 15, 10)], closed=True)
    inner = s.offset(-3)
out['frame_sketch'] = keep(s.result)
out['frame_inner'] = len(inner)
out['frame_boss'] = keep(extrude_checked('boss', 'FRAME_SK', end='blind', depth=5, toward=(0, 1, 0), name='Frame'))
out['frame_volume'] = round(volume('Frame'), 4)
with sketch('Front', 'ELLIPSE_SK') as s:
    s.ellipse((0, 60, 0), (6, 60, 0), (0, 63, 0))
out['ellipse_sketch'] = keep(s.result)
out['ellipse_boss'] = keep(extrude_checked('boss', 'ELLIPSE_SK', end='blind', depth=2, toward=(0, 0, 1),
                                           name='Oval'))
out['ellipse_volume'] = round(volume('Oval'), 4)
with sketch('Top', 'OPEN_SK', hide=True) as s:
    s.polyline([(100, 0, 0), (110, 0, 0), (110, 0, 10)])
    s.centerline((120, 0, -5), (120, 0, 5))
out['open_sketch'] = keep(s.result)
out['open_hidden'] = visible('OPEN_SK')
try:
    with sketch('Top', 'BAD_SK') as s:
        s.line((0, 0, 0), (10, 0, 0))
        s.line((10, 0, 0), (10, 3, 0))
    out['bad'] = 'no error'
except Exception as exc:
    out['bad'] = type(exc).__name__ + ': ' + str(exc)[:120]
out['bad_gone'] = feature('BAD_SK') is None
with sketch('Top', 'BAD_SK') as s:
    s.circle((0, 0, 80), 3)
out['bad_again'] = keep(s.result)

# 4) Twenty curves in one call, hidden.
started = time.perf_counter()
batch = curves({f'C{i:02d}': [(i * 5, 100, 0), (i * 5 + 2, 104, 5), (i * 5, 108, 10)] for i in range(20)}, hide=True)
out['curves_seconds'] = round(time.perf_counter() - started, 2)
out['curves'] = {'ok': batch['ok'], 'made': len(batch['made']), 'failed': list(batch['failed'])}
out['curves_hidden'] = sorted({visible(name) for name in batch['made']})
out['features'] = int(com_get(doc, 'GetFeatureCount'))
automation.save_document(ARGS['part'])
print(json.dumps(out, default=str))
"""


def close(value, expected, tolerance):
    return value is not None and abs(float(value) - expected) <= tolerance


async def main(output, report, save):
    part = str(output / 'sketch.SLDPRT')
    result, seconds, text = await expert('execute_python', {'code': SCRIPT, 'args': {'part': part},
                                                            'execution_timeout_sec': 600})
    data = result.get('data') or {}
    report['seconds'] = seconds
    if not result.get('success'):
        report.update(status='FAILED', error=text[:4000])
        return
    facts = json.loads(data['stdout'].strip().splitlines()[-1])
    report['facts'] = facts
    tilt_area = 200 + math.pi * 25 / 2
    checks = {
        'three_point_plane_hidden': facts['tilt']['ok'] is True and facts['tilt_hidden'] == [1, 1],
        'outline_arc_spline_one_region': facts['tilt_outline'].get('ok') is True and
        facts['tilt_outline'].get('regions') == 1,
        'tilted_extrusion_volume': facts['tilt_boss'].get('ok') is True and
        close(facts['tilt_volume'], tilt_area * 4, 0.01),
        'offset_top_plus_15': facts['up15'].get('ok') is True and facts['read_back']['UP15'] == [0.0, 15.0, 0.0] and
        facts['up15'].get('flipped') is False,
        'offset_top_minus_5': facts['down5'].get('ok') is True and facts['read_back']['DOWN5'] == [0.0, -5.0, 0.0] and
        facts['down5'].get('flipped') is True,
        'offset_face_plus_5': facts['face5'].get('ok') is True and close(facts['read_back']['FACE5'][1], 25, 1e-4),
        'offset_planes_hidden': facts['offset_hidden'] == [1, 1, 1],
        'square_and_inward_offset': facts['frame_sketch'].get('regions') == 2 and facts['frame_inner'] == 4 and
        facts['frame_sketch'].get('open_ends') == [],
        'frame_volume': facts['frame_boss'].get('ok') is True and close(facts['frame_volume'], (400 - 196) * 5, 0.01),
        'ellipse_volume': facts['ellipse_boss'].get('ok') is True and
        close(facts['ellipse_volume'], math.pi * 18 * 2, 0.15),
        'open_chain_ends': sorted(facts['open_sketch'].get('open_ends') or []) == [[100.0, 0.0, 0.0],
                                                                                [110.0, 0.0, 10.0]] and
        facts['open_hidden'] == 1,
        'point_off_plane_raises_and_frees_the_name': 'PROFILE_FRAME_MISMATCH' in facts['bad'] or
        'outside its declared plane' in facts['bad'],
        'failed_sketch_deleted': facts['bad_gone'] is True and facts['bad_again'].get('ok') is True,
        'twenty_curves_fast_and_hidden': facts['curves'] == {'ok': True, 'made': 20, 'failed': []} and
        facts['curves_seconds'] < 40 and facts['curves_hidden'] == [1],
    }
    report['checks'] = checks
    report['status'] = 'PASSED' if all(checks.values()) else 'FAILED'
    for name, ok in checks.items():
        print(('ok  ' if ok else 'FAIL'), name, flush=True)
    save()


if __name__ == '__main__':
    run(main, __doc__)
