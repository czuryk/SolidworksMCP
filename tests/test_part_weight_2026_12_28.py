"""The weight of a part: faces foretold by the draft, megabytes and faces in the answers, model.channel and pipes of
cylinders and tori."""
import math
import tempfile
import unittest
from pathlib import Path

from solidworks_mcp import channels, face_count, part_weight
from solidworks_mcp.automation import SolidWorksAutomation
from solidworks_mcp.shape_checks import program_warnings
from solidworks_mcp.shape_draft import draft_components
from solidworks_mcp.shape_program import ProgramError, run_program

BAR = "bar = model.prism('Bar', [(-50, -10), (50, -10), (50, 10), (-50, 10)], 6)\n"
# What SolidWorks made of the same programs (tests/live_pipes.py, 28.12.2026).
WAY = ('[(-60, 0, 0), (-44, 0, 0), (-36, 0, 6), (-28, 0, -6), (-20, 0, 6), (-12, 0, -6), (-4, 0, 6), (4, 0, -6), '
       '(12, 0, 6), (20, 0, -6), (28, 0, 0), (60, 0, 0)]')
LONG_BAR = "bar = model.prism('Bar', [(-50, -3), (50, -3), (50, 3), (-50, 3)], 20)\n"


def faces(code, values=None):
    program = run_program(code, values)
    return face_count.predicted_faces(program, draft_components(program))


def analyze(code, **arguments):
    return SolidWorksAutomation().execute_model_code(code=code, mode='analyze', **arguments)


class PredictedFacesTests(unittest.TestCase):
    def test_primitives(self):
        """Counts measured on parts SolidWorks built."""
        square = '[(0, 0), (4, 0), (4, 4), (0, 4)]'
        for count, code in (
                (6, "model.prism('A', [(0, 0), (9, 0), (9, 5), (0, 5)], 3)"),
                (10, "model.rounded_prism('A', 20, 10, 4, 3)"),
                (6, "model.rounded_prism('A', 20, 10, 4, 0)"),
                (5, "model.revolve('A', [(0, 5), (4, 5), (6, 3), (9, 3)])"),
                (4, "model.revolve('A', [(0, 5), (4, 5), (4, 7), (0, 7)], closed=True)"),
                (3, "model.tube('A', [(0, 0, 0), (10, 0, 0)], 2)"),
                (8, "model.tube('A', [(0, 0, 0), (10, 0, 0), (20, 10, 0), (30, 10, 5)], 2)"),
                (7, "model.pipe('A', [(0, 0, 0), (10, 0, 0), (20, 10, 0), (30, 10, 5)], 1, 3)"),
                (3, "model.helix('A', 6, 3, 4, 0.8)"),
                (3, "model.variable_tube('A', [(0, 0, 0), (10, 0, 0), (20, 5, 0)], [2, 3, 2])"),
                (1, "model.ellipsoid('A', (4, 5, 6))"),
                (2, "model.dome('A', 5, 3)"),
                (3, "model.sectioned_solid('A', [(0, 3, 4), (5, 4, 5), (9, 2, 2)])"),
                (6, "model.loft('A', [{'at': 0, 'points': %s}, {'at': 5, 'points': %s}])" % (square, square)),
                (10, "model.loft('A', [{'at': 0, 'points': %s}, {'at': 3, 'points': %s}, "
                     "{'at': 6, 'points': [(1, 1), (3, 1), (3, 3), (1, 3)]}], spans='linear')" % (square, square)),
                (6, "o = model.outline('O', 'Front', [('line', (0, 0), (10, 0)), ('arc', (10, 0), (12, 2), (10, 4)), "
                    "('line', (10, 4), (0, 4)), ('line', (0, 4), (0, 0))])\nmodel.extrude('A', o, depth=3)"),
                (3, "model.extrude('A', model.outline('O', 'Front', [('circle', (0, 0), 5)]), depth=3)")):
            self.assertEqual(faces(code), {'A': count}, code)

    def test_as_solidworks_built_them(self):
        """The bar of tests/live_pipes.py: 27 faces with the pipe, 28 with the tube."""
        cut = "model.combine('Body', [bar, cut], operation='difference')"
        self.assertEqual(faces(LONG_BAR + f"cut = model.pipe('C', {WAY}, 0.75, 2)\n" + cut), {'Body': 27})
        self.assertEqual(faces(LONG_BAR + f"cut = model.tube('C', {WAY}, 0.75)\n" + cut), {'Body': 28})

    def test_booleans_copies_and_flush_faces(self):
        # A pin in the middle of the top: one face more for its end, one for its side.
        pin = BAR + "pin = model.tube('Pin', [(0, 0, 0), (0, 0, 9)], 2)\nmodel.combine('Body', [bar, pin])"
        self.assertEqual(faces(pin), {'Body': 8})
        # Beside each other in one plane: four pairs of faces become four faces.
        flush = BAR + ("more = model.prism('More', [(50, -10), (70, -10), (70, 10), (50, 10)], 6)\n"
                       "model.combine('Body', [bar, more])")
        self.assertEqual(faces(flush), {'Body': 6})
        # A row of copies makes its faces as often as it stands there; a slot through the row cuts nothing in two.
        row = BAR + ("hole = model.tube('Hole', [(-40, 0, -9), (-40, 0, 9)], 2)\n"
                     "more = model.pattern('More', [hole], count=9, step=(10, 0, 0))\n"
                     "model.combine('Body', [bar, hole, more], operation='difference')")
        self.assertEqual(faces(row), {'Body': 15})
        # A groove across the middle of a round bar: its side is in two pieces.
        turned = ("rod = model.tube('Rod', [(0, 0, 0), (40, 0, 0)], 5)\n"
                  "ring = model.revolve('Ring', [(18, 4), (22, 4), (22, 9), (18, 9)], axis='X', closed=True)\n"
                  "model.combine('Body', [rod, ring], operation='difference')")
        self.assertEqual(faces(turned), {'Body': 7})

    def test_who_makes_them(self):
        code = BAR + ("ribs = [model.prism(f'Rib{k}', [(4 * k - 40, -8), (4 * k - 38, -8), (4 * k - 38, 8), (4 * k - 40, 8)], "
                      "2, center=(0, 0, 4)) for k in range(10)]\nmodel.combine('Body', [bar, *ribs])")
        program = run_program(code)
        makers = face_count.face_makers(program, draft_components(program))['Body']
        self.assertEqual(makers['Rib0'], 5)
        self.assertEqual(sum(makers.values()), 56)
        self.assertEqual(part_weight.sources(program, draft_components(program))['Rib9'], 5)

    def test_answers(self):
        data = analyze(BAR)['data']
        self.assertEqual(data['draft']['predicted_faces'], {'Bar': 6})
        from solidworks_mcp.shape_responses import compact_analysis
        self.assertEqual(compact_analysis(data)['draft']['predicted_faces'], {'Bar': 6})
        self.assertNotIn('predicted_faces', analyze("model.plane('P', origin=(0, 0, 0), normal=(0, 0, 1))")['data']['draft'])

    def test_an_edit_labels_only_what_it_changed(self):
        code = BAR + "pin = model.tube('Pin', [(0, 0, 0), (0, 0, {})], 2)\nmodel.combine('Body', [bar, pin])"
        faces(code.format(9))
        known = set(face_count._tables)
        faces(code.format(11))
        self.assertEqual(len(set(face_count._tables) - known), 1)


class WeightTests(unittest.TestCase):
    def test_numbers_of_an_answer(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'a.SLDPRT'
            path.write_bytes(b'0' * 1_300_000)
            native = {'components': {'Bar': {'face_count': 0, 'consumed_by': 'Body', 'bodies': []},
                                     'Body': {'face_count': 27, 'bodies': ['Body']},
                                     'Lid': {'face_count': 6, 'bodies': ['Lid']}}}
            self.assertEqual(part_weight.standing(path, native), {'file_mb': 1.3, 'faces': 33})
            entries, warnings = part_weight.built(path, native, {'nodes': []}, {'file_mb': 1.2, 'faces': 30})
            self.assertEqual((entries, warnings), ({'file_mb': {'before': 1.2, 'after': 1.3},
                                                    'faces': {'before': 30, 'after': 33}}, []))
            self.assertEqual(part_weight.built(path, native, {'nodes': []})[0],
                             {'file_mb': {'after': 1.3}, 'faces': {'after': 33}})
            # A part with nothing to weigh, a file that is gone: no numbers, no error.
            self.assertEqual(part_weight.built(Path(folder) / 'none', {}, {'nodes': []}), ({}, []))

    def test_jumps(self):
        """1.2 to 23.6 MB and 600 to 1494 faces of the report."""
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'a.SLDPRT'
            path.write_bytes(b'0' * 23_600_000)
            program = run_program(LONG_BAR + f"cut = model.tube('Wire', {WAY}, 0.75)\n"
                                  "model.combine('Body', [bar, cut], operation='difference')")
            native = {'components': {'Body': {'face_count': 1494, 'bodies': ['Body']}}}
            _, warnings = part_weight.built(path, native, program, {'file_mb': 1.2, 'faces': 600},
                                            draft_components(program))
            self.assertEqual([item['code'] for item in warnings], ['FACE_COUNT_JUMP', 'FILE_SIZE_JUMP'])
            self.assertEqual((warnings[0]['before'], warnings[0]['after']), (600, 1494))
            self.assertEqual(warnings[0]['faces_by_component'], {'Wire': 22, 'Bar': 6})
            self.assertEqual(warnings[1]['components'], ['Wire'])
            self.assertIn('model.pipe', warnings[1]['action'])
            for after in ({'faces': 1100}, {'faces': 40, 'file_mb': 2.}):      # not twice; twice, but little
                low = {'components': {'Body': {'face_count': after['faces'], 'bodies': ['Body']}}}
                path.write_bytes(b'0' * int(1e6 * after.get('file_mb', 1.2)))
                before = {'file_mb': .5, 'faces': 600 if after['faces'] > 600 else 15}
                self.assertEqual(part_weight.built(path, low, program, before)[1], [])

    def test_spline_sweeps(self):
        code = ("model.tube('Straight', [(0, 0, 0), (9, 0, 0)], 1)\nmodel.tube('Bent', [(0, 0, 0), (9, 0, 0), (20, 9, 0)], 1)\n"
                "model.pipe('Pipe', [(0, 20, 0), (19, 20, 0), (30, 29, 0)], 1, 3)\nmodel.helix('Coil', 6, 3, 4, 0.8)\n"
                "model.variable_tube('Cone', [(0, 40, 0), (10, 40, 0), (20, 45, 0)], [2, 3, 2])")
        self.assertEqual(part_weight.spline_sweeps(run_program(code)), ['Bent', 'Coil', 'Cone'])
        old = run_program(code, recipe_versions={'Pipe': 'pipe_path_chord_v2'})
        self.assertIn('Pipe', part_weight.spline_sweeps(old))

    def test_a_plan_foretells_a_jump(self):
        code = BAR + ("ribs = [model.prism(f'Rib{k}', [(k - 40, -8), (k - 39.5, -8), (k - 39.5, 8), (k - 40, 8)], 2, "
                      "center=(0, 0, 4)) for k in range(80)]\nmodel.combine('Body', [bar, *ribs])")
        program, draft = run_program(code), analyze(code)['data']['draft']
        entries, warnings = part_weight.planned(program, draft, {'components': {'Bar': {'face_count': 6}}})
        self.assertEqual(entries, {'faces': {'now': 6, 'predicted': 406}})
        self.assertEqual((warnings[0]['code'], warnings[0]['predicted'], warnings[0]['after']), ('FACE_COUNT_JUMP', True, 406))
        self.assertEqual(warnings[0]['faces_by_component']['Bar'], 6)
        self.assertIn('Rib0', warnings[0]['components'])
        self.assertEqual(part_weight.planned(program, draft, {'components': {'Body': {'face_count': 400}}}),
                         ({'faces': {'now': 400, 'predicted': 406}}, []))
        # A part saved without face counts, a draft that leaves a body out: nothing is claimed.
        self.assertEqual(part_weight.planned(program, draft, {'components': {'Body': {}}}), ({}, []))
        self.assertEqual(part_weight.planned(program, {**draft, 'predicted_faces': {}},
                                             {'components': {'Body': {'face_count': 6}}}), ({}, []))

    def test_compact_answer(self):
        from solidworks_mcp.shape_responses import compact_mutation
        data = {'status': 'NATIVE_GEOMETRY_UPDATED', 'file_mb': {'before': 1.2, 'after': 1.3}, 'faces': {'after': 33}}
        self.assertEqual({key: compact_mutation(data)[key] for key in ('file_mb', 'faces')},
                         {'file_mb': {'before': 1.2, 'after': 1.3}, 'faces': {'after': 33}})


class ChannelTests(unittest.TestCase):
    def code(self, line):
        return BAR + f"model.channel('Wire', bar, {line})"

    def solid(self, line):
        program = run_program(self.code(line))
        return draft_components(program)['Wire']['solid']

    def refused(self, code, line, *words):
        with self.assertRaises(ProgramError) as caught:
            run_program(self.code(line))
        self.assertEqual(caught.exception.code, code)
        for word in words:
            self.assertIn(word, str(caught.exception))

    def test_volume_of_a_straight_channel(self):
        for ends, area in (('round', 40 * 2 + math.pi), ('flat', 40 * 2)):
            solid = self.solid(f"[(-20, 0, 3), (20, 0, 3)], 2, 1.5, ends='{ends}'")
            self.assertAlmostEqual(100 * 20 * 6 - solid.volume(), 1.5 * area, delta=.02)

    def test_volume_of_a_bent_channel(self):
        # Two runs with a quarter bend of radius 5: the middle line is 40 - 10 + pi * 5 / 2 long.
        solid = self.solid("[(-30, -5, 3), (-10, -5, 3), (-10, 15, 3)], 2, 1.5, bend_radius=5, ends='flat'")
        middle = 15 + math.pi * 5 / 2 + (10 + 5 - 5)          # it runs out over the edge at y = 10
        self.assertAlmostEqual(100 * 20 * 6 - solid.volume(), 1.5 * 2 * middle, delta=.05)

    def test_only_planes_and_cylinders(self):
        program = run_program(self.code('[(-60, 0, 3), (-20, 0, 3), (-20, 5, 3), (20, 5, 3)], 1.6, 2'))
        outline = next(node for node in program['nodes'] if node['id'] == 'Wire_Outline')
        self.assertEqual({item['kind'] for item in outline['geometry']['segments']}, {'line', 'arc'})
        self.assertEqual([node['kind'] for node in program['nodes']], ['prism', 'plane', 'outline', 'extrude'])
        # The bar has 7 left of 6: the channel runs out at one end; 3 runs and 2 bends with two walls each, its end, floor.
        self.assertEqual(face_count.predicted_faces(program, draft_components(program)), {'Wire': 18})

    def test_every_face_of_a_turned_body(self):
        """The way into the body is found on any side of it."""
        for points, into in (('[(-20, 0, 3), (20, 0, 3)]', (0, 0, -1)), ('[(-20, 0, -3), (20, 0, -3)]', (0, 0, 1)),
                             ('[(-20, 10, 0), (20, 10, 0)]', (0, -1, 0)), ('[(50, -5, 0), (50, 5, 0)]', (-1, 0, 0))):
            program = run_program(self.code(f'{points}, 1, 1'))
            self.assertEqual(tuple(program['recipes'][0]['into']), into)
            self.assertLess(draft_components(program)['Wire']['solid'].volume(), 12000 - 9)
        slanted = ("a = model.plane('P', origin=(0, 0, 0), normal=(0, 1, 1))\n"
                   "o = model.outline('O', a, [('line', (-20, -10), (20, -10)), ('line', (20, -10), (20, 10)), "
                   "('line', (20, 10), (-20, 10)), ('line', (-20, 10), (-20, -10))])\n"
                   "plate = model.extrude('Plate', o, depth=5)\n")
        s = 5 / math.sqrt(2)
        program = run_program(slanted + f"model.channel('Wire', plate, [(-10, {s!r}, {s!r}), (10, {s!r}, {s!r})], 2, 1)")
        self.assertAlmostEqual(40 * 20 * 5 - draft_components(program)['Wire']['solid'].volume(), 40 + math.pi, delta=.02)

    def test_bends_that_fit(self):
        self.assertAlmostEqual(channels.fitting_bend([(0, 0), (10, 0), (10, 30)], 2), 2)
        # A step of 3 between two right angles: both bends share it.
        self.assertAlmostEqual(channels.fitting_bend([(0, 0), (10, 0), (10, 3), (20, 3)], 2), 1.5)
        self.assertAlmostEqual(run_program(self.code('[(-30, 0, 3), (-20, 0, 3), (-20, 3, 3), (0, 3, 3)], 2, 1'))[
            'recipes'][0]['bend_radius_mm'], 1.5)

    def test_refusals(self):
        self.refused('CHANNEL_BEND_TOO_TIGHT', '[(-40, 0, 3), (-20, 0, 3), (-20, 1, 3), (0, 1, 3)], 3, 2', '0.5 mm')
        self.refused('CHANNEL_BEND_TOO_TIGHT', '[(-40, 0, 3), (-20, 0, 3), (-20, 6, 3)], 2, 2, bend_radius=0.5')
        self.refused('CHANNEL_BEND_TOO_LONG', '[(-40, 0, 3), (-20, 0, 3), (-20, 6, 3), (0, 6, 3)], 2, 2, bend_radius=4')
        self.refused('CHANNEL_OFF_SURFACE', '[(-40, 0, 1), (40, 0, 1)], 2, 1', 'direction')
        self.refused('CHANNEL_NOT_FLAT', '[(-40, 0, 3), (40, 0, 3), (45, 0, 2)], 2, 1', 'model.pipe', 'point 3')
        self.refused('INVALID_PATH', '[(-40, 0, 3)], 2, 1')
        self.refused('INVALID_NUMBER', '[(-40, 0, 3), (40, 0, 3)], 0, 1')
        self.refused('INVALID_RECIPE', "[(-40, 0, 3), (40, 0, 3)], 2, 1, ends='square'")
        self.refused('INVALID_RECIPE', '[(-40, 0, 3), (40, 0, 3), (0, 5, 3), (-40, 0, 3)], 2, 1', 'two loops')

    def test_direction_given(self):
        inside = run_program(self.code('[(-40, 0, 1), (40, 0, 1)], 2, 1, direction=(0, 0, 3)'))
        self.assertEqual(inside['recipes'][0]['into'], [0., 0., 1.])

    def warned(self, line, more=''):
        program = run_program(self.code(line) + more)
        return [item for item in program_warnings(program, draft_components(program)) if item['code'] == 'WALL_TOO_THIN']

    def test_smallest_wall(self):
        self.assertEqual(self.warned('[(-40, 0, 3), (40, 0, 3)], 1.6, 5'), [])           # 1 mm left
        under = self.warned('[(-40, 0, 3), (40, 0, 3)], 1.6, 5.5')
        self.assertEqual((under[0]['component'], under[0]['thickness_mm']), ('Wire', .5))
        self.assertAlmostEqual(under[0]['at_mm'][2], -2.5, places=2)
        beside = self.warned('[(-40, 8, 3), (40, 8, 3)], 3, 2')
        self.assertAlmostEqual(beside[0]['thickness_mm'], .5, places=3)
        self.assertEqual(self.warned('[(-40, 8, 3), (40, 8, 3)], 3, 2, min_wall=0'), [])
        self.assertEqual(self.warned('[(-40, 8, 3), (40, 8, 3)], 3, 2, min_wall=0.45'), [])
        # A thin wall somewhere else is not the business of the channel; the body it ends up in is named.
        other = "\nlid = model.prism('Lid', [(-50, 30), (50, 30), (50, 40), (-50, 40)], 0.4)"
        self.assertEqual(self.warned('[(-40, 0, 3), (40, 0, 3)], 1.6, 2', other), [])
        cut = "\nhole = model.tube('Hole', [(-20, 2, 2), (20, 2, 2)], 0.9)\nmodel.combine('Body', ['Wire', hole], operation='difference')"
        found = self.warned('[(-40, 0, 3), (40, 0, 3)], 1.6, 2', cut)
        self.assertEqual((found[0]['component'], found[0]['body']), ('Wire', 'Body'))
        self.assertIn('of Body', found[0]['message'])

    def test_the_check_changes_no_geometry(self):
        """Another min_wall rebuilds nothing."""
        with_wall, without = (run_program(self.code(f'[(-40, 0, 3), (40, 0, 3)], 1.6, 2, min_wall={value}')) for value in (1, 0))
        self.assertEqual(with_wall['program_hash'], without['program_hash'])

    def test_it_stands_outside(self):
        program = run_program(self.code('[(-20, 0, 3), (20, 0, 3)], 2, 1, direction=(0, 0, 1)'))
        codes = [item['code'] for item in program_warnings(program, draft_components(program))]
        self.assertEqual(codes, ['RECIPE_NO_EFFECT'])


class PipeEndTests(unittest.TestCase):
    def test_a_last_bend_may_end_the_path(self):
        """SolidWorks refused the line without length behind it."""
        from solidworks_mcp.shape_pipe import pipe_segments
        self.assertEqual([item[0] for item in pipe_segments([(0, 0, 0), (20, 0, 0), (20, 5, 0)], 5)], ['line', 'arc'])
        self.assertEqual([item[0] for item in pipe_segments([(0, 0, 0), (5, 0, 0), (5, 20, 0)], 5)], ['arc', 'line'])
        self.assertEqual([item[0] for item in pipe_segments([(0, 0, 0), (9, 0, 0)], 5)], ['line'])


if __name__ == '__main__':
    unittest.main()
