"""Live: colour rules kept in a part without a shape program, SW2026.

    python tests/live_colour_rules.py --output D:/.../colour_a

A box BOX (x -20..20, y 0..20, z -15..15, raw COM) with a split line LENS_SPLIT: the circle LENS_SK (r 6) on the
plane ABOVE (y 25) projected onto the top face. set_face_colors(keep=true) with two rules:
  lens: inside_outline, a 14 mm square on y 25 seen downward -> the disc face only (113.1 mm2), red;
  side: normal_dir +X -> the +X face, blue.
Then the part changes and the kept rules colour the new faces again by themselves:
- execute_python deepens BOX 20 -> 24 (the split line projects again, every face is rebuilt): the answer has
  colour_rules, the disc at y 24 is red, the +X face (now 24 x 30) blue;
- delete_features(LENS_SPLIT): the answer has colour_rules, the +X face is still blue;
- list_colour_rules lists both, clear_colour_rules(labels=["side"]) leaves lens; saved, closed and opened again
  the part still keeps the lens rule (custom properties of the part).
The report is <output>/report.json.
"""
import math

from live_common import call, expert, python, run  # noqa: E402

BUILD = r"""import json
from solidworks_mcp.automation.com_utils import create_select_data, standard_plane_features, typed, resolve_solidworks_constant
from tests.live_tree_part import ok, sketch, last_feature
ok(automation.create_new_part())
doc = automation.app.ActiveDoc
planes = standard_plane_features(automation, doc)
sketch(doc, lambda m: m.CreateCornerRectangle(-.02, -.015, 0, .02, .015, 0), 'BOX_SK', planes['Top'])
ok(automation.advanced_extrude(sketch_name='BOX_SK', depth=20, merge=False, feature_name='BOX', unit='mm'))
doc.ClearSelection2(True)
assert planes['Top'].Select2(False, 0)
plane = typed(doc.FeatureManager, 'IFeatureManager').InsertRefPlane(
    resolve_solidworks_constant('swRefPlaneReferenceConstraint_Distance'), .025, 0, 0, 0, 0)
plane.Name = 'ABOVE'
sketch(doc, lambda m: m.CreateCircleByRadius(0, 0, 0, .006), 'LENS_SK', plane)
doc.ClearSelection2(True)
assert automation._find_feature(doc, 'LENS_SK').Select2(False, 4)
top = ray_cast([[0, 40, 7]], [0, -1, 0], faces=True)[0]
assert typed(top['face'], 'IEntity').Select4(True, create_select_data(doc, 1))
typed(doc, 'IModelDoc2').InsertSplitLineProject(False, False)
doc.ClearSelection2(True)
last_feature(doc).Name = 'LENS_SPLIT'
ok(automation.save_document(ARGS['path']))
print(json.dumps([str(f.Name) for f in automation._walk_features(doc, include_sub=False)][-4:]))
"""
FACES = r"""import json
from solidworks_mcp.automation.appearance import face_point_normal
from solidworks_mcp.automation.com_utils import com_get, typed
out = []
for body in automation._get_solid_bodies(doc):
    for face in body.GetFaces() or []:
        face = typed(face, 'IFace2')
        point, normal = face_point_normal(face)
        values = list(com_get(face, 'MaterialPropertyValues', default=None) or [])
        out.append({'area': round(float(face.GetArea()) * 1e6, 3), 'point': [round(v, 3) for v in point],
                    'normal': [round(float(v), 3) for v in normal],
                    'rgb': [round(v * 255) for v in values[:3]] if values else None})
print(json.dumps(out))
"""
DEEPEN = """data = feature_data('BOX')
data.SetDepth(True, 0.024)
print(modify_definition('BOX', data))
"""
RED, BLUE = [220, 30, 30], [40, 90, 200]
RULES = [{'rgb': RED, 'label': 'lens',
          'inside_outline': {'plane': {'axis': 'Y', 'offset_mm': 25},
                             'polygon': [[-7, 25, -7], [7, 25, -7], [7, 25, 7], [-7, 25, 7]]}},
         {'rgb': BLUE, 'label': 'side', 'normal_dir': [1, 0, 0]}]


def face(faces, test):
    found = [item for item in faces if test(item)]
    assert len(found) == 1, found
    return found[0]


def disc(top):
    return lambda item: abs(item['area'] - 36 * math.pi) < .5 and abs(item['point'][1] - top) < 1e-3


def plus_x(item):
    return item['normal'] == [1, 0, 0]


async def main(output, report, save):
    path = str(output / 'colour.SLDPRT')
    report['tail'] = await python_args(BUILD, {'path': path})
    painted, _, text = await expert('set_face_colors', {'rules': RULES, 'keep': True})
    assert painted.get('success'), text[:3000]
    report['set_face_colors'] = {key: painted['data'].get(key) for key in ('faces_painted', 'kept_rules',
                                                                          'inside_outline', 'rules_without_faces')}
    save()
    assert painted['data']['kept_rules'] == 2 and painted['data']['inside_outline'][0]['faces'] == 1, painted['data']
    assert painted['data']['inside_outline'][0]['direction'] == [0, -1, 0], painted['data']
    faces = await python(FACES)
    assert face(faces, disc(20))['rgb'] == RED and face(faces, plus_x)['rgb'] == BLUE, faces
    assert sum(1 for item in faces if item['rgb'] == RED) == 1, faces
    saved, _, text = await expert('save_document', {})
    assert saved.get('success'), text[:2000]
    # A script rebuilds every face: the kept rules colour them again by themselves.
    deepened, _, text = await expert('execute_python', {'code': DEEPEN})
    assert deepened.get('success'), text[:3000]
    report['execute_python'] = deepened['data'].get('colour_rules')
    save()
    assert report['execute_python'] and report['execute_python']['kept_rules'] == 2, deepened['data']
    faces = await python(FACES)
    report['after_deepen'] = [item for item in faces if item['rgb']]
    assert face(faces, disc(24))['rgb'] == RED, faces
    assert face(faces, plus_x)['rgb'] == BLUE and abs(face(faces, plus_x)['area'] - 720) < .01, faces
    # delete_features applies them too.
    deleted, _, text = await expert('delete_features', {'names': ['LENS_SPLIT'], 'checkpoint': False})
    assert deleted.get('success'), text[:3000]
    report['delete_features'] = deleted['data'].get('colour_rules')
    save()
    assert report['delete_features'] and report['delete_features']['kept_rules'] == 2, deleted['data']
    faces = await python(FACES)
    assert face(faces, plus_x)['rgb'] == BLUE, faces
    # The rules live in the part.
    listed, _, _ = await expert('list_colour_rules', {})
    assert [rule['label'] for rule in listed['data']['rules']] == ['lens', 'side'], listed['data']
    cleared, _, _ = await expert('clear_colour_rules', {'labels': ['side']})
    assert {key: cleared['data'].get(key) for key in ('removed', 'kept_rules', 'document_dirty')} == {
        'removed': 1, 'kept_rules': 1, 'document_dirty': True}, cleared['data']
    saved, _, text = await expert('save_document', {})
    assert saved.get('success'), text[:2000]
    closed, _, _ = await expert('close_document', {'save': False})
    assert closed.get('success'), closed
    opened, _, _ = await expert('open_document', {'filepath': path})
    assert opened.get('success'), opened
    listed, _, _ = await expert('list_colour_rules', {'document_path': path})
    report['after_reopen'] = listed['data']
    assert [rule['label'] for rule in listed['data']['rules']] == ['lens'], listed['data']
    applied, _, _ = await expert('apply_colour_rules', {'document_path': path})
    assert applied.get('success') and applied['data']['kept_rules'] == 1, applied
    report['status'] = 'COLOUR_RULES_PASS'


async def python_args(code, args):
    import json
    result, _, text = await expert('execute_python', {'code': code, 'args': args}, quiet=True)
    assert result.get('success'), text[:3000]
    return json.loads(result['data']['stdout'].strip().splitlines()[-1])


if __name__ == '__main__':
    run(main, __doc__)
