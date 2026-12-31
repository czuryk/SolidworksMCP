"""Kept states of a part or an assembly: the list with dates, pinned ones and the state a revert asks for.

The edit history keeps the last three states: after four edits the state before the task was gone, so archives were
kept by hand. A pinned state lies in a folder of its own and is never pushed out; mode="revert" with to=<label or id>
puts it back without using it up, and what was there goes into the history, so a plain revert undoes the step.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import time
import uuid
from pathlib import Path

from ..shape_program import ProgramError

PINNED = 'pinned'
LABEL_LIMIT = 80


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def history_of(path):
    """The history folder of a part or an assembly (the same place for both)."""
    return Path(path).parent / '.solidworks-mcp-history' / Path(path).stem


def _entries(folder, suffix):
    if not folder.is_dir():
        return []
    return sorted((entry for entry in folder.glob('*' + suffix)
                   if entry.stem.split('-')[0].isdigit() and entry.with_suffix('.shape.json').is_file()),
                  key=lambda entry: int(entry.stem.split('-')[0]))


def _suffix(path):
    return '.SLDASM' if Path(path).suffix.lower() == '.sldasm' else '.SLDPRT'


def pin_file(entry):
    return Path(entry).with_suffix('.pin.json')


def _pin_of(entry):
    try:
        return json.loads(pin_file(entry).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}


def pinned_entries(path):
    """[(label, entry)] of the pinned states, oldest first."""
    return [(str(_pin_of(entry).get('label') or entry.stem), entry)
            for entry in _entries(history_of(path) / PINNED, _suffix(path))]


def kept_entries(path):
    """The entries an edit or a replace left, oldest first."""
    return _entries(history_of(path), _suffix(path))


def _record(entry):
    try:
        found = json.loads(Path(entry).with_suffix('.shape.json').read_text(encoding='utf-8'))
        return found if isinstance(found, dict) else {}
    except (OSError, ValueError):
        return {}


def _described(entry, current):
    record = _record(entry)
    values = {name: item.get('value') for name, item in
              ((record.get('program') or {}).get('parameters') or {}).items() if isinstance(item, dict)}
    now = {name: item.get('value') for name, item in
           ((current.get('program') or {}).get('parameters') or {}).items() if isinstance(item, dict)}
    changed = {name: value for name, value in values.items() if name in now and now[name] != value}
    from ..program_include import same_source
    return {'saved_at': time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(entry.stat().st_mtime)),
            'size_mb': round(entry.stat().st_size / 1e6, 2),
            'same_program': same_source(record, current),
            **({'parameters': changed} if changed else {})}


def states(path):
    """Every kept state, newest last: {id, saved_at, size_mb, same_program (as now), parameters that differ from now,
    label and pinned_at of a pinned one}."""
    current = _record(path)
    found = [{'id': entry.stem.split('-')[0], **_described(entry, current)} for entry in kept_entries(path)]
    for label, entry in pinned_entries(path):
        found.append({'id': 'pin-' + entry.stem.split('-')[0], 'label': label,
                      'pinned_at': _pin_of(entry).get('pinned_at'), **_described(entry, current)})
    return found


def find_state(path, to):
    """The kept entry that to names: the label of a pinned state (the newest when two bear it) or an id."""
    if not isinstance(to, str) or not to.strip():
        raise ProgramError('INVALID_ARGUMENT', 'to is the label or the id of a kept state', argument='to')
    wanted = to.strip()
    labelled = [entry for label, entry in pinned_entries(path) if label.casefold() == wanted.casefold()]
    if labelled:
        return labelled[-1]
    number = re.fullmatch(r'(pin-)?0*(\d+)', wanted)
    if number:
        pool = [entry for _, entry in pinned_entries(path)] if number.group(1) else kept_entries(path)
        for entry in pool:
            if int(entry.stem.split('-')[0]) == int(number.group(2)):
                return entry
    raise ProgramError('NO_HISTORY', f'No kept state is called {wanted!r}', to=wanted,
                       states=[{key: item[key] for key in ('id', 'label', 'saved_at') if key in item}
                               for item in states(path)])


def _next_number(folder, suffix):
    found = _entries(folder, suffix)
    return int(found[-1].stem.split('-')[0]) + 1 if found else 1


def pin_state(path, label, state=None):
    """Copy the saved document (or a kept state) to the pinned ones; the entry. An assembly takes the files of the
    parts its program builds along: a revert to it puts them back too."""
    path = Path(path)
    label = ' '.join(str(label).split())
    if not label or len(label) > LABEL_LIMIT:
        raise ProgramError('INVALID_ARGUMENT', f'pin is a label of 1 to {LABEL_LIMIT} characters', argument='pin')
    if any(name.casefold() == label.casefold() for name, _ in pinned_entries(path)):
        raise ProgramError('INVALID_ARGUMENT', f'A state is already pinned as {label!r}: choose another label or remove '
                           'that one (unpin)', argument='pin')
    source = path if state is None else find_state(path, state)
    record = _record(source)
    if not record.get('program'):
        raise ProgramError('NATIVE_MAPPING_MISSING', 'Only a part or an assembly made by a program has kept states '
                           '(.shape.json beside it); create_checkpoint keeps any part', document_path=str(path))
    folder = history_of(path) / PINNED
    folder.mkdir(parents=True, exist_ok=True)
    suffix = _suffix(path)
    entry = folder / f'{_next_number(folder, suffix):08d}-{uuid.uuid4().hex[:8]}{suffix}'
    try:
        shutil.copyfile(source, entry)
        if suffix == '.SLDPRT':
            record['native_file_sha256'] = _sha(entry)
        from .runtime import atomic_json_write
        atomic_json_write(str(entry.with_suffix('.shape.json')), record)
        if suffix == '.SLDASM':
            _keep_parts(source if state is not None else None, record, entry)
        atomic_json_write(str(pin_file(entry)), {'label': label, 'pinned_at': time.strftime('%Y-%m-%d %H:%M:%S')})
    except BaseException:
        drop_state(entry)
        raise
    return entry


def _keep_parts(source, record, entry):
    """The part files of the part programs of an assembly beside its pinned state (the manifest a revert reads)."""
    from .assembly_parts import _keep_copies, manifest_path, read_manifest
    kept = {}
    if source is not None:
        # A state of the history: the copies its own edit left are older than the files on the disk.
        for item in (read_manifest(source) or {}).get('rebuilt') or []:
            kept[item['path']] = {'component': item['component'], 'path': item['path'], 'from': item['copy'],
                                  'sidecar': item.get('sidecar')}
    parts = [part for part in (record.get('program') or {}).get('parts') or []
             if part.get('path') and Path(part['path']).is_file()]
    copies = _keep_copies(entry, parts)
    for item in copies:
        older = kept.get(item['path'])
        if older:
            shutil.copyfile(older['from'], item['copy'])
            item['sha256_before'] = _sha(item['copy'])
            if older.get('sidecar') and item.get('sidecar'):
                shutil.copyfile(older['sidecar'], item['sidecar'])
    manifest_path(entry).write_text(json.dumps({'rebuilt': copies, 'built': []}, indent=1), encoding='utf-8')


def drop_state(entry):
    """Remove an entry with everything that belongs to it."""
    entry = Path(entry)
    shutil.rmtree(str(entry) + '.parts', ignore_errors=True)
    for stale in (entry, entry.with_suffix('.shape.json'), entry.with_suffix('.parts.json'), pin_file(entry)):
        try:
            stale.unlink()
        except OSError:
            pass


class StateHistoryOperations:
    """history (expert tool): the kept states of a part or an assembly made by a program."""

    def history(self, document_path, pin=None, state=None, unpin=None):
        try:
            path = Path(document_path) if isinstance(document_path, str) else Path('')
            if not path.is_absolute() or path.suffix.lower() not in ('.sldprt', '.sldasm') or not path.is_file():
                raise ProgramError('INVALID_PATH', 'document_path is the absolute path of a saved .SLDPRT or .SLDASM',
                                   argument='document_path')
            if state is not None and pin is None:
                raise ProgramError('INVALID_ARGUMENT', 'state names the kept state that pin keeps for good',
                                   argument='state')
            answer, message = {}, None
            if unpin is not None:
                entry = next((entry for label, entry in pinned_entries(path)
                              if label.casefold() == str(unpin).strip().casefold()), None)
                if entry is None:
                    raise ProgramError('NO_HISTORY', f'No state is pinned as {str(unpin)!r}',
                                       pinned=[label for label, _ in pinned_entries(path)])
                drop_state(entry)
                answer['unpinned'], message = str(unpin).strip(), f'{str(unpin).strip()!r} is no longer kept'
            if pin is not None:
                entry = pin_state(path, pin, state)
                label = _pin_of(entry)['label']
                answer['pinned'] = {'label': label, 'id': 'pin-' + entry.stem.split('-')[0]}
                message = (f'The saved state is kept as {label!r}: execute_model_code(mode="revert", to={label!r}) '
                           'puts it back')
            found = states(path)
            from .shape_service import HISTORY_DEPTH
            return self._result(True, message or f'{len(found)} kept state(s)', data={
                'document': str(path), **answer, 'states': found, 'edits_kept': HISTORY_DEPTH})
        except ProgramError as exc:
            return self._error(exc.code, str(exc), details=exc.details or None)
        except OSError as exc:
            return self._error('HISTORY_FAILED', f'The kept states could not be read or written: {exc}')
