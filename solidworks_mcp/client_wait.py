"""How long one call may wait for its client: the version of the Claude desktop app and what a client says itself.

COM-free. The MCP bridge of the Claude desktop app (clientInfo local-agent-mode-*, version 1.0.0 in every release) ended
each call after 60 s and restarted the server in the middle of its operation, so calls waited 45 s at most. Measured on
31.12.2026 from the log of the server and the transcripts: since version 19.39161 every call over 60 s came back whole
(ten of 61-144 s in December, and three of 86, 99 and 208 s made for the check, the same server process before and
after). The bridge of 20.10192 ends a call after 30 minutes without a progress notification, and this server sends one
every 10 s; a tool timeout in the settings of the app makes that a fixed time of at least 300 s, a Cowork session 180 s.

A client that gives up a call says so: its notifications/cancelled carries the reason "Request timed out". From then on
the calls of that client in that version wait three quarters of that time, also after a restart of the server, so a
version that cuts calls again costs one operation and not every long one.
"""

import datetime
import functools
import json
import logging
import math
import os
import re
import tempfile
import time
from pathlib import Path

logger = logging.getLogger(__name__)

APP_PREFIX = 'local-agent-mode'
APP_HOLDS_FROM = (19, 39161)
# A little under two and three minutes: the limits of clients are whole minutes, and a RUNNING answer takes a moment.
APP_WAIT_SEC, APP_MOST_SEC = 115., 170.
SHARE = .75                     # 45 s of the 60 s limit, the distance that has worked since the first measurement.
SHORTEST_SEC = 20.              # A message that stood in the pipe of a busy server looks younger than it is.
TIMED_OUT = re.compile(r'timed?[ -]?out|-32001', re.IGNORECASE)
APP_PATHS = (re.compile(r'\\Claude_(\d+(?:\.\d+)+)_[^\\]*\\', re.IGNORECASE),          # the package of the Store
             re.compile(r'\\AnthropicClaude\\app-(\d+(?:\.\d+)+)\\', re.IGNORECASE))    # the installer of the site
KEEP = 20


def is_app(name):
    """Whether clientInfo.name is the MCP bridge of the Claude desktop app."""
    return str(name or '').lower().startswith(APP_PREFIX)


def version_in(path):
    """(20, 10192, 1, 0) of the path of the app's claude.exe; None for any other program (Claude Code too)."""
    if os.path.basename(str(path or '')).lower() != 'claude.exe':
        return None
    found = next((match for match in (pattern.search(path) for pattern in APP_PATHS) if match), None)
    return tuple(int(part) for part in found.group(1).split('.')) if found else None


def starters(most=6):
    """The paths of the programs this process was started from, the nearest first (a launcher may stand between)."""
    from .automation.session_identity import OWN_PROCESS, process_created_at, process_parents
    from .automation.session_restart import process_image_path
    parents = process_parents()
    pid, born, paths = OWN_PROCESS['pid'], OWN_PROCESS['created_at'], []
    while len(paths) < most:
        pid = parents.get(pid)
        created = process_created_at(pid) if pid else None
        if created is None or (born is not None and created > born):
            break               # It has ended; its number may belong to a younger process now.
        born = created
        paths.append(process_image_path(pid) or '')
    return paths


@functools.lru_cache(maxsize=1)
def app_version():
    """The version of the Claude desktop app that started this server, or None."""
    try:
        return next((version for version in map(version_in, starters()) if version), None)
    except Exception:
        logger.debug('The version of the desktop app could not be read', exc_info=True)
        return None


def version_text(version):
    return '.'.join(str(part) for part in version) if version else None


def _seconds(name):
    try:
        value = float(os.environ.get(name) or 'nan')
    except ValueError:
        return None
    return value if math.isfinite(value) and value > 0 else None


def app_waits(short):
    """(seconds a call of the app waits when it does not say, the most it may ask for).

    SOLIDWORKS_MCP_APP_WAIT_SEC sets both. short is the wait of an unknown client: it stays for a version that cut calls
    after 60 s, for one that cannot be read, and when SOLIDWORKS_MCP_SYNC_WAIT_SEC sets it by hand.
    """
    chosen = _seconds('SOLIDWORKS_MCP_APP_WAIT_SEC')
    if chosen:
        return chosen, chosen
    version = app_version()
    if version is None or version < APP_HOLDS_FROM or _seconds('SOLIDWORKS_MCP_SYNC_WAIT_SEC'):
        return short, short
    return max(short, APP_WAIT_SEC), max(short, APP_MOST_SEC)


def limits_file():
    return Path(os.environ.get('LOCALAPPDATA') or tempfile.gettempdir()) / 'SolidworksMCP' / 'client-limits.json'


def client_key(name, version):
    """Whose limit it is: the app by its real version, any other client by clientInfo."""
    if is_app(name):
        return 'claude-app/' + (version_text(app_version()) or 'unknown')
    return f'{str(name or "unknown").lower()}/{version or "unknown"}'


def _limits():
    try:
        found = json.loads(limits_file().read_text(encoding='utf-8'))
        return found if isinstance(found, dict) else {}
    except (OSError, ValueError):
        return {}


def gave_up(key):
    """{'after_sec', 'tool', 'at'} when this client and version has given up a call for time, or None."""
    found = _limits().get(key)
    after = found.get('after_sec') if isinstance(found, dict) else None
    return found if isinstance(after, (int, float)) and math.isfinite(after) and after > 0 else None


def remember(key, after_sec, tool):
    """Keep the shortest time after which this client gave up a call."""
    from .automation.runtime import atomic_json_write
    known = gave_up(key)
    if known and known['after_sec'] <= after_sec:
        return known
    limits = _limits()
    limits.pop(key, None)
    limits[key] = {'after_sec': round(after_sec, 1), 'tool': tool,
                   'at': datetime.datetime.now().isoformat(timespec='seconds')}
    atomic_json_write(limits_file(), dict(list(limits.items())[-KEEP:]))
    return limits[key]


def within(key, waits):
    """waits of this client, kept under the time after which it once gave up a call."""
    known = gave_up(key)
    if known is None:
        return waits
    most = min(waits[1], max(SHORTEST_SEC, SHARE * known['after_sec']))
    return min(waits[0], most), most


class OpenCalls:
    """The calls a client has open, read from its own messages: one it gives up for time sets its limit."""

    def __init__(self):
        self.client, self.calls = {}, {}

    def seen(self, message):
        root = getattr(getattr(message, 'message', None), 'root', None)
        method, params = getattr(root, 'method', None), getattr(root, 'params', None) or {}
        if method == 'initialize':
            self.client = params.get('clientInfo') or {}
        elif method == 'tools/call':
            self.calls[root.id] = (time.monotonic(), params.get('name'))
            while len(self.calls) > 256:        # answers are not seen here: the oldest have ended long ago
                del self.calls[next(iter(self.calls))]
        elif method == 'notifications/cancelled':
            started, tool = self.calls.pop(params.get('requestId'), (None, None))
            if started is None or not TIMED_OUT.search(str(params.get('reason') or '')):
                return None                     # a person stopped it
            key, after = client_key(self.client.get('name'), self.client.get('version')), time.monotonic() - started
            logger.warning('%s gave up %s after %.1f s: its calls wait less from now on', key, tool, after)
            return remember(key, after, tool)
        return None


class Watched:
    """The messages of the client on their way to the MCP session, each shown to calls (OpenCalls) first."""

    def __init__(self, stream, calls):
        self._stream, self._calls = stream, calls

    async def __aenter__(self):
        await self._stream.__aenter__()
        return self

    async def __aexit__(self, *exc):
        return await self._stream.__aexit__(*exc)

    def __aiter__(self):
        return self

    async def __anext__(self):
        message = await self._stream.__anext__()
        try:
            self._calls.seen(message)
        except Exception:
            logger.debug('A message of the client could not be read', exc_info=True)
        return message

    def __getattr__(self, name):
        return getattr(self._stream, name)
