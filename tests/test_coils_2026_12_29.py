"""The draft of coils and threads as one mesh (shape_solids._coil): exact to 0.2 %, right and left alike, quick."""
import math
import time
import unittest
from unittest.mock import patch

import numpy as np

from solidworks_mcp import shape_solids
from solidworks_mcp.shape_pipe import turns_apart
from solidworks_mcp.shape_program import run_program

ROD = "r = model.tube('R', [(0, 0, 0), (0, 60, 0)], {radius})\n"
THREAD = ROD + ("model.thread('T', r, radius={radius}, pitch={pitch}, length={length}, depth={depth}, profile='v60', "
                "handed='{hand}', axis='Y')\n")


def coil_node(code):
    return next(node for node in run_program(code)['nodes'] if node['geometry'].get('helix'))


def section_of(geometry):
    if geometry.get('section'):
        return [tuple(corner) for corner in geometry['section']]
    turn = 2 * math.pi / shape_solids.SEGMENTS
    return [(geometry['radius'] * math.cos(k * turn), geometry['radius'] * math.sin(k * turn))
            for k in range(shape_solids.SEGMENTS)]


def exact_volume(geometry):
    """Area of the section by the way of its centroid: a helix of its own, farther out than the path by the offset."""
    helix, corners = geometry['helix'], np.asarray(section_of(geometry))
    a, b = corners[:, 0], corners[:, 1]
    cross = a * np.roll(b, -1) - np.roll(a, -1) * b
    area, offset = cross.sum() / 2, ((a + np.roll(a, -1)) * cross).sum() / (3 * cross.sum())
    round_ = 2 * math.pi * helix['radius']
    lead = math.atan2(helix['pitch'], round_)
    return abs(area) * helix['turns'] * math.hypot(helix['pitch'], round_) * (
        1 + offset * math.cos(lead) ** 2 / helix['radius'])


class CoilTests(unittest.TestCase):
    ROWS = ({'radius': 5, 'pitch': 1.5, 'length': 6, 'depth': .9}, {'radius': 14, 'pitch': 12, 'length': 30, 'depth': 6.9},
            {'radius': 7, 'pitch': 10, 'length': 15, 'depth': 1.6})

    def test_threads_against_the_exact_volume(self):
        """The union of hulls was up to 4.7 % too heavy, and one kind of diagonal gave left threads 1.9 % less."""
        for row in self.ROWS:
            volumes = []
            for hand in ('right', 'left'):
                with self.subTest(hand=hand, **row):
                    node = coil_node(THREAD.format(hand=hand, **row))
                    solid = shape_solids.primitive_solid(node)
                    volumes.append(solid.volume())
                    self.assertAlmostEqual(solid.volume() / exact_volume(node['geometry']), .9982, delta=.0004)
                    self.assertEqual((len(solid.decompose()), solid.genus()), (1, 0))
            self.assertAlmostEqual(volumes[0], volumes[1], delta=1e-4 * volumes[0])

    def test_coils_along_every_axis(self):
        for axis, hand in (('X', 'right'), ('Y', 'left'), ('Z', 'right')):
            node = coil_node(f"model.helix('S', 6, 3, 4, 0.8, center=(30, 5, 7), axis='{axis}', handed='{hand}', start_deg=30)\n")
            solid = shape_solids.primitive_solid(node)
            self.assertAlmostEqual(solid.volume() / exact_volume(node['geometry']), .9982, delta=.0004)
            box = np.asarray(solid.bounding_box()).reshape(2, 3)
            place, along = np.array((30., 5., 7.)), 'XYZ'.index(axis)
            for k in range(3):
                wanted = (place[k], place[k] + 12.) if k == along else (place[k] - 6., place[k] + 6.)
                self.assertAlmostEqual(box[0, k], wanted[0] - .8, delta=.05)
                self.assertAlmostEqual(box[1, k], wanted[1] + .8, delta=.05)

    def test_one_mesh_without_a_union(self):
        node = coil_node("model.helix('S', 3, 6, 19, 1.5)\n")
        started = time.perf_counter()
        with patch.object(shape_solids, '_hull_chain', side_effect=AssertionError('a union of hulls')):
            solid = shape_solids.primitive_solid(node)
        self.assertLess(solid.num_tri(), 2 * 64 * 19 * 60 + 200)
        self.assertLess(time.perf_counter() - started, 3.)                   # 7 to 9 s for the union

    def test_a_thread_on_its_rod_is_one_body(self):
        from solidworks_mcp.shape_draft import draft_components
        for hand in ('right', 'left'):
            code = THREAD.format(hand=hand, radius=5, pitch=1.5, length=20, depth=.9)
            solid = draft_components(run_program(code))['T']['solid']
            self.assertEqual(len([piece for piece in solid.decompose() if piece.volume() > 1e-4]), 1)
            rod = math.pi * 25 * 60
            coil = exact_volume(coil_node(code)['geometry'])
            self.assertAlmostEqual(solid.volume(), rod + coil, delta=.012 * rod)

    def test_turns_that_touch_are_united(self):
        """The constructors refuse 2 x wire >= pitch; a steep coil can still meet itself."""
        steep = {'radius': 5.25, 'pitch': 6.7, 'turns': 1.7, 'center': [0., 0., 0.], 'axis': 'X', 'handed': 'right', 'start_deg': 0.}
        geometry = {'helix': steep, 'radius': 3.3}
        self.assertFalse(turns_apart(steep, section_of(geometry)))
        with patch.object(shape_solids, '_joined_rings', side_effect=AssertionError('one mesh')):
            solid = shape_solids.primitive_solid({'kind': 'tube', 'geometry': geometry})
        self.assertGreater(solid.volume(), 0.)

    def test_turns_apart(self):
        flat = {'radius': 10., 'pitch': 4.}                          # turns 3.99 mm apart at the path
        band = lambda width, inner=-1.: [(inner, -width / 2), (inner, width / 2), (1., width / 2), (1., -width / 2)]
        self.assertTrue(turns_apart(flat, band(3.9)))
        self.assertFalse(turns_apart(flat, band(3.999)))
        self.assertFalse(turns_apart(flat, band(1., -10.)))          # reaches the axis
        # Widest at the crest, where the turns are farthest apart; and the same upside down.
        self.assertTrue(turns_apart({'radius': 2., 'pitch': 4.}, [(-1., -.5), (-1., .5), (1., 1.8), (1., -1.8)]))
        self.assertFalse(turns_apart({'radius': 2., 'pitch': 4.}, [(-1., -1.8), (-1., 1.8), (1., .5), (1., -.5)]))

    def test_a_section_given_clockwise(self):
        node = coil_node(THREAD.format(hand='right', **self.ROWS[0]))
        turned = {**node, 'geometry': {**node['geometry'], 'section': list(reversed(node['geometry']['section']))}}
        self.assertAlmostEqual(shape_solids.primitive_solid(turned).volume(), shape_solids.primitive_solid(node).volume(), delta=.2)


if __name__ == '__main__':
    unittest.main()
