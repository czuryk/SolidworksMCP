"""The output of a running execute_python script, visible before it ends.

The answer still carries the whole stdout and stderr. While the script runs, the last 30 lines
and the line count go to the progress of the operation at most every 2 s (and once more after
the last write), so a RUNNING answer shows its last lines and get_executor_status all 30. The
script reports a fraction with progress(done, total, label=None); until it does, the number of
output lines is the counter, so printing counts as progress for the stall warning.
"""

from __future__ import annotations

import collections
import io
import math
import threading
import time

from . import abandoned

TAIL_LINES = 30
LINE_LIMIT = 400
RUNNING_LINES = 5
RUNNING_CHARS = 400
PUBLISH_INTERVAL = 2.0
PHASE = 'execute_python'


def clip_tail(lines, count=RUNNING_LINES, chars=RUNNING_CHARS):
    """The last count lines, the oldest dropped until they fit in chars together."""
    kept = [str(line)[:chars] for line in list(lines or [])[-count:]]
    while len(kept) > 1 and sum(len(line) for line in kept) > chars:
        kept.pop(0)
    return kept


class _Stream(io.TextIOBase):
    """sys.stdout or sys.stderr of the script."""

    def __init__(self, owner, name):
        super().__init__()
        self._owner = owner
        self._name = name

    def writable(self):
        return True

    def write(self, text):
        return self._owner.write(self._name, text)

    def getvalue(self):
        return self._owner.value(self._name)


class ScriptOutput:
    def __init__(self, publish=None, interval=None, clock=time.monotonic, tail_lines=TAIL_LINES,
                 line_limit=LINE_LIMIT):
        self._lock = threading.RLock()
        self._full = {'stdout': io.StringIO(), 'stderr': io.StringIO()}
        self._partial = {'stdout': '', 'stderr': ''}
        self.tail = collections.deque(maxlen=tail_lines)
        self.lines = 0
        self.phase = PHASE
        self.counter = None
        self.publish = publish
        self.interval = float(PUBLISH_INTERVAL if interval is None else interval)
        self.clock = clock
        self.line_limit = int(line_limit)
        self.published = 0
        self._reset = False
        self._published_at = None
        self._timer = None
        self._pending = False
        self._closed = False
        self.stdout = _Stream(self, 'stdout')
        self.stderr = _Stream(self, 'stderr')
        # The thread of the script: once a forced restart leaves it behind, nothing more is published, also not by the
        # timer thread of a trailing publish (6.46.0rc53).
        self.owner = threading.get_ident()

    # -- the two streams -------------------------------------------------------------------

    def write(self, stream, text):
        if not isinstance(text, str):
            text = str(text)
        with self._lock:
            self._full[stream].write(text)
            parts = (self._partial[stream] + text).split('\n')
            # A very long line without a newline is kept bounded; the full text is in _full.
            self._partial[stream] = parts.pop()[-4 * self.line_limit:]
            prefix = 'stderr: ' if stream == 'stderr' else ''
            for line in parts:
                self.tail.append((prefix + line.rstrip('\r'))[:self.line_limit])
                self.lines += 1
            self._schedule()
        return len(text)

    def value(self, stream):
        with self._lock:
            return self._full[stream].getvalue()

    def snapshot(self):
        with self._lock:
            return self._snapshot()

    def _snapshot(self):
        lines = list(self.tail)
        for stream in ('stdout', 'stderr'):
            rest = self._partial[stream]
            if rest.strip():
                lines.append((('stderr: ' if stream == 'stderr' else '') + rest)[:self.line_limit])
        return lines[-self.tail.maxlen:]

    # -- progress(done, total, label) of the script ------------------------------------------

    def progress(self, done, total=None, label=None):
        """progress(done, total=None, label=None): the fraction a RUNNING answer shows.

        label names the phase; keep it the same within one loop (a new label starts its own count). A script
        cancel_operation asked to stop ends here with OPERATION_CANCELLED.
        """
        def number(value):
            return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
        if not number(done) or (total is not None and (not number(total) or total <= 0)):
            raise ValueError('progress(done, total=None, label=None): done and total are numbers, total > 0')
        from .cancellation import check
        check(f'step {done}' + (f' of {total}' if total is not None else ''))
        with self._lock:
            if self.counter is None:
                # The line count stops being the counter: update_progress keeps the maximum otherwise.
                self._reset = True
            self.counter = (done, total)
            if label is not None:
                self.phase = str(label)[:80] or PHASE
            self._schedule()

    # -- publishing ----------------------------------------------------------------------------

    def _schedule(self):
        """Publish now, or once the interval since the last publish is over (a trailing publish)."""
        if self.publish is None or self._closed:
            return
        now = self.clock()
        if self._published_at is not None and now - self._published_at < self.interval:
            self._pending = True
            if self._timer is None:
                self._timer = threading.Timer(max(0.05, self.interval - (now - self._published_at)), self._flush)
                self._timer.daemon = True
                self._timer.start()
            return
        self._emit(now)

    def _flush(self):
        with self._lock:
            self._timer = None
            if not self._closed:
                self._emit(self.clock())

    def _emit(self, now):
        # Under the lock: close() waits for a publish in flight, so nothing reaches the next operation.
        if abandoned.is_abandoned(self.owner):
            return
        self._published_at = now
        self._pending = False
        event = {'stage': self.phase, 'stdout_tail': self._snapshot(), 'stdout_lines': self.lines}
        if self._reset:
            event['reset'] = True
            self._reset = False
        if self.counter is not None:
            event['completed'] = self.counter[0]
            if self.counter[1] is not None:
                event['total'] = self.counter[1]
            event['unit'] = 'steps'
        else:
            event['completed'] = self.lines
            event['unit'] = 'lines of output'
        try:
            self.publish(event)
            self.published += 1
        except Exception:
            pass  # Telemetry never fails the script.

    def close(self):
        """Nothing is published after this; what the interval held back is published first.

        A short script printed its lines within one interval: without that last publish its
        operation kept the counter of the first write (0 lines) in the final answer.
        """
        with self._lock:
            timer, self._timer = self._timer, None
            if timer is not None:
                timer.cancel()
            if self._pending and not self._closed and self.publish is not None:
                self._emit(self.clock())
            self._closed = True
