"""Live: extrude end conditions reach SolidWorks with their swconst values (6.35 fix).

Until 6.35 SwEndConditions was shifted by one from ThroughNext on: "up to surface" went to
SolidWorks as "offset from surface" and "offset from surface" as "up to body"; the legacy
cut_extrude sent "through all, both directions" as "through next". The test cuts circles of
radius 2 mm into a 20 mm cube from the Top plane (Y = 0) and checks the removed volumes.
Every combination of direction_flip and offset_reverse is tried for the offset cut, so the
docstrings of advanced_cut can name the one that keeps the side of the reference face.

    python tests/live_end_conditions.py --output D:\\...\\end_conditions.SLDPRT --report D:\\...\\report.json
"""
import argparse
import json
import logging
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from solidworks_mcp.automation import SolidWorksAutomation  # noqa: E402
from solidworks_mcp.automation.com_utils import standard_plane_features  # noqa: E402
from solidworks_mcp.automation.session_lease import SessionLease  # noqa: E402

CUBE = "model.prism('Box', [(-10, -10), (10, -10), (10, 10), (-10, 10)], 20)"
R = 2.0
AREA = math.pi * R * R
TOP_FACE_RAY = {'origin': [8, 30, 8], 'direction': [0, -1, 0]}


def volume(sw):
    # A cut without scope renames the body after itself (Cut-Extrude1): sum every solid body.
    answer = sw.body_volume(unit='mm')
    assert answer['success'], answer
    return sum(item['volume_exact'] for item in answer['data']['bodies'])


def circle(sw, x, z, radius=R, plane='Top'):
    """A closed sketch with one circle; raw COM, without the working-view checks of draw_circle."""
    doc = sw.app.ActiveDoc
    feature = standard_plane_features(sw, doc)[plane]
    doc.ClearSelection2(True)
    assert feature.Select2(False, 0)
    manager = doc.SketchManager
    manager.InsertSketch(True)
    manager.AddToDB = True
    try:
        # On the Top plane sketch x is model X and sketch y is model -Z.
        entity = manager.CreateCircleByRadius(x / 1000., -z / 1000., 0., radius / 1000.)
    finally:
        manager.AddToDB = False
    assert entity is not None
    manager.InsertSketch(True)
    doc.ClearSelection2(True)


def removed(sw, before, cut):
    answer = cut()
    after = volume(sw) if answer.get('success') else before
    return answer, round(before - after, 3)


def acceptance(path):
    sw = SolidWorksAutomation()
    created = sw.execute_model_code(CUBE, mode='create', output_path=str(path), observe=False)
    assert created['success'], created
    report, start = {}, volume(sw)
    assert abs(start - 8000) < 0.5, start

    circle(sw, -5, -5)
    answer, cut = removed(sw, volume(sw), lambda: sw.advanced_cut(end_condition='blind', depth=4, unit='mm'))
    report['blind_4mm'] = {'success': answer['success'], 'removed_mm3': cut, 'expected_mm3': round(AREA * 4, 3)}

    circle(sw, 5, -5)
    answer, cut = removed(sw, volume(sw), lambda: sw.advanced_cut(
        end_condition='up_to_surface', ref_face_ray=TOP_FACE_RAY, unit='mm'))
    report['up_to_surface'] = {'success': answer['success'], 'removed_mm3': cut,
                               'expected_mm3': round(AREA * 10, 3), 'message': answer.get('message', '')[:200]}

    # Offset 3 mm below the top face: the cut runs from Y = 0 to Y = 7.
    combos = []
    for flip in (False, True):
        for reverse in (False, True):
            circle(sw, -5, 5)
            before = volume(sw)
            answer = sw.advanced_cut(end_condition='offset_from_surface', depth=3, ref_face_ray=TOP_FACE_RAY,
                                     direction_flip=flip, offset_reverse=reverse, unit='mm')
            cut = round(before - volume(sw), 3) if answer.get('success') else None
            combos.append({'direction_flip': flip, 'offset_reverse': reverse, 'success': answer['success'],
                           'removed_mm3': cut, 'message': answer.get('message', '')[:160]})
            name = (answer.get('data') or {}).get('feature_name')
            if answer.get('success') and name:
                assert sw.delete_feature(name, delete_absorbed=True)['success']
    report['offset_from_surface_3mm'] = {'expected_mm3': round(AREA * 7, 3), 'combinations': combos}

    circle(sw, 5, 5)
    answer, cut = removed(sw, volume(sw), lambda: sw.cut_extrude(through_all=True, both_directions=True, unit='mm'))
    report['legacy_through_all_both'] = {'success': answer['success'], 'removed_mm3': cut,
                                         'expected_mm3': round(AREA * 20, 3), 'message': answer.get('message', '')[:200]}

    def close(item, expected):
        return item.get('removed_mm3') is not None and abs(item['removed_mm3'] - expected) <= .01 * expected

    report['passed'] = {
        'blind_4mm': close(report['blind_4mm'], AREA * 4),
        'up_to_surface': close(report['up_to_surface'], AREA * 10),
        'offset_from_surface_3mm': any(close(item, AREA * 7) for item in combos),
        'legacy_through_all_both': close(report['legacy_through_all_both'], AREA * 20)}
    report['status'] = 'END_CONDITIONS_PASS' if all(report['passed'].values()) else 'END_CONDITIONS_FAIL'
    doc = sw.app.ActiveDoc
    sw.app.CloseDoc(sw._get_doc_title(doc))
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--output', required=True, help='New .SLDPRT path for the test cube')
    parser.add_argument('--report', required=True, help='JSON report path')
    args = parser.parse_args()
    output = Path(args.output).resolve()
    if output.exists():
        raise SystemExit(f'{output} exists; pass a new path')
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(message)s')
    with SessionLease():
        result = acceptance(output)
    Path(args.report).write_text(json.dumps(result, indent=2), encoding='utf-8')
    print(json.dumps(result, indent=2))
