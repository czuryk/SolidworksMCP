"""What the live runs of 28.12.2026 turned up in the new constructors, COM-free."""
import math
import unittest

from solidworks_mcp.automation.flush_edges import Facets, between_both, lone_edges
from solidworks_mcp.automation.loft_picks import LEAST_CLEAR, PICK_VIEWS, pick_view
from solidworks_mcp.shape_draft import draft_components
from solidworks_mcp.shape_program import run_program

BRACKET = """floor = model.rounded_prism('Floor', 40, 4, 20, 0, center=(0, 2, 10))
wall = model.rounded_prism('Wall', 40, 20, 4, 0, center=(0, 10, -2))
both = model.combine('Both', [floor, wall])
model.fillet('Out', both, 2, edges={'between': [floor, wall]})
"""


def soft(w, h, r, x=0, y=0):
    """The corners of a rectangle with rounded corners, in order."""
    a, b = w / 2, h / 2
    return [(x + u, y + v) for u, v in ((r - a, -b), (a - r, -b), (a, r - b), (a, b - r), (a - r, b), (r - a, b), (-a, b - r),
                                        (-a, r - b))]


class FlushFaceTests(unittest.TestCase):
    """{'between': [floor, wall]} of an L bracket whose sides and bottom are flush."""
    # The edges SolidWorks gave with their faces; the merged side and bottom faces belong to the floor.
    SIDE, OTHER, BOTTOM = ('Floor', (1, 0, 0)), ('Floor', (-1, 0, 0)), ('Floor', (0, -1, 0))
    FRONT, BACK, TOP = ('Wall', (0, 0, 1)), ('Wall', (0, 0, -1)), ('Wall', (0, 1, 0))
    ROWS = [{'middle': (0, 4, 0), 'faces': [('Floor', (0, 1, 0)), FRONT]},
            {'middle': (20, 12, 0), 'faces': [SIDE, FRONT]}, {'middle': (20, 20, -2), 'faces': [TOP, SIDE]},
            {'middle': (20, 10, -4), 'faces': [SIDE, BACK]}, {'middle': (-20, 12, 0), 'faces': [OTHER, FRONT]},
            {'middle': (-20, 20, -2), 'faces': [OTHER, TOP]}, {'middle': (-20, 10, -4), 'faces': [BACK, OTHER]},
            {'middle': (0, 0, -4), 'faces': [BOTTOM, BACK]}]

    def facets(self, code=BRACKET):
        drafted = draft_components(run_program(code))
        return {name: Facets(drafted[name]['solid']) for name in ('Floor', 'Wall')}

    def test_only_the_inner_corner_is_between_the_floor_and_the_wall(self):
        self.assertEqual(lone_edges(self.ROWS, self.facets()), [1, 2, 3, 4, 5, 6, 7])

    def test_a_post_that_is_flush_nowhere_keeps_every_edge(self):
        facets = self.facets(BRACKET.replace("'Wall', 40, 20, 4, 0, center=(0, 10, -2)", "'Wall', 10, 20, 4, 0, center=(0, 13, 8)"))
        rows = [{'middle': (0, 4, 10), 'faces': [('Floor', (0, 1, 0)), ('Wall', (0, 0, 1))]},
                {'middle': (5, 4, 8), 'faces': [('Floor', (0, 1, 0)), ('Wall', (1, 0, 0))]}]
        self.assertEqual(lone_edges(rows, facets), [])

    def test_a_curved_face_and_an_edge_on_both_stay(self):
        facets = self.facets()
        # The end of the inner corner lies on the floor and on the wall: a short edge there is kept.
        rows = [{'middle': (20, 4, 0), 'faces': [self.SIDE, self.FRONT]}, {'middle': (20, 12, 0), 'faces': [('Floor', None), self.FRONT]}]
        self.assertEqual(lone_edges(rows, facets), [])

    def test_the_native_edges_are_filtered_and_never_all_lost(self):
        class Surface:
            IsPlane = True

        class Face:
            GetSurface = Surface()

            def __init__(self, owner, normal):
                self.owner, self.Normal = owner, normal

        class Edge:
            def __init__(self, row):
                self.middle, self.GetTwoAdjacentFaces2 = row['middle'], [Face(*face) for face in row['faces']]

        class Compiler:
            def __init__(self, estimated=False):
                drafted = draft_components(run_program(BRACKET))
                self.solids = {name: drafted[name]['solid'] for name in ('Floor', 'Wall')}
                self._draft_world = {'_drafted': {'Floor': {'estimated': estimated}}}

            def draft_world_solid(self, name):
                return self.solids[name]
        from unittest.mock import patch
        edges = [Edge(row) for row in self.ROWS]
        with patch('solidworks_mcp.automation.build_edges._edge_points', lambda edge, shares: [edge.middle]):
            self.assertEqual(between_both(Compiler(), edges, ['Floor', 'Wall'], lambda face: face.owner), edges[:1])
            # Every edge lone: the selection stays as SolidWorks gave it. An estimated draft decides nothing.
            self.assertEqual(between_both(Compiler(), edges[1:], ['Floor', 'Wall'], lambda face: face.owner), edges[1:])
            self.assertEqual(between_both(Compiler(estimated=True), edges, ['Floor', 'Wall'], lambda face: face.owner), edges)


class Body:
    """A solid that counts what is read of it."""

    def __init__(self, name, faces=3, volume=1e-9):
        self._name, self.faces, self.volume, self.read = name, faces, volume, []
        self.keeps = False

    @property
    def Name(self):
        self.read.append('Name')
        return self._name

    @Name.setter
    def Name(self, value):
        if not self.keeps:
            self._name = value

    def GetFaceCount(self):
        self.read.append('GetFaceCount')
        return self.faces

    def GetBodyBox(self):
        self.read.append('GetBodyBox')
        return (0., 0., 0., .001, .002, .003)

    def GetMassProperties(self, density):
        self.read.append('GetMassProperties')
        return (0., 0., 0., self.volume, 1e-6, self.volume * density)


class NewBodyTests(unittest.TestCase):
    """The body a sweep made is named and checked by itself: 128 swept tubes once read everything of every body."""

    def server(self, *bodies, kind=1):
        from solidworks_mcp.automation import SolidWorksAutomation

        class Part:
            GetType = kind

            def GetBodies2(self, kind, visible_only):
                return tuple(bodies)
        automation = SolidWorksAutomation()
        automation.get_active_doc = lambda: (Part(), None)
        return automation

    def test_only_the_names_of_the_other_bodies_are_read(self):
        old = [Body(f'Rod{i}') for i in range(40)]
        new = Body('Sweep1')
        automation = self.server(*old, new)
        result = automation._rename_new_body([f'Rod{i}' for i in range(40)], 'Rod40')
        self.assertTrue(result['success'], result)
        self.assertEqual((new.Name, result['data']), ('Rod40', {'old_name': 'Sweep1', 'body_name': 'Rod40'}))
        checked = automation.verify_named_body('Rod40', unit='mm')
        self.assertTrue(checked['success'], checked)
        self.assertEqual(checked['data']['body']['bbox'], {'min': [0, 0, 0], 'max': [1, 2, 3]})
        self.assertAlmostEqual(checked['data']['mass_properties']['volume_exact'], 1.)
        self.assertEqual(checked['data']['mass_properties']['name'], 'Rod40')
        self.assertEqual({entry for body in old for entry in body.read}, {'Name'})
        self.assertLessEqual(max(len(body.read) for body in old), 2)

    def test_none_or_two_new_bodies_are_refused(self):
        for bodies in ([Body('A')], [Body('A'), Body('B'), Body('C')]):
            result = self.server(*bodies)._rename_new_body(['A'], 'New')
            self.assertEqual(result['data']['error']['code'], 'UNEXPECTED_BODY_MERGE')

    def test_a_name_solidworks_does_not_take_is_said(self):
        body = Body('Sweep1')
        body.keeps = True
        result = self.server(body)._rename_new_body([], 'Rod')
        self.assertFalse(result['success'])
        self.assertIn('Rename did not stick', result['message'])

    def test_a_body_without_faces_or_volume_is_dead(self):
        for body in (Body('Rod', faces=0), Body('Rod', volume=0.)):
            result = self.server(body).verify_named_body('Rod', unit='mm')
            self.assertEqual(result['data']['error']['code'], 'FEATURE_DEAD')
        missing = self.server(Body('Rod')).verify_named_body('Other')
        self.assertEqual(missing['data']['error']['code'], 'INVARIANT_FAILED')
        self.assertEqual(missing['data']['error']['details']['existing_bodies'], ['Rod'])

    def test_a_sweep_in_an_assembly_is_refused_before_anything_is_built(self):
        automation = self.server(kind=2)
        automation.ensure_features_not_frozen = lambda doc: None
        automation._find_sketch_feature = lambda doc, name: object()
        result = automation.create_sweep_feature('Path', 'custom', 'Tube', profile_sketch='Profile')
        self.assertFalse(result['success'])
        self.assertIn('Part document', result['message'])


class LoftPickTests(unittest.TestCase):
    def test_a_leaning_section_is_not_picked_from_its_edge(self):
        # From the Front plane to a plane that leans 45 degrees: (1, -1, -1) sees the second section as a line.
        k = math.sqrt(.5)
        foot = [(u, v, 0.) for u, v in soft(24, 20, 4, 180)]
        head = [(180 + u, v * k, 30 + v * k) for u, v in soft(24, 20, 4)]
        direction, clear = pick_view([foot, head], [foot[0], head[0]])
        self.assertNotIn(direction, PICK_VIEWS)
        self.assertGreater(clear, .5)

    def test_sections_that_showed_their_picks_keep_their_view(self):
        foot = [(u, v, 0.) for u, v in soft(24, 20, 4)]
        head = [(u, v, 30.) for u, v in soft(30, 24, 6)]
        direction, clear = pick_view([foot, head], [foot[0], head[0]])
        self.assertEqual(direction, (1, -1, -1))
        self.assertGreater(clear, LEAST_CLEAR)


if __name__ == '__main__':
    unittest.main()
