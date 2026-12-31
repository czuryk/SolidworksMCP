"""asm.check.free_map: which positions of one or two joints are free, as a map, and a way through it.

A tower that folds on two joints goes past its neighbours only in the right order, and the order was found by a script
that tried every pair of angles. Every cell of the map is a position of the mechanism measured on the solids; a cell is
free when nothing overlaps (or comes nearer than the asked clearance). With a goal the check answers the poses that lead
there through free cells, ready for asm.check.path, which measures the way between them. No SolidWorks here.
"""

from __future__ import annotations

import heapq
import math

from ..shape_program import ProgramError
from .motion_rules import affine, compose

MAX_CELLS = 2601                # 51 x 51
CHORD_MM = .15                  # an overlap of tessellated bodies thinner than this is measured again on the bodies
FREE, BLOCKED, UNKNOWN = '.', '#', '?'


def axis_values(name, value, step):
    """The values of one joint: a list of them, or (low, high) in steps."""
    from .pose_program import _number
    if not isinstance(value, (list, tuple)) or not value:
        raise ProgramError('INVALID_CHECK', f'free_map: {name} is (low, high) with step, or a list of values', joint=name)
    numbers = [_number(item, f'free_map: {name}') for item in value]
    if len(numbers) == 2 and step is not None:
        low, high = numbers
        count = max(1, math.ceil(abs(high - low) / step - 1e-9))
        numbers = [low + (high - low) * index / count for index in range(count + 1)]
    if len(set(numbers)) != len(numbers):
        raise ProgramError('INVALID_CHECK', f'free_map: {name} names a value twice', joint=name)
    return [round(item, 6) for item in numbers]


def map_record(checks, joints, goal, step, min_clearance, ignore, exclude, name):
    """The record of asm.check.free_map."""
    from .pose_program import _common, _label, pose_values
    program = checks._program
    if not isinstance(joints, dict) or not 1 <= len(joints) <= 2:
        raise ProgramError('INVALID_CHECK', "free_map takes one or two joints: {'swing': (0, 90), 'tilt': (-90, 0)}")
    unknown = sorted(str(key) for key in joints if key not in program.joints)
    if unknown:
        raise ProgramError('UNKNOWN_JOINT', 'free_map names no joint of the program: ' + ', '.join(unknown),
                           joints=sorted(program.joints)[:32], unknown=unknown)
    axes = {key: axis_values(key, value, step) for key, value in joints.items()}
    cells = math.prod(len(values) for values in axes.values())
    if cells > MAX_CELLS:
        raise ProgramError('INVALID_CHECK', f'free_map: {cells} positions, at most {MAX_CELLS}: take a larger step')
    moving = {component for joint in axes for component in program.joints[joint]['moving']}
    record = {'kind': 'free_map', 'name': _label(program, name, 'free_map'), 'joints': axes,
              **_common(checks, step if step is not None else 1., min_clearance, ignore, exclude, moving)}
    record.pop('step')
    if goal is not None:
        values = pose_values(program.poses, program.joints, goal)
        beside = sorted(set(values) - set(axes))
        if beside:
            raise ProgramError('INVALID_CHECK', 'free_map: the goal names a joint the map does not move: ' +
                               ', '.join(beside), joints=beside)
        record['goal'] = {key: values.get(key, 0.) for key in axes}
    return record


def cells_of(check):
    """[{joint: value}] of the map, row by row (the first joint names the rows)."""
    axes = list(check['joints'].items())
    if len(axes) == 1:
        return [{axes[0][0]: value} for value in axes[0][1]]
    (first, rows), (second, columns) = axes
    return [{first: a, second: b} for a in rows for b in columns]


def nearest_cell(check, pose):
    """(row, column) of the cell nearest to a pose."""
    index = [min(range(len(values)), key=lambda i: abs(values[i] - float(pose.get(name, 0.))))
             for name, values in check['joints'].items()]
    return (index[0], index[1] if len(index) > 1 else 0)


def find_way(free, start, goal):
    """The cells of a way over free ones from start to goal, one step of one joint at a time, with few turns; None
    without one. free: rows of bools."""
    if not free[start[0]][start[1]] or not free[goal[0]][goal[1]]:
        return None
    height, width = len(free), len(free[0])
    queue, best, came = [(0., start, None)], {(start, None): 0.}, {}
    while queue:
        cost, cell, way = heapq.heappop(queue)
        if cost > best.get((cell, way), math.inf):
            continue
        if cell == goal:
            route, state = [], (cell, way)
            while state is not None:
                route.append(state[0])
                state = came.get(state)
            return route[::-1]
        for turn in ((0, 1), (1, 0), (0, -1), (-1, 0)):
            row, column = cell[0] + turn[0], cell[1] + turn[1]
            if not (0 <= row < height and 0 <= column < width and free[row][column]):
                continue
            total = cost + 1. + (0. if way in (None, turn) else .75)
            if total < best.get(((row, column), turn), math.inf):
                best[((row, column), turn)] = total
                came[((row, column), turn)] = (cell, way)
                heapq.heappush(queue, (total, (row, column), turn))
    return None


def reachable(free, start):
    """How many free cells can be reached from start."""
    if not free[start[0]][start[1]]:
        return 0
    seen, stack = {start}, [start]
    while stack:
        row, column = stack.pop()
        for r, c in ((row, column + 1), (row + 1, column), (row, column - 1), (row - 1, column)):
            if 0 <= r < len(free) and 0 <= c < len(free[0]) and free[r][c] and (r, c) not in seen:
                seen.add((r, c))
                stack.append((r, c))
    return len(seen)


def corners(route):
    """The cells of a route where it turns, with its ends."""
    return [cell for index, cell in enumerate(route) if index in (0, len(route) - 1) or
            (cell[0] - route[index - 1][0], cell[1] - route[index - 1][1]) !=
            (route[index + 1][0] - cell[0], route[index + 1][1] - cell[1])]


def measure_map(check, items, deltas_at, group_of, confirm=None, progress=None, stop=None):
    """The check with its map. items: DraftSolids as they stand; deltas_at(index) -> {component: ArrayData} of a cell;
    group_of(component): what moves it; confirm(index, a, b) -> (overlap mm3, clearance mm) on the real bodies."""
    from .assembly_program import _solid_pair
    from .body_relations import box_distance
    from .pose_checks import THIN_MM, inverse, thickness
    cells = cells_of(check)
    excluded, ignored = set(check.get('exclude') or ()), {tuple(pair) for pair in check['ignore']}
    names = [name for name in items if name not in excluded]
    pairs = [(a, b) for i, a in enumerate(names) for b in names[i + 1:]
             if group_of(a) != group_of(b) and tuple(sorted((a, b))) not in ignored]
    wanted = float(check['min_clearance_mm'])
    known, blocked_by, marks = {}, {}, []
    still = [1., 0., 0., 0., 1., 0., 0., 0., 1., 0., 0., 0., 1., 0., 0., 0.]

    def blocked(index, a, b, placed, relative):
        """Whether two components are in each other's way: how one stands to the other says it, wherever they are."""
        key = (a, b, tuple(round(v, 7) for v in relative[:12]))
        if key in known:
            return known[key]
        volume, gap = _solid_pair(placed(a), placed(b), gap=wanted > 0.)
        answer = False
        if volume > 0.:
            thin = thickness(placed(a).solid ^ placed(b).solid)
            answer = thin >= THIN_MM or wanted > 0.
            if thin < CHORD_MM and confirm is not None:
                real = confirm(index, a, b)
                if real is not None:
                    answer = real[0] > 0. or (wanted > 0. and real[1] is not None and real[1] < wanted - 1e-3)
        elif wanted > 0. and gap is not None:
            answer = gap < wanted - 1e-3
        known[key] = answer
        return answer
    order = list(pairs)
    for index in range(len(cells)):
        if stop is not None and stop():
            check = {**check, 'reason': stop() or 'CANCELLED', 'partial': True}
            break
        deltas = deltas_at(index)
        made = {}

        def placed(name, deltas=deltas, made=made):
            if name not in made:
                made[name] = items[name].moved(affine(deltas[name])) if name in deltas else items[name]
            return made[name]
        hit = None
        for pair in order:
            a, b = pair
            if box_distance(placed(a).box, placed(b).box) > max(wanted, 0.):
                continue
            relative = compose(inverse(deltas.get(b, still)), deltas.get(a, still))
            if blocked(index, a, b, placed, relative):
                hit = pair
                break
        if hit is not None:
            blocked_by[hit] = blocked_by.get(hit, 0) + 1
            order.remove(hit)
            order.insert(0, hit)                    # what blocks one position blocks the next one
        marks.append(BLOCKED if hit is not None else FREE)
        if progress is not None:
            progress(index + 1, len(cells))
    marks += [UNKNOWN] * (len(cells) - len(marks))
    axes = list(check['joints'].items())
    width = len(axes[1][1]) if len(axes) > 1 else 1
    lines = [''.join(marks[start:start + width]) for start in range(0, len(marks), width)]
    free = [[mark == FREE for mark in line] for line in lines]
    start = nearest_cell(check, {})
    answer = {**check, 'positions': len(cells), 'free': sum(mark == FREE for mark in marks),
              'reachable': reachable(free, start), 'rows': axes[0][0],
              **({'columns': axes[1][0]} if len(axes) > 1 else {}),
              'map': [f'{value:g}: {line}' for value, line in zip(axes[0][1], lines)],
              'blocked_by': [{'a': a, 'b': b, 'positions': count} for (a, b), count in
                             sorted(blocked_by.items(), key=lambda item: -item[1])[:12]]}
    pose = lambda cell: {axes[0][0]: axes[0][1][cell[0]], **({axes[1][0]: axes[1][1][cell[1]]} if len(axes) > 1 else {})}
    at_start = free[start[0]][start[1]]
    passed = at_start and not check.get('partial')
    if not at_start:
        answer['reason'] = check.get('reason') or 'START_BLOCKED'
    if check.get('goal'):
        route = find_way(free, start, nearest_cell(check, check['goal']))
        answer['way'] = [pose(cell) for cell in corners(route)] if route else None
        passed = passed and route is not None
        if route is None and at_start:
            answer.setdefault('reason', 'NO_FREE_WAY')
    return {**answer, 'passed': passed}
