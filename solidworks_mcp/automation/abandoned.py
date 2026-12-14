"""Threads of operations a forced restart answered and left behind.

restart_solidworks(force=true) ends SolidWorks under a call that does not return, answers the operation TERMINATED
and starts a new STA thread; the old thread ends only when its call returns. Until 6.46.0rc53 the woken thread ran
the server's usual cleanup (the MCP check of 14.12.2026): it put the process-wide sys.stdout back, so the next
script's print reached the MCP stdio stream and the client restarted the server; it restored a SolidWorks option
through COM objects of the ended process and of another thread; it could report progress into the next operation.
Code that touches shared state asks is_abandoned() first and leaves it alone on such a thread; listeners (the
journal of changed SolidWorks options) hear of every abandoned thread at once and must not call COM.
"""
from __future__ import annotations

import logging
import threading

logger = logging.getLogger(__name__)
_lock = threading.Lock()
_threads = set()
_listeners = []


def abandon(ident):
    """Mark the thread ident as left behind and tell the listeners."""
    if ident is None:
        return
    with _lock:
        _threads.add(int(ident))
        listeners = list(_listeners)
    for listener in listeners:
        try:
            listener(int(ident))
        except Exception as exc:
            logger.warning('Listener of an abandoned thread failed: %s', exc)


def is_abandoned(ident=None):
    """Whether the thread (default: the calling one) belongs to an operation a forced restart answered."""
    if not _threads:
        return False
    with _lock:
        return (threading.get_ident() if ident is None else int(ident)) in _threads


def release(ident=None):
    """The thread ended (its ident may come back for a new thread)."""
    with _lock:
        _threads.discard(threading.get_ident() if ident is None else int(ident))


def on_abandon(listener):
    """Call listener(ident) whenever a thread is abandoned (once per listener)."""
    with _lock:
        if listener not in _listeners:
            _listeners.append(listener)


def abandoned_threads():
    with _lock:
        return sorted(_threads)
