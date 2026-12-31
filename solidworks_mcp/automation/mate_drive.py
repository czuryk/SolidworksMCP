"""A mechanism driven by one of its mates.

A tower that folds on a double lever is a closed chain with one drive: no joint of a program describes it, the solver
does. The dimension of a distance or an angle mate (a limit mate too) is set step by step, SolidWorks solves the chain, and
where every component stands is read at each step. The positions are then measured on copies like any other motion
(pose_checks.sweep_solids), and the mate goes back to the value it had.

Probed on SW2026 SP2.1 (27.12.2026, a four-bar linkage of four parts): IMate2.DisplayDimension2(0) -> IDimension
D1@<mate>; SetSystemValue3(value, 1, None) with EditRebuild3 takes 0.22 s a step and goes to both ends of the range of a
limit mate; at the very end of a range computed elsewhere it was refused for a difference of 1e-9 rad (the tower of a
model), so a value is kept EDGE inside. The document counts as changed afterwards (GetSaveFlag).

A chain may jump to its other branch: two bars in a line can fold either way. A step that moves a component much farther
than the steps around it is taken again in halves from where the chain stood; a jump stays as large however small the step
is (branch_jump).
"""

from __future__ import annotations

import math
import statistics

from ..shape_program import ProgramError
from .motion_rules import MotionError

EDGE = 1e-9                     # rad or m: how far inside its range a limit mate is driven
STEP = {'angle': 2., 'distance': 2.}
MAX_STEPS = 720
JUMP_RATIO, JUMP_MM = 4., 1.    # a step this many times the usual one, and at least this far, is looked at again
HALVINGS = 5
REACH_MM = 100.                 # the arm a turn is weighed by
SAME_MOTION_MM = .02            # two components that stay this near to one motion move as one body
RATIO_SLACK = .01               # a gear whose measured ratio is this far off (a share) does not do what it says


def native_value(mate, value):
    """The dimension of a mate of the program at value: a hinge_angle is driven by its signed angle, whatever plane its
    limit mate measures (assembly_program.resolve_hinges); a distance to the other side of a plane is negative in the
    program and positive in SolidWorks."""
    resolved = mate.get('resolved_hinge')
    if not resolved:
        return abs(float(value))
    return abs((float(value) + float(resolved['offset_deg']) + 180.) % 360. - 180.)


def drive_range(mate):
    """(low, high) of the values a mate of the program can be driven to."""
    if mate.get('hinge'):
        return float(mate['hinge']['min']), float(mate['hinge']['max'])
    low, high = mate.get('min'), mate.get('max')
    if low is None or high is None:
        low, high = (0., 180.) if mate['kind'] == 'angle' else (0., math.inf)
    return (-float(high), -float(low)) if float(mate.get('value') or 0.) < 0 else (float(low), float(high))


def drive_steps(start, values, step):
    """The values to go through: from start to every one of values, at most step apart; with the indices of values."""
    path, marks, now = [], [], float(start)
    for value in values:
        count = max(1, math.ceil(abs(value - now) / step - 1e-9))
        path += [now + (value - now) * part / count for part in range(1, count + 1)]
        marks.append(len(path) - 1)
        now = float(value)
    if len(path) > MAX_STEPS:
        raise MotionError('PATH_TOO_LONG', f'{len(path)} steps, at most {MAX_STEPS}: take a larger step', steps=len(path))
    return path, marks


def moved_mm(before, after, reach=REACH_MM):
    """How far a component went between two placements (ArrayData): its origin, or a point reach mm from it (a turned
    link moves its far end while its origin stands still)."""
    shift = math.dist(before[9:12], after[9:12]) * 1000.
    turn = max(math.dist(before[3 * i:3 * i + 3], after[3 * i:3 * i + 3]) for i in range(3)) * reach
    return max(shift, turn)


def farthest(before, after):
    """(mm, component) of the component that went farthest."""
    return max(((moved_mm(before[name], after[name]), name) for name in before), default=(0., None))


def drive(solver, values, step, stop=None, progress=None):
    """Go through values with solver and read every solved position.

    solver.value (where it stands), solver.go(value) -> an error or None, solver.places() -> {component: ArrayData},
    solver.put(places, value) puts the components back to an earlier position. Answers {'path': [{value, places}],
    'marks': [index of every asked value], 'jump': {value, between, component, moved_mm, usual_mm} or None, 'failed':
    {value, error} or None, 'stopped': reason or None}; the first of path is where the mechanism stood."""
    path, marks = drive_steps(solver.value, values, step)
    rows = [{'value': solver.value, 'places': solver.places()}]
    rates, answer = [], {'path': rows, 'marks': [], 'jump': None, 'failed': None, 'stopped': None}
    wanted = {index: mark for mark, index in enumerate(marks)}
    for index, value in enumerate(path):
        reason = stop() if stop is not None else None
        if reason:
            answer['stopped'] = reason
            break
        before = rows[-1]
        error = solver.go(value)
        if error:
            answer['failed'] = {'value': round(value, 6), 'error': error}
            break
        now = solver.places()
        far, name = farthest(before['places'], now)
        size = abs(value - before['value'])
        rate = far / size if size > 1e-12 else 0.
        usual = statistics.median(rates[-5:]) if rates else None
        # The first step has nothing to be compared with: it is halved when it is large by itself.
        odd = far > JUMP_MM and size > 1e-9 and (rate > JUMP_RATIO * usual if usual is not None else far > 20. * size)
        if odd:
            jump = _halved(solver, before, value, far, name)
            if jump is not None:
                usual_mm = None if usual is None else round(usual * size, 3)
                answer['jump'] = {**jump, 'moved_mm': round(far, 3), **({'usual_mm': usual_mm} if usual_mm else {})}
                break
            now = solver.places()
        rates.append(rate)
        rows.append({'value': value, 'places': now})
        if index in wanted:
            answer['marks'].append(len(rows) - 1)
        if progress is not None:
            progress(index + 1, len(path))
    return answer


def _halved(solver, before, value, far, name):
    """None when the way from before to value is smooth in smaller steps (the solver then stands at value), else where
    the chain jumps: {'value', 'between', 'component'}."""
    solver.put(before['places'], before['value'])
    low, places = before['value'], before['places']
    if farthest(solver.places(), places)[0] > .1 * far:
        return {'value': round(value, 6), 'between': [round(low, 6), round(value, 6)], 'component': name}
    size = value - low
    for _ in range(HALVINGS):
        size /= 2.
        while abs(value - low) > 1e-12:
            target = low + size if abs(value - low) > abs(size) * 1.0001 else value
            if solver.go(target):
                return {'value': round(target, 6), 'between': [round(low, 6), round(target, 6)], 'component': name}
            now = solver.places()
            went, which = farthest(places, now)
            if went > .6 * far:
                break                       # as far as in the whole step: halve once more from here
            low, places = target, now
        else:
            return None
        solver.put(places, low)
    return {'value': round(low + size, 6), 'between': [round(low, 6), round(low + size, 6)], 'component': which}


def interpolated(path):
    """(places_at(position), value_at(position)) of solved positions: 2.5 is half way between the third and the fourth
    (a turn about the one axis that joins them)."""
    from .motion_rules import turn_matrix
    from .assembly_transforms import multiply, transpose
    from .pose_checks import between

    def places_at(position):
        leg = min(int(position), len(path) - 1)
        share = position - leg
        if share <= 0. or leg + 1 >= len(path):
            return path[leg]['places']
        first, second = path[leg]['places'], path[leg + 1]['places']
        found = {}
        for name, start in first.items():
            m = transpose([list(start[0:3]), list(start[3:6]), list(start[6:9])])
            axis, angle = between(m, transpose([list(second[name][k:k + 3]) for k in (0, 3, 6)]))
            turned = multiply(turn_matrix(axis, share * angle), m)
            at = [a + share * (b - a) for a, b in zip(start[9:12], second[name][9:12])]
            found[name] = [v for row in transpose(turned) for v in row] + at + [1., 0., 0., 0.]
        return found

    def value_at(position):
        leg = min(int(position), len(path) - 1)
        share = position - leg
        value = path[leg]['value']
        return value if share <= 0. or leg + 1 >= len(path) else value + share * (path[leg + 1]['value'] - value)
    return places_at, value_at


def groups(path, tolerance_mm=SAME_MOTION_MM):
    """{component: how it moves}: the empty set for one that stands still, one number for all that move as one body
    (their pairs never meet on the way)."""
    from .motion_rules import compose
    from .pose_checks import inverse
    still = [1., 0., 0., 0., 1., 0., 0., 0., 1., 0., 0., 0.]
    bodies, found = [], {}
    for name, first in path[0]['places'].items():
        away = inverse(first)
        ways = [compose(row['places'][name], away) for row in path]
        # How far apart two motions take a point REACH_MM from the origin of the assembly.
        apart = lambda others: max(max(math.dist(a[9:12], b[9:12]) * 1000., REACH_MM * max(
            math.dist(a[k:k + 3], b[k:k + 3]) for k in (0, 3, 6))) for a, b in zip(ways, others))
        if apart([still] * len(path)) <= tolerance_mm:
            found[name] = frozenset()
            continue
        number = next((index for index, others in enumerate(bodies) if apart(others) <= tolerance_mm), None)
        if number is None:
            number = len(bodies)
            bodies.append(ways)
        found[name] = frozenset((number,))
    return found


# ---------------------------------------------------------------------------------------------
# SolidWorks
# ---------------------------------------------------------------------------------------------

class MateSolver:
    """The dimension of one distance or angle mate of the open assembly."""

    def __init__(self, automation, doc, name, program_mate=None):
        from .assembly_mates import _as, mate_record
        from .assembly_reading import components as tree_components
        from .com_utils import com_get, typed
        self.automation, self.doc, self.name = automation, doc, name
        self.model = typed(doc, 'IModelDoc2') or doc
        found = (typed(doc, 'IAssemblyDoc') or doc).FeatureByName(name)
        if found is None:
            raise MotionError('MATE_NOT_FOUND', f'The assembly has no mate named {name!r}', mate=name)
        self.feature = typed(found, 'IFeature') or found
        record = mate_record(doc, name)
        self.kind = record.get('kind')
        if self.kind not in STEP:
            raise MotionError('MATE_HAS_NO_VALUE', f'{name!r} is a {self.kind} mate: a mechanism is driven by a distance or an '
                              'angle mate (asm.mate.distance, angle or hinge_angle with min and max)', mate=name)
        mate = _as(com_get(self.feature, 'GetSpecificFeature2'), 'IMate2')
        shown = _as(mate.DisplayDimension2(0), 'IDisplayDimension')
        self.dimension = _as(shown.GetDimension2(0), 'IDimension')
        self.limits = record.get('limits_deg') or record.get('limits_mm')
        self.program_mate = program_mate or {}
        self.factor = math.pi / 180. if self.kind == 'angle' else 1e-3
        self.items = {str(com_get(item, 'Name2')): item for item in tree_components(automation, doc)}
        self.first = self._read()
        self.value = self._program_value(self.first)
        self.start = self.places()
        self.saved = not bool(self.model.GetSaveFlag())

    def _read(self):
        value = self.dimension.GetSystemValue3(1, None)
        return float(value[0] if isinstance(value, (tuple, list)) else value) / self.factor

    def _program_value(self, native):
        """The value of the program for a native one: of a hinge the signed angle nearest to its own value."""
        resolved = self.program_mate.get('resolved_hinge')
        if not resolved:
            return -native if float(self.program_mate.get('value') or 0.) < 0 else native
        offset = float(resolved['offset_deg'])
        wanted = float((self.program_mate.get('hinge') or {}).get('value') or 0.)
        found = [(sign * native - offset + 180.) % 360. - 180. for sign in (1., -1.)]
        low, high = resolved.get('signed') or [-180., 180.]
        inside = [value for value in found if low - 1e-6 <= value <= high + 1e-6] or found
        return min(inside, key=lambda value: abs(value - wanted))

    def places(self):
        from .assembly_reading import transform_array
        return {name: [float(v) for v in transform_array(item)] for name, item in self.items.items()}

    def go(self, value):
        """Set the dimension and solve; the error, or None."""
        from .assembly_mates import _code, _error_name
        native = native_value(self.program_mate, value) * self.factor
        if self.limits:
            low, high = (limit * self.factor for limit in self.limits)
            if native < low - 1e-6 or native > high + 1e-6:
                raise MotionError('OUT_OF_RANGE', f'{value:g} is outside of the range of the mate {self.name!r}',
                                  mate=self.name, limits=self.program_mate.get('resolved_hinge', {}).get('signed') or
                                  self.limits)
            native = min(max(native, low + EDGE), high - EDGE)
        answer = self.dimension.SetSystemValue3(native, 1, None)
        if answer not in (0, None, True):
            return f'SetSystemValue3 answered {answer}'
        self.model.EditRebuild3()
        self.value = float(value)
        if abs(self._read() * self.factor - native) > 1e-7:
            return 'the dimension did not take the value'
        code, warning = _code(self.feature)
        return None if not code or warning else f'mate error {code} ({_error_name(code)})'

    def put(self, places, value):
        """Back to an earlier position: the dimension, then the components where they stood."""
        from .com_utils import array_r8, com_get, typed
        self.go(value)
        raw = com_get(self.automation.app, 'GetMathUtility')
        utility = typed(raw, 'IMathUtility') or raw
        for _ in range(2):
            for name, item in self.items.items():
                if moved_mm(self.places()[name], places[name]) > 1e-4:
                    item.Transform2 = utility.CreateTransform(array_r8(places[name]))
            self.model.EditRebuild3()

    def back(self):
        """The mate as it was; [components that did not come back]. An assembly that had no unsaved changes is saved
        again, so a check leaves nothing to save behind."""
        self.put(self.start, self._program_value(self.first))
        now = self.places()
        left = [name for name in now if moved_mm(now[name], self.start[name]) > .01]
        if self.saved and not left:
            from .document_refresh import save_again
            save_again(self.automation, self.doc, str(self.model.GetPathName() or ''))
        return left


def drive_mate(automation, doc, name, values, step=None, program_mate=None, keep=False, stop=None, progress=None,
               each=None):
    """Drive the open assembly by a mate through values and back again (keep: stay at the last one). each(index, value)
    is called at every asked value while the assembly stands there. Answers the drive (see drive) with the solver."""
    solver = MateSolver(automation, doc, name, program_mate)
    step = STEP[solver.kind] if step is None else float(step)
    marks = []

    def told(done, total):
        if progress is not None:
            progress(done, total)
    try:
        if each is None:
            found = drive(solver, values, step, stop=stop, progress=told)
        else:
            found = None
            for index, value in enumerate(values):
                leg = drive(solver, [value], step, stop=stop, progress=told)
                offset = 0 if found is None else len(found['path']) - 1
                found = leg if found is None else {**leg, 'path': found['path'] + leg['path'][1:]}
                marks += [offset + mark for mark in leg['marks']]
                found['marks'] = list(marks)
                if leg['jump'] or leg['failed'] or leg['stopped']:
                    break
                each(index, value)
    finally:
        left = [] if keep else solver.back()
    return {**found, 'left': left, 'kind': solver.kind, 'solver': solver}


def mate_motion(automation, doc, program, names, check, parts, stop=None, progress=None):
    """asm.check.motion(mate=..., values=[...]): the solved positions of a mechanism measured on copies of its bodies."""
    from .com_utils import read_scope
    from .motion_rules import compose
    from .pose_checks import inverse, sweep_solids
    mate = next((item for item in program.get('mates') or [] if item['name'] == check['mate']), {})
    called = {native: name for name, native in names.items()}
    exclude = set(check.get('exclude') or ())
    start = dict(parts.where)
    try:
        solids = parts.solids(set(parts.native) - exclude)
        gears = gear_lines(program, parts)
        weights = component_weights(parts) if check.get('gravity') else None
        driven = drive_mate(automation, doc, check['mate'], check['values'], check.get('step'), mate, stop=stop,
                            progress=progress)
    except MotionError as exc:
        return {**check, 'passed': False, 'reason': exc.code, 'message': str(exc), **exc.details}
    path = [{'value': row['value'], 'places': {called.get(name, name): place for name, place in row['places'].items()}}
            for row in driven['path']]
    with read_scope(automation):
        away = {name: inverse(place) for name, place in start.items()}
        places_at, value_at = interpolated(path)
        kinds = groups(path)
        deltas_at = lambda position: {name: compose(place, away[name]) for name, place in places_at(position).items()
                                      if kinds.get(name) and name in away}
        found = sweep_solids(solids, [float(index) for index in range(len(path))], deltas_at,
                             lambda name: kinds.get(name, frozenset()), check['min_clearance_mm'], check['ignore'],
                             stop=stop, facts_at=lambda position: {'value': round(value_at(position), 4)},
                             confirm=parts.exact(deltas_at))
    found.pop('positions')
    moving = sorted(name for name, kind in kinds.items() if kind)
    answer = {**check, **found, 'moving': moving, 'positions': len(path), 'drive': drive_facts(path, moving),
              'method': 'SolidWorks solves the mechanism for every value of the mate; the solved positions are measured on '
                        'copies of the bodies, and the mate goes back to its value'}
    if driven['left']:
        answer['not_put_back'] = [called.get(name, name) for name in driven['left']]
    if weights is not None:
        answer['drive'].update(drive_load(path, weights, check['gravity'], driven['kind']))
    turning = gear_ratios(path, gears)
    if turning:
        answer['gears'] = turning
    if any(item['holds'] is False for item in turning):
        answer.update(passed=False, reason='GEAR_DOES_NOTHING')
    if driven['jump']:
        jump = {**driven['jump'], 'component': called.get(driven['jump']['component'], driven['jump']['component'])}
        answer.update(passed=False, reason='BRANCH_JUMP', branch_jump=jump)
    if driven['failed']:
        answer.update(passed=False, reason='MATE_NOT_SOLVED', not_solved=driven['failed'])
    if driven['stopped']:
        answer.update(passed=False, partial=True, reason=driven['stopped'])
    if not moving and not driven['jump'] and not driven['failed'] and not driven['stopped']:
        answer.update(passed=False, reason='NOTHING_MOVES')
    if parts.without:
        answer.update(passed=False, reason='UNMEASURED', unmeasured=[
            {'component': name, 'reason': 'no_bodies'} for name in parts.without[:32]])
    return answer


# ---------------------------------------------------------------------------------------------
# What a solved path says
# ---------------------------------------------------------------------------------------------

def drive_facts(path, moving):
    """The range the mechanism went through and how fast its components go at most (mm per unit of the drive): near a dead
    point the chain runs far for a small step of the drive."""
    fastest = (0., None, None)
    for first, second in zip(path, path[1:]):
        size = abs(second['value'] - first['value'])
        for name in moving:
            rate = moved_mm(first['places'][name], second['places'][name]) / size if size > 1e-9 else 0.
            if rate > fastest[0]:
                fastest = (rate, name, second['value'])
    values = [row['value'] for row in path]
    return {'from': round(min(values), 4), 'to': round(max(values), 4), 'solved': len(path),
            **({'fastest': {'component': fastest[1], 'at': round(fastest[2], 4), 'mm_per_unit': round(fastest[0], 3)}}
               if fastest[1] else {})}


def _signed_turn(first, second, axis):
    """Degrees of the turn of a component about axis between two placements."""
    from .assembly_transforms import transpose
    from .pose_checks import between
    columns = lambda array: transpose([list(array[k:k + 3]) for k in (0, 3, 6)])
    about, angle = between(columns(first), columns(second))
    return angle * sum(a * b for a, b in zip(about, axis))


def _line_turn(first, second, axis):
    """Degrees between two vectors seen along axis."""
    cross = [first[1] * second[2] - first[2] * second[1], first[2] * second[0] - first[0] * second[2],
             first[0] * second[1] - first[1] * second[0]]
    return math.degrees(math.atan2(sum(a * b for a, b in zip(cross, axis)), sum(a * b for a, b in zip(first, second))))


def gear_ratios(path, gears):
    """[{mate, ratio, measured, holds}] of the gear mates over a solved path. SolidWorks counts the turns from the line
    between the two axes, so a mate of two links that turn about the ends of that very line does nothing and reports no
    error; holds None: the sides do not turn enough here to tell."""
    from .assembly_transforms import apply
    from .mate_rules import turn
    rows = []
    for gear in gears:
        turns = [0., 0.]
        for first, second in zip(path, path[1:]):
            lines = []
            for row in (first, second):
                ends = [apply(row['places'][side['component']], side['point']) for side in (gear['a'], gear['b'])]
                axis = turn(row['places'][gear['a']['component']], gear['a']['direction'])
                line = [b - a for a, b in zip(*ends)]
                along = sum(a * b for a, b in zip(line, axis))
                lines.append((axis, [a - along * b for a, b in zip(line, axis)]))
            axis = lines[0][0]
            carried = _line_turn(lines[0][1], lines[1][1], axis) if math.hypot(*lines[0][1]) > 1e-6 else 0.
            for index, side in enumerate((gear['a'], gear['b'])):
                turns[index] += _signed_turn(first['places'][side['component']], second['places'][side['component']],
                                             axis) - carried
        wanted = gear['ratio'] * (1. if gear['reverse'] else -1.)
        enough = max(abs(turns[0]), abs(turns[1])) > .5
        measured = turns[1] / turns[0] if abs(turns[0]) > 1e-3 else None
        holds = None if not enough else measured is not None and abs(measured - wanted) <= RATIO_SLACK * abs(wanted)
        rows.append({'mate': gear['name'], 'ratio': round(wanted, 6), 'turned_deg': [round(value, 3) for value in turns],
                     **({'measured': round(measured, 6)} if measured is not None else {}), 'holds': holds})
    return rows


def gear_lines(program, parts):
    """[{name, ratio, reverse, a, b: {component, point (part mm), direction}}] of the gear mates of the program."""
    from .assembly_mates import part_geometry
    found = []
    for mate in program.get('mates') or []:
        if mate['kind'] != 'gear':
            continue
        sides = {}
        for key in ('a', 'b'):
            side = mate[key]
            feature = side['name'] + '_Axis' if side['entity'] == 'port' else side['name']
            line = part_geometry(parts.native[side['component']], 'axis', feature)
            if line is None:
                raise MotionError('ENTITY_NOT_FOUND', f"{side['component']} has no {side['entity']} {side['name']!r}")
            sides[key] = {'component': side['component'], 'point': line['point'], 'direction': line['direction']}
        found.append({'name': mate['name'], 'ratio': mate['value'], 'reverse': bool(mate.get('reverse')), **sides})
    return found


def component_weights(parts):
    """{component: (kg, centre in mm of its own file)} of the components with bodies."""
    from .com_utils import com_get, typed
    found = {}
    for name, item in parts.native.items():
        try:
            model = com_get(item, 'GetModelDoc2', default=None)
            mass = typed(com_get(com_get(model, 'Extension'), 'CreateMassProperty2'), 'IMassProperty2')
            kg = float(com_get(mass, 'Mass'))
            if kg > 0:
                found[name] = (kg, [float(v) * 1000. for v in list(com_get(mass, 'CenterOfMass'))])
        except Exception:
            continue
    return found


GRAVITY = 9.80665


def drive_load(path, weights, gravity, kind):
    """{torque_nmm | force_n: [[value, what the drive must give]], dead_points}: the slope of the potential energy of the
    components over the drive (virtual work, no friction). Where it changes its sign the mechanism goes over a dead
    point: it falls on by itself."""
    from .assembly_transforms import apply
    if len(path) < 3 or not weights:
        return {}
    down = [v / math.sqrt(sum(g * g for g in gravity)) for v in gravity]
    energy = [-sum(kg * GRAVITY * sum(d * c for d, c in zip(down, apply(row['places'][name], centre)))
                   for name, (kg, centre) in weights.items() if name in row['places']) for row in path]    # N mm
    unit = math.pi / 180. if kind == 'angle' else 1.
    slopes = []
    for (first, e1), (second, e2) in zip(zip(path, energy), zip(path[1:], energy[1:])):
        size = second['value'] - first['value']
        if abs(size) > 1e-9:
            slopes.append((round((first['value'] + second['value']) / 2., 4), (e2 - e1) / (size * unit)))
    if not slopes:
        return {}
    dead = []
    for (at, load), (then, after) in zip(slopes, slopes[1:]):
        if load * after < 0:
            dead.append(round(at + (then - at) * load / (load - after), 3))
    largest = max(slopes, key=lambda item: abs(item[1]))
    shown = slopes[::max(1, math.ceil(len(slopes) / 24))]
    name = 'torque_nmm' if kind == 'angle' else 'force_n'
    return {name: [[at, round(load, 3)] for at, load in shown], f'largest_{name}': {'at': largest[0], 'value': round(
        largest[1], 3)}, **({'dead_points': dead} if dead else {})}


# ---------------------------------------------------------------------------------------------
# Statement
# ---------------------------------------------------------------------------------------------

def motion_record(checks, mate, values, step, min_clearance, ignore, exclude, gravity=None):
    """The record of asm.check.motion(mate=..., values=[...])."""
    from .pose_program import _common, _direction
    program = checks._program
    found = next((item for item in program.mates if item['name'] == mate), None)
    if found is None:
        raise ProgramError('UNKNOWN_MATE', f'No mate named {mate!r}: name the mate that drives the mechanism '
                           "(asm.mate.hinge_angle(..., name='swing')) before the check", mate=str(mate),
                           known=[item['name'] for item in program.mates][:32])
    if found['kind'] not in STEP:
        raise ProgramError('INVALID_CHECK', f"motion: {mate} is a {found['kind']} mate; a distance or an angle mate drives a "
                           'mechanism', mate=mate)
    if not isinstance(values, (list, tuple)) or not 1 <= len(values) <= MAX_STEPS or any(
            isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) for value in values):
        raise ProgramError('INVALID_CHECK', f'motion: values is a list of 1 to {MAX_STEPS} numbers (degrees or mm) for the '
                           f'mate {mate}')
    low, high = drive_range(found)
    outside = [value for value in values if not low - 1e-9 <= value <= high + 1e-9]
    if outside:
        raise ProgramError('INVALID_CHECK', f'motion: {outside[0]:g} is outside of {low:g} to {high:g}, the range of the '
                           f'mate {mate}', mate=mate)
    return {'kind': 'mate_motion', 'mate': mate, 'values': [float(value) for value in values],
            **_common(checks, STEP[found['kind']] if step is None else step, min_clearance, ignore, exclude, ()),
            **({'gravity': _direction(gravity, 'gravity')} if gravity is not None else {})}
