"""Observation must not deliver pixels from the wrong or a changing model."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from contextlib import ExitStack, nullcontext

from PIL import Image
from solidworks_mcp.automation.shape_observation import observe, collect_facts, document_revision
from solidworks_mcp.automation.shape_parametric import observed_revision
from solidworks_mcp.shape_program import ProgramError

MODULE = 'solidworks_mcp.automation.shape_observation.'


class ObservationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)/'part.SLDPRT'; self.path.write_bytes(b'fixture')
        self.view = SimpleNamespace(Orientation3=object(), Translation3=SimpleNamespace(ArrayData=(1,2,3)),
                                    Scale2=2., HasPerspective=False, RemovePerspective=Mock())
        self.hidden = False
        def set_hidden(e, o, value): self.hidden = value
        self.doc = SimpleNamespace(GetPathName=str(self.path), GetType=1, GetUpdateStamp=1,
            ConfigurationManager=SimpleNamespace(ActiveConfiguration=SimpleNamespace(Name='Default')),
            ActiveView=self.view, ClearSelection2=Mock(), GraphicsRedraw2=Mock(),
            Extension=SimpleNamespace(GetUserPreferenceToggle=lambda e,o:self.hidden,
                                      SetUserPreferenceToggle=set_hidden))
        self.sw = Mock(); self.sw.app = SimpleNamespace(ActiveDoc=self.doc, GetMathUtility=object())
        self.sw.get_active_doc.return_value = (self.doc,None)
        self.sw._get_doc_path.side_effect = lambda d:d.GetPathName
        self.sw.set_view_orientation.return_value = {'success':True}
        self.sw._get_solid_bodies.return_value = []
        def capture(path, **kwargs):
            Image.new('RGB',(400,300),'gray').save(path)
            return {'success':True,'data':{}}
        self.sw.take_screenshot.side_effect = capture
        self.stack = ExitStack(); self.addCleanup(self.stack.close)
        self.stack.enter_context(patch(MODULE+'command_scope',side_effect=lambda app:nullcontext()))
        self.stack.enter_context(patch(MODULE+'read_record',return_value=None))
        self.stack.enter_context(patch(MODULE+'require_full_model_view'))
        self.stack.enter_context(patch(MODULE+'document_revision',side_effect=lambda doc,record=None:str(doc.GetUpdateStamp)))
        self.stack.enter_context(patch(MODULE+'collect_facts',return_value=([],{'min':[0,0,0],'max':[10,20,5]},[])))
        self.stack.enter_context(patch(MODULE+'resolve_solidworks_constant',return_value=1))
        self.stack.enter_context(patch(MODULE+'typed',return_value=SimpleNamespace(
            CreateVector=lambda data:SimpleNamespace(ArrayData=data.value),
            CreatePoint=lambda data:SimpleNamespace(MultiplyTransform=lambda orientation:SimpleNamespace(ArrayData=data.value)))))

    def run_observe(self, **kwargs):
        args = dict(directory=self.temp.name,document_path=str(self.path),expected_revision='1',views=['front','right'])
        args.update(kwargs)
        return observe(self.sw,**args)

    def assert_code(self, code, **kwargs):
        with self.assertRaises(ProgramError) as raised: self.run_observe(**kwargs)
        self.assertEqual(raised.exception.code,code)

    def test_missing_wrong_and_stale_target_no_capture(self):
        self.assert_code('OBSERVATION_TARGET_REQUIRED',document_path=None)
        # A path that is not the active document is activated or opened; a missing file is named.
        self.assert_code('DOCUMENT_NOT_FOUND',document_path=str(Path(self.temp.name)/'other.SLDPRT'))
        self.assert_code('STALE_REVISION',expected_revision='old')
        self.sw.take_screenshot.assert_not_called()

    def test_unique_artifacts_and_camera_restore(self):
        original = (self.view.Orientation3,self.view.Translation3,self.view.Scale2)
        a=self.run_observe(); b=self.run_observe()
        self.assertNotEqual(a['images'][0]['path'],b['images'][0]['path'])
        self.assertTrue(Path(a['images'][0]['path']).is_file())
        self.assertEqual((self.view.Orientation3,self.view.Translation3,self.view.Scale2),original)
        self.assertFalse(self.hidden)
        self.assertEqual({f['revision'] for f in a['images']},{'1'})
        self.assertEqual(len({f['native_scale'] for f in a['images']}),1)

    def test_native_change_mid_capture_discards_all_frames(self):
        original = self.sw.take_screenshot.side_effect
        def capture(*args,**kwargs):
            result=original(*args,**kwargs);self.doc.GetUpdateStamp+=1;return result
        self.sw.take_screenshot.side_effect=capture
        self.assert_code('OBSERVATION_STATE_CHANGED')
        self.assertFalse(list(Path(self.temp.name).rglob('*.png')))
        self.assertFalse(self.hidden)

    def test_active_document_switch_is_rejected(self):
        original=self.sw.take_screenshot.side_effect
        def capture(*args,**kwargs):
            result=original(*args,**kwargs)
            self.sw.app.ActiveDoc=SimpleNamespace(GetPathName='other',GetUpdateStamp=1,
                                                   ConfigurationManager=self.doc.ConfigurationManager)
            return result
        self.sw.take_screenshot.side_effect=capture
        self.assert_code('OBSERVATION_STATE_CHANGED')
        self.assertFalse(list(Path(self.temp.name).rglob('*.png')))

    def test_failed_or_unreadable_capture_not_delivered(self):
        for result in ({'success':False},{'success':True,'data':{'frame_unreadable':True}}):
            self.sw.take_screenshot.side_effect=lambda path,**kw:result
            self.assert_code('FRAME_INVALID')

    def test_camera_failure_is_not_silently_ignored(self):
        self.sw.set_view_orientation.return_value={'success':False}
        self.assert_code('CAMERA_FAILED')
        self.sw.take_screenshot.assert_not_called()

    def test_real_command_scope_restores_state_on_capture_failure(self):
        from solidworks_mcp.automation.com_utils import command_scope
        app = SimpleNamespace(CommandInProgress=False)
        def capture(*args, **kwargs):
            self.assertTrue(app.CommandInProgress)
            return {'success':False}
        self.sw.take_screenshot.side_effect = capture
        with patch(MODULE+'command_scope', command_scope), patch(
                'solidworks_mcp.automation.com_utils.typed', return_value=app):
            self.assert_code('FRAME_INVALID')
        self.assertFalse(app.CommandInProgress)
        self.assertFalse(self.hidden)

    def test_consumed_component_does_not_zoom_wrong_body(self):
        record={'native':{'components':{'Mask':{'bodies':[],'consumed_by':'Patch'}}}}
        with self.assertRaises(ProgramError) as raised: collect_facts(self.sw,self.doc,record,['Mask'])
        self.assertEqual(raised.exception.code,'COMPONENT_CONSUMED')

    def test_approximation_is_visible_in_native_inspection_facts(self):
        self.sw._get_solid_bodies.return_value=[SimpleNamespace(Name='Oval',Visible=True,GetFaces=[])]
        self.sw._body_info.return_value={'name':'Oval','bbox':{'min':[-1,-2,-3],'max':[1,2,3]}}
        self.sw._body_mass_props.return_value={'volume':25.}
        self.sw._find_feature.return_value=SimpleNamespace(GetTypeName2='Combine')
        component={'feature':'Oval','bodies':['Oval'],'kind':'ellipsoid',
                   'geometry_fidelity':'GUIDED_APPROXIMATION','continuous_error_bound_mm':None,
                   'analytic_surface_anchor':False}
        record={'model_id':'fixture','native':{'components':{'Oval':component}}}
        facts,_,_=collect_facts(self.sw,self.doc,record)
        owner=facts[0]['components'][0]
        self.assertEqual(owner['geometry_fidelity'],'GUIDED_APPROXIMATION')
        self.assertIsNone(owner['continuous_error_bound_mm'])
        self.assertFalse(owner['analytic_surface_anchor'])

    def test_revision_detects_unsaved_native_geometry_and_configuration(self):
        self.doc.GetFeatureCount=10
        record={'revision':'same','native':{'parameter_bindings':{}}}
        with patch('solidworks_mcp.automation.shape_parametric.global_values',return_value={}):
            first=observed_revision(self.doc,record)
            self.doc.GetUpdateStamp+=1
            second=observed_revision(self.doc,record)
            self.assertNotEqual(first,second)
            self.doc.ConfigurationManager.ActiveConfiguration.Name='Other'
            self.assertNotEqual(second,observed_revision(self.doc,record))

    def test_changed_image_is_not_delivered_as_native_evidence(self):
        from solidworks_mcp.server import tool_result_content
        path=Path(self.temp.name)/'frame.png'
        Image.new('RGB',(400,300),'gray').save(path)
        result=tool_result_content('observe_model',{'success':True,'message':'frame',
            'data':{'images':[{'path':str(path),'sha256':'not-the-captured-file'}]}})
        self.assertTrue(result.isError)
        self.assertFalse(any(c.type=='image' for c in result.content))
        self.assertNotIn('images',result.structuredContent['data'])

    def test_delivered_pixels_have_matching_metadata_after_resize(self):
        import base64,hashlib,io
        from solidworks_mcp.server import tool_result_content
        path=Path(self.temp.name)/'frame.png'
        Image.new('RGB',(2000,1500),'gray').save(path)
        result=tool_result_content('observe_model',{'success':True,'message':'frame',
            'data':{'images':[{'path':str(path),'sha256':hashlib.sha256(path.read_bytes()).hexdigest()}]}})
        frame=next(c for c in result.content if c.type=='image')
        data=base64.b64decode(frame.data);info=result.structuredContent['data']['images'][0]
        self.assertEqual(hashlib.sha256(data).hexdigest(),info['delivered_sha256'])
        with Image.open(io.BytesIO(data)) as img:self.assertEqual(list(img.size),info['delivered_size_px'])


    def test_custom_camera_is_captured_beside_standard_views(self):
        custom = {'name': 'three_quarter', 'direction': [0.574, -0.14, -0.819], 'up': [0, 1, 0]}
        data = self.run_observe(views=['front', custom])
        self.assertEqual([image['view'] for image in data['images']], ['front', 'three_quarter'])
        calls = self.sw.set_view_orientation.call_args_list
        self.assertEqual(calls[-2].args, ('front',))
        direction = calls[-1].kwargs['view_direction']
        self.assertAlmostEqual(sum(v*v for v in direction), 1.0, places=9)
        self.assertAlmostEqual(direction[2] / direction[0], -0.819 / 0.574, places=6)
        self.assertEqual(calls[-1].kwargs['up_direction'], [0, 1, 0])
        self.assertFalse(calls[-1].kwargs['zoom_to_fit'])
        # The custom frame is bound to the same revision and shares the scale.
        frame = data['images'][1]
        self.assertEqual(frame['revision'], '1')
        self.assertEqual(frame['native_scale'], data['images'][0]['native_scale'])
        self.assertEqual(frame['up'], [0, 1, 0])
        self.assertTrue(Path(frame['path']).name == 'three_quarter.png')

    def test_invalid_custom_views_are_rejected_before_capture(self):
        for views in ([{'name': 'a', 'direction': [0, 0, 0]}],
                      [{'name': 'a', 'direction': [0, 1, 0]}],
                      [{'name': 'a', 'direction': [0, 0, -1], 'up': [0, 0, 2]}],
                      [{'name': 'bad name', 'direction': [0, 0, -1]}],
                      [{'name': 'a', 'direction': [0, 0, -1]}, {'name': 'A', 'direction': [1, 0, 0]}],
                      [{'name': 'a'}], ['front', 'front'], ['perspective'], []):
            self.assert_code('INVALID_VIEWS', views=views)
        self.sw.take_screenshot.assert_not_called()

    def test_a_camera_named_like_a_view_gets_a_name_of_its_own(self):
        # A camera called top cost a refused call.
        data = self.run_observe(views=['top', {'name': 'top', 'direction': [0, -1, 0.2], 'up': [0, 0, -1]}])
        self.assertEqual([frame['view'] for frame in data['images']], ['top', 'top_cam'])
        self.assertEqual(data['images'][1]['asked_name'], 'top')
        self.assertNotIn('asked_name', data['images'][0])

    def test_flat_writes_predictable_paths_and_never_overwrites_silently(self):
        target = Path(self.temp.name) / 'views'
        data = self.run_observe(directory=str(target), flat=True)
        self.assertEqual(sorted(p.name for p in target.iterdir()), ['front.png', 'right.png'])
        self.assertEqual([image['path'] for image in data['images']],
                         [str(target / 'front.png'), str(target / 'right.png')])
        self.assertEqual(data['directory'], str(target))
        self.assertEqual(data['images'][0]['revision'], '1')
        first = (target / 'front.png').read_bytes()
        (target / 'front.png').write_bytes(b'user file')
        captures = self.sw.take_screenshot.call_count
        with self.assertRaises(ProgramError) as raised:
            self.run_observe(directory=str(target), flat=True)
        self.assertEqual(raised.exception.code, 'OUTPUT_EXISTS')
        self.assertEqual(raised.exception.details['existing'], ['front.png', 'right.png'])
        self.assertEqual((target / 'front.png').read_bytes(), b'user file')
        self.assertEqual(self.sw.take_screenshot.call_count, captures)
        self.run_observe(directory=str(target), flat=True, overwrite=True)
        self.assertEqual((target / 'front.png').read_bytes(), first)
        self.assertEqual(sorted(p.name for p in target.iterdir()), ['front.png', 'right.png'])

    def test_default_layout_keeps_a_private_run_folder(self):
        data = self.run_observe()
        folder = Path(data['images'][0]['path']).parent
        self.assertEqual(folder.parent, Path(self.temp.name))
        self.assertEqual(data['directory'], str(folder))
        self.assertEqual(len(folder.name), 32)

    def test_a_camera_frames_its_own_box(self):
        # D1: a camera with box_mm gets its own Front calibration and scale; the others share the first.
        import math
        self.view.Transform = SimpleNamespace(ArrayData=(1, 0, 0, 0, -1, 0, 0, 0, -1, 100, 200, 0, 1000., 0, 0, 0))
        lamp = {'name': 'lamp', 'direction': [0, 0, -1], 'box_mm': [[2, 2, 2], [0, 0, 0]]}
        data = self.run_observe(views=['front', lamp])
        zooms = self.sw._apply_zoom_bbox_m.call_args_list
        self.assertEqual(len(zooms), 2)
        low, high = zooms[1].args[1], zooms[1].args[2]
        self.assertEqual([round((a + b) / 2, 9) for a, b in zip(low, high)], [0.001] * 3)
        self.assertAlmostEqual(high[0] - low[0], 2 * math.sqrt(3) / 1000, places=12)
        frame = data['images'][1]
        self.assertEqual(frame['own_framing'], {'box_mm': [[0., 0., 0.], [2., 2., 2.]]})
        self.assertEqual(frame['frame_box_mm'], {'min': [0., 0., 0.], 'max': [2., 2., 2.]})
        self.assertNotIn('own_framing', data['images'][0])
        # Every frame says how a model point lands in its file (ratio 1: no source size from the fake capture).
        mapping = frame['mapping']
        self.assertEqual(mapping['centre_mm'], [1., 1., 1.])
        self.assertEqual(mapping['centre_px'], [200., 150.])
        self.assertEqual(mapping['px_per_mm'], 1.)
        self.assertEqual((mapping['right'], mapping['down']), ([1, 0, 0], [0, -1, 0]))
        for views in ([{**lamp, 'fit': 'all'}], [{**lamp, 'box_mm': [[0, 0, 0], [0, 0, 0]]}],
                      [{**lamp, 'box_mm': [[0, 0], [1, 1]]}], [{'name': 'x', 'direction': [0, 0, -1], 'fit': []}]):
            self.assert_code('INVALID_VIEWS', views=views)

    # D1 (6.44.0rc7): the display mode of the frames and the image width of a camera.
    MODES = {'swViewDisplayMode_Shaded': 4, 'swViewDisplayMode_ShadedWithEdges': 5}

    def with_modes(self, user_mode=5):
        self.view.DisplayMode = user_mode
        captured = []
        original = self.sw.take_screenshot.side_effect

        def capture(path, **kwargs):
            captured.append((self.view.DisplayMode, kwargs.get('width')))
            return original(path, **kwargs)
        self.sw.take_screenshot.side_effect = capture
        self.stack.enter_context(patch(MODULE + 'resolve_solidworks_constant',
                                       side_effect=lambda name: self.MODES.get(name, 1)))
        return captured

    def test_the_display_mode_is_set_for_the_frames_and_restored(self):
        captured = self.with_modes(user_mode=5)
        data = self.run_observe(display='shaded')
        self.assertEqual([mode for mode, _ in captured], [4, 4])
        self.assertEqual((self.view.DisplayMode, data['display']), (5, 'shaded'))
        captured.clear()
        data = self.run_observe()                       # current: the user's mode, untouched
        self.assertEqual([mode for mode, _ in captured], [5, 5])
        self.assertEqual(data['display'], 'shaded_edges')
        self.view.DisplayMode = 4
        captured.clear()
        self.run_observe(display='shaded_edges')
        self.assertEqual(([mode for mode, _ in captured], self.view.DisplayMode), ([5, 5], 4))

    def test_the_display_mode_comes_back_after_a_failed_capture(self):
        self.with_modes(user_mode=5)
        self.sw.take_screenshot.side_effect = lambda path, **kwargs: {'success': False}
        self.assert_code('FRAME_INVALID', display='shaded')
        self.assertEqual(self.view.DisplayMode, 5)
        self.assertFalse(self.hidden)

    def test_a_view_that_keeps_its_mode_is_refused(self):
        class Stubborn(SimpleNamespace):
            def __setattr__(self, name, value):
                if name != 'DisplayMode':
                    super().__setattr__(name, value)
        self.view = Stubborn(**vars(self.view), DisplayMode=5)
        object.__setattr__(self.view, 'DisplayMode', 5)
        self.doc.ActiveView = self.view
        self.stack.enter_context(patch(MODULE + 'resolve_solidworks_constant',
                                       side_effect=lambda name: self.MODES.get(name, 1)))
        self.assert_code('VIEW_STATE_UNAVAILABLE', display='shaded')
        self.sw.take_screenshot.assert_not_called()

    def test_an_unknown_display_or_camera_width_is_refused_before_capture(self):
        self.assert_code('INVALID_ARGUMENT', display='edges')
        for width in (100, 2500, True, '600', 600.5):
            self.assert_code('INVALID_IMAGE_SIZE',
                             views=['front', {'name': 'cam', 'direction': [0, 0, -1], 'width': width}])
        self.sw.take_screenshot.assert_not_called()

    def test_a_camera_has_its_own_width(self):
        captured = self.with_modes()
        cam = {'name': 'close', 'direction': [0, 0, -1], 'box_mm': [[0, 0, 0], [2, 2, 2]], 'width': 1600}
        self.run_observe(views=['front', cam, {'name': 'other', 'direction': [1, 0, 0]}], width=800)
        self.assertEqual([width for _, width in captured], [800, 1600, 800])


class CaptureMappingTests(unittest.TestCase):
    """D1: pixels of a frame to model mm, with the numbers measured on SW2026 (outputs/mcp643/probe_d1)."""

    def test_the_measured_cube_lands_where_the_mapping_says(self):
        from solidworks_mcp.automation.shape_observation import frame_mapping
        # Front view of the 20 mm cube x -10..10, y 0..20 (centre y 10): SaveAs3 wrote 2782 x 1471 Transform pixels,
        # take_screenshot scaled them to 1000 x 529; the cube outline lies at x 377..623, y 141..387 in that file.
        transform = [1, 0, 0, 0, -1, 0, 0, 0, -1, 1659.0, 1077.952519, 0, 34245.251854, 0, 0, 0]
        mapping = frame_mapping(transform, [0, .01, 0], [1659.0, 735.5], [1000, 529], [2782, 1471])

        def pixel(point):
            offset = [p - c for p, c in zip(point, mapping['centre_mm'])]
            return [mapping['centre_px'][0] + mapping['px_per_mm'] * sum(o * r for o, r in zip(offset, mapping['right'])),
                    mapping['centre_px'][1] + mapping['px_per_mm'] * sum(o * d for o, d in zip(offset, mapping['down']))]
        top_left, bottom_right = pixel([-10, 20, 0]), pixel([10, 0, 0])
        for got, want in zip(top_left + bottom_right, [377, 141, 623, 387]):
            self.assertAlmostEqual(got, want, delta=1.)

    def test_a_crop_moves_the_centre_pixel(self):
        from solidworks_mcp.automation.shape_service import crop_to_content
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'front.png'
            image = Image.new('RGB', (400, 300), 'white')
            image.paste((90, 90, 90), (150, 100, 250, 200))
            image.save(path)
            frame = {'path': str(path), 'mapping': {'centre_px': [200., 150.], 'px_per_mm': 2.}}
            crop_to_content(frame)
        left, top = frame['crop_px'][:2]
        self.assertEqual(frame['mapping']['centre_px'], [200. - left, 150. - top])


class BodyScopeTests(unittest.TestCase):
    """D1: observe_model frames named bodies of any part and parts with more than 64 bodies."""

    def setUp(self):
        self.bodies = [SimpleNamespace(Name=f'B{i}', Visible=i != 3, GetFaces=[]) for i in range(70)]
        self.sw = Mock()
        self.sw._get_solid_bodies.return_value = self.bodies
        self.sw._body_info.side_effect = lambda body, unit: {'name': body.Name, 'face_count': 6,
                                                             'bbox': {'min': [0, 0, 0], 'max': [1, 1, 1]}}
        self.sw._body_mass_props.return_value = {'volume': 1.}
        patcher = patch(MODULE + 'resolve_solidworks_constant', return_value=1)
        patcher.start()
        self.addCleanup(patcher.stop)

    def facts(self, **kwargs):
        return collect_facts(self.sw, object(), None, **kwargs)[0]

    def test_named_bodies_without_a_program(self):
        facts = self.facts(body_names=['B5', 'B7'], max_bodies=256, full_facts=64)
        self.assertEqual([fact['name'] for fact in facts], ['B5', 'B7'])
        for arguments, code in ((dict(body_names=['B5', 'Nope']), 'UNKNOWN_BODY'),
                                (dict(body_names=['B3']), 'HIDDEN_TARGET'),
                                (dict(body_names=[]), 'INVALID_ARGUMENT'),
                                (dict(body_names=['B5'], components=['C']), 'INVALID_ARGUMENT')):
            with self.subTest(arguments=arguments), self.assertRaises(ProgramError) as refused:
                self.facts(**arguments)
            self.assertEqual(refused.exception.code, code)

    def test_a_large_part_is_framed_with_light_facts(self):
        with self.assertRaises(ProgramError) as refused:
            self.facts()                                                        # inspect_model keeps 64
        self.assertEqual(refused.exception.code, 'INVALID_BODY_SCOPE')
        facts = self.facts(max_bodies=256, full_facts=64)
        self.assertEqual(len(facts), 69)                                        # B3 is hidden
        self.assertEqual(sum(1 for fact in facts if fact.get('light')), 5)
        self.assertEqual(self.sw._body_mass_props.call_count, 64)


if __name__ == '__main__': unittest.main()
