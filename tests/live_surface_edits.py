"""Live: the F3b helpers of execute_python on SW2026.

    python tests/live_surface_edits.py --output D:/.../surface_edits_a

Four parts built with the F2/F3 helpers in <output>: two crossing sheets trimmed by a sheet, a plane, a sketch and
a hidden sheet; a flat and a curved sheet extended; a sheet with a window, an open box (delete_face answers the
area of the sheet it leaves) and a dome with a window filled (alone, merged, closed into a solid, tangent); a box
whose top is replaced by a flat and a curved sheet and whose faces are offset, moved and turned. Every answer is
checked against areas and volumes worked out by hand. The report is <output>/report.json.
"""
from live_common import python, run  # noqa: E402

COMMON = r"""import json
from solidworks_mcp.automation.com_utils import com_get, typed
from solidworks_mcp.automation.feature_health import native
from tests.live_tree_part import ok


def face_by_normal(name, normal):
    for face in list(typed(body(name), 'IBody2').GetFaces()):
        n = list(typed(face, 'IFace2').Normal)
        if all(abs(n[i] - normal[i]) < 1e-6 for i in range(3)):
            return face
    raise AssertionError(f'no face of {name} with normal {normal}')


def box_solid(name, x0, x1, height):
    outline(name + '_SK', 'top', [[(x0, 0, -20), (x1, 0, -20), (x1, 0, 20), (x0, 0, 20)]])
    doc.ClearSelection2(True)
    native(feature(name + '_SK'), 'IFeature').Select2(False, 0)
    made = native(doc.FeatureManager, 'IFeatureManager').FeatureExtrusion3(
        True, False, False, 0, 0, height / 1000., 0., False, False, False, False, 0., 0., False, False, False, False,
        False, True, True, 0, 0., False)
    made.Name = name
    doc.ClearSelection2(True)


def square(name, on_plane, corners):
    outline(name + '_SK', on_plane, [corners])
    return planar_surface(name, outline=name + '_SK')


def short(answer):
    return {key: answer.get(key) for key in ('ok', 'reason', 'feature', 'sheets', 'bodies', 'measured', 'area_mm2',
                                             'contact', 'name_kept', 'hidden', 'hidden_again', 'deleted', 'past_mm',
                                             'part_changed', 'picked_mm', 'gap_mm') if key in answer}


ok(automation.create_new_part())
doc = automation.app.ActiveDoc
out = {}
"""

TRIM = COMMON + r"""
square('SheetA', 'top', [(-20, 0, -20), (20, 0, -20), (20, 0, 20), (-20, 0, 20)])
square('SheetB', 'right', [(0, -10, -30), (0, 10, -30), (0, 10, 30), (0, -10, 30)])
square('SheetD', 'top', [(50, 0, -20), (90, 0, -20), (90, 0, 20), (50, 0, 20)])
square('SheetE', 'top', [(-20, 0, 50), (20, 0, 50), (20, 0, 90), (-20, 0, 90)])
outline('SQ_SK', 'top', [[(-10, 0, 60), (10, 0, 60), (10, 0, 80), (-10, 0, 80)]])
plane('P70', axis='x', value=70); plane('P200', axis='x', value=200)
hide(['SheetD'])
out['keep'] = short(trim_surface('TRIM_KEEP', 'SheetA', 'SheetB', keep=(10, 3, 0)))
out['taken'] = short(trim_surface('TRIM_KEEP', 'SheetA', 'SheetB', keep=(10, 0, 0)))
out['remove_by_plane'] = short(trim_surface('TRIM_REMOVE', 'SheetA', 'Front Plane', remove=(10, 0, 10)))
out['hidden_sheet'] = short(trim_surface('TRIM_HIDDEN', 'SheetD', 'P70', keep=(60, 0, 0)))
out['hidden_after'] = bool(com_get(body('SheetD'), 'Visible'))
out['sketch_tool'] = short(trim_surface('TRIM_SKETCH', 'SheetE', 'SQ_SK', keep=(0, 0, 70)))
out['no_crossing'] = short(trim_surface('TRIM_NONE', 'SheetE', 'P200', keep=(0, 0, 70)))
data = feature_data('TRIM_KEEP')
out['trim_data'] = {'interface': type(data).__name__, 'tools': int(data.GetTrimToolsCount())}
ok(automation.save_document(ARGS['path']))
print(json.dumps(out, default=str))
"""

EXTEND = COMMON + r"""
square('SheetA', 'top', [(-20, 0, -20), (20, 0, -20), (20, 0, 20), (-20, 0, 20)])
curve('K1', [(-20, 0, 40), (0, 8, 40), (20, 0, 40)]); curve('K2', [(-20, 0, 60), (0, 8, 60), (20, 0, 60)])
curve('K3', [(-20, 0, 80), (0, 8, 80), (20, 0, 80)]); skin('Curved', ['K1', 'K2', 'K3'])
out['one_edge'] = short(extend_surface('EXT_EDGE', edges('SheetA', near=(20, 0, 0))[:1], 5))
out['whole_face'] = short(extend_surface('EXT_FACE', list(typed(body('SheetA'), 'IBody2').GetFaces()), 2))
out['curved_linear'] = short(extend_surface('EXT_LINEAR', edges('Curved', near=(0, 8, 80))[:1], 10, linear=True))
data = feature_data('EXT_LINEAR')
out['extend_data'] = {'distance_m': data.Distance, 'type': data.Type}
try:
    extend_surface('EXT_MIXED', edges('SheetA', near=(-20, 0, 0))[:1] + edges('Curved', near=(-20, 0, 60))[:1], 5)
    out['two_sheets'] = 'accepted'
except ValueError as exc:
    out['two_sheets'] = str(exc)
ok(automation.save_document(ARGS['path']))
print(json.dumps(out, default=str))
"""

FILL = COMMON + r"""
for index, x in enumerate((0, 60, 120)):
    outline(f'H{index}_SK', 'top', [[(x - 20, 0, -20), (x + 20, 0, -20), (x + 20, 0, 20), (x - 20, 0, 20)],
                                    [(x - 5, 0, -5), (x + 5, 0, -5), (x + 5, 0, 5), (x - 5, 0, 5)]])
    planar_surface(f'Holed{index}', outline=f'H{index}_SK')


def hole(name, x):
    return [item for item in edges(name) if max(abs((item['start_mm'][0] + item['end_mm'][0]) / 2 - x),
                                                abs((item['start_mm'][2] + item['end_mm'][2]) / 2)) < 6]


out['alone'] = short(fill_surface('FILL_ALONE', hole('Holed0', 0)))
out['merged'] = short(fill_surface('FILL_MERGED', hole('Holed1', 60), merge=True))
out['not_closed'] = short(fill_surface('FILL_OPEN', hole('Holed2', 120), solid=True))
box_solid('Box', 180, 220, 20)
out['delete_top'] = delete_face([face_by_normal('Box', (0, 1, 0))], mode='delete')
top = [item for item in edges('Box') if abs(item['start_mm'][1] - 20) < 1e-6 and abs(item['end_mm'][1] - 20) < 1e-6]
out['solid'] = short(fill_surface('FILL_SOLID', top, solid=True))
curve('K1', [(-20, 0, 60), (0, 10, 60), (20, 0, 60)]); curve('K2', [(-20, 0, 80), (0, 10, 80), (20, 0, 80)])
curve('K3', [(-20, 0, 100), (0, 10, 100), (20, 0, 100)]); skin('Dome', ['K1', 'K2', 'K3'])
outline('W_SK', 'top', [[(-6, 0, 74), (6, 0, 74), (6, 0, 86), (-6, 0, 86)]])
out['dome_area'] = round(area('Dome'), 3)
out['window'] = short(trim_surface('WINDOW', 'Dome', 'W_SK', keep=(15, 5, 95)))


def window():
    return [item for item in edges('Dome') if max(abs((item['start_mm'][0] + item['end_mm'][0]) / 2),
                                                  abs((item['start_mm'][2] + item['end_mm'][2]) / 2 - 80)) < 7]


out['window_edges'] = len(window())
out['contact'] = short(fill_surface('FILL_CONTACT', window()))
out['tangent'] = short(fill_surface('FILL_TANGENT', window(), tangent_to=['Dome']))
data = feature_data('FILL_TANGENT')
out['fill_data'] = {'boundary': int(data.GetPatchBoundaryCount()), 'merge': bool(data.Merge)}
ok(automation.save_document(ARGS['path']))
print(json.dumps(out, default=str))
"""

FACES = COMMON + r"""
box_solid('Box', -20, 20, 20)
box_solid('Box2', 60, 100, 20)
plane('Y25', axis='y', value=25)
square('Lid', 'Y25', [(-30, 25, -30), (30, 25, -30), (30, 25, 30), (-30, 25, 30)])
curve('K1', [(-30, 25, -30), (0, 30, -30), (30, 25, -30)]); curve('K2', [(-30, 25, 0), (0, 30, 0), (30, 25, 0)])
curve('K3', [(-30, 25, 30), (0, 30, 30), (30, 25, 30)]); skin('Cover', ['K1', 'K2', 'K3'])
out['two_faces'] = short(replace_face('REP_TWO', [face_by_normal('Box', (0, 1, 0)), face_by_normal('Box', (1, 0, 0))],
                                      'Cover'))
out['flat'] = short(replace_face('REP_FLAT', [face_by_normal('Box', (0, 1, 0))], 'Lid'))
out['lid_visible'] = bool(com_get(body('Lid'), 'Visible'))
data = feature_data('REP_FLAT')
out['replace_data'] = {'faces': int(data.GetFacesForReplacementCount()),
                       'sheets': int(data.GetReplacementSurfacesCount())}
out['offset'] = short(move_face('MOVE_OFFSET', [face_by_normal('Box2', (1, 0, 0))], distance=5))
out['inward'] = short(move_face('MOVE_IN', [face_by_normal('Box2', (0, 0, 1))], distance=-4))
out['translate'] = short(move_face('MOVE_UP', [face_by_normal('Box2', (0, 1, 0))], translate=(0, 3, 0)))
out['rotate'] = short(move_face('MOVE_TURN', [face_by_normal('Box2', (-1, 0, 0))],
                                rotate={'point': (60, 0, 0), 'angles': (0, 0, 10)}))
data = feature_data('MOVE_TURN')
out['move_data'] = {'type': data.MoveType, 'rotation': list(data.TriadRotationParameters)}
ok(automation.save_document(ARGS['path']))
print(json.dumps(out, default=str))
"""


def near(value, expected, tolerance=0.01):
    return value is not None and abs(float(value) - expected) <= tolerance


def after(answer, name, key):
    return (((answer or {}).get('measured') or {}).get('after') or {}).get(name, {}).get(key)


async def main(output, report, save):
    trim = await python(TRIM.replace("ARGS['path']", repr(str(output / 'trim.SLDPRT'))))
    extend = await python(EXTEND.replace("ARGS['path']", repr(str(output / 'extend.SLDPRT'))))
    fill = await python(FILL.replace("ARGS['path']", repr(str(output / 'fill.SLDPRT'))))
    faces = await python(FACES.replace("ARGS['path']", repr(str(output / 'faces.SLDPRT'))))
    report.update(trim=trim, extend=extend, fill=fill, faces=faces)
    checks = {
        'trim keeps the half with the point, the sheet keeps its name':
            trim['keep']['ok'] and trim['keep']['sheets'] == ['SheetA'] and near(after(trim['keep'], 'SheetA',
                                                                                         'area_mm2'), 800.),
        'a name in use is refused': trim['taken'] == {'ok': False, 'reason': 'NAME_TAKEN', 'feature': 'TRIM_KEEP',
                                                       'part_changed': False},
        'a plane trims and remove drops the piece': trim['remove_by_plane']['ok'] and near(
            after(trim['remove_by_plane'], 'SheetA', 'area_mm2'), 400.),
        'a hidden sheet is trimmed and hidden again': trim['hidden_sheet']['ok'] and near(
            after(trim['hidden_sheet'], 'SheetD', 'area_mm2'), 800.) and trim['hidden_after'] is False,
        'a sketch trims': trim['sketch_tool']['ok'] and near(after(trim['sketch_tool'], 'SheetE', 'area_mm2'), 400.),
        'a tool that misses the sheet makes nothing': trim['no_crossing']['reason'] == 'NO_FEATURE' and
            trim['no_crossing']['part_changed'] is False,
        'trim definition': trim['trim_data']['tools'] == 1,
        'one edge extends 5 mm': extend['one_edge']['ok'] and near(after(extend['one_edge'], 'SheetA', 'area_mm2'),
                                                                   1800.),
        'a whole face extends at every edge': extend['whole_face']['ok'] and near(
            after(extend['whole_face'], 'SheetA', 'area_mm2'), 49 * 44.),
        'a curved sheet extends linearly': extend['curved_linear']['ok'] and extend['extend_data']['type'] == 0,
        'edges of two sheets are refused': 'one sheet body' in str(extend['two_sheets']),
        'a patch of its own': fill['alone']['ok'] and fill['alone']['sheets'] == ['FILL_ALONE'] and
            near(fill['alone']['area_mm2'], 100.),
        'a merged patch closes the window': fill['merged']['ok'] and near(after(fill['merged'], 'Holed1', 'area_mm2'),
                                                                          1600.),
        'an open sheet is not a solid': fill['not_closed']['reason'] == 'NOT_SOLID' and
            fill['not_closed']['part_changed'] is False,
        # 6.45.0rc12: the box without its top is a sheet; its mass properties gave 4 800 000 mm3 as a volume.
        'a box whose top is deleted reports a sheet area': fill['delete_top']['ok'] and
            fill['delete_top']['bodies']['Box'] == {'before': {'volume_mm3': 32000.0, 'faults': 0},
                                                    'after': {'area_mm2': 4800.0, 'faults': 0}} and
            fill['delete_top'].get('became_sheet') == ['Box'],
        'an open box closes into a solid': fill['solid']['ok'] and fill['solid']['bodies'] == ['Box'] and
            near(after(fill['solid'], 'Box', 'volume_mm3'), 32000.),
        'a tangent patch follows the dome closer than a contact one': fill['tangent']['ok'] and
            fill['tangent']['contact'] == {'tangent': 4, 'contact': 0} and
            fill['contact']['area_mm2'] < fill['tangent']['area_mm2'] <=
            fill['dome_area'] - after(fill['window'], 'Dome', 'area_mm2') + 0.05,
        'two faces stretched past the sheet are refused': faces['two_faces']['reason'] == 'BODY_PAST_SHEET' and
            faces['two_faces']['part_changed'] is False,
        'a flat sheet replaces the top': faces['flat']['ok'] and near(after(faces['flat'], 'Box', 'volume_mm3'),
                                                                     40000.) and faces['lid_visible'] is False,
        'replace definition': faces['replace_data'] == {'faces': 1, 'sheets': 1},
        'offset 5 mm': faces['offset']['ok'] and near(after(faces['offset'], 'Box2', 'volume_mm3'), 36000.),
        'offset inward 4 mm': faces['inward']['ok'] and near(after(faces['inward'], 'Box2', 'volume_mm3'),
                                                             36000. - 45 * 20 * 4),
        'translate 3 mm up': faces['translate']['ok'] and near(after(faces['translate'], 'Box2', 'volume_mm3'),
                                                               (36000. - 3600.) * 23 / 20),
        # The -X face (23 mm high, 36 mm deep) turned 10 degrees about its bottom edge: a wedge of 0.5 * 23 *
        # 23 tan(10) * 36 = 1679 mm3 comes on or off.
        'rotate 10 degrees about z': faces['rotate']['ok'] and faces['move_data']['type'] == 2 and near(
            abs(after(faces['rotate'], 'Box2', 'volume_mm3') - 37260.), 1679., 1.),
    }
    report['checks'] = checks
    report['status'] = 'PASSED' if all(checks.values()) else 'FAILED: ' + ', '.join(
        name for name, passed in checks.items() if not passed)
    save()


if __name__ == '__main__':
    run(main, __doc__)
