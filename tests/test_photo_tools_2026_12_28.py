"""Photos and scanned drawings laid on the model. No SolidWorks."""
import asyncio
import json
import math
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import jsonschema
import numpy as np

from solidworks_mcp import blueprint as drawings
from solidworks_mcp import photo_camera as photo
from solidworks_mcp import server
from solidworks_mcp.automation.photo_tools import blueprint, overlay_model, photo_to_model, solve_camera
from solidworks_mcp.shape_program import ProgramError

SIZE = (4000, 3000)
BOX = np.array([[x, y, z] for x in (0, 300) for y in (0, 200) for z in (0, 250)], float)


def seen_from(eye, target, focal, roll=0., k1=0., centre=None, size=SIZE):
    eye, target = np.asarray(eye, float), np.asarray(target, float)
    forward = (target - eye) / np.linalg.norm(target - eye)
    right = np.cross(forward, (0., 1., 0.))
    right /= np.linalg.norm(right)
    down = np.cross(forward, right)
    c, s = math.cos(roll), math.sin(roll)
    return {'kind': 'perspective', 'size_px': list(size), 'focal_px': focal, 'eye_mm': eye, 'direction': forward,
            'centre_px': centre or [size[0] / 2, size[1] / 2], 'right': c * right + s * down, 'down': c * down - s * right,
            'k1': k1}


def pairs(camera, model, noise=0., seed=1):
    px = photo.project(camera, model)[:, :2]
    if noise:
        px = px + np.random.default_rng(seed).normal(scale=noise, size=px.shape)
    return [{'model': list(map(float, m)), 'px': list(map(float, p))} for m, p in zip(model, px)]


REAL = seen_from((700, 500, 1100), (150, 100, 100), 3200, .1)
FRONT = {'origin': [0, 0, 250], 'normal': [0, 0, 1], 'x_dir': [1, 0, 0]}


class CameraTests(unittest.TestCase):
    def back(self, solved, camera):
        """How far pixels of the picture come back beside their place on the front face, mm."""
        places = np.random.default_rng(3).uniform((0, 0, 250), (300, 200, 250), (40, 3))
        found, _ = photo_to_model(photo.project(camera, places)[:, :2].tolist(), camera=solved, plane=FRONT)
        return max(np.linalg.norm(np.subtract(item['model'], place)) for item, place in zip(found['points'], places))

    def test_eight_points_within_a_pixel_and_back_within_half_a_millimetre(self):
        for eye, focal, roll in (((700, 500, 1100), 3200, .1), ((150, 500, 420), 1800, .3), ((-400, 900, -900), 2500, -.6)):
            camera = seen_from(eye, (150, 100, 100), focal, roll)
            with self.subTest(eye=eye):
                exact, _ = solve_camera(pairs(camera, BOX), size_px=SIZE)
                self.assertEqual(exact['camera']['kind'], 'perspective')
                self.assertLess(exact['max_px'], .01)
                np.testing.assert_allclose(exact['camera']['eye_mm'], eye, atol=.01)
                if eye[2] > 250:
                    self.assertLess(self.back(exact, camera), .001)
                    clicked, _ = solve_camera(pairs(camera, BOX, .4), size_px=SIZE)
                    self.assertLess(clicked['rms_px'], 1.)
                    self.assertLess(self.back(clicked, camera), .5)

    def test_a_flat_target_a_parallel_view_and_a_wide_lens(self):
        flat = np.array([[0, 0, 250], [300, 0, 250], [300, 200, 250], [0, 200, 250]], float)
        found, _ = solve_camera(pairs(REAL, flat), size_px=SIZE)
        self.assertLess(self.back(found, REAL), .01)
        self.assertIn('4 points', found['unchecked'])
        right = np.array([.8, 0., -.6])
        forward = np.cross(right, (.2, -.95, .1))
        forward /= np.linalg.norm(forward)
        view = {'kind': 'orthographic', 'size_px': list(SIZE), 'px_per_mm': 5.5, 'centre_px': [1900, 1600],
                'centre_mm': [150, 100, 125.], 'right': right, 'down': np.cross(forward, right), 'direction': forward}
        found, _ = solve_camera(pairs(view, BOX, .3), size_px=SIZE)
        self.assertEqual(found['camera']['kind'], 'orthographic')
        self.assertAlmostEqual(found['camera']['px_per_mm'], 5.5, delta=.01)
        many = np.vstack([BOX, np.random.default_rng(2).uniform(0, 1, (8, 3)) * (300, 200, 250)])
        for extra, option in (({'k1': -.15}, {'lens': True}), ({'centre': [1400, 1900]}, {'cropped': True})):
            camera = seen_from((700, 500, 1100), (150, 100, 100), 3200, .1, **extra)
            plain, _ = solve_camera(pairs(camera, many), size_px=SIZE)
            told, _ = solve_camera(pairs(camera, many), size_px=SIZE, **option)
            self.assertLess(told['max_px'], .01)
            self.assertLess(self.back(told, camera), .001)
            self.assertGreater(plain['max_px'], 20 * told['max_px'] + .5)

    def test_one_wrong_point_is_named(self):
        points = pairs(REAL, BOX, .3)
        points[3]['px'][0] += 160.
        found, message = solve_camera(points, size_px=SIZE)
        self.assertEqual(found['suspect']['point'], 4)
        self.assertLess(found['suspect']['rms_px_without_it'], 1.)
        self.assertIn('point 4', message)

    def test_a_pixel_meets_the_model_it_shows(self):
        boxes = [{'box': [0, 0, 0, 300, 200, 250], 'name': 'case'}, {'box': [100, 50, 250, 140, 90, 270], 'name': 'knob'}]
        targets = ((120, 70, 270), (20, 180, 250), (300, 100, 100))
        found, _ = photo_to_model(photo.project(REAL, targets)[:, :2].tolist() + [[3990, 5]], camera=REAL, documents=boxes)
        self.assertEqual([item.get('component') for item in found['points']], ['knob', 'case', 'case', None])
        for item, target in zip(found['points'], targets):
            np.testing.assert_allclose(item['model'], target, atol=1e-2)
        np.testing.assert_allclose(found['points'][2]['normal'], (1, 0, 0), atol=1e-6)
        sketch, _ = photo_to_model(photo.project(REAL, targets[1:2])[:, :2].tolist(), camera=REAL, plane=FRONT)
        np.testing.assert_allclose(sketch['points'][0]['on_plane'], (20, 180), atol=1e-2)

    def test_refusals(self):
        line = [{'model': [i, 0, 0], 'px': [10. * i, 5.]} for i in range(6)]
        cases = ((lambda: solve_camera(line, size_px=SIZE), 'POINTS_ON_A_LINE'),
                 (lambda: solve_camera(line[:3], size_px=SIZE), 'TOO_FEW_POINTS'),
                 (lambda: solve_camera(line), 'INVALID_ARGUMENT'),
                 (lambda: photo_to_model([[1, 2]], camera={'focal_px': 3}, plane=FRONT), 'INVALID_CAMERA'),
                 (lambda: photo_to_model([[1, 2]], camera=REAL), 'INVALID_ARGUMENT'),
                 (lambda: solve_camera(pairs(REAL, BOX), image='C:/nowhere.png'), 'INVALID_PATH'))
        for call, code in cases:
            with self.subTest(code=code), self.assertRaises(ProgramError) as raised:
                call()
            self.assertEqual(raised.exception.code, code)


class PictureTests(unittest.TestCase):
    def test_the_model_over_the_photo(self):
        from PIL import Image
        size = (800, 600)
        camera = seen_from((700, 500, 1100), (150, 100, 100), 640, .1, size=size)
        with tempfile.TemporaryDirectory() as folder:
            image = str(Path(folder) / 'photo.png')
            Image.new('RGB', size, (200, 200, 200)).save(image)
            kept = str(Path(folder) / 'camera.json')
            points = pairs(camera, BOX)
            found, _ = solve_camera(points, image=image, save_path=kept, directory=folder)
            self.assertEqual(found['images'][0]['kind'], 'points')
            answer, message = overlay_model(image, [{'box': [0, 0, 0, 300, 200, 250], 'name': 'case'},
                                                    {'box': [0, 0, 2000, 10, 10, 2100], 'name': 'behind'}],
                                            camera_path=kept, directory=folder)
            self.assertEqual((list(answer['colours']), answer['not_in_picture']), (['case'], ['behind']))
            self.assertIn('1 components', message)
            with Image.open(answer['images'][0]['path']) as drawn:
                picture = np.asarray(drawn, float)
            colour = np.array(answer['colours']['case'], float)
            for start, stop in ((1, 3), (1, 5), (5, 7), (7, 6)):       # edges of the box the camera sees
                ends = [photo.project(camera, [BOX[k]])[0, :2] for k in (start, stop)]
                for share in np.linspace(.1, .9, 9):
                    x, y = ends[0] + share * (ends[1] - ends[0])
                    window = picture[int(y) - 2:int(y) + 3, int(x) - 2:int(x) + 3].reshape(-1, 3)
                    self.assertLess(np.abs(window - colour).sum(axis=1).min(), 20., (start, stop, share))
            Image.new('RGB', (400, 300)).save(image)
            with self.assertRaises(ProgramError) as raised:
                overlay_model(image, [{'box': [0, 0, 0, 1, 1, 1]}], camera_path=kept)
            self.assertEqual(raised.exception.code, 'CAMERA_OF_ANOTHER_PICTURE')


PLATE = [(-60, -40), (60, -40), (60, 40), (20, 40), (0, 25), (-60, 40)]


def crooked(degrees=2., squeeze=.99, scale=6., shift=(520., 420.)):
    c, s = math.cos(math.radians(degrees)), math.sin(math.radians(degrees))
    return np.array([[scale * c, scale * squeeze * s, shift[0]], [scale * s, -scale * squeeze * c, shift[1]], [0, 0, 1.]])


class BlueprintTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PIL import Image, ImageDraw
        cls.folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.folder.cleanup)
        state = patch.dict(os.environ, {'LOCALAPPDATA': cls.folder.name})
        state.start()
        cls.addClassCleanup(state.stop)
        shelf = patch.object(drawings, '_shelf', lambda: Path(cls.folder.name) / 'shelf')
        shelf.start()
        cls.addClassCleanup(shelf.stop)
        cls.matrix = crooked()
        picture = Image.new('RGB', (1000, 800), (244, 240, 228))
        draw = ImageDraw.Draw(picture)

        def line(points):
            draw.line([tuple(p) for p in drawings.moved(cls.matrix, points)], fill=(40, 40, 60), width=2)
        line(PLATE + PLATE[:1])
        turn = np.linspace(0, 2 * math.pi, 90)
        line(np.column_stack([-30 + 12 * np.cos(turn), 12 * np.sin(turn)]))
        line([(-55, -30), (30, -30)])                         # drawn, but not in the model
        noise = np.random.default_rng(0).normal(scale=6, size=(800, 1000, 3))
        cls.scan = str(Path(cls.folder.name) / 'scan.png')
        Image.fromarray(np.clip(np.asarray(picture, float) + noise, 0, 255).astype(np.uint8)).save(cls.scan)
        # The model: the plate with the drawn hole and one that is not drawn.
        from manifold3d import CrossSection, Manifold
        body = Manifold.extrude(CrossSection([PLATE]), 10) - Manifold.cylinder(20, 12, 12, 64).translate((-30, 0, -5)) - \
            Manifold.cylinder(20, 6, 6, 64).translate((25, -10, -5))
        mesh = body.to_mesh()
        cls.triangles = np.asarray(mesh.vert_properties)[:, :3][np.asarray(mesh.tri_verts)]

    def points(self, noise, places=((-60, -40), (60, -40), (60, 40), (-60, 40), (20, 40))):
        rng = np.random.default_rng(4)
        return [{'mm': list(p), 'px': (drawings.moved(self.matrix, [p])[0] + rng.normal(scale=noise, size=2)).tolist()}
                for p in places]

    def off(self, name):
        """How far places of the drawing come out beside their mm, at worst."""
        places = np.array([(x, y) for x in np.linspace(-60, 60, 7) for y in np.linspace(-40, 40, 5)])
        matrix = np.array(drawings.kept(name)['matrix'])
        return np.linalg.norm(drawings.moved(np.linalg.inv(matrix), drawings.moved(self.matrix, places)) - places,
                              axis=1).max()

    def test_turned_and_squeezed_is_straightened_within_two_tenths(self):
        found, _ = blueprint('Plate front', self.scan, 'front', self.points(.4))
        self.assertEqual((found['fit'], found['axes']), ('affine', {'right': '+X', 'up': '+Y'}))
        self.assertAlmostEqual(found['turn_deg'], 2., delta=.15)
        self.assertLess(found['max_mm'], .2)
        self.assertLess(self.off('plate front'), .2)
        # Kept under its name: the next call gives the window alone.
        again, _ = blueprint('PLATE front', window=[-45, -15, -15, 15])
        self.assertEqual(again['window'], [-45, -15, -15, 15])
        self.assertNotIn('points', again)

    def test_lines_without_edges_and_edges_without_lines(self):
        blueprint('Compared', self.scan, 'front', self.points(.4))
        with patch('solidworks_mcp.automation.photo_tools.scene_meshes', return_value=({'Plate': self.triangles}, [])):
            found, message = blueprint('Compared', documents=[{'document_path': 'x'}], window=[-70, -50, 70, 50])
        line, = found['lines_without_edge']
        ends = sorted([line['from'], line['to']])
        np.testing.assert_allclose(ends, [(-55, -30), (30, -30)], atol=.5)
        edge, = found['edges_without_line']
        self.assertTrue(all(abs(math.dist(end, (25, -10)) - 6.) < .3 for end in (edge['from'], edge['to'])), edge)
        self.assertIn('1 drawn lines', message)

    def test_points_clicked_roughly_are_refined_on_the_lines(self):
        blueprint('Rough', self.scan, 'front', self.points(4.), fit='affine')
        before = self.off('Rough')
        with patch('solidworks_mcp.automation.photo_tools.scene_meshes', return_value=({'Plate': self.triangles}, [])):
            blueprint('Rough', documents=[{'document_path': 'x'}], window=[-70, -50, 70, 50], refine=True)
        self.assertGreater(before, .6)
        self.assertLess(self.off('Rough'), .25)

    def test_a_slant_a_wrong_point_and_model_points(self):
        places = np.array([(x, y) for x in (-60, 0, 60) for y in (-40, 0, 40)], float)
        slant = np.array([[6., .3, 500.], [.2, -6., 400.], [4e-4, 7e-4, 1.]])
        found = drawings.fit_drawing(places, drawings.moved(slant, places))
        self.assertEqual(found['fit'], 'homography')
        self.assertLess(found['max_mm'], 1e-3)
        px = drawings.moved(self.matrix, places)
        px[5] += (60., 0.)
        self.assertEqual(drawings.fit_drawing(places, px)['suspect']['point'], 6)
        self.assertEqual(drawings.fit_drawing(places[:2], px[:2])['fit'], 'similarity')
        # In the right view the picture runs along -Z.
        mm, _ = drawings.read_points([{'px': [0, 0], 'model': [5, 7, 11]}, {'px': [9, 9], 'mm': [1, 2]}], 'right')
        np.testing.assert_allclose(mm, [(-11, 7), (1, 2)])

    def test_refusals(self):
        cases = ((lambda: blueprint('Never seen'), 'BLUEPRINT_NOT_FOUND'),
                 (lambda: blueprint('../x', self.scan, 'front', self.points(.4)), 'INVALID_ARGUMENT'),
                 (lambda: blueprint('New one', self.scan, 'front'), 'INVALID_ARGUMENT'),
                 (lambda: blueprint('New one', self.scan, 'front', self.points(.4)[:1]), 'TOO_FEW_POINTS'),
                 (lambda: blueprint('New one', self.scan, 'front', self.points(.4)[:2], fit='affine'), 'TOO_FEW_POINTS'))
        for call, code in cases:
            with self.subTest(code=code), self.assertRaises(ProgramError) as raised:
                call()
            self.assertEqual(raised.exception.code, code)


class NoCameraTests(unittest.TestCase):
    """Points no camera could have seen, and pictures of no size: refused in words, not by a Python error."""

    def refusal(self, points, **more):
        with self.assertRaises(ProgramError) as caught:
            solve_camera(points, **more)
        return caught.exception

    def test_the_size_of_a_picture(self):
        points = pairs(REAL, BOX)
        for size in ([0, 0], [1e-9, 2.5], [4000, 3], [4000, 1e12], [float('nan'), 3000]):
            with self.subTest(size=size):
                found = self.refusal(points, size_px=size)
                self.assertEqual((found.code, found.details['argument']), ('INVALID_ARGUMENT', 'size_px'))

    def test_points_of_no_view(self):
        far = [{'model': [1e-9, 1e-9, 1e12], 'px': [1, 1]}, {'model': [1, 1e12, 1e12], 'px': [1, 1]},
               {'model': [2.5, 1e-9, 0], 'px': [0, 90]}, {'model': [1, -1, 1e-9], 'px': [1, 1e-9]}]
        for kind in ('auto', 'perspective', 'orthographic'):
            with self.subTest(kind=kind):
                try:
                    data, _ = solve_camera(far, size_px=SIZE, kind=kind)
                except ProgramError as exc:
                    self.assertIn(exc.code, ('CAMERA_NOT_FOUND', 'TOO_FEW_POINTS'))
                else:
                    self.assertTrue(math.isfinite(data['rms_px']))

    def test_every_try_fails(self):
        with patch('scipy.optimize.least_squares', side_effect=OverflowError('math range error')):
            self.assertEqual(self.refusal(pairs(REAL, BOX), size_px=SIZE).code, 'CAMERA_NOT_FOUND')
        # Four points give eight numbers, a cropped picture with a lens asks for ten.
        self.assertEqual(self.refusal(pairs(REAL, BOX)[:3], size_px=SIZE).code, 'TOO_FEW_POINTS')


class ToolTests(unittest.TestCase):
    CALLS = {'solve_camera': {'points': pairs(REAL, BOX), 'size_px': list(SIZE), 'lens': False},
             'overlay_model': {'image': 'C:/photo.jpg', 'documents': [{'box': [0, 0, 0, 1, 1, 1]}], 'camera': {'kind': 'x'}},
             'photo_to_model': {'px': [[10, 20]], 'camera_path': 'C:/cam.json', 'plane': FRONT},
             'blueprint': {'name': 'Front', 'image': 'C:/scan.png', 'view': 'front', 'refine': True,
                           'points': [{'px': [1, 2], 'mm': [3, 4]}, {'px': [5, 6], 'model': [7, 8, 9]}],
                           'documents': [{'document_path': 'C:/a.SLDPRT'}], 'window': [0, 0, 10, 10]}}

    def test_they_are_expert_tools_without_solidworks(self):
        for name, call in self.CALLS.items():
            with self.subTest(tool=name):
                tool = server._full_tool(name)
                jsonschema.validate(call, tool.inputSchema)
                self.assertLessEqual(len(tool.description), 1024)
                self.assertTrue(server._is_com_free(name, call))
                self.assertFalse(server._is_effectively_mutating(name, call))
                self.assertIn(name, server.EXPERT_CATEGORIES['photo'])

    def test_the_camera_through_the_server(self):
        answer = asyncio.run(server._mcp_call_tool('expert_tools', {
            'action': 'call', 'name': 'solve_camera', 'arguments': self.CALLS['solve_camera']})).structuredContent
        self.assertTrue(answer['success'], answer)
        json.dumps(answer)
        camera = answer['data']['camera']
        plain = asyncio.run(server._mcp_call_tool('expert_tools', {
            'action': 'call', 'name': 'photo_to_model', 'arguments': {
                'px': photo.project(REAL, [(20, 180, 250)])[:, :2].tolist(), 'camera': camera, 'plane': FRONT}}))
        np.testing.assert_allclose(plain.structuredContent['data']['points'][0]['model'], (20, 180, 250), atol=.01)
        refused = asyncio.run(server._mcp_call_tool('expert_tools', {
            'action': 'call', 'name': 'blueprint', 'arguments': {'name': 'No such drawing'}})).structuredContent
        self.assertEqual(refused['error_name'], 'BLUEPRINT_NOT_FOUND')

    def test_an_error_no_handler_expected_is_an_answer(self):
        """29.12.2026: a tool without SolidWorks passed a Python error of its own to the client as it was."""
        call = {'action': 'call', 'name': 'solve_camera', 'arguments': self.CALLS['solve_camera']}
        def broken(points, size_px=None, lens=False):
            raise OverflowError('math range error')
        with patch.object(server.sw_automation, 'solve_camera', broken), self.assertLogs(server.logger, 'ERROR'):
            answer = asyncio.run(server._mcp_call_tool('expert_tools', call)).structuredContent
        self.assertEqual((answer['success'], answer['error_name']), (False, 'INTERNAL_ERROR'))
        self.assertIn('OverflowError', answer['message'])
        self.assertEqual(answer['data']['error']['details']['exception_type'], 'OverflowError')
        self.assertEqual(answer['data']['error']['recommended_actions'][0]['tool'], 'get_executor_status')


if __name__ == '__main__':
    unittest.main()
