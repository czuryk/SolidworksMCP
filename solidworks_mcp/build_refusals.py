"""What SolidWorks refuses although the draft builds it: COM-free warnings of a shape program.

The draft said "fits", and the build failed minutes later: a cut beside the
body or thinner than 0.02 mm, a cut that splits the body, an edge selector that finds no edge, an end face that lies
behind the outline, skin curves that cross. All of it is in the exact draft already.
"""

from __future__ import annotations

import math

import numpy as np

NOTHING_MM3 = 1e-3          # A cut that takes less than this does nothing. The report asked for 0.5 mm3; rounded corners of
                            # 0.25 mm3 are cut on the user's parts, so the thickness decides, not the volume.
THIN_MM = .02               # SolidWorks makes no cut of a layer thinner than this.
PIECE_MM3 = 1e-3            # Smaller pieces of a draft solid are fins of its meshes, not bodies.
TOUCH_MM = 1e-3             # Pieces closer than this are one body natively (rounding of the draft).
MAX_PIECES = 200_000        # Triangles up to which the pieces of a solid are counted.
FEW_TRIANGLES = 10_000      # Below this decompose() is quick whatever the pieces,
QUICK_STEPS = 4_000_000     # and so it is while pieces x triangles stay below this (about a third of a second).
ROUGH_GAP_MM = 1.           # Pieces of an estimated body (thicken, cut_with_surface) this far apart are two bodies natively.


def pieces(solid, smallest=PIECE_MM3):
    """The separate bodies of a draft solid, the largest first. A closed cavity comes out of decompose() as a piece of
    negative volume: it is no body.

    decompose() walks the whole mesh once per piece, fins included: a lattice tower of 128 components (313 000 triangles,
    5120 pieces, one body) took three minutes after every create. There the triangles that hang together are found first,
    and only those that make a body become one."""
    found = None
    if solid.num_tri() > FEW_TRIANGLES:
        found = _pieces_of_many(solid, smallest)
    if found is None:
        found = [(piece.volume(), piece) for piece in solid.decompose()]
    return [piece for volume, piece in sorted(found, key=lambda item: -item[0]) if volume > smallest]


def _pieces_of_many(solid, smallest):
    """[(volume, piece)] of a large mesh of many pieces, only those above smallest; None: decompose() is quick enough
    here, or a piece does not come out as it lies in the solid."""
    from manifold3d import Error, Manifold, Mesh64
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    mesh = solid.to_mesh64()
    points, faces = np.asarray(mesh.vert_properties, float)[:, :3], np.asarray(mesh.tri_verts).astype(np.int64)
    if len(mesh.merge_from_vert):
        joined = np.arange(len(points))
        joined[np.asarray(mesh.merge_from_vert).astype(np.int64)] = np.asarray(mesh.merge_to_vert).astype(np.int64)
        faces = joined[faces]
    edges = np.concatenate([faces[:, :2], faces[:, 1:]])
    _, labels = connected_components(coo_matrix((np.ones(len(edges), np.int8), edges.T), shape=(len(points),) * 2), False)
    _, owner = np.unique(labels[faces[:, 0]], return_inverse=True)
    count = int(owner.max()) + 1
    if count * len(faces) <= QUICK_STEPS:
        return None
    a, b, c = (points[faces[:, i]] - points.mean(axis=0) for i in range(3))
    volumes = np.bincount(owner, np.einsum('ij,ij->i', a, np.cross(b, c)) / 6., count)
    order = np.argsort(owner, kind='stable')
    ends = np.cumsum(np.bincount(owner, minlength=count))
    found = []
    for index in np.flatnonzero(volumes > smallest):
        chosen = faces[order[ends[index - 1] if index else 0:ends[index]]]
        used, numbers = np.unique(chosen, return_inverse=True)
        piece = Manifold(Mesh64(points[used], numbers.reshape(-1, 3).astype(np.uint64)))
        if piece.status() != Error.NoError or abs(piece.volume() - volumes[index]) > 1e-5 * volumes[index] + smallest:
            return None
        found.append((piece.volume(), piece))
    return found


def bodies(solid):
    """The separate bodies of a draft solid as lists of pieces: pieces that touch count as one body. Three parts of the
    user fall apart in the draft at a rounding and are one body natively."""
    found = pieces(solid)
    if not 1 < len(found) <= 64:
        return [[piece] for piece in found]
    groups = []
    for piece in found:
        near = [group for group in groups if any(float(piece.min_gap(other, 2 * TOUCH_MM)) <= TOUCH_MM
                                                 for other in group)]
        merged = [piece] + [item for group in near for item in group]
        groups = [group for group in groups if group not in near] + [merged]
    return sorted((sorted(group, key=lambda item: -item.volume()) for group in groups),
                  key=lambda group: -sum(item.volume() for item in group))


def _apart(groups):
    """The smallest gap (mm) between two bodies, or None when they are more than 5 mm apart."""
    from .mesh_gap import solids_gap
    gap = 5.
    for i, group in enumerate(groups[:8]):
        for a, b in ((a, b) for other in groups[i + 1:8] for a in group[:4] for b in other[:4]):
            gap = min(gap, solids_gap(a, b, gap)) if gap > 0 else gap
    return gap if gap < 5. else None


def _extents(solid):
    box = solid.bounding_box()
    return [round(float(v), 3) for v in box]


def _named(program, name):
    line = (program.get('component_lines') or {}).get(name)
    return {'component': name, **({'line': line} if line else {})}


def _exact(item):
    return item is not None and item.get('solid') is not None and not item.get('estimated') and \
        not item['solid'].is_empty()


def _rough(item):
    return item is not None and item.get('solid') is not None and not item['solid'].is_empty()


def _united(solids):
    from manifold3d import Manifold, OpType
    return Manifold.batch_boolean(solids, OpType.Add) if len(solids) > 1 else solids[0]


def cut_effects(program, drafted):
    """CUT_REMOVES_NOTHING and CUT_SPLITS_BODY of differences and cut extrudes."""
    from .shape_freeform import FREEFORM_KINDS, plan_freeform
    warnings, plans, rounded = [], {}, rounded_edges(program)
    for node in program.get('nodes') or []:
        kind, name, g = node['kind'], node['id'], node.get('geometry') or {}
        if kind in FREEFORM_KINDS:
            plans[name] = plan_freeform(kind, name, g, plans)
        if kind == 'combine' and g.get('operation') == 'difference':
            count = int(g.get('targets') or 1)
            targets, tools = list(g['seeds'][:count]), list(g['seeds'][count:])
            exact = all(_exact(drafted.get(key)) for key in targets)
            if exact:
                base = _united([drafted[key]['solid'] for key in targets])
                for tool in tools:
                    if _exact(drafted.get(tool)):
                        warnings += _nothing(program, name, base, drafted[tool]['solid'], tool, targets, None)
            expected = int(g.get('expected_bodies') or 1)
        elif kind == 'extrude' and plans[name]['operation'] == 'cut':
            targets = list(plans[name]['scope'])
            exact = all(_exact(drafted.get(key)) for key in (*targets, name))
            if exact:
                base = _united([drafted[key]['solid'] for key in targets])
                taken = base - drafted[name]['solid']
                warnings += _nothing(program, name, base, taken, name, targets, plans[name])
            expected = int(g.get('expected_bodies') or 0)
        else:
            continue
        item = drafted.get(name)
        exact = exact and _exact(item)
        if not (exact or _rough(item)) or item['solid'].num_tri() > MAX_PIECES:
            continue
        left = bodies(item['solid'])
        if not left:
            continue
        fails = 'EXTRUDE_BODY_COUNT' if kind == 'extrude' else 'body count differs from expected_bodies'
        if not exact:
            # The draft of a shell or of a body cut with a surface is close, not exact: pieces well apart say enough, if
            # the draft held together before the cut.
            if not all(_rough(drafted.get(key)) for key in targets):
                continue
            before = sum(max(1, len(bodies(drafted[key]['solid']))) for key in targets)
            gap = _apart(left)
            if len(left) > max(expected, before) and (gap is None or gap > ROUGH_GAP_MM):
                far = 'more than 5 mm' if gap is None else f'{gap:.3g} mm'
                warnings.append(_split(
                    program, name, left, expected or before, gap, {'certainty': 'likely'},
                    f'{name} leaves {len(left)} separate bodies {far} apart in an estimated draft, {expected or before} '
                    f'expected: the build then fails ({fails}). Set expected_bodies={len(left)} if that is meant, or make '
                    'the cut shorter than the body'))
            continue
        if not expected:
            # A cut extrude keeps the bodies it starts from: three pins of one component stay three.
            expected = sum(max(1, len(bodies(drafted[key]['solid']))) for key in targets) if len(left) > 1 else 1
        if len(left) != expected:
            more = len(left) > expected
            gap = _apart(left) if more else None
            reach = max((rounded.get(key, 0.) for key in g.get('seeds') or []), default=0.)
            maybe = gap is not None and gap <= reach
            warnings.append(_split(
                program, name, left, expected, gap, {'certainty': 'possible', 'fillet_mm': reach} if maybe else {},
                f'{name} leaves {len(left)} separate bodies {gap:.3g} mm apart in the draft, which has no '
                f'fillets; one of {reach:g} mm may keep them together. mode=\'preview\' of this component '
                'answers in seconds' if maybe else
                f'{name} leaves {len(left)} separate bodies, {expected} expected: the build fails ({fails}). '
                + (f'Set expected_bodies={len(left)} if that is meant, or make the cut shorter than the '
                   'body' if more else 'Lower expected_bodies, or let the cut reach through the body')))
    return warnings


def empty_results(program, drafted):
    """CUT_REMOVES_ALL and INTERSECTION_EMPTY: a Boolean that leaves no body. SolidWorks makes no feature of it, and the
    draft showed such a component without extents and without a word."""
    from .shape_freeform import FREEFORM_KINDS, plan_freeform
    warnings, plans = [], {}
    for node in program.get('nodes') or []:
        kind, name, g = node['kind'], node['id'], node.get('geometry') or {}
        if kind in FREEFORM_KINDS:
            plans[name] = plan_freeform(kind, name, g, plans)
        item = drafted.get(name)
        if item is None or item.get('solid') is None:
            continue
        if kind == 'combine' and g.get('operation') in ('difference', 'intersection'):
            count = int(g.get('targets') or 1) if g['operation'] == 'difference' else len(g['seeds'])
            targets, tools = list(g['seeds'][:count]), list(g['seeds'][count:])
        elif kind == 'extrude' and plans[name]['operation'] == 'cut':
            targets, tools = list(plans[name]['scope']), []
        else:
            continue
        inputs = [drafted.get(key) for key in targets + tools]
        # An input that is empty itself has a warning of its own.
        if not all(_rough(entry) for entry in inputs) or item['solid'].volume() > PIECE_MM3:
            continue
        more = {} if _exact_inputs(inputs) else {'certainty': 'likely'}
        whom = ', '.join(targets[:3])
        if kind == 'combine' and g['operation'] == 'intersection':
            from .mesh_gap import solids_gap
            small = sum(entry['solid'].num_tri() for entry in inputs) <= MAX_PIECES
            apart = max((solids_gap(a['solid'], b['solid'], 5.) for i, a in enumerate(inputs[:4])
                         for b in inputs[i + 1:4]), default=None) if small else None
            far = '' if apart is None else ' (they only touch)' if apart <= TOUCH_MM else \
                ' (more than 5 mm apart)' if apart >= 5. else f' ({apart:.3g} mm apart)'
            warnings.append({'code': 'INTERSECTION_EMPTY', **_named(program, name), 'components': targets[:8],
                             **({'gap_mm': round(apart, 4)} if apart is not None and apart < 5. else {}), **more,
                             'action': f'{whom} have no volume in common{far}: SolidWorks makes no body of that. Check '
                                       'the places of the inputs'})
            continue
        taker = ', '.join(tools[:3]) or name
        warnings.append({'code': 'CUT_REMOVES_ALL', **_named(program, name), 'targets': targets[:8],
                         **({'cutters': tools[:8]} if tools else {}), **more,
                         'action': f'{taker} {"take" if len(tools) > 1 else "takes"} all of {whom}: nothing is left, and '
                                   'SolidWorks makes no such cut. Check the order of the components (the first is cut by '
                                   'the others), or which side the cutter keeps'})
    return warnings


def _exact_inputs(items):
    return all(_exact(item) for item in items)


def _split(program, name, left, expected, gap, more, action):
    return {'code': 'CUT_SPLITS_BODY' if len(left) > expected else 'CUT_LEAVES_FEWER_BODIES', **_named(program, name),
            'predicted_pieces': len(left), 'expected_bodies': expected,
            'pieces': [{'box_mm': _extents(group[0]), 'volume_mm3': round(sum(v.volume() for v in group), 3)}
                       for group in left[:6]],
            **({'gap_mm': round(gap, 4)} if gap is not None else {}), **more, 'action': action}


def _nothing(program, name, base, tool, cutter, targets, plan):
    """CUT_REMOVES_NOTHING of one cutter, or []."""
    if tool.is_empty():
        shared, volume = None, 0.
    else:
        shared = base ^ tool
        volume = abs(shared.volume())
    thickness = 0.
    if shared is not None and not shared.is_empty() and volume > 0:
        # A layer: twice the volume over the surface is its thickness (its rim counts for nothing). A layer along an
        # axis shows in its box.
        box = np.asarray(shared.bounding_box(), float)
        thickness = max(2 * volume / max(shared.surface_area(), 1e-12), 0.)
        thickness = min(thickness, float(np.min(box[3:] - box[:3]))) if len(pieces(shared, 0.)) == 1 else thickness
    if volume >= NOTHING_MM3 and not (0 < thickness < THIN_MM):
        return []
    where = {} if shared is None or shared.is_empty() else {'at_mm': [
        round(float(v), 3) for v in np.mean(np.asarray(shared.bounding_box(), float).reshape(2, 3), axis=0)]}
    whom = ', '.join(targets[:3])
    effect = 'does not meet' if volume < NOTHING_MM3 else f'takes a layer {thickness:.2g} mm thick off'
    return [{'code': 'CUT_REMOVES_NOTHING', **_named(program, name), 'cutter': cutter, 'targets': targets[:8],
             'removed_mm3': round(volume, 4), **({'thickness_mm': round(thickness, 4)} if thickness else {}), **where,
             'action': f'{cutter} {effect} {whom}: ' + (
                 'SolidWorks makes no such cut (EXTRUDE_FAILED, NO_FEATURE). ' if plan is not None else
                 'SolidWorks answers success and the body stays as it is. ') +
             'Check the place, the depth and the direction of the cutter'}]


# ---------------------------------------------------------------------------------------------
# Edge selectors
# ---------------------------------------------------------------------------------------------

def _neighbours(vertices, triangles):
    """(first, second, cosine of the angle between their normals, low, high vertex) of triangles sharing an edge."""
    corners = vertices[triangles]
    normals = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
    size = np.linalg.norm(normals, axis=1)
    normals /= np.where(size > 1e-12, size, 1.)[:, None]
    count = len(triangles)
    edges = np.concatenate([triangles[:, [0, 1]], triangles[:, [1, 2]], triangles[:, [2, 0]]])
    low, high = edges.min(axis=1), edges.max(axis=1)
    key = low * np.int64(len(vertices)) + high
    order = np.argsort(key, kind='stable')
    same = np.flatnonzero(key[order][1:] == key[order][:-1])
    first, second = order[same] % count, order[same + 1] % count
    return first, second, np.einsum('ij,ij->i', normals[first], normals[second]), low[order[same]], high[order[same]]


def ancestry(nodes):
    """name -> every component it is made of, itself included."""
    result = {}
    for node in nodes:
        made = {node['id']}
        for seed in (node.get('geometry') or {}).get('seeds') or []:
            made |= result.get(seed, {seed})
        result[node['id']] = made
    return result


def edge_selection(program, drafted):
    """EDGES_NOT_FOUND: fillets and chamfers whose selector finds no edge on the draft of their body; CHAMFER_EDGE_TOO_FLAT
    of the edges between two components."""
    from .shape_solids import mesh_arrays
    nodes = program.get('nodes') or []
    if not any(node['kind'] in ('fillet', 'chamfer') for node in nodes):
        return []
    owners = (getattr(drafted, 'meta', None) or {}).get('owners') or {}
    made_of, warnings, kept = ancestry(nodes), [], {}
    for node in nodes:
        g = node.get('geometry') or {}
        if node['kind'] not in ('fillet', 'chamfer'):
            continue
        selector, seed = g.get('edges') or {}, g['seeds'][0]
        item = drafted.get(seed)
        if not _exact(item) or selector.get('all'):
            continue
        if seed not in kept:
            vertices, triangles, origin = mesh_arrays(item['solid'])
            kept[seed] = (vertices, triangles, origin, _neighbours(vertices, triangles))
        vertices, triangles, origin, (first, second, cosine, low, high) = kept[seed]
        if selector.get('planar_loop', {}).get('loops') == 'inner':
            from .shape_edges import flat_loops
            loop = selector['planar_loop']
            regions, loops = flat_loops(vertices, triangles, loop['axis'], loop['side'])
            if regions and loops <= regions:
                warnings.append({'code': 'EDGES_NOT_FOUND', **_named(program, node['id']), 'edges': selector,
                                 'action': f"the {loop['side']} {loop['axis']} face of {seed} has no hole, so it has no inner "
                                           f"loop: the {node['kind']} fails. Leave loops out for its outer edge"})
                continue
        if 'planar_loop' in selector:
            axis = 'XYZ'.index(selector['planar_loop']['axis'])
            corners = vertices[triangles]
            normals = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
            size = np.linalg.norm(normals, axis=1)
            if np.any(np.abs(normals[:, axis]) >= (1 - 1e-9) * np.maximum(size, 1e-12)):
                continue
            warnings.append({'code': 'EDGES_NOT_FOUND', **_named(program, node['id']), 'edges': selector,
                             'action': f"{seed} has no flat face across the {selector['planar_loop']['axis']} axis: the "
                                       f"{node['kind']} fails. Take edges='all' or another axis"})
            continue
        pair = selector.get('between') or selector.get('faces_between')
        if not pair:
            continue
        names = np.array([owners.get(int(value), '') for value in np.unique(origin)] or [''], object)
        place = np.searchsorted(np.unique(origin), origin)
        sides = [np.array([name in made_of.get(side, {side}) for name in names])[place] for side in pair]
        if not all(side.any() for side in sides):
            gone = [name for name, side in zip(pair, sides) if not side.any()]
            warnings.append({'code': 'EDGES_NOT_FOUND', **_named(program, node['id']), 'edges': selector,
                             'without_faces': gone,
                             'action': f"no face of {' and '.join(gone)} is left on {seed}, so no edge lies between "
                                       f"{pair[0]} and {pair[1]}: the {node['kind']} fails"})
            continue
        # Coplanar faces become one face natively: no edge between them.
        met = ((sides[0][first] & sides[1][second]) | (sides[1][first] & sides[0][second])) & (cosine < 1 - 1e-9)
        if met.any():
            if node['kind'] == 'chamfer' and 'size2' not in g:
                from .shape_edges import RIM_DEG, too_flat
                turn = np.degrees(np.arccos(np.clip(cosine[met], -1., 1.)))
                turn = np.where(turn >= RIM_DEG, turn, 180.)
                least = int(np.argmin(turn))
                at = (vertices[low[met][least]] + vertices[high[met][least]]) / 2.
                flat = too_flat(float(g['size']), float(turn[least]), [round(float(v), 3) for v in at])
                if flat:
                    warnings.append({**flat, **_named(program, node['id']), 'certainty': 'certain'})
            continue
        warnings.append({'code': 'EDGES_NOT_FOUND', **_named(program, node['id']), 'edges': selector,
                         **_nearest(vertices, triangles, sides, first, second, cosine, low, high),
                         'action': f"the draft of {seed} has no edge where {pair[0]} and {pair[1]} meet: the "
                                   f"{node['kind']} fails (EDGES_NOT_FOUND). Name the components whose faces share the "
                                   "edge, or use planar_loop"})
    return warnings


def _nearest(vertices, triangles, sides, first, second, cosine, low, high):
    """The gap between the faces of the two components and the sharp edge nearest to both."""
    points = [vertices[np.unique(triangles[side])] for side in sides]
    if not len(points[0]) or not len(points[1]):
        return {}
    from scipy.spatial import cKDTree
    trees = [cKDTree(item) for item in points]
    gap = float(np.min(trees[1].query(points[0])[0]))
    sharp = cosine < math.cos(math.radians(20))
    if not sharp.any():
        return {'apart_mm': round(gap, 3)}
    middles = (vertices[low[sharp]] + vertices[high[sharp]]) / 2.
    index = int(np.argmin(trees[0].query(middles)[0] + trees[1].query(middles)[0]))
    ends = vertices[low[sharp][index]], vertices[high[sharp][index]]
    return {'apart_mm': round(gap, 3),
            'nearest_edge_mm': [[round(float(v), 3) for v in end] for end in ends]}


# ---------------------------------------------------------------------------------------------
# End faces
# ---------------------------------------------------------------------------------------------

def faces_behind(program, drafted):
    """FACE_BEHIND_PROFILE before the build: no ray from inside the outline meets the end face of an extrude."""
    from .mesh_features import smooth_patches
    from .shape_freeform import FACE_ENDS, FREEFORM_KINDS, plan_freeform
    from .shape_solids import _trimesh
    plans, meshes, warnings = {}, {}, []
    for node in program.get('nodes') or []:
        kind, name = node['kind'], node['id']
        if kind not in FREEFORM_KINDS:
            continue
        plan = plans[name] = plan_freeform(kind, name, node['geometry'], plans)
        if kind != 'extrude' or plan['end']['type'] not in FACE_ENDS:
            continue
        face = plan['end']['face']
        item = drafted.get(face['host'])
        if not _exact(item) or item['solid'].num_tri() > 400_000:
            continue
        if face['host'] not in meshes:
            mesh = _trimesh(item['solid'])
            meshes[face['host']] = (mesh, smooth_patches(np.asarray(mesh.triangles, float), 20.))
        mesh, patches = meshes[face['host']]
        first = _first_triangle(mesh, [face['origin']], face['direction'])[0]
        if first is None:
            warning = _face_missed(program, name, mesh, face)
            if warning:
                warnings.append(warning)
            continue
        rays = _every_triangle(mesh, [plan['interior']] + list(plan.get('interiors') or []), plan['direction'])
        if any(patches[hit] == patches[first] for ray in rays for hit in ray):
            continue
        warnings.append({'code': 'FACE_BEHIND_PROFILE', **_named(program, name), 'host': face['host'],
                         'rays': len(rays), 'face_origin': [round(float(v), 3) for v in face['origin']],
                         'action': f"no ray from inside the outline of {name} along the extrude meets the end face of "
                                   f"{face['host']}: the build fails (FACE_BEHIND_PROFILE). Move the outline over that "
                                   'face, turn direction round, or point model.face(origin, direction) at the face the '
                                   'extrude runs into'})
    return warnings


def _face_missed(program, name, mesh, face, aside=.05):
    """FACE_MISS before the build, or None when a ray a hair beside meets the body (facets of a draft are short)."""
    origin, along = np.asarray(face['origin'], float), np.asarray(face['direction'], float)
    side = np.cross(along, np.eye(3)[int(np.argmin(np.abs(along)))])
    side *= aside / np.linalg.norm(side)
    other = np.cross(along, side)
    around = [origin + step for step in (side, -side, other, -other)]
    if any(hit is not None for hit in _first_triangle(mesh, around, along)):
        return None
    back = _first_triangle(mesh, [origin], -along)[0] is not None
    return {'code': 'FACE_MISS', **_named(program, name), 'host': face['host'],
            'face_origin': [round(float(v), 3) for v in origin], 'face_direction': [round(float(v), 4) for v in along],
            'action': f"model.face({face['host']}, ...) of {name}: the ray from its origin along its direction meets no "
                      f"face of {face['host']}, the build fails (FACE_MISS). "
                      + ('The opposite direction meets it: direction runs from the origin to the face' if back else
                         'Move the origin in front of the face; direction runs from there to the face')}


def _every_triangle(mesh, origins, direction):
    """Per ray the indices of the triangles it meets ahead of its origin."""
    origins = np.asarray(origins, float)
    direction = np.asarray(direction, float)
    points, rays, triangles = mesh.ray.intersects_location(origins, np.tile(direction, (len(origins), 1)),
                                                          multiple_hits=True)
    result = [[] for _ in origins]
    for point, ray, triangle in zip(points, rays, triangles):
        distance = float(np.dot(point - origins[ray], direction))
        if distance > -1e-6:
            result[ray].append((distance, int(triangle)))
    return [[triangle for _, triangle in sorted(ray)] for ray in result]


def _first_triangle(mesh, origins, direction):
    return [ray[0] if ray else None for ray in _every_triangle(mesh, origins, direction)]


# ---------------------------------------------------------------------------------------------
# Skin curves
# ---------------------------------------------------------------------------------------------

def curves_crossing(program):
    """SURFACE_CURVES_CROSS: neighbouring curves of one direction of a skin that meet away from their ends."""
    from .shape_freeform import FREEFORM_KINDS, plan_freeform
    from .shape_sheets import curve_polyline
    nodes = program.get('nodes') or []
    if not any(node['kind'] in ('boundary_surface', 'loft_surface') for node in nodes):
        return []
    plans, lines, warnings = {}, {}, []
    for node in nodes:
        kind, name, g = node['kind'], node['id'], node.get('geometry') or {}
        if kind not in FREEFORM_KINDS:
            continue
        plans[name] = plan_freeform(kind, name, g, plans)
        if kind not in ('boundary_surface', 'loft_surface'):
            continue
        for role, indices in (g.get('roles') or {}).items():
            keys = [g['seeds'][i] for i in indices] if isinstance(indices, list) else []
            for first, second in zip(keys, keys[1:]):
                for key in (first, second):
                    if key not in lines:
                        lines[key] = curve_polyline(plans[key])
                found = _meeting(*lines[first], *lines[second])
                if found is None:
                    continue
                at, gap = found
                warnings.append({
                    'code': 'SURFACE_CURVES_CROSS', **_named(program, name), 'curves': [first, second],
                    'at_mm': [round(float(v), 3) for v in at], 'gap_mm': round(gap, 4),
                    'action': f'{first} and {second} ({role}) meet inside {name}: SolidWorks makes no surface through '
                              'curves that cross (SURFACE_NATIVE_FAILED). Keep the curves of one direction side by '
                              'side, or end the surface where they meet'})
    return warnings


def _meeting(a, closed_a, b, closed_b, near=.01):
    """(place, gap) of the nearest place of two polylines when it is nearer than near and inside both: curves of a skin
    may share an end."""
    if a is None or b is None:
        return None
    a = np.vstack([a, a[:1]]) if closed_a else np.asarray(a, float)
    b = np.vstack([b, b[:1]]) if closed_b else np.asarray(b, float)
    if np.any(a.min(axis=0) > b.max(axis=0) + near) or np.any(b.min(axis=0) > a.max(axis=0) + near):
        return None
    from scipy.spatial import cKDTree
    p, u = a[:-1], np.diff(a, axis=0)
    q, v = b[:-1], np.diff(b, axis=0)
    reach = (float(np.linalg.norm(u, axis=1).max()) + float(np.linalg.norm(v, axis=1).max())) / 2 + near
    pairs = cKDTree(p + u / 2).sparse_distance_matrix(cKDTree(q + v / 2), reach, output_type='coo_matrix')
    i, j = pairs.row, pairs.col
    if not len(i):
        return None
    ui, vj, w = u[i], v[j], p[i] - q[j]
    dot = lambda x, y: np.einsum('ij,ij->i', x, y)
    uu, vv = np.maximum(dot(ui, ui), 1e-18), np.maximum(dot(vj, vj), 1e-18)
    uv, uw, vw = dot(ui, vj), dot(ui, w), dot(vj, w)
    s = np.clip((uv * vw - vv * uw) / np.maximum(uu * vv - uv ** 2, 1e-18), 0., 1.)
    t = np.clip((uv * s + vw) / vv, 0., 1.)
    s = np.clip((uv * t - uw) / uu, 0., 1.)
    there = p[i] + s[:, None] * ui
    gap = np.linalg.norm(there - (q[j] + t[:, None] * vj), axis=1)
    along, across = i + s, j + t
    if not closed_a:
        gap = np.where((along > .05 * len(p)) & (along < .95 * len(p)), gap, np.inf)
    if not closed_b:
        gap = np.where((across > .05 * len(q)) & (across < .95 * len(q)), gap, np.inf)
    k = int(np.argmin(gap))
    return (there[k], float(gap[k])) if gap[k] <= near else None


# ---------------------------------------------------------------------------------------------
# Draft angles and fillets
# ---------------------------------------------------------------------------------------------

FOLDING = .5                # A bend radius below this share of the tube radius never builds.


def refuse_folding_tubes(program, accept_warnings=None, only=None):
    """A create spent 17 s on a tube with a bend radius of 0.0 mm that its own
    draft had warned about. Such a tube is refused at once with the same warning; accept_warnings builds it anyway.
    only: the components an edit builds."""
    from .shape_checks import tube_bends
    from .shape_program import ProgramError
    from .shape_warnings import finalize
    folding = [item for item in tube_bends(program) if item['min_bend_radius_mm'] < FOLDING * item['tube_radius_mm']
               and (only is None or item['component'] in only)]
    folding, _ = finalize(folding, program, accept_warnings)
    if not folding:
        return
    first = folding[0]
    error = ProgramError('TUBE_BEND_TOO_TIGHT', f"tube '{first['component']}' of radius {first['tube_radius_mm']:g} mm "
                         f"bends at {first['min_bend_radius_mm']:g} mm between its points {first['between_points'][0]} and "
                         f"{first['between_points'][1]}: the sweep would run through itself. " +
                         first['action'][0].upper() + first['action'][1:] +
                         '. accept_warnings=[warning_id] builds it anyway', component=first['component'], warnings=folding,
                         **({'line': program['component_lines'][first['component']]}
                            if first['component'] in (program.get('component_lines') or {}) else {}))
    error.fix = 'code'
    raise error


def rounded_edges(program):
    """component -> the largest fillet or chamfer (mm) on it or on anything it is made of: the draft has none."""
    result = {}
    for node in program.get('nodes') or []:
        g = node.get('geometry') or {}
        size = max((result.get(seed, 0.) for seed in g.get('seeds') or []), default=0.)
        if node['kind'] in ('fillet', 'chamfer'):
            try:
                size = max(size, float(g.get('size') or 0.))
            except (TypeError, ValueError):
                pass
        if size:
            result[node['id']] = size
    return result


def drafts_that_close(program):
    """DRAFT_ANGLE_CLOSES_EDGES: the walls of a drafted extrude come together before its end, so an edge of the
    outline, or the whole outline, is gone there."""
    from .shape_freeform import FREEFORM_KINDS, contour_ring, draft_rate, extrude_contours, inset_steps, plan_freeform
    plans, warnings = {}, []
    for node in program.get('nodes') or []:
        kind, name = node['kind'], node['id']
        if kind not in FREEFORM_KINDS:
            continue
        plan = plans[name] = plan_freeform(kind, name, node['geometry'], plans)
        if kind != 'extrude' or not plan.get('draft') or plan['end']['type'] != 'blind':
            continue
        outline, depth, rate = plans[plan['profile']], float(plan['depth']), draft_rate(plan)
        for number, contour in enumerate(extrude_contours(outline), start=1):
            if contour_ring(outline, plan, contour, depth) is not None:
                continue
            steps = inset_steps(contour['points'], rate, 0., depth)
            first = steps[0][2] if steps else None
            last = steps[-1][2] if steps else None
            closes = last is not None and last < depth - 1e-6
            angle = plan['draft'][0]
            warnings.append({
                'code': 'DRAFT_ANGLE_CLOSES_EDGES', **_named(program, name), 'loop': number, 'depth_mm': depth,
                'draft_deg': angle, **({'edge_gone_at_mm': round(first, 4)} if first is not None else {}),
                **({'closed_at_mm': round(last, 4)} if closes else {}),
                'action': (f'the walls of {name} at {angle:g} degrees '
                           + (f'meet {last:.4g} mm down, before the depth of {depth:g} mm: SolidWorks makes no such '
                              f'feature. Give a depth below {last:.4g} mm or a smaller angle' if closes else
                              'run into each other: the region falls apart on the way and the draft has no solid of '
                              'it. Take a smaller angle, or split the outline' if first is None else
                              f'close up an edge of the outline {first:.4g} mm down: the draft goes on without it, '
                              'SolidWorks may refuse it. Take a smaller angle or leave that short edge out'))})
    return warnings
