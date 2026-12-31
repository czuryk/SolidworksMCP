"""How many faces SolidWorks will make of a drafted body; COM-free.

A scoop with a mesh of ribs came out with 1 494 faces instead of 600 and was designed and built a second time. The draft
knows which component made every facet of a body, and the recipe of that component says which facets are one native face:
all strips of an arc of an outline, one segment of a turned profile, one side of a loft.
"""

from __future__ import annotations

import collections
import math
import time

import numpy as np

from .cache_budget import WeighedCache

SMOOTH_DEG = 14.               # facets of a face without a recipe here turn by less from one to the next
SAME_PLANE = 1e-4              # rad: flat faces side by side that differ by less become one
LEAST_MM2 = 1e-3               # less than this is no face
CHUNK = 2_000_000              # distances computed at once

# A component keeps the number of its mesh while the draft cache keeps it: an edit labels only what it changed.
_tables = WeighedCache('face labels', share=.04)
_counts = WeighedCache('face counts', share=.01, entries=512)


def _nearest(points, normals, starts, ends, owner):
    """The owner of the segment (2D) nearest to every point; between two at a corner, the one that faces as the facet."""
    way = ends - starts
    size = np.maximum((way ** 2).sum(axis=1), 1e-18)
    across = np.column_stack([way[:, 1], -way[:, 0]]) / np.sqrt(size)[:, None]
    found = np.empty(len(points), np.int64)
    step = max(1, CHUNK // len(starts))
    for low in range(0, len(points), step):
        part, facing = points[low:low + step], normals[low:low + step]
        from_start = part[:, None, :] - starts[None]
        share = np.clip((from_start * way[None]).sum(axis=2) / size[None], 0., 1.)
        apart = np.linalg.norm(from_start - share[..., None] * way[None], axis=2)
        aligned = np.abs(facing @ across.T)
        found[low:low + step] = np.argmin(apart + (1. - aligned) * 2., axis=1)
    return owner[found]


def _polyline(item):
    """Points along one segment of an outline (the corners of a line, an arc or spline in small steps)."""
    if item['kind'] == 'line':
        return [item['points'][0], item['points'][1]]
    if item['kind'] == 'circle':
        return None
    if item['kind'] == 'arc':
        a, middle, b = (np.asarray(p, float) for p in item['points'])
        u, v = middle - a, b - a
        cross = np.cross(u, v)
        double = float(cross @ cross)
        if double < 1e-18:
            return [a, b]
        centre = a + np.cross((u @ u) * v - (v @ v) * u, cross) / (2. * double)
        x = a - centre
        axis = cross / math.sqrt(double)
        y = np.cross(axis, x)
        end = math.atan2(float((b - centre) @ y), float((b - centre) @ x)) % (2 * math.pi)
        return [centre + math.cos(end * k / 24.) * x + math.sin(end * k / 24.) * y for k in range(25)]
    return item['points']


def _extrude_faces(node, plans, local, normals):
    plan = plans.get(node['id'])
    outline = plans.get((plan or {}).get('profile'))
    if not outline:
        return None
    frame = outline['frame']
    origin, x, y, z = (np.asarray(frame[key], float) for key in ('origin', 'x_axis', 'y_axis', 'normal'))
    starts, ends, owner, index = [], [], [], 2
    for loop in outline['loops']:
        for item in loop:
            points = _polyline(item)
            if points is None:
                centre = np.asarray(item['center'], float)
                points = [centre + item['radius'] * (math.cos(t) * x + math.sin(t) * y)
                          for t in np.linspace(0., 2 * math.pi, 49)]
            elif item.get('closed'):
                points = list(points) + [points[0]]
            flat = (np.asarray(points, float) - origin) @ np.column_stack([x, y])
            starts.append(flat[:-1])
            ends.append(flat[1:])
            owner += [index] * (len(flat) - 1)
            index += 1
    along = normals @ z
    # The side facets of a tapered extrude lean by its draft angle; an end face looks along the direction.
    label = np.where(along > .999, 0, 1)
    side = np.abs(along) <= .999
    if side.any():
        flat = (local[side] - origin) @ np.column_stack([x, y])
        label[side] = _nearest(flat, normals[side] @ np.column_stack([x, y]), np.vstack(starts), np.vstack(ends),
                               np.asarray(owner))
    return label


def _revolve_faces(node, local, normals):
    from .shape_draft import _axis_base
    from .shape_program import AXES, CROSS_AXES
    g = node['geometry']
    axis = g.get('axis', 'Y')
    start, ca, cb = _axis_base(g, axis)
    main, (a, b) = AXES.index(axis), (AXES.index(k) for k in CROSS_AXES[axis])
    height = local[:, main] - start
    across = np.column_stack([local[:, a] - ca, local[:, b] - cb])
    radius = np.linalg.norm(across, axis=1)
    out = (across * normals[:, [a, b]]).sum(axis=1) / np.maximum(radius, 1e-9)
    profile = [(float(h), max(float(r), 0.)) for h, r in g['profile']]
    if g.get('closed'):
        profile.append(profile[0])
    else:
        profile = [(profile[0][0], 0.)] + profile + [(profile[-1][0], 0.)]
    points = np.asarray(profile, float)
    return _nearest(np.column_stack([height, radius]), np.column_stack([normals[:, main], out]), points[:-1], points[1:],
                    np.arange(len(points) - 1))


def _path_faces(node, local, normals):
    """A tube: its ends, and one face (two halves of a section drawn as two arcs) for every piece of the path.

    The draft joins hulls from section to section; walls left between two of them get -1 - (face around them)."""
    from .shape_pipe import helix_sample, pipe_segments, sample
    g = node['geometry']
    halves, recipe = not g.get('helix'), str(g.get('recipe') or '')
    if g.get('helix'):
        path, _ = helix_sample(g['helix'])
        path, piece = np.asarray(path, float), np.zeros(len(path) - 1, np.int64)
    elif g.get('bend_radius') is not None and len(g['points']) > 2:
        path, piece = [], []
        for k, segment in enumerate(pipe_segments(g['points'], float(g['bend_radius']))):
            points, _ = sample([segment])
            path += points if not path else points[1:]
            piece += [k] * (len(path) - 1 - len(piece))
        path, piece = np.asarray(path, float), np.asarray(piece)
        halves = recipe != 'pipe_lines_v2'
    elif len(g['points']) == 2:
        path, piece = np.asarray(g['points'], float), np.zeros(1, np.int64)
        halves = not recipe.startswith('tube_cylinder')
    else:
        from .shape_draft import _hermite
        path, _ = _hermite(g['points'])
        path = np.asarray(path, float)
        # A tube of several radii is one loft with one face around.
        halves = node['kind'] == 'tube'
        spans = len(g['points']) - 1 if halves else 1
        piece = np.minimum(np.arange(len(path) - 1) * spans // (len(path) - 1), spans - 1)
    from scipy.spatial import cKDTree
    middle = (path[:-1] + path[1:]) / 2.
    fine = np.vstack([path[:-1] + (path[1:] - path[:-1]) * share for share in (.1, .3, .5, .7, .9)])
    near = cKDTree(fine).query(local)[1] % len(middle)
    way = path[1:] - path[:-1]
    way /= np.maximum(np.linalg.norm(way, axis=1), 1e-12)[:, None]
    label = piece[near] * 2 + 2
    if halves:
        seam = np.cross(way, [0., 0., 1.]) + .37 * np.cross(way, [0., 1., 0.])
        label += (((local - middle[near]) * seam[near]).sum(axis=1) > 0).astype(np.int64)
    for end, at, out, step, here in ((0, path[0], -way[0], path[1] - path[0], near <= 1),
                                     (1, path[-1], way[-1], path[-1] - path[-2], near >= len(middle) - 2)):
        # The section stands across the tangent, the first chord of the path leans a little from it.
        label[here & (normals @ out > .97) & (np.abs((local - at) @ out) < .25 * np.linalg.norm(step))] = end
    within = (label > 1) & (np.abs((normals * way[near]).sum(axis=1)) > .9)
    return np.where(within, -1 - label, label)


def _loft_faces(node, local, normals):
    from .shape_draft import loft_rings
    from .shape_program import AXES
    g = node['geometry']
    main = AXES.index(g.get('axis', 'Z'))
    rings = [np.asarray(ring, float) for ring in loft_rings(g)]
    if len({len(ring) for ring in rings}) != 1:
        return None
    others = [k for k in range(3) if k != main]
    at = np.array([ring[0, main] for ring in rings])
    order = np.argsort(at)
    at, stack = at[order], np.stack(rings)[order][:, :, others]
    count = stack.shape[1]
    ends = np.abs(normals[:, main]) > .9999
    label = np.where(normals[:, main] > 0, 0, 1)
    side = np.flatnonzero(~ends)
    span = np.clip(np.searchsorted(at, local[side, main]) - 1, 0, len(at) - 2)
    share = ((local[side, main] - at[span]) / np.maximum(at[span + 1] - at[span], 1e-12))[:, None, None]
    linear = g.get('spans') == 'linear'
    step = max(1, CHUNK // (4 * count))
    for low in range(0, len(side), step):
        part = slice(low, low + step)
        ring = stack[span[part]] * (1. - share[part]) + stack[span[part] + 1] * share[part]
        way = np.roll(ring, -1, axis=1) - ring
        from_start = local[side[part]][:, None, others] - ring
        along = np.clip((from_start * way).sum(axis=2) / np.maximum((way ** 2).sum(axis=2), 1e-18), 0., 1.)
        apart = np.linalg.norm(from_start - along[..., None] * way, axis=2)
        label[side[part]] = 2 + np.argmin(apart, axis=1) + (span[part] * count if linear else 0)
    return label


def _section_faces(node, local, normals):
    """A loft of elliptical sections: its ends and one face around, or one for every span of a linear one."""
    from .shape_draft import _axis_base
    from .shape_program import AXES
    g = node['geometry']
    axis = g.get('axis', 'Y')
    main = AXES.index(axis)
    label = np.full(len(local), 2)
    if g.get('spans') == 'linear':
        heights = np.asarray([row[0] for row in g['sections']], float)
        label += np.clip(np.searchsorted(heights, local[:, main] - _axis_base(g, axis)[0]) - 1, 0, len(heights) - 2)
    ends = np.abs(normals[:, main]) > .9999
    return np.where(ends, np.where(normals[:, main] > 0, 0, 1), label)


def _rounded_faces(node, local, normals):
    from .shape_program import AXES
    g = node['geometry']
    main = AXES.index(g.get('axis', 'Z'))
    others = [k for k in range(3) if k != main]
    ends = np.abs(normals[:, main]) > .9999
    flat = np.abs(normals[:, others]).max(axis=1) > 1. - 1e-6
    way = np.argmax(np.abs(normals[:, others]), axis=1)
    facing = normals[:, others] > 0
    side = 2 + way * 2 + facing[np.arange(len(way)), way]
    corner = 6 + facing[:, 0] * 1 + facing[:, 1] * 2
    return np.where(ends, np.where(normals[:, main] > 0, 0, 1), np.where(flat, side, corner))


def _skin_faces(seeds, sheets, local):
    """Of a knit or a cut with a surface: the sheet every facet comes from; every sheet is one native face."""
    from scipy.spatial import cKDTree
    points, owner = [], []
    for k, seed in enumerate(seeds):
        sheet = sheets.get(seed)
        if sheet is None:
            continue
        corners = np.asarray(sheet[0], float)[np.asarray(sheet[1], np.int64)]
        points += [corners.mean(axis=1), corners.reshape(-1, 3) * .8 + np.repeat(corners.mean(axis=1), 3, axis=0) * .2]
        owner += [np.full(len(points[-2]), k), np.full(len(points[-1]), k)]
    if not points:
        return None
    return np.concatenate(owner)[cKDTree(np.vstack(points)).query(local)[1]]


def _labels(node, plans, local, normals, face, sheets):
    """The native face of its component every facet lies on, or None: no recipe here."""
    kind = node['kind']
    if kind == 'prism':
        return face
    if kind == 'ellipsoid':
        return np.zeros(len(face), np.int64)
    if kind == 'dome':
        signed = node['geometry'].get('axis', 'Y')
        way = normals[:, 'XYZ'.index(signed[-1])] * (-1. if signed.startswith('-') else 1.)
        return (way < -.9999).astype(np.int64)
    if kind in ('knit', 'cut_with_surface'):
        return _skin_faces(_leaves(node, sheets['nodes']), sheets['meshes'], local)
    if kind == 'extrude':
        return _extrude_faces(node, plans, local, normals)
    if kind == 'revolve':
        return _revolve_faces(node, local, normals)
    if kind in ('tube', 'variable_tube') and not node['geometry'].get('section'):
        return _path_faces(node, local, normals)
    if kind == 'loft':
        return _loft_faces(node, local, normals)
    if kind == 'sectioned_solid':
        return _section_faces(node, local, normals)
    if kind == 'rounded_prism':
        return _rounded_faces(node, local, normals)
    return None


def _leaves(node, nodes):
    """The sheets a knit joins, those of a knit it joins included."""
    found = []
    for seed in node['geometry'].get('seeds') or []:
        inner = nodes.get(seed)
        found += _leaves(inner, nodes) if inner is not None and inner['kind'] == 'knit' else [seed]
    return found


def _joined(count, first, second):
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    return connected_components(coo_matrix((np.ones(len(first)), (first, second)), (count, count)), False)[1]


def _facets(mesh):
    """(corner points, doubled areas, unit normals, corners by index) of the facets of a manifold mesh."""
    faces = np.asarray(mesh.tri_verts, np.int64)
    corners = np.asarray(mesh.vert_properties, float)[:, :3][faces]
    cross = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
    double = np.linalg.norm(cross, axis=1)
    return corners, double, cross / np.maximum(double, 1e-18)[:, None], faces


def _edges(faces):
    """The two facets of every edge, or None for a mesh with an open edge."""
    a, b = faces.ravel(), np.roll(faces, -1, axis=1).ravel()
    order = np.lexsort((np.maximum(a, b), np.minimum(a, b)))
    return None if len(order) % 2 else (order[::2] // 3, order[1::2] // 3)


def _angles(normals, first, second):
    return np.arctan2(np.linalg.norm(np.cross(normals[first], normals[second]), axis=1),
                      np.einsum('ij,ij->i', normals[first], normals[second]))


class Makers:
    """Which native face of its component every facet of a body lies on.

    Decided once on the component as it was made: every flat piece of its mesh has a number that cuts, joins and copies
    keep (face_id), so slivers beside an edge cannot go to the wrong face."""

    def __init__(self, program, drafted):
        from .shape_freeform import FREEFORM_KINDS, plan_freeform
        meta = getattr(drafted, 'meta', None) or {}
        self.owners, self.primitives = meta.get('owners') or {}, meta.get('primitives') or {}
        self.nodes = {node['id']: node for node in program['nodes']}
        self.plans, self.tables = {}, {}
        for node in program['nodes']:
            if node['kind'] in FREEFORM_KINDS and node['kind'] in ('plane', 'outline', 'extrude'):
                try:
                    self.plans[node['id']] = plan_freeform(node['kind'], node['id'], node['geometry'], self.plans)
                except Exception:          # a sheet or a face among its inputs: counted by its shape
                    continue
        self.sheets = {'nodes': self.nodes,
                       'meshes': {name: item['sheet'] for name, item in drafted.items() if item.get('sheet') is not None}}

    def _found(self, node, middle, normals, source):
        try:
            return _labels(node, self.plans, middle, normals, source, self.sheets)
        except Exception:                  # A count is a hint: a recipe it cannot read is counted by its shape.
            return None

    def table(self, number):
        """(numbers of the flat pieces, their labels) of a component as made; None: it is not kept."""
        if number not in self.tables and _tables.get(number) is not None:
            _tables.touch(number)
            self.tables[number] = _tables[number]
        if number not in self.tables:
            name = self.owners.get(number)
            solid = self.primitives.get(name)
            self.tables[number] = None
            if solid is not None and int(solid.original_id()) == number:
                mesh = solid.to_mesh()
                corners, double, normals, faces = _facets(mesh)
                source = np.asarray(mesh.face_id, np.int64)
                label = self._found(self.nodes[name], corners.mean(axis=1), normals, source)
                if label is None:
                    edges = _edges(faces)
                    if edges is None:
                        return None
                    smooth = _angles(normals, *edges) < math.radians(SMOOTH_DEG)
                    label = _joined(len(faces), edges[0][smooth], edges[1][smooth])
                # The largest facet of a flat piece speaks for all of it.
                order = np.lexsort((-double, source))
                pieces, at = np.unique(source[order], return_index=True)
                self.tables[number] = pieces, label[order][at]
                _tables.put(number, self.tables[number])
        return self.tables[number]

    def labels(self, number, part, place, middle, normals, source):
        """Labels of the facets a component left on a body; None: count them by their shape."""
        table = self.table(number)
        if table is not None:
            at = np.minimum(np.searchsorted(table[0], source[part]), len(table[0]) - 1)
            if (table[0][at] == source[part]).all():
                return table[1][at]
        node = self.nodes.get(self.owners.get(number))
        if node is None:
            return None
        turn, shift = place[:3], place[3]
        return self._found(node, (middle[part] - shift) @ turn.T, normals[part] @ turn.T, source[part])


def count_faces(solid, makers):
    """{component: native faces it makes} of a draft solid; None when its mesh is not closed."""
    mesh = solid.to_mesh()
    corners, double, normals, faces = _facets(mesh)
    edges = _edges(faces)
    if edges is None or not len(faces):
        return None
    first, second = edges
    middle, source = corners.mean(axis=1), np.asarray(mesh.face_id, np.int64)
    runs, bounds = np.asarray(mesh.run_original_id, np.int64), np.asarray(mesh.run_index, np.int64) // 3
    places = np.asarray(mesh.run_transform, float).reshape(-1, 4, 3)
    if len(places) != len(runs):                # a primitive nothing was done to
        places = np.tile(np.vstack([np.eye(3), np.zeros(3)]), (len(runs), 1, 1))
    run = np.repeat(np.arange(len(runs)), np.diff(bounds))
    label, smooth = np.zeros(len(faces), np.int64), np.zeros(len(faces), bool)
    for k, number in enumerate(runs):
        if bounds[k + 1] > bounds[k]:
            part = slice(bounds[k], bounds[k + 1])
            found = makers.labels(int(number), part, places[k], middle, normals, source)
            if found is None:
                smooth[part] = True
            else:
                label[part] = found
    turn, real, outside = _angles(normals, first, second), double > 1e-9, label >= 0
    label = np.where(outside, label, -1 - label)
    same = (run[first] == run[second]) & (label[first] == label[second]) & (
        ~smooth[first] | (turn < math.radians(SMOOTH_DEG)))
    group = _joined(len(faces), first[same], second[same])
    # Flat faces of two components in one plane become one.
    seen = np.flatnonzero(real)
    lead = np.zeros(int(group.max()) + 1, np.int64)
    lead[group[seen]] = seen
    bent = np.zeros(len(lead), bool)
    np.logical_or.at(bent, group[seen], np.einsum('ij,ij->i', normals[seen], normals[lead[group[seen]]]) < 1. - 1e-7)
    flat = (turn < SAME_PLANE) & real[first] & real[second] & ~bent[group[first]] & ~bent[group[second]]
    group = _joined(len(lead), group[first[flat]], group[second[flat]])[group]
    found = np.flatnonzero(np.bincount(group, weights=double / 2. * outside) > LEAST_MM2)
    largest = np.lexsort((-double, group))
    largest = largest[np.unique(group[largest], return_index=True)[1]]
    return collections.Counter(makers.owners.get(int(runs[run[at]]), '') for at in largest[found])


def face_makers(program, drafted, names=None, time_limit=3.):
    """{body: {component: faces it makes}} of the bodies a program leaves; bodies the time limit leaves out are
    missing. Fillets and chamfers are not drafted: their faces do not count."""
    if not (getattr(drafted, 'meta', None) or {}).get('owners'):
        return {}
    started, makers, result = time.perf_counter(), None, {}
    for name, item in drafted.items():
        if item.get('consumed_by') or item.get('helper') or item.get('solid') is None or (
                names is not None and name not in names):
            continue
        key = program.get('program_hash'), name
        found = _counts.get(key) if key[0] else None
        if found is None:
            if time.perf_counter() - started > time_limit:
                break
            makers = makers or Makers(program, drafted)
            found = count_faces(item['solid'], makers)
            if found and key[0]:
                _counts.put(key, dict(found))
        if found:
            result[name] = dict(found)
    return result


def predicted_faces(program, drafted, names=None, time_limit=3.):
    """{body: native faces expected}; {} when the draft has no solids."""
    return {name: sum(found.values()) for name, found in face_makers(program, drafted, names, time_limit).items()}


def foretold(program, drafted):
    """predicted_faces for the answer of analyze: a count that fails is left out, never an error."""
    try:
        return predicted_faces(program, drafted)
    except Exception:
        return {}
