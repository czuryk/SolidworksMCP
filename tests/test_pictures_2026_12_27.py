"""Pictures arranged for the one who looks at them (27.12.2026): what may be asked, which half a section cuts, who is
where in a picture, texts beside it, two models with one camera. COM-free; tests/live_pictures.py is the same in
SolidWorks."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import jsonschema
import numpy as np

from solidworks_mcp import server
from solidworks_mcp.automation import compared_view
from solidworks_mcp.automation.arranged_view import Arranged, arrangement, moved_box, section_side
from solidworks_mcp.automation.shape_observation import look_direction, normalize_views, united
from solidworks_mcp.mesh_painter import fitted, front_triangles, paint, projector
from solidworks_mcp.shape_program import ProgramError
from solidworks_mcp.view_labels import anchors, lay_out, owner_map, write_labels


def cube(low, high):
    """The 12 triangles of a box, normals outwards."""
    corner = lambda i, j, k: [(low, high)[bit][axis] for axis, bit in enumerate((i, j, k))]
    faces = [((0, 0, 0), (0, 1, 0), (1, 1, 0), (1, 0, 0)), ((0, 0, 1), (1, 0, 1), (1, 1, 1), (0, 1, 1)),
             ((0, 0, 0), (1, 0, 0), (1, 0, 1), (0, 0, 1)), ((0, 1, 0), (0, 1, 1), (1, 1, 1), (1, 1, 0)),
             ((0, 0, 0), (0, 0, 1), (0, 1, 1), (0, 1, 0)), ((1, 0, 0), (1, 1, 0), (1, 1, 1), (1, 0, 1))]
    return np.array([[corner(*face[a]), corner(*face[b]), corner(*face[c])] for face in faces
                     for a, b, c in ((0, 1, 2), (0, 2, 3))], float)


def shifted(x=0., y=0., z=0.):
    return [1., 0., 0., 0., 1., 0., 0., 0., 1., x / 1000., y / 1000., z / 1000., 1., 0., 0., 0.]


class Asked(unittest.TestCase):
    def refused(self, code='INVALID_ARGUMENT', **options):
        with self.assertRaises(ProgramError) as raised:
            arrangement(**options)
        self.assertEqual(raised.exception.code, code)
        return raised.exception

    def test_nothing_asked_is_nothing(self):
        self.assertEqual(arrangement(), {})
        self.assertEqual(arrangement(hide=[], labels={}, section=None), {})

    def test_what_is_asked_is_checked_and_kept(self):
        asked = arrangement(hide=['Lid', 'Lid'], opaque=['Glass'], explode={'Lid': (0, 30, 0)},
                            section={'axis': 'x', 'offset_mm': 5}, labels={'Lid': ' two\nlines '}, pose={'turn': 30})
        self.assertEqual(asked, {'hide': ['Lid'], 'opaque': ['Glass'], 'explode': {'Lid': [0., 30., 0.]},
                                 'section': {'axis': 'X', 'offset_mm': 5.}, 'labels': {'Lid': 'two lines'},
                                 'pose': {'turn': 30.}})
        self.assertEqual(arrangement(pose={'name': 'folded'})['pose'], 'folded')
        self.assertEqual(arrangement(section={'plane': 'Joint', 'remove': '+'})['section'],
                         {'plane': 'Joint', 'offset_mm': 0., 'remove': '+'})

    def test_a_wrong_option_names_its_argument(self):
        for options in ({'hide': 'Lid'}, {'hide': [3]}, {'explode': {'Lid': [0, 1]}}, {'explode': {'Lid': [0, 1, float('nan')]}},
                        {'section': {'offset_mm': 1}}, {'section': {'axis': 'X', 'plane': 'P'}}, {'section': {'axis': 'Q'}},
                        {'section': {'axis': 'X', 'remove': 'left'}}, {'section': {'axis': 'X', 'offset_mm': '5'}},
                        {'labels': {'Lid': 3}}, {'labels': {'Lid': 'x' * 121}}, {'pose': {'turn': 'far'}}, {'pose': 3}):
            with self.subTest(options=options):
                self.assertEqual(self.refused(**options).details['argument'], next(iter(options)))

    def test_the_schema_takes_every_option(self):
        schema = server._full_tool('observe_model').inputSchema
        call = {'document_path': 'C:/a.SLDASM', 'hide': ['Lid'], 'opaque': ['Glass'], 'explode': {'Lid': [0, 30, 0]},
                'section': {'axis': 'X', 'offset_mm': 5, 'remove': '-'}, 'labels': {'*': ''}, 'pose': {'turn': 30},
                'highlight': ['Lid'], 'compare_with': 'previous'}
        jsonschema.validate(call, schema)
        jsonschema.validate({**call, 'pose': {'name': 'folded'}, 'section': {'plane': 'Joint'}}, schema)
        for wrong in ({'section': {'axis': 'Q'}}, {'explode': {'Lid': [0, 30]}}, {'labels': {'Lid': 5}}, {'hide': []}):
            with self.subTest(wrong=wrong), self.assertRaises(jsonschema.ValidationError):
                jsonschema.validate({**call, **wrong}, schema)

    def test_short_shapes_are_understood(self):
        short = {'document_path': 'C:/a.SLDASM', 'hide': 'Lid', 'pose': 'folded', 'section': 'y', 'labels': True}
        fixed = server._legacy_shapes('observe_model', short)
        self.assertEqual({key: fixed[key] for key in ('hide', 'pose', 'section', 'labels')},
                         {'hide': ['Lid'], 'pose': {'name': 'folded'}, 'section': {'axis': 'Y'}, 'labels': {'*': ''}})
        self.assertEqual(server._legacy_shapes('observe_model', {'labels': ['Lid', 'Pin']})['labels'], {'Lid': '', 'Pin': ''})
        self.assertNotIn('labels', server._legacy_shapes('observe_model', {'labels': False}))
        jsonschema.validate(fixed, server._full_tool('observe_model').inputSchema)

    def test_only_a_section_arranges_a_part(self):
        part = Arranged(None, None, {'section': {'axis': 'X', 'offset_mm': 0.}}, 'C:/a.SLDPRT', assembly=False)
        self.assertEqual(part.summary()['section'], {'axis': 'X', 'offset_mm': 0.})
        for asked in ({'hide': ['Lid']}, {'labels': {'*': ''}}):
            with self.assertRaises(ProgramError) as raised:
                Arranged(None, None, asked, 'C:/a.SLDPRT', assembly=False)
            self.assertEqual(raised.exception.code, 'ASSEMBLY_REQUIRED')


class Where(unittest.TestCase):
    def test_a_section_removes_the_half_towards_the_eye(self):
        front = {'axis': 'Z', 'offset_mm': 0.}
        self.assertFalse(section_side(front, (0, 0, 1), (0, 0, -1)))        # the eye stands at +Z: +Z goes
        self.assertTrue(section_side(front, (0, 0, 1), (0, 0, 1)))          # from behind: -Z goes
        self.assertTrue(section_side({**front, 'remove': '-'}, (0, 0, 1), (0, 0, -1)))
        self.assertFalse(section_side({**front, 'remove': '+'}, (0, 0, 1), (0, 0, 1)))
        self.assertFalse(section_side(front, (0, 0, 1), (1, 0, 0)))         # beside the plane: + goes

    def test_a_moved_box_holds_the_turned_one(self):
        self.assertEqual(moved_box([0, 0, 0, 10, 20, 30], shifted(5, 0, -5)), [5., 0., -5., 15., 20., 25.])
        c = s = 2 ** -.5
        turned = [c, s, 0., -s, c, 0., 0., 0., 1., 0., 0., 0., 1., 0., 0., 0.]
        box = moved_box([-1, -1, 0, 1, 1, 1], turned)
        self.assertAlmostEqual(box[3], 2 ** .5)
        self.assertAlmostEqual(box[1], -2 ** .5)

    def test_boxes_unite_and_views_have_directions(self):
        self.assertEqual(united([{'min': [0, 0, 0], 'max': [1, 1, 1]}, {'min': [-1, 2, 0], 'max': [0, 3, 0]}]),
                         {'min': [-1, 0, 0], 'max': [1, 3, 1]})
        self.assertEqual([look_direction(spec) for spec in normalize_views(['front', {'name': 'top', 'direction': [0, -2, 0],
                                                                                     'up': [0, 0, -1]}])],
                         [[0, 0, -1], [0, -1, 0]])

    def test_the_arrangement_of_a_frame(self):
        arranged = Arranged.__new__(Arranged)
        arranged.hidden, arranged.deltas, arranged.texts, arranged._every = ['Lid-1'], {'Pin-1': shifted(0, 50, 0)}, {}, True
        arranged._program_names = lambda: {'Pin-1': 'pin'}
        facts = [{'name': name, 'bbox': {'min': [0, 0, 0], 'max': [1, 2, 3]}} for name in ('Lid-1', 'Pin-1', 'Box-1')]
        kept = arranged.frame(facts)
        self.assertEqual([fact['name'] for fact in kept], ['Pin-1', 'Box-1'])
        self.assertEqual(kept[0]['bbox'], {'min': [0., 50., 0.], 'max': [1., 52., 3.]})
        self.assertEqual(facts[1]['bbox']['min'], [0, 0, 0])                # what was read stays as read
        self.assertEqual(arranged.texts, {'Pin-1': 'pin', 'Box-1': 'Box-1'})
        arranged.hidden = ['Lid-1', 'Pin-1', 'Box-1']
        with self.assertRaises(ProgramError):
            arranged.frame(facts)


class Painted(unittest.TestCase):
    """What stands in front is seen in front: the far-to-near drawing by middles was wrong for an assembly."""

    def setUp(self):
        # A long bar behind a small screw head: the middle of the long triangles is nearer than the head at some views.
        self.meshes = {'bar': cube((-100, -10, -10), (100, 10, 10)), 'head': cube((-3, -3, 10), (3, 3, 14)),
                       'inner': cube((40, -5, -5), (50, 5, 5))}
        every = np.concatenate([mesh.reshape(-1, 3) for mesh in self.meshes.values()])
        self.mapping = fitted(every, (0, 0, -1), (0, 1, 0), 400)

    def at(self, point, forward=(0, 0, -1), mapping=None):
        x, y, _ = projector(mapping or self.mapping, forward)(np.array([point], float))[0]
        return int(y), int(x)

    def test_the_nearest_part_is_shown(self):
        colours = {'bar': (200, 200, 200), 'head': (200, 0, 0), 'inner': (0, 0, 200)}
        image, owner = paint(self.meshes, colours, self.mapping, (0, 0, -1), 400)
        self.assertEqual(owner[self.at((0, 0, 14))], 1)
        self.assertEqual(owner[self.at((45, 0, 0))], 0)                     # inside the bar: hidden
        self.assertEqual(owner[self.at((0, 9, 0))], 0)
        self.assertEqual(owner[5, 5], -1)
        self.assertEqual(image.getpixel((5, 5)), (255, 255, 255))
        red = image.getpixel(self.at((0, 0, 14))[::-1])
        self.assertGreater(red[0], 100)
        self.assertLess(red[1], 40)

    def test_a_section_shows_what_was_inside(self):
        cut = lambda points: points[:, 2] <= 0.
        _, owner = paint(self.meshes, dict.fromkeys(self.meshes, (200, 200, 200)), self.mapping, (0, 0, -1), 400, cut,
                         (0, 0, 1))
        self.assertEqual(owner[self.at((45, 0, 0))], 2)
        self.assertEqual(owner[self.at((0, 0, 0))], 0)                      # the head is cut away

    def test_the_cut_of_a_part_that_stands_on_another_is_its_own(self):
        # Through the cut one sees the bottom of the block from inside; the plate it stands on lies at the same depth.
        meshes = {'plate': cube((-20, -20, -4), (20, 20, 0)), 'block': cube((-10, -10, 0), (10, 10, 20))}
        forward = (-1, 0, -1)
        mapping = fitted(np.concatenate([mesh.reshape(-1, 3) for mesh in meshes.values()]), forward, (0, 1, 0), 400)
        _, owner = paint(meshes, dict.fromkeys(meshes, (200, 200, 200)), mapping, forward, 400,
                         lambda points: points[:, 0] <= 0., (1, 0, 0))
        for y in (-8, -3, 2, 7):
            for z in (2, 8, 14, 18):
                self.assertEqual(owner[self.at((0, y, z), forward, mapping)], 1, (y, z))
            self.assertEqual(owner[self.at((0, y, -2), forward, mapping)], 0, y)

    def test_small_and_large_triangles_agree(self):
        one = cube((-100, -10, -10), (100, 10, 10))
        fine = one
        for _ in range(4):
            a, b, c = fine[:, 0], fine[:, 1], fine[:, 2]
            ab, bc, ca = (a + b) / 2, (b + c) / 2, (c + a) / 2
            fine = np.concatenate([np.stack(t, axis=1) for t in ((a, ab, ca), (ab, b, bc), (ca, bc, c), (ab, bc, ca))])
        project = projector(self.mapping, (0, 0, -1))
        rough, exact = (front_triangles(mesh, project, (400, 400)) >= 0 for mesh in (one, fine))
        self.assertEqual(np.count_nonzero(rough), 360 * 36)                 # 200 x 20 mm at 1.8 px/mm
        self.assertLess(np.count_nonzero(rough != exact), 850)              # the rim alone (two of 360 px, two of 36)

    def test_three_parts_of_one_colour_get_each_its_own_label(self):
        meshes = [cube((-50, -10, 0), (-30, 10, 5)), cube((-10, -10, 0), (10, 10, 5)), cube((30, -10, 0), (50, 10, 5))]
        mapping = fitted(np.concatenate([mesh.reshape(-1, 3) for mesh in meshes]), (0, 0, -1), (0, 1, 0), 900)
        owner, scale = owner_map(meshes, mapping, (0, 0, -1), (900, 900))
        found = anchors(owner, scale, 3)
        for index, x in enumerate((-40, 0, 40)):
            row, col = self.at((x, 0, 5), mapping=mapping)
            self.assertAlmostEqual(found[index][0], col, delta=6)
            self.assertAlmostEqual(found[index][1], row, delta=6)

    def test_a_part_behind_another_has_no_place(self):
        owner, scale = owner_map(list(self.meshes.values()), self.mapping, (0, 0, -1), (400, 400))
        self.assertEqual(sorted(anchors(owner, scale, 3)), [0, 1])

    def test_texts_stand_apart_beside_the_picture(self):
        from PIL import Image
        points = {f'p{index}': (100 + index, 200 + index) for index in range(12)}
        points['right'] = (390, 5)
        placed = lay_out(points, 400, 400, 20)
        left = sorted(y for side, y in placed.values() if side == 'left')
        self.assertEqual(len(left), 12)
        self.assertTrue(all(b - a >= 20 - 1e-6 for a, b in zip(left, left[1:])))
        self.assertTrue(left[0] >= 0 and left[-1] <= 400)
        self.assertEqual(placed['right'][0], 'right')
        picture = Image.new('RGB', (400, 400), (90, 90, 90))
        done, added = write_labels(picture, {'a': (100, 100), 'b': (300, 300)}, {'a': 'Κάλυμμα', 'b': 'Screw M3×8'})
        self.assertGreater(added, 0)
        self.assertGreater(done.width, 400 + added)
        self.assertEqual(done.getpixel((added + 200, 200)), (90, 90, 90))   # nothing covers the model
        self.assertEqual(write_labels(picture, {}, {}), (picture, 0))


class Compared(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def test_what_stands_on_the_other_side(self):
        part, program = self.folder / 'a.SLDPRT', self.folder / 'a.py'
        part.write_bytes(b'x')
        program.write_text("model.prism('A', [(0, 0), (10, 0), (10, 10), (0, 10)], 5)\n", encoding='utf-8')
        self.assertEqual(compared_view.other_side(str(part), str(part))['kind'], 'document')
        self.assertEqual(compared_view.other_side(str(part), str(program))['kind'], 'program')
        for value, code in ((str(self.folder / 'none.SLDPRT'), 'DOCUMENT_NOT_FOUND'), (3, 'INVALID_ARGUMENT'),
                            ('', 'INVALID_ARGUMENT'), ('previous', 'NO_HISTORY')):
            with self.subTest(value=value), self.assertRaises(ProgramError) as raised:
                compared_view.other_side(str(part), value)
            self.assertEqual(raised.exception.code, code)
        with self.assertRaises(ProgramError) as raised:
            compared_view.other_side(str(self.folder / 'a.SLDASM'), 'previous')
        self.assertEqual(raised.exception.code, 'INVALID_ARGUMENT')

    def test_a_program_is_drawn_from_its_draft(self):
        program = self.folder / 'a.py'
        program.write_text("model.prism('A', [(0, 0), (10, 0), (10, 10), (0, 10)], 5)\n", encoding='utf-8')
        found = compared_view.program_meshes(str(program), str(self.folder))
        self.assertEqual(list(found), ['draft'])
        points = found['draft'].reshape(-1, 3)
        self.assertEqual((points.min(axis=0).tolist(), points.max(axis=0).tolist()), ([0, 0, -2.5], [10, 10, 2.5]))

    def test_an_assembly_program_keeps_its_components(self):
        program = self.folder / 'b.py'
        block = "model.prism('A', [(0, 0), (10, 0), (10, 10), (0, 10)], 4)\n"
        program.write_text("asm = assembly('Pair')\n" + ''.join(
            f"asm.part_from_program({name!r}, code={block!r}, output_path={name + '.SLDPRT'!r}, at=({x}, 0, 0), fixed=True)\n"
            for name, x in (('one', 0), ('two', 50))), encoding='utf-8')
        found = compared_view.program_meshes(str(program), str(self.folder))
        self.assertEqual(sorted(found), ['one', 'two'])
        self.assertAlmostEqual(float(found['two'].reshape(-1, 3)[:, 0].max()), 60.)

    def test_another_window_is_brought_to_the_same_scale(self):
        from PIL import Image, ImageDraw
        wanted = {'px_per_mm': 4., 'centre_mm': [0, 0, 0], 'centre_px': [100., 100.], 'right': [1, 0, 0], 'down': [0, -1, 0]}
        other = {**wanted, 'px_per_mm': 2., 'centre_mm': [5, 0, 0], 'centre_px': [90., 110.]}
        picture = Image.new('RGB', (200, 200), 'white')
        # A square of 10 mm around the origin, as the other window shows it.
        x, y = 90 - 5 * 2, 110
        ImageDraw.Draw(picture).rectangle([x - 10, y - 10, x + 9, y + 9], fill=(0, 0, 0))
        shown = np.asarray(compared_view.rescaled(picture, other, wanted).convert('L')) < 128
        rows, cols = np.nonzero(shown)
        self.assertAlmostEqual(cols.min(), 80, delta=1.5)
        self.assertAlmostEqual(cols.max(), 119, delta=1.5)
        self.assertAlmostEqual(rows.min(), 80, delta=1.5)
        self.assertAlmostEqual(rows.max(), 119, delta=1.5)
        self.assertIs(compared_view.rescaled(picture, wanted, wanted), picture)

    def test_fit_content_cuts_both_sides_alike(self):
        from PIL import Image, ImageDraw
        from solidworks_mcp.automation.shape_service import content_rectangle
        part, other = self.folder / 'a.SLDPRT', self.folder / 'b.SLDPRT'
        part.write_bytes(b'x')
        other.write_bytes(b'x')

        def observe_one(path, box, directory, main):
            Path(directory).mkdir(parents=True, exist_ok=True)
            file = Path(directory) / 'front.png'
            picture = Image.new('RGB', (400, 400), 'white')
            # The document reaches from 150 to 250, the other one from 180 to 300.
            ImageDraw.Draw(picture).rectangle([150, 190, 249, 209] if main else [180, 190, 299, 219], fill=(0, 0, 0))
            picture.save(file)
            return {'bbox_mm': box, 'images': [{'view': 'front', 'path': str(file), 'mapping': {
                'px_per_mm': 2., 'centre_mm': [0, 0, 0], 'centre_px': [200., 200.], 'right': [1, 0, 0], 'down': [0, -1, 0]}}]}
        automation = SimpleNamespace(open_document_at=lambda path: object())
        box = {'min': [0, 0, 0], 'max': [10, 10, 10]}
        with patch.object(compared_view, 'model_box', lambda automation, path: box):
            _, images, _ = compared_view.compared(automation, observe_one, str(part), str(other), ['front'], 400,
                                                  str(self.folder / 'out'), crop=content_rectangle)
        frame, = images
        self.assertEqual(frame['crop_px'], [134, 174, 316, 236])
        width = 316 - 134
        self.assertEqual(frame['size_px'][0], 2 * width + compared_view.GAP_PX)
        head = frame['size_px'][1] - (236 - 174)
        self.assertEqual(frame['mapping']['centre_px'], [200 - 134, 200 - 174 + head])
        with Image.open(frame['path']) as picture:
            shown = np.asarray(picture.convert('L'))[head:] < 128
        columns = np.nonzero(shown.any(axis=0))[0]
        left = columns[columns < width]
        right = columns[columns >= width + compared_view.GAP_PX] - width - compared_view.GAP_PX
        self.assertEqual((left.min() + 134, right.min() + 134), (150, 180))      # one place, one column on both sides

    def test_options_that_arrange_one_model_are_named(self):
        from solidworks_mcp.automation import SolidWorksAutomation
        part = self.folder / 'a.SLDPRT'
        part.write_bytes(b'x')
        automation = SolidWorksAutomation()
        answer = automation.observe_model(document_path=str(part), compare_with='previous', components=['A'],
                                          color_by='body', fit='content')
        self.assertFalse(answer['success'])
        self.assertIn('compare_with does not go with components, color_by:', json.dumps(answer))
        # fit goes with it: the next thing missing is the kept state.
        answer = automation.observe_model(document_path=str(part), compare_with='previous', fit='content')
        self.assertIn('No earlier state', json.dumps(answer))

    def test_both_sides_are_framed_by_both_boxes(self):
        from PIL import Image
        part, other = self.folder / 'a.SLDPRT', self.folder / 'b.SLDPRT'
        part.write_bytes(b'x')
        other.write_bytes(b'x')
        calls = []
        boxes = {str(part): {'min': [0, 0, 0], 'max': [10, 10, 10]}, str(other): {'min': [0, 0, 0], 'max': [40, 10, 10]}}

        def observe_one(path, box, directory, main):
            calls.append((path, box, main))
            Path(directory).mkdir(parents=True, exist_ok=True)
            file = Path(directory) / 'front.png'
            Image.new('RGB', (100, 100), 'red' if main else 'blue').save(file)
            return {'bbox_mm': united([boxes[path], box]), 'images': [{'view': 'front', 'path': str(file), 'mapping': {
                'px_per_mm': 2., 'centre_mm': [20, 5, 5], 'centre_px': [50., 50.], 'right': [1, 0, 0], 'down': [0, -1, 0]}}]}
        automation = SimpleNamespace(open_document_at=lambda path: object())
        before, compared_view.model_box = compared_view.model_box, lambda automation, path: boxes[path]
        try:
            data, images, what = compared_view.compared(automation, observe_one, str(part), str(other), ['front'], 100,
                                                        str(self.folder / 'out'))
        finally:
            compared_view.model_box = before
        self.assertEqual([(path, box) for path, box, _ in calls], [
            (str(part), boxes[str(other)]), (str(other), {'min': [0, 0, 0], 'max': [40, 10, 10]})])
        with Image.open(images[0]['path']) as picture:
            self.assertEqual(picture.getpixel((50, picture.height - 10)), (255, 0, 0))
            self.assertEqual(picture.getpixel((picture.width - 10, picture.height - 10)), (0, 0, 255))
            self.assertEqual(images[0]['size_px'], list(picture.size))
        self.assertEqual((what['with'], what['kind']), ('b.SLDPRT', 'document'))
        self.assertFalse((self.folder / 'out' / 'other').exists())


if __name__ == '__main__':
    unittest.main()
