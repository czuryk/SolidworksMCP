"""A ray on an edge gives the edge apart and a face next to it."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from solidworks_mcp.automation import script_helpers as helpers


class EdgeDoc:
    """One ray that meets an edge (flags enter | edge) of body 0, with the edge as its topology."""

    def __init__(self, entity):
        self.entity = entity
        self.Extension = SimpleNamespace(RayIntersections=lambda *args: 1)

    @property
    def GetRayIntersectionsPoints(self):
        return [0, 0, 16 | 4, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0]

    @property
    def GetRayIntersectionsTopology(self):
        return [self.entity]


class RayEdgeTests(unittest.TestCase):
    def cast(self, entity, kinds):
        doc = EdgeDoc(entity)
        body = SimpleNamespace(Name='Slab')
        automation = SimpleNamespace(_get_solid_bodies=lambda doc, include_hidden=True: [body])
        with patch.object(helpers, '_context', return_value=(automation, doc)), \
                patch.object(helpers, 'cast', side_effect=lambda obj, name: obj if name in kinds else None), \
                patch.object(helpers, 'face_id', side_effect=lambda face, doc=None: 'id-' + face.label):
            return helpers.ray_cast([0, 0, 10], [0, 0, -1], faces=True)[0]

    def test_the_faces_of_an_edge_come_with_it(self):
        left, right = SimpleNamespace(label='L'), SimpleNamespace(label='R')
        edge = SimpleNamespace(label='E', GetTwoAdjacentFaces2=lambda: [left, right])
        hit = self.cast(edge, {'IEdge'})
        self.assertEqual(hit['kind'], 'enter')
        self.assertIs(hit['edge'], edge)
        self.assertEqual([face.label for face in hit['faces']], ['L', 'R'])
        self.assertIs(hit['face'], left)
        self.assertEqual(hit['face_id'], 'id-L')

    def test_a_vertex_has_no_face(self):
        vertex = SimpleNamespace(label='V')
        hit = self.cast(vertex, {'IVertex'})
        self.assertIs(hit['vertex'], vertex)
        self.assertIsNone(hit['face'])
        self.assertIsNone(hit['face_id'])


if __name__ == '__main__':
    unittest.main()
