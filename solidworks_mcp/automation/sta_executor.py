"""One STA owner, bounded waiting, and durable unknown-outcome quarantine.

A caller waits for a bounded time. Expiry or cancellation of that wait never
cancels a COM invocation and never changes its outcome: the operation stays
RUNNING and its result is collected later by operation_id. The owner retains
the OS lease until the callback actually returns. The journal blocks the
session only for a really unknown outcome: the owner process died, a native
client was killed, a UI watchdog gave up, or a failed mutation could not
confirm its rollback. An operation starts only once its RUNNING record is on
disk: a journal that cannot record the start answers NOT_EXECUTED. A finished
operation keeps its outcome when its final record cannot be written: the
record waits in memory and is written between operations or before the next.
A request that finds SolidWorks busy, here or in another server process, waits
its turn under its own operation_id (request_queue).
"""

import asyncio
import copy
import hashlib
import json
import math
import os
import queue
import threading
import time
import uuid
from concurrent.futures import Future
from dataclasses import dataclass, field

from . import abandoned
from .runtime import atomic_json_write
from .progress import update_progress, progress_snapshot
from .operation_results import OperationResults
from .request_queue import LOCK_POLL_SEC, UNCOLLECTED_SEC, ahead, elapsed, lock_wait_limit, other_process, queued_answer
from .session_identity import OWN_PROCESS, process_alive, solidworks_processes
from .session_lease import (SessionLease, SessionBusy, SessionQuarantined,
                            UNRESOLVED, read_session_state)


DEFAULT_SYNC_WAIT_SEC = 45.0


def sync_wait_limit():
    """Longest time one tool call of an unknown client may block: many MCP clients cut a request at 60 s."""
    try:
        value = float(os.environ.get('SOLIDWORKS_MCP_SYNC_WAIT_SEC', DEFAULT_SYNC_WAIT_SEC))
    except ValueError:
        return DEFAULT_SYNC_WAIT_SEC
    return value if math.isfinite(value) and value > 0 else DEFAULT_SYNC_WAIT_SEC


def _seconds(name, default):
    try:
        value = float(os.environ.get(name, default))
    except ValueError:
        return default
    return value if math.isfinite(value) and value > 0 else default


def max_wait_limit():
    """Longest wait a caller may ask for (wait_sec, execution_timeout_sec).

    20 minutes stays below the 30-minute idle timeout of Claude Code even if no progress
    notification reached it.
    """
    return _seconds('SOLIDWORKS_MCP_MAX_WAIT_SEC', 1200.)


def long_wait_default():
    """Default wait for clients that keep a tool call open for minutes: a whole build or export."""
    return _seconds('SOLIDWORKS_MCP_LONG_WAIT_SEC', 600.)


def failure(code, message, **data):
    return {'success': False, 'message': message, 'error_code': -1,
            'error_name': code, 'data': data}


def summary(result):
    data = result.get('data') or {}
    return {'success': bool(result.get('success')), 'error_name': (data.get('error') or {}).get('code') or result.get('error_name'),
            'message': str(result.get('message', ''))[:300],
            'document': data.get('document'), 'revision': data.get('revision'),
            'status': data.get('status'), 'output_path': data.get('output_path')}


def rollback_unconfirmed(result):
    """A failed mutation that started native work and could not prove its rollback."""
    if result.get('success'):
        return False
    error = (result.get('data') or {}).get('error') or {}
    started = (error.get('details') or {}).get('native_mutation_started')
    return error.get('document_restored') is False and started is True


def snapshot(op, full=False):
    """The state of an operation; full keeps all 30 output lines of a script (get_executor_status)."""
    progress = progress_snapshot(op.progress)
    if progress and progress.get('stdout_tail') and not full:
        from .python_output import clip_tail
        progress['stdout_tail'] = clip_tail(progress['stdout_tail'])
    return {'status': op.status, 'operation_id': op.id, 'tool': op.name,
            'elapsed_sec': round(elapsed(op), 1), 'stage': op.stage,
            'progress': progress, 'next': 'wait_operation'}


def compact_progress(progress, tail=True):
    """The counters a caller reads in a RUNNING answer: phase, done of total, percent, ETA, stall.

    A running execute_python adds the last 5 output lines (at most 400 characters) and the line count.
    """
    if not progress:
        return None
    result = {'phase': progress.get('phase'), 'completed': progress.get('completed'), 'total': progress.get('total'),
              'percent': progress.get('phase_percent'), 'eta_sec': progress.get('eta_sec'),
              'warning': progress.get('warning')}
    if progress.get('component'):
        result['at'] = progress['component']
    if tail and progress.get('stdout_tail'):
        from .python_output import clip_tail
        result['tail'] = clip_tail(progress['stdout_tail'])
        result['lines'] = progress.get('stdout_lines')
    return {key: value for key, value in result.items() if value is not None}


STUCK_AFTER_SEC = 300.


def running(op, solidworks=None):
    """Not an error: the caller stopped waiting, the operation did not stop.

    About 300 bytes (up to 400 more with the output tail of a script): every RUNNING answer lands
    in the caller's context, a long build can produce several, and the full progress record is
    one get_executor_status away. solidworks: COM-free facts of the
    SolidWorks process read for this answer: a dialog in the way, whether the window answers.
    """
    snapshot_now = progress_snapshot(op.progress)
    progress = compact_progress(snapshot_now)
    spent = round(elapsed(op), 1)
    data = {'status': 'RUNNING', 'operation_id': op.id, 'tool': op.name,
            'elapsed_sec': spent, 'stage': op.stage, **({'cancel_requested': True} if getattr(op, 'cancel_requested', False) else {})}
    if progress:
        if progress.get('phase') == op.stage:
            progress.pop('phase')
        if progress:
            data['progress'] = progress
    if solidworks:
        data['solidworks'] = solidworks
        quiet = min((snapshot_now or {}).get('seconds_without_progress', 0.),
                    (snapshot_now or {}).get('seconds_without_cpu', float('inf')))
        no_progress = (snapshot_now or {}).get('seconds_without_progress', 0.)
        cpu_quiet = (snapshot_now or {}).get('seconds_without_cpu')
        if solidworks.get('dialogs'):
            data['next_hint'] = ('A SolidWorks dialog holds the operation: a person answers it in SolidWorks '
                                 '(get_environment_status names its buttons), then wait_operation again')
            if spent > STUCK_AFTER_SEC and no_progress > STUCK_AFTER_SEC:
                # R1 (live 13.12.2026): a dialog nobody answered for minutes is a hang the forced restart ends.
                data['stuck_suspected'] = True
                data['next_hint'] += (f'; unanswered for {round(no_progress)} s, expert_tools restart_solidworks with '
                                      'force=true ends SolidWorks (unsaved changes are lost; saved documents open '
                                      'again)')
        elif (spent > STUCK_AFTER_SEC and quiet > STUCK_AFTER_SEC and
              (solidworks.get('responding') is False or (cpu_quiet is not None and cpu_quiet > STUCK_AFTER_SEC))):
            data['stuck_suspected'] = True
            window = ', its window does not answer,' if solidworks.get('responding') is False else ''
            data['next_hint'] = (f'SolidWorks has shown no progress{window} and used no CPU time for {round(quiet)} s: '
                                 'expert_tools restart_solidworks with force=true ends it and starts it again '
                                 '(unsaved changes are lost; saved documents open again)')
    data['next'] = 'wait_operation'
    return {'success': True, 'error_code': 0, 'error_name': 'swSuccess',
            'message': 'Still running: collect it with wait_operation(operation_id)', 'data': data}


def describe_busy(op):
    """' (tool, running N s, stage S, no progress for M s)' of the operation in the way; '' without one."""
    if op is None:
        return ''
    parts = [str(op.name), 'running %d s' % round(elapsed(op))]
    if op.stage and op.stage not in {'running', 'queued'}:
        parts.append('stage ' + str(op.stage))
    quiet = (progress_snapshot(op.progress) or {}).get('seconds_without_progress')
    if isinstance(quiet, (int, float)) and quiet >= 60:
        parts.append('no progress for %d s' % round(quiet))
    return ' (' + ', '.join(parts) + ')'


def busy(message, op=None):
    error = SessionBusy(message)
    error.details = {**snapshot(op), 'request_executed': False} if op else {}
    return error


@dataclass
class Operation:
    name: str
    arguments: dict
    callback: object
    deadline: float
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    status: str = 'QUEUED'
    created_at: float = field(default_factory=time.time)
    response: Future = field(default_factory=Future)
    result: object = None
    record: dict = field(default_factory=dict)
    recovery_id: str = ''
    stop_event: object = field(default_factory=threading.Event)
    stage: str = 'queued'
    progress: dict = field(default_factory=dict)
    # No caller is waiting any more; the result is collected by operation_id.
    detached: bool = False
    # Recovery tooling: may run in a quarantined session and never replaces its journal.
    maintenance: bool = False
    # How the views of the result travel (return_images of the call); wait_operation renders them the same way.
    image_mode: str = ''
    # R1: its SolidWorks was ended outside the queue (restart_solidworks force=true).
    terminated: bool = False
    # R1: force_reset answered it and freed the queue while its thread was still inside the call.
    reset: bool = False
    # The writer lease its thread holds while it runs (force_reset releases it for the next thread).
    lease: object = None
    # cancel_operation asked it to stop between two native calls.
    cancel_requested: bool = False
    # How long it stood in the queue, and when its last caller stopped waiting for its turn.
    queued_sec: float = 0.
    left_at: float = 0.


class StaExecutor:
    def __init__(self, lease_path=None, *, identity_provider=solidworks_processes,
                 initialize=None, finalize=None, pump=None, max_pending=8):
        self.lease_path = SessionLease(lease_path).path
        self.state_path = SessionLease(lease_path).state_path
        self.results = OperationResults(self.lease_path.parent / 'request-receipts.sqlite3')
        self.identity_provider = identity_provider
        self.initialize = initialize or self._initialize_com
        self.finalize = finalize or self._finalize_com
        self.pump = pump or self._pump_com
        self.max_pending = max_pending
        self._queue = queue.Queue()
        self._lock = threading.RLock()
        self._jobs = {}
        self._active = None
        self._thread = None
        self._startup_error = None
        self._closed = False
        # Called before a RUNNING answer is built (the server samples the CPU of SolidWorks).
        self.before_running = None
        # R3: COM-free facts of the SolidWorks process for a RUNNING answer (dialogs, a window that answers).
        self.running_facts = None
        # The final record of a finished operation that could not be written (the journal still says RUNNING for
        # it), and when the STA thread tries again between operations.
        self._unwritten = None
        self._unwritten_retry_at = 0.

    @staticmethod
    def _initialize_com():
        import pythoncom
        pythoncom.CoInitializeEx(pythoncom.COINIT_APARTMENTTHREADED)

    @staticmethod
    def _finalize_com():
        import pythoncom
        pythoncom.CoUninitialize()

    @staticmethod
    def _pump_com():
        import pythoncom
        pythoncom.PumpWaitingMessages()

    def _read(self):
        return read_session_state(self.state_path)

    def _write(self, record):
        atomic_json_write(self.state_path, record)

    def _journal_failed(self, op, exc):
        """Answer a request that never started: the journal could not be written before its callback (lock held)."""
        op.status = 'NOT_EXECUTED'
        op.stop_event.set()
        op.result = failure('NOT_EXECUTED', 'Request was not executed: the session journal could not be written, so '
                            'nothing reached SolidWorks. Repeat the call', operation_id=op.id, status=op.status,
                            request_executed=False, reason='JOURNAL_WRITE_FAILED', journal_error=str(exc))
        if not op.response.done():
            op.response.set_result(op.result)

    def _write_unwritten(self):
        """Write the final record a failed write left in memory (session lease and lock held); raises if it fails.

        A journal that moved on meanwhile (another process reconciled the RUNNING record) is left as it is.
        """
        record = self._unwritten
        if record is None:
            return
        current = self._read()
        if current.get('status') == 'RUNNING' and current.get('operation_id') == record.get('operation_id'):
            self._write(record)
        self._unwritten = None

    def _retry_unwritten(self):
        """Between operations, at most once a second: write the final record a failed write left in memory."""
        if self._unwritten is None or time.monotonic() < self._unwritten_retry_at:
            return
        self._unwritten_retry_at = time.monotonic() + 1.
        try:
            with SessionLease(self.lease_path, recovery=True):
                with self._lock:
                    self._write_unwritten()
        except Exception:
            pass  # Another process holds the lease, or the write failed again: the next idle second tries again.

    def submit(self, name, arguments, callback, deadline=1800, *, recovery_id='', detached=False,
               maintenance=False):
        """Queue one operation. deadline is a runtime hint for watchdogs, not a cancellation."""
        deadline = float(deadline)
        if not 0 < deadline <= 1800:
            raise ValueError('The operation runtime hint must be in (0, 1800]')
        with self._lock:
            if self._closed:
                raise RuntimeError('Executor is closed')
            if self._active and self._active.status == 'OUTCOME_UNKNOWN':
                raise SessionQuarantined('An abandoned operation has not returned')
            if self._active and self._active.detached and (maintenance or recovery_id):
                # A restart or a reconciliation that fires minutes later would surprise everyone.
                raise busy('Another operation is still running' + describe_busy(self._active) +
                           '; collect it with wait_operation before the next CAD call', self._active)
            waiting = [j for j in self._jobs.values() if j.status == 'QUEUED']
            if len(waiting) >= self.max_pending:
                raise busy(f'The CAD queue is full ({len(waiting)} requests wait'
                           + (describe_busy(self._active) if self._active else '')
                           + '): collect or cancel them before the next call', self._active)
            op = Operation(name, copy.deepcopy(arguments), callback, deadline,
                           recovery_id=recovery_id, detached=detached, maintenance=maintenance)
            # Retain bounded recent results, never discard pending work.
            for key in list(self._jobs):
                if len(self._jobs) < 64:
                    break
                if self._jobs[key].status not in {'QUEUED', 'RUNNING', 'OUTCOME_UNKNOWN'}:
                    del self._jobs[key]
            self._jobs[op.id] = op
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, args=(self._queue,), name='SolidWorks-STA',
                                                daemon=True)
                self._thread.start()
            self._queue.put(op)
            return op

    def active_facts(self):
        """R1: how long the running operation has gone without progress; None when nothing runs."""
        with self._lock:
            op = self._active
            if op is None:
                return None
            progress = progress_snapshot(op.progress) or {}
            spent = round(elapsed(op), 1)
            return {'operation_id': op.id, 'tool': op.name, 'status': op.status, 'stage': op.stage,
                    'elapsed_sec': spent,
                    'seconds_without_progress': progress.get('seconds_without_progress', spent),
                    'seconds_without_cpu': progress.get('seconds_without_cpu'),
                    'solidworks_processes': copy.deepcopy((op.record or {}).get('solidworks_processes')),
                    'document_hint': (op.record or {}).get('document_hint')}

    def force_reset(self, reason='SOLIDWORKS_TERMINATED', join_sec=15.):
        """R1: the SolidWorks of the running operation was ended outside the queue; free the queue for the next call.

        The operation is marked terminated. A COM call into an ended server usually returns within seconds; the
        operation then finishes on its own thread as TERMINATED. When it does not return within join_sec, it is
        answered here (TERMINATED: its SolidWorks is gone, so nothing it started can still change a document), the
        lease its thread holds is released, the requests queued behind it are withdrawn and the next call starts a
        new STA thread; the old thread ends when its call returns, and its late result is dropped.
        """
        with self._lock:
            op = self._active
            if op is None:
                return {'operation_id': None, 'returned': None}
            op.terminated = True
            op.stop_event.set()
        deadline = time.monotonic() + max(0., float(join_sec))
        while time.monotonic() < deadline:
            with self._lock:
                if op.response.done() and self._active is not op:
                    return {'operation_id': op.id, 'returned': True, 'status': op.status}
            time.sleep(.05)
        withdrawn = []
        with self._lock:
            if op.response.done() and self._active is not op:
                return {'operation_id': op.id, 'returned': True, 'status': op.status}
            op.reset = True
            op.status = 'TERMINATED'
            op.stage = 'terminated'
            # 6.46.0rc53: the thread is left behind before the next one starts; when its call returns it touches
            # nothing shared (output streams, SolidWorks options, the journal, the progress of the next operation).
            abandoned.abandon(self._thread.ident if self._thread is not None else None)
            if op.record:
                op.record.update(status='TERMINATED', reason=reason, terminated_at=time.time())
                try:
                    self._write(op.record)
                except Exception as exc:
                    op.record['journal_error'] = str(exc)
            op.result = failure('SOLIDWORKS_TERMINATED', 'SolidWorks was ended while this operation ran; its '
                                'unsaved changes are lost', operation_id=op.id, reason=reason, worker_returned=False)
            if not op.response.done():
                op.response.set_result(op.result)
            lease, op.lease = op.lease, None
            old_queue = self._queue
            while True:
                try:
                    waiting = old_queue.get_nowait()
                except queue.Empty:
                    break
                old_queue.task_done()
                if waiting is None or waiting.status != 'QUEUED':
                    continue
                waiting.status = 'NOT_EXECUTED'
                waiting.stop_event.set()
                waiting.result = failure('NOT_EXECUTED', 'Request was not executed: SolidWorks was ended while '
                                         'another operation ran; repeat it', operation_id=waiting.id,
                                         request_executed=False)
                if not waiting.response.done():
                    waiting.response.set_result(waiting.result)
                withdrawn.append(waiting.id)
            # The old thread leaves its loop when its call returns.
            old_queue.put(None)
            self._queue = queue.Queue()
            self._thread = None
            self._active = None
        if lease is not None:
            try:
                lease.close()
            except Exception:
                pass
        return {'operation_id': op.id, 'returned': False, 'status': 'TERMINATED', 'withdrawn': withdrawn}

    async def wait(self, op, wait_sec=None, *, withdraw_queued=True):
        """Wait a bounded time for the result; a started operation is never affected.

        A request still queued when the time is over keeps its place (QUEUED); withdraw_queued withdraws it when the
        call itself is cancelled (nobody knows its operation_id), and a restart or reconciliation never waits on.
        """
        loop = asyncio.get_running_loop()
        op.left_at = 0.
        finished = asyncio.Event()

        def notify(_):
            try:
                loop.call_soon_threadsafe(finished.set)
            except RuntimeError:
                pass  # The waiting loop is already closed.
        op.response.add_done_callback(notify)
        try:
            await asyncio.wait_for(finished.wait(), wait_sec)
        except asyncio.TimeoutError:
            if self.before_running is not None:
                try:
                    self.before_running()
                except Exception:
                    pass
            facts = None
            if self.running_facts is not None:
                try:
                    facts = self.running_facts()
                except Exception:
                    facts = None
            return self.release_waiter(op, withdraw_queued and bool(op.maintenance or op.recovery_id), facts)
        except asyncio.CancelledError:
            self.release_waiter(op, withdraw_queued)
            raise
        return op.response.result()

    def release_waiter(self, op, withdraw_queued=True, facts=None):
        """The caller stops waiting: withdraw a request that never started, keep a started one."""
        with self._lock:
            if op.response.done():
                return op.response.result()
            if op.status == 'QUEUED' and withdraw_queued:
                op.status = 'NOT_EXECUTED'
                op.stop_event.set()
                blocker = self._active if self._active is not op else None
                op.result = failure(
                    'CAD_SESSION_BUSY', 'Request was not executed: another operation is still running'
                    + describe_busy(blocker) + '. Collect it with wait_operation, then repeat this call',
                    **({**snapshot(blocker), 'request_executed': False} if blocker
                       else {'request_executed': False}))
                op.response.set_result(op.result)
                return op.result
            op.detached = True
            if op.status == 'QUEUED':
                op.left_at = time.time()
                return queued_answer(op, ahead(op, self._jobs.values()), self._running_now())
            return running(op, facts)

    def _running_now(self):
        """What a queued request waits for: the operation of this process, else that of another one (lock held)."""
        if self._active is not None:
            return {'operation_id': self._active.id, 'tool': self._active.name, 'stage': self._active.stage,
                    'elapsed_sec': round(elapsed(self._active), 1)}
        try:
            return other_process(self._read(), OWN_PROCESS['pid'])
        except Exception:
            return {}

    def find(self, operation_id):
        with self._lock:
            return self._jobs.get(operation_id)

    def report_stage(self, stage):
        """Publish the current phase of the running operation; safe from any thread."""
        if abandoned.is_abandoned():
            # A thread a forced restart left behind reports nothing into the operation that runs now.
            return
        with self._lock:
            if self._active is not None:
                event = stage if isinstance(stage, dict) else {'stage': str(stage)}
                self._active.progress = update_progress(self._active.progress, event)
                self._active.stage = self._active.progress['phase'][:80]

    def operation_snapshot(self, op):
        with self._lock:
            return snapshot(op)

    def annotate(self, **facts):
        """Add recovery facts of the running operation to the durable journal."""
        if abandoned.is_abandoned():
            return False
        with self._lock:
            op = self._active
            if op is None or op.status != 'RUNNING' or not op.record:
                return False
            op.record.update(facts)
            self._write(op.record)
            return True

    def abandon(self, operation_id, reason):
        with self._lock:
            op = self._jobs[operation_id]
            if op.status not in {'QUEUED', 'RUNNING'}:
                return
            op.stop_event.set()
            if op.status == 'QUEUED':
                op.status = 'NOT_EXECUTED'
                result = failure('NOT_EXECUTED', 'Request stopped before CAD execution',
                                 operation_id=op.id, reason=reason)
            else:
                op.status = 'OUTCOME_UNKNOWN'
                op.record.update(status=op.status, reason=reason, quarantined_at=time.time())
                try:
                    self._write(op.record)
                except Exception as exc:
                    op.record['journal_error'] = str(exc)
                result = failure('OUTCOME_UNKNOWN', 'COM may still be running; do not retry',
                                 operation_id=op.id, reason=reason, worker_still_running=True,
                                 recovery='get_executor_status, then reconcile_session after return')
                op.result = result
            if not op.response.done():
                op.response.set_result(result)

    def cancel(self, operation_id=None):
        """cancel_operation: ask the running operation to stop between two native
        calls; a queued one is withdrawn. Never touches COM: the loops of the operation read the request
        (cancellation.stopper, cancellation.check), and one native call always runs to its end."""
        from . import cancellation
        with self._lock:
            op = self._active if operation_id is None else self._jobs.get(operation_id)
            if op is None:
                return None
            if op.status == 'QUEUED':
                self.abandon(op.id, 'CANCELLED')
                return {'operation_id': op.id, 'tool': op.name, 'status': op.status, 'request_executed': False}
            if op.status != 'RUNNING':
                return {'operation_id': op.id, 'tool': op.name, 'status': op.status, 'finished': True}
            cancellation.request(op.id)
            op.cancel_requested = True
            return {**snapshot(op), 'cancel_requested': True}

    def current_operation(self):
        """Only the owning STA may bind a native watchdog to its operation."""
        with self._lock:
            if self._thread is None or threading.get_ident() != self._thread.ident:
                raise RuntimeError('Current operation is accessible only on the STA owner')
            return self._active

    def _owner_alive(self, journal):
        """Whether the process that journalled a RUNNING operation still owns it."""
        pid, created = journal.get('owner_pid'), journal.get('owner_started_at')
        if pid == OWN_PROCESS['pid'] and created == OWN_PROCESS['created_at']:
            return bool(self._active and self._active.status == 'RUNNING' and
                        journal.get('operation_id') == self._active.id)
        # Records without a start time cannot rule out a reused PID.
        return process_alive(pid, created)

    def status(self, operation_id=None, *, include_result=False):
        with self._lock:
            try:
                journal = self._read()
            except SessionQuarantined as exc:
                journal = {'status': 'JOURNAL_UNREADABLE', 'error': str(exc)}
            unwritten = self._unwritten
            if (unwritten is not None and journal.get('status') == 'RUNNING' and
                    journal.get('operation_id') == unwritten.get('operation_id')):
                # That operation finished here; its RUNNING record on disk waits for the final one.
                journal = {**unwritten, 'unwritten': True}
            state = journal.get('status')
            owner_alive = self._owner_alive(journal) if state == 'RUNNING' else None
            # RUNNING with a live owner is ordinary work; with a dead owner it is an orphan.
            working = bool(state == 'RUNNING' and owner_alive)
            result = {'journal': journal, 'worker_busy': self._active is not None,
                      'worker_scope': 'this_MCP_process',
                      'sta_thread_id': self._thread.ident if self._thread else None,
                      'pending_count': sum(j.status == 'QUEUED' for j in self._jobs.values()),
                      **({'queue': [{'operation_id': j.id, 'tool': j.name,
                                     'queued_sec': round(time.time() - j.created_at, 1)}
                                    for j in self._jobs.values() if j.status == 'QUEUED']}
                         if any(j.status == 'QUEUED' for j in self._jobs.values()) else {}),
                      'busy': working,
                      'quarantined': state in UNRESOLVED | {'JOURNAL_UNREADABLE'} and not working}
            if state == 'RUNNING':
                result['owner_alive'] = owner_alive
                if not owner_alive:
                    result['cause'] = 'MCP_OWNER_PROCESS_EXITED'
                    result['recovery'] = {
                        'tool': 'restart_solidworks', 'via': 'expert_tools',
                        'why': 'The MCP process that owned the COM call exited before it returned',
                        'then': {'tool': 'reconcile_session',
                                 'arguments': {'operation_id': journal.get('operation_id')}}}
            if self._active is not None:
                result['active'] = snapshot(self._active, full=True)
            if operation_id:
                op = self._jobs.get(operation_id)
                if op:
                    # All 30 output lines once: the running operation already shows them under active.
                    result['operation'] = {**snapshot(op, full=op is not self._active),
                                           'result_available': op.result is not None,
                                           'result_summary': summary(op.result) if op.result else None}
                    if op.result is not None:
                        del result['operation']['next']
                        if journal.get('operation_id') == op.id:
                            # Same operation: state its summary once.
                            result['journal'] = {k: v for k, v in journal.items() if k != 'result_summary'}
                    if include_result:
                        result['operation']['result'] = op.result
                elif journal.get('operation_id') == operation_id:
                    result['operation'] = {**journal, 'result_available': False}
                else:
                    result['operation'] = None
            return copy.deepcopy(result)

    def list_jobs(self):
        with self._lock:
            return [{'job_id': j.id, 'tool': j.name, 'status': j.status}
                    for j in self._jobs.values()]

    def _recovery_allowed(self, previous, op):
        if previous.get('operation_id') != op.recovery_id:
            raise SessionQuarantined('Recovery operation_id does not match the session journal')
        if (previous.get('status') in {'RETURNED_LATE', 'ROLLBACK_UNCONFIRMED'} and
                not previous.get('native_outcome_unknown')):
            # The callback returned in a live owner: inspecting native state is enough.
            return False
        if previous.get('status') not in UNRESOLVED:
            raise SessionQuarantined('This session does not require reconciliation')
        current = self.identity_provider()
        before = previous.get('solidworks_processes')
        boundary = previous.get('quarantined_at', previous.get('started_at', time.time()))
        if not before and not previous.get('quarantined_at'):
            # The original call may itself have launched the current SW process.
            previous.update(quarantined_at=time.time(), native_outcome_unknown=True)
            self._write(previous)
            raise SessionQuarantined('No pre-call SW identity; restart SolidWorks after this recovery check')
        # A restarted MCP is not evidence that the out-of-process COM server stopped.
        if (before is None or not current or
                any(p in current for p in before) or
                any(p['created_at'] <= boundary for p in current)):
            raise SessionQuarantined(
                'The COM call of this operation was never seen to return, so only the end of that SolidWorks '
                'process proves it stopped: call expert_tools restart_solidworks, then reconcile_session again')
        return True

    def _execute(self, op):
        # Until the final record a failed write left in memory is written, the journal says RUNNING for a finished
        # operation of this process: the lease does not refuse for that, the check is made once it is written.
        unwritten = self._unwritten is not None
        lease = SessionLease(self.lease_path, recovery=bool(op.recovery_id) or op.maintenance or unwritten)
        if not self._acquire(lease, op):
            return
        try:
            self._execute_leased(op, lease, unwritten)
        finally:
            lease.close()

    def _acquire(self, lease, op):
        """The writer lock for one operation, waited for while another server process holds it (it answered
        CAD_SESSION_BUSY at once). False when the request was withdrawn meanwhile."""
        started = time.monotonic()
        while True:
            try:
                lease.acquire()
                return True
            except SessionQuarantined:
                raise
            except SessionBusy as exc:
                waited = time.monotonic() - started
                if op.maintenance or op.recovery_id or waited >= lock_wait_limit():
                    exc.details = {'request_executed': False, 'waited_sec': round(waited, 1),
                                   **({'running_now': other} if (other := self._other_process()) else {})}
                    raise
            with self._lock:
                if op.status != 'QUEUED' or self._closed:
                    return False
                op.stage = 'waiting_for_another_server'
            if self._startup_error is None:
                self.pump()
            time.sleep(LOCK_POLL_SEC)

    def _other_process(self):
        try:
            return other_process(self._read(), OWN_PROCESS['pid'])
        except Exception:
            return {}

    def _execute_leased(self, op, lease, unwritten):
        """The operation itself, the writer lock held."""
        with self._lock:
            if op.status != 'QUEUED':
                return
            if op.left_at and time.time() - op.left_at > UNCOLLECTED_SEC:
                # Its caller has not asked for it for half an hour; running it now would surprise.
                self.abandon(op.id, 'NOT_COLLECTED')
                return
            try:
                self._write_unwritten()
            except SessionQuarantined:
                raise
            except Exception as exc:
                self._journal_failed(op, exc)
                return
            previous = self._read()
            if unwritten and not (op.recovery_id or op.maintenance) and previous.get('status') in UNRESOLVED:
                raise SessionQuarantined('Previous CAD outcome is unresolved; use reconcile_session')
            restarted = self._recovery_allowed(previous, op) if op.recovery_id else False
            # The unresolved record must survive maintenance: reconcile_session verifies against it.
            keep_journal = op.maintenance and previous.get('status') in UNRESOLVED
            identity = self.identity_provider()
            record = {'operation_id': op.id, 'tool': op.name, 'status': 'RUNNING',
                      'owner_pid': OWN_PROCESS['pid'],
                      'owner_started_at': OWN_PROCESS['created_at'],
                      'started_at': time.time(),
                      'solidworks_processes': identity,
                      'arguments_sha256': hashlib.sha256(json.dumps(
                          op.arguments, sort_keys=True, default=str).encode()).hexdigest(),
                      'document_hint': op.arguments.get('document_path') or
                                       op.arguments.get('output_path') or op.arguments.get('filepath')}
            if op.recovery_id:
                record['reconciles'] = op.recovery_id
            if not keep_journal:
                try:
                    self._write(record)
                except Exception as exc:
                    # The journal still holds the previous record and the callback never ran: nothing reached
                    # SolidWorks, so the request is not executed and the session is not quarantined.
                    self._journal_failed(op, exc)
                    return
            # The operation counts as started only once its RUNNING record is on disk.
            op.lease = lease
            op.status = 'RUNNING'
            op.queued_sec = max(0., time.time() - op.created_at)
            op.stage = 'running'
            self._active = op
            op.record = {} if keep_journal else record
        from . import cancellation
        cancellation.begin(op.id)
        try:
            result = op.callback(restarted) if op.recovery_id else op.callback()
            if not isinstance(result, dict):
                raise TypeError('Executor callbacks must return a plain result dictionary')
        except BaseException as exc:
            result = failure('EXECUTOR_CALLBACK_FAILED', str(exc))
        finally:
            # Whether a loop of the operation saw cancel_operation and stopped (its answer says at what).
            stopped = cancellation.end()
        with self._lock:
            op.lease = None
            if op.reset:
                # force_reset answered this operation and another thread may already write the journal.
                return
            unknown_native = bool((result.get('data') or {}).get('native_outcome_unknown'))
            if op.terminated:
                # R1: its SolidWorks was ended; the outcome is known (nothing unsaved survived).
                op.status = 'TERMINATED'
                result = failure('SOLIDWORKS_TERMINATED', 'SolidWorks was ended while this operation ran; its '
                                 'unsaved changes are lost', operation_id=op.id, worker_returned=True,
                                 original_result=summary(result))
            elif unknown_native:
                op.status = 'OUTCOME_UNKNOWN'
                op.record.update(native_outcome_unknown=True, quarantined_at=time.time())
                result = failure('OUTCOME_UNKNOWN', 'Native client ended without proving the COM call stopped',
                                 native_outcome_unknown=True, original_result=result,
                                 recovery='A verified SolidWorks restart is required')
            elif op.status == 'OUTCOME_UNKNOWN' or (op.recovery_id and not result.get('success')):
                op.status = 'RETURNED_LATE'
            elif rollback_unconfirmed(result):
                op.status = 'ROLLBACK_UNCONFIRMED'
                op.record.update(quarantined_at=time.time())
                result.setdefault('data', {})['recovery'] = {
                    'tool': 'reconcile_session', 'arguments': {'operation_id': op.id},
                    'reason': 'The failed mutation did not confirm its rollback'}
            else:
                # A returned callback is a known outcome, however long it took. CANCELLED when
                # cancel_operation stopped it between two native calls; what it measured until then stands.
                op.status = 'RECONCILED' if op.recovery_id else 'CANCELLED' if stopped else 'COMPLETED'
            op.stage = 'finished'
            journal_error = None
            if not keep_journal:
                op.record.update(status=op.status, returned_at=time.time(), result_summary=summary(result))
                try:
                    self._write(op.record)
                except Exception as exc:
                    # The callback returned: its outcome stands. The journal on disk still says RUNNING for it;
                    # the final record is written between operations, or before the next one at the latest.
                    journal_error = str(exc)
                    self._unwritten = dict(op.record)
                    self._unwritten_retry_at = time.monotonic() + 1.
            op.result = result
            executor = {'operation_id': op.id, 'status': op.status,
                        **({'queued_ms': round(op.queued_sec * 1000)} if op.queued_sec >= 1. else {})}
            if journal_error:
                executor['journal_error'] = journal_error
            # The final answer carries the whole output: no tail here.
            progress = compact_progress(progress_snapshot(op.progress), tail=False)
            if progress:
                executor['progress'] = progress
            result.setdefault('data', {})['executor'] = executor
            if not result.get('success'):
                result['data'].setdefault('operation_id', op.id)
                result['data'].setdefault('stage', op.progress.get('phase', 'running'))
        # Disk I/O and asset copies must not hold the status/progress lock.
        persistence_error = None
        try:
            self.results.save(op, result)
        except Exception as exc:
            persistence_error = {
                'saved': False, 'error_name': getattr(exc, 'code', 'OPERATION_RESULT_NOT_PERSISTED'),
                'message': str(exc)}
        with self._lock:
            if persistence_error:
                result['data']['result_persistence'] = {
                    **persistence_error}
            if not op.response.done():
                op.response.set_result(result)

    def _run(self, work=None):
        # Each STA thread serves its own queue: force_reset gives the next thread a new one.
        work = work if work is not None else self._queue
        initialized = False
        try:
            try:
                self.initialize()
                initialized = True
            except Exception as exc:
                self._startup_error = str(exc)
            while True:
                try:
                    op = work.get(timeout=.05)
                except queue.Empty:
                    self._retry_unwritten()
                    if initialized:
                        self.pump()
                    continue
                if op is None:
                    break
                try:
                    if self._startup_error:
                        raise RuntimeError(self._startup_error)
                    self._execute(op)
                except Exception as exc:
                    with self._lock:
                        code = ('SESSION_QUARANTINED' if isinstance(exc, SessionQuarantined)
                                else 'CAD_SESSION_BUSY' if isinstance(exc, SessionBusy)
                                else 'EXECUTOR_FAILED')
                        started = op.status in {'RUNNING', 'OUTCOME_UNKNOWN'}
                        op.status = 'OUTCOME_UNKNOWN' if started else 'NOT_EXECUTED'
                        if started:
                            # Never leave RUNNING behind: a live owner would read as busy forever.
                            op.record.update(status=op.status, reason='EXECUTOR_FAILED',
                                             quarantined_at=time.time())
                            try:
                                self._write(op.record)
                            except Exception:
                                pass
                        op.result = failure(code, str(exc), **{
                            **getattr(exc, 'details', {}), 'operation_id': op.id, 'status': op.status})
                        if not op.response.done():
                            op.response.set_result(op.result)
                finally:
                    with self._lock:
                        if self._active is op:
                            self._active = None
                    work.task_done()
                if initialized:
                    self.pump()
        finally:
            if initialized:
                self.finalize()
            # The ident may come back for a new thread.
            abandoned.release()

    def close(self):
        with self._lock:
            self._closed = True
            for op in self._jobs.values():
                self.abandon(op.id, 'EXECUTOR_SHUTDOWN')
            self._queue.put(None)
        if self._thread:
            self._thread.join(timeout=1)
