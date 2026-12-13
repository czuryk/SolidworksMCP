"""Live: the F5 edge helpers on SW2026 (6.46.0rc42).

    python tests/live_build_edges.py --output D:/.../edges_a

One part, edges.SLDPRT, built in <output>:
- Box 40 x 20 x 30 (y 0..20) with a post 10 x 10 x 10 on top and its four vertical edges filleted R5: edges() finds
  the post base between the two features, the edges of the corner fillet, the top face's loops (outer 8 edges, inner
  4), its convex edges (24) and concave ones (the post base, 4, at 270 degrees), and the tangent chain of the top
  front edge (the 8 edges of the outer top loop); a fillet R2 on that chain removes 100 A + 2 pi A (5 - 0.22337 x 2)
  with A = (1 - pi / 4) 4 (straight runs plus the four corner arcs by Pappus) = 110.399 mm3;
- block V 20 x 10 x 10: a variable fillet on its top front edge from 1 mm to 3 mm removes 19.2547 mm3 (a cubic blend
  of the radius gives 19.2528, a linear one 18.5988) and measures about 1, 2 and 3 mm on the fillet face; a radius
  point off the vertices is refused before anything is built;
- block C 20 x 10 x 10: a chamfer 1 x 2 on its top front edge removes 1 x 2 / 2 x 20 = 20 mm3, a chamfer 1 at 45
  degrees on its top back edge 10 mm3;
- rib 4 x 10 x 20: a full round removes (8 - 2 pi) x 20 = 34.3363 mm3 and measures a radius of 2 mm;
- the plan's acceptance on a plate with a boss 0.28 mm high: fillet 0.2 on the boss's top edges builds, chamfer 0.25
  on its top and base edges is refused with narrowest_face_mm 0.28 and buildable_size_mm 0.125.
The report is <output>/report.json.
"""
import json
import math

from live_common import expert, run  # noqa: E402

A2 = (1 - math.pi / 4) * 4
CHAIN_MM3 = 100 * A2 + 2 * math.pi * A2 * (5 - 0.22337 * 2)
SCRIPT = r"""import json, math
from solidworks_mcp.automation.com_utils import com_get, typed
out = {}
automation.create_new_part()
doc = automation.app.ActiveDoc
automation.save_document(ARGS['part'])


def keep(answer):
    keys = ('ok', 'reason', 'feature', 'edges', 'size_mm', 'radii', 'radius_mm', 'measured', 'narrowest_face_mm',
            'buildable_size_mm', 'hint', 'part_changed', 'name_kept')
    return {k: answer.get(k) for k in keys if k in answer}


def block(name, corners, depth, plane_name='top', merge=None):
    outline(name + '_SK', plane_name, [corners])
    args = {'merge': merge} if merge else {'name': name}
    return keep(extrude_checked('boss', name + '_SK', end='blind', depth=depth, toward=(0, 1, 0), **args))


out['box'] = block('Box', [(-20, 0, -15), (20, 0, -15), (20, 0, 15), (-20, 0, 15)], 20)
plane('P20', axis='y', value=20)
outline('POST_SK', 'P20', [[(-5, 20, -5), (5, 20, -5), (5, 20, 5), (-5, 20, 5)]])
out['post'] = keep(extrude_checked('boss', 'POST_SK', end='blind', depth=10, toward=(0, 1, 0), merge='Box'))
typed(last_feature(), 'IFeature').Name = 'POST'
vertical = [e for e in edges('Box', longer_than=19) if abs(e['start_mm'][0] - e['end_mm'][0]) < 1e-6 and
            abs(e['start_mm'][2] - e['end_mm'][2]) < 1e-6]
out['corners'] = keep(fillet('CORNERS', vertical, 5))
out['between'] = len(edges('Box', between=('Box', 'POST')))
out['of_corners'] = len(edges('Box', of_feature='CORNERS'))
loops = edges('Box', loop_of=(12, 20, 0))
out['loops'] = {'outer': sum(1 for e in loops if e['outer']), 'inner': sum(1 for e in loops if not e['outer'])}
convex = edges('Box', convex=True)
concave = edges('Box', convex=False)
out['convex'] = len(convex)
out['concave'] = [[round(v, 3) for v in e['start_mm']] for e in concave]
out['concave_dihedral'] = sorted({e['dihedral_deg'] for e in concave})
out['convex_dihedral'] = sorted({e['dihedral_deg'] for e in convex})
chain = edges('Box', tangent_chain=(0, 20, 15))
out['chain'] = len(chain)
out['chain_length_mm'] = round(sum(e['length_mm'] for e in chain), 4)
before = volume('Box')
out['chain_fillet'] = keep(fillet('TOP_ROUND', chain, 2))
out['chain_removed_mm3'] = round(before - volume('Box'), 4)
out['body_names'] = sorted(str(com_get(b, 'Name')) for b in bodies('solid'))

out['v'] = block('V', [(-60, 0, -5), (-40, 0, -5), (-40, 0, 5), (-60, 0, 5)], 10)
front = edges('V', near=(-50, 10, 5))[0]
try:
    fillet('VAR_BAD', [front], [(front['start_mm'], 1), (front['end_mm'], 3), ((-50, 10, 5), 2)])
    out['off_vertex'] = 'built'
except ValueError as exc:
    out['off_vertex'] = str(exc)[:160]
out['features_after_refusal'] = int(com_get(doc, 'GetFeatureCount'))
before = volume('V')
out['variable'] = keep(fillet('VAR', [front], [(front['start_mm'], 1), (front['end_mm'], 3)]))
out['variable_removed_mm3'] = round(before - volume('V'), 4)
out['variable_type'] = str(com_get(feature('VAR'), 'GetTypeName2'))
out['taken'] = keep(fillet('VAR', [edges('V', near=(-50, 10, -5))[0]], 1))

out['c'] = block('C', [(60, 0, -5), (80, 0, -5), (80, 0, 5), (60, 0, 5)], 10)
before = volume('C')
out['chamfer_dd'] = keep(chamfer('CH_DD', [edges('C', near=(70, 10, 5))[0]], 1, d2=2))
out['chamfer_dd_removed_mm3'] = round(before - volume('C'), 4)
before = volume('C')
out['chamfer_angle'] = keep(chamfer('CH_ANGLE', [edges('C', near=(70, 10, -5))[0]], 1))
out['chamfer_angle_removed_mm3'] = round(before - volume('C'), 4)

out['rib'] = block('Rib', [(30, 0, 30), (34, 0, 30), (34, 0, 50), (30, 0, 50)], 10)


def face_at(name, test):
    for face in typed(body(name), 'IBody2').GetFaces():
        box = [float(v) * 1000 for v in typed(face, 'IFace2').GetBox()]
        if test(box):
            return face


side1 = face_at('Rib', lambda b: abs(b[0] - 30) < 1e-6 and abs(b[3] - 30) < 1e-6)
side2 = face_at('Rib', lambda b: abs(b[0] - 34) < 1e-6 and abs(b[3] - 34) < 1e-6)
middle = face_at('Rib', lambda b: abs(b[1] - 10) < 1e-6 and abs(b[4] - 10) < 1e-6)
out['full_round'] = keep(full_round('RIB_ROUND', side1, middle, side2))

out['plate'] = block('Plate', [(-40, 0, 30), (-10, 0, 30), (-10, 0, 50), (-40, 0, 50)], 2)
plane('P2', axis='y', value=2)
outline('THIN_SK', 'P2', [[(-35, 2, 35), (-15, 2, 35), (-15, 2, 45), (-35, 2, 45)]])
out['thin'] = keep(extrude_checked('boss', 'THIN_SK', end='blind', depth=0.28, toward=(0, 1, 0), merge='Plate'))


def thin_edges(y):
    return [e for e in edges('Plate') if abs(e['start_mm'][1] - y) < 1e-6 and abs(e['end_mm'][1] - y) < 1e-6 and
            -35 - 1e-6 <= min(e['start_mm'][0], e['end_mm'][0]) and max(e['start_mm'][0], e['end_mm'][0]) <= -15 + 1e-6
            and 35 - 1e-6 <= min(e['start_mm'][2], e['end_mm'][2]) and max(e['start_mm'][2], e['end_mm'][2]) <= 45 + 1e-6]


out['thin_fillet'] = keep(fillet('THIN_FILLET', thin_edges(2.28), 0.2))
made = feature('THIN_FILLET')
doc.ClearSelection2(True)
typed(made, 'IFeature').Select2(False, 0)
typed(doc.Extension, 'IModelDocExtension').DeleteSelection2(0)
doc.ClearSelection2(True)
out['thin_chamfer'] = keep(chamfer('THIN_CHAMFER', thin_edges(2.28) + thin_edges(2.0), 0.25))
out['features'] = int(com_get(doc, 'GetFeatureCount'))
automation.save_document(ARGS['part'])
print(json.dumps(out, default=str))
"""


def close(value, expected, tolerance):
    return value is not None and abs(float(value) - expected) <= tolerance


async def main(output, report, save):
    part = str(output / 'edges.SLDPRT')
    result, seconds, text = await expert('execute_python', {'code': SCRIPT, 'args': {'part': part},
                                                            'execution_timeout_sec': 600})
    data = result.get('data') or {}
    report['seconds'] = seconds
    if not result.get('success'):
        report.update(status='FAILED', error=text[:4000])
        return
    facts = json.loads(data['stdout'].strip().splitlines()[-1])
    report['facts'] = facts
    variable = facts['variable']
    measured = [item.get('measured_mm') for item in variable.get('radii') or []]
    checks = {
        'box_and_post': facts['box']['ok'] and facts['post']['ok'] and facts['corners']['ok'],
        'between_post_base': facts['between'] == 4,
        'of_corner_fillet': facts['of_corners'] == 16,
        'loops_outer_8_inner_4': facts['loops'] == {'outer': 8, 'inner': 4},
        'convex_24': facts['convex'] == 24 and facts['convex_dihedral'] == [90.0],
        'concave_post_base_4_at_270': len(facts['concave']) == 4 and facts['concave_dihedral'] == [270.0] and
        all(abs(point[1] - 20) < 1e-3 for point in facts['concave']),
        'tangent_chain_8': facts['chain'] == 8 and close(facts['chain_length_mm'], 100 + 10 * math.pi, 1e-3),
        'chain_fillet_pappus': facts['chain_fillet'].get('ok') is True and
        close(facts['chain_removed_mm3'], CHAIN_MM3, CHAIN_MM3 * 1e-3),
        'names_kept': facts['body_names'] == ['Box'],
        'radius_off_vertex_refused': 'not vertices' in facts['off_vertex'],
        'variable_built': variable.get('ok') is True and facts['variable_type'] == 'VarFillet' and
        [item['radius_mm'] for item in variable['radii']] == [1.0, 3.0],
        'variable_volume_cubic_blend': close(facts['variable_removed_mm3'], 19.2528, 0.02),
        'variable_measured_ends': len(measured) == 2 and close(measured[0], 1, 0.03) and close(measured[1], 3, 0.06),
        'name_taken': facts['taken'].get('reason') == 'NAME_TAKEN',
        'chamfer_two_distances': facts['chamfer_dd'].get('ok') is True and close(facts['chamfer_dd_removed_mm3'], 20, 1e-3),
        'chamfer_angle': facts['chamfer_angle'].get('ok') is True and close(facts['chamfer_angle_removed_mm3'], 10, 1e-3),
        'full_round': facts['full_round'].get('ok') is True and close(facts['full_round'].get('radius_mm'), 2, 1e-3) and
        close(facts['full_round']['measured']['before']['Rib'] - facts['full_round']['measured']['after']['Rib'],
              (8 - 2 * math.pi) * 20, 1e-3),
        'thin_fillet_builds': facts['thin_fillet'].get('ok') is True,
        'thin_chamfer_refused_with_reason': facts['thin_chamfer'].get('ok') is False and
        facts['thin_chamfer'].get('narrowest_face_mm') == 0.28 and facts['thin_chamfer'].get('buildable_size_mm') == 0.125,
    }
    report['expected'] = {'chain_mm3': round(CHAIN_MM3, 4)}
    report['checks'] = checks
    report['status'] = 'PASSED' if all(checks.values()) else 'FAILED'
    for name, ok in checks.items():
        print(('ok  ' if ok else 'FAIL'), name, flush=True)
    save()


if __name__ == '__main__':
    run(main, __doc__)
