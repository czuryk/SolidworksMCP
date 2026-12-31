"""server_memory: what the MCP server process itself holds.

After a day of car body work the server process held 1.88 GB (get_executor_status processes.mcp.private_bytes) and
nothing said where. tracemalloc sees only what is allocated after it starts: start it early (start_tracing=true, or
SOLIDWORKS_MCP_TRACEMALLOC=1 in the server environment) and read the report after a long session.
"""

from __future__ import annotations

import gc
import os
import sys
import time
from collections import Counter

FRAMES = 1


def start_tracing_from_environment():
    """Start tracemalloc at server start when SOLIDWORKS_MCP_TRACEMALLOC is set (1, true, on)."""
    if os.environ.get('SOLIDWORKS_MCP_TRACEMALLOC', '').strip().lower() in {'1', 'true', 'on', 'yes'}:
        import tracemalloc
        if not tracemalloc.is_tracing():
            tracemalloc.start(FRAMES)


def _short(path):
    path = str(path).replace('\\', '/')
    for marker in ('/site-packages/', '/solidworks_mcp/', '/Lib/'):
        if marker in path:
            return marker.strip('/') + ':' + path.split(marker, 1)[1]
    return path[-80:]


class ServerMemoryOperations:
    def server_memory(self, start_tracing=False, stop_tracing=False, top=12, object_types=True, clear_caches=False):
        import tracemalloc
        from ..cache_budget import clear_drafts, limit_bytes, report
        from .memory_blame import SERVER_HIGH_GB
        from .session_identity import process_private_bytes
        started = time.perf_counter()
        if not isinstance(top, int) or not 1 <= top <= 50:
            return self._error('INVALID_ARGUMENT', 'top is 1 to 50')
        if start_tracing and not tracemalloc.is_tracing():
            tracemalloc.start(FRAMES)
        data = {'private_mb': round((process_private_bytes(os.getpid()) or 0) / 2**20, 1),
                'tracing': tracemalloc.is_tracing(), 'gc_counts': list(gc.get_count()),
                'modules': len(sys.modules)}
        # The draft caches held 3.5 GB of the 6.2 and stood in no report.
        data['caches'] = report(self)
        data['draft_cache_limit_mb'] = round(limit_bytes() / 2**20)
        if clear_caches:
            data['freed_mb'] = round(clear_drafts() / 2**20, 1)
            gc.collect()
            data['private_mb'] = round((process_private_bytes(os.getpid()) or 0) / 2**20, 1)
        if data['private_mb'] > SERVER_HIGH_GB * 1024:
            held = sum(row['mb'] for row in data['caches'])
            data['advice'] = (f"the server holds {data['private_mb'] / 1024:.1f} GB, its caches {held:.0f} MB of it"
                              + (': clear_caches=true empties those of the drafts. ' if held > 256 and not clear_caches
                                 else '. ') + 'What stays is freed by a restart of the server: a new client session '
                              'starts one')
        if object_types:
            objects = gc.get_objects()
            data['objects'] = len(objects)
            data['top_object_types'] = [{'type': name, 'count': count}
                                        for name, count in Counter(type(o).__name__ for o in objects).most_common(top)]
            del objects
        if tracemalloc.is_tracing():
            current, peak = tracemalloc.get_traced_memory()
            snapshot = tracemalloc.take_snapshot()
            data['traced_mb'] = {'current': round(current / 2**20, 1), 'peak': round(peak / 2**20, 1)}
            data['top_allocations'] = [{'where': _short(stat.traceback[0].filename) + f':{stat.traceback[0].lineno}',
                                        'mb': round(stat.size / 2**20, 2), 'blocks': stat.count}
                                       for stat in snapshot.statistics('lineno')[:top]]
        else:
            data['note'] = ('tracemalloc is off: start_tracing=true (or SOLIDWORKS_MCP_TRACEMALLOC=1 at server start) '
                            'and call again after some work to see where the memory is allocated')
        if stop_tracing and tracemalloc.is_tracing():
            tracemalloc.stop()
            data['tracing'] = False
        data['elapsed_ms'] = round((time.perf_counter() - started) * 1000)
        return self._result(True, f"MCP server holds {data['private_mb']} MB", data=data)
