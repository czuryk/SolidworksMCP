"""Live: the execute_python helpers of C1, C2 and C4 and the script plumbing of B1/B2 on SW2026.

A part with a cube (X, Z -10..10, Y 0..20), a separate cylinder R5 (axis Z at x=30, y=10, z 0..10), a
pin R3 through the cube (axis Z at x=5, y=10, z 0..30), a plane through three 3D sketch points
(inclined 45 degrees about X) and a sketch on it with a spline through five points. Checks:
- C1: select() marks the 3D points for the plane; spline_points_mm and sketch_points_mm lie on the
  inclined plane and keep the distances of the sketch points (after the sketch is closed);
  feature_data gives IExtrudeFeatureData2; error_code; modify_definition changes a depth.
- C4: ray_cast points and normals on the cube and the cylinder; 10,000 rays timed; height_map;
  probe_rays with normals and stable face ids.
- C2: combine refuses NO_OVERLAP for the separate cylinder before any change, unites the cube and
  the pin, rename_body reports a refused name; the changes block of execute_python.
- B1/B2: execute_python(script_path, args) and a session namespace through _execute_python_fixed.

    python tests/live_script_helpers.py --output D:\\...\\helpers.SLDPRT --report D:\\...\\report.json
"""
import argparse
import json
import logging
import math
import shutil
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from solidworks_mcp import server  # noqa: E402
from solidworks_mcp.automation import SolidWorksAutomation, python_scripts  # noqa: E402
from solidworks_mcp.automation import script_helpers as helpers  # noqa: E402
from solidworks_mcp.automation.com_utils import array_r8, com_get, standard_plane_features, typed  # noqa: E402
from solidworks_mcp.automation.session_lease import SessionLease  # noqa: E402
from tests.live_tree_part import close_active, ok, sketch  # noqa: E402

SPLINE = [(-20, 0), (-10, 8), (0, 3), (10, 9), (20, 2)]       # sketch mm on the inclined plane
POINTS = [(40, 0, 0), (60, 0, 0), (40, 10, 10)]                # model mm: the plane contains X and (0, 1, 1)


def last_feature(doc):
    feature, last = com_get(doc, 'FirstFeature'), None
    while feature is not None:
        last, feature = feature, com_get(feature, 'GetNextFeature', default=None)
    return last


def build(sw, path):
    ok(sw.create_new_part())
    doc = sw.app.ActiveDoc
    planes = standard_plane_features(sw, doc)
    sketch(doc, lambda m: m.CreateCornerRectangle(-.01, -.01, 0, .01, .01, 0), 'CUBE_SK', planes['Top'])
    ok(sw.advanced_extrude(sketch_name='CUBE_SK', depth=20, merge=False, feature_name='CUBE', unit='mm'))
    sketch(doc, lambda m: m.CreateCircleByRadius(.03, .01, 0., .005), 'CYL_SK', planes['Front'])
    ok(sw.advanced_extrude(sketch_name='CYL_SK', depth=10, merge=False, feature_name='CYL', unit='mm'))
    sketch(doc, lambda m: m.CreateCircleByRadius(.005, .01, 0., .003), 'PIN_SK', planes['Front'])
    ok(sw.advanced_extrude(sketch_name='PIN_SK', depth=30, merge=False, feature_name='PIN', unit='mm'))
    # Three 3D sketch points, then a plane through them selected with marks 0, 1 and 2 (select()).
    manager = doc.SketchManager
    manager.Insert3DSketch(True)
    manager.AddToDB = True
    try:
        points = [manager.CreatePoint(x / 1000., y / 1000., z / 1000.) for x, y, z in POINTS]
    finally:
        manager.AddToDB = False
    manager.Insert3DSketch(True)
    last_feature(doc).Name = 'PTS'
    selected = sum(helpers.select(point, mark=index, append=index > 0) for index, point in enumerate(points))
    plane = typed(doc.FeatureManager, 'IFeatureManager').InsertRefPlane(4, 0, 4, 0, 4, 0)
    assert plane is not None, 'plane through three points failed'
    plane.Name = 'INCLINED'
    doc.ClearSelection2(True)
    # The spline on the inclined plane, in its sketch coordinates.
    assert plane.Select2(False, 0)
    manager.InsertSketch(True)
    manager.AddToDB = True
    try:
        spline = manager.CreateSpline2(array_r8([c for x, y in SPLINE for c in (x / 1000., y / 1000., 0.)]), False)
    finally:
        manager.AddToDB = False
    assert spline is not None, 'spline failed'
    manager.InsertSketch(True)
    last_feature(doc).Name = 'SPLINE_SK'
    doc.ClearSelection2(True)
    ok(sw.save_document(str(path)))
    return sw.app.ActiveDoc, selected


def plane_distance(point):
    p1, p2, p3 = POINTS
    u = [b - a for a, b in zip(p1, p2)]
    v = [b - a for a, b in zip(p1, p3)]
    n = [u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]]
    length = math.sqrt(sum(c * c for c in n))
    return abs(sum((c - o) * k for c, o, k in zip(point, p1, n)) / length)


def distances(points):
    return [math.dist(a, b) for a, b in zip(points, points[1:])]


def close(a, b, tolerance):
    return all(abs(x - y) <= tolerance for x, y in zip(a, b))


def c1(sw, doc, selected):
    report = {'select_marked_points': selected}
    spline_sketch = sw._find_feature(doc, 'SPLINE_SK')
    segment = list(helpers.as_sketch(spline_sketch).GetSketchSegments() or [])[0]
    points = helpers.spline_points_mm(segment)
    report['spline_points'] = len(points)
    report['spline_plane_distance_max_mm'] = max(plane_distance(p) for p in points)
    sketch_distances = distances([(x, y, 0) for x, y in SPLINE])
    report['spline_distance_error_max_mm'] = max(abs(a - b) for a, b in zip(distances(points), sketch_distances))
    back = helpers.model_to_sketch(spline_sketch, points)
    report['round_trip_error_max_mm'] = max(abs(a - b) for p, (x, y) in zip(back, SPLINE) for a, b in
                                            zip(p, (x, y, 0)))
    all_points = helpers.sketch_points_mm('SPLINE_SK')
    report['sketch_points'] = len(all_points)
    report['sketch_points_plane_distance_max_mm'] = max(plane_distance(p) for p in all_points)
    data = helpers.feature_data('CYL')
    report['feature_data'] = type(data).__name__
    report['end_condition_blind'] = int(data.GetEndCondition(True)) == 0
    report['error_code'] = list(helpers.error_code('CYL'))
    # modify_definition: the cylinder from 10 to 15 mm.
    data = helpers.feature_data('CYL', access=True)
    data.SetDepth(True, 0.015)
    report['modify_definition'] = helpers.modify_definition('CYL', data)
    box = list(com_get(helpers.as_body('CYL'), 'GetBodyBox'))
    report['cylinder_length_after_mm'] = round((box[5] - box[2]) * 1000, 6)
    assert report['spline_plane_distance_max_mm'] < 1e-6, report
    assert report['spline_distance_error_max_mm'] < 1e-6, report
    assert report['modify_definition']['ok'] and abs(report['cylinder_length_after_mm'] - 15) < 1e-6, report
    return report


def c4(sw, doc):
    report = {}
    top = helpers.ray_cast([[x, 50, z] for x, z in ((0, 0), (5, -5), (-9, 9))], [0, -1, 0])
    report['cube_top'] = [hit and {k: hit[k] for k in ('point', 'normal', 'body', 'kind')} for hit in top]
    assert all(hit and abs(hit['point'][1] - 20) < 1e-6 and close(hit['normal'], [0, 1, 0], 1e-6) for hit in top)
    c45 = math.cos(math.pi / 4)
    rays = [([50, 10, 5], [-1, 0, 0], [35, 10, 5], [1, 0, 0]),
            ([30, 30, 5], [0, -1, 0], [30, 15, 5], [0, 1, 0]),
            ([30 + 20 * c45, 10 + 20 * c45, 5], [-c45, -c45, 0], [30 + 5 * c45, 10 + 5 * c45, 5], [c45, c45, 0])]
    hits = [helpers.ray_cast(o, d, bodies=['CYL'])[0] for o, d, _, _ in rays]
    report['cylinder'] = [{'point_error_mm': max(abs(a - b) for a, b in zip(hit['point'], p)),
                           'normal_error': max(abs(a - b) for a, b in zip(hit['normal'], n))}
                          for hit, (_, _, p, n) in zip(hits, rays)]
    assert all(item['point_error_mm'] < 1e-4 and item['normal_error'] < 1e-6 for item in report['cylinder']), report
    every = helpers.ray_cast([60, 10, 5], [-1, 0, 0], mode='all')[0]
    report['all_hits_along_x'] = [(hit['body'], hit['kind'], round(hit['point'][0], 4)) for hit in every]
    grid = [[-9.9 + 19.8 * i / 99, 50, -9.9 + 19.8 * j / 99] for i in range(100) for j in range(100)]
    started = time.perf_counter()
    many = helpers.ray_cast(grid, [0, -1, 0])
    report['rays_10000'] = {'sec': round(time.perf_counter() - started, 3),
                            'hits': sum(hit is not None for hit in many)}
    assert report['rays_10000']['hits'] == 10000, report
    relief = helpers.height_map([0, 50, 0], [1, 0, 0], [0, 0, 1], [-15, 40, -12, 12], 0.5, w=[0, -1, 0])
    report['height_map'] = {key: relief[key] for key in ('shape', 'rays', 'hits', 'misses', 'distance_min_mm',
                                                         'distance_max_mm', 'elapsed_sec', 'rays_per_sec')}
    probes = sw.probe_rays([{'origin': [0, 50, 0], 'direction': [0, -1, 0]},
                            {'origin': [5, 50, 5], 'direction': [0, -1, 0]},
                            {'origin': [0, 10, 50], 'direction': [0, 0, -1]},
                            {'origin': [100, 100, 100], 'direction': [0, 0, -1]}], unit='mm')['data']
    report['probe_rays'] = {'method': probes.get('method'), 'hits': probes['hits'],
                            'face_ids': [item.get('face_id') for item in probes['results']],
                            'normals': [item.get('normal') for item in probes['results']],
                            'elapsed_ms': probes.get('elapsed_ms')}
    ids = report['probe_rays']['face_ids']
    assert probes.get('method') == 'RayIntersections' and ids[0] == ids[1] and ids[0] != ids[2] and ids[3] is None
    return report


def c2(sw, doc):
    report = {}
    count = int(com_get(doc, 'GetFeatureCount'))
    apart = helpers.combine('add', ['CUBE', 'CYL'])
    report['combine_apart'] = {k: apart.get(k) for k in ('ok', 'reason', 'groups', 'part_changed')}
    assert not apart['ok'] and apart['reason'] == 'NO_OVERLAP' and int(com_get(doc, 'GetFeatureCount')) == count
    joined = helpers.combine('add', ['CUBE', 'PIN'], name='BLOCK')
    report['combine_add'] = joined
    assert joined['ok'] and joined['bodies_out'] == ['BLOCK'], joined
    report['rename_free'] = helpers.rename_body('CYL', 'ROLLER')
    report['rename_to_consumed_name'] = helpers.rename_body('ROLLER', 'PIN')
    report['rename_to_existing_name'] = helpers.rename_body('ROLLER', 'BLOCK')
    names = helpers.body_names()
    for key in ('rename_free', 'rename_to_consumed_name', 'rename_to_existing_name'):
        item = report[key]
        assert item['refused'] == (item['name'] != item['requested']) and item['name'] in names, item
    assert report['rename_to_existing_name']['refused']
    return report


def b_plumbing(sw, doc, folder):
    server.sw_automation = sw
    report = {}
    script = Path(folder) / 'rename_and_cut.py'
    script.write_text(
        "body = as_body(ARGS['body'])\n"
        "answer = rename_body(body, ARGS['name'])\n"
        "print('renamed', answer)\n"
        "result = answer['name']\n", encoding='utf-8')
    answer = server._execute_python_fixed(script_path=str(script), args={'body': 'BLOCK', 'name': 'BLOCK_2'})
    report['script_path'] = {'success': answer['success'], 'result': answer['data'].get('result'),
                             'changes': answer['data'].get('changes'), 'script': answer['data'].get('script')}
    assert answer['success'] and answer['data']['changes']['bodies_renamed'] == [{'from': 'BLOCK', 'to': 'BLOCK_2'}]
    first = server._execute_python_fixed("faces_seen = len(faces(as_body('BLOCK_2')))\nprint(faces_seen)",
                                         namespace='session')
    second = server._execute_python_fixed("print(faces_seen + 1)", namespace='session')
    report['session'] = [first['data']['stdout'].strip(), second['data']['stdout'].strip()]
    assert int(report['session'][1]) == int(report['session'][0]) + 1, report
    failed = server._execute_python_fixed(script_path=str(script), args={'body': 'NOPE', 'name': 'X'})
    report['failure_location'] = failed['data']['error']['details'].get('script_location')
    assert report['failure_location']['line'] == 1 and report['failure_location']['file'] == str(script.resolve())
    python_scripts.reset()
    return report


def acceptance(path):
    sw = SolidWorksAutomation()
    assert sw.connect()['success']
    server.sw_automation = sw
    folder = Path(tempfile.mkdtemp(prefix='mcp-helpers-'))
    try:
        started = time.perf_counter()
        doc, selected = build(sw, path)
        report = {'build_sec': round(time.perf_counter() - started, 1)}
        report['c1'] = c1(sw, doc, selected)
        report['c4'] = c4(sw, doc)
        report['c2'] = c2(sw, doc)
        report['b'] = b_plumbing(sw, doc, folder)
        close_active(sw)
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    report['status'] = 'SCRIPT_HELPERS_PASS'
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
