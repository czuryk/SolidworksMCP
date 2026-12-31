"""Documents that changed only because this server changed something else.

An edit of a part leaves every open assembly that uses it marked as changed: the first view of it failed because
SolidWorks finished the rebuild during the capture, an export or an edit answered DOCUMENT_DIRTY, and any call with
the revision read before answered STALE_REVISION. A save that changed nothing made the .shape.json foreign to the part
(PLAN_SOURCE_STALE). Here an assembly in that state is rebuilt and saved, a view waits until SolidWorks has settled,
a save renews the record of an unchanged document, and an edit names the assemblies it touched.
"""

from __future__ import annotations

import logging
import os
import time
from pathlib import Path

from .com_utils import com_get, typed

logger = logging.getLogger(__name__)
SETTLE_PAUSE_SEC, SETTLE_LIMIT_SEC = .1, 5.


def settle(doc, sleep=time.sleep, clock=time.monotonic):
    """Let SolidWorks finish what it left undone (the deferred rebuild of an assembly just opened or shown): redraw,
    then wait until the update stamp stands still twice in a row. Answers how often the stamp moved."""
    try:
        stamp = int(com_get(doc, 'GetUpdateStamp'))
        doc.GraphicsRedraw2()
    except Exception:
        return 0
    started, still, moved = clock(), 0, 0
    while still < 2 and clock() - started < SETTLE_LIMIT_SEC:
        now = int(com_get(doc, 'GetUpdateStamp'))
        still = still + 1 if now == stamp else 0
        moved += now != stamp
        stamp = now
        if still < 2:
            sleep(SETTLE_PAUSE_SEC)
    return moved


def waits_for_rebuild(doc):
    """Whether SolidWorks still has to rebuild a document. After an edit of a part its open assembly waits for that
    without being marked as changed (live 27.12.2026: the export then answered REBUILD_REQUIRED)."""
    try:
        return int(com_get(com_get(doc, 'Extension'), 'NeedsRebuild2')) != 0
    except Exception:
        return False


def refresh_assembly(automation, doc, path):
    """An assembly changed only because parts it uses were rebuilt by this server is rebuilt and saved before it is
    read; its own changes are never saved. The note for the answer (take_note), None when nothing was done."""
    try:
        if not bool(com_get(doc, 'GetSaveFlag')) and not waits_for_rebuild(doc):
            return None
        from .assembly_build import dirty_reason
        from .documents import save_in_place
        if dirty_reason(automation, doc, path)[0] != 'referenced_parts_rebuilt':
            return None
        (typed(doc, 'IModelDoc2') or doc).EditRebuild3()
        # The rebuild may have moved a free component: that is a change of the assembly, and saving is not ours.
        if dirty_reason(automation, doc, path)[0] != 'referenced_parts_rebuilt':
            return None
        if bool(com_get(doc, 'GetSaveFlag')) and not save_in_place(doc).get('ok'):
            return None
        keep_assembly_identity(automation, doc, path)
    except Exception as exc:
        logger.debug('The assembly was not refreshed: %s', exc)
        return None
    note = {'reason': 'referenced_parts_rebuilt', 'document': str(path)}
    automation._auto_saved = note
    return note


def save_again(automation, doc, path):
    """An assembly that had nothing to save before this server changed it for a while and put it back is saved, so a tool
    that only looks leaves nothing to save behind. Not while one of its parts has unsaved changes: a save of the assembly
    writes those too. True when it has nothing to save now."""
    try:
        if not bool(com_get(doc, 'GetSaveFlag')):
            return True
        from .assembly_reading import assembly_state
        from .documents import save_in_place
        parts = (assembly_state(automation, doc).get('components') or {}).values()
        if not str(path or '') or any(len(key) > 6 and key[6] and key[6][2] for key in parts):
            return False
        if not save_in_place(doc).get('ok'):
            return False
        keep_assembly_identity(automation, doc, path)
        return not bool(com_get(doc, 'GetSaveFlag'))
    except Exception as exc:
        logger.debug('The assembly was not saved again: %s', exc)
        return False


def refuse_unsaved(automation, doc, path, words):
    """Nothing for a saved assembly, or for one unsaved only because parts were rebuilt (it is saved then); else
    DOCUMENT_DIRTY with the reason, what differs from the program record and the calls that keep the changes."""
    dirty = lambda: bool(com_get(doc, 'GetSaveFlag', default=False))
    if not dirty():
        return
    refresh_assembly(automation, doc, str(path))
    if not dirty():
        return
    from ..shape_program import ProgramError
    from .assembly_build import dirty_reason
    from .request_execution import ASSEMBLY_DIRTY_REASONS, dirty_actions
    try:
        reason, facts = dirty_reason(automation, doc, str(path))
    except Exception as exc:
        reason, facts = 'unknown', {'read_error': str(exc)[:200]}
    raise ProgramError('DOCUMENT_DIRTY', f"{words}: {ASSEMBLY_DIRTY_REASONS.get(reason, 'it has unsaved changes')}",
                       document=str(path), dirty_reason=reason, **facts,
                       recommended_actions=dirty_actions(str(path), assembly=True,
                                                         unsaved=facts.get('unsaved_documents') or ()))


def take_note(automation):
    """{'auto_saved': note} of the last refresh, once; {} without one."""
    note = getattr(automation, '_auto_saved', None)
    if not isinstance(note, dict):
        return {}
    automation._auto_saved = None
    return {'auto_saved': note}


def _write_identity(path, **values):
    """Change a few keys of the .shape.json beside a document."""
    import json
    from .runtime import atomic_json_write
    file = Path(path).with_suffix('.shape.json')
    record = json.loads(file.read_text(encoding='utf-8'))
    record.update(values)
    if Path(path).suffix.lower() == '.sldasm':
        from .assembly_program import write_assembly_record
        write_assembly_record(path, record)
    else:
        atomic_json_write(str(file), record)


def keep_assembly_identity(automation, doc, path):
    """After a save of an assembly whose content is that of its last commit: its record names the saved file again."""
    from .assembly_identity import observed_entry
    from .assembly_reading import assembly_state, file_fingerprint
    from .revision_state import sidecar_of
    record = sidecar_of(path) or {}
    fingerprint = file_fingerprint(str(path))
    if not record.get('observed') or not isinstance(fingerprint, str) or \
            record.get('native_file_sha256') == fingerprint:
        return False
    entry = observed_entry(path, assembly_state(automation, doc))
    if entry['revision'] != record['observed'].get('revision'):
        return False
    _write_identity(path, native_file_sha256=fingerprint)
    return True


def before_save(doc):
    """What after_save must know of a part with a record; None for any other document."""
    try:
        path = str(com_get(doc, 'GetPathName') or '')
        if Path(path).suffix.lower() != '.sldprt' or not Path(path).with_suffix('.shape.json').is_file():
            return None
        from .revision_state import committed_bytes
        from .shape_observation import fingerprint_key
        return {'path': path, 'key': fingerprint_key(doc), 'committed': committed_bytes(path),
                'dirty': bool(com_get(doc, 'GetSaveFlag'))}
    except Exception:
        return None


def after_save(doc, before):
    """A save that changed nothing keeps the record of the part valid: the .shape.json names the bytes just saved when
    the content still is that of the last commit. Changes made by hand leave it as it was (PLAN_SOURCE_STALE)."""
    if not before:
        return False
    try:
        from .revision_state import committed_bytes, sidecar_of
        from .shape_observation import carry_fingerprints, document_revision
        from .shape_parametric import read_record
        path = before['path']
        carry_fingerprints(doc, before['key'])
        if committed_bytes(path):
            return False                                # SolidWorks wrote nothing new
        observed = (sidecar_of(path) or {}).get('observed') or {}
        if observed.get('revision'):
            unchanged = document_revision(doc, read_record(doc)) == observed['revision']
        else:
            # A part last built before the record kept a revision: only a clean document is known to be its commit.
            unchanged = before['committed'] and not before['dirty']
        if not unchanged:
            return False
        import hashlib
        _write_identity(path, native_file_sha256=hashlib.sha256(Path(path).read_bytes()).hexdigest())
        return True
    except Exception as exc:
        logger.debug('The record of the saved part was not renewed: %s', exc)
        return False


def affected_assemblies(automation, path):
    """[{'document_path', 'revision'}] of the open assemblies that use a part file, each with the revision it has now.
    The next call on one of them rebuilds and saves it; the revision holds unless the part moved a component."""
    from .assembly_reading import assembly_revision
    from .shape_observation import canonical_path
    wanted, found = canonical_path(path), []
    try:
        documents = list(com_get(automation.app, 'GetDocuments', default=None) or [])
    except Exception:
        return found
    for item in documents:
        try:
            doc = typed(item, 'IModelDoc2') or item
            if int(com_get(doc, 'GetType')) != 2 or not bool(com_get(doc, 'Visible')):
                continue
            parts = (typed(doc, 'IAssemblyDoc') or doc).GetComponents(False) or []
            if not any(canonical_path(str(com_get(part, 'GetPathName', default='') or 'x')) == wanted
                       for part in parts):
                continue
            entry = {'document_path': str(com_get(doc, 'GetPathName'))}
            try:
                entry['revision'] = assembly_revision(automation, doc)
            except Exception:
                pass
            found.append(entry)
        except Exception:
            continue
    return found


def stale_details(expected, current):
    """(words, {'changed_since': ...}) of what makes the revision a caller holds stale, as far as this process saw the
    earlier state of the assembly."""
    from .assembly_identity import changes_since, described_change
    changes = changes_since(expected, current)
    return described_change(changes), ({'changed_since': changes} if changes else {})


def same_file(a, b):
    return os.path.normcase(os.path.abspath(str(a))) == os.path.normcase(os.path.abspath(str(b)))
