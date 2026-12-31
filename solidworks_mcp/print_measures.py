"""What a printer needs to know of a mesh: walls that are too thin, slots a slicer closes, the pieces and gaps of a row
of cut-outs; COM-free."""

from __future__ import annotations

import math

import numpy as np

from .shape_program import ProgramError
from .triangle_boxes import GROUP, TriangleBoxes, _expand

CHUNK = 4096                    # rays that read the box tree together
PER_MM2 = 1.5                   # samples of a surface
SAMPLES = (4000, 120000)        # at least, at most
FACING = .819                   # faces within 35 degrees of parallel bound a wall or a slot; blunter ones meet at an edge
MIN_SLOT_MM = .4                # one line of a 0.4 mm nozzle
MIN_WALL_MM = 1.2
ROW_STEP_MM = .02
MAX_SPOTS = 20
FEW = (1000, 20000)             # samples of a group and of all of them up to which the gaps between groups are looked at


def _triangles(mesh):
    return np.asarray(mesh['triangles'] if isinstance(mesh, dict) else mesh, float).reshape(-1, 3, 3)


class Rays:
    """The first triangle many rays meet, by a tree of boxes."""

    def __init__(self, triangles):
        corners = _triangles(triangles)
        cross = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
        double = np.linalg.norm(cross, axis=1)
        real = double > 1e-12
        self.corners, self.area = corners[real], double[real] / 2.
        self.kept = np.flatnonzero(real)                       # numbers of the triangles given
        self.normals = cross[real] / double[real][:, None]
        if not len(self.corners):
            raise ProgramError('MESH_EMPTY', 'There are no triangles to measure')
        self.boxes = TriangleBoxes(self.corners)
        self.a, self.e1, self.e2 = self.corners[:, 0], self.corners[:, 1] - self.corners[:, 0], \
            self.corners[:, 2] - self.corners[:, 0]

    def first(self, origins, directions, reach, skip=1e-6):
        """(distance, triangle): inf and -1 where nothing stands within reach."""
        origins = np.asarray(origins, float).reshape(-1, 3)
        directions = np.broadcast_to(np.asarray(directions, float), origins.shape)
        distance, triangle = np.full(len(origins), np.inf), np.full(len(origins), -1, np.int64)
        for start in range(0, len(origins), CHUNK):
            part = slice(start, start + CHUNK)
            distance[part], triangle[part] = self._some(origins[part], directions[part], float(reach), skip)
        return distance, triangle

    def _some(self, start, way, reach, skip):
        end = start + way * reach
        low, high = np.minimum(start, end) - 1e-9, np.maximum(start, end) + 1e-9
        turned = 1. / np.where(np.abs(way) > 1e-12, way, np.where(way < 0, -1e-12, 1e-12))
        levels = self.boxes.levels
        level = len(levels) - 1
        count = len(levels[level][0])
        ray, node = np.repeat(np.arange(len(start)), count), np.tile(np.arange(count), len(start))
        while True:
            box_low, box_high = levels[level]
            for axis in range(3):
                keep = (box_low[node, axis] <= high[ray, axis]) & (box_high[node, axis] >= low[ray, axis])
                ray, node = ray[keep], node[keep]
            one = (box_low[node] - start[ray] - 1e-9) * turned[ray]
            two = (box_high[node] - start[ray] + 1e-9) * turned[ray]
            keep = np.minimum(one, two).max(axis=1) <= np.maximum(one, two).min(axis=1)
            ray, node = ray[keep], node[keep]
            if not level:
                break
            level -= 1
            ray, node = _expand(ray, node, GROUP, len(levels[level][0]))
        facet = self.boxes.order[node]
        # Moeller and Trumbore, pair by pair.
        way_of, e1, e2 = way[ray], self.e1[facet], self.e2[facet]
        p = np.cross(way_of, e2)
        det = np.einsum('ij,ij->i', p, e1)
        good = np.abs(det) > 1e-14
        ray, facet, way_of, e1, e2, p, det = (item[good] for item in (ray, facet, way_of, e1, e2, p, det))
        apart, inverse = start[ray] - self.a[facet], 1. / det
        u = np.einsum('ij,ij->i', apart, p) * inverse
        q = np.cross(apart, e1)
        v = np.einsum('ij,ij->i', way_of, q) * inverse
        t = np.einsum('ij,ij->i', q, e2) * inverse
        hit = (u >= -1e-9) & (v >= -1e-9) & (u + v <= 1. + 1e-9) & (t > skip) & (t <= reach)
        ray, facet, t = ray[hit], facet[hit], t[hit]
        order = np.lexsort((facet, t, ray))    # through an edge: the facet of the lower number, in every run
        ray, facet, t = ray[order], facet[order], t[order]
        first = np.ones(len(ray), bool)
        first[1:] = ray[1:] != ray[:-1]
        distance, triangle = np.full(len(start), np.inf), np.full(len(start), -1, np.int64)
        distance[ray[first]], triangle[ray[first]] = t[first], facet[first]
        return distance, triangle

    def samples(self, zone=None, per_mm2=PER_MM2, limits=SAMPLES, facets=None):
        """(points, their triangle, the area one point stands for), spread over the surface (or over facets of it) by
        area."""
        chosen = np.arange(len(self.corners)) if facets is None else np.asarray(facets, np.int64)
        if zone is not None:
            low, high = (np.asarray(side, float) for side in zone)
            inside = ((self.corners.max(axis=1) >= low) & (self.corners.min(axis=1) <= high)).all(axis=1)
            chosen = chosen[inside[chosen]]
            if not len(chosen):
                raise ProgramError('ZONE_EMPTY', 'The zone holds no surface')
        area = self.area[chosen]
        count = int(np.clip(area.sum() * per_mm2, *limits))
        if zone is not None:
            # Large triangles reach far out of a small zone: more points, so enough of them fall into it.
            size = np.minimum(self.corners[chosen].max(axis=1), high) - np.maximum(self.corners[chosen].min(axis=1), low)
            whole = np.ptp(self.corners[chosen], axis=1)
            share = np.sort(np.maximum(size, .1) / np.maximum(whole, .1), axis=1)[:, 1:].prod(axis=1)
            count = int(np.clip(count / max(float((area * share).sum() / area.sum()), .02), *limits))
        rng = np.random.default_rng(0)
        places = (np.arange(count) + rng.random(count)) * area.sum() / count
        picked = chosen[np.minimum(np.searchsorted(np.cumsum(area), places), len(chosen) - 1)]
        one, two = np.sqrt(rng.random(count)), rng.random(count)
        weights = np.column_stack([1. - one, one * (1. - two), one * two])
        points = np.einsum('ij,ijk->ik', weights, self.corners[picked])
        each = float(area.sum() / count)
        if zone is not None:
            keep = ((points >= low) & (points <= high)).all(axis=1)
            points, picked = points[keep], picked[keep]
        return points, picked, each


def _bridged(points, label, reach, same):
    """The group of every sample again, two groups made one where same(a, b) finds no end of the wall between their
    nearest samples: a wall 1 mm high holds so few samples that gaps in them come by chance."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    from scipy.spatial import cKDTree
    few = np.flatnonzero(np.bincount(label)[label] <= FEW[0])
    if not 1 < len(few) <= FEW[1]:
        return label
    pairs = few[cKDTree(points[few]).query_pairs(reach, output_type='ndarray')]
    pairs = pairs[label[pairs[:, 0]] != label[pairs[:, 1]]]
    if not len(pairs):
        return label
    groups = np.sort(label[pairs], axis=1)
    order = np.lexsort((np.linalg.norm(points[pairs[:, 0]] - points[pairs[:, 1]], axis=1), groups[:, 1], groups[:, 0]))
    nearest = pairs[order[np.r_[True, (np.diff(groups[order], axis=0) != 0).any(axis=1)]]]
    links = label[nearest[same(*nearest.T)]]
    size = (int(label.max()) + 1,) * 2
    return connected_components(coo_matrix((np.ones(len(links)), links.T), size), False)[1][label]


def _one_piece(rays, points, way, length, sign):
    """same(a, b) of _bridged for flat walls (sign 1: the ray leaves the material at the far side) and slots (-1: it
    meets it): the same way across, the same width, and just as wide at four places between the two samples."""
    def same(a, b):
        turn = np.einsum('ij,ij->i', way[a], way[b])
        there = np.where((turn < 0)[:, None], points[b] + way[b] * length[b][:, None], points[b])
        step = there - points[a]
        good = (np.abs(turn) > .9998) & (np.abs(length[a] - length[b]) < .02) & \
            (np.abs(np.einsum('ij,ij->i', step, way[a])) < .01)
        for share in (.2, .4, .6, .8):
            far, hit = rays.first(points[a] + step * share + way[a] * 1e-4, way[a], float(length.max()) + 1., 1e-4)
            good &= (hit >= 0) & (np.abs(far - length[a]) < .02) & \
                (sign * np.einsum('ij,ij->i', rays.normals[hit], way[a]) > .98)
        return good
    return same


def _spots(points, value, each, link, extra=None, same=None):
    """Samples that lie side by side as places: where, how large, the smallest and the middle value."""
    if not len(points):
        return []
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    from scipy.spatial import cKDTree
    pairs = cKDTree(points).query_pairs(link, output_type='ndarray')
    count, label = connected_components(coo_matrix((np.ones(len(pairs)), pairs.T), (len(points),) * 2), False)
    if same is not None and count > 1:
        label = _bridged(points, label, 4. * link, same)
    order = np.argsort(label, kind='stable')
    found = []
    for members in np.split(order, np.flatnonzero(np.diff(label[order])) + 1):
        worst = members[np.argmin(value[members])]
        found.append({'at_mm': np.round(points[worst], 2).tolist(), 'smallest_mm': round(float(value[worst]), 3),
                      'middle_mm': round(float(np.median(value[members])), 3),
                      # Both sides of a wall or a slot are sampled; the area is that of one side.
                      'area_mm2': round(len(members) * each / 2., 2),
                      'box_mm': [np.round(points[members].min(axis=0), 2).tolist(),
                                 np.round(points[members].max(axis=0), 2).tolist()],
                      **({key: item[members] for key, item in (extra or {}).items()})})
    return found


def _owner(place, components, body):
    """The smallest component whose box holds a place."""
    best = None
    for name, item in (components or {}).items():
        if item.get('bodies') and body not in item['bodies']:
            continue
        low, high = (np.asarray(side, float) for side in item['bbox'])
        if ((np.asarray(place) >= low - .05) & (np.asarray(place) <= high + .05)).all():
            size = float(np.prod(np.maximum(high - low, 1e-3)))
            if best is None or size < best[0]:
                best = (size, name)
    return None if best is None else best[1]


def thin_walls(rays, min_mm=MIN_WALL_MM, zone=None, body=None, components=None, facets=None):
    """The places where two faces that look away from each other stand nearer than min_mm; facets: only walls with one
    side on these triangles."""
    points, facet, each = rays.samples(zone, facets=facets)
    if not len(points):
        raise ProgramError('ZONE_EMPTY', 'The zone holds no surface')
    inward = -rays.normals[facet]
    reach = max(4. * min_mm, 8.)
    depth, far = rays.first(points + inward * 1e-4, inward, reach, 1e-4)
    met = far >= 0
    facing = np.where(met, np.einsum('ij,ij->i', rays.normals[far], inward), 0.)
    wall = met & (facing >= FACING)
    thin = wall & (depth < min_mm - 1e-6)
    spacing = math.sqrt(each)
    spots = []
    for spot in _spots(points[thin], depth[thin], each, max(3. * spacing, 1.5 * min_mm),
                       {'facing': facing[thin], 'inward': inward[thin], 'depth': depth[thin]},
                       _one_piece(rays, points[thin], inward[thin], depth[thin], 1)):
        # Judged where it is thinnest: beside a round hole a wall opens to both sides and is no edge.
        least = spot.pop('depth')
        least = least <= 1.05 * least.min() + .01
        turned = np.degrees(np.arccos(np.clip(spot.pop('facing')[least], -1., 1.)))
        way = spot.pop('inward')
        spot = {'at_mm': spot['at_mm'], 'thickness_mm': spot['smallest_mm'], 'middle_mm': spot['middle_mm'],
                'area_mm2': spot['area_mm2'], 'box_mm': spot['box_mm']}
        axis = np.linalg.svd(way, full_matrices=False)[2][0] if len(way) > 2 else way[0]
        spot['across'] = [round(float(v), 3) + 0. for v in axis * (1. if axis[np.argmax(np.abs(axis))] > 0 else -1.)]
        if turned.min() > 8.:
            spot['wedge_deg'] = round(float(np.median(turned)), 1)      # two faces that run together to an edge
        name = _owner(spot['at_mm'], components, body)
        if name is not None:
            spot['component'] = name
        spots.append(spot)
    # A lone sample at the rim of a hole is no wall.
    spots = [spot for spot in spots if spot['area_mm2'] >= max(.25 * min_mm ** 2, each)]
    spots.sort(key=lambda spot: ('wedge_deg' in spot, -spot['area_mm2']))
    answer = {**({'body': body} if body is not None else {}), 'passed': not any('wedge_deg' not in s for s in spots),
              'samples': len(points)}
    if wall.any():
        thinnest = int(np.argmin(np.where(wall & (facing > .985), depth, np.inf)))
        if facing[thinnest] > .985:
            answer.update(min_thickness_mm=round(float(depth[thinnest]), 3), at_mm=np.round(points[thinnest], 2).tolist())
    if 'min_thickness_mm' not in answer:
        answer['min_thickness_over_mm'] = reach
    return {**answer, 'spots': spots[:MAX_SPOTS], **({'spot_count': len(spots)} if len(spots) > MAX_SPOTS else {})}


def narrow_slots(rays, min_mm=MIN_SLOT_MM, zone=None, body=None, components=None, limits=SAMPLES):
    """The places where two faces look at each other over less than min_mm of air."""
    points, facet, each = rays.samples(zone, limits=limits)
    outward = rays.normals[facet]
    gap, far = rays.first(points + outward * 1e-4, outward, min_mm, 1e-4)
    narrow = (far >= 0) & (np.einsum('ij,ij->i', rays.normals[far], -outward) >= FACING) & (gap > .005)
    spots = []
    for spot in _spots(points[narrow], gap[narrow], each, max(3. * math.sqrt(each), 2. * min_mm),
                       same=_one_piece(rays, points[narrow], outward[narrow], gap[narrow], -1)):
        spot = {'at_mm': spot['at_mm'], 'width_mm': spot['smallest_mm'], 'middle_mm': spot['middle_mm'],
                'area_mm2': spot['area_mm2'], 'box_mm': spot['box_mm']}
        name = _owner(spot['at_mm'], components, body)
        if name is not None:
            spot['component'] = name
        spots.append(spot)
    spots = [spot for spot in spots if spot['area_mm2'] >= max(.5 * min_mm ** 2, .5 * each)]
    spots.sort(key=lambda spot: -spot['area_mm2'])
    return {**({'body': body} if body is not None else {}), 'spots': spots[:MAX_SPOTS],
            **({'spot_count': len(spots)} if len(spots) > MAX_SPOTS else {})}


# ---------------------------------------------------------------------------------------------
# A row of cut-outs
# ---------------------------------------------------------------------------------------------

def _arc(first, middle, last):
    """(centre, radius, direction of the first point, direction a quarter turn on, angle) of the arc through three points."""
    a, b = middle - first, last - first
    normal = np.cross(a, b)
    size = float(normal @ normal)
    if size < 1e-18:
        raise ProgramError('INVALID_PATH_CURVE', 'from, mid and to lie on one line: leave mid out', argument='path')
    centre = first + np.cross(float(a @ a) * b - float(b @ b) * a, normal) / (2. * size)
    radius = float(np.linalg.norm(first - centre))
    one, axis = (first - centre) / radius, normal / math.sqrt(size)
    two = np.cross(axis, one)
    sweep = math.atan2(float((last - centre) @ two), float((last - centre) @ one)) % (2. * math.pi)
    return centre, radius, one, two, sweep


def _path(path):
    """(points at a list of lengths, directions into the surface or None, whole length, degrees per mm or None)."""
    try:
        first, last = (np.array([float(v) for v in path[key]]) for key in ('from', 'to'))
        middle = None if path.get('mid') is None else np.array([float(v) for v in path['mid']])
        given = None if path.get('direction') is None else np.array([float(v) for v in path['direction']])
        assert not set(path) - {'from', 'to', 'mid', 'direction'}
        assert first.shape == last.shape == (3,) and np.isfinite(first).all() and np.isfinite(last).all()
        assert given is None or given.shape == (3,) and np.linalg.norm(given) > 1e-9
    except (TypeError, ValueError, KeyError, AttributeError, AssertionError):
        raise ProgramError('INVALID_PATH_CURVE', 'path is {from: [x, y, z], to: [x, y, z]} on the surface, with mid: a third '
                           'point for an arc and direction: the way into the surface', argument='path') from None
    if middle is None:
        long = float(np.linalg.norm(last - first))
        if long < 1e-6:
            raise ProgramError('INVALID_PATH_CURVE', 'from and to are one point', argument='path')
        return (lambda s: first + (last - first) * (np.asarray(s, float) / long)[:, None]), given, long, None
    centre, radius, one, two, sweep = _arc(first, middle, last)

    def at(s):
        angle = np.asarray(s, float) / radius
        return centre + radius * (np.cos(angle)[:, None] * one + np.sin(angle)[:, None] * two)
    return at, given, radius * sweep, math.degrees(1. / radius)


def row(rays, path, depth_mm=.2, step_mm=ROW_STEP_MM, lift_mm=None):
    """The stretches of a line or an arc on a surface where the surface lies deeper than depth_mm under it: the cut-outs
    of a row with their lengths and the gaps between them."""
    at, given, long, per_mm = _path(path)
    if not 0 < depth_mm <= 100:
        raise ProgramError('INVALID_ARGUMENT', 'depth_mm is above 0 and at most 100', argument='depth_mm')
    count = int(np.clip(math.ceil(long / step_mm), 50, 40000)) + 1
    places = np.linspace(0., long, count)
    points = at(places)
    if given is None:
        given = _into(rays, points[len(points) // 2], at, long)
    lift = max(2. * depth_mm, .5) if lift_mm is None else float(lift_mm)
    reach = lift + 4. * depth_mm + 5.

    def deep(s, level=0.):
        spots = at(s)
        ways = given(spots) if callable(given) else given / np.linalg.norm(given)
        distance, _ = rays.first(spots - lift * ways, ways, reach, 0.)
        return np.where(np.isfinite(distance), distance - lift, reach) - level
    under = deep(places)
    level = float(np.quantile(under, .1))
    if not np.isfinite(level) or level > reach - lift - 1e-6:
        raise ProgramError('PATH_MISSES_SURFACE', 'The path does not lie on a surface: give points on it, or direction: the way '
                           'into the surface', argument='path')
    inside = under - level > depth_mm
    turns = np.flatnonzero(inside[1:] != inside[:-1])
    low, high = places[turns].copy(), places[turns + 1].copy()
    for _ in range(14):
        middle = (low + high) / 2.
        same = (deep(middle, level) > depth_mm) == inside[turns]
        low, high = np.where(same, middle, low), np.where(same, high, middle)
    edges = np.concatenate([[0.] if inside[0] else [], (low + high) / 2., [long] if inside[-1] else []])
    pieces = []
    for k in range(0, len(edges), 2):
        start, stop = float(edges[k]), float(edges[k + 1])
        between = under[(places >= start) & (places <= stop)] - level
        piece = {'from': np.round(at([start])[0], 3).tolist(), 'to': np.round(at([stop])[0], 3).tolist(),
                 'at_mm': round(start, 3), 'length_mm': round(stop - start, 3),
                 'depth_mm': None if not len(between) or between.max() > reach - lift - level - 1e-6 else
                 round(float(np.median(between)), 3)}
        if per_mm is not None:
            piece['span_deg'] = round((stop - start) * per_mm, 3)
        if k + 2 < len(edges):
            piece['gap_mm'] = round(float(edges[k + 2]) - stop, 3)
        if k == 0 and inside[0] or k + 2 >= len(edges) and inside[-1]:
            piece['runs_past_the_path'] = True
        pieces.append(piece)
    lengths = [piece['length_mm'] for piece in pieces]
    gaps = [piece['gap_mm'] for piece in pieces if 'gap_mm' in piece]
    return {'path_length_mm': round(long, 3), 'surface_under_path_mm': round(level, 4), 'depth_mm': depth_mm,
            'pieces': pieces, **({'length_mm': [min(lengths), max(lengths)]} if lengths else {}),
            **({'gap_mm': [min(gaps), max(gaps)]} if gaps else {})}


def _into(rays, middle, at, long):
    """The way into the surface at a path: against the normal of the facet under its middle; for an arc on a round wall
    towards (or away from) its centre at every point."""
    from .surface_points import Facets
    corners = rays.corners.reshape(-1, 3)
    points, index = np.unique(np.round(corners, 6), axis=0, return_inverse=True)
    facets = Facets(points, index.reshape(-1, 3))
    # Under the middle there may be a cut-out: the facets under several points vote.
    ways = []
    for place in at(np.linspace(0., long, 9)):
        facet, foot = facets.nearest(place)
        ways.append((round(float(np.linalg.norm(foot - place)), 3), -facets.normals[facet], place))
    near = sorted(ways, key=lambda item: item[0])[:5]
    first = near[0][1]
    if all(float(way @ first) > .999 for _, way, _ in near):
        return first
    ends = at([0., long / 2., long])
    a, b = ends[1] - ends[0], ends[2] - ends[0]
    axis = np.cross(a, b)
    if np.linalg.norm(axis) < 1e-9:
        return first
    axis /= np.linalg.norm(axis)
    centre = _arc(*ends)[0]
    sign = np.sign(sum(float(way @ (centre - place)) for _, way, place in near)) or 1.

    def towards(points):
        found = sign * (centre - points)
        return found / np.linalg.norm(found, axis=1)[:, None]
    return towards
