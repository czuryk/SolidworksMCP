"""Solid bodies before and after a change, compared: the guard of the build helpers and the geometry check of the tree
commands.

A body is its volume, face count and box. Measured on SW2026 SP2.1 (13.12.2026, probes in %TEMP%\\sw-mcp-f4f7):
- a sketch moved onto a plane 5 mm higher left the volume of its body at 15 600 mm3 and moved its box: the volume
  alone does not see a move;
- a body comes back under another name with the same geometry (its feature suppressed and unsuppressed: BlockA came
  back as BossA, then CutA): it is matched by its geometry (renamed), not reported removed and added;
- extrude_checked with merge and a scope body that the boss does not touch made a new body and answered ok; a scoped
  cut that split its body into two answered ok as well (both now fail the guard);
- noise: the car body agent took 2 mm3 of 766 000 (2.6e-6) for a change; the tolerance is 1e-5 of the volume.
"""

from __future__ import annotations

import math

from .com_utils import com_get
from .feature_health import native

VOLUME_TOLERANCE = 1e-5      # share of the volume
ABSOLUTE_MM3 = 1e-6
BOX_TOLERANCE_MM = 0.002     # boxes are read to 0.001 mm; a regenerated body moves its box by round-off
LISTED = 24


def read_states(automation, doc):
    """{body name: {volume_mm3, faces, box}} of the solid bodies of the part (three reads per body)."""
    states = {}
    for body in automation._get_solid_bodies(doc) or []:
        name = str(com_get(body, 'Name'))
        props = list(native(body, 'IBody2').GetMassProperties(1.0) or [])
        box = com_get(body, 'GetBodyBox', default=None)
        states[name] = {'volume_mm3': round(float(props[3]) * 1e9, 6) if len(props) > 3 else 0.0,
                        'faces': int(com_get(body, 'GetFaceCount', default=0) or 0),
                        'box': [round(float(v) * 1000., 4) for v in list(box)[:6]] if box else None}
    return states


def differences(a, b, tolerance=VOLUME_TOLERANCE):
    """What differs between two body states ({} when they are the same body): volume beyond tolerance of it, the face
    count, a box corner moved beyond BOX_TOLERANCE_MM (or tolerance of the box diagonal on a large body)."""
    found = {}
    va, vb = float(a.get('volume_mm3') or 0.), float(b.get('volume_mm3') or 0.)
    if abs(vb - va) > max(ABSOLUTE_MM3, tolerance * max(abs(va), abs(vb))):
        found['volume_mm3'] = [round(va, 4), round(vb, 4)]
    if a.get('faces') != b.get('faces'):
        found['faces'] = [a.get('faces'), b.get('faces')]
    box_a, box_b = a.get('box'), b.get('box')
    if box_a and box_b:
        diagonal = math.dist(box_a[:3], box_a[3:6])
        shift = max(abs(x - y) for x, y in zip(box_a, box_b))
        if shift > max(BOX_TOLERANCE_MM, tolerance * diagonal):
            found['box_shift_mm'] = round(shift, 4)
    return found


def compare(before, after, tolerance=VOLUME_TOLERANCE):
    """How the bodies changed: {unchanged, renamed [{from, to}], changed [{body, now?, volume_mm3, faces,
    box_shift_mm}], removed, added}. A body that left one name and kept its geometry under a new one was renamed;
    when exactly one name went and one came with another geometry, that body changed and was renamed (now)."""
    unchanged, changed, renamed = [], [], []
    lost = [name for name in before if name not in after]
    new = [name for name in after if name not in before]
    for name in before:
        if name in after:
            found = differences(before[name], after[name], tolerance)
            if found:
                changed.append({'body': name, **found})
            else:
                unchanged.append(name)
    for name in list(lost):
        matches = [other for other in new if not differences(before[name], after[other], tolerance)]
        if len(matches) == 1:
            renamed.append({'from': name, 'to': matches[0]})
            lost.remove(name)
            new.remove(matches[0])
    if len(lost) == 1 and len(new) == 1:
        changed.append({'body': lost[0], 'now': new[0], **differences(before[lost[0]], after[new[0]], tolerance)})
        lost, new = [], []
    return {'unchanged': unchanged, 'renamed': renamed, 'changed': changed, 'removed': lost, 'added': new}


def same_geometry(result):
    """Whether a comparison found every body as it was (renamed ones included)."""
    return not result['changed'] and not result['removed'] and not result['added']


def brief(result):
    """The comparison without the unchanged list (what an answer shows)."""
    return {key: value[:LISTED] for key, value in result.items() if key != 'unchanged' and value}


def guard_problems(before, after, scope=None, new_body=False, expected_bodies=None, tolerance=VOLUME_TOLERANCE):
    """F4: "bodies outside scope unchanged, no new bodies" as problems [{check, ...}] (empty when it holds).

    scope: the names of the bodies the change may change (None: any body); new_body: the change makes bodies of its
    own (an unmerged boss) and may change no existing body. expected_bodies: the caller gave the body count, which
    replaces "no new bodies"."""
    result = compare(before, after, tolerance)
    allowed = set() if new_body else (set(before) if scope is None else set(scope))
    touched = [item for item in result['changed'] if item['body'] not in allowed]
    gone = [name for name in result['removed'] if name not in allowed]
    problems = []
    if touched or gone:
        problems.append({'check': 'other_bodies', 'changed': touched[:LISTED], 'removed': gone[:LISTED],
                         **({'scope': sorted(allowed)[:LISTED]} if scope is not None and not new_body else {})})
    if expected_bodies is None and not new_body and len(after) > len(before):
        problems.append({'check': 'new_bodies', 'count': [len(before), len(after)],
                         'added': result['added'][:LISTED] or sorted(set(after) - set(before))[:LISTED]})
    return problems
