"""Poses, paths, insertion and tool access in assembly programs: the statements, their drafts (analyze) and their native
measures (create, edit).

    asm.joint('swing', [arm, tower], axis=arm.port('pivot'))
    asm.joint('lock', knob, axis=knob.port('thread'), kind='screw', lead=8)
    asm.pose('folded', {'swing': 90, 'tilt': -45})
    asm.check.path(['up', 'folded'])                             # poses by name, or [{joint: value}, ...]
    asm.check.path(hook, poses=[{'at': (0, 30, 0), 'rotate': ('x', 20)}, {'at': (0, 0, 0), 'rotate': ('x', 20)}, {}])
    asm.check.insertion(lid, direction=(0, -1, 0), distance=40)
    asm.check.access(at=screw.port('head'), diameter=6, length=80)
    asm.check.seating(holes=True)
    asm.check.passage((0, 0, 0), (40, 20, 60), diameter=2)
    asm.check.free_map({'swing': (0, 90), 'tilt': (-90, 0)}, step=10, goal='folded')

The measures are those of pose_checks: closed solids moved position by position. Natively the solids are the tessellated
bodies, and every pair they find touching (or nearer than the asked clearance) is measured again on copies of the bodies
themselves, so a round pin in a round hole is not reported for the chords of its mesh.
"""

from __future__ import annotations

import math

from ..shape_program import ProgramError
from .assembly_program import DraftSolid
from .motion_rules import MotionError, unit

MAX_POSES = 64
METHOD_DRAFT = ('draft solids (manifold3d) of the part programs moved position by position; the first contact narrowed '
                'down by bisection')
METHOD_NATIVE = ('the tessellated bodies moved position by position; every pair they find in contact is measured again on '
                 'copies of the bodies; the model does not move')


# ---------------------------------------------------------------------------------------------
# Statements
# ---------------------------------------------------------------------------------------------

def _number(value, what, low=None, above=None, code='INVALID_CHECK'):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or \
            (low is not None and value < low) or (above is not None and value <= above):
        limit = f' of {low:g} or more' if low is not None else f' above {above:g}' if above is not None else ''
        raise ProgramError(code, f'{what} is a finite number{limit}')
    return float(value)


def _direction(value, what):
    if not isinstance(value, (list, tuple)) or len(value) != 3 or any(
            isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in value) or \
            sum(float(v) ** 2 for v in value) < 1e-12:
        raise ProgramError('INVALID_CHECK', f'{what} is [dx, dy, dz], not all zero')
    return [float(v) for v in unit(value)]


def screw_lead(kind, lead, name):
    """The lead of a screw joint (mm along the axis in a full turn), None for the other kinds."""
    if kind != 'screw':
        if lead is not None:
            raise ProgramError('INVALID_JOINT', "lead belongs to kind='screw'", joint=name)
        return None
    if isinstance(lead, bool) or not isinstance(lead, (int, float)) or not math.isfinite(lead) or lead == 0:
        raise ProgramError('INVALID_JOINT', 'a screw joint takes lead: the mm it goes along its axis in one full turn '
                           '(negative for a left-hand thread)', joint=name)
    return float(lead)


def pose_values(poses, joints, value):
    """{joint: number} of a pose given as a dict or as the name of an asm.pose."""
    if isinstance(value, str):
        if value not in poses:
            raise ProgramError('UNKNOWN_POSE', f'No pose named {value!r}: asm.pose(name, {{joint: value}}) first',
                               pose=value, known=sorted(poses)[:32])
        return dict(poses[value])
    if not isinstance(value, dict):
        raise ProgramError('INVALID_POSE', 'a pose is {joint: degrees or mm} or the name of an asm.pose')
    unknown = sorted(str(name) for name in value if name not in joints)
    if unknown:
        raise ProgramError('UNKNOWN_JOINT', 'the pose names no joint of the program: ' + ', '.join(unknown[:8]),
                           joints=sorted(joints)[:32], unknown=unknown[:32])
    return {name: _number(number, f'pose: {name}', code='INVALID_POSE') for name, number in value.items()}


def _common(checks, step, min_clearance, ignore, exclude, moving):
    pairs = []
    for pair in ignore:
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            raise ProgramError('INVALID_CHECK', 'ignore is a list of (component, component) pairs')
        pairs.append(sorted(checks._name(item) for item in pair))
    excluded = checks._excluded(exclude)
    if set(excluded) & set(moving):
        raise ProgramError('INVALID_CHECK', 'exclude names components that stand still, not the moving ones')
    return {'step': _number(step, 'step', above=0.), 'min_clearance_mm': _number(min_clearance, 'min_clearance', 0.),
            'ignore': pairs, **({'exclude': excluded} if excluded else {})}


def _moving(checks, component):
    names = [checks._name(item) for item in (component if isinstance(component, (list, tuple)) else [component])]
    if not names or len(set(names)) != len(names):
        raise ProgramError('INVALID_CHECK', 'component is a placed component or a list of different ones')
    return names


def _against(checks, against, moving):
    if against is None:
        return {}
    names = sorted({checks._name(item) for item in (against if isinstance(against, (list, tuple)) else [against])})
    if not names or set(names) & set(moving):
        raise ProgramError('INVALID_CHECK', 'against names other components than the moving ones')
    return {'against': names}


def _label(program, name, default):
    taken = {check.get('name') for check in program.checks}
    if name is None:
        name, index = default, 2
        while name in taken:
            name, index = f'{default}_{index}', index + 1
    elif not isinstance(name, str) or not name.strip() or len(name) > 80:
        raise ProgramError('INVALID_CHECK', 'name is 1 to 80 characters')
    elif name in taken:
        raise ProgramError('INVALID_CHECK', f'two checks are named {name!r}')
    return name


def path_check(checks, what, poses, step, min_clearance, ignore, exclude, against, name):
    """The record of asm.check.path: the joints of the program through a list of poses, or components through a list
    of placements."""
    program = checks._program
    if poses is None:
        if not isinstance(what, (list, tuple)) or not 1 <= len(what) <= MAX_POSES or \
                any(not isinstance(item, (dict, str)) for item in what):
            raise ProgramError('INVALID_CHECK', f'path takes a list of 1 to {MAX_POSES} poses ({{joint: value}} or names '
                               'of asm.pose), or a component with poses=[{at, rotate}, ...]')
        values = [pose_values(program.poses, program.joints, item) for item in what]
        used = {joint for value in values for joint in value}
        if not used:
            raise ProgramError('INVALID_CHECK', 'path: the poses name no joint')
        moving = {component for joint in used for component in program.joints[joint]['moving']}
        return {'kind': 'path', 'name': _label(program, name, 'path'), 'poses': values,
                **({'pose_names': [item if isinstance(item, str) else None for item in what]}
                   if any(isinstance(item, str) for item in what) else {}),
                **_common(checks, step, min_clearance, ignore, exclude, moving), **_against(checks, against, moving)}
    from .pose_checks import placement_path
    moving = _moving(checks, what)
    if not isinstance(poses, (list, tuple)) or not 1 <= len(poses) <= MAX_POSES:
        raise ProgramError('INVALID_CHECK', f'poses is a list of 1 to {MAX_POSES} placements {{at, rotate}}')
    record = {'kind': 'path', 'name': _label(program, name, f'path_{moving[0]}'), 'components': moving,
              'poses': [_plain(pose) for pose in poses],
              **_common(checks, step, min_clearance, ignore, exclude, moving), **_against(checks, against, moving)}
    try:
        placement_path(moving, program.components[moving[0]]['matrix'], record['poses'], record['step'])
    except MotionError as exc:
        raise ProgramError(exc.code, str(exc), **exc.details) from None
    return record


def _plain(pose):
    """A placement with lists for tuples, as the record of the assembly keeps it."""
    if not isinstance(pose, dict):
        return pose
    listed = lambda value: [listed(item) for item in value] if isinstance(value, (list, tuple)) else (
        {key: listed(item) for key, item in value.items()} if isinstance(value, dict) else value)
    return {key: listed(value) for key, value in pose.items()}


def insertion_record(checks, component, direction, distance, against, step, min_clearance, ignore, exclude, name):
    """The record of asm.check.insertion: components pushed along direction into the place the program gives them."""
    from .pose_checks import insertion_path
    moving = _moving(checks, component)
    record = {'kind': 'insertion', 'name': _label(checks._program, name, f'insertion_{moving[0]}'),
              'components': moving, 'direction': _direction(direction, 'direction (the way in)'),
              'distance_mm': _number(distance, 'distance', above=0.),
              **_common(checks, step, min_clearance, ignore, exclude, moving), **_against(checks, against, moving)}
    try:
        insertion_path(moving, record['direction'], record['distance_mm'], record['step'])
    except MotionError as exc:
        raise ProgramError(exc.code, str(exc), **exc.details) from None
    return record


def access_record(checks, screw, diameter, length, direction, at, tool, min_clearance, exclude, name):
    """The record of asm.check.access: the cylinder of a tool over a screw."""
    from .assembly_program import Entity
    if tool is not None:
        if not isinstance(tool, dict) or set(tool) - {'diameter', 'length'}:
            raise ProgramError('INVALID_CHECK', "tool is {'diameter': mm, 'length': mm}")
        diameter, length = tool.get('diameter', diameter), tool.get('length', length)
    line = {}
    if isinstance(screw, Entity) and at is None:
        screw, at = None, screw
    if at is not None:
        if not isinstance(at, Entity) or at.kind not in ('port', 'axis'):
            raise ProgramError('INVALID_CHECK', 'access: at is a port or an axis of the screw: screw.port(name)')
        line = {'at': at.record()}
        if screw is not None and checks._name(screw) != at.component:
            raise ProgramError('INVALID_CHECK', 'access: at is a port of another component than screw')
        screw = at.component
    if screw is None:
        raise ProgramError('INVALID_CHECK', 'access takes the screw (a placed component) or at=screw.port(name)')
    component = checks._name(screw)
    if direction is not None:
        line['direction'] = _direction(direction, 'direction (out of the head, to the tool)')
    if not line:
        raise ProgramError('INVALID_CHECK', 'access takes direction=[dx, dy, dz] (out of the head of the screw, to the '
                           'tool) or at=screw.port(name) (its Z axis points there)')
    excluded = checks._excluded(exclude)
    if component in excluded:
        raise ProgramError('INVALID_CHECK', 'access: exclude names other components than the screw')
    return {'kind': 'access', 'name': _label(checks._program, name, f'access_{component}'), 'screw': component, **line,
            'diameter_mm': _number(diameter, 'diameter', .1), 'length_mm': _number(length, 'length', .1),
            'min_clearance_mm': _number(min_clearance, 'min_clearance', 0.),
            **({'exclude': excluded} if excluded else {})}


def seating_record(checks, near, touch, holes, exclude, name):
    """The record of asm.check.seating."""
    if not isinstance(holes, bool):
        raise ProgramError('INVALID_CHECK', 'seating: holes is True or False')
    near, touch = _number(near, 'near', above=0.), _number(touch, 'touch', 0.)
    if not touch <= near <= 50.:
        raise ProgramError('INVALID_CHECK', 'seating: touch <= near <= 50 mm')
    excluded = checks._excluded(exclude)
    return {'kind': 'seating', 'name': _label(checks._program, name, 'seating'), 'near_mm': near, 'touch_mm': touch,
            **({'holes': True} if holes else {}), **({'exclude': excluded} if excluded else {})}


def passage_record(checks, start, end, diameter, margin, exclude, name):
    """The record of asm.check.passage."""
    from .assembly_program import Entity
    ends = {}
    for label, value in (('start', start), ('end', end)):
        if isinstance(value, Entity):
            if value.kind != 'port' or value.component not in checks._program.components:
                raise ProgramError('INVALID_CHECK', f'passage: {label} is (x, y, z) or a port of a placed component')
            ends[label] = value.record()
        elif isinstance(value, (list, tuple)) and len(value) == 3:
            ends[label] = [_number(v, f'passage: {label}') for v in value]
        else:
            raise ProgramError('INVALID_CHECK', f'passage: {label} is (x, y, z) or a port of a placed component')
    excluded = checks._excluded(exclude)
    return {'kind': 'passage', 'name': _label(checks._program, name, 'passage'), **ends,
            'diameter_mm': _number(diameter, 'diameter', above=0.),
            **({'margin_mm': _number(margin, 'margin', above=0.)} if margin is not None else {}),
            **({'exclude': excluded} if excluded else {})}


def measured_components(check, names, joints=()):
    """The components of names that a check of this module measures: every one it does not exclude; with against those
    and the moving ones. joints: the joints of the program."""
    if not check.get('against'):
        return set(names) - set(check.get('exclude') or ())
    used = joints_of(check) if 'components' not in check else set()
    moving = check.get('components') or [component for joint in joints or [] if joint['name'] in used
                                         for component in joint['moving']]
    return (set(check['against']) | set(moving)) & set(names)


# ---------------------------------------------------------------------------------------------
# One measure for drafts and bodies
# ---------------------------------------------------------------------------------------------

def measure_path(check, items, start_of, mechanism=None, back=None, confirm=None, progress=None, stop=None):
    """A path or an insertion on solids {component: DraftSolid} as they stand: the check with the summary of its sweep.
    start_of(component) -> ArrayData of where it stands. mechanism: the joints of a path of poses; back(deltas) turns
    deltas from the start pose of the program into deltas from where the components stand."""
    from .pose_checks import insertion_path, joint_path, placement_path, sweep_solids
    if check['kind'] == 'free_map':
        from .free_map import cells_of, measure_map
        cells = cells_of(check)
        from_start = lambda index: mechanism.deltas(cells[int(index)])
        return measure_map(check, items, (lambda index: back(from_start(index))) if back is not None else from_start,
                           mechanism.group, confirm, progress, stop)
    if check['kind'] == 'insertion':
        moving = check['components']
        positions, deltas, facts = insertion_path(moving, check['direction'], check['distance_mm'], check['step'])
    elif 'components' in check:
        moving = check['components']
        positions, deltas, facts = placement_path(moving, start_of(moving[0]), check['poses'], check['step'])
    else:
        moving = None
        positions, from_start, facts = joint_path(mechanism, check['poses'], check['step'])
        deltas = (lambda position: back(from_start(position))) if back is not None else from_start
    group = mechanism.group if moving is None else (lambda name: frozenset(moving if name in moving else ()))
    exclude = set(check.get('exclude') or ())
    result = sweep_solids({name: item for name, item in items.items() if name not in exclude}, positions, deltas, group,
                          check['min_clearance_mm'], check['ignore'], check.get('against'),
                          touch_ok=check['kind'] == 'insertion', progress=progress, stop=stop, facts_at=facts,
                          confirm=confirm)
    return {**check, **{key: value for key, value in result.items() if key != 'positions'},
            'positions': len(positions)}


def joints_of(check):
    """The names of the joints a path of poses or a map moves."""
    return set(check.get('joints') or ()) | {joint for pose in check.get('poses') or () for joint in pose}


def mechanism_of(program, check, line_of):
    """The Mechanism of the joints a path of poses or a map names."""
    from .pose_checks import Mechanism
    used = joints_of(check)
    return Mechanism([joint for joint in program.get('joints') or [] if joint['name'] in used], line_of)


# ---------------------------------------------------------------------------------------------
# Drafts
# ---------------------------------------------------------------------------------------------

def draft_line(program, record):
    """(point mm, direction) of a joint, or of a port or an axis {component, entity, name}, where the program places
    its component; None when no draft knows it."""
    from .assembly_program import draft_of, entity_of
    from .mate_rules import placed
    side = record.get('entity') if isinstance(record.get('entity'), dict) else record if 'component' in record else None
    if side is None:
        return record['point'], record['direction']
    component = next(item for item in program['components'] if item['name'] == side['component'])
    found = draft_of(program, component)
    entity = None if found is None else entity_of(found['entities'], side, 'axis')
    if entity is None:
        return None
    line = placed(entity, component['matrix'])
    return line['point'], line['direction']


class _Unknown(Exception):
    pass


def pose_draft(program, check, solids, rough=(), progress=None):
    """A path, an insertion or an access check on the draft solids; says what create measures when they do not do."""
    from .cancellation import stopper
    matrices = {item['name']: item['matrix'] for item in program['components']}
    later = lambda reason: {**check, 'method': f'measured by create: {reason}'}
    missing = sorted(set(matrices) - set(solids) - set(check.get('exclude') or ()))

    def line_of(joint):
        line = draft_line(program, joint)
        if line is None:
            raise _Unknown(f"the axis of the joint {joint['name']} is in no program")
        return line
    try:
        if check['kind'] == 'access':
            answer = _access(check, solids, lambda side: draft_line(program, side))
            if answer is None:
                return later('the screw has no draft solid, or its port is in no program')
        elif check['kind'] == 'seating':
            answer = _seating(check, solids, progress, stopper())
        elif check['kind'] == 'passage':
            answer = _passage(check, solids, lambda side: draft_line(program, side))
            if answer is None:
                return later('a port of the way is in no program')
        else:
            mechanism = mechanism_of(program, check, line_of) if 'components' not in check else None
            moving = check.get('components') or [name for joint in mechanism.moving.values() for name in joint]
            without = sorted(set(moving) - set(solids))
            if without:
                return later('no draft solid of ' + ', '.join(without[:8]))
            answer = measure_path(check, solids, matrices.get, mechanism, progress=progress, stop=stopper())
            answer['method'] = METHOD_DRAFT
    except _Unknown as exc:
        return later(str(exc))
    except MotionError as exc:
        return {**check, 'passed': False, 'reason': exc.code, 'message': str(exc), **exc.details}
    pairs = (answer.get('first_contact') or {}).get('pairs') or []
    named = {item[key] for item in [*pairs, *(answer.get('blocked_by') or [])] for key in ('a', 'b', 'component')
             if key in item}
    return {**answer, **({'not_measured_components': missing} if missing else {}),
            **({'estimated': True} if named & set(rough) else {})}


def _seating(check, solids, progress=None, stop=None, holes=None):
    """The measure of a seating check. holes: {component: holes} of the built parts, None in a draft."""
    from .seating import empty_holes, seating
    items = {name: item for name, item in solids.items() if name not in set(check.get('exclude') or ())}
    found = seating(items, check['near_mm'], check['touch_mm'], progress, stop)
    answer = {**check, 'passed': not found['alone'] and not found.get('stopped'), **found,
              'method': 'the least gap of every pair near each other, and the area of one surface within touch_mm of the '
                        'other'}
    if found.get('stopped'):
        answer.update(partial=True, reason=answer.pop('stopped'))
    if check.get('holes'):
        if holes is None:
            answer['holes_note'] = 'create, edit and inspect_model(checks=...) list the empty holes'
        else:
            empty = empty_holes(items, holes)
            answer.pop('holes', None)
            answer.update(empty_holes=empty[:48], holes_seen=sum(len(own) for own in holes.values()),
                          **({'more_empty_holes': len(empty) - 48} if len(empty) > 48 else {}))
    return answer


def _passage(check, solids, line_of):
    """The measure of a passage check, or None when a port is not known."""
    from .passage import find_passage
    from ..mesh_gap import solid_triangles
    ends = []
    for side in (check['start'], check['end']):
        line = (side,) if isinstance(side, list) else line_of(side)
        if line is None:
            return None
        ends.append(line[0])
    excluded = set(check.get('exclude') or ())
    meshes = {name: solid_triangles(item.solid) for name, item in solids.items() if name not in excluded}
    found = find_passage(meshes, *ends, check['diameter_mm'], check.get('margin_mm'))
    return {**check, **found, 'method': 'the widest way through the space between the parts, its narrowest place measured on '
                                        'their surfaces'}


def _access(check, solids, line_of):
    """The measure of an access check, or None without the solid or the line of the screw."""
    from .pose_checks import tool_access
    if check['screw'] not in solids:
        return None
    line = None
    if check.get('at'):
        line = line_of(check['at'])
        if line is None:
            return None
        if check.get('direction') and sum(a * b for a, b in zip(line[1], check['direction'])) < 0:
            line = (line[0], [-v for v in line[1]])
    found = tool_access(solids, check['screw'], check['diameter_mm'], check['length_mm'], check.get('direction'), line,
                        check.get('exclude') or (), check['min_clearance_mm'])
    return {**check, **found, 'method': 'the cylinder of the tool from the head of the screw outwards against every '
                                        'other component; engagement: how long the shank bites into its neighbours'}


# ---------------------------------------------------------------------------------------------
# The built assembly
# ---------------------------------------------------------------------------------------------

class LateSolid(DraftSolid):
    """A built component whose box is known at once and whose tessellation is made when a pair asks for it."""

    def __init__(self, box, make):
        self._box, self._solid, self._make = box, None, make

    @property
    def solid(self):
        if self._solid is None:
            self._solid = self._make()
        return self._solid


class BuiltParts:
    """The components of a built assembly for the checks of positions, under their program names."""

    def __init__(self, automation, doc, names, with_mesh=None, placed=None):
        from .assembly_reading import components as tree_components
        from .assembly_reading import transform_array
        from .build_assembly import _name
        inverse = {native: name for name, native in names.items()}
        self.doc, self.automation = doc, automation
        self.native = {inverse.get(_name(item), _name(item)): item for item in tree_components(automation, doc)}
        self.where = {name: [float(v) for v in transform_array(item)] for name, item in self.native.items()}
        self._names = {name: _name(item) for name, item in self.native.items()}
        self._mesh, self._placed = dict(with_mesh or {}), placed if placed is not None else {}
        self._items, self._own, self.without = {}, {}, []

    def copies(self, name):
        """[(name, copy)] of the bodies of a component where it stands, shared by the checks of a run (never moved)."""
        from .build_assembly import _placed_copies
        native = self._names[name]
        if not self._placed.get(native):
            self._placed[native] = _placed_copies(self.native[name])
        return self._placed[native]

    def _meshes(self, name):
        """The mesh files of a component imported as graphics, or of the parts of a subassembly that are."""
        native = self._names[name]
        return [(key, path) for key, path in self._mesh.items() if key == native or key.startswith(native + '/')]

    def solids(self, wanted=None):
        """{component: solid}; without names the components that have neither bodies nor a mesh."""
        from .build_assembly import _box
        from .mesh_pairs import component_item
        self.without = []
        for name in self.native:
            if wanted is not None and name not in wanted or name in self._items:
                continue
            copies = self.copies(name)
            meshes = self._meshes(name)
            if not copies and not meshes:
                self.without.append(name)
                continue
            if meshes:
                item = component_item(self.native[name], name, self._mesh.get(self._names[name]))
                if item is None or item.solid is None:
                    self.without.append(name)
                    continue
                self._items[name] = DraftSolid(item.solid)
            else:
                self._items[name] = LateSolid(_box([copy for _, copy in copies]),
                                              lambda copies=copies, name=name: _tessellated(name, copies))
        return {name: item for name, item in self._items.items() if wanted is None or name in wanted}

    def exact(self, deltas_at):
        """confirm(position, a, b) of pose_checks.sweep_solids: the pair on copies of its bodies, moved there."""
        from .assembly_motion import measure_copies
        from .build_assembly import _placed_copies
        from .com_utils import array_r8, com_get, typed
        from .motion_rules import compose
        from .pose_checks import inverse
        raw = com_get(self.automation.app, 'GetMathUtility')
        utility = typed(raw, 'IMathUtility') or raw

        def at(name, delta):
            """The bodies of a component moved to delta from where it stands."""
            if delta is None and name not in self._own:
                return self.copies(name)
            if name not in self._own:
                self._own[name] = [_placed_copies(self.native[name]), None]
            entry = self._own[name]
            move = delta if entry[1] is None else (inverse(entry[1]) if delta is None else
                                                   compose(delta, inverse(entry[1])))
            if move is not None:
                transform = utility.CreateTransform(array_r8(move))
                for _, copy in entry[0]:
                    copy.ApplyTransform(transform)
                entry[1] = delta
            return entry[0]

        def confirm(position, a, b):
            if self._meshes(a) or self._meshes(b):
                return None                         # a mesh is all there is of it
            deltas = deltas_at(position)
            first, second = at(a, deltas.get(a)), at(b, deltas.get(b))
            pairs = {}
            overlap, clearance, _ = measure_copies(self.doc, [(a, copy) for _, copy in first],
                                                   [(b, [copy], None) for _, copy in second], set(), 0., pairs)
            return None if clearance is None and not overlap else (overlap, clearance)
        return confirm


def _tessellated(name, copies):
    """The closed solid of the tessellated bodies of a component."""
    from .assembly_motion import _solid_item
    from .native_mesh import body_mesh
    item = _solid_item(name, [body_mesh(copy)['triangles'] for _, copy in copies])
    if item.solid is None:
        raise MotionError('MESH_NOT_CLOSED', f'the tessellation of {name} does not close: inspect_model(document_path= '
                          'its part, precision="tessellation") names the places', component=name)
    return item.solid


def native_line(parts, record):
    """(point mm, direction) of a joint, a port or an axis on the built assembly, where it stands now."""
    from .assembly_mates import entity_geometry
    side = record.get('entity') if isinstance(record.get('entity'), dict) else record if 'component' in record else None
    if side is None:
        return record['point'], unit(record['direction'])
    feature = side['name'] + '_Axis' if side['entity'] == 'port' else side['name']
    line = entity_geometry(parts.native[side['component']], 'axis', feature)
    if line is None:
        raise MotionError('ENTITY_NOT_FOUND', f"{side['component']} has no {side['entity']} {side['name']!r}")
    return line['point'], unit(line['direction'])


def pose_deltas(automation, doc, path, pose):
    """What shows an open assembly in a pose ({joint: value} or the name of an asm.pose): ({SolidWorks name: ArrayData from
    where the component stands}, the pose as {joint: value}). Nothing moves."""
    from .assembly_program import read_assembly_record
    from .pose_checks import chained
    record = read_assembly_record(path) or {}
    program = record.get('program') or {}
    joints = {joint['name']: joint for joint in program.get('joints') or []}
    if not joints:
        raise ProgramError('UNKNOWN_JOINT', 'pose needs the joints of the assembly program (asm.joint): this assembly has '
                           'none; explode moves components by [dx, dy, dz]', document=str(path))
    values = pose_values(program.get('poses') or {}, joints, pose)
    names = record.get('names') or {}
    parts = BuiltParts(automation, doc, names)
    try:
        mechanism = mechanism_of(program, {'poses': [values]}, lambda joint: native_line(parts, joint))
        stands = mechanism.settle({item['name']: item['matrix'] for item in program['components']}, parts.where)
    except MotionError as exc:
        raise ProgramError(exc.code, str(exc), **exc.details) from None
    moved = chained(mechanism.deltas(stands))(mechanism.deltas(values))
    return {names.get(name, name): delta for name, delta in moved.items()}, values


def native_pose_check(automation, doc, program, names, check, with_mesh=None, placed=None, parts=None, progress=None,
                      stop=None):
    """A path, an insertion or an access check on the built assembly. The joints count from the start pose of the program:
    joints_stand_at names those that stand elsewhere now."""
    from .com_utils import read_scope
    from .pose_checks import AWAY, chained
    parts = parts or BuiltParts(automation, doc, names, with_mesh, placed)
    wanted = measured_components(check, parts.native, program.get('joints'))
    try:
        with read_scope(automation):
            solids = parts.solids(wanted)
            if check['kind'] == 'access':
                answer = _access(check, solids, lambda side: native_line(parts, side))
                if answer is None:
                    raise MotionError('NO_BODIES', f"{check['screw']} has no solid body")
            elif check['kind'] == 'seating':
                from .seating import native_holes
                holes = {name: native_holes(parts.copies(name)) for name in solids} if check.get('holes') else None
                answer = _seating(check, solids, progress, stop, holes)
            elif check['kind'] == 'passage':
                answer = _passage(check, solids, lambda side: native_line(parts, side))
            else:
                mechanism, back, facts = None, None, {}
                if 'components' not in check:
                    mechanism = mechanism_of(program, check, lambda joint: native_line(parts, joint))
                    start = {item['name']: item['matrix'] for item in program['components']}
                    stands = mechanism.settle(start, parts.where)
                    back = chained(mechanism.deltas(stands))
                    away = {name: round(value, 4) for name, value in stands.items() if abs(value) > AWAY}
                    if away:
                        facts['joints_stand_at'] = away
                    moving = {name for group in mechanism.moving.values() for name in group}
                else:
                    moving = set(check['components'])
                without = sorted(moving - set(solids))
                if without:
                    raise MotionError('NO_BODIES', 'no solid body of ' + ', '.join(without[:8]))
                deltas_at = _deltas_of(check, parts, mechanism, back)
                answer = {**measure_path(check, solids, parts.where.get, mechanism, back, parts.exact(deltas_at),
                                         progress, stop), 'method': METHOD_NATIVE, **facts}
    except MotionError as exc:
        # H-03: a check that could not run is not a pass.
        return {**check, 'passed': False, 'reason': exc.code, 'message': str(exc), **exc.details}
    if parts.without:
        answer.update(passed=False, reason='UNMEASURED', unmeasured=[
            {'component': name, 'reason': 'no_bodies'} for name in parts.without[:32]])
    return answer


def _deltas_of(check, parts, mechanism, back):
    """deltas_at of a check, the same as measure_path makes."""
    from .pose_checks import insertion_path, joint_path, placement_path
    if check['kind'] == 'insertion':
        return insertion_path(check['components'], check['direction'], check['distance_mm'], check['step'])[1]
    if 'components' in check:
        return placement_path(check['components'], parts.where[check['components'][0]], check['poses'],
                              check['step'])[1]
    if check['kind'] == 'free_map':
        from .free_map import cells_of
        cells = cells_of(check)
        return lambda index: back(mechanism.deltas(cells[int(index)]))
    from_start = joint_path(mechanism, check['poses'], check['step'])[1]
    return lambda position: back(from_start(position))
