"""A fast list of the feature tree and work inserted at a place in it.

In the car body session one walk over the ~860 features of the body took 8-26 s, and 41 insertions with the rollback
bar took about 40 minutes: every new feature was looked for by walking the tree again. Here:

- feature_index() reads names, types, tree positions and feature ids in one walk inside one command scope, and keeps
  the index per document until IModelDoc2.GetFeatureCount changes. Measured on SW2026 with 819 features
  (outputs/mcp643/probe_b3*.py): every read through pywin32 dynamic dispatch costs two cross-process calls
  (GetIDsOfNames and Invoke), about 0.37 ms; IFeatureManager.GetFeatures(True) alone took 518-546 ms to marshal the
  819 features, and the reads after it about 320 ms each (1.5 s in all, slower than the old walk). The walk
  FirstFeature/GetNextFeature through IDispatch::Invoke with the DISPIDs looked up once reads name, type and id of
  all 819 in 723 ms; GetFeatures and ordinary reads remain the fallback;
- insert_at(before=name) moves the rollback bar before that feature (EditRollback 3), runs the work, moves it back
  to the end (EditRollback 1) and names the new features by the difference of their ids (IFeature.GetID, unique
  within a part), not by another walk.

Both are helpers of execute_python (model_api_lookup("python")). tree_entries() is the same walk for the server's
own code, sub-features included (6.44.0rc5): on that part the inventory of a build took 2.4 s with ordinary reads and
0.95 s this way, the feature errors of the delivery check 4.2 s and 1.2 s (outputs/mcp644b3/probe_walks.py). It
always runs inside a command scope: outside one every read cost 8.4 ms instead of 0.6 there.
"""

from __future__ import annotations

import logging
import time
from contextlib import contextmanager
from typing import NamedTuple, Optional

from ..shape_program import ProgramError
from .com_utils import com_get, is_rpc_disconnect, read_scope, typed

logger = logging.getLogger(__name__)

ROLLBACK_BEFORE = 3     # swMoveRollbackBarTo_e.swMoveRollbackBarToBeforeFeature
ROLLBACK_END = 1        # swMoveRollbackBarTo_e.swMoveRollbackBarToEnd
_INDEXES = {}           # document key -> FeatureIndex; the last few documents
MAX_ENTRIES = 200000    # a walk that does not end is an error, not a hang


def _context(doc=None):
    from .. import server
    automation = server.sw_automation
    return automation, (doc if doc is not None else automation.app.ActiveDoc)


def _document_key(automation, doc):
    try:
        return str(automation._get_doc_path(doc) or automation._get_doc_title(doc))
    except Exception:
        return str(id(doc))


def _manager(doc):
    from .feature_health import native
    return native(com_get(doc, 'FeatureManager', default=None), 'IFeatureManager')


def _top_level(automation, doc):
    """(features in tree order, method): one GetFeatures(True) call, else the GetNextFeature walk."""
    manager = _manager(doc)
    if manager is not None and hasattr(manager, 'GetFeatures'):
        try:
            found = manager.GetFeatures(True)
            if found:
                return list(found), 'IFeatureManager.GetFeatures'
        except Exception:
            pass
    return list(automation._walk_features(doc, include_sub=False)), WALK


def _feature_id(feature):
    try:
        return int(com_get(feature, 'GetID'))
    except Exception:
        return None


INVOKE_WALK = 'FirstFeature/GetNextFeature through IDispatch.Invoke'
WALK = 'GetNextFeature walk'


class TreeEntry(NamedTuple):
    """One feature of a tree walk.

    parent is the position in the same list of the top-level feature a sub-feature belongs to, None at the top
    level. feature is None unless the walk keeps the COM objects (keep=True): the raw IDispatch of the Invoke walk
    (typed() takes it; feature_health.wrap() makes it a dynamic object for com_get) or the object the fallback walk
    yielded. error is (code, warning) of IFeature.GetErrorCode2 when asked; values holds the members asked."""
    name: str
    type: str
    id: Optional[int] = None
    feature: object = None
    parent: Optional[int] = None
    error: Optional[tuple] = None
    values: Optional[dict] = None


class TreeEntries(list):
    """The entries of tree_entries() with how they were read."""
    method = None
    elapsed_ms = None


GET_ERROR_CODE2 = ((3, 0), ((16395, 2),))     # IFeature.GetErrorCode2: VT_I4, out VT_BOOL | VT_BYREF IsWarning


def _invoke_entries(doc, include_sub=True, ids=False, keep=False, errors=False, members=()):
    """[TreeEntry] read with one cross-process call per read: the DISPIDs of IFeature (Name 1, GetTypeName2 103,
    GetID 116, GetNextFeature 3, GetErrorCode2 104 on SW2026) are looked up once, on the first feature.

    GetErrorCode2 goes through IDispatch.InvokeTypes on the raw IDispatch: a typed wrapper costs a QueryInterface
    more per feature (pywin32 makes one for every PyIDispatch it wraps). The feature errors of the delivery check
    over the 819 features of tests/live_feature_index.py took 3.8 s that way and 1.2 s this way."""
    import pythoncom
    flags = pythoncom.DISPATCH_METHOD | pythoncom.DISPATCH_PROPERTYGET
    root = doc._oleobj_
    if type(root).__name__ != 'PyIDispatch':
        raise TypeError('The document is not a COM object')
    node = root.Invoke(root.GetIDsOfNames('FirstFeature'), 0, flags, True)
    entries = []
    if node is None:
        return entries
    wanted = ['Name', 'GetTypeName2', 'GetNextFeature'] + (['GetID'] if ids else []) + (
        ['GetFirstSubFeature', 'GetNextSubFeature'] if include_sub else []) + (
        ['GetErrorCode2'] if errors else []) + list(members)
    dispid = {member: node.GetIDsOfNames(member) for member in dict.fromkeys(wanted)}
    known_errors = {}

    def read(item, parent):
        if len(entries) >= MAX_ENTRIES:
            raise RuntimeError(f'The feature walk did not end after {MAX_ENTRIES} features')
        name = str(item.Invoke(dispid['Name'], 0, flags, True))
        kind = item.Invoke(dispid['GetTypeName2'], 0, flags, True)
        error = None
        if errors:
            # An absorbed sketch comes again under its feature: its error is read once.
            error = known_errors.get(name)
            if error is None:
                code, warning = item.InvokeTypes(dispid['GetErrorCode2'], 0, pythoncom.DISPATCH_METHOD,
                                                 *GET_ERROR_CODE2, pythoncom.Missing)
                error = known_errors[name] = (int(code or 0), bool(warning))
        entries.append(TreeEntry(
            name, '' if kind is None else str(kind), int(item.Invoke(dispid['GetID'], 0, flags, True)) if ids else None,
            item if keep else None, parent, error,
            {member: item.Invoke(dispid[member], 0, flags, True) for member in members} if members else None))
    while node is not None:
        top = len(entries)
        read(node, None)
        if include_sub:
            sub = node.Invoke(dispid['GetFirstSubFeature'], 0, flags, True)
            while sub is not None:
                read(sub, top)
                sub = sub.Invoke(dispid['GetNextSubFeature'], 0, flags, True)
        node = node.Invoke(dispid['GetNextFeature'], 0, flags, True)
    return entries


def _walked_entries(automation, doc, include_sub=True, ids=False, keep=False, errors=False, members=()):
    """The fallback: AdvancedFeatureOperations._walk_features with ordinary reads, the sub-features read the same way
    (documents the Invoke walk cannot read: other wrappers, test doubles)."""
    entries, known_errors = [], {}

    def read(feature, parent):
        name = str(com_get(feature, 'Name'))
        kind = com_get(feature, 'GetTypeName2', default='')
        error = None
        if errors:
            error = known_errors.get(name)
            if error is None:
                code, warning = (typed(feature, 'IFeature') or feature).GetErrorCode2()
                error = known_errors[name] = (int(code or 0), bool(warning))
        entries.append(TreeEntry(
            name, '' if kind is None else str(kind), _feature_id(feature) if ids else None,
            feature if keep else None, parent, error,
            {member: com_get(feature, member, default=None) for member in members} if members else None))
    for feature in automation._walk_features(doc, include_sub=False):
        top = len(entries)
        read(feature, None)
        if include_sub:
            sub = com_get(feature, 'GetFirstSubFeature', default=None)
            while sub is not None:
                read(sub, top)
                sub = com_get(sub, 'GetNextSubFeature', default=None)
    return entries


def tree_entries(automation, doc, include_sub=True, ids=False, keep=False, errors=False, members=()):
    """TreeEntries of the feature tree in the order of AdvancedFeatureOperations._walk_features: every top-level
    feature followed by its sub-features (an absorbed sketch is both, so its name comes twice).

    Read inside one command scope by the Invoke walk; the walk with ordinary reads is the fallback (an RPC
    disconnect is raised, not walked again). ids adds IFeature.GetID, errors IFeature.GetErrorCode2 (once per
    name), members the values of IFeature members without arguments (IsSuppressed, IsRolledBack...): each one more
    read per feature, made during the walk.

    Every COM object is released during the walk, inside the scope, unless keep=True: outside a command scope every
    release is a cross-process call as well (819 features: 3.6 s outside, 0.12 s inside, measured). With keep, drop
    the entries inside a read_scope."""
    started = time.perf_counter()
    with read_scope(automation):
        try:
            entries, method = _invoke_entries(doc, include_sub, ids, keep, errors, members), INVOKE_WALK
        except Exception as exc:
            if is_rpc_disconnect(exc):
                raise
            logger.debug('Invoke walk unavailable, walking with ordinary reads: %s', exc)
            entries, method = _walked_entries(automation, doc, include_sub, ids, keep, errors, members), WALK
    result = TreeEntries(entries)
    result.method = method
    result.elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
    return result


def first_of_each(entries):
    """The entries without a name listed before (an absorbed sketch again under the feature that absorbed it)."""
    seen = set()
    return [entry for entry in entries if not (entry.name in seen or seen.add(entry.name))]


def _read_tree(automation, doc):
    """([(name, type, id, feature)], method): the Invoke walk, else GetFeatures or the walk with ordinary reads."""
    try:
        return [entry[:4] for entry in _invoke_entries(doc, include_sub=False, ids=True, keep=True)], INVOKE_WALK
    except Exception as exc:
        if is_rpc_disconnect(exc):
            raise
    features, method = _top_level(automation, doc)
    return [(str(com_get(feature, 'Name')), str(com_get(feature, 'GetTypeName2', default='') or ''),
             _feature_id(feature), feature) for feature in features], method


class FeatureIndex:
    """Names, types, positions and ids of the top-level features of a part, read in one pass."""

    def __init__(self, automation, doc):
        self._automation, self.doc = automation, doc
        self.refresh()

    def refresh(self):
        started = time.perf_counter()
        # The COM objects of the entries read before are released inside the scope (outside it every release is
        # a cross-process call).
        with read_scope(self._automation):
            read, self.method = _read_tree(self._automation, self.doc)
            self.feature_count = int(com_get(self.doc, 'GetFeatureCount', default=0) or 0)
            self.entries = [{'name': name, 'type': kind, 'id': ident, 'position': position, 'feature': feature}
                            for position, (name, kind, ident, feature) in enumerate(read)]
            self._by_name = {entry['name']: entry for entry in self.entries}
            del read
        self.elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
        return self

    def stale(self):
        """Whether the tree changed size since the index was read (GetFeatureCount)."""
        try:
            return int(com_get(self.doc, 'GetFeatureCount', default=0) or 0) != self.feature_count
        except Exception:
            return True

    def __len__(self):
        return len(self.entries)

    def __contains__(self, name):
        return name in self._by_name

    @property
    def names(self):
        return [entry['name'] for entry in self.entries]

    def ids(self):
        return {entry['id'] for entry in self.entries if entry['id'] is not None}

    def position(self, name):
        return self._entry(name)['position']

    def feature(self, name):
        """The IFeature of a name (the raw IDispatch of the Invoke walk is wrapped for dynamic calls)."""
        feature = self._entry(name)['feature']
        if not hasattr(feature, '_oleobj_'):
            import win32com.client
            feature = win32com.client.Dispatch(feature)
        return feature

    def find(self, type=None, prefix=None):
        """Entries of a feature type (GetTypeName2) and/or a name prefix, in tree order."""
        return [{key: entry[key] for key in ('name', 'type', 'id', 'position')} for entry in self.entries
                if (type is None or entry['type'] == type) and (prefix is None or entry['name'].startswith(prefix))]

    def _entry(self, name):
        entry = self._by_name.get(name)
        if entry is None:
            raise ProgramError('FEATURE_NOT_FOUND', f'No top-level feature named {name!r}', feature=name)
        return entry

    def summary(self):
        return {'features': len(self.entries), 'feature_count': self.feature_count, 'method': self.method,
                'elapsed_ms': self.elapsed_ms}

    def __repr__(self):
        return f'FeatureIndex({len(self.entries)} features, {self.method}, {self.elapsed_ms} ms)'


def feature_index(doc=None, refresh=False):
    """The index of the active part (or doc): the kept one while GetFeatureCount is unchanged, else read again."""
    automation, doc = _context(doc)
    key = _document_key(automation, doc)
    index = _INDEXES.get(key)
    # Keyed by the document path: ActiveDoc answers a new wrapper every time, so identity proves nothing.
    if refresh or index is None or index.stale():
        # The index it replaces (and one pushed out) holds COM objects: dropped inside the scope, where a release
        # is not a slow cross-process call.
        with read_scope(automation):
            fresh = FeatureIndex(automation, doc)
            _INDEXES.pop(key, None)
            _INDEXES[key] = fresh
            while len(_INDEXES) > 4:
                del _INDEXES[next(iter(_INDEXES))]
            index = fresh
    else:
        index.doc = doc         # the next stale() asks the current wrapper
    return index


class Inserted:
    """What insert_at made: the new top-level features in tree order, filled in when the block ends."""

    def __init__(self, before):
        self.before = before
        self.features = []
        self.timings_ms = {}

    @property
    def names(self):
        return [item['name'] for item in self.features]

    def __repr__(self):
        return f'Inserted(before={self.before!r}, features={self.names})'


@contextmanager
def insert_at(before, doc=None):
    """Work inserted before a feature: the rollback bar moves before it, the block runs, the bar returns to the end
    (also after an exception) and the result lists the new features by their ids.

        with insert_at(before='Fillet12') as made:
            ...                       # sketches and features created here land before Fillet12
        print(made.names)
    """
    from .rebuild_dialogs import rebuild_dialogs_suppressed
    automation, doc = _context(doc)
    index = feature_index(doc, refresh=True)
    if before not in index:
        raise ProgramError('FEATURE_NOT_FOUND', f'No top-level feature named {before!r} to insert before',
                           feature=before)
    known = index.ids()
    del index               # the next feature_index() drops it inside its scope
    manager = _manager(doc)
    if manager is None:
        raise ProgramError('FEATURE_MANAGER_UNAVAILABLE', 'The part has no feature manager')
    made = Inserted(before)
    started = time.perf_counter()
    with rebuild_dialogs_suppressed(automation):
        if not manager.EditRollback(ROLLBACK_BEFORE, before):
            raise ProgramError('ROLLBACK_FAILED', f'SolidWorks did not roll back before {before}', feature=before)
        made.timings_ms['rollback'] = round((time.perf_counter() - started) * 1000)
        work = time.perf_counter()
        try:
            yield made
        finally:
            made.timings_ms['work'] = round((time.perf_counter() - work) * 1000)
            forward = time.perf_counter()
            returned = manager.EditRollback(ROLLBACK_END, '')
            made.timings_ms['roll_forward'] = round((time.perf_counter() - forward) * 1000)
            after = feature_index(doc, refresh=True)
            made.features = [{key: entry[key] for key in ('name', 'type', 'id', 'position')}
                             for entry in after.entries if entry['id'] is not None and entry['id'] not in known]
            made.rolled_forward = bool(returned)
            made.timings_ms['total'] = round((time.perf_counter() - started) * 1000)
