"""Publishing a finished delivery folder while other programs read its files.

A folder cannot be renamed while a file in it is open elsewhere, and a cloud client, an antivirus or a viewer opens a
new file for some seconds. The export of 19.12 built and checked everything, failed on one rename with WinError 5 and
deleted the finished files. Here a rename is tried again for up to 15 s; when it still fails the finished folder stays
and the answer names it. What cannot be deleted is named as well: cleaning up never replaces the real error.
"""

from __future__ import annotations

import logging
import shutil
import time
import uuid

from ..shape_program import ProgramError

logger = logging.getLogger(__name__)

BUSY = {5, 32, 33}          # access denied, sharing violation, lock violation
PATIENCE_SEC = 15.
FIRST_PAUSE_SEC, LONGEST_PAUSE_SEC = .2, 2.
REMOVE_PAUSES_SEC = (.2, .5, 1., 1.5)


def busy(exc):
    """Whether an error means that another program holds the file or the folder."""
    return isinstance(exc, PermissionError) or getattr(exc, 'winerror', None) in BUSY


def rename(source, target, patience=PATIENCE_SEC, sleep=time.sleep, *, stops=True):
    """source becomes target, tried again while another program holds something in it. Answers the seconds waited.
    stops=False: cancel_operation does not end the waiting (what puts a folder back goes on)."""
    from .cancellation import check
    pause, waited = FIRST_PAUSE_SEC, 0.
    while True:
        try:
            source.rename(target)
            return waited
        except OSError as exc:
            if not busy(exc) or waited >= patience:
                raise
        if stops:
            check('the publication of the delivery')
        sleep(pause)
        waited += pause
        pause = min(1.6 * pause, LONGEST_PAUSE_SEC, max(.05, patience - waited))


def remove(folder, sleep=time.sleep):
    """Delete a folder this server made; its path when something of it stays, never an exception."""
    for pause in (0.,) + REMOVE_PAUSES_SEC:
        if pause:
            sleep(pause)
        shutil.rmtree(folder, ignore_errors=True)
        if not folder.exists():
            return None
    logger.warning('%s could not be deleted: another program holds a file in it', folder)
    return str(folder)


def _blocked(exc, staging, target, held, earlier=None):
    return ProgramError(
        'PUBLISH_BLOCKED', f'The delivery is complete and checked, but another program (a cloud client, an antivirus, '
        f'a viewer) holds a file in {held} and it could not be renamed for {PATIENCE_SEC:.0f} s. The finished files '
        f'stay in {staging}: rename that folder to {target.name} when it is free, or delete it and export again' +
        (f'. The earlier delivery could not be put back either and waits in {earlier}' if earlier else ''),
        delivery_complete=True, staging_directory=str(staging), directory=str(target), held=str(held),
        **({'earlier_delivery': str(earlier)} if earlier else {}), os_error=str(exc)[:300])


def publish(staging, target, owned=None, sleep=time.sleep):
    """The staging folder becomes the delivery in one rename; {} or what is worth telling ({'waited_sec', 'left_behind'}).

    owned(target) -> (whether it is an earlier delivery, foreign files): given to replace that delivery, which moves
    aside first and comes back when the new one cannot take its place. PUBLISH_BLOCKED leaves the staging folder."""
    told, waited, left = {}, 0., None
    if owned is None:
        # Windows renames onto nothing that exists: a delivery that appeared meanwhile is never replaced.
        if target.exists():
            raise ProgramError('OUTPUT_EXISTS', 'Delivery directory appeared during export')
        try:
            waited = rename(staging, target, sleep=sleep)
        except OSError as exc:
            if target.exists() or not busy(exc):
                raise
            raise _blocked(exc, staging, target, staging) from exc
    else:
        mine, foreign = owned(target)
        if not mine:
            raise ProgramError('OUTPUT_EXISTS', 'Delivery directory changed during export', foreign=foreign)
        retired = target.with_name('.solidworks-mcp-replaced-' + uuid.uuid4().hex)
        try:
            waited = rename(target, retired, sleep=sleep)
        except OSError as exc:
            if not busy(exc):
                raise
            raise _blocked(exc, staging, target, target) from exc
        try:
            waited += rename(staging, target, sleep=sleep)
        except BaseException as exc:
            try:
                rename(retired, target, sleep=sleep, stops=False)
            except OSError as stuck:
                raise _blocked(stuck, staging, target, retired, retired) from exc
            if isinstance(exc, OSError) and busy(exc):
                raise _blocked(exc, staging, target, staging) from exc
            raise
        left = remove(retired, sleep=sleep)
    if waited:
        told['waited_sec'] = round(waited, 1)
    if left:
        told['left_behind'] = [left]
    return told


def discard(staging, error):
    """Clean up after an export that failed: the staging folder goes, unless the finished delivery waits in it
    (PUBLISH_BLOCKED). What stays is named in the details of the error."""
    if not staging.is_dir() or getattr(error, 'code', None) == 'PUBLISH_BLOCKED':
        return
    left = remove(staging)
    details = getattr(error, 'details', None)
    if left and isinstance(details, dict):
        details['left_behind'] = [left]
