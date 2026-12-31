"""Union inputs that touch without overlapping and are cut where they touch.

SolidWorks unites two bodies that share a face, and a later cut across that face then fails or leaves a body with
errors. A union alone that way is fine and common, so only the ones cut at the contact are reported.
"""

from __future__ import annotations

import numpy as np

REACH_MM = .002             # Bodies this near touch: drafts of round shapes are chords, a flat contact is exact.
OVERLAP_MM3 = 1e-3          # Bodies sharing less than this only touch.
MAX_PAIRS = 400
MAX_TRIANGLES = 60_000


def _box(solid):
    low_high = solid.bounding_box()
    return np.asarray(low_high[:3], float), np.asarray(low_high[3:], float)


def touching_pairs(seeds, solids):
    """(a, b, low, high) of inputs joined by a contact alone: no overlap, and no other input that joins them."""
    names = [name for name in seeds if solids.get(name) is not None and not solids[name].is_empty()]
    boxes = {name: _box(solids[name]) for name in names}
    group = {name: name for name in names}

    def root(name):
        while group[name] != name:
            name = group[name]
        return name
    touching, pairs = [], 0
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            low = np.maximum(boxes[a][0], boxes[b][0])
            high = np.minimum(boxes[a][1], boxes[b][1])
            if np.any(low > high + REACH_MM):
                continue
            pairs += 1
            if pairs > MAX_PAIRS or solids[a].num_tri() + solids[b].num_tri() > MAX_TRIANGLES:
                return []
            thin = np.any(high - low < REACH_MM)
            if not thin and (solids[a] ^ solids[b]).volume() > OVERLAP_MM3:
                group[root(a)] = root(b)
            elif solids[a].min_gap(solids[b], 2 * REACH_MM) <= REACH_MM:
                touching.append((a, b, np.minimum(low, high), np.maximum(low, high)))
    return [item for item in touching if root(item[0]) != root(item[1])]


def _cutters(nodes, solids):
    """[(node index, solid, names)] of what is taken away: the tools of differences and cut extrudes are both read
    from the solid before and after them."""
    result = []
    for index, node in enumerate(nodes):
        g = node.get('geometry') or {}
        if node.get('kind') == 'combine' and g.get('operation') == 'difference':
            seeds = list(g.get('seeds') or [])
            count = int(g.get('targets') or 1)
            for tool in seeds[count:]:
                if solids.get(tool) is not None:
                    result.append((index, seeds[:count], tool, solids[tool]))
    return result


def cut_contacts(program, drafted):
    """UNION_INPUTS_TOUCH warnings."""
    nodes = program.get('nodes') or []
    solids = {name: item.get('solid') for name, item in (drafted or {}).items()}
    lines = program.get('component_lines') or {}
    cuts = _cutters(nodes, solids)
    if not cuts:
        return []
    # What every component went into, directly or through later unions and placements that keep it in place.
    users = {}
    for index, node in enumerate(nodes):
        g = node.get('geometry') or {}
        for seed in g.get('seeds') or []:
            users.setdefault(seed, []).append((index, node))
    warnings = []
    for node in nodes:
        g = node.get('geometry') or {}
        if node.get('kind') != 'combine' or g.get('operation') != 'union' or len(g.get('seeds') or []) < 2:
            continue
        names, queue = {node['id']}, [node['id']]
        while queue:
            for _, user in users.get(queue.pop(), []):
                kind = user.get('kind')
                if user['id'] not in names and kind in ('combine', 'fillet', 'chamfer', 'extrude', 'shell'):
                    names.add(user['id'])
                    queue.append(user['id'])
        near = [(tool, solid) for _, targets, tool, solid in cuts if names & set(targets) and tool not in names]
        if not near:
            continue
        for a, b, low, high in touching_pairs(g['seeds'], solids):
            for tool, solid in near:
                cut_low, cut_high = _box(solid)
                if np.any(cut_low > high) or np.any(cut_high < low):
                    continue
                from manifold3d import Manifold
                slab = Manifold.cube(tuple((high - low) + 2 * REACH_MM)).translate(tuple(low - REACH_MM))
                shared = slab ^ solid
                if shared.is_empty() or shared.volume() <= 1e-9:
                    continue
                place = np.mean(np.asarray(_box(shared)), axis=0)
                warnings.append({
                    'code': 'UNION_INPUTS_TOUCH', 'component': node['id'], 'components': [a, b], 'cut_by': tool,
                    'at_mm': [round(float(v), 3) for v in place],
                    **({'line': lines[node['id']]} if node['id'] in lines else {}),
                    'action': f'{a} and {b} only touch in {node["id"]}, and {tool} cuts them where they touch: '
                              'SolidWorks may refuse that cut or leave a body with errors. Let them overlap by '
                              '0.05 mm or more'})
                break
    return warnings
