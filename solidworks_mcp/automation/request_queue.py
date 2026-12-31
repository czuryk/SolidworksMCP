"""A request that arrives while SolidWorks works keeps its place.

Five agents on one SolidWorks collected 290 CAD_SESSION_BUSY answers in two days, each repeated by hand: a request
was refused at once while an operation ran detached, withdrawn when its caller stopped waiting, and refused while
another server process held the writer lock. It now stays queued under its own operation_id: the answer QUEUED says
what runs before it, wait_operation waits for it as for a running one, and only a full queue refuses.
"""

from __future__ import annotations

import os
import time

LOCK_POLL_SEC = .1
# Nobody has waited for a queued request for this long: it no longer runs (its caller has moved on).
UNCOLLECTED_SEC = 1800.


def lock_wait_limit():
    """How long a request waits for another server process that writes to SolidWorks."""
    try:
        value = float(os.environ.get('SOLIDWORKS_MCP_QUEUE_WAIT_SEC', 3600.))
    except ValueError:
        return 3600.
    return value if value >= 0 else 3600.


def elapsed(op):
    """Seconds an operation has run, without the time it stood in the queue."""
    return time.time() - op.created_at - (getattr(op, 'queued_sec', 0.) or 0.)


def ahead(op, jobs):
    """How many requests of this process run or wait before a queued one."""
    return sum(1 for other in jobs if other is not op and
               (other.status == 'RUNNING' or (other.status == 'QUEUED' and other.created_at <= op.created_at)))


def other_process(journal, own_pid):
    """What another server process runs now, from the session journal; {} when it runs nothing it named."""
    if journal.get('status') != 'RUNNING' or journal.get('owner_pid') in (None, own_pid):
        return {}
    started = journal.get('started_at')
    return {'tool': journal.get('tool'), 'server_pid': journal.get('owner_pid'), 'another_process': True,
            **({'elapsed_sec': round(time.time() - started, 1)} if isinstance(started, (int, float)) else {}),
            **({'document': journal['document_hint']} if journal.get('document_hint') else {})}


def queued_answer(op, position, blocker, leased=None):
    """Not an error: the request waits its turn. blocker: {tool, elapsed_sec, ...} of what runs now."""
    tool = blocker.get('tool')
    now = f" ({tool}, {round(blocker['elapsed_sec'])} s)" if tool and blocker.get('elapsed_sec') is not None else ''
    where = ' in another session' if blocker.get('another_process') else ''
    data = {'status': 'QUEUED', 'operation_id': op.id, 'tool': op.name, 'queue_position': position,
            'queued_sec': round(time.time() - op.created_at, 1),
            **({'running_now': blocker} if blocker else {}), **({'session_owner': leased} if leased else {}),
            'next': 'wait_operation',
            'next_hint': 'The request runs by itself when SolidWorks is free: do not repeat it, collect it with '
                         'wait_operation(operation_id); cancel_operation withdraws it'}
    return {'success': True, 'error_code': 0, 'error_name': 'swSuccess',
            'message': f'Queued: SolidWorks is busy{where}{now}. Collect it with wait_operation(operation_id)',
            'data': data}
