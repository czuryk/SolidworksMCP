"""Builds the dependency test part of the live A1/A3/A4 tests (raw COM, no shape program).

    B_SK -> B_BOX: box X -10..10, Y 0..10, Z 20..30 (its own body)
    A_SK -> A_UPTO: cylinder from the Front plane up to the body of B_BOX
    C_SK -> C_SURF: cylinder from the Front plane up to the front face of B_BOX
    B_MIRROR: body mirror of B_BOX across the Top plane; BB_JOIN: B_BOX + B_MIRROR combined
    D_SK -> D_UPTO: cylinder from the Front plane up to the combined body
    E_SK on the top face of B_BOX -> E_BOSS (a separate cylinder); F_FILLET on one edge of that face
    G_SK -> G_FREE: an independent cylinder nothing depends on

Sketches are drawn with raw COM: the legacy draw_* tools check the working view first.
"""
import pythoncom
import win32com.client

from solidworks_mcp.automation.com_utils import create_select_data, select_by_id2, select_by_ray, typed
from solidworks_mcp.automation.com_utils import com_get, standard_plane_features
from solidworks_mcp.automation.feature_health import wrap


def ok(answer):
    assert answer.get('success'), answer
    return answer.get('data') or {}


def bodies(sw, doc):
    return {str(com_get(body, 'Name')): body for body in sw._get_solid_bodies(doc)}


def last_feature(doc):
    feature, last = com_get(doc, 'FirstFeature'), None
    while feature is not None:
        last, feature = feature, com_get(feature, 'GetNextFeature', default=None)
    return last


def sketch(doc, draw, label, plane=None, face_ray=None):
    doc.ClearSelection2(True)
    if face_ray is not None:
        assert select_by_ray(doc, face_ray[0], face_ray[1], sel_type=2, append=False, mark=0)
    else:
        assert plane.Select2(False, 0)
    manager = doc.SketchManager
    manager.InsertSketch(True)
    manager.AddToDB = True
    try:
        assert draw(manager) is not None
    finally:
        manager.AddToDB = False
    manager.InsertSketch(True)
    doc.ClearSelection2(True)
    last_feature(doc).Name = label


def up_to_body(sw, doc, sketch_name, body, label):
    doc.ClearSelection2(True)
    assert select_by_id2(doc, sketch_name, 'SKETCH', mark=0)
    assert body.Select2(True, create_select_data(doc, mark=1))
    manager = typed(doc.FeatureManager, 'IFeatureManager')
    # T1 = swEndCondUpToBody (7), no merge.
    feature = manager.FeatureExtrusion3(True, False, False, 7, 0, .01, 0., False, False, False, False, 0., 0.,
                                        False, False, False, False, False, True, True, 0, 0., False)
    assert feature is not None, 'up to body failed'
    feature.Name = label
    doc.ClearSelection2(True)


def build(sw, path):
    """Create and save the test part; returns its active document."""
    ok(sw.create_new_part())
    doc = sw.app.ActiveDoc
    planes = standard_plane_features(sw, doc)
    # On the Top plane sketch x is model X and sketch y is model -Z; on the Front plane y is model Y.
    sketch(doc, lambda m: m.CreateCornerRectangle(-.01, -.02, 0, .01, -.03, 0), 'B_SK', planes['Top'])
    ok(sw.advanced_extrude(sketch_name='B_SK', depth=10, merge=False, feature_name='B_BOX', unit='mm'))
    sketch(doc, lambda m: m.CreateCircleByRadius(0., .005, 0., .002), 'A_SK', planes['Front'])
    up_to_body(sw, doc, 'A_SK', bodies(sw, doc)['B_BOX'], 'A_UPTO')
    sketch(doc, lambda m: m.CreateCircleByRadius(.007, .005, 0., .0015), 'C_SK', planes['Front'])
    ok(sw.advanced_extrude(sketch_name='C_SK', end_condition='up_to_surface', merge=False, feature_name='C_SURF',
                           ref_face_ray={'origin': [7, 5, -50], 'direction': [0, 0, 1]}, unit='mm'))
    doc.ClearSelection2(True)
    assert bodies(sw, doc)['B_BOX'].Select2(True, create_select_data(doc, mark=256))
    assert planes['Top'].Select2(True, 2)
    manager = typed(doc.FeatureManager, 'IFeatureManager')
    mirror = manager.InsertMirrorFeature2(True, False, False, False, 0)
    assert mirror is not None, 'mirror failed'
    mirror.Name = 'B_MIRROR'
    doc.ClearSelection2(True)
    found = bodies(sw, doc)
    pair = win32com.client.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_DISPATCH, [found['B_BOX'], found['B_MIRROR']])
    combine = manager.InsertCombineFeature(15903, None, pair)
    assert combine is not None, 'combine failed'
    combine.Name = 'BB_JOIN'
    sketch(doc, lambda m: m.CreateCircleByRadius(-.007, .005, 0., .0015), 'D_SK', planes['Front'])
    # A body takes the name of the feature that changed it last: the combined body is BB_JOIN.
    up_to_body(sw, doc, 'D_SK', bodies(sw, doc)['BB_JOIN'], 'D_UPTO')
    top_face = ((0., .05, .025), (0., -1., 0.))
    sketch(doc, lambda m: m.CreateCircleByRadius(0., 0., 0., .002), 'E_SK', face_ray=top_face)
    ok(sw.advanced_extrude(sketch_name='E_SK', depth=5, merge=False, feature_name='E_BOSS', unit='mm'))
    doc.ClearSelection2(True)
    assert select_by_ray(doc, top_face[0], top_face[1], sel_type=2, append=False, mark=0)
    face = typed(wrap(doc.SelectionManager.GetSelectedObject6(1, -1)), 'IFace2')
    edge = wrap(list(face.GetEdges() or [])[0])
    doc.ClearSelection2(True)
    assert typed(edge, 'IEntity').Select4(False, create_select_data(doc, 0))
    ok(sw.fillet_edges(radius=1, feature_name='F_FILLET', unit='mm'))
    sketch(doc, lambda m: m.CreateCircleByRadius(.03, .005, 0., .002), 'G_SK', planes['Front'])
    ok(sw.advanced_extrude(sketch_name='G_SK', depth=6, merge=False, feature_name='G_FREE', unit='mm'))
    ok(sw.save_document(str(path)))
    return sw.app.ActiveDoc


def feature_names(sw, doc):
    return [str(com_get(feature, 'Name')) for feature in sw._walk_features(doc)]


def close_active(sw):
    doc = sw.app.ActiveDoc
    if doc is not None:
        sw.app.CloseDoc(sw._get_doc_title(doc))
