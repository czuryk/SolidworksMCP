"""Script output captured per thread, never by swapping sys.stdout (6.46.0rc53).

execute_python captured a script's print by replacing the process-wide sys.stdout and sys.stderr for the run and
putting them back after it. A thread a forced restart had left behind woke during the next script and put them back
(the MCP check of 14.12.2026): the next script's output went to the real stdout, which carries the MCP stdio protocol,
and the client restarted the server. Now routers stand in for sys.stdout and sys.stderr once: a write goes to the
capture of the writing thread, is dropped on a thread a forced restart left behind, and otherwise goes where it went
before; install(protocol=True) (the MCP server) sends stdout writes outside a capture to stderr, so nothing but the
transport, which writes to the binary buffer of the real stdout, reaches the protocol stream.
"""
from __future__ import annotations

import io
import sys
import threading
from contextlib import contextmanager

from . import abandoned

_lock = threading.Lock()
_captures = {}          # thread ident -> {'stdout': stream, 'stderr': stream}
_routers = None
_protocol = False


class _Router(io.TextIOBase):
    """sys.stdout or sys.stderr of the whole process: routes every write by the writing thread."""

    def __init__(self, name, original, fallback):
        super().__init__()
        self.name = name
        self.original = original
        self.fallback = fallback

    def _target(self):
        capture = _captures.get(threading.get_ident())
        if capture is not None:
            return capture[self.name]
        if abandoned.is_abandoned():
            return None
        return self.fallback

    def writable(self):
        return True

    def write(self, text):
        target = self._target()
        if target is None:
            return len(text or '')
        return target.write(text)

    def writelines(self, lines):
        for line in lines:
            self.write(line)

    def flush(self):
        flush = getattr(self._target(), 'flush', None)
        if flush is not None:
            flush()

    def isatty(self):
        target = self._target()
        return bool(target is self.fallback and target is not None and getattr(target, 'isatty', lambda: False)())

    def fileno(self):
        target = self._target()
        if target is None or target is not self.fallback:
            raise io.UnsupportedOperation('fileno')
        return target.fileno()

    @property
    def encoding(self):
        return getattr(self.original, 'encoding', None) or 'utf-8'

    @property
    def errors(self):
        return getattr(self.original, 'errors', None) or 'strict'

    @property
    def buffer(self):
        # The MCP stdio transport takes the binary buffer of the real stdout when it starts; a script's thread gets
        # none, as with the StringIO it was given before.
        if threading.get_ident() in _captures or abandoned.is_abandoned():
            raise AttributeError('buffer')
        return self.original.buffer


def install(protocol=None):
    """Stand the routers in for sys.stdout and sys.stderr (again only when something else replaced them since).

    protocol=True (the MCP server): a stdout write outside a capture goes to stderr. Returns the routers.
    """
    global _routers, _protocol
    with _lock:
        if protocol is not None:
            _protocol = bool(protocol)
        if _routers is None or sys.stdout is not _routers[0] or sys.stderr is not _routers[1]:
            out = sys.stdout.original if isinstance(sys.stdout, _Router) else sys.stdout
            err = sys.stderr.original if isinstance(sys.stderr, _Router) else sys.stderr
            _routers = (_Router('stdout', out, err if _protocol else out), _Router('stderr', err, err))
            sys.stdout, sys.stderr = _routers
        else:
            _routers[0].fallback = _routers[1].original if _protocol else _routers[0].original
        return _routers


@contextmanager
def capture(stdout, stderr):
    """print() and writes to sys.stdout and sys.stderr of the calling thread go to these streams in the block."""
    install()
    ident = threading.get_ident()
    previous = _captures.get(ident)
    _captures[ident] = {'stdout': stdout, 'stderr': stderr}
    try:
        yield
    finally:
        if previous is None:
            _captures.pop(ident, None)
        else:
            _captures[ident] = previous


def capturing(ident=None):
    """Whether the thread (default: the calling one) has a capture."""
    return (threading.get_ident() if ident is None else ident) in _captures
