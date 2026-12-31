"""Stopping a long operation between two native calls.

A COM call cannot be interrupted, and an interference check of an assembly held the session for up to 41 minutes. Such an
operation is a row of short calls, so it can stop between two of them: cancel_operation(operation_id) (expert_tools, no
COM) sets a flag, and the loops that take minutes ask for it (stopper) or raise at a safe place (check). A check that
stops answers what it has measured, passed false and reason CANCELLED; a build that stops fails with
OPERATION_CANCELLED and takes the ordinary way back (the failed edit restores the part, the failed create keeps what it
has built as <name>.failed.SLDPRT: failed_build). A single native call always runs to its end.
"""

from __future__ import annotations

import threading
import time

_LOCK = threading.Lock()
_REQUESTED = {}                 # operation id -> what asked for it
_THREAD = threading.local()     # the operation this thread runs (a thread a forced restart left behind keeps its own)


def begin(operation_id):
    """The executor starts an operation on this thread."""
    _THREAD.operation, _THREAD.observed = operation_id, False


def end():
    """The operation returned: whether a loop of it saw the request and stopped."""
    operation = getattr(_THREAD, 'operation', None)
    observed = bool(getattr(_THREAD, 'observed', False))
    _THREAD.operation, _THREAD.observed = None, False
    if operation is not None:
        with _LOCK:
            _REQUESTED.pop(operation, None)
    return observed


def request(operation_id, reason='cancel_operation'):
    """Ask an operation to stop; safe from any thread."""
    with _LOCK:
        _REQUESTED[operation_id] = reason


def requested(operation_id):
    with _LOCK:
        return operation_id in _REQUESTED


def cancelled():
    """Whether the operation of this thread was asked to stop. Asking marks the request as seen."""
    operation = getattr(_THREAD, 'operation', None)
    if operation is None or not requested(operation):
        return False
    _THREAD.observed = True
    return True


def stopper(deadline=None):
    """stop() for a loop of measurements: 'CANCELLED', 'BUDGET' once deadline (time.monotonic()) has passed, or None."""
    def stop():
        if cancelled():
            return 'CANCELLED'
        return 'BUDGET' if deadline is not None and time.monotonic() > deadline else None
    return stop


def check(where=None):
    """Raise OPERATION_CANCELLED at a place an operation can stop at."""
    if cancelled():
        from ..shape_program import ProgramError
        raise ProgramError('OPERATION_CANCELLED', 'cancel_operation stopped the operation' +
                           (f' before {where}' if where else ''), **({'stopped_before': str(where)} if where else {}))
