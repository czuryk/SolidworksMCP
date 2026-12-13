"""Live: extrude_checked on SW2026.

A box X, Z -20..20, Y 0..20 (body BOX, the default name its feature gives it) and a plane 25 mm above
the Top plane with four sketches on it. The first cut renames a body without a name of its own after
itself; extrude_checked gives the scope body its name BOX back (through a temporary name of its own,
because SolidWorks refuses an earlier default name of the body directly), and BOX stays after the
other cuts and the renames of their features.
1. a drafted pocket: a 20 mm square cut 15 mm down from the plane, the walls
   drafted 25 degrees so that the pocket narrows toward its floor. Found in at most 2 attempts, the floor at
   Y = 10, the opening at the top face 2 * h * tan 25 wider than at the floor (h = 10, within 0.05 mm);
2. a post up to the box without a direction: the first variant runs away from the box and is rejected, the
   second reaches the box; the sketch survives the deleted variant;
3. a slot 3 mm deep, offset from the top face: the side of the offset is found by the floor probe;
4. a round hole toward the box: whether the predicted direction holds for a profile of arcs.

    python tests/live_extrude_checked.py --output D:\\...\\extrude.SLDPRT --report D:\\...\\report.json
"""
import argparse
import json
import logging
import math
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from solidworks_mcp import server  # noqa: E402
from solidworks_mcp.automation import SolidWorksAutomation  # noqa: E402
from solidworks_mcp.automation import script_helpers as helpers  # noqa: E402
from solidworks_mcp.automation.com_utils import com_get, resolve_solidworks_constant, standard_plane_features  # noqa: E402
from solidworks_mcp.automation.com_utils import typed  # noqa: E402
from solidworks_mcp.automation.extrude_checked import extrude_checked  # noqa: E402
from solidworks_mcp.automation.session_lease import SessionLease  # noqa: E402
from tests.live_tree_part import close_active, ok, sketch  # noqa: E402

TAN25 = math.tan(math.radians(25))
ABOVE = 25.0            # mm, the sketch plane above the Top plane
TOP = 20.0              # mm, the top face of the box


def frustum(top_half, bottom_half, height):
    """Volume of a square frustum from its half widths."""
    a1, a2 = (2 * top_half) ** 2, (2 * bottom_half) ** 2
    return height / 3 * (a1 + a2 + math.sqrt(a1 * a2))


def build(sw, path):
    ok(sw.create_new_part())
    doc = sw.app.ActiveDoc
    planes = standard_plane_features(sw, doc)
    sketch(doc, lambda m: m.CreateCornerRectangle(-.02, -.02, 0, .02, .02, 0), 'BOX_SK', planes['Top'])
    ok(sw.advanced_extrude(sketch_name='BOX_SK', depth=TOP, merge=False, feature_name='BOX', unit='mm'))
    assert helpers.body_names() == ['BOX'], helpers.body_names()
    doc.ClearSelection2(True)
    assert planes['Top'].Select2(False, 0)
    distance = resolve_solidworks_constant('swRefPlaneReferenceConstraint_Distance')
    plane = typed(doc.FeatureManager, 'IFeatureManager').InsertRefPlane(distance, ABOVE / 1000., 0, 0, 0, 0)
    assert plane is not None, 'offset plane failed'
    plane.Name = 'ABOVE'
    doc.ClearSelection2(True)
    # On a plane parallel to Top, sketch x is model X and sketch y is model -Z.
    sketch(doc, lambda m: m.CreateCornerRectangle(-.01, -.01, 0, .01, .01, 0), 'SK_POCKET', plane)
    origin = helpers.sketch_to_model('SK_POCKET', [0, 0, 0])
    assert abs(origin[1] - ABOVE) < 1e-6, f'the plane is not 25 mm above the Top plane: {origin}'
    sketch(doc, lambda m: m.CreateCircleByRadius(.015, -.015, 0, .003), 'SK_POST', plane)
    sketch(doc, lambda m: m.CreateCornerRectangle(-.018, -.005, 0, -.014, .005, 0), 'SK_SLOT', plane)
    sketch(doc, lambda m: m.CreateCircleByRadius(-.010, .010, 0, .002), 'SK_HOLE', plane)
    ok(sw.save_document(str(path)))
    return sw.app.ActiveDoc


def attempts(answer):
    return [{key: item.get(key) for key in ('flags', 'ok', 'reason', 'measured', 'elapsed_sec') if key in item}
            for item in answer['attempts']]


def pocket():
    top_half, bottom_half = 10 - (ABOVE - TOP) * TAN25, 10 - (ABOVE - 10) * TAN25
    volume = frustum(top_half, bottom_half, TOP - 10)
    answer = extrude_checked('cut', 'SK_POCKET', end='blind', depth=ABOVE - 10, toward=[0, -1, 0],
                             draft={'angle': 25, 'outward': False}, scope=['BOX'], name='POCKET',
                             expect={'probes': [{'origin': [0, 40, 0], 'direction': [0, -1, 0], 'hit_mm': 30}],
                                     'volume_delta': [-volume * 1.005, -volume * 0.995], 'bodies': 1})
    assert answer['ok'], answer

    def half_width(y):
        hits = helpers.ray_cast([[0, y, 0], [0, y, 0]], [[1, 0, 0], [-1, 0, 0]], bodies=['BOX'])
        return (hits[0]['distance'] + hits[1]['distance']) / 2

    # The walls at two heights inside the pocket, extended to the top face and the floor (they are planes).
    y1, y2 = TOP - 0.1, 10.1
    h1, h2 = half_width(y1), half_width(y2)
    slope = (h1 - h2) / (y1 - y2)
    top, bottom = 2 * (h1 + slope * (TOP - y1)), 2 * (h2 + slope * (10 - y2))
    floor = helpers.ray_cast([0, 40, 0], [0, -1, 0])[0]['point'][1]
    report = {'tried': answer['tried'], 'flags': answer['flags'], 'prediction': answer['prediction'],
              'attempts': attempts(answer), 'scope_names': answer.get('scope_names'),
              'expected_volume_mm3': round(volume, 3), 'volume_delta_mm3': answer['volume_delta_mm3'],
              'floor_y_mm': floor, 'width_top_mm': round(top, 4), 'width_bottom_mm': round(bottom, 4),
              'width_difference_mm': round(top - bottom, 4),
              'expected_difference_mm': round(2 * (TOP - 10) * TAN25, 4), 'elapsed_sec': answer['elapsed_sec']}
    assert answer['tried'] <= 2, report
    assert abs(floor - 10) < 0.01, report
    assert abs((top - bottom) - 2 * (TOP - 10) * TAN25) <= 0.05, report
    # The cut renamed the default-named body after itself; its name came back through a name of its own.
    restored = answer.get('scope_names') or []
    assert helpers.body_names() == ['BOX'] and restored and not restored[0]['refused'] and restored[0].get('via'), \
        report
    return report


def post():
    volume = math.pi * 3 ** 2 * (ABOVE - TOP)
    answer = extrude_checked('boss', 'SK_POST', end={'type': 'up_to_body', 'body': 'BOX'}, name='POST',
                             expect={'probes': [{'origin': [15, 40, 15], 'direction': [0, -1, 0], 'hit_mm': 15}],
                                     'volume_delta': [volume * 0.995, volume * 1.005], 'bodies': 2})
    report = {'tried': answer['tried'], 'flags': answer.get('flags'), 'attempts': attempts(answer),
              'expected_volume_mm3': round(volume, 3), 'volume_delta_mm3': answer.get('volume_delta_mm3'),
              'bodies': answer.get('bodies'), 'elapsed_sec': answer.get('elapsed_sec')}
    assert answer['ok'], answer
    # No direction given: Dir=False first, which runs away from the box.
    assert answer['tried'] == 2 and not answer['attempts'][0]['ok'], report
    return report


def slot():
    answer = extrude_checked('cut', 'SK_SLOT', end={'type': 'offset_from_face', 'offset': 3,
                                                    'face_ray': {'origin': [-16, 40, 0], 'direction': [0, -1, 0]}},
                             toward=[0, -1, 0], scope=['BOX'], name='SLOT',
                             expect={'probes': [{'origin': [-16, 40, 0], 'direction': [0, -1, 0], 'hit_mm': 23}],
                                     'volume_delta': [-120 * 1.005, -120 * 0.995]})
    report = {'tried': answer['tried'], 'flags': answer.get('flags'), 'attempts': attempts(answer),
              'volume_delta_mm3': answer.get('volume_delta_mm3'), 'scope_names': answer.get('scope_names'),
              'elapsed_sec': answer.get('elapsed_sec')}
    assert answer['ok'] and answer['tried'] <= 2, answer
    return report


def hole():
    """A circle cut toward the box: the prediction for a profile of arcs (patterns.md: the cut direction at
    Dir=False was seen to differ between lines-only contours and contours with arcs)."""
    volume = math.pi * 2 ** 2 * (TOP - 15)
    answer = extrude_checked('cut', 'SK_HOLE', end='blind', depth=ABOVE - 15, toward=[0, -1, 0], scope=['BOX'],
                             name='HOLE',
                             expect={'probes': [{'origin': [-10, 40, -10], 'direction': [0, -1, 0], 'hit_mm': 25}],
                                     'volume_delta': [-volume * 1.005, -volume * 0.995]})
    report = {'tried': answer['tried'], 'flags': answer.get('flags'), 'attempts': attempts(answer),
              'prediction': answer['prediction'], 'expected_volume_mm3': round(volume, 3),
              'volume_delta_mm3': answer.get('volume_delta_mm3'), 'elapsed_sec': answer.get('elapsed_sec')}
    assert answer['ok'] and answer['tried'] <= 2, answer
    return report


def acceptance(path):
    sw = SolidWorksAutomation()
    assert sw.connect()['success']
    server.sw_automation = sw
    started = time.perf_counter()
    build(sw, path)
    report = {'build_sec': round(time.perf_counter() - started, 1)}
    report['pocket'] = pocket()
    report['post'] = post()
    report['slot'] = slot()
    report['hole'] = hole()
    report['bodies'] = helpers.body_names()
    assert sorted(report['bodies']) == ['BOX', 'POST'], report['bodies']
    report['features'] = [str(com_get(item, 'Name')) for item in sw._walk_features(sw.app.ActiveDoc)][-12:]
    close_active(sw)
    report['status'] = 'EXTRUDE_CHECKED_PASS'
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--output', required=True, help='New .SLDPRT path for the test part')
    parser.add_argument('--report', required=True, help='JSON report path')
    args = parser.parse_args()
    output = Path(args.output).resolve()
    if output.exists():
        raise SystemExit(f'{output} exists; pass a new path')
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(message)s')
    with SessionLease():
        result = acceptance(output)
    Path(args.report).write_text(json.dumps(result, indent=2, default=str), encoding='utf-8')
    print(json.dumps(result, indent=2, default=str))
