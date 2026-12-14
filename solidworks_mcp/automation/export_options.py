"""Exports with temporary SolidWorks options: coloured STEP, named 3MF objects, STL, saved copies.

System options (ISldWorks user preferences) are set for one export, read back, and restored in
finally. PreferenceScope writes the original values to a journal on disk before the first change,
so options changed by a process that died are restored later (replay_preference_journals, run
before options change again and on connect). A restore puts an original back only while the
option still holds a value this server set. Constants come from swconst.tlb by name; the numeric
values seen on SW2026 are the fallback.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import shutil
import tempfile
import threading
import time
import uuid
import weakref
import zipfile
from contextlib import contextmanager
from pathlib import Path

from ..shape_program import ProgramError
from . import abandoned
from .com_utils import resolve_solidworks_constant, typed
from .runtime import atomic_json_write

logger = logging.getLogger(__name__)

STEP_APPEARANCE = {'swStepAP': 214, 'swStepExportFaceEdgeProps': True, 'swStepExportAppearances': True}
THREE_MF_APPEARANCE = {'sw3MFAppearances': True}
FALLBACK_IDS = {'swStepAP': 75, 'swStepExportFaceEdgeProps': 397, 'swStepExportAppearances': 787,
                'sw3MFAppearances': 636,
                # Tools > Options > Export > STL and the enums they take (swconst on SW2026).
                'swSTLDeviation': 2, 'swSTLAngleTolerance': 3, 'swSTLQuality': 78, 'swExportStlUnits': 211,
                'swSTLBinaryFormat': 69, 'swSTLShowInfoOnSave': 70, 'swSTLDontTranslateToPositive': 71,
                'swSTLComponentsIntoOneFile': 72, 'swSTLCheckForInterference': 73, 'swSTLPreview': 191,
                'swSTLQuality_Coarse': 1, 'swSTLQuality_Fine': 2, 'swSTLQuality_Custom': 3,
                'swMM': 0, 'swCM': 1, 'swMETER': 2, 'swINCHES': 3, 'swFEET': 4,
                'sw3MFMaterials': 637, 'sw3MFDecals': 638, 'sw3MFShowInfoOnSave': 643}
JOURNAL_SCHEMA = 'solidworks-mcp/preference-journal/v1'


def constant(name):
    if isinstance(name, int):
        return name
    try:
        return resolve_solidworks_constant(name)
    except Exception:
        if name in FALLBACK_IDS:
            return FALLBACK_IDS[name]
        raise ProgramError('UNKNOWN_CONSTANT', f'SolidWorks constant {name} is unavailable')


def journal_directory():
    """Where changed system options wait for their restoration: one file per open scope."""
    return Path(os.environ.get('LOCALAPPDATA') or tempfile.gettempdir()) / 'SolidworksMCP' / 'preference-journal'


def _kind(value):
    if isinstance(value, bool):
        return 'toggle'
    if isinstance(value, int):
        return 'int'
    return 'double'


def _same(kind, a, b):
    if a is None or b is None:
        return False
    if kind == 'toggle':
        return bool(a) == bool(b)
    if kind == 'int':
        return int(a) == int(b)
    return math.isclose(float(a), float(b), rel_tol=1e-6, abs_tol=1e-15)


def _read(native, kind, ident):
    if kind == 'toggle':
        return bool(native.GetUserPreferenceToggle(ident))
    if kind == 'int':
        return int(native.GetUserPreferenceIntegerValue(ident))
    return float(native.GetUserPreferenceDoubleValue(ident))


def _write(native, kind, ident, value):
    if kind == 'toggle':
        native.SetUserPreferenceToggle(ident, bool(value))
    elif kind == 'int':
        native.SetUserPreferenceIntegerValue(ident, int(value))
    else:
        native.SetUserPreferenceDoubleValue(ident, float(value))


def _owner():
    from .session_identity import OWN_PROCESS
    return {'pid': OWN_PROCESS['pid'], 'created_at': OWN_PROCESS['created_at']}


def _restore_entries(native, entries):
    """Put back every original value an option still holds ours for: (restored, kept, failed).

    Entries are written back in reverse order of application and verified only after all writes:
    one write can change another option (an STL deviation switches the STL quality to Custom,
    the quality Fine recomputes deviation and angle from the model). kept lists options someone
    changed after us: their value stays. failed lists options that could not be read, written or
    verified: their journal entry stays for a later replay.
    """
    decisions = []
    for entry in reversed(list(entries)):
        kind, ident, name = entry['kind'], int(entry['ident']), entry['name']
        try:
            current = _read(native, kind, ident)
            if any(_same(kind, current, value) for value in entry.get('ours') or []):
                # Ours (also when it only rounds to the original): the exact original goes back.
                _write(native, kind, ident, entry['original'])
                decisions.append((entry, 'written', None))
            elif _same(kind, current, entry['original']):
                decisions.append((entry, 'unchanged', None))
            else:
                decisions.append((entry, 'kept', current))
        except Exception as exc:
            logger.warning('System option %s was not restored: %s', name, exc)
            decisions.append((entry, 'failed', None))
    restored, kept, failed, derived = [], [], [], []
    for entry, decision, current in decisions:
        name = entry['name']
        if decision == 'kept':
            kept.append({'name': name, 'current': current, 'original': entry['original']})
            continue
        if decision == 'failed':
            failed.append(name)
            continue
        if entry.get('derived_from'):
            # Its original was computed by SolidWorks from another option (an STL deviation under
            # Fine quality): restoring that option recomputes it; decided below.
            derived.append(entry)
            continue
        try:
            final = _read(native, entry['kind'], int(entry['ident']))
        except Exception as exc:
            logger.warning('System option %s could not be read back: %s', name, exc)
            failed.append(name)
            continue
        (restored if _same(entry['kind'], final, entry['original']) else failed).append(name)
    for entry in derived:
        source = entry['derived_from']
        (restored if source in restored else failed).append(entry['name'])
    return restored, kept, failed


def _own_journal(owner):
    own = _owner()
    if owner.get('pid') != own['pid']:
        return False
    if own['created_at'] is None or owner.get('created_at') is None:
        return True
    return abs(float(owner['created_at']) - float(own['created_at'])) < 1e-3


def replay_preference_journals(app):
    """Restore the system options that MCP processes which have exited left changed.

    Journals of running processes (this one included) are left alone. Returns one record per
    replayed journal: {journal, owner_pid, purpose, restored, kept_user_change, failed}.
    """
    directory = journal_directory()
    if not directory.is_dir():
        return []
    from .session_identity import process_alive
    native, results = None, []
    for path in sorted(directory.glob('*.json')):
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError) as exc:
            logger.warning('Unreadable preference journal %s: %s', path, exc)
            continue
        if not isinstance(data, dict) or data.get('schema') != JOURNAL_SCHEMA:
            continue
        owner = data.get('owner') or {}
        # 6.46.0rc53: the journal of a thread a forced restart left behind is replayed here, by the live thread, as
        # one of an exited process: that thread restores nothing itself.
        if not data.get('abandoned') and (_own_journal(owner) or
                                          process_alive(owner.get('pid'), owner.get('created_at'))):
            continue
        native = native or typed(app, 'ISldWorks') or app
        entries = [entry for entry in data.get('entries') or [] if isinstance(entry, dict)]
        restored, kept, failed = _restore_entries(native, entries)
        try:
            if failed:
                data['entries'] = [entry for entry in entries if entry['name'] in failed]
                data['replay_failed_at'] = time.time()
                atomic_json_write(path, data)
            else:
                path.unlink()
        except OSError as exc:
            logger.warning('Preference journal %s could not be updated: %s', path, exc)
        record = {'journal': path.name, 'owner_pid': owner.get('pid'), 'purpose': data.get('purpose'),
                  'restored': restored, 'kept_user_change': kept, 'failed': failed}
        logger.warning('System options left changed by exited MCP process %s: %s', owner.get('pid'), record)
        results.append(record)
    return results


class PreferenceScope:
    """System options changed for a while: journaled on disk before the change, restored after it.

    Only options whose value differs are changed. Every entry keeps the original value and the
    values this scope set ('ours'), so restore() and a later replay know whether the option
    still holds ours. Journals of exited processes are replayed first: otherwise their changed
    values would be journaled here as originals.
    """

    def __init__(self, app, purpose='export'):
        self.native = typed(app, 'ISldWorks') or app
        self.purpose = purpose
        self.entries = []
        self.applied = {}
        self.requested = {}
        self.derived = {}
        self.path = None
        self.created_at = time.time()
        self.abandoned = False
        self.thread = threading.get_ident()
        self.recovered = replay_preference_journals(app)
        with _scopes_lock:
            _scopes.setdefault(self.thread, weakref.WeakSet()).add(self)

    def _journal(self):
        if self.path is None:
            self.path = journal_directory() / f'{os.getpid()}-{uuid.uuid4().hex[:12]}.json'
        atomic_json_write(self.path, {'schema': JOURNAL_SCHEMA, 'owner': _owner(), 'purpose': self.purpose,
                                      'created_at': self.created_at, 'entries': self.entries,
                                      **({'abandoned': True} if self.abandoned else {})})

    def holds(self, name, value):
        """Whether the option was last set to value or read back as value (no COM call)."""
        kind = _kind(value)
        return ((name in self.requested and _same(kind, self.requested[name], value)) or
                (name in self.applied and _same(kind, self.applied[name], value)))

    def read(self, name, kind):
        return _read(self.native, kind, constant(name))

    def _entry(self, name, ident, kind, current):
        entry = next((item for item in self.entries if item['name'] == name), None)
        if entry is None:
            entry = {'name': name, 'ident': int(ident), 'kind': kind, 'original': current,
                     'ours': [], 'applied': None}
            if name in self.derived:
                entry['derived_from'] = self.derived[name]
            self.entries.append(entry)
        return entry

    def expect(self, name, value, derived=()):
        """name will turn to value as a side effect of later writes (and is not written itself).

        Its original is journaled before those writes, so it is restored after them. When it
        differs, the options in derived get their originals from it (SolidWorks recomputes them
        when it is restored) and count as restored with it.
        """
        ident, kind = constant(name), _kind(value)
        current = _read(self.native, kind, ident)
        if _same(kind, current, value):
            return current
        entry = self._entry(name, ident, kind, current)
        if not any(_same(kind, value, item) for item in entry['ours']):
            entry['ours'].append(value)
        for other in derived:
            self.derived[other] = name
            for item in self.entries:
                if item['name'] == other:
                    item.setdefault('derived_from', name)
        self._journal()
        return current

    def observe(self, name, kind):
        """Read an option changed as a side effect and record its value as ours."""
        back = _read(self.native, kind, constant(name))
        self.applied[name] = back
        for entry in self.entries:
            if entry['name'] == name and not any(_same(kind, back, item) for item in entry['ours']):
                entry['ours'].append(back)
                self._journal()
        return back

    def apply(self, preferences, force=()):
        """Set the options; returns {name: value read back} for every requested option.

        An option that already holds its value is not written, unless it is named in force.
        """
        preferences = dict(preferences or {})
        plan = []
        for name, value in preferences.items():
            ident, kind = constant(name), _kind(value)
            current = _read(self.native, kind, ident)
            self.requested[name] = value
            if _same(kind, current, value) and name not in force:
                self.applied[name] = current
                continue
            entry = self._entry(name, ident, kind, current)
            entry['ours'].append(value)
            plan.append((entry, value))
        if plan:
            # The originals are on disk before anything changes.
            self._journal()
            for entry, value in plan:
                _write(self.native, entry['kind'], entry['ident'], value)
                back = _read(self.native, entry['kind'], entry['ident'])
                entry['applied'] = back
                if not any(_same(entry['kind'], back, item) for item in entry['ours']):
                    entry['ours'].append(back)
                self.applied[entry['name']] = back
            self._journal()
        return {name: self.applied.get(name) for name in preferences}

    def restore(self):
        """Put the originals back; the journal goes once nothing is left to restore."""
        if self.abandoned or abandoned.is_abandoned():
            # 6.46.0rc53: a forced restart left the thread of this scope behind; its journal says so, and the next
            # scope of the live thread replays it (no COM from here: its SolidWorks was ended).
            return {'restored': [], 'kept_user_change': [], 'failed': [], 'abandoned': True}
        if not self.entries:
            return {'restored': [], 'kept_user_change': [], 'failed': []}
        restored, kept, failed = _restore_entries(self.native, self.entries)
        self.entries = [entry for entry in self.entries if entry['name'] in failed]
        try:
            if self.entries:
                self._journal()
            elif self.path is not None and self.path.exists():
                self.path.unlink()
        except OSError as exc:
            logger.warning('Preference journal %s could not be updated: %s', self.path, exc)
        self.applied = {}
        return {'restored': restored, 'kept_user_change': kept, 'failed': failed}


_scopes = {}                    # thread ident -> the PreferenceScopes it opened (weak)
_scopes_lock = threading.Lock()


def _abandon_scopes(ident):
    """A forced restart left the thread ident behind (6.46.0rc53): the options its scopes changed are journaled as
    abandoned, so the next scope, on the live thread, replays them; only the journal file is written here."""
    with _scopes_lock:
        scopes = list(_scopes.pop(ident, ()))
    for scope in scopes:
        scope.abandoned = True
        if scope.entries:
            try:
                scope._journal()
            except OSError as exc:
                logger.warning('Preference journal %s could not be marked abandoned: %s', scope.path, exc)


abandoned.on_abandon(_abandon_scopes)


@contextmanager
def user_preferences(app, preferences, purpose='export'):
    """Set system options for the duration of the block; yields {name: value read back}.

    The originals are journaled before the first change and restored in finally (PreferenceScope).
    """
    scope = PreferenceScope(app, purpose)
    try:
        yield scope.apply(preferences)
    finally:
        scope.restore()


def export_with_preferences(automation, path, preferences):
    """automation.export_file(path) with temporary options; returns (result, applied options)."""
    with user_preferences(automation.app, preferences) as applied:
        result = automation.export_file(str(path))
    return result, applied


def step_colours(path):
    """Colour records of a STEP file: COLOUR_RGB entries and styled items."""
    text = Path(path).read_text(encoding='latin-1', errors='replace')
    return {'colour_rgb': len(re.findall(r'COLOUR_RGB\s*\(', text)),
            'styled_items': len(re.findall(r'STYLED_ITEM\s*\(', text)),
            'schema': (re.search(r"FILE_SCHEMA\s*\(\s*\(\s*'([^']+)'", text) or [None, None])[1]}


def rename_3mf_objects(path, body_boxes):
    """Give the mesh objects of a 3MF the names of the bodies whose boxes they match.

    SolidWorks names them body<number>; the box of each object's vertices is matched with the
    native body boxes (nearest corners). Returns {'objects', 'renamed', 'unmatched'}.
    """
    import numpy as np
    source = Path(path)
    with zipfile.ZipFile(source) as archive:
        names = archive.namelist()
        model_name = next((n for n in names if n.lower().endswith('3dmodel.model')), None)
        if model_name is None:
            return {'objects': 0, 'renamed': 0, 'error': 'no 3D model part in the 3MF'}
        text = archive.read(model_name).decode('utf-8')
        contents = {n: archive.read(n) for n in names}
    unit = (re.search(r'<model[^>]*\bunit="(\w+)"', text) or [None, 'millimeter'])[1]
    scale = {'micron': .001, 'millimeter': 1., 'centimeter': 10., 'inch': 25.4, 'foot': 304.8, 'meter': 1000.}.get(unit, 1.)
    boxes = {name: (np.asarray(box['min'], float), np.asarray(box['max'], float)) for name, box in body_boxes.items()}
    pattern = re.compile(r'<object\b([^>]*)>(.*?)</object>', re.S)
    used, renamed, unmatched, count = set(), 0, [], 0

    def replace(match):
        nonlocal renamed, count
        count += 1
        attributes, body = match.group(1), match.group(2)
        points = re.findall(r'<vertex\s+x="([^"]+)"\s+y="([^"]+)"\s+z="([^"]+)"', body)
        if not points:
            return match.group(0)
        values = np.asarray(points, float) * scale
        low, high = values.min(axis=0), values.max(axis=0)
        best, score = None, None
        for name, (a, b) in boxes.items():
            if name in used:
                continue
            distance = float(np.abs(low - a).sum() + np.abs(high - b).sum())
            if score is None or distance < score:
                best, score = name, distance
        if best is None or score > 1.:
            unmatched.append(re.search(r'\bname="([^"]*)"', attributes).group(1)
                             if re.search(r'\bname="([^"]*)"', attributes) else None)
            return match.group(0)
        used.add(best)
        renamed += 1
        safe = best.replace('&', '&amp;').replace('"', '&quot;').replace('<', '&lt;')
        if re.search(r'\bname="[^"]*"', attributes):
            attributes = re.sub(r'\bname="[^"]*"', f'name="{safe}"', attributes)
        else:
            attributes += f' name="{safe}"'
        return f'<object{attributes}>{body}</object>'

    text = pattern.sub(replace, text)
    contents[model_name] = text.encode('utf-8')
    handle, temporary = tempfile.mkstemp(suffix='.3mf', dir=str(source.parent))
    os.close(handle)
    try:
        with zipfile.ZipFile(temporary, 'w', zipfile.ZIP_DEFLATED) as archive:
            for name in names:
                archive.writestr(name, contents[name])
        shutil.move(temporary, source)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return {'objects': count, 'renamed': renamed, 'unmatched': [u for u in unmatched if u]}


def save_as_copy(automation, path, preferences=None):
    """Save the active document under another format (by extension) with temporary options."""
    result, applied = export_with_preferences(automation, path, preferences or {})
    if not result.get('success'):
        raise ProgramError('EXPORT_FAILED', result.get('message', 'SaveAs failed'), path=str(path))
    return {'path': str(path), 'options': applied, 'size_bytes': os.path.getsize(path)}
