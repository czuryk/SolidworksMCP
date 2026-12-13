"""Replacing the file of a part that an open assembly holds (6.46.0rc13).

A shape program revert copies the kept state over the part file, and a failed edit copies its checkpoint back. Both
closed the part first, but CloseDoc only closes the window of a part that an open assembly (or drawing) holds: the
part stays loaded, its file locked, the copy failed with PermissionError, and the failure answered
document_restored: false, which quarantines the session (ROLLBACK_UNCONFIRMED; found in probe p35 on 6.46.0rc12).

Probed on SW2026 SP2.1 (12.12.2026, %TEMP%\\sw-mcp-asm\\probes p36): IModelDoc2.ForceReleaseLocks() released the
file of the held part (the copy then worked) and ReloadOrReplace(False, '', True) read the part again from its file
in 0.1 s without a dialog: the assembly showed the copied geometry at once (a wheel volume of 3803.65 mm3 became the
3854.78 mm3 of the earlier file), the part was writable again (Save3 answered True). The same reload alone discards
what the held part holds in memory (a plane made in it was gone, the part clean again). But after an edit that failed
in SolidWorks the part held the failed state (R 6, no fillet) while it counted as unchanged, and that reload answered
14 (not changed) and kept it (probes p39, live held_a); IModelDocExtension.ReloadOrReplace(False, '', True, True)
(ForceReload) read it again: 0, the revision of the saved state back.
"""

from __future__ import annotations

import hashlib
import os
import shutil

from ..shape_program import ProgramError
from .com_utils import com_get, typed

RELOADED = (0,)             # swComponentReloadError_e.swReloadOkay


def _sha(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as stream:
        for block in iter(lambda: stream.read(1 << 20), b''):
            digest.update(block)
    return digest.hexdigest()


def held_document(automation, path):
    """The document of path while it is loaded: after its window was closed, an open assembly or drawing that holds
    the part keeps it loaded. None when it is not."""
    try:
        return typed(automation.app, 'ISldWorks').GetOpenDocumentByName(str(path))
    except Exception:
        return None


def replace_held(doc, path, source):
    """Put the file source in place of the file of a loaded part that another document holds: release its file lock,
    copy (unless the file already holds those bytes), and read the part again from its file, discarding what it held
    in memory. The part is read again also when the copy fails, so it is never left without its lock."""
    model = typed(doc, 'IModelDoc2') or doc
    model.ForceReleaseLocks()
    try:
        if _sha(path) != _sha(source):
            shutil.copyfile(source, path)
    finally:
        code = reload(model)
    if code not in RELOADED:
        raise ProgramError('RELOAD_FAILED', f'SolidWorks did not read {os.path.basename(str(path))} again from its '
                           f'file (swComponentReloadError_e {code})', path=str(path), reload_error=code)
    return code


def reload(model):
    """Read a loaded document again from its file, discarding what it holds in memory, also when SolidWorks counts
    it unchanged (ForceReload of IModelDocExtension.ReloadOrReplace; the IModelDoc2 one kept a failed edit)."""
    extension = typed(com_get(model, 'Extension', default=None), 'IModelDocExtension')
    if extension is not None:
        return extension.ReloadOrReplace(False, '', True, True)
    return model.ReloadOrReplace(False, '', True)


def put_back(automation, path, source):
    """Copy source over the part file at path whose window was closed: a plain copy when the part is not loaded any
    more, replace_held when an open assembly still holds it. Answers 'copied' or 'reloaded'."""
    held = held_document(automation, path)
    if held is None:
        shutil.copyfile(source, path)
        return 'copied'
    replace_held(held, path, source)
    return 'reloaded'
