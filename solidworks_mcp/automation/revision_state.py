"""What a revision is made of, kept beside the part, and why it changed.

The revision of an unchanged document changed. A revision hashes rounded numbers, and
a number that lies on a rounding step falls to either side of it after a rebuild; rounding coarser only moves the
step. The last state read is therefore kept: a new state that differs from it by less than the noise of a rebuild is
the same state and answers the same revision. The state of the last commit also goes into the sidecar (observed), so
a file can be compared with an answer, another process knows it, and get_model_context(detail='revision',
explain=true) names what changed.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import math
import os
from pathlib import Path

LENGTH_NOISE_MM = 2e-4       # extents and centres of the same solids after a rebuild
SHARE_NOISE = 1e-6           # volume and area
KEPT_STATES = 64
_states = {}


def digest(state):
    return hashlib.sha256(json.dumps(state, sort_keys=True).encode()).hexdigest()


def _key(state):
    return str((state or {}).get('path') or '').lower()


def _numbers_agree(old, new, length):
    if isinstance(old, bool) or isinstance(new, bool) or not isinstance(old, (int, float)) or \
            not isinstance(new, (int, float)):
        return old == new
    if isinstance(old, int) and isinstance(new, int):
        return old == new
    if not (math.isfinite(old) and math.isfinite(new)):
        return False
    return abs(old - new) <= (length if length else max(SHARE_NOISE * max(abs(old), abs(new)), 1e-9))


def _agree(old, new, length):
    if isinstance(old, dict) and isinstance(new, dict):
        return old.keys() == new.keys() and all(_agree(old[key], new[key], length) for key in old)
    if isinstance(old, (list, tuple)) and isinstance(new, (list, tuple)):
        return len(old) == len(new) and all(_agree(a, b, length) for a, b in zip(old, new))
    return _numbers_agree(old, new, length)


def body_changes(old, new):
    """{body: what changed} between two maps of body fingerprints [faces, extents, volume, area, centre]."""
    changes = {}
    for name in sorted(set(old) | set(new)):
        a, b = old.get(name), new.get(name)
        if a is None or b is None:
            changes[name] = ['added' if a is None else 'removed']
            continue
        if not (isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)) and len(a) == len(b) == 5):
            if a != b:
                changes[name] = ['changed']
            continue
        parts = [label for label, x, y, length in (
            ('faces', a[0], b[0], 0), ('extents', a[1], b[1], LENGTH_NOISE_MM), ('volume', a[2], b[2], 0),
            ('area', a[3], b[3], 0), ('centre', a[4], b[4], LENGTH_NOISE_MM)) if not _agree(x, y, length)]
        if parts:
            changes[name] = parts
    return changes


def differences(old, new):
    """What two states of a document differ in beyond the noise of a rebuild: {part of the state: details}."""
    found = {}
    for key in sorted(set(old) | set(new)):
        a, b = old.get(key), new.get(key)
        if a == b:
            continue
        if key == 'bodies' and isinstance(a, dict) and isinstance(b, dict):
            bodies = body_changes(a, b)
            if bodies:
                found[key] = dict(list(bodies.items())[:24])
        elif key == 'components' and isinstance(a, (dict, list)) and isinstance(b, (dict, list)):
            if not _agree(a, b, LENGTH_NOISE_MM):
                found[key] = 'changed'
        elif key == 'path' and str(a).lower() == str(b).lower():
            continue
        elif not _agree(a, b, 0):
            found[key] = {'from': a, 'to': b} if len(json.dumps([a, b], default=str)) < 400 else 'changed'
    return found


def sidecar_of(path):
    """The sidecar of a program part or assembly (its JSON), or None."""
    try:
        path = Path(path)
        if path.suffix.lower() not in {'.sldprt', '.sldasm'}:
            return None
        return json.loads(path.with_suffix('.shape.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None


def last_state(path):
    """{'revision', 'state'} read last for a document: in this process, else at its last commit; None without."""
    key = str(path or '').lower()
    if not key:
        return None
    if key not in _states:
        observed = (sidecar_of(path) or {}).get('observed')
        if not isinstance(observed, dict) or not isinstance(observed.get('state'), dict):
            return None
        remember(observed['state'], observed.get('revision'))
    return _states.get(key)


def remember(state, revision):
    key = _key(state)
    if key:
        _states.pop(key, None)
        _states[key] = {'revision': revision, 'state': state}
        while len(_states) > KEPT_STATES:
            _states.pop(next(iter(_states)))


def stable_revision(state):
    """The revision of a state: its hash, or the revision of the last state of the document when only noise differs."""
    revision = digest(state)
    try:
        last = last_state(state.get('path'))
        if last and last['revision'] != revision and last['revision'] and not differences(last['state'], state):
            return last['revision']
    except Exception:
        return revision
    if not last or last['revision'] != revision:
        remember(state, revision)
    return revision


def observed_entry(state):
    """What the sidecar keeps of a commit: the revision its answer names, the state behind it and the time."""
    return {'revision': stable_revision(state), 'state': state,
            'at': datetime.datetime.now().isoformat(timespec='seconds')}


def committed_bytes(path, checksum=None):
    """Whether the file is, byte for byte, the one the last commit of this server wrote."""
    stored = (sidecar_of(path) or {}).get('native_file_sha256')
    if not stored or not os.path.isfile(path):
        return False
    return stored == (checksum or hashlib.sha256(Path(path).read_bytes()).hexdigest())


def explain(path, state):
    """The parts of a revision and what changed since the last commit of the part."""
    observed = (sidecar_of(path) or {}).get('observed') or {}
    answer = {'revision': stable_revision(state), 'state': state}
    if observed.get('state'):
        changed = differences(observed['state'], state)
        answer.update(committed_revision=observed.get('revision'), committed_at=observed.get('at'),
                      changed=changed, note='nothing but the noise of a rebuild differs from the last commit'
                      if not changed else 'changed since the last commit of this server')
    else:
        answer['note'] = 'the sidecar keeps no state yet (it is written by create and edit from 6.46.0rc68 on)'
    return answer
