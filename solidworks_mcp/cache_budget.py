"""How much memory the caches of the server may hold; COM-free.

The draft cache was limited by its number
of entries. 4096 entries held 16 million triangles, about 3.5 GB, and the server process grew to 6-8 GB in a day of
work while its warning blamed SolidWorks. A WeighedCache counts bytes. Together the draft caches stay under
SOLIDWORKS_MCP_DRAFT_CACHE_MB (512 MB by default), and of one component only the last versions stay. One draft may be
larger than that by itself (a real car body front: 1.5 GB): it stays LINGER_SEC after its last use and no longer.
"""

from __future__ import annotations

import os
import threading
import time
import weakref
from collections import OrderedDict

LIMIT_VARIABLE = 'SOLIDWORKS_MCP_DRAFT_CACHE_MB'
LIMIT_MB = 512.
TRIANGLE_BYTES = 225            # a manifold3d solid: halfedges, vertices, normals, references and its collider
VERSIONS = 3                    # versions of one component that stay: an edit, what it replaced and one more
LINGER_SEC = 600.               # an entry above the limit by itself: the create after an analyze takes its draft over

_caches = weakref.WeakSet()


def limit_bytes():
    """The byte limit of all draft caches together."""
    try:
        value = float(os.environ.get(LIMIT_VARIABLE, '') or LIMIT_MB)
    except ValueError:
        value = LIMIT_MB
    return max(16., value) * 2**20


def size_of(value, seen=None, depth=5):
    """Bytes a cached value holds: solids by their triangles, arrays by their data, containers by what is in them."""
    if value is None or isinstance(value, (bool, int, float)):
        return 0
    if isinstance(value, (str, bytes)):
        return len(value)
    seen = set() if seen is None else seen
    if id(value) in seen or depth < 0:
        return 0
    seen.add(id(value))
    if hasattr(value, 'num_tri'):
        try:
            return int(value.num_tri()) * TRIANGLE_BYTES
        except Exception:
            return 0
    if hasattr(value, 'nbytes'):
        return int(value.nbytes)
    if hasattr(value, 'triangles') and hasattr(value, 'vertices'):          # trimesh
        return int(getattr(value.vertices, 'nbytes', 0)) * 8
    if isinstance(value, dict):
        # A draft (shape_draft.DraftResult) also keeps the tools of its cuts as they were made.
        kept = (getattr(value, 'meta', None) or {}).get('primitives')
        return sum(size_of(item, seen, depth - 1) for item in value.values()) + size_of(kept, seen, depth - 1)
    if isinstance(value, (list, tuple, set)):
        return sum(size_of(item, seen, depth - 1) for item in value)
    return 0


class WeighedCache(OrderedDict):
    """An OrderedDict, the most recent last, that forgets its oldest entries above a number of bytes.

    share: the part of limit_bytes() this cache may hold. versions: how many entries of one group (put(group=)) stay.
    Entries set with [] weigh too; put() is the way in."""

    def __init__(self, name, share=1., entries=4096, versions=None):
        super().__init__()
        self.name, self.share, self.entries, self.versions = name, share, entries, versions
        self.weights, self.groups, self.members = {}, {}, {}
        self.total = 0
        self.used, self.timer = 0., None
        self.lock = threading.RLock()
        _caches.add(self)

    __hash__ = object.__hash__

    def __eq__(self, other):
        return self is other

    def __setitem__(self, key, value):
        with self.lock:
            if key in self:
                self.drop(key)
            super().__setitem__(key, value)
            self.weights[key] = size_of(value)
            self.total += self.weights[key]

    def put(self, key, value, group=None):
        with self.lock:
            self[key] = value
            if group is not None and self.versions:
                self.groups[key] = group
                mine = self.members.setdefault(group, OrderedDict())
                mine[key] = None
                while len(mine) > self.versions:
                    self.drop(next(iter(mine)))
            self.trim()

    def touch(self, key):
        """The entry was used: it goes last."""
        with self.lock:
            if key in self:
                self.used = time.monotonic()
                self.move_to_end(key)
                mine = self.members.get(self.groups.get(key))
                if mine and key in mine:
                    mine.move_to_end(key)

    def drop(self, key):
        with self.lock:
            if key in self:
                super().__delitem__(key)
            self.total -= self.weights.pop(key, 0)
            group = self.groups.pop(key, None)
            mine = self.members.get(group)
            if mine is not None:
                mine.pop(key, None)
                if not mine:
                    self.members.pop(group, None)

    __delitem__ = drop

    def limit(self):
        return self.share * limit_bytes()

    def trim(self):
        """Forget the oldest entries above the limits. The newest one stays, for LINGER_SEC only when it is above the
        limit by itself."""
        with self.lock:
            while len(self) > 1 and (len(self) > self.entries or self.total > self.limit()):
                self.drop(next(iter(self)))
            self.used = time.monotonic()
            if self.total > self.limit() and self.timer is None:
                self._release_in(LINGER_SEC)

    def _release_in(self, seconds):
        self.timer = threading.Timer(seconds, _release, (weakref.ref(self),))
        self.timer.daemon = True
        self.timer.start()

    def clear(self):
        with self.lock:
            super().clear()
            self.weights.clear()
            self.groups.clear()
            self.members.clear()
            self.total = 0


def _release(reference):
    """The timer of an entry above the limit: forget it, or wait on when it was used in the meantime."""
    cache = reference()
    if cache is None:
        return
    with cache.lock:
        cache.timer = None
        if cache.total <= cache.limit():
            return
        left = cache.used + LINGER_SEC - time.monotonic()
        if left > 0:
            cache._release_in(left)
            return
        while len(cache) and cache.total > cache.limit():
            cache.drop(next(iter(cache)))


def draft_caches():
    """The weighed caches of this process by name."""
    return {cache.name: cache for cache in sorted(_caches, key=lambda item: item.name)}


def held_bytes():
    return sum(cache.total for cache in draft_caches().values())


def clear_drafts():
    """Empty every draft cache; bytes freed. The next draft is computed again, nothing else changes."""
    freed = 0
    for cache in draft_caches().values():
        freed += cache.total
        cache.clear()
    return freed


# (module, attribute, what it is): every other cache of the process, for server_memory.
OTHERS = (
    ('solidworks_mcp.shape_freeform', '_spline_cache', 'curve samples'),
    ('solidworks_mcp.shape_freeform', '_SCAN_CACHE', 'outline scans'),
    ('solidworks_mcp.shape_freeform', '_LOOP_CACHE', 'outline loops'),
    ('solidworks_mcp.mesh_compare', '_REFERENCE_CACHE', 'reference meshes'),
    ('solidworks_mcp.reference_measure', '_CACHE', 'measured references'),
    ('solidworks_mcp.automation.assembly_program', '_COMPILED', 'compiled part programs'),
    ('solidworks_mcp.automation.assembly_program', '_SIDECARS', 'part records'),
    ('solidworks_mcp.automation.shape_parametric', '_record_cache', 'part records'),
    ('solidworks_mcp.automation.revision_state', '_states', 'revision states'),
)


def report(automation=None):
    """[{'cache', 'entries', 'mb'}] of every cache that holds something, the largest first."""
    import sys
    rows = [{'cache': name, 'entries': len(cache), 'mb': round(cache.total / 2**20, 1)}
            for name, cache in draft_caches().items() if len(cache)]
    for module, attribute, what in OTHERS:
        value = getattr(sys.modules.get(module), attribute, None)
        if value:
            rows.append({'cache': what + f' ({attribute})', 'entries': len(value),
                         'mb': round(size_of(dict(value) if not isinstance(value, dict) else value) / 2**20, 1)})
    for name in ('_shape_observation_cache', '_observation_cache', '_reference_cache', '_mesh_cache', '_extent_cache'):
        value = getattr(automation, name, None)
        if isinstance(value, dict) and value:
            rows.append({'cache': name, 'entries': len(value), 'mb': round(size_of(value) / 2**20, 1)})
    return sorted(rows, key=lambda row: -row['mb'])
