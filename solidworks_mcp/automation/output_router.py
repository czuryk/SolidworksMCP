"""Script output captured per thread, never by swapping sys.stdout (6.46.0rc53).

execute_python captured a script's print by replacing the process-wide sys.stdout and sys.stderr for the run and
putting them back after it. A thread a forced restart had left behind woke during the next script and put them back
(the MCP check of 14.12.2026): the next script's output went to the real stdout, which carries the MCP stdio protocol,
and the client restarted the server. Now routers stand in for sys.stdout and sys.stderr once: a write goes to the
capture of the writing thread, is dropped on a thread a forced restart left behind, and otherwise goes where it went
before; install(protocol=True) (the MCP server) sends stdout writes outside a capture to stderr, so nothing but the
transport, which writes to the binary buffer of the real stdout, reaches the protocol stream. protocol_input() does the
same for the other direction: the transport alone holds the pipe of the client.
"""
from __future__ import annotations

import io
import logging
import os
import sys
import threading
from contextlib import contextmanager

from . import abandoned

logger = logging.getLogger(__name__)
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


def protocol_input():
    """The stream the MCP transport reads, apart from the standard input of the process. None: the transport takes
    sys.stdin itself, as before.

    The transport waits in a read of the client's pipe all the time, and Windows answers no other question about that
    pipe before the read returns, that is before the next message. A library that looks at the standard input while it
    loads (the Fortran runtime in scipy.interpolate, scipy.signal and scipy.stats does) stood still for as long: the
    first export of a fresh server waited 90 s on a part of three bodies without using the processor, until its client
    gave up (29.12.2026). Each message let it go one step further. Now the transport reads a copy of the pipe and the
    process has an empty standard input; child processes and scripts get that one too (input() ends at once instead of
    taking a message of the client).
    """
    if os.name != 'nt':
        return None
    import ctypes
    import msvcrt
    copy = None
    try:
        descriptor = sys.stdin.fileno()
        copy = os.dup(descriptor)
        empty = os.open(os.devnull, os.O_RDONLY)
        try:
            os.dup2(empty, descriptor)
        finally:
            os.close(empty)
    except (AttributeError, OSError, ValueError) as exc:        # no standard input at all, or a stand-in without a file
        logger.warning('The transport shares the standard input with the process: %s', exc)
        if copy is not None:
            os.close(copy)
        return None
    # From here on the copy alone leads to the client. A library may ask Windows for the handle, not the descriptor.
    ctypes.WinDLL('kernel32').SetStdHandle(-10, ctypes.c_void_p(msvcrt.get_osfhandle(descriptor)))
    msvcrt.setmode(copy, os.O_BINARY)
    return io.TextIOWrapper(os.fdopen(copy, 'rb'), encoding='utf-8', errors='replace')
