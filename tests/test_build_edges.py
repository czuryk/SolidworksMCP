"""Edges found by their features, fillets and chamfers that say why not."""
import math
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from solidworks_mcp.automation import build_edges as edges_module


class Face:
    def __init__(self, feature, box_mm):
        self.feature, self.box = feature, [v / 1000. for v in box_mm]

    def GetFeature(self):
        return SimpleNamespace(Name=self.feature)

    def GetBox(self):
        return self.box


class Edge:
    def __init__(self, start, end, faces):
        self.start, self.end, self.faces = start, end, faces
        self.selected = []

    def GetStartVertex(self):
        return SimpleNamespace(GetPoint=lambda: [v / 1000. for v in self.start])

    def GetEndVertex(self):
        return SimpleNamespace(GetPoint=lambda: [v / 1000. for v in self.end])

    def GetTwoAdjacentFaces2(self):
        return self.faces

    def GetCurve(self):
        length = sum((b - a) ** 2 for a, b in zip(self.start, self.end)) ** .5 / 1000.
        return SimpleNamespace(GetLength3=lambda u0, u1: length)

    def GetCurveParams3(self):
        return SimpleNamespace(UMinValue=0., UMaxValue=1.)

    def Select4(self, append, data):
        self.selected.append(data.Mark)
        return True


class EdgeCase(unittest.TestCase):
    def setUp(self):
        roof, wall, side = Face('Roof', (0, 0, 10, 40, 20, 10)), Face('Wall', (0, 0, 9.73, 40, 0, 10)), \
            Face('Side', (0, 0, 0, 0, 20, 10))
        self.top = Edge((0, 0, 10), (40, 0, 10), [roof, wall])
        self.corner = Edge((0, 0, 0), (0, 0, 10), [wall, side])
        self.body = SimpleNamespace(Name='BODY', GetEdges=lambda: [self.top, self.corner])
        self.built = []
        self.doc = SimpleNamespace(ClearSelection2=lambda flag: True, FeatureManager=SimpleNamespace(
            FeatureFillet3=self.fillet, InsertFeatureChamfer=self.chamfer))
        stack = [patch.object(edges_module, '_context', return_value=(SimpleNamespace(), self.doc)),
                 patch.object(edges_module, 'as_body', return_value=self.body),
                 patch.object(edges_module, 'native', side_effect=lambda obj, name: obj),
                 patch.object(edges_module, 'typed', side_effect=lambda obj, name: obj),
                 patch.object(edges_module, 'create_select_data', side_effect=lambda doc, mark: SimpleNamespace(Mark=mark)),
                 patch.object(edges_module, 'error_code', return_value=(0, False)),
                 patch.object(edges_module, '_delete', side_effect=lambda doc, feature: self.built.append(
                     ('deleted', feature.Name)) or True),
                 patch('solidworks_mcp.automation.build_helpers.body_names_now', return_value={'BODY'}),
                 patch('solidworks_mcp.automation.build_helpers.keep_body_names',
                       return_value={'from': 'Fillet1', 'to': 'BODY'})]
        for item in stack:
            item.start()
            self.addCleanup(item.stop)
        self.limit = 1.0

    def fillet(self, options, radius, *rest):
        self.built.append(('fillet', round(radius * 1000., 4)))
        if radius * 1000. > self.limit:
            return None
        return SimpleNamespace(Name='Fillet1', GetTypeName2=lambda: 'Fillet')

    def chamfer(self, options, kind, width, angle, other, *rest):
        self.built.append(('chamfer', round(width * 1000., 4), kind))
        if width * 1000. > self.limit:
            return None
        return SimpleNamespace(Name='Chamfer1', GetTypeName2=lambda: 'Chamfer')


class FindTests(EdgeCase):
    def test_edges_between_two_features(self):
        found = edges_module.edges('BODY', between=('Roof', 'Wall'))
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]['features'], ['Roof', 'Wall'])
        self.assertAlmostEqual(found[0]['length_mm'], 40.)
        self.assertEqual(len(found[0]['edge_id']), 12)

    def test_edges_near_a_point_come_nearest_first(self):
        found = edges_module.edges('BODY', near=(0, 0, 3))
        self.assertIs(found[0]['edge'], self.corner)
        self.assertEqual(found[0]['distance_mm'], 0.)

    def test_the_id_of_an_edge_does_not_change_between_reads(self):
        first = edges_module.edges('BODY', of_feature='Roof')[0]['edge_id']
        self.assertEqual(edges_module.edges('BODY', of_feature='Roof')[0]['edge_id'], first)


class RoundTests(EdgeCase):
    def test_a_fillet_that_builds(self):
        answer = edges_module.fillet(None, edges_module.edges('BODY', between=('Roof', 'Wall')), 0.2)
        self.assertEqual((answer['ok'], answer['feature']), (True, 'Fillet1'))
        # 6.45.0rc8 through MCP: the body took the name of the fillet; it gets its own back.
        self.assertEqual(answer['name_kept'], {'from': 'Fillet1', 'to': 'BODY'})
        self.assertEqual(self.top.selected, [1])

    def test_a_chamfer_too_wide_for_its_wall_says_why_and_what_builds(self):
        # Car body: a chamfer of 0.25 mm on a wall of 0.27 mm.
        self.limit = 0.15
        answer = edges_module.chamfer(None, [self.top], 0.25)
        self.assertFalse(answer['ok'])
        self.assertEqual(answer['reason'], 'NO_FEATURE')
        self.assertEqual(answer['narrowest_face_mm'], 0.27)
        self.assertEqual(answer['buildable_size_mm'], 0.125)
        self.assertIn(('deleted', 'Chamfer1'), self.built)
        self.assertEqual(answer['part_changed'], False)

    def test_two_distances_make_a_distance_distance_chamfer(self):
        edges_module.chamfer(None, [self.top], 0.5, d2=0.3)
        self.assertEqual(self.built[0][2], edges_module.CHAMFER_DISTANCE_DISTANCE)


# ---------------------------------------------------------------------------------------------
# 6.46.0rc42: loop_of, convex and tangent_chain filters, variable-radius and full-round fillets
# ---------------------------------------------------------------------------------------------

class Plane:
    """An axis-aligned planar face: the box lo..hi (mm) with an outward normal."""
    def __init__(self, name, normal, lo, hi, loops=()):
        self.name, self.normal, self.lo, self.hi, self.loops = name, list(normal), lo, hi, list(loops)

    def nearest(self, point):
        return [min(max(point[i], self.lo[i]), self.hi[i]) for i in range(3)]

    def GetFeature(self):
        return SimpleNamespace(Name=self.name)

    def GetLoops(self):
        return self.loops

    def GetBox(self):
        return [v / 1000. for v in list(self.lo) + list(self.hi)]


class Vertex:
    def __init__(self, point):
        self.point, self.edges = list(point), []

    def GetPoint(self):
        return [v / 1000. for v in self.point]

    def GetEdges(self):
        return self.edges


class Curve:
    """An edge along a function of t in 0..1 (mm), between two vertices."""
    def __init__(self, at, faces=(), start=None, end=None):
        self.at, self.faces, self.start, self.end, self.marks = at, list(faces), start, end, []
        for vertex in (start, end):
            if vertex is not None:
                vertex.edges.append(self)

    def Evaluate2(self, t, derivatives):
        return [v / 1000. for v in self.at(t)]

    def GetCurveParams3(self):
        return SimpleNamespace(UMinValue=0., UMaxValue=1.)

    def GetStartVertex(self):
        return self.start

    def GetEndVertex(self):
        return self.end

    def GetTwoAdjacentFaces2(self):
        return self.faces

    def GetCurve(self):
        points = [self.at(i / 64.) for i in range(65)]
        length = sum(math.dist(a, b) for a, b in zip(points, points[1:])) / 1000.
        return SimpleNamespace(GetLength3=lambda u0, u1: length)

    def Select4(self, append, data):
        self.marks.append(data.Mark)
        return True


def line(start, end, faces=()):
    a, b = start.point, end.point
    return Curve(lambda t: [a[i] + (b[i] - a[i]) * t for i in range(3)], faces, start, end)


def arc(centre, radius, a0, a1, y, start, end, faces=()):
    """An arc in the plane y = const about centre (x, z), from angle a0 to a1 (degrees, from +X toward +Z)."""
    def at(t):
        angle = math.radians(a0 + (a1 - a0) * t)
        return [centre[0] + radius * math.cos(angle), y, centre[1] + radius * math.sin(angle)]
    return Curve(at, faces, start, end)


class GeometryCase(unittest.TestCase):
    def setUp(self):
        stack = [patch.object(edges_module, 'native', side_effect=lambda obj, name: obj),
                 patch.object(edges_module, 'typed', side_effect=lambda obj, name: obj),
                 patch.object(edges_module, 'wrap', side_effect=lambda obj: obj),
                 patch.object(edges_module, '_outward_normal',
                              side_effect=lambda face, point: (face.nearest(point), face.normal)),
                 patch.object(edges_module, '_gap', side_effect=lambda face, point: math.dist(face.nearest(point),
                                                                                               point))]
        for item in stack:
            item.start()
            self.addCleanup(item.stop)


class ConvexityTests(GeometryCase):
    def test_the_top_edge_of_a_box_is_convex_at_90_degrees(self):
        top = Plane('Top', (0, 1, 0), (-20, 20, -15), (20, 20, 15))
        front = Plane('Front', (0, 0, 1), (-20, 0, 15), (20, 20, 15))
        edge = line(Vertex((-20, 20, 15)), Vertex((20, 20, 15)), [top, front])
        self.assertEqual(edges_module.edge_convexity(edge), {'convexity': 'convex', 'dihedral_deg': 90.})
        # Either face first.
        edge.faces = [front, top]
        self.assertEqual(edges_module.edge_convexity(edge)['convexity'], 'convex')

    def test_the_foot_of_a_post_is_concave_at_270_degrees(self):
        # Probe f5a: the box top around a post (x > 5) meets the post's +X wall along z at x 5, y 20.
        floor = Plane('Floor', (0, 1, 0), (5, 20, -5), (20, 20, 5))
        wall = Plane('Wall', (1, 0, 0), (5, 20, -5), (5, 30, 5))
        edge = line(Vertex((5, 20, -5)), Vertex((5, 20, 5)), [floor, wall])
        self.assertEqual(edges_module.edge_convexity(edge), {'convexity': 'concave', 'dihedral_deg': 270.})

    def test_tangent_faces_are_smooth_and_an_open_edge_has_none(self):
        a = Plane('A', (0, 1, 0), (0, 0, 0), (10, 0, 10))
        b = Plane('B', (0, 1, 0), (10, 0, 0), (20, 0, 10))
        self.assertEqual(edges_module.edge_convexity(line(Vertex((10, 0, 0)), Vertex((10, 0, 10)), [a, b])),
                         {'convexity': 'smooth', 'dihedral_deg': 180.})
        self.assertIsNone(edges_module.edge_convexity(line(Vertex((0, 0, 0)), Vertex((0, 0, 10)), [a])))


class ChainAndLoopTests(GeometryCase):
    def setUp(self):
        super().setUp()
        # The top of a box with a corner fillet R5 at (15, 10): front line, the corner arc, the right line, and the
        # line down the fillet from the arc's start (perpendicular: not in the chain).
        self.v1, self.v2, self.v3, self.v4 = Vertex((-15, 20, 15)), Vertex((15, 20, 15)), Vertex((20, 20, 10)), \
            Vertex((20, 20, -10))
        self.down = Vertex((15, 0, 15))
        self.front = line(self.v1, self.v2)
        self.corner = arc((15, 10), 5, 90, 0, 20, self.v2, self.v3)
        self.right = line(self.v3, self.v4)
        self.vertical = line(self.v2, self.down)
        self.post = [line(Vertex((-5, 20, -5)), Vertex((5, 20, -5)))]
        self.top = Plane('Top', (0, 1, 0), (-20, 20, -15), (20, 20, 15), loops=[
            SimpleNamespace(IsOuter=lambda: True, GetEdges=lambda: [self.front, self.corner, self.right]),
            SimpleNamespace(IsOuter=lambda: False, GetEdges=lambda: self.post)])
        self.body = SimpleNamespace(GetEdges=lambda: [self.front, self.corner, self.right, self.vertical] + self.post,
                                    GetFaces=lambda: [self.top])
        stack = [patch.object(edges_module, '_context', return_value=(SimpleNamespace(), SimpleNamespace())),
                 patch.object(edges_module, 'as_body', return_value=self.body)]
        for item in stack:
            item.start()
            self.addCleanup(item.stop)

    def test_a_tangent_chain_runs_through_the_corner_arc_and_not_down_the_fillet(self):
        found = edges_module.edges('Box', tangent_chain=self.front)
        self.assertEqual([item['edge'] for item in found], [self.front, self.corner, self.right])
        # From the far end, by a point next to the right line.
        found = edges_module.edges('Box', tangent_chain=(20, 20, -5))
        self.assertEqual([item['edge'] for item in found], [self.right, self.corner, self.front])

    def test_an_arc_whose_parameter_runs_from_its_end_still_continues_the_chain(self):
        # Probe f5d: IEdge.Evaluate2 over UMinValue..UMaxValue ran the corner arc from its end vertex to its start.
        backward = arc((15, 10), 5, 0, 90, 20, None, None)
        backward.start, backward.end = self.v2, self.v3
        self.v2.edges[self.v2.edges.index(self.corner)] = backward
        self.v3.edges[self.v3.edges.index(self.corner)] = backward
        found = edges_module.edges('Box', tangent_chain=self.front)
        self.assertEqual([item['edge'] for item in found], [self.front, backward, self.right])

    def test_loop_of_a_face_names_its_outer_and_inner_loops(self):
        found = edges_module.edges('Box', loop_of=self.top)
        self.assertEqual([(item['edge'], item['outer']) for item in found],
                         [(self.front, True), (self.corner, True), (self.right, True), (self.post[0], False)])
        # A point on the face picks it; tangent_chain narrows the loop.
        found = edges_module.edges('Box', loop_of=(0, 20, 0), tangent_chain=self.corner)
        self.assertEqual([item['edge'] for item in found], [self.front, self.corner, self.right])

    def test_convex_filters_and_describes(self):
        front_face = Plane('Front', (0, 0, 1), (-20, 0, 15), (20, 20, 15))
        self.front.faces = [self.top, front_face]
        found = edges_module.edges('Box', loop_of=self.top, convex=True)
        self.assertEqual([item['edge'] for item in found], [self.front])
        self.assertEqual((found[0]['convexity'], found[0]['dihedral_deg']), ('convex', 90.))
        self.assertEqual(edges_module.edges('Box', loop_of=self.top, convex=False), [])


class Feature(SimpleNamespace):
    def GetTypeName2(self):
        return self.kind

    def GetFaces(self):
        return []


class Definition:
    """IVariableFilletFeatureData2 of a fake VarFillet: radii by vertex point."""
    def __init__(self, edges, radii):
        self.edges, self.radii, self.log = edges, radii, []

    def AccessSelections(self, doc, component):
        self.log.append('access')

    def ReleaseSelectionAccess(self):
        self.log.append('release')

    @property
    def FilletEdgeCount(self):
        return len(self.edges)

    def GetFilletEdgeAtIndex(self, index):
        return self.edges[index]

    def GetRadius(self, vertex):
        return self.radii[tuple(vertex.point)] / 1000.

    def SetRadius(self, vertex, radius):
        self.log.append(('set', tuple(vertex.point), round(radius * 1000., 6)))
        self.pending = {**getattr(self, 'pending', {}), tuple(vertex.point): radius * 1000.}


class FilletCase(GeometryCase):
    def setUp(self):
        super().setUp()
        self.a, self.b, self.c = Vertex((40, 10, 5)), Vertex((60, 10, 5)), Vertex((60, 10, -5))
        self.front, self.right = line(self.a, self.b), line(self.b, self.c)
        self.calls, self.deleted = [], []
        self.kept = None
        self.doc = SimpleNamespace(ClearSelection2=lambda flag: True,
                                   FeatureManager=SimpleNamespace(FeatureFillet3=self.fillet3))
        stack = [patch.object(edges_module, '_context', return_value=(SimpleNamespace(), self.doc)),
                 patch.object(edges_module, 'create_select_data',
                              side_effect=lambda doc, mark: SimpleNamespace(Mark=mark)),
                 patch.object(edges_module, 'error_code', return_value=(0, False)),
                 patch.object(edges_module, 'com_get', side_effect=self.com_get),
                 patch.object(edges_module, '_delete', side_effect=lambda doc, feature: self.deleted.append(
                     feature.Name) or True),
                 patch('solidworks_mcp.automation.build_helpers.exists', return_value=False),
                 patch('solidworks_mcp.automation.build_helpers.body_names_now', return_value={'V2'}),
                 patch('solidworks_mcp.automation.build_helpers.keep_body_names', return_value=None),
                 patch('solidworks_mcp.automation.build_helpers.rename_feature',
                       side_effect=lambda feature, name, doc=None: {'name': name})]
        for item in stack:
            item.start()
            self.addCleanup(item.stop)

    @staticmethod
    def com_get(obj, name, *args, default=None):
        value = getattr(obj, name, default)
        return value(*args) if callable(value) else value

    def fillet3(self, options, r1, r2, rho, kind, *rest):
        radii = [round(v * 1000., 6) for v in rest[2].value] if kind == edges_module.VARIABLE_RADIUS else None
        self.calls.append((kind, radii))
        if self.kept is None:
            self.kept = {tuple(v.point): r for v, r in zip((self.a, self.b, self.c), radii)}
        self.definition = Definition([self.front, self.right], dict(self.kept))
        feature = Feature(Name='VarFillet1', kind='VarFillet', GetDefinition=lambda: self.definition)
        feature.ModifyDefinition = lambda data, doc, component: self.modified(data)
        return feature

    def modified(self, data):
        data.radii.update(getattr(data, 'pending', {}) if self.apply else {})
        return True


class VariableFilletTests(FilletCase):
    apply = True

    def test_radii_go_to_the_vertices_in_selection_order_and_are_read_back(self):
        # Probe f5b: two edges sharing a vertex take Radii [first start, shared, second end].
        answer = edges_module.fillet('Var', [self.front, self.right],
                                     [((60, 10, -5), 3), ((40, 10, 5), 1), ((60, 10, 5), 2)])
        self.assertEqual(self.calls, [(edges_module.VARIABLE_RADIUS, [1., 2., 3.])])
        self.assertTrue(answer['ok'])
        self.assertEqual(answer['feature'], 'Var')
        self.assertEqual([(item['at'], item['radius_mm']) for item in answer['radii']],
                         [([40., 10., 5.], 1.), ([60., 10., 5.], 2.), ([60., 10., -5.], 3.)])
        self.assertEqual((self.front.marks, self.right.marks), ([1], [1]))
        self.assertEqual(self.definition.log, ['access', 'release'])

    def test_a_radius_kept_otherwise_is_set_again_through_the_definition(self):
        self.kept = {(40, 10, 5): 1., (60, 10, 5): 2.5, (60, 10, -5): 3.}
        answer = edges_module.fillet('Var', [self.front, self.right],
                                     [((40, 10, 5), 1), ((60, 10, 5), 2), ((60, 10, -5), 3)])
        self.assertTrue(answer['ok'])
        self.assertIn(('set', (60, 10, 5), 2.), self.definition.log)

    def test_radii_that_do_not_take_delete_the_fillet(self):
        self.apply = False
        self.kept = {(40, 10, 5): 1., (60, 10, 5): 2.5, (60, 10, -5): 3.}
        answer = edges_module.fillet('Var', [self.front, self.right],
                                     [((40, 10, 5), 1), ((60, 10, 5), 2), ((60, 10, -5), 3)])
        self.assertEqual((answer['ok'], answer['reason']), (False, 'RADII_NOT_APPLIED'))
        self.assertEqual(answer['kept'], [{'at': [60., 10., 5.], 'radius_mm': 2., 'kept_mm': 2.5}])
        self.assertEqual(self.deleted, ['VarFillet1'])
        self.assertFalse(answer['part_changed'])

    def test_every_vertex_needs_a_radius_and_every_point_must_be_a_vertex(self):
        with self.assertRaisesRegex(ValueError, r'none given at \[\[60.0, 10.0, -5.0\]\]'):
            edges_module.fillet('Var', [self.front, self.right], [((40, 10, 5), 1), ((60, 10, 5), 2)])
        with self.assertRaisesRegex(ValueError, 'not vertices'):
            edges_module.fillet('Var', [self.front], [((40, 10, 5), 1), ((60, 10, 5), 2), ((50, 10, 5), 4)])
        self.assertEqual(self.calls, [])

    def test_a_closed_edge_takes_no_variable_radius(self):
        circle = Curve(lambda t: [5 * math.cos(2 * math.pi * t), 0, 5 * math.sin(2 * math.pi * t)])
        with self.assertRaisesRegex(ValueError, 'closed edge'):
            edges_module.fillet('Var', [circle], [((5, 0, 0), 1)])


class SplitEdgesTests(FilletCase):
    """6.46.0rc52: no radius between vertices through the API (probes f5b, f5e of 13.12.2026), so split_edges=True
    makes the point a vertex with a split line first (probe f5f: 1.0017 / 2.498 / 1.0018 mm measured)."""
    apply = True

    def setUp(self):
        super().setUp()
        self.m = Vertex((46, 10, 5))
        self.first, self.second = line(self.a, self.m), line(self.m, self.b)
        self.made = ['Var_split1_plane', 'Var_split1_sketch', 'Var_split1']
        feature = patch('solidworks_mcp.automation.build_helpers.feature',
                        side_effect=lambda name, doc=None: SimpleNamespace(Name=name))
        feature.start()
        self.addCleanup(feature.stop)

        def fillet3(options, r1, r2, rho, kind, *rest):
            radii = [round(v * 1000., 6) for v in rest[2].value]
            self.calls.append((kind, radii))
            self.definition = Definition([self.first, self.second], {(40, 10, 5): 1., (46, 10, 5): 2.5,
                                                                     (60, 10, 5): 1.})
            return Feature(Name='VarFillet1', kind='VarFillet', GetDefinition=lambda: self.definition)
        self.fillet3_split = fillet3

    def pairs(self):
        return [((40, 10, 5), 1), ((46, 10, 5), 2.5), ((60, 10, 5), 1)]

    def test_the_refusal_names_split_edges(self):
        with self.assertRaisesRegex(ValueError, 'split_edges=True'):
            edges_module.fillet('Var', [self.front], self.pairs())

    def test_the_point_becomes_a_vertex_and_takes_its_radius(self):
        self.doc.FeatureManager.FeatureFillet3 = self.fillet3_split
        split = [{'at': [46., 10., 5.], 'feature': 'Var_split1'}]
        with patch.object(edges_module, '_split_at', return_value=([self.first, self.second], split, self.made,
                                                                   None)) as split_at:
            answer = edges_module.fillet('Var', [self.front], self.pairs(), split_edges=True)
        self.assertTrue(answer['ok'], answer)
        self.assertEqual(split_at.call_args.args[3], [[46., 10., 5.]])
        self.assertEqual(self.calls, [(edges_module.VARIABLE_RADIUS, [1., 2.5, 1.])])
        self.assertEqual(answer['split'], split)
        self.assertEqual(self.deleted, [])

    def test_a_refused_split_deletes_what_it_made(self):
        refusal = {'ok': False, 'reason': 'NO_FLAT_FACE', 'point': [46., 10., 5.], 'part_changed': False}
        with patch.object(edges_module, '_split_at', return_value=(None, [], self.made[:1], refusal)):
            answer = edges_module.fillet('Var', [self.front], self.pairs(), split_edges=True)
        self.assertEqual((answer['ok'], answer['reason'], answer['part_changed']), (False, 'NO_FLAT_FACE', False))
        self.assertEqual(self.deleted, ['Var_split1_plane'])
        self.assertEqual(self.calls, [])

    def test_a_fillet_that_does_not_build_deletes_the_splits(self):
        self.doc.FeatureManager.FeatureFillet3 = lambda *args: None
        split = [{'at': [46., 10., 5.], 'feature': 'Var_split1'}]
        with patch.object(edges_module, '_split_at', return_value=([self.first, self.second], split, self.made, None)), \
                patch.object(edges_module, '_narrowest_face_mm', return_value=None):
            answer = edges_module.fillet('Var', [self.front], self.pairs(), split_edges=True)
        self.assertFalse(answer['ok'])
        self.assertTrue(answer['splits_deleted'])
        self.assertEqual(self.deleted, ['Var_split1', 'Var_split1_sketch', 'Var_split1_plane'])
        self.assertFalse(answer['part_changed'])


class SplitGeometryTests(GeometryCase):
    def test_the_line_lies_off_the_face_square_to_the_edge_and_longer_than_the_face(self):
        origin, start, end = edges_module._split_geometry((6, 10, 5), (1, 0, 0), (0, 1, 0), [0, 10, -5, 20, 10, 5])
        reach = math.dist((0, 10, -5), (20, 10, 5)) + 1.
        self.assertEqual(origin, [6., 12., 5.])
        for got, want in zip(start + end, [6., 12., 5. + reach, 6., 12., 5. - reach]):
            self.assertAlmostEqual(got, want)
        with self.assertRaisesRegex(ValueError, 'along the normal'):
            edges_module._split_geometry((0, 0, 0), (0, 1, 0), (0, 1, 0), [0, 0, 0, 1, 1, 1])

    def test_near_measures_a_curved_edge_along_it_not_by_its_chord(self):
        # 6.46.0rc52: the straight side of a D boss came before its arc at the middle of the arc.
        a, b = Vertex((50, 10, 0)), Vertex((30, 10, 0))
        arc = Curve(lambda t: [40 + 10 * math.cos(math.pi * t), 10, 10 * math.sin(math.pi * t)], (), a, b)
        point = (40., 10., 10.)
        on_arc = edges_module._near_mm(point, {'edge': arc, 'start_mm': a.point, 'end_mm': b.point,
                                                'length_mm': math.pi * 10})
        on_chord = edges_module._near_mm(point, {'edge': line(a, b), 'start_mm': a.point, 'end_mm': b.point,
                                                  'length_mm': 20.})
        self.assertLess(on_arc, .01)
        self.assertAlmostEqual(on_chord, 10.)

    def test_along_gives_the_distance_and_the_length_walked(self):
        polyline = [[0., 0., 0.], [10., 0., 0.], [10., 10., 0.]]
        gap, along = edges_module._along([10.5, 4., 0.], polyline)
        self.assertAlmostEqual(gap, .5)
        self.assertAlmostEqual(along, 14.)


class FullRoundTests(FilletCase):
    apply = True

    def test_the_sides_and_the_middle_take_marks_2_512_and_4(self):
        sides = [Plane('S1', (-1, 0, 0), (30, 0, -10), (30, 10, 10)), Plane('S2', (1, 0, 0), (34, 0, -10), (34, 10, 10))]
        middle = Plane('M', (0, 1, 0), (30, 10, -10), (34, 10, 10))
        marks = []
        for face in sides + [middle]:
            face.Select4 = lambda append, data, face=face: marks.append((face.name, data.Mark)) or True
            face.GetBody = lambda: SimpleNamespace(Name='Rib')
        self.doc.FeatureManager.FeatureFillet3 = lambda options, r1, r2, rho, kind, *rest: self.calls.append(kind) or \
            Feature(Name='Fillet1', kind='Fillet')
        with patch('solidworks_mcp.automation.build_helpers.volume', side_effect=[800., 765.6637]), \
                patch.object(edges_module, '_round_radius', return_value=2.):
            answer = edges_module.full_round('RibTop', sides[0], middle, sides[1])
        self.assertEqual(marks, [('S1', 2), ('M', 512), ('S2', 4)])
        self.assertEqual(self.calls, [edges_module.FULL_ROUND])
        self.assertEqual((answer['ok'], answer['feature'], answer['radius_mm']), (True, 'RibTop', 2.))
        self.assertEqual(answer['measured'], {'before': {'Rib': 800.}, 'after': {'Rib': 765.6637}})

    def test_no_round_says_which_faces_it_needs(self):
        face = Plane('S1', (-1, 0, 0), (30, 0, -10), (30, 10, 10))
        face.Select4 = lambda append, data: True
        face.GetBody = lambda: SimpleNamespace(Name='Rib')
        self.doc.FeatureManager.FeatureFillet3 = lambda *args: None
        with patch('solidworks_mcp.automation.build_helpers.volume', return_value=800.):
            answer = edges_module.full_round(None, face, face, face)
        self.assertEqual((answer['ok'], answer['reason'], answer['part_changed']), (False, 'NO_FEATURE', False))
        self.assertIn('either side of middle', answer['hint'])


if __name__ == '__main__':
    unittest.main()
