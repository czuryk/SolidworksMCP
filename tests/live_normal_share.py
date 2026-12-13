"""Live: normal_dir colour rules by the share of the face area (6.44.0rc3), SW2026.

    python tests/live_normal_share.py --output D:/.../normal_a

In the MCP check of 6.43.0rc1 the side of a cylindrical knob was coloured as a +Z face: a curved face was judged by
the normal of its largest display facet. A part from a shape program: Base (x -20..20, y 0..10, z -10..10; its front
face looks +Z) and Knob (a revolved cylinder r 5 along Y, y 12..22). set_face_colors:
- {normal_dir: [0, 0, 1]} (default normal_min_share 0.5) colours the front of Base alone (400 mm2): the knob side
  faces +Z on about a sixth of its area (a third of a half side) and is reported as partly_facing;
- {normal_dir: [0, 0, 1], normal_min_share: 0.1} also colours the knob side that faces +Z;
- {normal_dir: the one-point normal of the knob side} colours nothing: the old rule took the whole side (its
  normal is the direction itself), by area a sixth of the side faces it (partly_facing 1).
The report also says whether the one-point normal of the knob side faced +Z (old_rule_would_take).
The report is <output>/report.json.
"""
import json

from live_common import call, expert, python, run  # noqa: E402

PROGRAM = """model.rounded_prism('Base', 40, 20, 10, 0, center=(0, 5, 0), axis='Y')     # x -20..20, y 0..10, z -10..10
model.revolve('Knob', [(12, 5), (22, 5)])                                    # a cylinder r 5 along Y, y 12..22
"""
FACES = r"""import json
import numpy as np
from solidworks_mcp.automation.appearance import face_facets
from solidworks_mcp.automation.com_helpers import surface_kind
from solidworks_mcp.automation.com_utils import com_get, typed
from solidworks_mcp.colour_rules import normal_share
out = []
for body in automation._get_solid_bodies(doc):
    for face in body.GetFaces() or []:
        face = typed(face, 'IFace2')
        facets = face_facets(face)
        values = list(com_get(face, 'MaterialPropertyValues', default=None) or [])
        normal = facets['normal']
        out.append({'body': str(com_get(body, 'Name')), 'kind': surface_kind(face),
                    'area': round(float(face.GetArea()) * 1e6, 3),
                    'normal': None if normal is None else [round(float(v), 3) for v in normal],
                    'share_z': None if facets['facet_normals'] is None else round(normal_share(
                        facets['facet_normals'], facets['facet_areas'], [0, 0, 1], 30), 4),
                    'rgb': [round(v * 255) for v in values[:3]] if values else None})
print(json.dumps(out))
"""
RED, BLUE = [220, 30, 30], [40, 90, 200]


async def data(name, arguments, tool=call):
    """The data of a successful call."""
    result, _, text = await tool(name, arguments)
    assert result.get('success'), text[:3000]
    return result['data']


def knob_sides(faces):
    return [face for face in faces if face['body'] == 'Knob' and face['kind'] == 'cylinder']


async def main(output, report, save):
    path = str(output / 'normal.SLDPRT')
    built = await data('execute_model_code', {'mode': 'create', 'code': PROGRAM, 'output_path': path,
                                              'observe': False})
    report['build'] = {key: built.get(key) for key in ('status', 'revision')}
    faces = await python(FACES)
    sides = knob_sides(faces)
    report['knob_sides'] = sides
    # What the one-point rule took: the normal of the largest facet within 30 degrees of +Z.
    report['old_rule_would_take'] = [face['normal'] for face in sides
                                     if face['normal'] is not None and face['normal'][2] >= 0.866]
    save()
    assert sides and all(face['share_z'] is not None and face['share_z'] < .5 for face in sides), sides

    front = await data('set_face_colors', {'rules': [{'rgb': RED, 'normal_dir': [0, 0, 1], 'label': 'front'}]},
                       expert)
    report['front'] = {key: front.get(key) for key in ('faces_painted', 'normal_dir', 'rules_without_faces')}
    faces = await python(FACES)
    red = [face for face in faces if face['rgb'] == RED]
    report['front_faces'] = red
    save()
    assert len(red) == 1 and red[0]['body'] == 'Base' and red[0]['kind'] == 'plane', red
    assert abs(red[0]['area'] - 400) < .01 and red[0]['normal'] == [0, 0, 1], red
    assert front['normal_dir'] == [{'rule': 'front', 'faces': 1,
                                    'partly_facing': sum(1 for face in sides if face['share_z'] > 0)}], front

    wide = await data('set_face_colors', {'rules': [{'rgb': BLUE, 'normal_dir': [0, 0, 1], 'normal_min_share': .1,
                                                     'label': 'front_any'}]}, expert)
    report['front_any'] = {key: wide.get(key) for key in ('faces_painted', 'normal_dir')}
    faces = await python(FACES)
    blue = [face for face in faces if face['rgb'] == BLUE]
    report['front_any_faces'] = blue
    save()
    taken = [face for face in knob_sides(faces) if face['share_z'] >= .1]
    assert taken and all(face['rgb'] == BLUE for face in taken), knob_sides(faces)
    assert any(face['body'] == 'Base' and face['normal'] == [0, 0, 1] for face in blue), blue
    assert wide['normal_dir'][0]['faces'] == 1 + len(taken), wide

    # The old rule on this very face: a direction equal to its one-point normal took the whole side; by area a sixth
    # of the side faces it, so the side stays out (and no plane of Base faces it within 30 degrees).
    GREEN = [30, 160, 60]
    pointed = sides[0]['normal']
    single = await data('set_face_colors', {'rules': [{'rgb': GREEN, 'normal_dir': pointed, 'label': 'one_point'}]},
                        expert)
    report['one_point'] = {'normal_dir_rule': pointed, **{key: single.get(key) for key in (
        'faces_painted', 'normal_dir', 'rules_without_faces')}}
    faces = await python(FACES)
    save()
    assert not [face for face in faces if face['rgb'] == GREEN], faces
    assert single['normal_dir'] == [{'rule': 'one_point', 'faces': 0, 'partly_facing': 1}], single
    report['status'] = 'NORMAL_SHARE_PASS'
    print(json.dumps({'sides': [(face['area'], face['share_z']) for face in sides],
                      'old_rule_would_take': len(report['old_rule_would_take'])}))


if __name__ == '__main__':
    run(main, __doc__)
