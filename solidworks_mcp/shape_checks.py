"""COM-free checks of a compiled shape program that predict native failures.

Nothing here blocks a build: a saved part with a tight bend must stay editable.
The warnings travel with analyze, create and edit answers, and with the error
of a failed rebuild, where they are the likely cause. They stay short: the
reasons are in the pitfalls topic of the API lookup.
"""

from __future__ import annotations

import logging
import math

import numpy as np
from .shape_limits import expansion_warnings

logger = logging.getLogger(__name__)
BEND_MARGIN = 1.1       # At a bend radius equal to the tube radius the swept surface folds onto itself.
SAMPLES = 48
WIDE_MASK = .7          # Share of the host width beyond which the mask walls leave the surface at a shallow angle.
ROUND_HOSTS = {'sectioned_solid', 'revolve', 'dome', 'ellipsoid'}


def bend_radii(points):
    """Smallest radius of curvature of every segment of a tube path.

    The path is the same cubic Hermite interpolation the native curves use:
    the tangent at an interior point is half the chord between its neighbours.
    """
    points = [np.asarray(p, float) for p in points]
    if len(points) < 3:
        return [float('inf')] * max(len(points) - 1, 0)
    tangents = ([points[1] - points[0]] + [(points[i+1] - points[i-1]) / 2 for i in range(1, len(points) - 1)] +
                [points[-1] - points[-2]])
    result = []
    for i, (a, b) in enumerate(zip(points, points[1:])):
        u, v = tangents[i], tangents[i+1]
        smallest = float('inf')
        for t in np.linspace(0, 1, SAMPLES):
            first = a*(6*t*t - 6*t) + b*(-6*t*t + 6*t) + u*(3*t*t - 4*t + 1) + v*(3*t*t - 2*t)
            second = a*(12*t - 6) + b*(-12*t + 6) + u*(6*t - 4) + v*(6*t - 2)
            turn = np.linalg.norm(np.cross(first, second))
            if turn > 1e-12:
                smallest = min(smallest, float(np.linalg.norm(first)**3 / turn))
        result.append(smallest)
    return result


def union_connectivity(program, drafted):
    """Single-body unions whose drafted inputs cannot touch: the native combine fails (minutes later).

    The drafted extents are exact or upper bounds, so inputs whose boxes are apart (more than
    0.01 mm) are apart in the built part too. An exact draft union that falls into more pieces
    than expected_bodies is reported as well.
    """
    from .build_refusals import pieces as solid_pieces, rounded_edges
    from .shape_draft import item_bounds
    warnings = []
    rounded = rounded_edges(program)
    for node in program.get('nodes') or []:
        geometry = node.get('geometry') or {}
        if node.get('kind') != 'combine' or geometry.get('operation') != 'union':
            continue
        expected = int(geometry.get('expected_bodies', 1) or 1)
        seeds = geometry.get('seeds') or []
        boxes = {}
        for seed in seeds:
            item = drafted.get(seed) if drafted else None
            bounds = item_bounds(item) if item else None
            if bounds is not None:
                boxes[seed] = (np.asarray(bounds[0], float), np.asarray(bounds[1], float))
        if len(boxes) < 2:
            continue
        groups = {seed: {seed} for seed in boxes}
        names = list(boxes)
        for i, a in enumerate(names):
            for b in names[i + 1:]:
                (la, ha), (lb, hb) = boxes[a], boxes[b]
                if np.all(la <= hb + .01) and np.all(lb <= ha + .01):
                    merged = groups[a] | groups[b]
                    for member in merged:
                        groups[member] = merged
        parts = {frozenset(group) for group in groups.values()}
        if len(parts) > expected:
            gaps = []
            ordered = sorted(parts, key=len, reverse=True)
            for part in ordered[1:3]:
                other = ordered[0]
                best = None
                for a in part:
                    for b in other:
                        (la, ha), (lb, hb) = boxes[a], boxes[b]
                        gap = float(np.max(np.maximum(lb - ha, la - hb)))
                        if best is None or gap < best[0]:
                            best = (gap, a, b)
                if best:
                    gaps.append({'between': [best[1], best[2]], 'box_gap_mm': round(best[0], 3)})
            reach = max((rounded.get(key, 0.) for part in parts for key in part), default=0.)
            near = min((gap['box_gap_mm'] for gap in gaps), default=0.)
            warnings.append({'code': 'UNION_DISCONNECTED_PREDICTED', 'component': node['id'],
                             'expected_bodies': expected, 'predicted_pieces': len(parts),
                             'groups': [sorted(part) for part in ordered][:4], 'gaps': gaps,
                             **({'certainty': 'possible', 'fillet_mm': reach} if 0 < near <= reach else {}),
                             'action': (FILLET_GAP.format(gap=near, size=reach) if 0 < near <= reach else
                                        'the inputs do not touch: move them into contact, add a bridging component, '
                                        'or set expected_bodies to the number of separate pieces')})
            continue
        item = drafted.get(node['id'])
        solid = item.get('solid') if item else None
        if solid is not None:
            try:
                # Cavities (negative volume) and the fins of mesh Booleans are no bodies; 17 of 18 findings on
                # the user's parts were those.
                bodies = solid_pieces(solid)
            except Exception:
                bodies = []
            if len(bodies) > expected:
                from .mesh_gap import solids_gap
                apart = min((solids_gap(bodies[0], body, 5.) for body in bodies[expected:][:8]), default=0.)
                reach = max((rounded.get(key, 0.) for key in seeds), default=0.)
                warnings.append({'code': 'UNION_DISCONNECTED_PREDICTED', 'component': node['id'],
                                 'expected_bodies': expected, 'predicted_pieces': len(bodies),
                                 'evidence': 'the exact draft union falls into separate solids',
                                 'pieces': [{'box_mm': [round(float(v), 3) for v in body.bounding_box()],
                                             'volume_mm3': round(body.volume(), 3)} for body in bodies[:6]],
                                 **({'gap_mm': round(apart, 4)} if apart < 5. else {}),
                                 **({'certainty': 'possible', 'fillet_mm': reach} if 0 < apart <= reach else {}),
                                 'action': (FILLET_GAP.format(gap=apart, size=reach) if 0 < apart <= reach else
                                            'the inputs touch only by their boxes: move them into contact or raise '
                                            'expected_bodies')})
    return warnings


FILLET_GAP = ('the drafted inputs are {gap:.3g} mm apart, less than the fillet of {size:g} mm on them: the draft has no '
              "fillets, so they may well touch. mode='preview' of this component answers in seconds")


def extrude_end_coverage(program, drafted):
    """EXTRUDE_END_UNCOVERED: extrudes up to a body or up to next that SolidWorks makes nothing of (a create fails
    minutes later). Rays from the outline against the exact draft solids of the bodies it may end at."""
    from .shape_freeform import FREEFORM_KINDS, coverage_warning, end_coverage, in_path, plan_freeform
    from .shape_solids import _trimesh, solid_bounds
    lines = program.get('component_lines') or {}
    plans, meshes, warnings = {}, {}, []
    for node in program.get('nodes') or []:
        kind, name = node['kind'], node['id']
        if kind not in FREEFORM_KINDS:
            continue
        plan = plans[name] = plan_freeform(kind, name, node['geometry'], plans)
        if kind != 'extrude':
            continue
        end = plan['end']
        if end['type'] == 'up_to_body' and plan['operation'] != 'cut':
            keys = [end['body']]
        elif end['type'] == 'up_to_next':
            keys = list(end.get('next') or [])
        elif end['type'] == 'blind' and plan['operation'] in ('cut', 'join') and plan.get('scope'):
            warning = end_check_ambiguity(name, plan, drafted, lines.get(name))
            if warning:
                warnings.append(warning)
            continue
        else:
            continue
        solids = {key: (drafted.get(key) or {}).get('solid') for key in keys}
        if not keys or any(solid is None or solid.is_empty() for solid in solids.values()):
            continue            # without an exact draft solid there is no evidence either way
        if end['type'] == 'up_to_next':
            # A body off the swept outline is met by no ray: leave it out before its mesh is built.
            keys = [key for key in keys if in_path(plan, plans[plan['profile']], solid_bounds(solids[key]))]
        for key, solid in solids.items():
            if key not in meshes:
                meshes[key] = _trimesh(solid)
        coverage = end_coverage(plan, plans[plan['profile']], {key: meshes[key] for key in keys})
        warning = coverage_warning(name, plan, coverage, lines.get(name))
        if warning:
            warnings.append(warning)
    return warnings


def end_check_ambiguity(name, plan, drafted, line=None):
    """EXTRUDE_END_CHECK_AMBIGUOUS: the native end check of a blind
    cut or join casts rays from inside the outline; on the draft the median ray meets an opening (cut) or runs on in
    merged material (join), so the check cannot confirm the end and the build relies on the exact draft volume."""
    from .shape_freeform import mesh_hits
    from .shape_solids import _trimesh
    try:
        # The draft solid of a cut or join extrude is the body it leaves (its scope with the change).
        result = (drafted.get(name) or {}).get('solid')
        if result is None or result.is_empty():
            return None
        if not any((drafted.get(key) or {'estimated': True}).get('estimated') for key in [name] + list(plan['scope'])):
            # The build compares the removed volume with the exact draft then: the
            # warning came with every right cut across an opening.
            return None
        cut = plan['operation'] == 'cut'
        mesh = _trimesh(result)
        direction = [float(v) for v in plan['direction']]
        points = plan.get('interiors') or [plan['interior']]
        if cut:
            values = mesh_hits(mesh, [[p[i] + direction[i] * 1e-4 for i in range(3)] for p in points], direction)
        else:
            values = mesh_hits(mesh, [[p[i] - direction[i] * 1e-3 for i in range(3)] for p in points], direction,
                               which='exit')
        found = sorted(value for value in values if value is not None)
        depth = float(plan['depth'])
        median = found[len(found) // 2] if found else None
        if median is not None and median <= depth + .05:
            return None
    except Exception:
        return None
    return {'code': 'EXTRUDE_END_CHECK_AMBIGUOUS', 'component': name, 'depth_mm': round(depth, 4),
            'ray_end_mm': None if median is None else round(median, 4), **({'line': line} if line else {}),
            'action': (f"The native end check of {name} measures {('no floor' if median is None else f'{median:.2f} mm')}"
                       f" instead of {depth:g} mm: its rays cross {'an opening' if cut else 'merged material'}, and "
                       'the draft of its body is an estimate, so no exact volume can settle it: the build may refuse a '
                       "right feature. Make it a 'new' body and combine it")}


FULL_ROUND = 1 + 1e-6        # a size of exactly the room, computed: T / 2 of a plate drafted T thick


def edge_feature_room(program, drafted):
    """Fillets and chamfers the body leaves no room for (native EDGE_FEATURE_FAILED).

    FILLET_EXCEEDS_GEOMETRY (certain): with edges='all' the size is more than half the smallest extent of the body, around
    a flat end (planar_loop) more than half the narrow side of that face; exactly that much is a full round, and SolidWorks
    builds it. Of the edges between two components nothing is certain: an inner corner of a plate 5 mm thick takes 30 mm.
    CHAMFER_EDGE_TOO_FLAT (certain): shape_edges.too_flat. FILLET_ROOM_TIGHT (possible, edges='all'): a face of the
    drafted body (a smooth patch between creases) is narrower than twice the size; the native fillet often absorbs such a
    face, so it is a hint.
    """
    from .mesh_features import smooth_patches
    from .shape_draft import item_bounds, item_triangles
    from .shape_edges import flat_ends, flattest_edge, loop_refusal, outer_edges, too_flat
    from .shape_solids import mesh_arrays, solid_bounds
    warnings = []
    for node in program.get('nodes') or []:
        if node.get('kind') not in {'fillet', 'chamfer'}:
            continue
        geometry = node.get('geometry') or {}
        try:
            sizes = [float(geometry[key]) for key in ('size', 'size2') if key in geometry]
        except (TypeError, ValueError):
            continue
        seed = (geometry.get('seeds') or [None])[0]
        item = drafted.get(seed) if drafted and seed else None
        if not item or not sizes or min(sizes) <= 0:
            continue
        edges = geometry.get('edges') or {}
        every_edge = isinstance(edges, dict) and bool(edges.get('all'))
        solid = item.get('solid')
        # A component of several bodies gets a feature per body: the one with the least room decides.
        bodies = solid.decompose() if solid is not None and geometry.get('pieces') else [solid] if solid is not None else []
        loop = edges.get('planar_loop') if isinstance(edges, dict) else None
        if loop and not loop.get('loops'):
            ends = [end for body in bodies for end in flat_ends(*mesh_arrays(body)[:2], loop['axis'], loop['side'])]
            refused = loop_refusal(node['kind'], sizes, ends)
            if refused:
                largest = refused.pop('largest_mm', None)
                width = refused.pop('width_mm', None)
                warnings.append({'component': node['id'], **refused, 'certainty': 'certain',
                                 **({'face_width_mm': round(width, 3), 'largest_suggested_mm': round(.95 * largest, 3)}
                                    if largest is not None else {})})
            continue
        if not every_edge:
            continue
        if node['kind'] == 'chamfer' and len(sizes) == 1:
            found = [edge for edge in (flattest_edge(*mesh_arrays(body)[:2]) for body in bodies) if edge]
            flat = too_flat(sizes[0], *min(found)) if found else None
            if flat:
                warnings.append({'component': node['id'], **flat, 'certainty': 'certain'})
                continue
        size = min(sizes)
        boxes = [box for box in map(solid_bounds, bodies) if box is not None] or [item_bounds(item)]
        if boxes[0] is not None:
            smallest = min(float(np.min(np.asarray(box[1], float) - np.asarray(box[0], float))) for box in boxes)
            # Rounding every edge eats the size from both sides of the thinnest extent.
            if size > smallest / 2 * FULL_ROUND and (not bodies or any(outer_edges(*mesh_arrays(body)[:2])
                                                                       for body in bodies)):
                warnings.append({'code': 'FILLET_EXCEEDS_GEOMETRY', 'component': node['id'], 'size_mm': size,
                                 'body_min_extent_mm': round(smallest, 3),
                                 'largest_suggested_mm': round(.45 * smallest, 3), 'certainty': 'certain',
                                 'action': 'reduce the size below half the thinnest extent of the body'})
                continue
        triangles = item_triangles(item)
        if triangles is None or len(triangles) < 4:
            continue
        labels = smooth_patches(triangles, 20.)
        narrowest = None
        for label in np.unique(labels):
            points = triangles[labels == label].reshape(-1, 3)
            if len(points) < 6:
                continue
            centred = points - points.mean(axis=0)
            _, _, axes = np.linalg.svd(centred, full_matrices=False)
            spans = np.ptp(centred @ axes.T, axis=0)
            width = float(spans[1])
            if width > 1e-6 and (narrowest is None or width < narrowest[0]):
                narrowest = (width, points.mean(axis=0))
        if narrowest is not None and 2 * size > 1.05 * narrowest[0]:
            # Often still buildable (a narrow face between tangent faces is absorbed): a hint, not a verdict.
            warnings.append({'code': 'FILLET_ROOM_TIGHT', 'component': node['id'], 'size_mm': size,
                             'narrowest_face_mm': round(narrowest[0], 3),
                             'near_mm': [round(float(v), 2) for v in narrowest[1]],
                             'certainty': 'possible',
                             'action': f"a face of the drafted body is {narrowest[0]:.2f} mm wide, under twice the size: "
                                       "if the native fillet fails, reduce the size or round only some edges; "
                                       "mode='preview' with components=[name] answers in seconds"})
    return warnings


def tube_bends(program):
    """Tubes whose path bends tighter than the tube is thick: the native sweep self-intersects."""
    warnings = []
    for node in program['nodes']:
        if node['kind'] not in {'tube', 'variable_tube'}:
            continue
        geometry = node['geometry']
        points = geometry['points']
        if len(points) < 3 or geometry.get('bend_radius') is not None or geometry.get('helix'):
            continue                    # R-08: a pipe bends exactly at bend_radius (checked against its radius)
        radii = list(geometry['radii']) if node['kind'] == 'variable_tube' else [geometry['radius']] * len(points)
        worst = None
        for index, bend in enumerate(bend_radii(points)):
            tube = max(radii[index], radii[index + 1])
            if bend < tube * BEND_MARGIN and (worst is None or bend / tube < worst[0]):
                worst = (bend / tube, index, bend, tube)
        if worst:
            _, index, bend, tube = worst
            warnings.append({
                'code': 'TUBE_BEND_TOO_TIGHT', 'component': node['id'],
                'min_bend_radius_mm': round(bend, 2), 'tube_radius_mm': round(tube, 2),
                'between_points': [index + 1, index + 2],
                'action': 'spread these path points or reduce the radius; straight runs with bends of a given radius '
                          'are model.pipe(name, points, radius, bend_radius) with the corners as points'})
    return warnings


def wide_masks(program, drafted=None):
    """Surface patches whose mask is almost as wide as the curved host it is projected onto.

    The mask walls then leave the host surface at a shallow angle: the pocket breaks out in
    slivers, and pocket and insert both end at the back plane of the mask.
    """
    from .shape_draft import _bounds, draft_components
    from .shape_program import AXES
    warnings = []
    for node in program['nodes']:
        if node['kind'] != 'surface_patch':
            continue
        drafted = drafted or draft_components(program)
        host_name, mask_name = node['geometry']['seeds'][:2]
        host_node = next(n for n in program['nodes'] if n['id'] == host_name)
        if host_node['kind'] not in ROUND_HOSTS:
            continue
        host, mask = _bounds(drafted[host_name]['pieces']), _bounds(drafted[mask_name]['pieces'])
        if not (host and mask):
            continue
        axis = AXES.index(str(host_node['geometry'].get('axis', 'Y'))[-1])
        cross = [i for i in range(3) if i != axis]
        offset = [abs((mask[0][i] + mask[1][i]) / 2 - (host[0][i] + host[1][i]) / 2) for i in cross]
        if abs(offset[0] - offset[1]) < 1e-6:
            continue                    # The side the mask reaches through is not evident.
        lateral = cross[0] if offset[1] > offset[0] else cross[1]
        share = (mask[1][lateral] - mask[0][lateral]) / max(host[1][lateral] - host[0][lateral], 1e-9)
        if share > WIDE_MASK:
            warnings.append({
                'code': 'SURFACE_PATCH_WIDE_MASK', 'component': node['id'], 'mask': mask_name,
                'mask_width_share': round(float(share), 2),
                'action': 'narrow the mask or use template curved_inlay'})
    return warnings


STEEP_SLOPE = 10.       # mm of radius per mm of height between neighbouring loft stations, or...
STEEP_LOG_RATE = .4     # ...this change of ln(radius) per mm together with...
STEEP_LOG_SLOPE = 5.    # ...at least this slope. Calibrated on test lofts: failed ones 12.1-21.8 mm/mm;
                        # built ones up to 6.7 mm/mm, and a canopy tail (0.57 -> 0.23 mm, 1.1 /mm, 1 mm/mm) built.


def steep_lofts(program):
    """Smooth lofts whose radii change too fast between neighbouring stations: LOFT_STEEP_SECTIONS.

    SolidWorks rejected smooth lofts (no feature, 'neighbouring sections cross') with a width step of
    18.4 mm/mm while the draft accepted them; every loft that built stayed under 6.7 mm/mm.
    """
    import math
    warnings = []
    for node in program['nodes']:
        g = node['geometry']
        if node['kind'] != 'sectioned_solid' or g.get('spans') == 'linear' or len(g['sections']) < 3:
            continue
        spans = []
        for index, (a, b) in enumerate(zip(g['sections'], g['sections'][1:])):
            step = b[0] - a[0]
            if step <= 0:
                continue
            slope = max(abs(b[1] - a[1]), abs(b[2] - a[2])) / step
            rate = max(abs(math.log(b[1] / a[1])), abs(math.log(b[2] / a[2]))) / step
            if slope > STEEP_SLOPE or (rate > STEEP_LOG_RATE and slope > STEEP_LOG_SLOPE):
                spans.append({'stations': [index + 1, index + 2], 'section_indices': [index, index + 1],
                              'at': [round(a[0], 4), round(b[0], 4)],
                              'radii': [[round(a[1], 4), round(a[2], 4)], [round(b[1], 4), round(b[2], 4)]],
                              'slope_mm_per_mm': round(slope, 2), 'log_rate_per_mm': round(rate, 3)})
        if spans:
            worst = max(spans, key=lambda item: item['slope_mm_per_mm'])
            auto = g.get('spans') == 'auto'
            warnings.append({
                'code': 'LOFT_STEEP_SECTIONS', 'component': node['id'], 'stations': worst['stations'],
                'section_indices': worst['section_indices'], 'at': worst['at'], 'radii': worst['radii'],
                'slope_mm_per_mm': worst['slope_mm_per_mm'], 'log_rate_per_mm': worst['log_rate_per_mm'],
                'spans': spans[:6],
                'action': ((f"spans='auto' splits the loft at stations {worst['stations']} if the smooth loft "
                            'fails natively; ' if auto else '') +
                           f"radii change {worst['slope_mm_per_mm']} mm per mm between stations {worst['stations']} "
                           f"(at {worst['at']}): a smooth native loft usually fails above 10 mm/mm. Spread these "
                           "stations, smooth the change over more length, use spans='linear' (or 'auto'), or "
                           'split the loft into two components')})
    return warnings


def contact_warnings(program, drafted):
    """COPLANAR_UNION_CONTACT: inputs of a union or intersection that overlap and touch in one plane."""
    meta = getattr(drafted, 'meta', None) or {}
    lines = program.get('component_lines') or {}
    grouped = {}
    warnings = []
    for item in meta.get('contacts') or []:
        if item.get('kind') == 'edge_only':
            # Union inputs that touch only along an edge or at a vertex.
            names = item['components']
            warnings.append({
                'code': 'NON_MANIFOLD_EDGE_PREDICTED', 'component': item['combine'], 'components': list(names),
                'at_mm': item['at_mm'], **({'line': lines[item['combine']]} if item['combine'] in lines else {}),
                'action': (f"{' and '.join(names)} touch only along an edge or at a vertex in {item['combine']}: the "
                           'native body keeps a non-manifold edge and its STL fails the export check. Overlap them by '
                           '0.05 mm or move them 0.05 mm apart; export_model mesh_cleanup="bounded" splits such an '
                           'edge')})
            continue
        key = (item['combine'], tuple(sorted(item['components'])))
        grouped.setdefault(key, []).append(item)
    for (combine, names), items in grouped.items():
        planes = list(dict.fromkeys(item['plane']['text'] for item in items))
        warnings.append({
            'code': 'COPLANAR_UNION_CONTACT', 'component': combine, 'components': list(names),
            'operation': items[0]['operation'], 'kind': items[0]['kind'], 'plane': planes[0], 'planes': planes,
            'at_mm': items[0]['at_mm'],
            'contacts': [{key: item[key] for key in ('kind', 'plane', 'at_mm', 'area_mm2', 'edge_length_mm')
                          if key in item} for item in items[:6]],
            **({'line': lines[combine]} if combine in lines else {}),
            'action': (f"{' and '.join(names)} overlap in {combine} and also touch in the plane "
                       f"{', '.join(planes)}: the native {items[0]['operation']} leaves an invalid body there. "
                       'Separate the faces by at least 0.01 mm or make the intersection transversal')})
    return warnings


CURVATURE_SHARE = .5    # A patch thickness from half the surface radius on fails to thicken.


def patch_curvature(program, drafted):
    """SURFACE_PATCH_CURVATURE: a patch zone curved tighter than twice its thickness, or across a face seam.

    The radius comes from the draft mesh of the host in the zone of the mask (normal turn between
    neighbouring facets); a sectioned_solid loft has native face seams at its four quarter meridians.
    """
    import numpy as np
    from .shape_draft import item_bounds, item_triangles
    warnings = []
    nodes = {node['id']: node for node in program['nodes']}
    for node in program['nodes']:
        if node['kind'] != 'surface_patch':
            continue
        g = node['geometry']
        host_name, mask_name = g['seeds'][:2]
        host, mask = drafted.get(host_name), drafted.get(mask_name)
        if not host or not mask:
            continue
        triangles = item_triangles(host)
        bounds = item_bounds(mask)
        if triangles is None or bounds is None:
            continue
        low, high = np.asarray(bounds[0]) - 1., np.asarray(bounds[1]) + 1.
        centers = triangles.mean(axis=1)
        zone = np.all((centers >= low) & (centers <= high), axis=1)
        if zone.sum() < 2:
            continue
        corners = triangles[zone]
        normals = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
        length = np.linalg.norm(normals, axis=1)
        valid = length > 1e-12
        corners, normals, middle = corners[valid], normals[valid] / length[valid][:, None], centers[zone][valid]
        if len(corners) < 2:
            continue
        # Neighbouring facets share an edge; compare each facet with its nearest facets.
        from scipy.spatial import cKDTree
        tree = cKDTree(middle)
        distance, index = tree.query(middle, k=min(4, len(middle)))
        thickness = float(g['thickness']) + abs(float(g.get('offset', 0.)))
        inward = bool(g.get('inward')) or float(g.get('offset', 0.)) < 0
        smallest, sharp = None, 0
        for i in range(len(middle)):
            for d, j in zip(distance[i][1:], index[i][1:]):
                if d <= 1e-9:
                    continue
                cos = float(np.clip(np.dot(normals[i], normals[j]), -1., 1.))
                angle = math.acos(cos)
                if angle > math.radians(30):
                    sharp += 1
                    continue
                if angle < 1e-6:
                    continue
                convex = float(np.dot(normals[j] - normals[i], middle[j] - middle[i])) > 0
                # Inward thickening collapses on convex surfaces, outward on concave ones.
                if convex != inward:
                    continue
                radius = float(d) / angle
                if smallest is None or radius < smallest:
                    smallest = radius
        seams = []
        host_node = nodes.get(host_name) or {}
        if host_node.get('kind') == 'sectioned_solid':
            from .shape_draft import _axis_base
            from .shape_program import AXES, CROSS_AXES
            axis = host_node['geometry'].get('axis', 'Y')
            _, ca, cb = _axis_base(host_node['geometry'], axis)
            for name, center in zip(CROSS_AXES[axis], (ca, cb)):
                k = AXES.index(name)
                if bounds[0][k] < center < bounds[1][k]:
                    seams.append(f'{name} = {round(float(center), 4):g}')
        tight = smallest is not None and thickness >= CURVATURE_SHARE * smallest
        # A seam alone is no cause: patches across the X = 0 seam of a loft build (a loft test fixture).
        if tight or sharp:
            warnings.append({
                'code': 'SURFACE_PATCH_CURVATURE', 'component': node['id'], 'host': host_name, 'mask': mask_name,
                **({'min_radius_mm': round(smallest, 3)} if smallest is not None else {}),
                'thickness_mm': round(thickness, 4), **({'crosses_seams': seams} if seams else {}),
                **({'crosses_face_edges': True} if sharp else {}),
                'action': ('the patch zone ' + ' and '.join(filter(None, [
                    f'curves with a radius of {round(smallest, 3)} mm, under twice the thickness' if tight else '',
                    'crosses an edge between host faces' if sharp else ''])) +
                    ': the native offset and thicken can fail. Keep the mask on one face, reduce the '
                    'thickness, or use surface_panel on a cylinder or sphere')})
    return warnings


def boundary_ripples(program):
    """BOUNDARY_DIR2_RIPPLE_RISK: boundary surfaces with dir2 curves across more than two dir1 curves."""
    from .shape_sheets import ripple_warning
    lines = program.get('component_lines') or {}
    warnings = []
    for node in program.get('nodes') or []:
        if node['kind'] != 'boundary_surface':
            continue
        roles = node['geometry'].get('roles') or {}
        warning = ripple_warning(node['id'], {'dir1': roles.get('dir1') or [], 'dir2': roles.get('dir2') or []},
                                 lines.get(node['id']))
        if warning:
            warnings.append(warning)
    return warnings


def section_matching(program):
    """SECTION_SIDE_VANISHES and SECTION_STARTS_APART: closed sections with corners of a boundary or loft surface."""
    from .shape_freeform import FREEFORM_KINDS, plan_freeform
    from .shape_sheets import section_warnings
    nodes = program.get('nodes') or []
    kinds = {node['id']: node['kind'] for node in nodes}
    surfaces = [node for node in nodes if node['kind'] in ('boundary_surface', 'loft_surface', 'loft_outlines')
                and any(kinds.get(seed) == 'outline' for seed in node['geometry'].get('seeds') or [])]
    if not surfaces:
        return []
    lines, plans, warnings = program.get('component_lines') or {}, {}, []
    wanted = {seed for node in surfaces for seed in node['geometry']['seeds']} | {node['id'] for node in surfaces}
    for node in nodes:
        if node['kind'] == 'plane' or node['id'] in wanted and node['kind'] in FREEFORM_KINDS:
            plans[node['id']] = plan_freeform(node['kind'], node['id'], node['geometry'], plans)
    for node in surfaces:
        warnings.extend(section_warnings(node['id'], plans[node['id']], lines.get(node['id'])))
    return warnings


MANY_STATIONS = 24


def many_stations(program):
    """MANY_STATIONS: a loft through more sections than the limit was up to 6.46.0rc67, and what that costs."""
    lines, warnings = program.get('component_lines') or {}, []
    for node in program.get('nodes') or []:
        kind, g = node['kind'], node['geometry']
        if kind in ('sectioned_solid', 'loft'):
            count = len(g['sections'])
        elif kind == 'variable_tube':
            count = len(g['points'])
        elif kind in ('loft_outlines', 'loft_surface', 'boundary_surface'):
            count = len(g['roles'].get('profiles') or g['roles'].get('dir1') or [])
        else:
            count = 0
        if count > MANY_STATIONS:
            warnings.append({
                'code': 'MANY_STATIONS', 'component': node['id'], 'stations': count,
                **({'line': lines[node['id']]} if lines.get(node['id']) else {}),
                'action': f'{count} sections in one {kind}: every section is a sketch of its own and the surface through them '
                          'takes longer than in proportion (a loft_surface about n^1.8: 48 sections 3.5 times as long as '
                          '24). Leave out the sections the shape does not need, or split it where a flat joint may be'})
    return warnings


SURFACE_REFUSALS = {
    'PLANAR_SURFACE_NOT_PLANAR': 'the open edge loop the cap closes does not lie in one plane (deviation_mm): '
                                 'SolidWorks makes no planar surface; cap a planar loop or close it with a '
                                 'boundary_surface',
    'PLANAR_SURFACE_NO_LOOP': 'the sheet has no open edge to close',
    'SPLIT_OUTSIDE_FACES': 'the outline projected along the direction meets no face: SolidWorks makes no split line; '
                           'move the outline over the faces or give direction=',
    'SPLIT_DIRECTION_AMBIGUOUS': 'the body lies on both sides of the outline plane: give direction=(x, y, z), the '
                                 'way from the outline to the faces',
    'TRIM_REMOVES_ALL': 'nothing of the sheet lies on the side of keep: move keep onto the part to keep',
    'TRIM_REMOVES_NOTHING': 'the outline leaves the whole sheet on the side of keep: nothing would be trimmed',
}


def region_coverage(program, drafted):
    """SPLIT_OUTSIDE_FACES and SPLIT_DIRECTION_AMBIGUOUS for split regions, from rays of the outline against the
    exact draft solid of the host (trim_sheet reports the same from its draft)."""
    from .shape_freeform import FREEFORM_KINDS, plan_freeform
    from .shape_program import ProgramError
    from .shape_regions import choose_direction, outline_hits
    from .shape_solids import _trimesh
    lines = program.get('component_lines') or {}
    plans, warnings = {}, []
    for node in program.get('nodes') or []:
        kind, name = node['kind'], node['id']
        if kind not in FREEFORM_KINDS:
            continue
        plan = plans[name] = plan_freeform(kind, name, node['geometry'], plans)
        if kind != 'split_region':
            continue
        solid = (drafted.get(plan['host']) or {}).get('solid')
        if solid is None or solid.is_empty():
            continue            # without an exact draft solid there is no evidence either way
        mesh = _trimesh(solid)
        try:
            choose_direction(kind, name, plan, lambda d: outline_hits(plan, mesh.vertices, mesh.faces, d))
        except ProgramError as exc:
            warnings.append({'code': exc.code, 'component': name, **({'line': lines[name]} if lines.get(name) else {}),
                             'host': plan['host'], 'outline': plan['outline'], 'action': SURFACE_REFUSALS[exc.code]})
    return warnings


def surface_refusals(program, drafted):
    """Surface components whose draft raised a predicted native refusal (a cap on a loop that is not planar)."""
    meta = getattr(drafted, 'meta', None) or {}
    lines = program.get('component_lines') or {}
    warnings = []
    for name, error in (meta.get('errors') or {}).items():
        code = error.get('code')
        if code in SURFACE_REFUSALS:
            warnings.append({'code': code, 'component': name, **({'line': lines[name]} if lines.get(name) else {}),
                             **{key: error[key] for key in ('deviation_mm', 'at_mm', 'sheet', 'outline', 'target')
                                if key in error},
                             'action': SURFACE_REFUSALS[code]})
    # The draft caps a loop up to 0.05 mm off its plane, SolidWorks one up to about 0.01 (the refusal came after 479 s
    # and named neither the loop nor the distance).
    from .shape_sheets import CAP_NATIVE_MM, off_plane
    for node in program.get('nodes') or []:
        item = (drafted or {}).get(node['id']) or {}
        if node['kind'] != 'planar_surface' or 'at' not in node['geometry'] or item.get('sheet') is None:
            continue
        deviation, at = off_plane(item['sheet'][0])
        if deviation > CAP_NATIVE_MM:
            name = node['id']
            warnings.append({'code': 'PLANAR_SURFACE_NOT_PLANAR', 'component': name,
                             **({'line': lines[name]} if lines.get(name) else {}),
                             **({'certainty': 'possible'} if item.get('estimated') else {}),
                             'deviation_mm': round(deviation, 4), 'at_mm': at, 'sheet': node['geometry']['seeds'][0],
                             'action': SURFACE_REFUSALS['PLANAR_SURFACE_NOT_PLANAR']})
    return warnings


RECIPE_ACTIONS = {
    'RECIPE_FLOOR_OUTSIDE': 'the flat floor of the recess lies outside {host}: the cut from it would run through '
                            '{host}. The outline plane normal points into the host: give direction=(x, y, z) from '
                            'the outline into the host',
    'RECIPE_NO_EFFECT': 'the {kind} changes nothing of {host} in the draft: the outline lies on the wrong side of it '
                        'or its plane normal points into it; give direction=(x, y, z) from the outline into the host, '
                        'or move the outline over the host',
    'RECIPE_REMOVES_MOST': 'the facet takes {share:.0%} of {host}: it cuts away the side the outline plane normal '
                           'points to; give direction=(x, y, z) from the outline into the part to keep',
}


def recipe_effects(program, drafted):
    """Recipes whose draft shows the outline on the wrong side of the host (S7): RECIPE_FLOOR_OUTSIDE (a flat recess
    floor outside the host: the cut would run through it), RECIPE_NO_EFFECT (a recess, facet or inlay pocket that
    removes nothing) and RECIPE_REMOVES_MOST (a facet that takes more than half of its host)."""
    from .shape_freeform import FREEFORM_KINDS, plan_freeform
    from .shape_solids import _trimesh
    lines = program.get('component_lines') or {}
    recipes = [item for item in program.get('recipes') or [] if item['kind'] in ('recess', 'facet', 'inlay', 'channel')]
    if not recipes:
        return []
    plans = {}
    for node in program.get('nodes') or []:
        if node['kind'] in FREEFORM_KINDS:
            plans[node['id']] = plan_freeform(node['kind'], node['id'], node['geometry'], plans)
    warnings = []
    for recipe in recipes:
        name, kind = recipe['name'], recipe['kind']
        result = (drafted.get(recipe.get('pocket') or recipe['result']) or {}).get('solid')
        host = (drafted.get(recipe['host']) or {}).get('solid')
        if result is None or host is None or result.is_empty() or host.is_empty():
            continue            # without both exact draft solids there is no evidence
        removed = host.volume() - result.volume()
        code = None
        if kind == 'recess' and recipe.get('floor') == 'plane':
            floor = (plans.get(recipe['result']) or {}).get('interior')
            if floor is not None and not bool(_trimesh(host).contains([floor])[0]):
                code = 'RECIPE_FLOOR_OUTSIDE'
        # A cutter that only touches the host leaves slivers of about 1e-8 of its volume in the draft.
        if code is None and removed <= max(1e-6, 1e-7 * host.volume()):
            code = 'RECIPE_NO_EFFECT'
        if code is None and kind == 'facet' and removed > .5 * host.volume():
            code = 'RECIPE_REMOVES_MOST'
        if code is None:
            continue
        warnings.append({'code': code, 'component': name, 'recipe': kind, 'host': recipe['host'],
                         **({'line': lines[name]} if lines.get(name) else {}),
                         'into': [round(v, 6) for v in recipe.get('into') or []],
                         'action': RECIPE_ACTIONS[code].format(kind=kind, host=recipe['host'],
                                                               share=removed / host.volume())})
    return warnings


def knit_junctions(program, drafted):
    """KNIT_T_JUNCTION: a corner of one knitted sheet inside an open edge of another (from the drafted sheets)."""
    from .shape_sheets import junction_warnings
    lines = program.get('component_lines') or {}
    warnings = []
    for node in program.get('nodes') or []:
        if node['kind'] != 'knit':
            continue
        keys = list(node['geometry'].get('seeds') or [])
        sheets = [(drafted.get(key) or {}).get('sheet') for key in keys]
        if len(keys) < 2 or any(sheet is None for sheet in sheets):
            continue            # an undrafted sheet gives no evidence either way
        warnings.extend(junction_warnings(node['id'], keys, sheets, lines.get(node['id'])))
    return warnings


def plane_cut_coverage(program, drafted):
    """PLANE_CUT_PARTIAL: a half space cuts only a size x size square around its point. A body that reaches past the
    square keeps material on the cut side, and draft and SolidWorks agree on it, so nothing else warns: the base flanges
    of the tanks of a game model stayed below the plinth, found only by an interference check of exported meshes.
    Measured on the exact draft solid of every difference that takes the half space: its part farther than 0.01 mm
    beyond the plane."""
    from .plane_reach import farthest, plane_reach
    from .shape_draft import item_bounds
    warnings = []
    nodes = program.get('nodes') or []

    def beyond(solid, planes):
        """Material of a solid farther than 0.01 mm beyond any of the planes."""
        volume = 0.
        for point, normal in planes:
            rest = solid.trim_by_plane(tuple(float(v) for v in normal), float(normal @ point) + .01)
            volume = max(volume, 0. if rest.is_empty() else float(rest.volume()))
        return volume

    for cut in program.get('plane_cuts') or []:
        cuts, keeps = plane_reach(nodes, cut['name'], cut['point'], cut['normal'])
        # At any depth of the tool; a tool something was cut out of may leave
        # material beyond the plane on purpose.
        for entry in [item for item in cuts if item['whole']] + \
                [item for item in keeps if item['whole'] and len(item['planes']) == len(item['targets']) == 1]:
            item = drafted.get(entry['node']) if drafted else None
            solid = item.get('solid') if item else None
            target = entry.get('target') or entry['targets'][0]
            body = drafted.get(target) if drafted else None
            if solid is None:
                continue
            if 'target' in entry:
                volume = beyond(solid, entry['planes'])
            else:
                if body is None or body.get('solid') is None:
                    continue
                volume = beyond(body['solid'], entry['planes']) - beyond(solid, entry['planes'])
            if volume <= 1e-6 or 'target' not in entry and volume <= 1e-3:
                continue
            bounds = item_bounds(body) if body else None
            needed = float(math.ceil(2 * farthest([point for point, _ in entry['planes']], bounds) + 10.)) \
                if bounds is not None else None
            kept = 'target' not in entry
            warnings.append({'code': 'PLANE_CUT_PARTIAL', 'component': entry['node'], 'cutter': cut['name'],
                             ('lost_mm3' if kept else 'remaining_mm3'): round(volume, 3), 'size_mm': cut['size'],
                             **({'needed_size_mm': needed} if needed else {}),
                             'action': 'the half space is a size x size square around its point: '
                                       + ('the body loses what lies beyond the square on the kept side' if kept else
                                          'material of the body beyond the square stays on the cut side')
                                       + '. Leave size out (the cutter then covers the whole body) or give size >= '
                                         'needed_size_mm'})
    return warnings


def cutter_contacts(program, drafted):
    """CUTTERS_NEARLY_TOUCH, CUTTERS_TOUCH_ALONG_EDGE."""
    from .shape_touching import touching_warnings
    return touching_warnings(program, drafted)


def contacts_cut_later(program, drafted):
    """UNION_INPUTS_TOUCH: union inputs held by a contact alone, cut there later."""
    from .union_contacts import cut_contacts
    return cut_contacts(program, drafted)


def thin_walls_left(program, drafted):
    """WALL_TOO_THIN: a wall thinner than model.print_settings(body, min_wall_mm=) allows, with the component that leaves
    it."""
    from .print_measures import Rays, thin_walls
    from .shape_draft import item_bounds, item_triangles
    limits = {}
    for name, rule in ((program.get('print') or {}).get('settings') or {}).items():
        body, seen = name, set()
        while (drafted.get(body) or {}).get('consumed_by') and body not in seen:
            seen.add(body)
            body = drafted[body]['consumed_by']
        if rule.get('min_wall_mm') and body in drafted:
            limits[body] = max(limits.get(body, 0.), rule['min_wall_mm'])
    if not limits:
        return []
    boxes = {}
    for name, item in drafted.items():
        bounds = item_bounds(item)
        if bounds is not None:
            boxes[name] = {'bbox': bounds}
    warnings = []
    for body, limit in limits.items():
        triangles = item_triangles(drafted[body]) if drafted[body].get('solid') is not None else None
        if triangles is None:
            continue
        for spot in thin_walls(Rays(triangles), limit, body=body, components=boxes)['spots'][:3]:
            if 'wedge_deg' in spot:
                continue
            left_by = spot.get('component')
            warnings.append({
                'code': 'WALL_TOO_THIN', 'component': body, **{key: spot[key] for key in (
                    'thickness_mm', 'area_mm2', 'at_mm', 'across')}, 'min_wall_mm': limit,
                **({'at_component': left_by} if left_by and left_by != body else {}),
                **({'estimated': True} if drafted[body].get('estimated') else {}),
                'message': f"A wall of {body} is {spot['thickness_mm']:g} mm thick at {tuple(spot['at_mm'])}" +
                           (f' ({left_by})' if left_by and left_by != body else '') +
                           f", less than the {limit:g} mm of model.print_settings"})
    return warnings


def thin_channel_walls(program, drafted):
    """WALL_TOO_THIN beside or under a model.channel with min_wall."""
    if not any(item['kind'] == 'channel' and item.get('min_wall_mm') for item in program.get('recipes') or []):
        return []
    from .channels import walls
    return walls(program, drafted)


def slanted_directions(program):
    """EXTRUDE_DIRECTION_SIDE_ONLY: an extrude runs square to its outline plane and direction only picks the side, so
    one that leans is most likely meant as along=."""
    from .shape_freeform import FREEFORM_KINDS, dot, plan_freeform, unit
    lines, calls = program.get('component_lines') or {}, program.get('component_call_lines') or {}
    # The recipes give their extrudes a direction square to the plane or one the user gave them for the side.
    made = {key for recipe in program.get('recipes') or [] for key in recipe.get('nodes') or []}
    plans, warnings = {}, []
    for node in program.get('nodes') or []:
        kind, name, g = node['kind'], node['id'], node['geometry']
        if kind not in FREEFORM_KINDS:
            continue
        plan = plans[name] = plan_freeform(kind, name, g, plans)
        if kind != 'extrude' or g.get('direction') is None or name in made:
            continue
        way = unit(g['direction'])
        lean = math.degrees(math.acos(min(1., abs(dot(way, plans[plan['profile']]['frame']['normal'])))))
        if lean > 1.:
            warnings.append({
                'code': 'EXTRUDE_DIRECTION_SIDE_ONLY', 'component': name, 'direction_off_deg': round(lean, 2),
                **({'line': calls.get(name) or lines[name]} if lines.get(name) else {}),
                'action': f"direction leans {lean:.3g} degrees off the normal of the plane of {plan['profile']}, but it only "
                          'picks the side: the extrude runs square to the plane. For a slanted one give '
                          f"along={tuple(round(float(v), 4) for v in g['direction'])} instead"})
    return warnings


def include_warnings(program):
    """INCLUDE_KEPT: a shared file of the program is gone."""
    from .program_include import warnings
    return warnings(program)


def program_warnings(program, drafted=None):
    """Warnings that predict native failures; drafted (draft_components) is shared when the caller has it.

    Without a draft only the checks that do not need one run (tube bends, steep lofts, limits).
    """
    found = []
    from .shape_folders import folder_warnings
    checks = [tube_bends, steep_lofts, expansion_warnings, lambda p: wide_masks(p, drafted), boundary_ripples,
              section_matching, lambda p: list(p.get('pattern_warnings') or []), folder_warnings, include_warnings,
              slanted_directions, many_stations]
    if drafted is not None:
        checks += [lambda p: contact_warnings(p, drafted), lambda p: patch_curvature(p, drafted),
                   lambda p: union_connectivity(p, drafted), lambda p: edge_feature_room(p, drafted),
                   lambda p: extrude_end_coverage(p, drafted), lambda p: knit_junctions(p, drafted),
                   lambda p: surface_refusals(p, drafted), lambda p: region_coverage(p, drafted),
                   lambda p: recipe_effects(p, drafted), lambda p: plane_cut_coverage(p, drafted),
                   lambda p: cutter_contacts(p, drafted), lambda p: contacts_cut_later(p, drafted)]
        from . import build_refusals as refusals
        checks += [lambda p: refusals.cut_effects(p, drafted), lambda p: refusals.empty_results(p, drafted),
                   lambda p: refusals.edge_selection(p, drafted),
                   lambda p: refusals.faces_behind(p, drafted), lambda p: thin_walls_left(p, drafted),
                   lambda p: thin_channel_walls(p, drafted)]
    from .build_refusals import curves_crossing, drafts_that_close
    checks += [curves_crossing, drafts_that_close]
    for check in checks:
        try:
            found.extend(check(program))
        except Exception:
            # A check comments on a build; it must never break one that is already committed. Its failure stays in the
            # log: without it nobody notices a warning that no longer comes.
            logger.warning('A check of the draft failed', exc_info=True)
    # A recipe says itself what its cut does wrong (RECIPE_NO_EFFECT, RECIPE_REMOVES_MOST...), and why.
    recipes = {warning.get('component') for warning in found if str(warning.get('code')).startswith('RECIPE_')}
    if recipes:
        found = [warning for warning in found if not (
            str(warning.get('code')).startswith('CUT_') and
            any(str(warning.get('component')) == name or str(warning.get('component')).startswith(f'{name}_')
                for name in recipes))]
    # Inputs that touch only along an edge fall apart in the exact draft, while SolidWorks keeps one body with a
    # non-manifold edge (H-16): NON_MANIFOLD_EDGE_PREDICTED says so, and a disconnection those contacts explain
    # would only contradict it ('the inputs touch only by their boxes', MCP check of 6.46.0rc58).
    edges = {}
    for warning in found:
        if warning.get('code') == 'NON_MANIFOLD_EDGE_PREDICTED':
            edges[warning.get('component')] = edges.get(warning.get('component'), 0) + 1
    # Only the finding of the exact draft (evidence): the one by boxes ('groups') already counts touching boxes as
    # connected, so its pieces are apart whatever the edges do.
    return [warning for warning in found
            if not (warning.get('code') == 'UNION_DISCONNECTED_PREDICTED' and warning.get('component') in edges
                    and 'groups' not in warning
                    and int(warning.get('predicted_pieces') or 0) - edges[warning['component']]
                    <= int(warning.get('expected_bodies') or 1))]
