"""Colour rules kept in a part, COM-free: rule keys, packing into
custom properties, the normal_dir and inside_outline selectors on fake faces, and when the server applies the kept
rules again. The native check is tests/live_colour_rules.py."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from solidworks_mcp.colour_rules import (MAX_RULES, decode_rules, encode_rules, first_seen, merge_rules,
                                         normal_matches, outline_candidates, outline_plan, validate_selectors)
from solidworks_mcp.shape_program import ProgramError

SQUARE = [[-5, 10, -5], [5, 10, -5], [5, 10, 5], [-5, 10, 5]]
ABOVE = {'plane': {'axis': 'Y', 'offset_mm': 10}, 'polygon': SQUARE}


class FakeProperties:
    """ICustomPropertyManager: Add3, Get6 (value at [1]) and Delete2."""

    def __init__(self):
        self.values = {}

    def Add3(self, name, kind, value, overwrite):
        self.values[name] = value
        return 0

    def Get6(self, name, cached):
        return 0, self.values.get(name, ''), '', False, False

    def Delete2(self, name):
        self.values.pop(name, None)
        return 0


class SelectorTests(unittest.TestCase):
    def test_rule_keys_are_checked_and_normalized(self):
        rule = validate_selectors({'normal_dir': [0, 2, 0], 'normal_tolerance_deg': 10}, 'rules[0]')
        self.assertEqual(rule['normal_dir'], [0, 1, 0])
        for bad in ({'normal_dir': [0, 0, 0]}, {'normal_dir': [0, 1]}, {'normal_tolerance_deg': 10},
                    {'normal_dir': [0, 1, 0], 'normal_tolerance_deg': 0},
                    {'inside_outline': {'plane': {'axis': 'Y'}, 'polygon': SQUARE[:2]}},
                    {'inside_outline': {'plane': {'axis': 'W'}, 'polygon': SQUARE}},
                    {'inside_outline': {'plane': {'axis': 'Y'}, 'polygon': [[0, 0, 0], [1, 0, 0], [2, 0, 0]]}},
                    {'inside_outline': {**ABOVE, 'direction': [1, 0, 0]}},
                    {'inside_outline': {**ABOVE, 'zone': 1}}):
            with self.subTest(rule=bad), self.assertRaises(ProgramError):
                validate_selectors(dict(bad), 'rules[0]')

    def test_points_seen_through_the_outline(self):
        plan = outline_plan(ABOVE)
        np.testing.assert_allclose(plan['frame']['normal'], [0, 1, 0])
        samples = [[0, 4, 0],        # under the square: 6 mm along -Y
                   [8, 4, 0],        # beside it
                   [1, 15, 1],       # inside, but behind the plane looking down
                   [-4.9, 0, 4.9]]   # inside near a corner
        chosen, feet, t = outline_candidates(plan, samples, [0, -1, 0])
        self.assertEqual(chosen.tolist(), [0, 3])
        np.testing.assert_allclose(feet[0], [0, 10, 0])
        np.testing.assert_allclose(t[[0, 3]], [6, 10])
        # A point is in when the ray from its foot meets it first; another face in front hides it.
        self.assertEqual(first_seen(t[[0, 3]], [6.0005, 2.0]).tolist(), [True, False])
        self.assertEqual(first_seen([6.], [None]).tolist(), [False])
        # The polygon may be given off the plane: its points are moved onto it along the normal.
        lifted = outline_plan({'plane': {'origin': [0, 10, 0], 'normal': [0, 1, 0]},
                               'polygon': [[x, 30, z] for x, _, z in SQUARE]})
        np.testing.assert_allclose(lifted['polygons'][0]['points'], plan['polygons'][0]['points'])

    def test_normal_directions(self):
        up = np.array([0, 1., 0])
        tilted = np.array([0, np.cos(np.radians(40)), np.sin(np.radians(40))])
        self.assertEqual(normal_matches([up, tilted, -up, None], [0, 1, 0]), [True, False, False, False])
        self.assertEqual(normal_matches([tilted], [0, 1, 0], 45), [True])


class KeptRuleTests(unittest.TestCase):
    def test_a_label_replaces_its_rule(self):
        kept = [{'rgb': '#ff0000', 'label': 'lamp'}, {'rgb': '#00ff00'}]
        merged = merge_rules(kept, [{'rgb': '#0000ff', 'label': 'lamp'}, {'rgb': '#111111'}])
        self.assertEqual([rule['rgb'] for rule in merged], ['#00ff00', '#0000ff', '#111111'])
        with self.assertRaises(ProgramError):
            merge_rules([{'rgb': '#000000'}] * MAX_RULES, [{'rgb': '#ffffff'}])

    def test_packing_round_trip_and_damage(self):
        rules = [{'rgb': '#ff8800', 'label': f'rule {i}', 'inside_outline': ABOVE} for i in range(40)]
        header, chunks = encode_rules(rules)
        self.assertEqual(decode_rules(header, chunks.__getitem__), rules)
        broken = list(chunks)
        broken[-1] = broken[-1][:-4] + 'AAAA'
        with self.assertRaises(ProgramError) as damaged:
            decode_rules(header, broken.__getitem__)
        self.assertEqual(damaged.exception.code, 'COLOUR_RULES_INVALID')

    def test_rules_live_in_the_custom_properties_of_the_part(self):
        from solidworks_mcp.automation import colour_rules
        properties = FakeProperties()
        doc = object()
        with patch.object(colour_rules, '_manager', return_value=properties):
            self.assertEqual(colour_rules.read_rules(doc), [])
            many = [{'rgb': '#123456', 'label': f'r{i}', 'inside_outline': ABOVE,
                     'bbox': [[i, 0, 0], [i + 1, 1, 1]]} for i in range(200)]
            colour_rules.write_rules(doc, many)
            chunks = [name for name in properties.values if name.startswith('McpColourRules0')]
            self.assertGreater(len(chunks), 1)
            kept = colour_rules.keep_rules(doc, [{'rgb': '#ffffff', 'label': 'r0'}])
            self.assertEqual(len(kept), 200)
            self.assertEqual(kept[-1], {'rgb': '#ffffff', 'label': 'r0'})
            colour_rules.write_rules(doc, [{'rgb': '#000000'}])
            self.assertEqual(sorted(properties.values), ['McpColourRules', 'McpColourRules000'])
            colour_rules.write_rules(doc, [])
            self.assertEqual(properties.values, {})


def fake_face(body, index, sample, normal, feature='Boss'):
    return {'body': body, 'index': index, 'face': SimpleNamespace(name=f'{body}:{index}'), 'feature': feature,
            'component': feature, 'sample': None if sample is None else np.asarray(sample, float),
            'normal': None if normal is None else np.asarray(normal, float), 'centre': sample}


class PaintTests(unittest.TestCase):
    """paint_faces with the new selectors on a box (top at y 10) under a plate (y 12..13) covering x > 2."""

    def setUp(self):
        self.faces = [fake_face('Box', 0, [0, 10, 0], [0, 1, 0]),          # top, under the outline
                      fake_face('Box', 1, [4, 10, 0], [0, 1, 0]),          # top, under the plate
                      fake_face('Box', 2, [0, 0, 0], [0, -1, 0]),          # bottom: never seen from above
                      fake_face('Box', 3, [10, 5, 0], [1, 0, 0]),          # side
                      fake_face('Plate', 0, [4, 13, 0], [0, 1, 0], 'Plate'),
                      fake_face('Plate', 1, [4, 12, 0], [0, -1, 0], 'Plate')]
        self.written = []

    def first_hits(self, doc, bodies, origins, direction):
        """The nearest fake face sample on each ray (a 0.6 mm wide pencil), like RayIntersections."""
        hits = []
        for origin in np.asarray(origins, float):
            best = None
            for face in (face for face in self.faces if face['body'] in bodies):
                offset = face['sample'] - origin
                along = float(offset @ np.asarray(direction, float))
                if along >= -1e-9 and np.linalg.norm(offset - along * np.asarray(direction, float)) < .3:
                    best = along if best is None else min(best, along)
            hits.append(None if best is None else {'distance': best})
        return hits

    def paint(self, rules):
        from solidworks_mcp.automation import appearance
        automation = SimpleNamespace(_get_solid_bodies=lambda doc: ['Box', 'Plate'],
                                     _find_body=lambda doc, name: name)
        doc = SimpleNamespace(GraphicsRedraw2=lambda: None)
        with patch.object(appearance, 'collect_faces', return_value=self.faces), \
                patch.object(appearance, 'write_face', side_effect=lambda face, values: self.written.append(
                    (face.name, round(values[0] * 255))) or True), \
                patch('solidworks_mcp.automation.shape_regions.cast_rays', side_effect=self.first_hits):
            return appearance.paint_faces(automation, doc, None, rules, propagate_mirror=False)

    def test_normal_dir_takes_the_faces_looking_that_way(self):
        report = self.paint([{'rgb': [255, 0, 0], 'normal_dir': [0, 1, 0], 'label': 'up'}])
        self.assertEqual(sorted(name for name, _ in self.written), ['Box:0', 'Box:1', 'Plate:0'])
        self.assertEqual(report['faces_painted'], 3)

    def test_inside_outline_takes_the_first_faces_seen_through_it(self):
        outline = {'plane': {'axis': 'Y', 'offset_mm': 20}, 'polygon': [[-3, 20, -3], [3, 20, -3], [3, 20, 3],
                                                                         [-3, 20, 3]]}
        report = self.paint([{'rgb': [0, 0, 255], 'inside_outline': outline, 'label': 'lens'}])
        # Looking down from y 20 (the plane normal +Y sees nothing, its opposite does): only the top of the box.
        self.assertEqual([name for name, _ in self.written], ['Box:0'])
        self.assertEqual(report['inside_outline'], [{'rule': 'lens', 'faces': 1, 'direction': [0, -1, 0]}])
        self.written.clear()
        wide = {**outline, 'polygon': [[-3, 20, -3], [6, 20, -3], [6, 20, 3], [-3, 20, 3]]}
        self.paint([{'rgb': [0, 0, 255], 'inside_outline': wide}])
        # The top of the box under the plate is hidden by it; the plate top is seen.
        self.assertEqual(sorted(name for name, _ in self.written), ['Box:0', 'Plate:0'])
        self.written.clear()
        self.paint([{'rgb': [0, 0, 255], 'inside_outline': wide, 'body': 'Box'}])
        # Restricted to one body, the rays meet only that body.
        self.assertEqual(sorted(name for name, _ in self.written), ['Box:0', 'Box:1'])


class ServerHookTests(unittest.TestCase):
    def test_kept_rules_follow_a_script_that_changed_the_part(self):
        from solidworks_mcp import server
        applied = []

        def apply(automation, doc, record, reason=None, **kwargs):
            applied.append(reason)
            return {'kept_rules': 2, 'faces_painted': 5, 'faces_total': 9, 'reason': reason}
        body = {'Box': (6, (0, 0, 0, 1, 1, 1))}
        with patch('solidworks_mcp.automation.colour_rules.apply_kept', side_effect=apply), \
                patch('solidworks_mcp.automation.shape_parametric.read_record', return_value=None), \
                patch.object(server.sw_automation, '_sw_app', SimpleNamespace(ActiveDoc=object())):
            self.assertIsNone(server._colour_rules_after(('A', 5, body, 7), ('A', 5, body, 7)))
            self.assertIsNone(server._colour_rules_after(('A', 5, body, 7), ('B', 6, body, 8)))
            # mode="all" (the behaviour before 6.45.0rc3): every change repaints the whole part.
            self.assertEqual(server._colour_rules_after(('A', 5, body, 7), ('A', 6, body, 8), 'all')['faces_painted'], 5)
            self.assertIsNotNone(server._colour_rules_after(('A', 5, body, 7), ('A', 5, body, 9), 'all'))   # a rebuild
            # mode="changed" (the default): only when a body changed, and only its faces.
            self.assertIsNone(server._colour_rules_after(('A', 5, body, 7), ('A', 6, body, 8)))
            changed = {'Box': (8, (0, 0, 0, 1, 1, 1))}
            self.assertEqual(server._colour_rules_after(('A', 5, body, 7), ('A', 6, changed, 8))['faces_painted'], 5)
        self.assertEqual(applied, ['execute_python changed the part'] * 3)

    def test_set_face_colors_keeps_the_checked_rules(self):
        from solidworks_mcp import server
        kept = []
        report = {'faces_total': 4, 'faces_painted': 2, 'write_failed_count': 0}
        with patch.object(server.sw_automation, 'get_active_doc', return_value=(object(), None)), \
                patch('solidworks_mcp.automation.shape_parametric.read_record', return_value=None), \
                patch('solidworks_mcp.automation.appearance.paint_faces', side_effect=lambda *a, **k: dict(report)), \
                patch('solidworks_mcp.automation.colour_rules.keep_rules',
                      side_effect=lambda doc, rules: kept.extend(rules) or rules):
            result = server._set_face_colors([{'rgb': [255, 136, 0], 'normal_dir': [0, 3, 0], 'label': 'roof'}],
                                             keep=True)
            plain = server._set_face_colors([{'rgb': '#ffffff'}])
            refused = server._set_face_colors([{'rgb': '#ffffff', 'normal_dir': [0, 0, 0]}], keep=True)
        self.assertTrue(result['success'], result)
        self.assertEqual(kept, [{'rgb': '#ff8800', 'normal_dir': [0, 1, 0], 'label': 'roof'}])
        self.assertEqual(result['data']['kept_rules'], 1)
        self.assertNotIn('kept_rules', plain['data'])
        self.assertEqual(refused['error_name'], 'INVALID_ARGUMENT')
        self.assertEqual(len(kept), 1)

    def test_tools_are_registered(self):
        from solidworks_mcp import server
        from solidworks_mcp.tool_registry import MUTATING_TOOLS
        tools = {tool.name: tool for tool in server._all_tools()}
        for name in ('apply_colour_rules', 'list_colour_rules', 'clear_colour_rules'):
            self.assertIn(name, tools)
            self.assertEqual(server._expert_category(name), 'appearance')
        self.assertNotIn('list_colour_rules', MUTATING_TOOLS)
        self.assertIn('clear_colour_rules', MUTATING_TOOLS)
        rule = tools['set_face_colors'].inputSchema['properties']['rules']['items']['properties']
        self.assertTrue({'normal_dir', 'normal_tolerance_deg', 'normal_min_share', 'inside_outline'} <= set(rule))
        self.assertIn('keep', tools['set_face_colors'].inputSchema['properties'])


class TessFace:
    """IFace2 double: display facets in metres with vertex normals, as GetTessTriangles and GetTessNorms give them."""

    def __init__(self, triangles, normals=None):
        self.triangles = np.asarray(triangles, float)
        self.normals = None if normals is None else np.asarray(normals, float)

    def GetTessTriangles(self, no_conversion):
        return list((self.triangles / 1000.).ravel())

    def GetTessNorms(self):
        return [] if self.normals is None else list(self.normals.ravel())

    def GetClosestPointOn(self, x, y, z):
        return (x, y, z)


def knob_side(radius=5., low=12., high=22., wide=(75., 105.)):
    """The side of a knob (a cylinder along Y) in 15 degree strips, one strip wide and centred on +Z so that the
    largest facet faces +Z: a sixth of the side faces +Z within 30 degrees."""
    angles = sorted({*np.arange(0., 360., 15.), *wide} - {a for a in np.arange(0., 360., 15.) if wide[0] < a < wide[1]})
    angles = np.radians(angles + [360.])
    triangles, normals = [], []
    for a, b in zip(angles[:-1], angles[1:]):
        n_a, n_b = np.array([np.cos(a), 0, np.sin(a)]), np.array([np.cos(b), 0, np.sin(b)])
        p = [radius * n_a + [0, low, 0], radius * n_b + [0, low, 0], radius * n_b + [0, high, 0],
             radius * n_a + [0, high, 0]]
        triangles += [[p[0], p[2], p[1]], [p[0], p[3], p[2]]]
        normals += [[n_a, n_b, n_b], [n_a, n_a, n_b]]
    return TessFace(triangles, normals)


def flat_face(corners, normal):
    a, b, c, d = (np.asarray(p, float) for p in corners)
    return TessFace([[a, b, c], [a, c, d]], [[normal] * 3] * 2)


class NormalShareTests(unittest.TestCase):
    """normal_dir by the share of the face area (6.44.0rc3): in the MCP check of 6.43.0rc1 the side of a knob was
    coloured as a +Z face because a curved face was judged by the normal of its largest facet."""

    def test_the_share_of_a_cylinder_side(self):
        from solidworks_mcp.colour_rules import normal_share
        angles = np.radians(np.arange(0., 360., 1.) + .5)
        normals = np.stack([np.cos(angles), np.zeros_like(angles), np.sin(angles)], axis=1)
        self.assertAlmostEqual(normal_share(normals, np.ones(len(angles)), [0, 0, 1]), 60 / 360, places=3)
        self.assertAlmostEqual(normal_share(normals, np.ones(len(angles)), [0, 0, 1], 90), .5, places=3)
        self.assertEqual(normal_share([[0, 0, 1.]] * 2, [1., 3.], [0, 0, 1]), 1.)
        self.assertEqual(normal_share([[0, 0, 1.], [1., 0, 0]], [1., 3.], [0, 0, 1]), .25)
        self.assertIsNone(normal_share(np.zeros((0, 3)), [], [0, 0, 1]))

    def test_the_rule_key(self):
        rule = validate_selectors({'normal_dir': [0, 0, 2], 'normal_min_share': .2}, 'rules[0]')
        self.assertEqual((rule['normal_dir'], rule['normal_min_share']), ([0, 0, 1], .2))
        for bad in ({'normal_min_share': .5}, {'normal_dir': [0, 0, 1], 'normal_min_share': 0},
                    {'normal_dir': [0, 0, 1], 'normal_min_share': 1.5}, {'normal_dir': [0, 0, 1], 'normal_min_share': True}):
            with self.assertRaises(ProgramError, msg=bad):
                validate_selectors(dict(bad), 'rules[0]')

    def test_facets_of_a_face(self):
        from solidworks_mcp.automation.appearance import face_facets, face_point_normal
        sample = face_facets(knob_side())
        self.assertEqual(len(sample['facet_normals']), len(sample['facet_areas']))
        np.testing.assert_allclose(np.linalg.norm(sample['facet_normals'], axis=1), 1.)
        self.assertAlmostEqual(float(sample['facet_areas'].sum()), 2 * np.pi * 5 * 10, delta=3)   # mm2, a polygon
        # The largest facet is on the wide strip: the old one-point normal faced +Z.
        self.assertGreater(float(sample['normal'] @ [0, 0, 1]), np.cos(np.radians(30)))
        self.assertGreater(float(sample['sample'][2]), 4.5)
        point, normal = face_point_normal(knob_side())
        np.testing.assert_allclose(normal, sample['normal'])
        bare = face_facets(TessFace(knob_side().triangles))         # no vertex normals: the winding is not trusted
        self.assertIsNotNone(bare['sample'])
        self.assertEqual((bare['normal'], bare['facet_normals']), (None, None))
        self.assertEqual(face_facets(TessFace(np.zeros((0, 3, 3))))['sample'], None)

    def paint(self, rules):
        from solidworks_mcp.automation import appearance
        faces = []
        for body, index, face in (('Knob', 0, knob_side()),
                                  ('Knob', 1, flat_face([[-5, 22, -5], [5, 22, -5], [5, 22, 5], [-5, 22, 5]], [0, 1, 0])),
                                  ('Base', 0, flat_face([[-20, 0, 10], [20, 0, 10], [20, 10, 10], [-20, 10, 10]], [0, 0, 1]))):
            faces.append({'body': body, 'index': index, 'face': SimpleNamespace(name=f'{body}:{index}'),
                          'feature': body, 'component': body, **appearance.face_facets(face)})
        written = []
        with patch.object(appearance, 'collect_faces', return_value=faces), \
                patch.object(appearance, 'write_face', side_effect=lambda face, values: written.append(face.name) or True):
            report = appearance.paint_faces(SimpleNamespace(), SimpleNamespace(GraphicsRedraw2=lambda: None), None,
                                            rules, propagate_mirror=False)
        return sorted(written), report

    def test_a_knob_side_is_not_a_front_face(self):
        written, report = self.paint([{'rgb': [255, 0, 0], 'normal_dir': [0, 0, 1], 'label': 'front'}])
        self.assertEqual(written, ['Base:0'])
        self.assertEqual(report['normal_dir'], [{'rule': 'front', 'faces': 1, 'partly_facing': 1}])
        # Asked for faces that face +Z anywhere on a sixth of their area, the side comes in.
        written, report = self.paint([{'rgb': [255, 0, 0], 'normal_dir': [0, 0, 1], 'normal_min_share': .1}])
        self.assertEqual(written, ['Base:0', 'Knob:0'])
        self.assertEqual(report['normal_dir'], [{'rule': 0, 'faces': 2, 'partly_facing': 0}])
        # A plane is in or out as a whole; other keys still narrow the rule.
        written, report = self.paint([{'rgb': [0, 0, 255], 'normal_dir': [0, 1, 0], 'body': 'Knob'}])
        self.assertEqual(written, ['Knob:1'])
        self.assertEqual(report['normal_dir'][0]['partly_facing'], 0)



class MirrorInstanceColourTests(unittest.TestCase):
    """Mirror and pattern instances take their seed colours at every rebuild."""

    class Feature:
        def __init__(self, name, kind, propagates=True):
            self.Name, self.kind, self.propagates, self.modified = name, kind, propagates, 0

        def GetTypeName2(self):
            return self.kind

        def GetDefinition(self):
            owner = self

            class Data:
                @property
                def PropagateVisualProperty(self):
                    return owner.propagates

                @PropagateVisualProperty.setter
                def PropagateVisualProperty(self, value):
                    owner.pending = value

                def AccessSelections(self, doc, component):
                    return True

                def ReleaseSelectionAccess(self):
                    return None
            return Data()

        def ModifyDefinition(self, data, doc, component):
            self.propagates = getattr(self, 'pending', self.propagates)
            self.modified += 1
            return True

    def setUp(self):
        self.mirror = self.Feature('Mirror1', 'MirrorSolid')
        self.seed = self.Feature('Boss', 'Extrusion')

    def faces(self):
        return [{'body': 'Left', 'index': 0, 'face': SimpleNamespace(name='Left:0'), 'feature': 'Boss',
                 'feature_ref': self.seed, 'component': 'Boss'},
                {'body': 'Mirror1', 'index': 0, 'face': SimpleNamespace(name='Mirror1:0'), 'feature': 'Mirror1',
                 'feature_ref': self.mirror, 'component': 'Mirror1'}]

    def paint(self, **kwargs):
        from solidworks_mcp.automation import appearance
        reads = []

        def collect(*args, **kw):
            reads.append(1)
            return self.faces()
        with patch.object(appearance, 'collect_faces', side_effect=collect), \
                patch.object(appearance, 'typed', side_effect=lambda obj, name: obj), \
                patch.object(appearance, 'write_face', return_value=True):
            report = appearance.paint_faces(SimpleNamespace(), SimpleNamespace(GraphicsRedraw2=lambda: None), None,
                                            [{'body': 'Left', 'rgb': [255, 0, 0]},
                                             {'body': 'Mirror1', 'rgb': [0, 255, 0]}], propagate_mirror=False,
                                            **kwargs)
        return report, len(reads)

    def test_a_propagating_mirror_is_named_with_the_note(self):
        report, reads = self.paint()
        self.assertEqual(report['instance_colours'], [{'feature': 'Mirror1', 'type': 'MirrorSolid',
                                                       'bodies': ['Mirror1'], 'faces': 1}])
        self.assertIn('keep_instance_colours=true', report['instance_colours_note'])
        self.assertEqual((self.mirror.modified, reads), (0, 1))

    def test_keep_instance_colours_switches_the_propagation_off_and_paints_again(self):
        report, reads = self.paint(keep_instance_colours=True)
        self.assertEqual(report['instance_colours_kept'], ['Mirror1'])
        self.assertNotIn('instance_colours', report)
        self.assertEqual((self.mirror.propagates, self.mirror.modified, reads), (False, 1, 2))
        self.assertEqual(report['faces_painted'], 2)

    def test_a_mirror_without_propagation_says_nothing(self):
        self.mirror.propagates = False
        report, _ = self.paint(keep_instance_colours=True)
        self.assertNotIn('instance_colours', report)
        self.assertNotIn('instance_colours_kept', report)
        self.assertEqual(self.mirror.modified, 0)


if __name__ == '__main__':
    unittest.main()
