"""Discrete motion without SolidWorks: the placement of a component turned
about an axis or slid along it, and the sweep that measures a joint position by position and narrows the first
contact down by bisection. The measure is a function, so the same sweep runs on draft solids (manifold3d, analyze)
and on copies of the native bodies (create, edit, the script helper motion).

ArrayData layout (assembly_transforms): the rows of the 3 x 3 block are the images of the part axes, then the
translation in metres. A turn of theta degrees about the line through point (mm) along direction is right handed
(Rodrigues), x' = M x + (p - M p). Probed on SW2026 SP2.1 (12.12.2026, probe p32): such a transform applied to body
copies (IBody2.ApplyTransform) turns them about the axle axis; 24 positions of a subassembly of two bodies against
one body measured in 0.96 s.
"""

from __future__ import annotations

import math
import time

VOLUME_EPS_MM3 = 1e-6        # an intersection smaller than this is no overlap (Boolean noise)
SLACK_MM = 1e-3              # a clearance meets its minimum within this (body_relations.CLEARANCE_SLACK_MM)
TOUCH_MM = 1e-5              # faces this close touch (body_relations.CONTACT_MM)
BISECTIONS = 7               # a 15 degree step narrowed to 0.12 degrees
MAX_POSITIONS = 721


class MotionError(ValueError):
    def __init__(self, code, message, **details):
        super().__init__(message)
        self.code, self.details = code, details


def unit(vector):
    length = math.sqrt(sum(v * v for v in vector))
    if not math.isfinite(length) or length < 1e-12:
        raise MotionError('INVALID_JOINT', 'the joint axis has no direction')
    return [v / length for v in vector]


def turn_matrix(direction, degrees):
    """3 x 3 rotation (column convention) of a right-handed turn about a unit direction."""
    x, y, z = unit(direction)
    angle = math.radians(degrees)
    c, s = math.cos(angle), math.sin(angle)
    return [[c + x * x * (1 - c), x * y * (1 - c) - z * s, x * z * (1 - c) + y * s],
            [y * x * (1 - c) + z * s, c + y * y * (1 - c), y * z * (1 - c) - x * s],
            [z * x * (1 - c) - y * s, z * y * (1 - c) + x * s, c + z * z * (1 - c)]]


def motion_array(kind, point, direction, position, lead=0.):
    """16 numbers (ArrayData) of a joint position: a turn of position degrees about the line through point (mm)
    along direction, a slide of position mm along direction, or a screw: a turn of
    position degrees that rises lead mm along direction every full turn."""
    if kind == 'screw':
        return compose(motion_array('slide', point, direction, lead * position / 360.),
                       motion_array('turn', point, direction, position))
    if kind == 'slide':
        d = unit(direction)
        return [1., 0., 0., 0., 1., 0., 0., 0., 1.] + [v * position / 1000. for v in d] + [1., 0., 0., 0.]
    m = turn_matrix(direction, position)
    p = [v / 1000. for v in point]
    t = [p[i] - sum(m[i][k] * p[k] for k in range(3)) for i in range(3)]
    rows = [[m[j][i] for j in range(3)] for i in range(3)]
    return [v for row in rows for v in row] + t + [1., 0., 0., 0.]


def compose(outer, inner):
    """ArrayData of applying inner, then outer (both in assembly coordinates)."""
    a, b = [float(v) for v in outer], [float(v) for v in inner]
    ma = [[a[j * 3 + i] for j in range(3)] for i in range(3)]       # column convention from the rows
    mb = [[b[j * 3 + i] for j in range(3)] for i in range(3)]
    m = [[sum(ma[i][k] * mb[k][j] for k in range(3)) for j in range(3)] for i in range(3)]
    t = [sum(ma[i][k] * b[9 + k] for k in range(3)) + a[9 + i] for i in range(3)]
    rows = [[m[j][i] for j in range(3)] for i in range(3)]
    return [v for row in rows for v in row] + t + [1., 0., 0., 0.]


def affine(array):
    """3 x 4 matrix (column convention, mm) of an ArrayData placement, for manifold3d transform."""
    a = [float(v) for v in array]
    return [[a[0 + i], a[3 + i], a[6 + i], a[9 + i] * 1000.] for i in range(3)]


def positions_of(angles=None, travel=None):
    """('turn', [degrees]) or ('slide', [mm]) of a motion check: one of angles (a range or a list of degrees) or
    travel (mm along the axis), at most MAX_POSITIONS."""
    if (angles is None) == (travel is None):
        raise MotionError('INVALID_CHECK', 'motion takes angles=[degrees] (a turn) or travel=[mm] (a slide)')
    values = angles if angles is not None else travel
    try:
        values = [float(v) for v in list(values)]
    except (TypeError, ValueError):
        raise MotionError('INVALID_CHECK', 'angles and travel are lists of numbers (range works)') from None
    if not values or len(values) > MAX_POSITIONS or any(not math.isfinite(v) or isinstance(v, bool) for v in values):
        raise MotionError('INVALID_CHECK', f'1 to {MAX_POSITIONS} finite positions')
    return ('turn' if angles is not None else 'slide'), values


def contact(found, min_clearance, touch_ok=False):
    """Whether a measured position touches: an overlap, faces that touch (a moving part that rubs is no free
    motion; touch_ok: it may, as a lid pushed into its box does), or a clearance below the minimum (within SLACK_MM)."""
    if (found.get('overlap_mm3') or 0.) > VOLUME_EPS_MM3:
        return True
    clearance = found.get('clearance_mm')
    return clearance is not None and ((clearance <= TOUCH_MM and not touch_ok) or
                                      clearance + SLACK_MM < min_clearance)


def sweep(positions, measure, min_clearance=0., bisections=BISECTIONS, progress=None, deadline=None,
          start_check=False, stop=None, touch_ok=False):
    """Measure every position (measure(position) -> {overlap_mm3, clearance_mm, pairs, nearest {a, b}: the pair of
    the least clearance}); the first position that touches is narrowed down by bisection against the position before
    it. Answers {passed, margin_mm (the least clearance before the first contact), closest {position, clearance_mm,
    a, b} (where that clearance is), first_contact {position, between, pairs} or None, contacts {count, runs
    [[from, to]] (positions in a row that touch), pairs (the largest overlap, else the least clearance, of each)} or
    None, positions [{position, clearance_mm (0 where the bodies overlap), overlap_mm3, pairs}]}.

    progress(done, total) after every position; deadline (time.monotonic())
    stops the sweep before a position it has not reached: partial true, not_measured {count, from, to}, passed false.
    start_check: the pose as built (position 0) is measured first, and bodies that overlap there abort the sweep
    (aborted: start_in_contact): a broken pose had every position of a flipper in contact for 546 s.
    stop() -> a reason (BUDGET, CANCELLED) or None is asked before every position in place of deadline.

    A pair that could not be measured ({a, b, unknown: true, errors} among the pairs of a position) is in unknown
    with its position (one that repeats once, with their runs), and the sweep is not passed (reason UNMEASURED): the
    numbers beside it stand for the other pairs.
    A clearance of null says that there was nothing to measure (margin_reason NOTHING_TO_MEASURE).
    """
    positions = [float(position) for position in positions]
    if start_check:
        found = measure(0.)
        overlap = found.get('overlap_mm3') or 0.
        if overlap > VOLUME_EPS_MM3:
            row = {'position': 0., 'clearance_mm': 0., 'overlap_mm3': _round(overlap),
                   **({'pairs': found['pairs']} if found.get('pairs') else {})}
            return {'passed': False, 'margin_mm': None, 'closest': None,
                    'first_contact': {'position': 0., 'pairs': found.get('pairs') or []},
                    'contacts': _contacts([row], [0]), 'aborted': 'start_in_contact',
                    'not_measured': span(positions) if positions else None, 'positions': [row]}
    rows, touched, first, previous, margin, closest = [], [], None, None, None, None
    stopped, reason = None, None
    for index, position in enumerate(positions):
        reason = stop() if stop is not None else (
            'BUDGET' if deadline is not None and time.monotonic() > deadline else None)
        if reason:
            stopped = positions[index:]
            break
        found = measure(position)
        if progress is not None:
            progress(index + 1, len(positions))
        overlap = found.get('overlap_mm3') or 0.
        # Overlapping bodies have no clearance: the gap of the other pairs is not the clearance of the position.
        clearance = 0. if overlap > VOLUME_EPS_MM3 else found.get('clearance_mm')
        row = {'position': round(position, 6), 'clearance_mm': _round(clearance), 'overlap_mm3': _round(overlap)}
        if found.get('pairs'):
            row['pairs'] = found['pairs']
        rows.append(row)
        touching = contact(found, min_clearance, touch_ok)
        if touching:
            touched.append(len(rows) - 1)
        if touching and first is None:
            first = {'position': round(position, 6), 'pairs': found.get('pairs') or []}
            if previous is not None:
                low, high, best = previous, position, found
                for _ in range(bisections):
                    middle = (low + high) / 2.
                    trial = measure(middle)
                    if contact(trial, min_clearance, touch_ok):
                        high, best = middle, trial
                    else:
                        low = middle
                first = {'position': round(high, 6), 'between': [round(low, 6), round(high, 6)],
                         'pairs': best.get('pairs') or []}
        if first is None and clearance is not None and (margin is None or clearance < margin):
            margin = clearance
            closest = {'position': row['position'], 'clearance_mm': _round(clearance),
                       **{key: value for key, value in (found.get('nearest') or {}).items() if key in ('a', 'b')}}
        previous = position
    unknown = _unmeasured(rows)
    answer = {'passed': first is None and not stopped and not unknown, 'margin_mm': _round(margin), 'closest': closest,
              'first_contact': first, 'contacts': _contacts(rows, touched) if touched else None}
    if margin is None and first is None and rows and not unknown:
        answer['margin_reason'] = 'NOTHING_TO_MEASURE'
    if unknown:
        answer.update(unknown=unknown[:24], unknown_count=sum(entry.get('positions', 1) for entry in unknown),
                      reason='UNMEASURED')
        if any(entry.get('method') == 'mesh' and entry.get('positions') == len(rows) for entry in unknown):
            answer['unknown_note'] = RESTING
    if stopped:
        answer.update(partial=True, not_measured=span(stopped), reason=reason)
    return {**answer, 'positions': rows}


RESTING = ('a pair that is unknown at every position lies on an open mesh: when it rests there, leave it out with '
           'ignore=[[a, b]]')


def _unmeasured(rows):
    """The pairs that could not be measured, each once: {position (the first), a, b, errors, method}, and of several
    positions their number and runs [[from, to]]."""
    found = {}
    for index, row in enumerate(rows):
        for pair in row.get('pairs') or []:
            if pair.get('unknown'):
                key = (pair['a'], pair['b'], tuple(pair.get('errors') or ()))
                found.setdefault(key, (pair, []))[1].append(index)
    return [{'position': rows[at[0]]['position'],
             **{key: pair[key] for key in ('a', 'b', 'errors', 'method') if key in pair},
             **({'positions': len(at), 'runs': _runs(rows, at)} if len(at) > 1 else {})} for pair, at in found.values()]


def _runs(rows, indices):
    """[[from, to]] of positions one after the other among the rows of indices."""
    runs = []
    for index in indices:
        if runs and runs[-1][2] == index - 1:
            runs[-1][1:] = [rows[index]['position'], index]
        else:
            runs.append([rows[index]['position'], rows[index]['position'], index])
    return [run[:2] for run in runs]


def _contacts(rows, touched):
    """{count, runs [[from, to]], pairs} of the rows (indices) that touch: a run is positions that touch one after
    the other; each pair answers its largest overlap, or its least clearance where it never overlaps."""
    worst = {}
    for index in touched:
        for pair in rows[index].get('pairs') or []:
            if pair.get('unknown') and pair.get('overlap_mm3') is None and pair.get('clearance_mm') is None:
                continue                    # a pair that could not be measured is in unknown
            entry = worst.setdefault((pair['a'], pair['b']), {'a': pair['a'], 'b': pair['b']})
            if pair.get('overlap_mm3') is not None:
                entry.pop('clearance_mm', None)
                entry['overlap_mm3'] = max(entry.get('overlap_mm3', 0.), pair['overlap_mm3'])
            elif pair.get('clearance_mm') is not None and 'overlap_mm3' not in entry:
                entry['clearance_mm'] = min(entry.get('clearance_mm', math.inf), pair['clearance_mm'])
    return {'count': len(touched), 'runs': _runs(rows, touched), 'pairs': list(worst.values())}


def span(positions):
    """{count, from, to, step (when even)} of the positions of a motion check."""
    values = [round(float(v), 6) for v in positions]
    answer = {'count': len(values), 'from': values[0], 'to': values[-1]}
    steps = {round(b - a, 6) for a, b in zip(values, values[1:])}
    if len(steps) == 1:
        answer['step'] = steps.pop()
    return answer


def check_answer(check, found):
    """A motion check as a program answers it (analyze, create, edit): the check with the summary of the sweep and
    its positions as a span; the row of every position is left to the script helper motion."""
    return {**check, **{key: value for key, value in found.items() if key != 'positions'},
            'positions': span(check['positions'])}


def _round(value):
    return None if value is None else round(float(value), 6)
