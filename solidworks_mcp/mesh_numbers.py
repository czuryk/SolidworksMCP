"""Numbers for a shape program read from a mesh: its CAD faces with their outlines, a section as closed lines and arcs,
stations for a lofted skin, holes and pins, the place where the pins of one part go into the holes of another, and what
overlaps; COM-free."""

from __future__ import annotations

import json
import math
from collections import OrderedDict
from pathlib import Path

import numpy as np

from .mesh_faces import OFF_MM, Faces, Welded, _frame, border_loops, segments_of
from .shape_program import ProgramError

MODES = ('cad_faces', 'sketch', 'stations', 'features', 'mate_search', 'overlap')
CACHED = 4                       # meshes whose faces are kept for the next call
MAX_SEGMENTS = 400               # of a sketch given in the answer; all of them go into save_path
_FACES = OrderedDict()


def _r(value, digits=4):
    if isinstance(value, (list, tuple, np.ndarray)):
        return [_r(v, digits) for v in value]
    found = round(float(value), digits)
    return found if found else 0.                      # no -0.0


def plane_of(given, argument='plane'):
    """{origin, x, y, normal} of {plane: 'Front' | 'Top' | 'Right', offset} or {origin, normal, x_dir}."""
    from .reference_probe import NAMED_FRAMES
    if isinstance(given, str):
        given = {'plane': given}
    if isinstance(given, dict) and given.get('plane') in NAMED_FRAMES and not set(given) - {'plane', 'offset'}:
        origin, x, y, normal = (np.asarray(v, float) for v in NAMED_FRAMES[given['plane']])
        return {'origin': origin + float(given.get('offset') or 0.) * normal, 'x': x, 'y': y, 'normal': normal}
    try:
        origin, normal = (np.array([float(v) for v in given[key]]) for key in ('origin', 'normal'))
        normal = normal / np.linalg.norm(normal)
        # As model.plane: along X, along -Z for a plane that faces X.
        x = np.array([float(v) for v in given.get('x_dir') or ((0, 0, -1) if abs(normal[0]) > .9 else (1, 0, 0))])
        x = x - normal * float(x @ normal)
        assert origin.shape == normal.shape == (3,) and np.linalg.norm(x) > 1e-9 and np.isfinite(normal).all()
    except (KeyError, TypeError, ValueError, AssertionError, AttributeError):
        raise ProgramError('INVALID_PLANE', f"{argument} is {{plane: 'Front' | 'Top' | 'Right', offset: mm}} or {{origin, "
                           'normal, x_dir}', argument=argument) from None
    x = x / np.linalg.norm(x)
    return {'origin': origin, 'x': x, 'y': np.cross(normal, x), 'normal': normal}


def _written(plane):
    return {'origin': _r(plane['origin']), 'normal': _r(plane['normal'], 7), 'x_dir': _r(plane['x'], 7)}


def _segments(found):
    """Segments as model.outline takes them, as lists of rounded numbers."""
    answer = []
    for kind, *rest in found:
        answer.append([kind, _r(rest[0]), _r(rest[1])] if kind == 'circle' else [kind, *(_r(item) for item in rest)])
    return answer


def _counted(segments):
    """'4 lines, 2 arcs' of a loop."""
    if len(segments) == 1 and segments[0][0] == 'circle':
        return f'circle r {segments[0][2]:g} at ({segments[0][1][0]:g}, {segments[0][1][1]:g})'
    kinds = [item[0] for item in segments]
    return ', '.join(f"{kinds.count(kind)} {kind}{'s' if kinds.count(kind) > 1 else ''}"
                     for kind in ('line', 'arc', 'spline') if kind in kinds)


def _area(points):
    x, y = points[:, 0], points[:, 1]
    return float((x * np.roll(y, -1) - np.roll(x, -1) * y).sum() / 2.)


# ---------------------------------------------------------------------------------------------
# Faces
# ---------------------------------------------------------------------------------------------

def _covered(surface, mesh, members):
    """The degrees around the axis a face covers."""
    first, second = _frame(surface.axis)
    local = mesh.points[mesh.faces[members]] - surface.origin
    angle = np.arctan2(local @ second, local @ first)
    middle = angle[:, :1]
    spread = (angle - middle + math.pi) % (2. * math.pi) - math.pi
    low, high = (middle[:, 0] + spread.min(axis=1)) % (2. * math.pi), np.ptp(spread, axis=1)
    order = np.argsort(low)
    low, high = low[order], low[order] + high[order]
    reach = np.maximum.accumulate(high)
    gaps = np.maximum(low[1:] - reach[:-1], 0.).sum() + max(low[0] + 2. * math.pi - reach[-1], 0.)
    return math.degrees(2. * math.pi - gaps)


def _hollow(surface, mesh, members):
    """Whether a round face is seen from its axis: a hole, not a pin."""
    middle = mesh.points[mesh.faces[members]].mean(axis=1)
    return float((np.einsum('ij,ij->i', surface.outward(middle), mesh.normals[members]) * mesh.area[members]).sum()) < 0


class Read:
    """The faces of one mesh, the largest first, as rows of an answer."""

    def __init__(self, triangles, tolerance=None):
        self.mesh = Welded(triangles)
        if not len(self.mesh.faces):
            raise ProgramError('ZONE_EMPTY', 'there are no triangles here')
        self.tolerance = OFF_MM if tolerance is None else float(tolerance)
        self.faces = Faces(self.mesh, self.tolerance)
        area = [float(self.mesh.area[members].sum()) for _, _, members in self.faces.found]
        self.order = sorted(range(len(area)), key=lambda k: -area[k])
        self.area = area
        self._rows = {}

    def outline(self, index):
        """(plane, [loop segments]) of a flat face: the outer loop first."""
        _, surface, members = self.faces.found[index]
        plane = plane_of({'origin': surface.origin.tolist(), 'normal': surface.axis.tolist()})
        loops = []
        for corners, closed in border_loops(self.mesh, members):
            points = self.mesh.points[corners]
            flat = np.column_stack([(points - plane['origin']) @ plane['x'], (points - plane['origin']) @ plane['y']])
            if len(flat) >= 2:
                loops.append((abs(_area(flat)) if closed else 0., _segments(segments_of(flat, closed, self.tolerance)), closed))
        loops.sort(key=lambda item: -item[0])
        return plane, loops

    def row(self, number):
        """The face of rank number (from 1)."""
        if number in self._rows:
            return self._rows[number]
        index = self.order[number - 1]
        kind, surface, members = self.faces.found[index]
        points = self.mesh.points[np.unique(self.mesh.faces[members])]
        row = {'face': number, 'type': kind, 'area_mm2': _r(self.area[index], 3),
               'box_mm': [_r(points.min(axis=0), 3), _r(points.max(axis=0), 3)]}
        if kind == 'plane':
            plane, loops = self.outline(index)
            row.update(plane=_written(plane), outline=' + '.join(_counted(segments) for _, segments, _ in loops),
                       segments=[item for _, segments, _ in loops for item in segments])
            if not all(closed for _, _, closed in loops):
                row['open_border'] = True
        elif kind in ('cylinder', 'cone', 'torus'):
            axis = surface.axis if surface.axis[np.argmax(np.abs(surface.axis))] > 0 else -surface.axis
            along = (points - surface.origin) @ axis
            ends = [surface.origin + axis * v for v in (along.min(), along.max())]
            row.update(side='hole' if _hollow(surface, self.mesh, members) else 'pin', axis=_r(axis, 7),
                       arc_deg=_r(_covered(surface, self.mesh, members), 1))
            if kind == 'torus':
                row.update(centre=_r(surface.origin), radius=_r(surface.radius), tube_radius=_r(surface.tube))
            else:
                row.update({'from': _r(ends[0]), 'to': _r(ends[1]), 'length_mm': _r(np.ptp(along))})
                if kind == 'cylinder':
                    row['radius'] = _r(surface.radius)
                else:
                    slope = surface.slope * float(axis @ surface.axis)
                    row.update(radii=_r([surface.radius + slope * along.min(), surface.radius + slope * along.max()]),
                               half_angle_deg=_r(math.degrees(math.atan(abs(slope))), 3))
        elif kind == 'sphere':
            row.update(side='hole' if _hollow(surface, self.mesh, members) else 'pin', centre=_r(surface.origin),
                       radius=_r(surface.radius))
        elif kind == 'extruded':
            row['along'] = _r(surface.axis, 7)
        self._rows[number] = row
        return row


def cad_faces(read, types=None, faces=None, limit=40, min_area=1.):
    numbers = range(1, len(read.order) + 1)
    if faces:
        wrong = [k for k in faces if not isinstance(k, int) or not 1 <= k <= len(read.order)]
        if wrong:
            raise ProgramError('FACE_NOT_FOUND', f'faces are numbered 1 to {len(read.order)}, the largest first; not {wrong}',
                               argument='faces')
        rows = [read.row(k) for k in faces]
    else:
        kinds = [read.faces.found[index][0] for index in read.order]
        rows = [read.row(k) for k in numbers if (not types or kinds[k - 1] in types) and
                read.area[read.order[k - 1]] >= min_area]
    share = {}
    for kind, _, members in read.faces.found:
        share[kind] = share.get(kind, 0.) + float(read.mesh.area[members].sum())
    whole = sum(share.values()) or 1.
    counts = {kind: sum(item[0] == kind for item in read.faces.found) for kind in share}
    data = {'faces_found': counts, 'area_share': {kind: _r(value / whole, 3) for kind, value in share.items()},
            'open_edges': read.mesh.open_edges, 'listed': min(len(rows), limit), 'matching': len(rows)}
    if read.faces.timed_out:
        data['warnings'] = [{'code': 'SEARCH_CUT_SHORT', 'message': 'the free faces were not taken apart to the end: give '
                                                                    'zone around what matters'}]
    whole_rows = rows
    rows = rows[:limit]
    if not faces and sum(row['type'] == 'plane' for row in rows) > 3:
        # The outlines of many faces fill an answer: a name for each here, all segments for faces=[...] or save_path.
        rows = [{key: value for key, value in row.items() if key != 'segments'} for row in rows]
        data['segments'] = 'left out of a long list: ask faces=[numbers], or give save_path'
    data['faces'] = rows
    return data, whole_rows


# ---------------------------------------------------------------------------------------------
# Sections
# ---------------------------------------------------------------------------------------------

def section_chains(mesh, strip, plane):
    """[(points (N, 3), closed)] where a plane cuts a mesh, the material on the left seen against the normal; corners
    inside one flat strip are left out."""
    height = (mesh.points - plane['origin']) @ plane['normal']
    height = np.where(np.abs(height) < 1e-9, 1e-9, height)
    up = height > 0
    sides = up[mesh.faces]
    cut = np.flatnonzero(sides.any(axis=1) & ~sides.all(axis=1))
    if not len(cut):
        return []
    corners = mesh.faces[cut]
    follow = np.roll(corners, -1, axis=1)
    crossing = up[corners] != up[follow]                       # two of the three edges of each facet
    down = up[corners] & crossing                              # the facet is left going down here
    first, second = np.argmax(down, axis=1), np.argmax(crossing & ~down, axis=1)
    rows = np.arange(len(cut))
    many = len(mesh.points)

    def node(edge):
        a, b = corners[rows, edge], follow[rows, edge]
        return np.minimum(a, b) * many + np.maximum(a, b)
    leaving, entering = node(first), node(second)
    names, index = np.unique(np.concatenate([leaving, entering]), return_inverse=True)
    low, high = names // many, names % many
    share = height[low] / (height[low] - height[high])
    places = mesh.points[low] + share[:, None] * (mesh.points[high] - mesh.points[low])
    start, end = index[:len(cut)], index[len(cut):]
    ahead, behind = {}, {}
    for k in rows:
        ahead.setdefault(int(start[k]), []).append(int(k))
        behind.setdefault(int(end[k]), []).append(int(k))
    used = np.zeros(len(cut), bool)
    chains = []

    def walk(k):
        run = [k]
        used[k] = True
        while True:
            step = next((n for n in ahead.get(int(end[run[-1]]), ()) if not used[n]), None)
            if step is None:
                return run
            used[step] = True
            run.append(step)
    beginnings = [k for k in rows if int(start[k]) not in behind]
    for k in [*beginnings, *rows]:
        if used[k]:
            continue
        run = walk(int(k))
        closed = start[run[0]] == end[run[-1]]
        kept = [] if closed else [start[run[0]]]
        for one, other in zip(run, run[1:] + (run[:1] if closed else [])):
            if strip[cut[one]] != strip[cut[other]] or len(run) < 4:
                kept.append(end[one])
        if not closed:
            kept.append(end[run[-1]])
        points = places[np.asarray(kept, np.int64)] if len(kept) else places[end[run]]
        if len(points) > 1:                                    # a plane through a corner meets it once per edge
            apart = np.linalg.norm(np.diff(points, axis=0), axis=1) > 1e-6
            points = points[np.concatenate([[True], apart])]
            if closed and len(points) > 1 and np.linalg.norm(points[0] - points[-1]) <= 1e-6:
                points = points[:-1]
        if len(points) >= (3 if closed else 2):
            chains.append((points, bool(closed)))
    return chains


def _joined(chains, limit):
    """(chains, joins): the open runs of a mesh with a missing face closed by straight lines, the shortest first."""
    whole = [item for item in chains if item[1]]
    runs = [points for points, closed in chains if not closed]
    joins = []
    while runs:
        gaps = [(float(np.linalg.norm(a[-1] - b[0])), i, j) for i, a in enumerate(runs) for j, b in enumerate(runs)]
        gap, i, j = min(gaps)
        if gap > limit:
            break
        joins.append((runs[i][-1], runs[j][0], gap))
        if i == j:
            points = runs.pop(i)
            points = points[:-1] if gap <= 1e-6 else points
            if len(points) >= 3:
                whole.append((points, True))
        else:
            tail = runs[j][1:] if gap <= 1e-6 else runs[j]
            merged = np.vstack([runs[i], tail])
            runs = [run for k, run in enumerate(runs) if k not in (i, j)] + [merged]
    return whole + [(points, False) for points in runs], [item for item in joins if item[2] > 1e-6]


def sketch(read, plane, limit_gap=None):
    size = float(np.ptp(read.mesh.points, axis=0).max())
    chains, joins = _joined(section_chains(read.mesh, read.faces.strip, plane), size * 1.5 if limit_gap is None else limit_gap)
    if not chains:
        raise ProgramError('SECTION_EMPTY', 'the plane does not cut the mesh here')

    def flat(points):
        local = np.asarray(points) - plane['origin']
        return np.column_stack([local @ plane['x'], local @ plane['y']])
    loops = []
    for points, closed in chains:
        shape = flat(points)
        area = _area(shape) if closed else 0.
        if closed and abs(area) < 1e-6:
            continue
        segments = _segments(segments_of(shape, closed, read.tolerance))
        loops.append({'closed': closed, 'area_mm2': _r(abs(area), 3), 'outline': _counted(segments), 'segments': segments,
                      '_points': shape})
    loops.sort(key=lambda item: -item['area_mm2'])
    from shapely.geometry import Point, Polygon
    rings = [Polygon(item['_points']).buffer(0) if item['closed'] else None for item in loops]
    for k, item in enumerate(loops):
        if item['closed']:
            at = Point(item['_points'][0])
            inside = sum(ring is not None and j != k and loops[j]['area_mm2'] > item['area_mm2'] and ring.contains(at)
                         for j, ring in enumerate(rings))
            item['level'] = 'hole' if inside % 2 else 'outer'
    for item in loops:
        del item['_points']
    data = {'plane': _written(plane), 'loops': loops}
    if joins:
        data['closed_by_lines'] = [{'from': _r(flat([a])[0]), 'to': _r(flat([b])[0]), 'gap_mm': _r(gap)} for a, b, gap in joins]
        data['warnings'] = [{'code': 'MESH_OPEN', 'message': 'the mesh is open where the plane cuts it: closed_by_lines says '
                                                             'which stretches are straight lines across the gap'}]
    return data


# ---------------------------------------------------------------------------------------------
# Stations
# ---------------------------------------------------------------------------------------------

def _resampled(points, closed, count):
    run = np.vstack([points, points[:1]]) if closed else points
    length = np.concatenate([[0.], np.cumsum(np.linalg.norm(np.diff(run, axis=0), axis=1))])
    places = np.linspace(0., length[-1], count + 1)[:-1] if closed else np.linspace(0., length[-1], count)
    return np.column_stack([np.interp(places, length, run[:, k]) for k in range(3)]), float(length[-1])


def stations(read, planes, count, near=None):
    """The same number of points around every section, point k of one beside point k of the next."""
    before, rows = None, []
    for offset, plane in planes:
        chains, _ = _joined(section_chains(read.mesh, read.faces.strip, plane), 1e-3)
        if not chains:
            raise ProgramError('SECTION_EMPTY', f'nothing is cut at {offset:g}', at=offset)

        def rank(item):
            points, closed = item
            if near is not None:
                return float(np.linalg.norm(points - near, axis=1).min())
            run = np.vstack([points, points[:1]]) if closed else points
            return -float(np.linalg.norm(np.diff(run, axis=0), axis=1).sum())
        points, closed = min(chains, key=rank)
        fine, length = _resampled(points, closed, count * (16 if closed else 1))
        if closed:
            # Where the ring begins: beside the start of the station before, or at its end along x of the plane.
            if before is None:
                start = int(np.argmax((fine - plane['origin']) @ plane['x']))
                found = np.roll(fine, -start, axis=0)[::16]
            else:
                shift = plane['origin'] - planes[len(rows) - 1][1]['origin']
                tries = [np.roll(way, -k, axis=0)[::16] for way in (fine, fine[::-1]) for k in range(len(fine))]
                cost = [float(((item - before - shift) ** 2).sum()) for item in tries]
                found = tries[int(np.argmin(cost))]
        else:
            found = fine
            if before is not None and len(before) == len(found) and \
                    ((found[::-1] - before) ** 2).sum() < ((found - before) ** 2).sum():
                found = found[::-1]
        if rows and rows[-1]['closed'] != closed:
            raise ProgramError('SECTIONS_DIFFER', f"the section at {offset:g} is {'closed' if closed else 'open'} and the one "
                               'before it is not: loft them apart, or name the wanted curve with near', at=offset)
        rows.append({'at': _r(offset), 'closed': closed, 'length_mm': _r(length, 3), 'points': _r(found),
                     **({'curves_here': len(chains)} if len(chains) > 1 else {})})
        before = found
    return rows


# ---------------------------------------------------------------------------------------------
# Holes, pins, pockets
# ---------------------------------------------------------------------------------------------

def _ray(read):
    from .surface_points import Facets
    if not hasattr(read, 'facets'):
        read.facets = Facets(read.mesh.points, read.mesh.faces)
    return read.facets


def features(read, smallest_arc=200.):
    """{holes, pins, pockets, bosses}: round ones by the cylinders on one axis, others by the loops in flat faces."""
    mesh, found = read.mesh, read.faces.found
    round_faces = []
    for index, (kind, surface, members) in enumerate(found):
        if kind not in ('cylinder', 'cone'):
            continue
        axis = surface.axis if surface.axis[np.argmax(np.abs(surface.axis))] > 0 else -surface.axis
        points = mesh.points[np.unique(mesh.faces[members])]
        along = points @ axis
        foot = surface.origin - axis * float(surface.origin @ axis)
        slope = surface.slope * float(axis @ surface.axis) if kind == 'cone' else 0.
        base = surface.radius - slope * float(surface.origin @ axis) if kind == 'cone' else surface.radius
        round_faces.append({'index': index, 'axis': axis, 'foot': foot, 'low': float(along.min()), 'high': float(along.max()),
                            'radii': (base + slope * float(along.min()), base + slope * float(along.max())), 'kind': kind,
                            'hole': _hollow(surface, mesh, members), 'arc': _covered(surface, mesh, members)})
    holes, pins, taken = [], [], set()
    while round_faces:
        seed = max(round_faces, key=lambda item: (item['kind'] == 'cylinder', item['high'] - item['low']))
        mates = [item for item in round_faces if item['hole'] == seed['hole'] and
                 abs(float(item['axis'] @ seed['axis'])) > 1. - 1e-6 and np.linalg.norm(item['foot'] - seed['foot']) < .02]
        # Steps of one hole follow each other along the axis.
        span, group = [seed['low'], seed['high']], [seed]
        grown = True
        while grown:
            grown = False
            for item in mates:
                if not any(item is other for other in group) and item['low'] <= span[1] + .05 and item['high'] >= span[0] - .05:
                    group.append(item)
                    span = [min(span[0], item['low']), max(span[1], item['high'])]
                    grown = True
        round_faces = [item for item in round_faces if not any(item is other for other in group)]
        if max(item['arc'] for item in group) < smallest_arc:
            continue
        taken.update(item['index'] for item in group)
        group.sort(key=lambda item: (item['low'], item['high']))
        axis, foot = seed['axis'], seed['foot']
        middle = foot + axis * (seed['low'] + seed['high']) / 2.
        widest = max(max(item['radii']) for item in group)
        ends = []
        for side in (1., -1.):
            met = _ray(read).hit(middle, side * axis)
            ends.append(None if met is None else float(met[1] @ axis))
        steps = [{'from': _r(item['low'] - span[0]), 'to': _r(item['high'] - span[0]),
                  **({'radius': _r(item['radii'][0])} if item['kind'] == 'cylinder' else {'radii': _r(item['radii'])}),
                  **({'arc_deg': _r(item['arc'], 1)} if item['arc'] < 359. else {})} for item in group]
        row = {'axis': _r(axis, 7), 'radius': _r(min(seed['radii'])), 'from': _r(foot + axis * span[0]),
               'to': _r(foot + axis * span[1])}
        if seed['hole']:
            # The axis of a blind hole meets its bottom near the end; that of a through hole runs on into the open.
            shut = [ends[0] is not None and ends[0] <= span[1] + 1.2 * widest, ends[1] is not None and
                    ends[1] >= span[0] - 1.2 * widest]
            low, high = (min(span[0], ends[1]) if shut[1] else span[0]), (max(span[1], ends[0]) if shut[0] else span[1])
            row.update(through=not any(shut), depth_mm=_r(high - low))
            if shut[0] != shut[1]:
                # opening: where it is entered; direction: out of the material there.
                row.update(opening=_r(foot + axis * (low if shut[0] else high)), out=_r(-axis if shut[0] else axis, 7))
            elif not any(shut):
                row.update(opening=_r(foot + axis * high), out=_r(axis, 7))
        else:
            free = ends[0] is not None and abs(ends[0] - span[1]) <= 1.2 * widest
            back = ends[1] is not None and abs(ends[1] - span[0]) <= 1.2 * widest
            tip, base = (span[1], span[0]) if free or not back else (span[0], span[1])
            row.update(length_mm=_r(span[1] - span[0]), base=_r(foot + axis * base),
                       out=_r(axis if tip > base else -axis, 7), **({'free_at_both_ends': True} if free and back else {}))
        if len(steps) > 1 or 'arc_deg' in steps[0]:
            row['steps'] = steps
        (holes if seed['hole'] else pins).append(row)
    pockets, bosses = _loops_in_planes(read, taken)
    answer = {}
    for name, rows, key in (('holes', holes, 'depth_mm'), ('pins', pins, 'length_mm'), ('pockets', pockets, 'depth_mm'),
                            ('bosses', bosses, 'height_mm')):
        rows.sort(key=lambda row: (-row.get('radius', 0.), -row[key]))
        answer[name] = [{'id': f'{name[:-1] if name != "bosses" else "boss"} {k}', **row} for k, row in enumerate(rows, start=1)]
    return answer


def _loops_in_planes(read, taken):
    """Pockets and bosses that are not round: the inner loops of flat faces and the walls behind them."""
    mesh, found = read.mesh, read.faces.found
    edge_owner = {}
    for k, (a, b) in enumerate(mesh.pair_edge.tolist()):
        edge_owner[(a, b)] = k
    pockets, bosses = [], []
    for index, (kind, surface, members) in enumerate(found):
        if kind != 'plane':
            continue
        loops = border_loops(mesh, members)
        if len(loops) < 2:
            continue
        plane = plane_of({'origin': surface.origin.tolist(), 'normal': surface.axis.tolist()})
        shapes = []
        for corners, closed in loops:
            points = mesh.points[corners]
            flat = np.column_stack([(points - plane['origin']) @ plane['x'], (points - plane['origin']) @ plane['y']])
            shapes.append((abs(_area(flat)), corners, flat, closed))
        shapes.sort(key=lambda item: -item[0])
        for area, corners, flat, closed in shapes[1:]:
            if not closed:
                continue
            walls = set()
            for a, b in zip(corners, corners[1:] + corners[:1]):
                k = edge_owner.get((min(a, b), max(a, b)))
                if k is not None:
                    walls.update(int(read.faces.region[facet]) for facet in mesh.pairs[k])
            walls.discard(index)
            if not walls or walls & taken:
                continue
            points = mesh.points[np.unique(mesh.faces[np.concatenate([found[w][2] for w in walls])])]
            depth = (points - surface.origin) @ surface.axis
            below = -float(depth.min()), float(depth.max())
            segments = _segments(segments_of(flat, True, read.tolerance))
            middle = plane['origin'] + (flat.min(axis=0) + flat.max(axis=0)) @ np.array([plane['x'], plane['y']]) / 2.
            row = {'at': _r(middle), 'out': _r(surface.axis, 7), 'size_mm': _r(np.ptp(flat, axis=0)),
                   'outline': _counted(segments), 'plane': _written(plane), 'segments': segments}
            if below[0] > below[1]:
                same = next((item for item in pockets if item['_walls'] == walls), None)
                if same is not None:
                    same['through'] = True                    # the same walls seen from the other side
                    continue
                pockets.append({**row, 'depth_mm': _r(below[0]), '_walls': walls})
            else:
                bosses.append({**row, 'height_mm': _r(below[1])})
    for row in pockets:
        del row['_walls']
        row.setdefault('through', False)
    return pockets, bosses


# ---------------------------------------------------------------------------------------------
# Pins into holes
# ---------------------------------------------------------------------------------------------

def _rigid(first, second):
    """The rotation and shift that lay points first on points second (least squares)."""
    a, b = first.mean(axis=0), second.mean(axis=0)
    u, _, v = np.linalg.svd((first - a).T @ (second - b))
    turn = v.T @ np.diag([1., 1., np.sign(np.linalg.det(v.T @ u.T))]) @ u.T
    return turn, b - turn @ a


def mate_search(moving, fixed, triangles, max_clearance=1., tolerance=.3, limit=5):
    """Places of the moving part in which its pins go into holes of the fixed one, or its holes take the pins of that."""
    from .automation.assembly_transforms import placement
    from .automation.mesh_pairs import MeshItem, pair_evidence
    links = []
    for pins, holes, swap in ((moving['pins'], fixed['holes'], False), (fixed['pins'], moving['holes'], True)):
        for pin in pins:
            for hole in holes:
                room = hole['radius'] - pin['radius']
                if not -.005 <= room <= max_clearance or 'opening' not in hole:
                    continue
                ways = [(np.array(hole['opening']), np.array(hole['out']))]
                if hole['through']:
                    ways.append((np.array(hole['from']), -np.array(hole['out'])))
                for at, out in ways:
                    base, tip = np.array(pin['base']), np.array(pin['out'])
                    # own: a point and a direction of the moving part; there: where they go.
                    own, there = ((base, tip), (at, -out)) if not swap else ((at, out), (base, -tip))
                    links.append({'own': own, 'there': there, 'room': room, 'pin': pin['id'], 'hole': hole['id'],
                                  'pin_of': 'fixed' if swap else 'moving'})
    if not links:
        return [], 0
    own = np.array([item['own'][0] for item in links])
    own_way = np.array([item['own'][1] for item in links])
    there = np.array([item['there'][0] for item in links])
    there_way = np.array([item['there'][1] for item in links])
    keys = [(item['pin'], item['pin_of']) for item in links]
    places = {}

    def count(turn, shift):
        """The links a place fits, and how far apart along the axis each pair of them sits."""
        ways = own_way @ turn.T
        straight = np.einsum('ij,ij->i', ways, there_way) > math.cos(math.radians(1.))
        apart = there - (own @ turn.T + shift)
        along = np.einsum('ij,ij->i', apart, there_way)
        beside = np.linalg.norm(apart - along[:, None] * there_way, axis=1)
        return np.flatnonzero(straight & (beside <= tolerance)), along
    tried = 0
    for i in range(len(links)):
        if tried > 4000:
            break
        # A second pair as far away as the first, and turned as much against it.
        gap_a, gap_b = own - own[i], there - there[i]
        height_a, height_b = gap_a @ own_way[i], gap_b @ there_way[i]
        wide_a = np.linalg.norm(gap_a - height_a[:, None] * own_way[i], axis=1)
        wide_b = np.linalg.norm(gap_b - height_b[:, None] * there_way[i], axis=1)
        same = np.abs(own_way @ own_way[i] - there_way @ there_way[i]) < .02
        fits = np.flatnonzero(same & (wide_a > 1.) & (np.abs(wide_a - wide_b) <= tolerance))
        for j in fits[fits > i]:
            if keys[j] == keys[i] or tried > 4000:
                continue
            tried += 1
            long = max(10., wide_a[j])
            # The heights may differ (faces that do not touch): only the axes have to fall together.
            slide = there_way[i] * (height_a[j] - height_b[j])
            turn, shift = _rigid(np.array([own[i], own[i] + long * own_way[i], own[j]]),
                                 np.array([there[i], there[i] + long * there_way[i], there[j] + slide]))
            inside, along = count(turn, shift)
            pairs = {}
            for k in inside:
                if keys[k] not in pairs or links[k]['room'] < links[pairs[keys[k]]]['room']:
                    pairs[keys[k]] = int(k)
            if len(pairs) < 2:
                continue
            name = tuple(np.round(np.concatenate([(turn * 200.).ravel(), shift * 4.])).astype(int))
            if name not in places or len(pairs) > len(places[name][0]):
                places[name] = (pairs, turn, shift, along)
    if not places:
        # One pin alone turns freely about its axis: the smallest turn from where the part stands.
        for k, item in enumerate(links[:400]):
            axis = np.cross(own_way[k], there_way[k])
            cos = float(own_way[k] @ there_way[k])
            if np.linalg.norm(axis) < 1e-9:
                turn = np.eye(3) if cos > 0 else 2. * np.outer(_frame(own_way[k])[0], _frame(own_way[k])[0]) - np.eye(3)
            else:
                cross = np.array([[0., -axis[2], axis[1]], [axis[2], 0., -axis[0]], [-axis[1], axis[0], 0.]])
                turn = np.eye(3) + cross + cross @ cross / (1. + cos)
            places[k] = ({keys[k]: k}, turn, there[k] - turn @ own[k], np.zeros(len(links)))
    ranked = sorted(places.values(), key=lambda item: (-len(item[0]), sum(links[k]['room'] for k in item[0].values())))
    still = MeshItem('fixed', triangles[1])
    mover = MeshItem('moving', triangles[0])
    rows, seen = [], []
    for pairs, turn, shift, along in ranked:
        if len(rows) >= limit or len(seen) > 4 * limit:
            break
        if any(np.linalg.norm(turn - a) < .02 and np.linalg.norm(shift - b) < .5 for a, b in seen):
            continue
        seen.append((turn, shift))
        way = there_way[next(iter(pairs.values()))]
        # Pushed in until the first face is met: the depth at which one pair sits home and nothing overlaps.
        depths = sorted({round(float(along[k]), 3) for k in pairs.values()} | {0.}, key=lambda v: -v)
        best = None
        for depth in depths[:6]:
            at = shift + way * depth
            array = [*turn.T.ravel(), *(at / 1000.), 1., 0., 0., 0.]
            evidence = pair_evidence(mover.moved(array), still)
            overlap = evidence.get('intersection_volume_mm3')
            if best is None or (overlap or 0.) < (best[1] or 0.) - .5:
                best = (array, overlap, evidence)
            if overlap is not None and overlap < .5:
                break
        array, overlap, evidence = best
        place = placement(array)
        rows.append({'at': place['at'], 'rotate': place['rotate'], 'pairs': [{'pin': links[k]['pin'], 'of': links[k]['pin_of'], 'hole': links[k]['hole'],
                                                     'clearance_mm': _r(links[k]['room'])} for k in pairs.values()],
                     'overlap_mm3': None if overlap is None else _r(overlap, 3), 'relation': evidence['relation'],
                     **({'turns_freely': True} if len(pairs) == 1 else {})})
    rows.sort(key=lambda row: (row['overlap_mm3'] is None, (row['overlap_mm3'] or 0.) > 1., -len(row['pairs']),
                               row['overlap_mm3'] or 0.))
    return rows, tried


# ---------------------------------------------------------------------------------------------
# One call
# ---------------------------------------------------------------------------------------------

def _zoned(triangles, zone):
    if zone is None:
        return triangles
    low, high = zone
    inside = ((triangles.max(axis=1) >= low) & (triangles.min(axis=1) <= high)).all(axis=1)
    if not inside.any():
        raise ProgramError('ZONE_EMPTY', 'the zone holds no triangles')
    return triangles[inside]


def _read(triangles, tolerance, key):
    if key in _FACES:
        _FACES.move_to_end(key)
        return _FACES[key]
    read = Read(triangles, tolerance)
    if key is not None:
        _FACES[key] = read
        while len(_FACES) > CACHED:
            _FACES.popitem(last=False)
    return read


def _target(path):
    target = Path(str(path))
    if not target.is_absolute() or target.suffix.lower() not in ('.json', '.py'):
        raise ProgramError('INVALID_PATH', 'save_path is an absolute .json or .py path', argument='save_path')
    return target


def _saved(path, record):
    """The numbers in a file: .json, or .py with constants a shape program can take over."""
    target = _target(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.suffix.lower() == '.json':
        text = json.dumps(record, indent=1)
    else:
        lines = [f"# {record.get('mode')} of {record.get('mesh')}"]
        for name, value in _constants(record):
            lines.append(f'{name} = {value!r}')
        text = '\n'.join(lines) + '\n'
    target.write_bytes(text.encode('utf-8'))
    return str(target)


def _constants(record):
    mode = record.get('mode')
    if mode == 'cad_faces':
        for row in record['faces']:
            name = f"FACE_{row['face']}"
            if row['type'] == 'plane':
                yield name + '_PLANE', row['plane']
                yield name, [tuple(tuple(v) if isinstance(v, list) and not isinstance(v[0], list) else v for v in item)
                             for item in row['segments']]
            else:
                yield name, {key: value for key, value in row.items() if key not in ('face', 'box_mm', 'area_mm2')}
    elif mode == 'sketch':
        yield 'PLANE', record['plane']
        for k, loop in enumerate(record['loops'], start=1):
            yield f'LOOP_{k}', [tuple(tuple(v) if isinstance(v, list) and not isinstance(v[0], list) else v for v in item)
                                for item in loop['segments']]
    elif mode == 'stations':
        yield 'STATIONS', [[tuple(point) for point in row['points']] for row in record['stations']]
        yield 'AT', [row['at'] for row in record['stations']]
    else:
        for name in ('holes', 'pins', 'pockets', 'bosses', 'places', 'pairs'):
            if name in record:
                yield name.upper(), record[name]


def _axis_planes(axis, at):
    names = {'X': (1., 0., 0.), 'Y': (0., 1., 0.), 'Z': (0., 0., 1.)}
    way = names.get(axis, axis) if isinstance(axis, str) else axis
    try:
        way = np.array([float(v) for v in way])
        way = way / np.linalg.norm(way)
        places = [float(v) for v in at]
        assert way.shape == (3,) and np.isfinite(way).all() and len(places) >= 1
    except (TypeError, ValueError, AssertionError):
        raise ProgramError('INVALID_ARGUMENT', "stations need axis ('X', 'Y', 'Z' or a direction) and at (offsets along it in "
                           'mm)', argument='at') from None
    return [(v, plane_of({'origin': (way * v).tolist(), 'normal': way.tolist()})) for v in places]


def mesh_geometry(mode, meshes, zone=None, plane=None, axis='Z', at=None, points=24, near=None, types=None, faces=None,
                  limit=40, min_area_mm2=1., tolerance_mm=None, max_clearance_mm=1., save_path=None, key=None):
    """(data, message) of the tool mesh_geometry for meshes {name: triangles in mm}."""
    if mode not in MODES:
        raise ProgramError('INVALID_ARGUMENT', 'mode is one of ' + ', '.join(MODES), argument='mode')
    if not meshes:
        raise ProgramError('INVALID_ARGUMENT', 'give reference_mesh, or documents', argument='reference_mesh')
    if save_path is not None:
        _target(save_path)
    names = list(meshes)
    meshes = {name: _zoned(np.asarray(triangles, float).reshape(-1, 3, 3), zone) for name, triangles in meshes.items()}
    record = {'mode': mode, 'mesh': names[0] if len(names) == 1 else names}
    if mode in ('mate_search', 'overlap'):
        if len(names) < 2 or mode == 'mate_search' and len(names) != 2:
            raise ProgramError('INVALID_ARGUMENT', 'mate_search takes documents=[the part that moves, the part that stays]'
                               if mode == 'mate_search' else 'overlap takes two or more documents', argument='documents')
        if mode == 'mate_search':
            found = [features(_read(meshes[name], tolerance_mm, None if key is None else (key, name))) for name in names]
            rows, tried = mate_search(*found, [meshes[name] for name in names], max_clearance_mm)
            record.update(moving=names[0], fixed=names[1], places=rows,
                          looked_at={name: {what: len(item[what]) for what in ('holes', 'pins')}
                                     for name, item in zip(names, found)})
            message = (f"{len(rows)} places, the best with {len(rows[0]['pairs'])} pins in holes" if rows else
                       'no pin of one part fits a hole of the other')
        else:
            from .automation.mesh_pairs import MeshItem, box_gap, pair_evidence
            items = [MeshItem(name, meshes[name]) for name in names]
            pairs = []
            for i, a in enumerate(items):
                for b in items[i + 1:]:
                    apart = box_gap(a.box, b.box)
                    evidence = {'relation': 'SEPARATED', 'clearance_mm': None} if apart > 20. else pair_evidence(a, b)
                    row = {'a': a.name, 'b': b.name, 'relation': evidence['relation']}
                    if evidence['relation'] == 'OVERLAP':
                        row.update(overlap_mm3=_r(evidence['intersection_volume_mm3'], 3),
                                   overlap_box_mm=evidence.get('intersection_box_mm'))
                    else:
                        row['gap_mm'] = _r(evidence['clearance_mm']) if evidence.get('clearance_mm') is not None else None
                        if apart > 20.:
                            row['gap_at_least_mm'] = _r(apart, 2)
                    if evidence.get('errors'):
                        row['errors'] = evidence['errors']
                    pairs.append(row)
            pairs.sort(key=lambda row: (-row.get('overlap_mm3', 0.), row.get('gap_mm') or 0.))
            record['pairs'] = pairs
            message = f"{sum('overlap_mm3' in row for row in pairs)} of {len(pairs)} pairs overlap"
    else:
        triangles = np.concatenate(list(meshes.values()))
        read = _read(triangles, tolerance_mm, key)
        if mode == 'cad_faces':
            data, whole = cad_faces(read, types, faces, limit, min_area_mm2)
            record.update(data)
            message = ', '.join(f'{count} {kind}' for kind, count in data['faces_found'].items())
            if save_path is not None:
                record['saved'] = _saved(save_path, {**record, 'faces': whole})
        elif mode == 'sketch':
            record.update(sketch(read, plane_of(plane if plane is not None else 'Front')))
            message = f"{len(record['loops'])} loops: " + '; '.join(loop['outline'] for loop in record['loops'][:6])
            if save_path is not None:
                record['saved'] = _saved(save_path, record)
            if sum(len(loop['segments']) for loop in record['loops']) > MAX_SEGMENTS:
                record['loops'] = [{k: v for k, v in loop.items() if k != 'segments'} for loop in record['loops']]
                record['segments'] = 'left out: more than ' + str(MAX_SEGMENTS) + '; give save_path or a zone'
        elif mode == 'stations':
            if near is not None:
                near = np.array([float(v) for v in near])
            if at is None:
                raise ProgramError('INVALID_ARGUMENT', 'stations need at: offsets along axis in mm', argument='at')
            record['stations'] = stations(read, _axis_planes(axis, at), int(points), near)
            message = f"{len(record['stations'])} stations of {int(points)} points"
            if save_path is not None:
                record['saved'] = _saved(save_path, record)
            if len(record['stations']) * int(points) > 600:
                record['stations'] = [{k: v for k, v in row.items() if k != 'points'} for row in record['stations']]
                record['points'] = 'left out: more than 600; they are in save_path'
        else:
            found = features(read)
            if save_path is not None:
                record['saved'] = _saved(save_path, {**record, **found})
            record.update({name: rows[:limit] for name, rows in found.items()},
                          counts={name: len(rows) for name, rows in found.items()})
            message = ', '.join(f'{len(rows)} {name}' for name, rows in found.items())
        if read.mesh.open_edges:
            record['open_edges'] = read.mesh.open_edges
    if mode in ('mate_search', 'overlap') and save_path is not None:
        record['saved'] = _saved(save_path, record)
    return record, message
