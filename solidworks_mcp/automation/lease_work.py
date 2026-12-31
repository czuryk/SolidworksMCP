"""What a session lease holds back, and the documents a session opened under it.

The lease only stopped restarts: a create of another session went through during it and nobody said a word. A call
that changes documents now needs the token of the lease (lease_token); reading needs none. acquire can wait for the
end of another lease and of the operation that runs, and release names the documents opened under the lease and closes
them on request: never one with unsaved changes, never one opened by a call without the token.
"""

from __future__ import annotations

import os
import threading
import time
from collections import OrderedDict

from .session_identity import OWN_PROCESS, process_alive

# Files or pictures, never a document: another session may ask for them during a lease.
READING_TOOLS = {'export_model', 'observe_model', 'export_file', 'export_bundle'}
_lock = threading.Lock()
_opened = OrderedDict()       # normalised path: {'path', 'tool', 'token'}


def needs_lease(name, changes):
    """Whether a call waits for the lease of another session: it changes documents (changes: what the server knows)."""
    return bool(changes) and name not in READING_TOOLS


def refusal_text(name, owner):
    """Why a changing call was refused, and what both sides do about it."""
    return (f"SolidWorks is leased by {owner['label']!r} for {owner['expires_in_sec']} s more: {name} was not executed. "
            'The session that holds the lease passes its token as lease_token (expert_tools takes it beside name); '
            "another session waits for it with session_lease(action='acquire', label=..., wait_sec=600). Reading "
            'needs no lease')


def note_opened(before, after, tool, token):
    """Remember the documents a call of this process opened while a lease of this process holds; forget the closed."""
    with _lock:
        present = {os.path.normcase(path) for path in after}
        for key in [key for key in _opened if key not in present]:
            del _opened[key]
        known = {os.path.normcase(path) for path in before}
        for path in after:
            key = os.path.normcase(path)
            if key not in known and key not in _opened and not path.startswith('unsaved: '):
                _opened[key] = {'path': path, 'tool': tool, 'token': token or None}


def opened_under(token):
    """(paths opened by calls that carried the token, [{'path', 'tool'}] opened by calls without it)."""
    with _lock:
        mine = [entry['path'] for entry in _opened.values() if token and entry['token'] == token]
        other = [{'path': entry['path'], 'tool': entry['tool']} for entry in _opened.values()
                 if not (token and entry['token'] == token)]
    return mine, other


def forget_opened():
    with _lock:
        _opened.clear()


def visible_documents(automation, paths):
    """[(path, document, unsaved)] of the open documents with a window among paths, assemblies first: closing one
    also closes the parts it holds in memory."""
    from .com_utils import com_get
    wanted = {os.path.normcase(path) for path in paths}
    found = []
    for doc in list(com_get(automation.app, 'GetDocuments', default=None) or []):
        path = str(com_get(doc, 'GetPathName', default='') or '')
        if os.path.normcase(path) in wanted and bool(com_get(doc, 'Visible', default=False)):
            found.append((path, doc, bool(com_get(doc, 'GetSaveFlag', default=False))))
    return sorted(found, key=lambda item: not item[0].lower().endswith('.sldasm'))


def close_opened(automation, token):
    """{'closed', 'kept'} of the documents opened under the lease: those with unsaved changes stay open."""
    mine, other = opened_under(token)
    closed, kept = [], []
    for path, _, unsaved in visible_documents(automation, mine):
        if unsaved:
            kept.append({'path': path, 'reason': 'unsaved changes'})
            continue
        answer = automation.close_document(document_path=path)
        if answer.get('success'):
            closed.append(path)
        else:
            kept.append({'path': path, 'reason': str(answer.get('message'))[:200]})
    kept += [{**entry, 'reason': 'opened by a call without lease_token'} for entry in other]
    return {'closed': closed, **({'kept': kept} if kept else {})}


def running_operation(state=None):
    """What writes to SolidWorks now, in any server process, from the journal of the writer; {} when nothing does."""
    from .session_lease import SessionLease, read_session_state
    try:
        journal = state if state is not None else read_session_state(SessionLease().state_path)
    except Exception:
        return {}
    if journal.get('status') != 'RUNNING' or not process_alive(journal.get('owner_pid'),
                                                               journal.get('owner_started_at')):
        return {}
    started = journal.get('started_at')
    return {'tool': journal.get('tool'), 'operation_id': journal.get('operation_id'),
            **({'elapsed_sec': round(time.time() - started, 1)} if isinstance(started, (int, float)) else {}),
            **({'document': journal['document_hint']} if journal.get('document_hint') else {}),
            **({'another_process': True} if journal.get('owner_pid') != OWN_PROCESS['pid'] else {})}


def acquire_step(arguments, taken=None):
    """One attempt of a waiting acquire: (finished, answer). The lease is taken first, so nobody else gets between,
    then the operation that still runs is waited for."""
    from .session_owner import session_lease
    if taken is None:
        answer = session_lease('acquire', arguments.get('label'), arguments.get('ttl_sec', 3600),
                               arguments.get('token'), bool(arguments.get('force')))
        if not answer['ok']:
            return answer['reason'] != 'SESSION_LEASED', answer
        taken = answer
    running = running_operation()
    if running:
        return False, {**taken, 'running_now': running}
    return True, {key: value for key, value in taken.items() if key != 'running_now'}
