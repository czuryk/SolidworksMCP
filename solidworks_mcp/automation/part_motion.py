"""Joints of bodies inside one multibody part: inspect_model
motion={joints: [...]} on a part.

The crane of a game model was one part (stand, turret, boom, claw, pins and hoses): the motion checks were for the
components of an assembly only, so the turret about Pin1 and the boom about Pin2 (riding on the turret) were measured
by a script of the agent's own on trimesh and manifold3d. Splitting the part into an assembly would have broken its
shared program.

A joint turns (angles) or slides (travel) its bodies about or along an axis in part mm: {point, direction}, a port of
the shape program ({port}: its reference axis <port>_Axis) or a reference axis ({feature}). A joint with a parent rides
on it: its axis and bodies follow the parent's motion (the axes are given at the pose as built, so a placement is the
product of the joint motions from the root, motion_rules.compose). Each joint is swept on its own, the others held at
pose ({joint: position}, default 0 = as built); the bodies of the swept joint and of its children move, every other
body of the part (and the bodies of documents, parts in the same coordinates) stands. As in an assembly the sweep runs
on copies of the bodies (motion_rules.sweep, assembly_motion.measure_copies): the part does not move and nothing is
rebuilt; the answer is that of asm.check.motion per joint (first_contact, contacts, margin_mm).
"""

from __future__ import annotations

import math
import re
import time

from ..shape_program import ProgramError
from .com_utils import array_r8, com_get, read_scope, typed
from .motion_rules import MotionError, compose, motion_array, positions_of, sweep, unit

JOINT_KEYS = {'name', 'bodies', 'axis', 'angles', 'travel', 'parent'}
PART_MOTION_KEYS = {'joints', 'pose', 'documents', 'min_clearance_mm', 'ignore'}
MAX_JOINTS = 8
MAX_DOCUMENTS = 8
IDENTITY = [1., 0., 0., 0., 1., 0., 0., 0., 1., 0., 0., 0., 1., 0., 0., 0.]


def _vector(value, what):
    try:
        values = [float(v) for v in value]
    except (TypeError, ValueError):
        values = []
    if len(values) != 3 or not all(math.isfinite(v) for v in values):
        raise ProgramError('INVALID_ARGUMENT', f'motion: {what} is three numbers (mm)')
    return values


def _axis(axis, joint):
    """('line', point, direction) | ('port', name) | ('feature', name) of a joint axis."""
    if isinstance(axis, dict) and set(axis) == {'point', 'direction'}:
        point, direction = _vector(axis['point'], f'{joint}: axis point'), _vector(axis['direction'],
                                                                                   f'{joint}: axis direction')
        if math.sqrt(sum(v * v for v in direction)) < 1e-12:
            raise ProgramError('INVALID_ARGUMENT', f'motion: the axis direction of {joint} is zero')
        return ('line', point, direction)
    if isinstance(axis, dict) and len(axis) == 1 and set(axis) <= {'port', 'feature'}:
        (key, name), = axis.items()
        if isinstance(name, str) and name:
            return (key, name)
    raise ProgramError('INVALID_ARGUMENT', f'motion: the axis of {joint} is {{point, direction}} in part mm, '
                       '{port: <port of the program>} or {feature: <reference axis>}')


def part_motion_options(motion):
    """The joints argument of inspect_model checked before any read: {joints [{name, bodies, axis, kind, positions,
    parent}] (parents before children), pose {joint: position}, documents [paths], min_clearance_mm, ignore}."""
    if set(motion) - PART_MOTION_KEYS:
        raise ProgramError('INVALID_ARGUMENT', 'motion of a part is {joints, pose, documents, min_clearance_mm, '
                           'ignore}; moving and axis are for the components of an assembly',
                           unknown=sorted(set(motion) - PART_MOTION_KEYS))
    joints = motion.get('joints')
    if not isinstance(joints, list) or not 1 <= len(joints) <= MAX_JOINTS:
        raise ProgramError('INVALID_ARGUMENT', f'motion: joints is a list of 1 to {MAX_JOINTS} joints')
    found, owner = {}, {}
    for index, joint in enumerate(joints):
        if not isinstance(joint, dict) or set(joint) - JOINT_KEYS:
            raise ProgramError('INVALID_ARGUMENT', 'motion: a joint is {name, bodies, axis, angles or travel, parent}',
                               joint=index)
        name = joint.get('name')
        if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_.-]{0,63}', name) or name in found:
            raise ProgramError('INVALID_ARGUMENT', 'motion: every joint has a name of its own (letters, digits, _)',
                               joint=index)
        bodies = joint.get('bodies')
        bodies = [bodies] if isinstance(bodies, str) else bodies
        if not isinstance(bodies, list) or not bodies or any(not isinstance(b, str) or not b for b in bodies):
            raise ProgramError('INVALID_ARGUMENT', f'motion: {name}: bodies is a list of solid body names', joint=name)
        for body in bodies:
            if body in owner:
                raise ProgramError('INVALID_ARGUMENT', f'motion: the body {body} is in two joints ({owner[body]}, '
                                   f'{name}); a body rides on a parent joint by the parent of its own',
                                   body=body)
            owner[body] = name
        try:
            kind, positions = positions_of(joint.get('angles'), joint.get('travel'))
        except MotionError as exc:
            raise ProgramError('INVALID_ARGUMENT', f'motion: {name}: {exc}') from None
        parent = joint.get('parent')
        if parent is not None and (not isinstance(parent, str) or parent not in found):
            raise ProgramError('INVALID_ARGUMENT', f'motion: the parent of {name} is a joint listed before it',
                               joint=name, parent=parent)
        found[name] = {'name': name, 'bodies': list(bodies), 'axis': _axis(joint.get('axis'), name), 'kind': kind,
                       'positions': positions, 'parent': parent}
    pose = motion.get('pose') or {}
    if not isinstance(pose, dict) or any(key not in found for key in pose) or any(
            isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in pose.values()):
        raise ProgramError('INVALID_ARGUMENT', 'motion: pose is {joint: position} of listed joints (degrees or mm)')
    documents = motion.get('documents') or []
    if not isinstance(documents, list) or len(documents) > MAX_DOCUMENTS or any(
            not isinstance(path, str) or not path for path in documents):
        raise ProgramError('INVALID_ARGUMENT', f'motion: documents is a list of up to {MAX_DOCUMENTS} part paths '
                           'in the coordinates of this part')
    clearance = motion.get('min_clearance_mm', 0.)
    if isinstance(clearance, bool) or not isinstance(clearance, (int, float)) or not 0 <= clearance <= 100:
        raise ProgramError('INVALID_ARGUMENT', 'motion: min_clearance_mm is 0 to 100')
    ignore = []
    for pair in motion.get('ignore') or []:
        if not isinstance(pair, (list, tuple)) or len(pair) != 2 or not all(isinstance(v, str) for v in pair):
            raise ProgramError('INVALID_ARGUMENT', 'motion: ignore is a list of [body, body] pairs')
        ignore.append(tuple(pair))
    return {'joints': list(found.values()), 'pose': {key: float(value) for key, value in pose.items()},
            'documents': list(documents), 'min_clearance_mm': float(clearance), 'ignore': ignore}


def part_axis(doc, axis):
    """(point mm, unit direction) of a joint axis in part coordinates."""
    if axis[0] == 'line':
        return [float(v) for v in axis[1]], unit(axis[2])
    feature_name = axis[1] + '_Axis' if axis[0] == 'port' else axis[1]
    part = typed(doc, 'IPartDoc') or doc
    feature = part.FeatureByName(feature_name)
    if feature is None:
        raise MotionError('ENTITY_NOT_FOUND', f'The part has no {"port" if axis[0] == "port" else "reference axis"} '
                          f'{axis[1]!r}' + (f' (no reference axis {feature_name})' if axis[0] == 'port' else ''),
                          axis=axis[1])
    feature = typed(feature, 'IFeature') or feature
    specific = com_get(feature, 'GetSpecificFeature2', default=None)
    reference = typed(specific, 'IRefAxis') if specific is not None else None
    if reference is None:
        raise MotionError('ENTITY_NOT_FOUND', f'{feature_name} is not a reference axis', axis=axis[1])
    params = [float(v) for v in reference.GetRefAxisParams()]
    direction = [b - a for a, b in zip(params[0:3], params[3:6])]
    return [v * 1000. for v in params[0:3]], unit(direction)


def _moved_axis(array, point, direction):
    """The axis (point mm, direction) after a placement (ArrayData, translation in metres)."""
    a = [float(v) for v in array]
    rotate = lambda v: [sum(a[j * 3 + i] * v[j] for j in range(3)) for i in range(3)]
    moved = rotate(point)
    return [moved[i] + a[9 + i] * 1000. for i in range(3)], unit(rotate(direction))


def _placements(joints, axes, values):
    """{joint: ArrayData} of every joint at the positions values {joint: position}: the product of the joint motions
    from the root (axes as built)."""
    placed = {}
    for joint in joints:
        own = motion_array(joint['kind'], *axes[joint['name']], values.get(joint['name'], 0.))
        parent = placed.get(joint['parent']) if joint['parent'] else None
        placed[joint['name']] = compose(parent, own) if parent is not None else own
    return placed


def _subtree(joints, name):
    """The names of the joint and of every joint that rides on it."""
    names = {name}
    for joint in joints:
        if joint['parent'] in names:
            names.add(joint['name'])
    return names


def part_motion(automation, doc, document_path, options):
    """{motion: 'joints', passed, joints [{joint, kind, parent, moving, axis {point, direction} (as swept), passed,
    margin_mm, closest, first_contact, contacts, positions}], pose, static, documents, min_clearance_mm, ignore,
    method, elapsed_ms}."""
    from pathlib import Path
    from .assembly_motion import measure_copies
    from .build_assembly import _box
    from .shape_observation import activate_target, canonical_path
    started = time.perf_counter()
    joints, pose = options['joints'], options['pose']
    raw = com_get(automation.app, 'GetMathUtility')
    utility = typed(raw, 'IMathUtility') or raw
    # The bodies of documents stand in the same coordinates: copied once, the part activated again afterwards.
    obstacles = []
    for path in options['documents']:
        if canonical_path(path) == canonical_path(document_path):
            continue
        activate_target(automation, path)
        other, error = automation.get_active_doc()
        if error or other is None or int(com_get(other, 'GetType', default=0) or 0) != 1:
            raise ProgramError('PART_REQUIRED', f'motion: {path} is not a part (documents lists parts)', document=path)
        for body in automation._get_solid_bodies(other) or []:
            raw = body.Copy2(False)
            copy = typed(raw, 'IBody2') or raw
            if copy is not None:
                obstacles.append((f'{Path(path).stem}:{com_get(body, "Name")}', copy))
    if options['documents']:
        activate_target(automation, document_path)
    from .cancellation import stopper
    from .pair_order import pair_memory
    try:
        with read_scope(automation), pair_memory() as memory:
            bodies = {str(com_get(body, 'Name')): body for body in automation._get_solid_bodies(doc) or []}
            unknown = sorted({name for joint in joints for name in joint['bodies']} - set(bodies))
            if unknown:
                raise ProgramError('UNKNOWN_BODY', 'motion: no solid body named ' + ', '.join(unknown) +
                                   ' (bodies: ' + ', '.join(sorted(bodies)[:16]) + ')', bodies=unknown)
            axes = {}
            for joint in joints:
                try:
                    axes[joint['name']] = part_axis(doc, joint['axis'])
                except MotionError as exc:
                    raise ProgramError(exc.code, f"motion: {joint['name']}: {exc}", joint=joint['name'],
                                       **exc.details) from None
            owner = {body: joint['name'] for joint in joints for body in joint['bodies']}
            ignored = {tuple(sorted(pair)) for pair in options['ignore']}
            runtime = getattr(automation, '_runtime', None)
            answers = []
            for joint in joints:
                name = joint['name']
                riding = _subtree(joints, name)
                held = {key: value for key, value in pose.items()}
                start = held.get(name, 0.)
                placed = _placements(joints, axes, held)
                moving, others = [], []
                for body_name, body in bodies.items():
                    raw = body.Copy2(False)
                    copy = typed(raw, 'IBody2') or raw
                    if copy is None:
                        continue
                    array = placed.get(owner.get(body_name))
                    if array is not None and array != IDENTITY:
                        copy.ApplyTransform(utility.CreateTransform(array_r8(array)))
                    if owner.get(body_name) in riding:
                        moving.append((body_name, copy))
                    else:
                        others.append((body_name, [copy], _box([copy])))
                others.extend((label, [copy], _box([copy])) for label, copy in obstacles)
                parent = placed.get(joint['parent']) if joint['parent'] else None
                point, direction = axes[name]
                if parent is not None:
                    point, direction = _moved_axis(parent, point, direction)
                current = [start]

                def measure(position, moving=moving, others=others, point=point, direction=direction,
                            kind=joint['kind'], current=current):
                    delta = motion_array(kind, point, direction, position - current[0])
                    transform = utility.CreateTransform(array_r8(delta))
                    for _, copy in moving:
                        copy.ApplyTransform(transform)
                        memory.moved(copy)
                    current[0] = position
                    pairs = {}
                    overlap, clearance, nearest = measure_copies(doc, moving, others, ignored,
                                                                 options['min_clearance_mm'], pairs)
                    return {'overlap_mm3': overlap, 'clearance_mm': clearance, 'nearest': nearest,
                            'pairs': list(pairs.values())}

                def progress(done, total, label=f'motion {name}'):
                    if runtime is not None:
                        try:
                            runtime.record_progress(label, completed=done, total=total, unit='positions')
                        except Exception:
                            pass        # Telemetry never stops a check.
                found = sweep(joint['positions'], measure, options['min_clearance_mm'], progress=progress,
                              stop=stopper())
                answers.append({'joint': name, 'kind': joint['kind'],
                                **({'parent': joint['parent']} if joint['parent'] else {}),
                                'moving': [body for body, _ in moving],
                                'axis': {'point': [round(v, 6) for v in point],
                                         'direction': [round(v, 9) for v in direction]},
                                **found})
                moving = others = None
    finally:
        obstacles = None
    return {'motion': 'joints', 'passed': all(answer['passed'] for answer in answers), 'joints': answers,
            **({'pose': pose} if pose else {}),
            **({'documents': options['documents']} if options['documents'] else {}),
            'min_clearance_mm': options['min_clearance_mm'],
            **({'ignore': [list(pair) for pair in options['ignore']]} if options['ignore'] else {}),
            'method': 'copies of the bodies of each joint (and of the joints riding on it) turned or slid position by '
                      'position against copies of the other bodies (and of documents): ClosestDistance from the nearest '
                      'boxes on, and the Boolean intersection where bodies touch; the other joints held at pose; the '
                      'part does not move',
            'elapsed_ms': round((time.perf_counter() - started) * 1000)}
