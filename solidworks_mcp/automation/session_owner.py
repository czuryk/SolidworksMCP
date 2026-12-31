"""A lease of the SolidWorks session that sessions take through the server.

The interactive car body session and its scheduled task shared one SolidWorks; the agent protected its work with a file
SESSION_LOCK.txt it refreshed by hand (40 minutes for operations of up to 30). One server process serves every session
of the client, and MCP gives no session identity, so the lease is voluntary: a session takes it with a label and gets
a token; restart_solidworks and the automatic restart before a build refuse while another token holds it; every
session sees who holds it (get_executor_status: session_owner). A lease ends with release, with its ttl, or when the
server process that wrote it is gone.

Since 6.46.0rc68 a call that changes documents needs the token of a lease that holds (lease_work): the
sessions of one server process look alike, the token tells them apart.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path

from .runtime import atomic_json_write
from .session_identity import OWN_PROCESS, process_alive

DEFAULT_TTL_SEC = 3600
MAX_TTL_SEC = 4 * 3600


def owner_path():
    """%LOCALAPPDATA%\\SolidworksMCP\\session-owner.json, beside the executor journal (SOLIDWORKS_MCP_OWNER_FILE
    overrides)."""
    override = os.environ.get('SOLIDWORKS_MCP_OWNER_FILE')
    if override:
        return Path(override)
    from .session_lease import SessionLease
    return SessionLease().path.with_name('session-owner.json')


def _read(path):
    try:
        with open(path, 'r', encoding='utf-8') as handle:
            record = json.load(handle)
        return record if isinstance(record, dict) else None
    except (OSError, ValueError):
        return None


def live_owner(path=None, now=None):
    """The lease record while it holds (not expired, its server process alive), else None."""
    path = Path(path or owner_path())
    record = _read(path)
    if not record:
        return None
    now = time.time() if now is None else now
    if now > float(record.get('renewed_at', 0)) + float(record.get('ttl_sec', DEFAULT_TTL_SEC)):
        return None
    server = record.get('server') or {}
    if server.get('pid') and not process_alive(server.get('pid'), server.get('created_at')):
        return None
    return record


def public(record, now=None):
    """The lease without its token: label, since, renewed, expires in."""
    if not record:
        return None
    now = time.time() if now is None else now
    expires = float(record['renewed_at']) + float(record['ttl_sec'])
    return {'label': record.get('label'), 'acquired_at': record.get('acquired_at'),
            'renewed_at': record.get('renewed_at'), 'expires_in_sec': max(0, round(expires - now)),
            'server_pid': (record.get('server') or {}).get('pid')}


def holds(token, path=None):
    """None when the call may go on (no lease, or token is the lease's), else the public record of the holder."""
    record = live_owner(path)
    if record is None or (token and token == record.get('token')):
        return None
    return public(record)


def session_lease(action='status', label=None, ttl_sec=DEFAULT_TTL_SEC, token=None, force=False, path=None):
    """acquire (label, ttl_sec) -> token; renew (token); release (token, or force); status. A dict answer."""
    path = Path(path or owner_path())
    now = time.time()
    record = live_owner(path, now)
    if action == 'status':
        return {'ok': True, 'owner': public(record, now)}
    if action == 'acquire':
        if not isinstance(label, str) or not label.strip() or len(label) > 80:
            return {'ok': False, 'reason': 'INVALID_ARGUMENT', 'message': 'acquire needs a label (1 to 80 characters)'}
        if not isinstance(ttl_sec, (int, float)) or isinstance(ttl_sec, bool) or not 60 <= ttl_sec <= MAX_TTL_SEC:
            return {'ok': False, 'reason': 'INVALID_ARGUMENT', 'message': f'ttl_sec is 60 to {MAX_TTL_SEC}'}
        if record is not None and token != record.get('token') and not force:
            return {'ok': False, 'reason': 'SESSION_LEASED', 'owner': public(record, now),
                    'message': f"The session is leased by {record.get('label')!r}: wait for its release or expiry, "
                               'or pass force=true after asking the user'}
        fresh = {'label': label.strip(), 'token': token if (record and token == record.get('token')) else
                 uuid.uuid4().hex, 'acquired_at': record.get('acquired_at') if (record and token == record.get(
                     'token')) else now, 'renewed_at': now, 'ttl_sec': float(ttl_sec),
                 'server': {'pid': OWN_PROCESS['pid'], 'created_at': OWN_PROCESS['created_at']}}
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_json_write(str(path), fresh)
        return {'ok': True, 'token': fresh['token'], 'owner': public(fresh, now),
                'note': 'Keep the token: every call that changes documents takes it as lease_token (expert_tools '
                        'beside name); renew before expires_in_sec, release at the end'}
    if action == 'renew':
        if record is None or token != record.get('token'):
            return {'ok': False, 'reason': 'LEASE_NOT_HELD', 'owner': public(record, now)}
        record['renewed_at'] = now
        atomic_json_write(str(path), record)
        return {'ok': True, 'owner': public(record, now)}
    if action == 'release':
        if record is None:
            return {'ok': True, 'owner': None}
        if token != record.get('token') and not force:
            return {'ok': False, 'reason': 'LEASE_NOT_HELD', 'owner': public(record, now)}
        try:
            path.unlink()
        except OSError:
            pass
        return {'ok': True, 'owner': None, 'released': record.get('label')}
    return {'ok': False, 'reason': 'INVALID_ARGUMENT', 'message': 'action is acquire, renew, release or status'}


class SessionOwnerOperations:
    def session_lease(self, action='status', label=None, ttl_sec=DEFAULT_TTL_SEC, token=None, force=False,
                      wait_sec=0, close_opened=False):
        """wait_sec is served by the server (it waits outside the CAD queue); here it changes nothing."""
        from .lease_work import close_opened as close_documents
        from .lease_work import forget_opened, opened_under
        documents = {}
        if action == 'release':
            record = live_owner()
            if record is not None and (token == record.get('token') or force):
                # What this session opened under the lease, closed on request while the lease still holds.
                if close_opened:
                    documents = close_documents(self, token)
                else:
                    mine, other = opened_under(token)
                    documents = {**({'opened_documents': mine} if mine else {}),
                                 **({'opened_without_token': other} if other else {})}
        answer = session_lease(action, label, ttl_sec, token, bool(force))
        if answer.get('ok') and action in {'acquire', 'release'} and not (
                action == 'acquire' and token and token == answer.get('token')):
            forget_opened()
        return self.lease_answer({**answer, **documents})

    def lease_answer(self, answer):
        """The answer of session_lease as a tool result."""
        answer = dict(answer)
        if not answer.pop('ok'):
            reason = answer.pop('reason')
            return self._error(reason, answer.pop('message', reason), details=answer or None)
        owner = answer.get('owner')
        message = (f"Session leased by {owner['label']!r} for {owner['expires_in_sec']} s" if owner else
                   'No session lease')
        if answer.get('opened_documents'):
            message += (f"; {len(answer['opened_documents'])} documents opened under it stay open "
                        '(close_opened=true closes the unchanged ones)')
        if answer.get('closed'):
            message += f"; closed {len(answer['closed'])} documents opened under it"
        return self._result(True, message, data=answer)
