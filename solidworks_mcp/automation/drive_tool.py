"""drive_mate: an open assembly moved by one of its mates, read and shown at every asked value, and put back.

The mechanism is driven once, in small steps; where every component stands at an asked value is noted, the mate goes back
to the value it had, and the pictures are then taken with the components moved in the view only (arranged_view). So the
pictures have one frame, and they never show an assembly that is still on its way.
"""

from __future__ import annotations

import math
import os
import re
from pathlib import Path

from ..shape_program import ProgramError
from .com_utils import com_get
from .motion_rules import MotionError

MAX_VALUES = 24
SHOWN_MM = .01                  # a component that went less far counts as standing
UNITS = {'angle': 'deg', 'distance': 'mm'}


def asked_values(values):
    """The list of values to stop at."""
    values = [values] if isinstance(values, (int, float)) and not isinstance(values, bool) else values
    if not isinstance(values, (list, tuple)) or not 1 <= len(values) <= MAX_VALUES or any(
            isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) for value in values):
        raise ProgramError('INVALID_ARGUMENT', f'values is a list of 1 to {MAX_VALUES} numbers (degrees or mm of the mate)',
                           argument='values')
    return [float(value) for value in values]


def check_range(program_mate, record, values, name):
    """Refuse a value outside of the range of the mate before anything moves."""
    from .mate_drive import drive_range
    if program_mate:
        low, high = drive_range(program_mate)
    else:
        low, high = record.get('limits_deg') or record.get('limits_mm') or (
            (0., 180.) if record.get('kind') == 'angle' else (0., math.inf))
    outside = [value for value in values if not low - 1e-6 <= value <= high + 1e-6]
    if outside:
        raise ProgramError('OUT_OF_RANGE', f'{outside[0]:g} is outside of {low:g} to {high:g}, the range of the mate '
                           f'{name!r}; nothing was moved', mate=name, limits=[low, None if math.isinf(high) else high])


def went(before, after):
    """(mm, degrees) between two placements: of the origin of the component, and of its turn."""
    from .assembly_transforms import transpose
    from .pose_checks import between
    columns = lambda array: transpose([list(array[k:k + 3]) for k in (0, 3, 6)])
    return math.dist(before[9:12], after[9:12]) * 1000., between(columns(before), columns(after))[1]


def movements(start, places, called):
    """[{component, mm, deg}] of the components that stand elsewhere, the farthest first."""
    from .mate_drive import moved_mm
    rows = []
    for name, first in start.items():
        far = moved_mm(first, places[name])
        if far > SHOWN_MM:
            mm, degrees = went(first, places[name])
            rows.append((far, {'component': called.get(name, name), 'mm': round(mm, 3), 'deg': round(degrees, 3)}))
    return [row for _, row in sorted(rows, key=lambda item: -item[0])]


def sheet(groups, path, unit):
    """One picture of all frames: a row for every view, a column for every value (at most five), the empty rim that all
    frames of a view share cut off. groups: [(view, [(value, picture path)])]. The record of the picture."""
    import hashlib

    from PIL import Image, ImageChops, ImageDraw

    from ..view_labels import font_of
    cell, font, gap = 420, font_of(16), 8
    columns = min(5, max(len(frames) for _, frames in groups))
    rows = []
    for view, frames in groups:
        images = []
        for _, file in frames:
            with Image.open(file) as source:
                images.append(source.convert('RGB'))
        rims = []
        for image in images:
            plain = Image.new('RGB', image.size, image.getpixel((2, 2)))
            box = ImageChops.difference(image, plain).convert('L').point(lambda v: 255 if v > 60 else 0).getbbox()
            rims.append(box or (0, 0, *image.size))
        width, height = images[0].size
        pad = round(.03 * max(width, height))
        window = (max(0, min(box[0] for box in rims) - pad), max(0, min(box[1] for box in rims) - pad),
                  min(width, max(box[2] for box in rims) + pad), min(height, max(box[3] for box in rims) + pad))
        cut = [image.crop(window) if image.size == (width, height) else image for image in images]
        for image in cut:
            image.thumbnail((cell, cell), Image.Resampling.LANCZOS)
        for start in range(0, len(cut), columns):
            rows.append([(f'{view}, {value:g} {unit}', image) for (value, _), image in
                         zip(frames[start:start + columns], cut[start:start + columns])])
    head = 26
    heights = [max(image.height for _, image in row) + head for row in rows]
    canvas = Image.new('RGB', (columns * (cell + gap) - gap, sum(heights) + gap * (len(rows) - 1)), (255, 255, 255))
    draw, top = ImageDraw.Draw(canvas), 0
    for row, height in zip(rows, heights):
        for index, (text, image) in enumerate(row):
            left = index * (cell + gap)
            draw.text((left + 4, top + head / 2.), text, fill=(20, 20, 20), font=font, anchor='lm')
            canvas.paste(image, (left, top + head))
        top += height + gap
    canvas.save(path)
    return {'view': 'sheet', 'path': str(path), 'size_px': list(canvas.size),
            'sha256': hashlib.sha256(Path(path).read_bytes()).hexdigest()}


def drive_assembly(automation, document_path, mate, values, step=None, views=None, cameras=None, directory=None,
                   width=900, display='current', hide=None, keep=False, expected_revision=None):
    """The data of drive_mate and its message."""
    from .assembly_mates import mate_record
    from .assembly_program import read_assembly_record
    from .assembly_reading import assembly_revision, is_assembly
    from .cancellation import stopper
    from .mate_drive import STEP, drive_mate
    from .shape_observation import normalize_views, require_target
    values = asked_values(values)
    if step is not None and (isinstance(step, bool) or not isinstance(step, (int, float)) or not step > 0):
        raise ProgramError('INVALID_ARGUMENT', 'step is a positive number (degrees or mm between two solved positions)',
                           argument='step')
    if not isinstance(mate, str) or not mate.strip():
        raise ProgramError('INVALID_ARGUMENT', 'mate is the name of a distance or an angle mate', argument='mate')
    wanted = None
    if views or cameras or directory:
        wanted = list(views or []) + list(cameras or []) or ['isometric']
        normalize_views(wanted)
    if directory is not None and not Path(directory).is_absolute():
        raise ProgramError('INVALID_PATH', 'directory is an absolute folder', argument='directory')
    doc, _, revision = require_target(automation, document_path, expected_revision or 'current', assembly=True)
    if not is_assembly(doc):
        raise ProgramError('ASSEMBLY_REQUIRED', 'drive_mate moves the components of an assembly', document=document_path)
    record = read_assembly_record(document_path) or {}
    program_mate = next((item for item in (record.get('program') or {}).get('mates') or [] if item['name'] == mate), None)
    native = mate_record(doc, mate)
    if native.get('kind') in STEP:
        check_range(program_mate, native, values, mate)
    called = {name: key for key, name in (record.get('names') or {}).items()}
    runtime = getattr(getattr(automation, '_runtime', None), 'record_progress', None)

    def progress(done, total):
        if runtime is not None:
            runtime('drive_mate', completed=done, total=total, mate=mate)
    was_unsaved = bool(com_get(doc, 'GetSaveFlag'))
    try:
        driven = drive_mate(automation, doc, mate, values, step, program_mate, keep=bool(keep), stop=stopper(),
                            progress=progress)
    except MotionError as exc:
        raise ProgramError(exc.code, str(exc), **{'mate': mate, **exc.details}) from None
    path, unit = driven['path'], UNITS[driven['kind']]
    start = path[0]['places']
    rows = [{'value': round(path[mark]['value'], 6), 'moved': movements(start, path[mark]['places'], called)}
            for mark in driven['marks']]
    data = {'document': str(document_path), 'mate': mate, 'unit': unit, 'start': round(path[0]['value'], 6),
            'solved_positions': len(path), 'positions': rows}
    problems = []
    if driven['jump']:
        jump = driven['jump']
        data['branch_jump'] = {**jump, 'component': called.get(jump['component'], jump['component'])}
        problems.append(f"the chain jumps to another branch at {jump['value']:g} {unit}")
    if driven['failed']:
        data['not_solved'] = driven['failed']
        problems.append(f"SolidWorks does not solve {driven['failed']['value']:g} {unit}: {driven['failed']['error']}")
    if driven['stopped']:
        data['stopped'] = driven['stopped']
        problems.append(f"stopped ({driven['stopped']}) after {len(rows)} of {len(values)} values")
    if driven['left']:
        data['not_put_back'] = [called.get(name, name) for name in driven['left']]
        problems.append('not back where they stood: ' + ', '.join(data['not_put_back'][:8]))
    if wanted and rows:
        data.update(_pictures(automation, doc, document_path, driven, rows, wanted, directory, width, display, hide, mate,
                              unit, progress))
    now = driven['solver'].places()
    data['stands_at'] = round(path[-1]['value'] if keep else path[0]['value'], 6)
    data['unsaved'] = bool(com_get(doc, 'GetSaveFlag'))
    if was_unsaved:
        data['unsaved_before'] = True
    data['revision'] = assembly_revision(automation, doc)
    if not keep and data['revision'] != revision and not driven['left']:
        data['revision_before'] = revision
    complete = not problems and len(rows) == len(values)
    text = f"{mate} driven to {', '.join(format(row['value'], 'g') for row in rows[:8]) or 'no value'} {unit}"
    text += f"; it stands at {data['stands_at']:g} {unit}" if keep else '; the assembly is as before' if not driven['left'] \
        else ''
    if keep and moved_since(start, now):
        text += ' and has unsaved changes: save_document keeps the position'
    return {**data, 'complete': complete}, '. '.join([text, *problems])


def moved_since(start, now):
    from .mate_drive import moved_mm
    return any(moved_mm(start[name], now[name]) > SHOWN_MM for name in start if name in now)


def _pictures(automation, doc, document_path, driven, rows, wanted, directory, width, display, hide, mate, unit,
              progress):
    """{'images': [the sheet], 'frames': [{value, view, path}], 'directory'} of the asked values, all in one frame."""
    from .arranged_view import arrangement, moved_box
    from .cancellation import cancelled
    from .motion_rules import compose
    from .pose_checks import inverse
    from .shape_observation import assembly_view_facts, observe, united
    path = driven['path']
    now = driven['solver'].places()
    away = {name: inverse(place) for name, place in now.items()}
    from .mate_drive import moved_mm
    moves = [{name: compose(place, away[name]) for name, place in path[mark]['places'].items()
              if moved_mm(now[name], place) > 1e-4} for mark in driven['marks']]
    hidden = arrangement(hide=hide)
    facts, _, _ = assembly_view_facts(automation, doc)
    boxes = []
    for deltas in moves:
        for fact in facts:
            box = [*fact['bbox']['min'], *fact['bbox']['max']]
            box = moved_box(box, deltas[fact['name']]) if fact['name'] in deltas else box
            boxes.append({'min': list(box[:3]), 'max': list(box[3:])})
    folder = Path(directory) if directory else Path(document_path).parent / 'observations'
    folder.mkdir(parents=True, exist_ok=True)
    label = re.sub(r'[^A-Za-z0-9_-]+', '_', mate).strip('_') or 'mate'
    groups, frames = {}, []
    for index, (row, deltas) in enumerate(zip(rows, moves)):
        if cancelled():
            break
        progress(index, len(rows))
        # An empty arrangement still goes through the same path: every picture is framed by all positions.
        shot = observe(automation, str(folder), document_path, 'current', None, wanted, width, None, False, False, None,
                       display, arrange=hidden, moves=deltas, frame_box=united(boxes))
        for frame in shot['images']:
            file = folder / f"{label}_{index + 1:02d}_{row['value']:g}_{frame['view']}.png"
            os.replace(frame['path'], file)
            frames.append({'value': row['value'], 'view': frame['view'], 'path': str(file)})
            groups.setdefault(frame['view'], []).append((row['value'], str(file)))
        try:
            Path(shot['directory']).rmdir()
        except OSError:
            pass
    picture = sheet(list(groups.items()), folder / f'{label}_sheet.png', unit) if groups else None
    return {'directory': str(folder), 'frames': frames, **({'images': [picture]} if picture else {})}
