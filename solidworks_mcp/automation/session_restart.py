"""Verified SolidWorks restart for a session whose COM owner was lost.

When the MCP process that owned a COM call dies, nothing can prove that call
has stopped except the end of the SolidWorks process itself. This operation
performs that restart with the user's documents in mind: unsaved work is
listed and protected unless the caller explicitly discards it.
"""

import ctypes
import logging
import os
import subprocess
import time
from ctypes import wintypes

from .com_utils import com_get
from .session_identity import process_created_at, solidworks_processes

logger = logging.getLogger(__name__)


def process_image_path(pid):
    """Executable path of a running process, or None."""
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                  ctypes.POINTER(wintypes.DWORD)]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.OpenProcess(0x1000, False, int(pid))
    if not handle:
        return None
    try:
        size = wintypes.DWORD(32768)
        buffer = ctypes.create_unicode_buffer(size.value)
        if not kernel.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            return None
        return buffer.value
    finally:
        kernel.CloseHandle(handle)


def open_documents(automation, app):
    """Every loaded document with its save state; an untitled document counts as unsaved."""
    documents = []
    for doc in list(com_get(app, 'GetDocuments', default=None) or []):
        path = str(automation._get_doc_path(doc) or '')
        documents.append({'title': str(automation._get_doc_title(doc)), 'path': path or None,
                          'unsaved': bool(com_get(doc, 'GetSaveFlag')) or not path})
    return documents


def save_unsaved_documents(automation, app, unsaved):
    """B4 save_unsaved: save in place, silently, every unsaved document that has a file; ([saved], [failed]).

    A document counts as saved when Save3 succeeds and its save flag is clear afterwards. Documents never saved have
    no file to write and are left alone (the caller still refuses or discards them).
    """
    from .documents import save_in_place
    wanted = {os.path.normcase(os.path.abspath(item['path'])) for item in unsaved if item.get('path')}
    saved, failed = [], []
    for doc in list(com_get(app, 'GetDocuments', default=None) or []):
        path = str(automation._get_doc_path(doc) or '')
        if not path or os.path.normcase(os.path.abspath(path)) not in wanted:
            continue
        entry = {'title': str(automation._get_doc_title(doc)), 'path': path}
        try:
            result = save_in_place(doc)
            clean = result['ok'] and not bool(com_get(doc, 'GetSaveFlag', default=False))
        except Exception as exc:
            result, clean = {'ok': False, 'errors': None, 'warnings': None, 'message': str(exc)[:200]}, False
        if clean:
            saved.append({**entry, 'method': result['method']})
        else:
            failed.append({**entry, **{key: result[key] for key in ('errors', 'warnings', 'message') if key in result}})
    return saved, failed


OPEN_SILENT = 1         # swOpenDocOptions_Silent: OpenDoc6 returns errors instead of showing dialogs


def reopen_documents(automation, documents, active_path):
    """B4: open the documents that had a file again, in their order, and activate the one that was active; the
    revision of each part. Documents never saved, or whose file is gone, are listed with the reason."""
    from .shape_observation import activate_target, canonical_path, document_revision
    from .shape_parametric import read_record
    reopened, skipped = [], []
    for item in documents:
        path = item.get('path')
        if not path:
            skipped.append({'title': item['title'], 'reason': 'never saved'})
            continue
        if not os.path.isfile(path):
            skipped.append({'title': item['title'], 'path': path, 'reason': 'file not found'})
            continue
        opened = automation.open_document(path, options=OPEN_SILENT)
        if not opened.get('success'):
            skipped.append({'title': item['title'], 'path': path, 'reason': str(opened.get('message'))[:200]})
            continue
        entry = {'title': item['title'], 'path': path}
        try:
            if path.lower().endswith('.sldprt'):
                doc = automation._sw_app.ActiveDoc
                entry['revision'] = document_revision(doc, read_record(doc))
        except Exception as exc:
            entry['revision_error'] = str(exc)[:200]
        reopened.append(entry)
    active = None
    if active_path and any(canonical_path(entry['path']) == canonical_path(active_path) for entry in reopened):
        try:
            activate_target(automation, active_path)
            active = active_path
        except Exception as exc:
            logger.warning('Cannot activate %s after the restart: %s', active_path, exc)
    return {'reopened': reopened, 'not_reopened': skipped, 'active_document': active}


def end_processes(processes, timeout=30.):
    """R1: end the SolidWorks processes of a hung call by PID, each only while its start time still matches (a PID
    reused by another program is left alone); ({ended pids}, {still running pids})."""
    ended, alive = [], []
    for item in processes or []:
        pid, created = item.get('pid'), item.get('created_at')
        if not pid or process_created_at(pid) != created:
            continue
        subprocess.run(['taskkill', '/PID', str(pid), '/F'], capture_output=True, timeout=30)
        ended.append(pid)

    def gone():
        return all(process_created_at(item['pid']) != item.get('created_at') for item in processes or []
                   if item.get('pid') in ended)
    if ended and not wait_until(gone, timeout):
        alive = [pid for pid in ended
                 if any(process_created_at(pid) == item.get('created_at') for item in processes if item['pid'] == pid)]
    return ended, alive


def latest_checkpoint(automation, path):
    """The newest checkpoint of a part ({checkpoint_id, label, created}) or None."""
    try:
        from .checkpoints import list_checkpoints
        items = list_checkpoints(automation, document_path=path).get('checkpoints') or []
    except Exception:
        return None
    if not items:
        return None
    newest = max(items, key=lambda item: item.get('created') or '')
    return {key: newest.get(key) for key in ('checkpoint_id', 'label', 'created')}


def wait_until(condition, timeout, interval=.5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(interval)
    return bool(condition())


class SessionRecoveryOperations:
    def start_after_termination(self, paths, active_path=None, startup_timeout_sec=300):
        """R1: SolidWorks was ended outside the queue: start it, reconnect and open the saved documents it had,
        silently, with the newest checkpoint of each part."""
        self._sw_app = None
        self._connected = False
        self._shape_observation_cache = {}
        started = self.restart_solidworks(discard_unsaved=True, startup_timeout_sec=startup_timeout_sec)
        if not started.get('success'):
            return started
        documents = [{'title': os.path.basename(path), 'path': path} for path in dict.fromkeys(paths or []) if path]
        reopened = reopen_documents(self, documents, active_path) if documents else {
            'reopened': [], 'not_reopened': [], 'active_document': None}
        actions = []
        for entry in reopened['reopened']:
            checkpoint = latest_checkpoint(self, entry['path']) if entry['path'].lower().endswith('.sldprt') else None
            if checkpoint:
                entry['latest_checkpoint'] = checkpoint
        data = {**(started.get('data') or {}), **reopened, 'restarted_after_termination': True,
                'next': ('The documents are as last saved. latest_checkpoint of a part is the newest copy kept '
                         'beside it (restore_checkpoint brings back unsaved work it held); repeat the call that hung '
                         'only after reading the part (get_model_context)')}
        return self._result(True, f"SolidWorks started again; {len(reopened['reopened'])} of {len(documents)} "
                                  'documents open again', data=data)

    def restart_solidworks(self, discard_unsaved=False, exit_timeout_sec=90, startup_timeout_sec=300, reopen=False,
                           save_unsaved=False):
        """Exit SolidWorks, wait for the process to end, start it again and reconnect; reopen=True opens the saved
        documents again in their order and activates the one that was active (B4). save_unsaved=True first saves
        the unsaved documents that have a file (a failed save stops the restart); documents never saved still
        need discard_unsaved=True."""
        started = time.monotonic()
        stage = 'inspect'
        try:
            before = solidworks_processes()
            executable = next((path for path in (process_image_path(p['pid']) for p in before) if path), None)
            documents, readable, active_path = [], True, None
            if before:
                try:
                    if not self._try_connect_com():
                        raise RuntimeError('SolidWorks does not answer COM')
                    documents = open_documents(self, self._sw_app)
                    active = com_get(self._sw_app, 'ActiveDoc', default=None)
                    active_path = str(self._get_doc_path(active) or '') or None if active is not None else None
                except Exception as exc:
                    readable = False
                    logger.warning('Restart preflight cannot read documents: %s', exc)
            saved = []
            if save_unsaved and readable and any(d['unsaved'] and d['path'] for d in documents):
                stage = 'save'
                self._runtime.record_progress('solidworks_save')
                saved, failed = save_unsaved_documents(self, self._sw_app, [d for d in documents if d['unsaved']])
                documents = open_documents(self, self._sw_app)
                if failed:
                    # Asked to keep the work: a document that did not save stops the restart, even with discard.
                    return self._error(
                        'SAVE_BEFORE_RESTART_FAILED',
                        'Some unsaved documents could not be saved, so SolidWorks was not restarted: save them by '
                        'hand (a read-only file needs save_document with a new filepath) or close them',
                        stage=stage, recoverable=True,
                        details={'save_failed': failed, 'saved_before_restart': saved, 'open_documents': documents,
                                 'solidworks_processes': before, 'restarted': False})
            unsaved = [d for d in documents if d['unsaved']]
            if not discard_unsaved and (unsaved or not readable):
                # Never lose work silently: the caller must see it and decide.
                if not readable:
                    message = ('SolidWorks does not answer, so unsaved work cannot be ruled out; '
                               'pass discard_unsaved=true to end the process anyway')
                elif any(d['path'] for d in unsaved):
                    message = ('SolidWorks has unsaved documents; pass save_unsaved=true to save those with a file '
                               'first, save or close them, or pass discard_unsaved=true to drop the changes')
                else:
                    message = ('SolidWorks has documents that were never saved: save them with save_document and a '
                               'filepath, close them, or pass discard_unsaved=true to drop them')
                return self._error(
                    'UNSAVED_DOCUMENTS' if readable else 'SOLIDWORKS_UNRESPONSIVE', message,
                    stage=stage, recoverable=True,
                    details={'unsaved_documents': unsaved, 'open_documents': documents,
                             **({'saved_before_restart': saved} if saved else {}),
                             'solidworks_processes': before, 'restarted': False})
            stage = 'exit'
            self._runtime.record_progress('solidworks_exit')
            if before and readable:
                try:
                    if documents:
                        self._sw_app.CloseAllDocuments(True)
                    self._sw_app.ExitApp()
                except Exception as exc:
                    logger.warning('ExitApp failed: %s', exc)
            # Proxies of the ending process must not be touched again.
            self._sw_app = None
            self._connected = False
            self._shape_observation_cache = {}
            from .session_identity import forget_documents
            forget_documents()
            old = {(p['pid'], p['created_at']) for p in before}

            def exited():
                return not any(process_created_at(pid) == created for pid, created in old)
            forced = []
            if not wait_until(exited, exit_timeout_sec):
                if not discard_unsaved:
                    return self._error('SOLIDWORKS_EXIT_TIMEOUT',
                        'SolidWorks did not exit; it may be waiting for input. Close it, or pass discard_unsaved=true',
                        stage=stage, recoverable=True,
                        details={'solidworks_processes': solidworks_processes(), 'restarted': False})
                for pid, created in old:
                    if process_created_at(pid) == created:
                        subprocess.run(['taskkill', '/PID', str(pid), '/F'], capture_output=True, timeout=30)
                        forced.append(pid)
                if not wait_until(exited, 30):
                    return self._error('SOLIDWORKS_EXIT_TIMEOUT', 'The SolidWorks process could not be ended',
                                       stage=stage, details={'solidworks_processes': solidworks_processes(),
                                                             'restarted': False})
            stage = 'start'
            self._runtime.record_progress('solidworks_start')
            if executable and os.path.exists(executable):
                self._sw_exe_path = executable

            # COM activation starts SolidWorks exactly as an ordinary connect does. Starting the
            # executable as well would race it and leave a second instance behind.
            def ready():
                try:
                    if not self._try_connect_com():
                        return False
                    com_get(self._sw_app, 'RevisionNumber')
                    return bool(com_get(self._sw_app, 'StartupProcessCompleted', default=True))
                except Exception:
                    self._sw_app = None
                    return False
            stage = 'connect'
            if not wait_until(ready, startup_timeout_sec, interval=2):
                return self._error('SOLIDWORKS_START_FAILED', 'SolidWorks did not become ready in time',
                                   stage=stage, details={'solidworks_processes': solidworks_processes(),
                                                         'restarted': False})
            self._runtime.record_progress('solidworks_connect')
            connected = self.connect()
            after = solidworks_processes()
            reopened = None
            if reopen and documents and connected.get('success'):
                stage = 'reopen'
                self._runtime.record_progress('solidworks_reopen')
                reopened = reopen_documents(self, documents, active_path)
            message = 'SolidWorks restarted and reconnected'
            if reopened is not None:
                message += f"; {len(reopened['reopened'])} of {len(documents)} documents open again"
            return self._result(True, message, data={
                'restarted': True, 'previous_pids': [p['pid'] for p in before],
                'new_pids': [p['pid'] for p in after], 'previous_processes': before,
                'solidworks_processes': after, 'forced_termination': forced,
                'closed_documents': documents, 'discarded_unsaved': unsaved,
                **({'saved_before_restart': saved} if save_unsaved else {}),
                **(reopened or {}),
                'connected': bool(connected.get('success')), 'executable': executable,
                'elapsed_sec': round(time.monotonic() - started, 1),
                'next': ('reconcile_session(operation_id) for a quarantined session' +
                         ('' if reopened is not None else '; reopen documents by path'))})
        except Exception as exc:
            return self._error('SOLIDWORKS_RESTART_FAILED', str(exc), stage=stage,
                               details={'solidworks_processes': solidworks_processes()})
