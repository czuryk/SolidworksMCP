"""insert_and_pocket and insert_fit with several host bodies (6.46.0rc32)."""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from solidworks_mcp.automation import insert_pocket as recipe

from test_insert_pocket import SQUARE, RecipeCase


class HostsRecipeTests(RecipeCase):
    def setUp(self):
        super().setUp()
        self.native.bodies.add('Box2')
        self.reached = {'Box', 'Box2'}
        rays = patch('solidworks_mcp.automation.script_helpers.ray_cast', side_effect=lambda points, direction,
                     bodies=None, mode='first', doc=None: [{'kind': 'enter', 'distance': 1.} if bodies[0].Name in
                                                           self.reached else None for _ in points])
        rays.start()
        self.addCleanup(rays.stop)

    def test_a_host_the_outline_does_not_reach_is_refused_first(self):
        self.reached = {'Box'}
        answer = recipe.insert_and_pocket(['Box', 'Box2'], SQUARE, 'PL_TOP', 14)
        self.assertEqual((answer['reason'], answer['hosts_missed'], answer['part_changed']),
                         ('HOST_NOT_UNDER_OUTLINE', ['Box2'], False))
        self.assertEqual(self.native.calls, [])

    def test_one_piece_per_host_joined_and_a_pocket_in_every_host(self):
        answer = recipe.insert_and_pocket(['Box', 'Box2'], SQUARE, 'PL_TOP', 14)
        self.assertTrue(answer['ok'], answer)
        calls = [call for call in self.native.calls if call[0] in ('copy', 'combine')]
        self.assertEqual(calls, [
            ('copy', 'Box_Insert_Tool', 'Box_Insert_Tool2'), ('copy', 'Box_Pocket_Tool', 'Box_Pocket_Tool2'),
            ('copy', 'Box', 'Box_Insert'), ('copy', 'Box2', 'Box_Insert_Piece2'),
            ('combine', 'intersect', ['Box_Insert', 'Box_Insert_Tool'], True),
            ('combine', 'intersect', ['Box_Insert_Piece2', 'Box_Insert_Tool2'], True),
            ('combine', 'add', ['Box_Insert', 'Box_Insert_Piece2'], True),
            ('combine', 'subtract', ['Box', 'Box_Pocket_Tool'], True),
            ('combine', 'subtract', ['Box2', 'Box_Pocket_Tool2'], True)])
        self.assertEqual(answer['features'][-9:], [
            'Box_Insert_ToolCopy2', 'Box_Pocket_ToolCopy2', 'Box_Insert_Copy', 'Box_Insert_Copy2',
            'Box_Insert_Common', 'Box_Insert_Common2', 'Box_Insert_Join', 'Box_Pocket', 'Box_Pocket_2'])
        self.assertEqual((answer['host'], answer['hosts'], answer['insert']), ('Box', ['Box', 'Box2'], 'Box_Insert'))
        self.assertIn('Box2', self.native.bodies)
        self.assertNotIn('Box_Insert_Piece2', self.native.bodies)

    def test_a_refused_piece_rolls_everything_back(self):
        self.native.combine_answers['add'] = {'ok': False, 'reason': 'COMBINE_FAILED'}
        answer = recipe.insert_and_pocket(['Box', 'Box2'], SQUARE, 'PL_TOP', 14)
        self.assertFalse(answer['ok'])
        self.assertEqual((answer['step'], answer['part_changed']), ('join', False))
        self.assertIn('pieces of the hosts', answer['hint'])
        self.assertEqual(self.native.bodies, {'Box', 'Box2', 'FLOOR', 'Emblem'})

    def test_hosts_are_checked_first(self):
        with self.assertRaises(ValueError):
            recipe.insert_and_pocket(['Box', 'Box'], SQUARE, 'PL_TOP', 14)
        with self.assertRaises(ValueError):
            recipe.insert_and_pocket(['Box', 'Box2'], SQUARE, 'PL_TOP', 14, extra_bodies=['Box2'])
        with self.assertRaises(ValueError):
            recipe.insert_and_pocket([], SQUARE, 'PL_TOP', 14)
        with patch.object(recipe, 'floor_end', return_value=('offset', 3., None)):
            with self.assertRaises(ValueError) as caught:
                recipe.insert_and_pocket(['Box', 'Box2'], SQUARE, 'PL_TOP', {'offset': 3})
        self.assertIn('one host', str(caught.exception))
        self.assertEqual(self.native.calls, [])

    def test_the_names_of_three_hosts(self):
        names = recipe.feature_names('I', 'P', [], hosts=3)
        self.assertEqual((names['copy_3'], names['common_3'], names['pocket_3'], names['join']),
                         ('I_Copy3', 'I_Common3', 'P_3', 'I_Join'))
        self.assertNotIn('join', recipe.feature_names('I', 'P', []))


class HostsFitTests(unittest.TestCase):
    def fit(self, overlaps, passes):
        moves = iter([{'passes': value, 'blocked_share': 0. if value else .4, 'contact_share': .2, 'samples': 1500,
                       'blocked_at': [] if value else [[1, 2, 3]]} for value in passes])
        walls, thick = [], []
        with patch.object(recipe, '_context', return_value=(SimpleNamespace(), SimpleNamespace())), \
                patch.object(recipe, '_solid', side_effect=lambda name, doc: SimpleNamespace(Name=name)), \
                patch('solidworks_mcp.automation.build_helpers.faults', return_value=0), \
                patch.object(recipe, '_overlap', side_effect=[(value, None) for value in overlaps]), \
                patch('solidworks_mcp.automation.model_inspection.insertion_check',
                      side_effect=lambda *args: next(moves)), \
                patch('solidworks_mcp.automation.native_mesh.body_mesh', return_value={}), \
                patch.object(recipe, 'wall_gaps', side_effect=lambda mesh, d, insert, host, doc:
                             walls.append(host) or {'rays': 8, 'gap_min_mm': .1, 'host_wall_min_mm': 9.9}), \
                patch.object(recipe, 'thickness', side_effect=lambda mesh, d, insert, host, doc:
                             thick.append(host) or {'rays': 4, 'insert_min_mm': 4., 'host_floor_min_mm': 16.}), \
                patch.object(recipe, '_others', return_value=[]):
            report = recipe.insert_fit('I', ['A', 'B'], [0, -1, 0], clearance=.1, host_faults_before=0)
        return report, walls, thick

    def test_every_host_is_checked(self):
        report, walls, thick = self.fit([0., 0.], [True, True])
        self.assertTrue(report['passed'], report)
        self.assertEqual(report['hosts'], ['A', 'B'])
        self.assertEqual([item.Name for item in walls[0]], ['A', 'B'])
        self.assertEqual([item.Name for item in thick[0]], ['A', 'B'])

    def test_an_overlap_or_a_blocked_way_out_of_one_host_fails(self):
        report, _, _ = self.fit([0., .5], [True, True])
        self.assertEqual((report['failed'], report['overlap_mm3']), (['overlap'], .5))
        report, _, _ = self.fit([0., 0.], [True, False])
        self.assertEqual(report['failed'], ['insertion'])
        self.assertEqual((report['insertion']['blocked_share'], report['insertion']['blocked_at']), (.4, [[1, 2, 3]]))


if __name__ == '__main__':
    unittest.main()
