"""Checkpoints of a part for raw-API work: one call to take a copy, one to put it back (A2).

Shape programs have mode="revert"; scripts run through execute_python had nothing, and in the
car body session a part was restored by hand (close, copy the file back, open). A checkpoint is the
saved bytes of the part (or a silent SaveAs copy when it has unsaved changes) with a manifest:
  %LOCALAPPDATA%/SolidworksMCP/checkpoints/<part>-<path hash>/<checkpoint id>.SLDPRT(.manifest.json)
One folder per part keeps the last keep_last_n_checkpoints (config, default 10); %LOCALAPPDATA%
is not cleaned with %TEMP%. restore_checkpoint first keeps the state it replaces as a checkpoint
of its own, so a restore can itself be undone, and puts that state back if the restore fails.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import tempfile
import time
import uuid
from datetime import datetime
from pathlib import Path

from .. import __version__
from ..constants import SwSaveAsOptions
from ..shape_program import ProgramError
from .com_utils import close_name, com_get, null_dispatch, out_i4, read_scope
from .runtime import atomic_json_write

logger = logging.getLogger(__name__)

SCHEMA = 'solidworks-mcp/checkpoint/v1'
KIND = 'user'
ID_PATTERN = re.compile(r'^\d{8}-\d{6}-[0-9a-f]{6}$')
LABEL_LIMIT = 120


def checkpoint_root():
    return Path(os.environ.get('LOCALAPPDATA') or tempfile.gettempdir()) / 'SolidworksMCP' / 'checkpoints'


def canonical(path):
    return os.path.normcase(os.path.abspath(str(path)))


def document_directory(source):
    """The checkpoint folder of one part: its name and a hash of its canonical path."""
    path = Path(str(source))
    stem = re.sub(r'[^A-Za-z0-9_.-]+', '_', path.stem)[:40] or 'part'
    digest = hashlib.sha1(canonical(path).encode('utf-8')).hexdigest()[:10]
    return checkpoint_root() / f'{stem}-{digest}'


def new_checkpoint_id():
    return time.strftime('%Y%m%d-%H%M%S') + '-' + uuid.uuid4().hex[:6]


def sha256(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def manifest_path(part):
    return Path(str(part) + '.manifest.json')


def read_manifest(path):
    try:
        manifest = json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if manifest.get('schema') != SCHEMA or manifest.get('kind') != KIND:
        return None
    return manifest


def manifests(directory):
    """Checkpoints of one folder, newest first."""
    found = []
    folder = Path(directory)
    if not folder.is_dir():
        return found
    for path in folder.glob('*.SLDPRT.manifest.json'):
        manifest = read_manifest(path)
        if manifest is not None and manifest.get('checkpoint_id'):
            found.append(manifest)
    return sorted(found, key=lambda m: (m.get('created_at') or 0, m['checkpoint_id']), reverse=True)


def find_checkpoint(checkpoint_id):
    """(manifest, stored part) of a checkpoint id in any part folder."""
    if not isinstance(checkpoint_id, str) or not ID_PATTERN.match(checkpoint_id):
        raise ProgramError('INVALID_ARGUMENT', 'checkpoint_id is an id from create_checkpoint or list_checkpoints, '
                                               'e.g. 20261129-201500-1a2b3c')
    root = checkpoint_root()
    for path in root.glob(f'*/{checkpoint_id}.SLDPRT.manifest.json') if root.is_dir() else []:
        manifest = read_manifest(path)
        if manifest is not None and manifest.get('checkpoint_id') == checkpoint_id:
            stored = path.with_name(checkpoint_id + '.SLDPRT')
            if not stored.is_file():
                raise ProgramError('CHECKPOINT_CORRUPT', 'The checkpoint file is missing', checkpoint_id=checkpoint_id,
                                   path=str(stored))
            return manifest, stored
    raise ProgramError('CHECKPOINT_NOT_FOUND', f'No checkpoint {checkpoint_id}; list_checkpoints shows those of a part',
                       checkpoint_id=checkpoint_id)


def retain(directory, keep, protect=()):
    """Delete the oldest checkpoints beyond keep; only files with a checkpoint manifest of their own."""
    removed = []
    for manifest in manifests(directory)[max(1, int(keep)):]:
        if manifest['checkpoint_id'] in protect:
            continue
        part = Path(directory) / (manifest['checkpoint_id'] + '.SLDPRT')
        for path in (part, manifest_path(part)):
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            except OSError as exc:
                logger.warning('Checkpoint %s could not be removed: %s', path, exc)
        removed.append(manifest['checkpoint_id'])
    return removed


def summary(manifest):
    created = manifest.get('created_at')
    return {'checkpoint_id': manifest['checkpoint_id'], 'label': manifest.get('label'),
            'created': datetime.fromtimestamp(created).isoformat(timespec='seconds') if created else None,
            'method': (manifest.get('checkpoint') or {}).get('method'),
            'unsaved_changes_included': bool((manifest.get('source') or {}).get('unsaved_changes_included')),
            'size_mb': round(((manifest.get('checkpoint') or {}).get('size_bytes') or 0) / 1048576, 1),
            'features': (manifest.get('features') or {}).get('count'),
            # None: not recorded (the state a restore replaced while it had unsaved changes).
            'bodies': len(manifest['bodies']) if isinstance(manifest.get('bodies'), list) else None}


def document_facts(automation, doc):
    """Cheap facts of the part: feature count and the solid bodies with their face counts."""
    bodies = []
    for body in automation._get_solid_bodies(doc) or []:
        bodies.append({'name': str(com_get(body, 'Name', default='?')),
                       'faces': int(com_get(body, 'GetFaceCount', default=0) or 0)})
    return {'features': {'count': int(com_get(doc, 'GetFeatureCount', default=0) or 0)}, 'bodies': bodies}


# On the car body a checkpoint of an unsaved part took a silent SaveAs copy of 45 s (19 times in one
# session, 14.7 min). The last such checkpoint of a part is reused while nothing of the part changed since: the same
# update stamp, feature count, configuration, solid bodies (names and face counts) and no colour written through the
# server, within REUSE_SEC, in this server process, and its file is still there.
REUSE_SEC = 1800
SLOW_COPY_SEC = 10.
_last_copy = {}


def copy_state(doc, facts):
    from .appearance import APPEARANCE_WRITES
    configuration = com_get(com_get(doc, 'ConfigurationManager', default=None), 'ActiveConfiguration', default=None)
    return {'update_stamp': int(com_get(doc, 'GetUpdateStamp', default=0) or 0),
            'configuration': str(com_get(configuration, 'Name', default='')),
            'features': facts['features'], 'bodies': facts['bodies'], 'appearance_writes': APPEARANCE_WRITES[0]}


def reusable_copy(source, state):
    """The answer of the last SaveAs checkpoint of this part when nothing changed since, else None."""
    kept = _last_copy.get(canonical(source))
    if not kept or kept['state'] != state or time.time() - kept['made_at'] > REUSE_SEC:
        return None
    if not Path(kept['record']['path']).is_file():
        return None
    return kept


def keep_last(automation):
    config = getattr(automation, '_config', None)
    return max(1, int(getattr(config, 'keep_last_n_checkpoints', 10) or 10))


def save_copy(doc, target):
    """Silent SaveAs copy of the open part (its unsaved changes included); the document keeps its path."""
    errors, warnings = out_i4(0), out_i4(0)
    options = int(SwSaveAsOptions.swSaveAsOptions_Silent) | int(SwSaveAsOptions.swSaveAsOptions_Copy)
    saved = False
    try:
        saved = bool(doc.Extension.SaveAs(str(target), 0, options, null_dispatch(), errors, warnings))
    except Exception as exc:
        logger.warning('SaveAs copy for a checkpoint failed: %s', exc)
    written = Path(target).is_file() and Path(target).stat().st_size > 0
    return saved and written, int(errors.value or 0), int(warnings.value or 0)


def created_time(directory):
    """Now, or just after the newest checkpoint of the folder when the clock has not moved on since then.

    time.time() can return the same value for checkpoints made within one tick of the system clock; the id then
    decided the order by its random part, so the last made was not always listed (and kept) as the newest."""
    now = time.time()
    newest = max((m.get('created_at') or 0 for m in manifests(directory)), default=0)
    return now if now > newest else newest + 1e-6


def store(source, directory, checkpoint_id, label, facts, method, dirty, source_sha):
    """Write the manifest of a checkpoint whose part file is already in place."""
    part = Path(directory) / f'{checkpoint_id}.SLDPRT'
    digest = sha256(part)
    manifest = {'schema': SCHEMA, 'kind': KIND, 'checkpoint_id': checkpoint_id, 'label': label,
                'created_at': created_time(directory), 'mcp_version': __version__,
                'checkpoint': {'path': str(part), 'sha256': digest, 'size_bytes': part.stat().st_size,
                               'method': method},
                'source': {'path': str(source), 'sha256': source_sha, 'document_dirty': bool(dirty),
                           'unsaved_changes_included': bool(dirty) and method == 'save_as_copy'},
                **facts}
    atomic_json_write(str(manifest_path(part)), manifest)
    return manifest


def copy_file_checkpoint(source, label, facts=None):
    """Checkpoint of the file on disk, without SolidWorks (the state a restore replaces)."""
    directory = document_directory(source)
    directory.mkdir(parents=True, exist_ok=True)
    checkpoint_id = new_checkpoint_id()
    shutil.copyfile(source, directory / f'{checkpoint_id}.SLDPRT')
    digest = sha256(source)
    return store(source, directory, checkpoint_id, label, facts or {}, 'saved_native_bytes', False, digest)


def make_checkpoint(automation, label=None, document_path=None):
    started = time.perf_counter()
    if label is not None and (not isinstance(label, str) or len(label) > LABEL_LIMIT):
        raise ProgramError('INVALID_ARGUMENT', f'label is a text of at most {LABEL_LIMIT} characters')
    if document_path is not None:
        if not isinstance(document_path, str) or not Path(document_path).is_absolute():
            raise ProgramError('INVALID_PATH', 'document_path must be an absolute path of a saved part')
        from .shape_observation import activate_target
        activate_target(automation, document_path)
    doc, error = automation.get_active_doc()
    if error:
        raise ProgramError('NO_ACTIVE_DOCUMENT', (error.get('message') if isinstance(error, dict) else None) or
                           'No active document')
    with read_scope(automation):
        source = str(automation._get_doc_path(doc) or '')
        if not source:
            raise ProgramError('DOCUMENT_UNSAVED', 'A checkpoint copies a saved part: save the document first')
        if int(com_get(doc, 'GetType', default=0) or 0) != 1:
            raise ProgramError('PART_REQUIRED', 'Checkpoints cover part documents (.SLDPRT)')
        dirty = bool(com_get(doc, 'GetSaveFlag', default=False))
        facts = document_facts(automation, doc)
        state = copy_state(doc, facts) if dirty else None
    if dirty:
        kept = reusable_copy(source, state)
        if kept is not None:
            answer = dict(kept['record'], reused=True,
                          reused_note=('nothing of the part changed since this checkpoint was made '
                                       f'{round(time.time() - kept["made_at"])} s ago: no new SaveAs copy'),
                          elapsed_ms=round((time.perf_counter() - started) * 1000))
            if label is not None:
                answer['requested_label'] = label
            return answer
    directory = document_directory(source)
    directory.mkdir(parents=True, exist_ok=True)
    checkpoint_id = new_checkpoint_id()
    part = directory / f'{checkpoint_id}.SLDPRT'
    source_sha = sha256(source) if Path(source).is_file() else None
    if not dirty and source_sha is not None:
        shutil.copyfile(source, part)
        method = 'saved_native_bytes'
    else:
        saved, errors, warnings = save_copy(doc, part)
        if not saved:
            try:
                part.unlink()
            except OSError:
                pass
            raise ProgramError('CHECKPOINT_FAILED', 'SolidWorks could not save a copy of the part',
                               document=source, save_errors=errors, save_warnings=warnings)
        method = 'save_as_copy'
    manifest = store(source, directory, checkpoint_id, label, facts, method, dirty, source_sha)
    removed = retain(directory, keep_last(automation), protect={checkpoint_id})
    record = {'checkpoint_id': checkpoint_id, 'label': label, 'document': source,
              'path': manifest['checkpoint']['path'], 'sha256': manifest['checkpoint']['sha256'],
              'size_mb': round(manifest['checkpoint']['size_bytes'] / 1048576, 1), 'method': method,
              'unsaved_changes_included': manifest['source']['unsaved_changes_included'],
              'features': facts['features'], 'bodies': [item['name'] for item in facts['bodies']],
              'retention_removed': removed, 'keep_last': keep_last(automation),
              'elapsed_ms': round((time.perf_counter() - started) * 1000),
              'restore': {'tool': 'expert_tools', 'arguments': {'action': 'call', 'name': 'restore_checkpoint',
                                                                 'arguments': {'checkpoint_id': checkpoint_id}}}}
    if method == 'save_as_copy':
        if record['elapsed_ms'] > SLOW_COPY_SEC * 1000:
            record['hint'] = ('save_document first: a saved part is checkpointed by copying its file in about a '
                              'second, an unsaved one through this SaveAs copy')
        _last_copy[canonical(source)] = {'record': dict(record), 'state': state, 'made_at': time.time()}
    else:
        _last_copy.pop(canonical(source), None)
    return record


def open_document_at(automation, source):
    """The loaded document with this path, active or not, or None."""
    wanted = canonical(source)
    for doc in list(com_get(automation.app, 'GetDocuments', default=None) or []):
        path = str(automation._get_doc_path(doc) or '')
        if path and canonical(path) == wanted:
            return doc
    return None


def put_back(automation, source, stored, expected_sha):
    """Close the part if it is open, copy stored over it and open it; the opened document."""
    doc = open_document_at(automation, source)
    if doc is not None:
        automation.app.CloseDoc(close_name(doc))
        if open_document_at(automation, source) is not None:
            raise ProgramError('RESTORE_FAILED', 'SolidWorks kept the part open (an open assembly may use it); '
                                                 'close the documents that reference it and restore again',
                               document=str(source))
    shutil.copyfile(stored, source)
    if sha256(source) != expected_sha:
        raise ProgramError('RESTORE_FAILED', 'The part on disk does not match the checkpoint after the copy',
                           document=str(source))
    opened = automation.open_document(str(source))
    if not opened.get('success'):
        raise ProgramError('RESTORE_FAILED', opened.get('message') or 'SolidWorks could not open the restored part',
                           document=str(source))
    active = automation.app.ActiveDoc
    if active is None or canonical(automation._get_doc_path(active) or '') != canonical(source):
        raise ProgramError('RESTORE_FAILED', 'The restored part did not become the active document',
                           document=str(source))
    return active


def restore_checkpoint(automation, checkpoint_id, discard_unsaved=False):
    started = time.perf_counter()
    if not isinstance(discard_unsaved, bool):
        raise ProgramError('INVALID_ARGUMENT', 'discard_unsaved is true or false')
    manifest, stored = find_checkpoint(checkpoint_id)
    expected = manifest['checkpoint']['sha256']
    if sha256(stored) != expected:
        raise ProgramError('CHECKPOINT_CORRUPT', 'The checkpoint file does not match its manifest',
                           checkpoint_id=checkpoint_id, path=str(stored))
    source = Path(manifest['source']['path'])
    doc = open_document_at(automation, source)
    dirty = doc is not None and bool(com_get(doc, 'GetSaveFlag', default=False))
    if dirty and not discard_unsaved:
        raise ProgramError('DOCUMENT_DIRTY', 'The part has unsaved changes: save it first (they are then kept in the '
                           'checkpoint the restore makes), or pass discard_unsaved=true to drop them',
                           document=str(source))
    # The state being replaced becomes a checkpoint: a restore can be undone like any other change.
    # The open part describes the file only while it has no unsaved changes.
    facts = None
    if doc is not None and not dirty:
        with read_scope(automation):
            facts = document_facts(automation, doc)
    safety = (copy_file_checkpoint(source, f'before restore of {checkpoint_id}', facts)
              if source.is_file() else None)
    try:
        active = put_back(automation, source, stored, expected)
    except Exception as exc:
        restored_previous = None
        if safety is not None:
            try:
                put_back(automation, source, Path(safety['checkpoint']['path']), safety['checkpoint']['sha256'])
                restored_previous = True
            except Exception as again:
                logger.error('The part could not be put back after a failed restore: %s', again)
                restored_previous = False
        details = dict(getattr(exc, 'details', {}) or {})
        details.update(checkpoint_id=checkpoint_id, document=str(source), document_restored=restored_previous,
                       safety_checkpoint_id=safety['checkpoint_id'] if safety else None)
        raise ProgramError(getattr(exc, 'code', 'RESTORE_FAILED'), str(exc), **details) from exc
    from .shape_observation import document_revision
    from .shape_parametric import read_record
    with read_scope(automation):
        revision = document_revision(active, read_record(active))
        facts = document_facts(automation, active)
    # The replaced state keeps the folder's retention like every other checkpoint.
    retain(document_directory(source), keep_last(automation), protect={checkpoint_id})
    return {'restored': True, 'checkpoint_id': checkpoint_id, 'label': manifest.get('label'),
            'document': str(source), 'revision': revision,
            'unsaved_changes_included': bool(manifest['source'].get('unsaved_changes_included')),
            'replaced_state_checkpoint_id': safety['checkpoint_id'] if safety else None,
            'discarded_unsaved_changes': bool(doc is not None and discard_unsaved),
            'features': facts['features'], 'bodies': [item['name'] for item in facts['bodies']],
            'elapsed_ms': round((time.perf_counter() - started) * 1000)}


def list_checkpoints(automation, document_path=None):
    if document_path is not None:
        if not isinstance(document_path, str) or not Path(document_path).is_absolute():
            raise ProgramError('INVALID_PATH', 'document_path must be an absolute path')
        source = document_path
    else:
        doc, error = automation.get_active_doc()
        if error:
            raise ProgramError('NO_ACTIVE_DOCUMENT', 'Pass document_path or open the part')
        source = str(automation._get_doc_path(doc) or '')
        if not source:
            raise ProgramError('DOCUMENT_UNSAVED', 'The active document has never been saved, so it has no checkpoints')
    directory = document_directory(source)
    items = [summary(m) for m in manifests(directory)]
    return {'document': str(source), 'directory': str(directory), 'checkpoints': items, 'count': len(items),
            'keep_last': keep_last(automation)}


class CheckpointOperations:
    """create_checkpoint, list_checkpoints and restore_checkpoint (expert tools)."""

    def create_checkpoint(self, label=None, document_path=None):
        try:
            data = make_checkpoint(self, label, document_path)
        except ProgramError as exc:
            return self._error(exc.code, str(exc), details=exc.details or None)
        return self._result(True, f"Checkpoint {data['checkpoint_id']} of {Path(data['document']).name}", data=data)

    def list_checkpoints(self, document_path=None):
        try:
            data = list_checkpoints(self, document_path)
        except ProgramError as exc:
            return self._error(exc.code, str(exc), details=exc.details or None)
        return self._result(True, f"{data['count']} checkpoint(s) of {Path(data['document']).name}", data=data)

    def restore_checkpoint(self, checkpoint_id, discard_unsaved=False):
        try:
            data = restore_checkpoint(self, checkpoint_id, discard_unsaved)
        except ProgramError as exc:
            details = dict(exc.details or {})
            restored = details.pop('document_restored', None)
            actions = []
            if exc.code == 'DOCUMENT_DIRTY':
                from ..error_actions import expert
                # H-01/the part of the checkpoint, whichever is active.
                actions = [expert('save_document', 'Keeps the unsaved changes; restore again afterwards',
                                  **({'document_path': details['document']} if details.get('document') else {})),
                           expert('restore_checkpoint', 'Drops the unsaved changes and restores',
                                  checkpoint_id=checkpoint_id, discard_unsaved=True)]
            return self._error(exc.code, str(exc), details=details or None, document_restored=restored,
                               recommended_actions=actions or None,
                               fix='state' if exc.code == 'DOCUMENT_DIRTY' else None)
        return self._result(True, f"Restored {Path(data['document']).name} from checkpoint {checkpoint_id}",
                            data=data)
