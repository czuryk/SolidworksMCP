"""The revision of an assembly, the same while nothing in it changes, and what changed when it does not.

The revision hashed the update stamps of the parts and positions to 1e-7 mm. A rebuild that changes nothing moves a
component held by mates by a few nanometres and raises the stamps, so every rebuild gave another revision and the next
call answered STALE_REVISION. The revision now hashes what the parts are: a saved part by the content its last commit
described (its bytes for a part without a program), an unsaved one by its solids. Positions are compared with those
read last (revision_state.stable_revision): a difference below 0.0002 mm is the noise of the solver.
"""

from __future__ import annotations

import json
import os
from collections import OrderedDict
from pathlib import Path

from .com_utils import com_get, typed

PLACE_DIGITS = 4            # mm; rotation terms as mm at one metre from the origin
KEPT_CONTENTS = 48
_contents = OrderedDict()   # revision: content, to say what changed
_sidecars = OrderedDict()
_solids = OrderedDict()
_spelled = {}               # lower-case path: file name as SolidWorks spells it, for messages
COMMITTED = 'committed'     # solids_token of a part that was only rebuilt since its last commit


def _place(numbers):
    return None if numbers is None else [round(float(value) * 1000., PLACE_DIGITS) + 0. for value in numbers]


def _described(path):
    """{'native_file_sha256', 'revision'} of the sidecar of a part or an assembly, read again when the file changes."""
    file = Path(path).with_suffix('.shape.json')
    try:
        stat = file.stat()
    except OSError:
        return {}
    # The file index too: a sidecar is replaced as a whole (atomic_json_write), and two of them written within one tick
    # of the clock with one size are told apart by it.
    key = (str(file).lower(), stat.st_size, stat.st_mtime_ns, stat.st_ino)
    if key not in _sidecars:
        try:
            record = json.loads(file.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            record = {}
        _sidecars[key] = {'native_file_sha256': record.get('native_file_sha256'),
                          'revision': (record.get('observed') or {}).get('revision')}
        while len(_sidecars) > 1024:
            _sidecars.popitem(last=False)
    return _sidecars[key]


def file_token(path, fingerprint):
    """What a component file is: the revision of its last commit when the file is that commit, byte for byte or saved
    again without a change (keep_identity), else its bytes."""
    known = _described(path) if path else {}
    if known.get('revision') and known.get('native_file_sha256') == fingerprint:
        return 'content:' + known['revision']
    return fingerprint


def _only_rebuilt(model, path):
    """Whether a part marked as changed still is what its last commit wrote (a forced rebuild of all parts by
    feature_health marks every one of them)."""
    known = _described(path).get('revision')
    if not known:
        return False
    from .shape_observation import document_revision
    from .shape_parametric import read_record
    return document_revision(model, read_record(model)) == known


def solids_token(model, stamp):
    """The solids of a part (or the placed components of a subassembly) with unsaved changes, the same after a
    rebuild that changes none; COMMITTED for a part that is that of its last commit; None when they do not read (its
    update stamp then stands for them)."""
    from .revision_state import stable_revision
    path = str(com_get(model, 'GetPathName', default='') or '').lower()
    if not path:
        return None
    key = (path, tuple(stamp[:2]))
    if key in _solids:
        return _solids[key]
    try:
        if int(com_get(model, 'GetType', default=0) or 0) == 2:
            from .assembly_reading import _placed
            inside = typed(model, 'IAssemblyDoc') or model
            content = {'components': {str(com_get(item, 'Name2', default='') or ''): _place(_placed(item))
                                      for item in list(inside.GetComponents(False) or [])}}
        elif _only_rebuilt(model, path):
            _solids[key] = COMMITTED
            return COMMITTED
        else:
            bodies = {}
            for body in list((typed(model, 'IPartDoc') or model).GetBodies2(0, False) or []):
                native = typed(body, 'IBody2') or body
                values = native.GetMassProperties(1000.)
                bodies[str(com_get(body, 'Name'))] = [
                    int(com_get(body, 'GetFaceCount')), [], float(f'{float(values[3]) * 1e9:.7g}'),
                    float(f'{float(values[4]) * 1e6:.7g}'), [round(float(v) * 1000., 4) for v in values[:3]]]
            content = {'bodies': bodies}
        token = stable_revision({'path': 'unsaved:' + path, 'feature_count': stamp[1], **content})
    except Exception:
        token = None
    _solids[key] = token
    while len(_solids) > 256:
        _solids.popitem(last=False)
    return token


def content(path, state):
    """What the revision of an assembly describes, from assembly_reading.assembly_state."""
    files = {str(name).lower(): file_token(name, value) for name, value in state.get('files') or []}
    _spelled.update({str(name).lower(): os.path.basename(str(name)) for name, _ in state.get('files') or []})
    components = {}
    for name, key in state['components'].items():
        own = str(key[0]).lower()
        stamp = key[6] if len(key) > 6 else None
        if stamp is None or ((not stamp[2] or stamp[3:4] == (COMMITTED,)) and isinstance(files.get(own), str)):
            document = None                         # the file says what it is
        elif stamp[2] and len(stamp) > 3 and stamp[3]:
            document = ['unsaved', stamp[3]]
        else:
            document = list(stamp[:3])
        components[name] = [own, key[1], _place(key[2]), key[3], key[4], key[5], document]
        if len(key) > 8:
            components[name].append({str(child): _place(placed) for child, placed in key[8]})
    return {'path': str(path or '').lower(), 'configuration': state.get('configuration'),
            'feature_count': state.get('feature_count'), 'components': components, 'mates': state.get('mates'),
            'files': files}


def revision_of(path, state):
    from .revision_state import stable_revision
    described = content(path, state)
    revision = stable_revision(described)
    _contents[revision] = described
    _contents.move_to_end(revision)
    while len(_contents) > KEPT_CONTENTS:
        _contents.popitem(last=False)
    return revision


def observed_entry(path, state):
    """What the record of an assembly keeps of its commit (revision_state.observed_entry)."""
    from .revision_state import observed_entry as entry
    return entry(content(path, state))


def changes_since(revision, current):
    """What differs between the assembly an earlier answer of this process named and the current revision:
    {'files_changed', 'components_moved', 'components_added', 'components_removed', 'mates_changed'}; {} when the
    earlier state is not known here."""
    old, new = _contents.get(revision), _contents.get(current)
    if old is None or new is None:
        return {}
    from .revision_state import LENGTH_NOISE_MM, _agree
    before, after = old['components'], new['components']
    both = [name for name in after if name in before]
    files = {path for path in new['files'] if path in old['files'] and old['files'][path] != new['files'][path]}
    files |= {after[name][0] for name in both if before[name][6] != after[name][6]}
    found = {'files_changed': sorted(_spelled.get(path) or os.path.basename(path) for path in files),
             'components_moved': [name for name in both
                                  if not _agree(before[name][2], after[name][2], LENGTH_NOISE_MM)
                                  or not _agree(before[name][7:], after[name][7:], LENGTH_NOISE_MM)],
             'components_added': [name for name in after if name not in before],
             'components_removed': [name for name in before if name not in after],
             'components_changed': [name for name in both if before[name][1] != after[name][1]
                                    or before[name][3:6] != after[name][3:6]],
             'mates_changed': bool(old['mates'] != new['mates'])}
    return {key: value for key, value in found.items() if value}


def described_change(changes):
    """The words of changes_since for a message; '' without any."""
    words = {'files_changed': 'parts changed', 'components_moved': 'components moved',
             'components_added': 'components added', 'components_removed': 'components removed',
             'components_changed': 'components changed'}
    said = [f"{text}: {', '.join(changes[key][:6])}" + (f' and {len(changes[key]) - 6} more'
                                                        if len(changes[key]) > 6 else '')
            for key, text in words.items() if changes.get(key)]
    if changes.get('mates_changed'):
        said.append('mates changed')
    return '; '.join(said)
