"""Colour rules kept in a part, the pure part: the rule keys that
work without a shape program, merging, packing into custom properties, and the geometry of two selectors.

In the car body session faces made by cuts and split lines lost their colour on every rebuild, and a general repaint
wiped zones that were coloured by hand (the grille strip). A part without a shape program now keeps its face rules
(set_face_colors keep=true) and the server applies them again after execute_python changed the tree, after
delete_features, after shape edits and on apply_colour_rules. Shape programs do the same with model.appearance.

Selectors beside body, feature, surface_kind and bbox:
- normal_dir [x, y, z] with normal_tolerance_deg (default 30): faces whose outward normal lies within that angle of
  the direction over at least normal_min_share (default 0.5) of their area (the roof, the faces looking forward). A
  plane is in or out as a whole; a curved face is judged by the area of its display facets. Up to 6.44.0rc2 a curved
  face was judged at one interior point: in the MCP check of 6.43.0rc1 the side of a cylindrical knob was coloured as
  a +Z face;
- inside_outline {plane, polygon, direction}: faces seen through a closed outline, as model.split_region finds its
  zone: an interior point of the face, moved along direction onto the outline plane, lies inside the polygon, and the
  face is the first surface a ray from there meets. plane is {origin, normal} or {axis, offset_mm}; polygon lists
  model points (mm) on or near the plane; direction goes from the outline to the faces (default: the plane normal,
  else its opposite when nothing is seen along it).
"""

from __future__ import annotations

import base64
import hashlib
import json
import math
import zlib

import numpy as np

from .shape_program import ProgramError

PROPERTY = 'McpColourRules'            # header {version, chunks, sha256, count}
CHUNK_PROPERTY = 'McpColourRules{:03d}'
CHUNK_CHARS = 1000                      # like ShapeProgramData: one custom property holds one chunk
MAX_CHUNKS = 64                         # 64 KB of compressed rules
MAX_RULES = 256
DEFAULT_NORMAL_TOLERANCE_DEG = 30.
DEFAULT_NORMAL_MIN_SHARE = .5           # of the face area within normal_tolerance_deg of normal_dir
HIT_TOLERANCE_MM = 1e-3                # a face point is the first point met along the direction within this
AXES = ('X', 'Y', 'Z')


def _vector(value, name, unit=True):
    if (not isinstance(value, (list, tuple)) or len(value) != 3 or
            any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in value)):
        raise ProgramError('INVALID_ARGUMENT', f'{name} is [x, y, z]')
    vector = np.asarray(value, float)
    if unit:
        length = float(np.linalg.norm(vector))
        if length < 1e-12:
            raise ProgramError('INVALID_ARGUMENT', f'{name} must be nonzero')
        vector = vector / length
    return vector


def validate_selectors(rule, name):
    """The D6 selectors of one rule, checked and normalized in place (normal_dir, inside_outline)."""
    for key in ('normal_tolerance_deg', 'normal_min_share'):
        if key in rule and 'normal_dir' not in rule:
            raise ProgramError('INVALID_ARGUMENT', f'{name}.{key} needs normal_dir')
    if 'normal_dir' in rule:
        rule['normal_dir'] = [round(float(v), 9) for v in _vector(rule['normal_dir'], f'{name}.normal_dir')]
        tolerance = rule.get('normal_tolerance_deg', DEFAULT_NORMAL_TOLERANCE_DEG)
        if isinstance(tolerance, bool) or not isinstance(tolerance, (int, float)) or not 0 < tolerance <= 180:
            raise ProgramError('INVALID_ARGUMENT', f'{name}.normal_tolerance_deg is in (0, 180]')
        share = rule.get('normal_min_share', DEFAULT_NORMAL_MIN_SHARE)
        if isinstance(share, bool) or not isinstance(share, (int, float)) or not 0 < share <= 1:
            raise ProgramError('INVALID_ARGUMENT', f'{name}.normal_min_share is in (0, 1]')
    if 'inside_outline' in rule:
        outline_plan(rule['inside_outline'], f'{name}.inside_outline')
    return rule


def outline_plan(spec, name='inside_outline'):
    """{'frame': {origin, x_axis, y_axis, normal}, 'polygons': [{'points': [(u, v)]}], 'direction'} of an
    inside_outline selector; the polygon points (model mm) are moved onto the plane along its normal."""
    if not isinstance(spec, dict) or set(spec) - {'plane', 'polygon', 'direction'} or not {'plane', 'polygon'} <= set(spec):
        raise ProgramError('INVALID_ARGUMENT', f'{name} is {{plane, polygon, direction}}')
    plane = spec['plane']
    if isinstance(plane, dict) and 'axis' in plane:
        if plane['axis'] not in AXES or set(plane) - {'axis', 'offset_mm'}:
            raise ProgramError('INVALID_ARGUMENT', f'{name}.plane is {{axis: X|Y|Z, offset_mm}} or {{origin, normal}}')
        normal = np.eye(3)[AXES.index(plane['axis'])]
        offset = plane.get('offset_mm', 0)
        if isinstance(offset, bool) or not isinstance(offset, (int, float)):
            raise ProgramError('INVALID_ARGUMENT', f'{name}.plane.offset_mm is a number')
        origin = normal * float(offset)
    elif isinstance(plane, dict) and set(plane) - {'offset_mm'} == {'origin', 'normal'} and not plane.get('offset_mm'):
        origin = _vector(plane['origin'], f'{name}.plane.origin', unit=False)
        normal = _vector(plane['normal'], f'{name}.plane.normal')
    else:
        raise ProgramError('INVALID_ARGUMENT', f'{name}.plane is {{axis: X|Y|Z, offset_mm}} or {{origin, normal}}')
    polygon = spec['polygon']
    if not isinstance(polygon, list) or not 3 <= len(polygon) <= 2000:
        raise ProgramError('INVALID_ARGUMENT', f'{name}.polygon is a list of 3-2000 model points [x, y, z]')
    points = np.array([_vector(p, f'{name}.polygon[{i}]', unit=False) for i, p in enumerate(polygon)])
    seed = np.eye(3)[int(np.argmin(np.abs(normal)))]
    x_axis = np.cross(seed, normal)
    x_axis /= np.linalg.norm(x_axis)
    y_axis = np.cross(normal, x_axis)
    relative = points - origin
    uv = np.stack([relative @ x_axis, relative @ y_axis], axis=1)
    area = .5 * float(np.sum(uv[:, 0] * np.roll(uv[:, 1], -1) - np.roll(uv[:, 0], -1) * uv[:, 1]))
    if abs(area) < 1e-9:
        raise ProgramError('INVALID_ARGUMENT', f'{name}.polygon encloses no area in its plane')
    direction = None
    if spec.get('direction') is not None:
        direction = _vector(spec['direction'], f'{name}.direction')
        if abs(float(direction @ normal)) < .05:
            raise ProgramError('INVALID_ARGUMENT', f'{name}.direction lies in the outline plane: it must cross it')
    return {'frame': {'origin': origin, 'x_axis': x_axis, 'y_axis': y_axis, 'normal': normal},
            'polygons': [{'points': [tuple(p) for p in uv]}], 'direction': direction}


def outline_candidates(plan, samples, direction):
    """(indices of the sample points inside the outline seen along direction and in front of its plane, the feet of
    all points on the plane, their distances t from it along direction)."""
    from .shape_regions import inside, plane_coords
    samples = np.asarray(samples, float).reshape(-1, 3)
    if not len(samples):
        return np.zeros(0, int), samples, np.zeros(0)
    u, v, t = plane_coords(plan, samples, direction)
    within = inside(u, v, plan['polygons']) & (t > -HIT_TOLERANCE_MM)
    feet = samples - t[:, None] * np.asarray(direction, float)
    return np.nonzero(within)[0], feet, t


def first_seen(t, first_distances):
    """Which candidate points are the first surface met from their foot: the hit distance equals their own."""
    return np.array([d is not None and abs(float(d) - float(ti)) <= HIT_TOLERANCE_MM + 1e-6 * abs(float(ti))
                     for d, ti in zip(first_distances, t)], bool)


def normal_matches(normals, direction, tolerance_deg=DEFAULT_NORMAL_TOLERANCE_DEG):
    """Which unit normals lie within tolerance_deg of direction (None normals never match)."""
    limit = math.cos(math.radians(float(tolerance_deg))) - 1e-9
    want = np.asarray(direction, float)
    return [normal is not None and float(np.dot(normal, want)) >= limit for normal in normals]


def normal_share(normals, areas, direction, tolerance_deg=DEFAULT_NORMAL_TOLERANCE_DEG):
    """The share of the area (facets with unit normals and areas) whose normal lies within tolerance_deg of
    direction, or None without area."""
    normals = np.asarray(normals, float).reshape(-1, 3)
    areas = np.asarray(areas, float).reshape(-1)
    total = float(areas.sum())
    if not len(areas) or total <= 0:
        return None
    limit = math.cos(math.radians(float(tolerance_deg))) - 1e-9
    within = normals @ np.asarray(direction, float) >= limit
    return float(areas[within].sum()) / total


def box_meets(box, low_high, margin=1e-6):
    """Whether a body box (x0, y0, z0, x1, y1, z1 mm) meets the box [low, high] of a bbox selector."""
    low, high = low_high
    return all(box[i] <= high[i] + margin and box[i + 3] >= low[i] - margin for i in range(3))


def box_under_outline(box, plan, margin=1e-3):
    """Whether a body box (x0, y0, z0, x1, y1, z1 mm) reaches into the prism the rays of an inside_outline selector
    run in (outline_plan): its corners moved along the direction (the plane normal without one) onto the outline
    plane overlap the box of the polygon there. Conservative: a box near the polygon's corner counts too."""
    frame = plan['frame']
    origin, normal = np.asarray(frame['origin'], float), np.asarray(frame['normal'], float)
    direction = np.asarray(plan['direction'] if plan['direction'] is not None else normal, float)
    across = float(direction @ normal)
    corners = np.array([(x, y, z) for x in (box[0], box[3]) for y in (box[1], box[4]) for z in (box[2], box[5])],
                       float)
    feet = corners - (((corners - origin) @ normal) / across)[:, None] * direction
    u = (feet - origin) @ np.asarray(frame['x_axis'], float)
    v = (feet - origin) @ np.asarray(frame['y_axis'], float)
    points = np.array([point for polygon in plan['polygons'] for point in polygon['points']], float)
    return bool(u.min() <= points[:, 0].max() + margin and u.max() >= points[:, 0].min() - margin and
                v.min() <= points[:, 1].max() + margin and v.max() >= points[:, 1].min() - margin)


def outline_reach(rules, boxes, changed):
    """The bodies whose faces the kept inside_outline rules (without a body) decide again
    after a change. Such a rule colours what its rays see first, so a body a change added, changed, moved or removed
    under the outline can show or hide the faces of bodies the change did not touch (a block taken off a plate shows
    the plate's top). boxes {name: box mm} are the solid bodies now; changed lists the boxes (mm) the change touched:
    of the bodies added and changed after it and of those changed, moved and removed before it. A body whose box is
    unknown counts."""
    found = set()
    for rule in rules or []:
        if 'inside_outline' not in rule or 'body' in rule:
            continue
        plan = outline_plan(rule['inside_outline'])
        if not any(box is not None and box_under_outline(box, plan) for box in changed):
            continue
        found |= {name for name, box in boxes.items() if box is None or box_under_outline(box, plan)}
    return found


def changed_bodies(before, after, rules):
    """The solid bodies whose faces the kept rules paint again after a change, from the body
    states {name: (faces, box mm)} before and after it: those added or changed, and (p. 4) those under the outline of
    an inside_outline rule that a changed, moved or removed body reaches (outline_reach)."""
    before = before or {}
    touched = {name for name, state in after.items() if before.get(name) != state}
    changed = [after[name][1] for name in touched] + [state[1] for name, state in before.items()
                                                       if name in touched or name not in after]
    if not changed:
        return touched
    return touched | outline_reach(rules, {name: state[1] for name, state in after.items()}, changed)


def merge_rules(kept, new):
    """Rules kept in a part after adding new ones: a new rule with a label replaces the kept rule of that label,
    unlabeled rules are added; later rules win when both colour a face."""
    labels = {rule['label'] for rule in new if rule.get('label')}
    merged = [rule for rule in kept if not rule.get('label') or rule['label'] not in labels] + list(new)
    if len(merged) > MAX_RULES:
        raise ProgramError('INVALID_ARGUMENT', f'A part keeps at most {MAX_RULES} colour rules ({len(merged)} with these)')
    return merged


def encode_rules(rules):
    """(header text, [chunk texts]) of a rule list for the custom properties of the part."""
    raw = json.dumps(rules, separators=(',', ':'), ensure_ascii=True, sort_keys=True).encode()
    encoded = base64.b64encode(zlib.compress(raw)).decode()
    chunks = [encoded[i:i + CHUNK_CHARS] for i in range(0, len(encoded), CHUNK_CHARS)]
    if len(chunks) > MAX_CHUNKS:
        raise ProgramError('COLOUR_RULES_LIMIT', f'The colour rules exceed {MAX_CHUNKS} KB compressed')
    header = json.dumps({'version': 1, 'chunks': len(chunks), 'count': len(rules),
                         'sha256': hashlib.sha256(raw).hexdigest()})
    return header, chunks


def decode_rules(header, read_chunk):
    """The rule list behind a header; read_chunk(i) returns chunk i."""
    try:
        meta = json.loads(header)
        count = int(meta['chunks'])
        if meta.get('version') != 1 or not 1 <= count <= MAX_CHUNKS:
            raise ValueError('unsupported colour rule header')
        raw = zlib.decompress(base64.b64decode(''.join(read_chunk(i) for i in range(count))))
        if hashlib.sha256(raw).hexdigest() != meta['sha256']:
            raise ValueError('checksum mismatch')
        rules = json.loads(raw)
        if not isinstance(rules, list):
            raise ValueError('not a rule list')
        return rules
    except Exception as exc:
        raise ProgramError('COLOUR_RULES_INVALID', f'The colour rules kept in the part cannot be read: {exc}') from exc
