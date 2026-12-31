"""A changed part tried in its assembly before it is built. No SolidWorks here.

A part of a car takes 5 to 14 minutes to build and its assembly up to 41 minutes to check, and only then did a new nose
turn out to hit the tower. execute_model_code(mode='analyze', document_path=<assembly>, part_programs={'Nose':
<program file>}, poses=['up', 'folded']) takes the assembly as its record says it stands, puts the exact draft of every
given program in the place of the built part (every instance of it) and measures only the pairs with such a part: the
overlaps with their volume and place, the clearances below NEAR_MM, and what each was with the part as built. The other
components are the drafts of the programs they were built by, or their meshes.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

from ..shape_program import ProgramError
from .motion_rules import MotionError, affine

NEAR_MM = .5                    # clearances up to this are listed
SAME_MM, SAME_SHARE = 1e-3, 1e-3
MAX_PARTS, MAX_ROWS = 16, 40


def _tree(program, top=None, prefix='', depth=0):
    """(label, component, its program, top-level component) of every component of the assembly, at every level."""
    from .assembly_program import read_assembly_record
    for component in program['components']:
        label, first = prefix + component['name'], top or component['name']
        yield label, component, program, first
        if component['path'].lower().endswith('.sldasm') and depth < 8:
            record = read_assembly_record(component['path'])
            if record is not None:
                yield from _tree(record['program'], first, label + '/', depth + 1)


def _files(program, wanted):
    """[{key, path, component, owner, labels, tops}] of the parts wanted names: a component (of a subassembly too), or the
    file of a part. Every place of the file changes with it."""
    from .assembly_program import part_key
    by_file = {}
    for label, component, owner, top in _tree(program):
        entry = by_file.setdefault(part_key(component['path']), {'component': component, 'owner': owner, 'labels': [],
                                                                 'tops': []})
        entry['labels'].append(label)
        if top not in entry['tops']:
            entry['tops'].append(top)
    found = {}
    for key in wanted:
        name = str(key)
        hit = [path for path, entry in by_file.items() if name in entry['labels']] or \
              [path for path, entry in by_file.items() if name in [label.split('/')[-1] for label in entry['labels']]] or \
              [path for path in by_file if name.lower() in (Path(path).name.lower(), Path(path).stem.lower(), path)]
        if len(hit) != 1:
            raise ProgramError('UNKNOWN_COMPONENT', f'part_programs: {name!r} is ' +
                               ('no component of the assembly and no file of its parts' if not hit else
                                'the name of several parts: name one by its file'), component=name,
                               known=sorted(label for entry in by_file.values() for label in entry['labels'])[:64])
        if not hit[0].endswith('.sldprt'):
            raise ProgramError('INVALID_ARGUMENT', f'part_programs: {name!r} is a subassembly; name a part', component=name)
        if hit[0] in found:
            raise ProgramError('INVALID_ARGUMENT', f'part_programs names {Path(hit[0]).name} twice', component=name)
        found[hit[0]] = {**by_file[hit[0]], 'key': key, 'path': hit[0]}
    return list(found.values())


def _text(value, folder, name):
    """The text of a shape program: its file (absolute, or from the folder of the assembly), or the text itself."""
    if not isinstance(value, str) or not value.strip():
        raise ProgramError('INVALID_ARGUMENT', f'part_programs: {name} takes the path of a shape program file')
    if '\n' in value or 'model.' in value:
        from ..program_include import ProgramText
        return ProgramText(value, folder=folder), None
    path = Path(value if os.path.isabs(value) else os.path.join(folder, value))
    if not path.is_file():
        raise ProgramError('CODE_FILE_NOT_FOUND', f'part_programs: the shape program of {name} does not exist: {path}',
                           component=name, path=str(path))
    from .shape_service import read_code_path
    return read_code_path(str(path)), str(path)


def _built_values(program, path):
    """The parameter values the built part was given: those of its asm.part_from_program, else those its record holds
    beside the defaults of its program."""
    from .assembly_program import part_of
    part = part_of(program, path)
    if part is not None:
        return dict(part.get('parameters') or {})
    import json
    try:
        record = json.loads(Path(path).with_suffix('.shape.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    return {name: item['value'] for name, item in ((record.get('program') or {}).get('parameters') or {}).items()
            if isinstance(item, dict) and 'value' in item and item['value'] != item.get('default')}


def _new_draft(program, component, text, name):
    """(draft, values, dropped names) of a new program in the place of a built part, with the pockets the assembly cuts
    into it."""
    from .assembly_program import _compiled, _drafted, _part_error, resolve_pockets
    values = _built_values(program, component['path'])
    try:
        declared = _compiled(text, {})['parameters']
        dropped = sorted(set(values) - set(declared))
        values = {key: value for key, value in values.items() if key in declared}
        pockets = [{key: value for key, value in pocket.items() if key != 'result'}
                   for pocket in program.get('pockets') or [] if pocket['host'] == component['name']]
        if pockets:
            part = {'component': component['name'], 'file': component['file'], 'path': component['path'],
                    'code': text, 'text': text, 'parameters': values}
            trial = {**program, 'parts': [part], 'pockets': pockets}
            resolve_pockets(trial)
            text = part['text']
        return _drafted(text, values), values, dropped
    except ProgramError as exc:
        raise _part_error({'component': name}, exc) from None


def _extent(found):
    box = found.get('box')
    return None if box is None else [round(box[i + 3] - box[i], 3) for i in range(3)]


def _volume(found):
    solid = found.get('solid')
    return None if solid is None else round(float(solid.volume()), 1)


def _pair(first, second, near_mm=None):
    """{overlap_mm3, at_mm, size_mm} or {clearance_mm} of two DraftSolids; None when their boxes lie farther apart than
    near_mm. An overlap thinner than pose_checks.THIN_MM is two surfaces that touch."""
    from .assembly_program import _solid_pair
    from .body_relations import box_distance
    from .pose_checks import THIN_MM, thickness
    if near_mm is not None and box_distance(first.box, second.box) > near_mm:
        return None
    volume, gap = _solid_pair(first, second)
    if volume > 0.:
        shared = first.solid ^ second.solid
        if thickness(shared) >= THIN_MM:
            box = [float(v) for v in shared.bounding_box()]
            return {'overlap_mm3': round(volume, 3), 'at_mm': [round((box[i] + box[i + 3]) / 2., 2) for i in range(3)],
                    'size_mm': [round(box[i + 3] - box[i], 2) for i in range(3)]}
        gap = 0.
    return {'clearance_mm': round(float(gap), 4)}


def _mated(program, replaced, old, new):
    """Warnings of ports, planes and axes a mate or a joint uses that the new programs move or no longer have."""
    from .assembly_program import entity_of
    found, seen = [], {}
    sides = [(mate['name'], mate[key]) for mate in program.get('mates') or [] for key in ('a', 'b', 'a2', 'b2')
             if isinstance(mate.get(key), dict)] + \
            [(joint['name'], joint['entity']) for joint in program.get('joints') or [] if joint.get('entity')]
    for user, side in sides:
        name = side.get('component')
        if name not in replaced or side.get('entity') not in ('port', 'plane', 'axis'):
            continue
        key = (name, side['entity'], side['name'])
        if key in seen:
            seen[key]['used_by'].append(user)
            continue
        roles = {'plane': ('plane',), 'axis': ('axis',)}.get(side['entity'], ('plane', 'axis'))
        before, after = ([entity_of(source[name]['entities'], side, role) for role in roles] for source in (old, new))
        if None in after:
            entry = {'code': 'MATE_ENTITY_MISSING', 'component': name, 'entity': side['entity'], 'name': side['name'],
                     'message': f"the new program of {name} has no {side['entity']} {side['name']!r}: the mates that use it "
                                'break in the build'}
        elif None in before:
            continue
        else:
            moved = max(_shift(first, second) for first, second in zip(before, after))
            if moved <= SAME_MM:
                continue
            entry = {'code': 'MATED_GEOMETRY_MOVED', 'component': name, 'entity': side['entity'], 'name': side['name'],
                     'moved_mm': round(moved, 4),
                     'message': f"the new program moves the {side['entity']} {side['name']!r} of {name}: the build moves what "
                                'is mated by it, and this answer leaves every component where it stands'}
        seen[key] = {**entry, 'used_by': [user]}
        found.append(seen[key])
    return found


def _shift(before, after):
    """How far a plane or an axis moved: along the normal of a plane, across an axis, and what its turn makes at 10 mm."""
    direction = 'normal' if 'normal' in before else 'direction'
    first, second = before[direction], after[direction]
    turn = sum((a - b) ** 2 for a, b in zip(first, second)) ** .5 * 10.
    step = [b - a for a, b in zip(before['point'], after['point'])]
    along = sum(a * b for a, b in zip(step, first))
    offset = abs(along) if direction == 'normal' else max(0., sum(v * v for v in step) - along ** 2) ** .5
    return max(offset, turn)


def _pose(poses, joints, pose):
    """{joint: value} of an asked pose: its joints, the name of an asm.pose, or {'pose': name} with joints that differ."""
    from .pose_program import pose_values
    if pose is None:
        return None
    if isinstance(pose, dict) and 'pose' in pose and 'pose' not in joints:
        rest = {key: value for key, value in pose.items() if key != 'pose'}
        return {**pose_values(poses, joints, str(pose['pose'])), **pose_values(poses, joints, rest)}
    return pose_values(poses, joints, pose)


def fit(record, document_path, part_programs, poses=None, near_mm=NEAR_MM, report=None):
    """The answer of analyze with part_programs: see the module."""
    from .assembly_program import DraftSolid, component_draft, draft_of, swapped_drafts
    from .cancellation import check as stop_here
    from .pose_checks import chained
    from .pose_program import draft_line, mechanism_of
    started = time.perf_counter()
    tell = report if report is not None else (lambda *args, **details: None)
    if not isinstance(part_programs, dict) or not 1 <= len(part_programs) <= MAX_PARTS:
        raise ProgramError('INVALID_ARGUMENT', f'part_programs is {{component: program file}} for 1 to {MAX_PARTS} parts',
                           argument='part_programs')
    program, placed = record['program'], record.get('placed') or {}
    folder = str(Path(document_path).parent)
    components = {item['name']: item for item in program['components']}
    where = {name: [float(v) for v in placed.get(name) or item['matrix']] for name, item in components.items()}
    files = _files(program, part_programs)
    old, new, parts, warnings, missing, drafts = {}, {}, [], [], [], {}
    for index, item in enumerate(files):
        key, component = item['key'], item['component']
        tell('part_drafts', index, len(files), unit='parts', part=str(key))
        text, source = _text(part_programs[key], folder, key)
        drafted, values, dropped = _new_draft(item['owner'], component, text, str(key))
        built = component_draft(component['path']) or draft_of(item['owner'], component)
        if drafted.get('solid') is None:
            raise ProgramError('DRAFT_WITHOUT_SOLID', f'part_programs: the draft of {key} has no solid to measure: build the '
                               'part and check the assembly', component=str(key))
        labels = item['labels']
        entry = {'component': labels[0], **({'instances': labels} if len(labels) > 1 else {}),
                 **({'code_path': source} if source else {}), 'extents_mm': _extent(drafted),
                 'volume_mm3': _volume(drafted), **({'parameters': values} if values else {}),
                 **({'parameters_dropped': dropped} if dropped else {}),
                 **({'estimated': True} if drafted.get('estimated') else {})}
        if built is not None and built.get('box') is not None:
            entry.update(was_extents_mm=_extent(built), was_volume_mm3=_volume(built))
        parts.append(entry)
        drafts[item['path']] = drafted
    nested = sorted({label.rsplit('/', 1)[0] for item in files for label in item['labels'] if '/' in label})
    if nested:
        warnings.append({'code': 'SUBASSEMBLY_AS_ONE', 'subassemblies': nested,
                         'message': 'a new part inside a subassembly is measured with what is outside of it; for its '
                                    'neighbours inside make the same call with document_path of the subassembly'})
    replaced = {top for item in files for top in item['tops']}
    before, after, rough = {}, {}, set()
    for name, component in components.items():
        built = component_draft(component['path']) or draft_of(program, component)
        drafted = built
        if name in replaced:
            with swapped_drafts(drafts):
                drafted = component_draft(component['path'])
            old[name], new[name] = built, drafted
        if drafted is None or drafted.get('solid') is None:
            if drafted is None or drafted.get('box') is not None or not drafted.get('entities'):
                missing.append(name)
            continue
        if drafted.get('estimated'):
            rough.add(name)
        after[name] = DraftSolid(drafted['solid'].transform(affine(where[name])))
        before[name] = after[name] if name not in replaced else (
            DraftSolid(built['solid'].transform(affine(where[name]))) if built and built.get('solid') is not None else None)
    if program.get('mates') or program.get('joints'):
        warnings += _mated(program, replaced, {name: old[name] or {'entities': {}} for name in replaced}, new)
    ignored = {tuple(sorted(pair)) for check in program.get('checks') or [] for pair in check.get('ignore') or ()}
    names = list(after)
    pairs = [(a, b) for i, a in enumerate(names) for b in names[i + 1:] if {a, b} & replaced]
    asked = [None] if poses is None else list(poses)
    if poses is not None and (not isinstance(poses, (list, tuple)) or not 1 <= len(poses) <= 16):
        raise ProgramError('INVALID_ARGUMENT', 'poses is a list of 1 to 16 poses: {joint: value} or names of asm.pose',
                           argument='poses')
    joints = {joint['name']: joint for joint in program.get('joints') or []}
    values = [_pose(program.get('poses') or {}, joints, pose) for pose in asked]
    mechanism = back = None
    if any(values):
        def line_of(joint):
            line = draft_line(program, joint)
            if line is None:
                raise ProgramError('JOINT_AXIS_UNKNOWN', f"the axis of the joint {joint['name']} is in no program: give it as "
                                   '((point), (direction))', joint=joint['name'])
            return line
        try:
            mechanism = mechanism_of(program, {'poses': [value for value in values if value]}, line_of)
            back = chained(mechanism.deltas(mechanism.settle({name: item['matrix'] for name, item in components.items()},
                                                             where)))
        except MotionError as exc:
            raise ProgramError(exc.code, str(exc), **exc.details) from None
    answers = []
    for index, (pose, value) in enumerate(zip(asked, values)):
        deltas = back(mechanism.deltas(value)) if value and mechanism is not None else {}
        move = lambda items: {name: item.moved(affine(deltas[name])) if name in deltas and item is not None else item
                              for name, item in items.items()}
        now, was = move(after), move(before)
        rows = {'overlaps': [], 'clearances': [], 'gone': []}
        for done, (a, b) in enumerate(pairs):
            if done % 16 == 0:
                stop_here('the next pair of the fit')
                tell('part_fit', index * len(pairs) + done, len(asked) * len(pairs), unit='pairs')
            found = _pair(now[a], now[b], near_mm)
            earlier = None if was[a] is None or was[b] is None else _pair(
                was[a], was[b], near_mm if found is None or 'overlap_mm3' not in found and found['clearance_mm'] > near_mm
                else None)
            _row(rows, a, b, found, earlier, near_mm, ignored, rough)
        rows['overlaps'].sort(key=lambda row: -row['overlap_mm3'])
        rows['clearances'].sort(key=lambda row: row['clearance_mm'])
        fresh = [row for row in rows['overlaps'] if not row.get('ignored') and row['change'] in ('new', 'larger')]
        label = pose if isinstance(pose, str) else pose['pose'] if pose and set(pose) == {'pose'} else value
        answers.append({**({'pose': label} if pose is not None else {}),
                        'fits': not fresh, 'new_or_larger_overlaps': len(fresh),
                        **{key: items[:MAX_ROWS] for key, items in rows.items() if items},
                        **{f'{key}_count': len(items) for key, items in rows.items() if len(items) > MAX_ROWS}})
    answer = {'parts': parts, 'pairs_measured': len(pairs), 'near_mm': near_mm, 'fits': all(item['fits'] for item in answers),
              **({'poses': answers} if poses is not None else {key: value for key, value in answers[0].items()
                                                               if key != 'fits'}),
              'warnings': warnings, 'method': 'the exact drafts (manifold3d) of the new programs where the parts stand in the '
              'built assembly, against the drafts or meshes of the other components; nothing was built',
              'elapsed_ms': round((time.perf_counter() - started) * 1000)}
    if missing:
        answer['not_measured'] = missing
    if rough:
        answer['estimated'] = sorted(rough)[:32]
        answer['estimated_note'] = ('the drafts of these parts are approximate (fillets, smooth spans, bent tubes are drawn a '
                                    'little too large): overlaps and clearances of a few hundredths of a mm with them are '
                                    'not certain')
    return answer


def _row(rows, a, b, found, earlier, near_mm, ignored, rough):
    """One measured pair into the rows of a pose, with what it was with the part as built."""
    pair = {'a': a, 'b': b, **({'estimated': True} if {a, b} & rough else {}),
            **({'ignored': True} if tuple(sorted((a, b))) in ignored else {})}
    was_volume = (earlier or {}).get('overlap_mm3')
    was = {} if earlier is None else {'was_overlap_mm3': was_volume} if was_volume else {
        'was_clearance_mm': earlier['clearance_mm']}
    if found is not None and 'overlap_mm3' in found:
        same = was_volume is not None and abs(found['overlap_mm3'] - was_volume) <= max(.01, SAME_SHARE * was_volume)
        change = 'same' if same else 'new' if not was_volume else 'larger' if found['overlap_mm3'] > was_volume else 'smaller'
        rows['overlaps'].append({**pair, **found, **was, 'change': change})
        return
    if was_volume:
        rows['gone'].append({**pair, **was, **({'clearance_mm': found['clearance_mm']} if found else {})})
        return
    if found is not None and found['clearance_mm'] <= near_mm:
        rows['clearances'].append({**pair, **found, **was})
