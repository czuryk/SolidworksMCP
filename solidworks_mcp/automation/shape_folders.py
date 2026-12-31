"""The tree side of model.folder and of edits that build components in place (6.46.0rc66).

Measured on SW2026 SP2.1 (probes p43-p47 of 20.12.2026):

- IFeatureManager.EditRollback(4, name) puts the rollback bar after a feature, after a folder head (inside the folder,
  at its start) or after an end tag (after the folder); (3, name) before one, and before an end tag is inside the
  folder at its end. 2 is the previous position, not 'after'. A feature made while the bar is moved lands at the bar,
  and the bar stays after it;
- while the bar is moved FeatureByPositionReverse(0) is the end of the tree and GetLastFeatureAdded the new feature
  (NativeCompiler.last_feature reads it while an edit inserts);
- InsertFeatureTreeFolder2(2) around top-level entries that follow one another makes a folder around them: nested when
  they lie in a folder, holding a whole folder when its head is selected. (1) made no empty folder;
- DeleteSelection2(swDelete_Advanced) of a folder deletes it and its end tag; its features stay where they are;
- with the FeatureManager tree switched off (build_scope of a build or edit), InsertFeatureTreeFolder2 answered None
  after folders were deleted, and made the folder once the tree was on again (p50b): sync_folders switches it on;
- with the tree on one Select2 of a large part cost 63 ms, a minute for 980 features: the entries of a folder are
  selected with one MultiSelect2.

So an edit keeps the tree as a fresh create of the same program makes it: every component it builds goes right after
the component before it in the program (moved across folder rows only, never across a feature), and the folders are
made again without moving a feature: a program folder that does not hold exactly its components is deleted, and the
missing ones are made around the features of their components.
"""

from __future__ import annotations

import logging
import os
import time
from contextlib import contextmanager

from .com_utils import com_get, typed
from .feature_folders import FOLDER_TYPE, is_end_tag, spans as folder_spans

logger = logging.getLogger(__name__)

ROLLBACK_END, ROLLBACK_BEFORE, ROLLBACK_AFTER = 1, 3, 4   # swMoveRollbackBarTo_e (gen_py swconst; 2 is previous)
FOLDER_CONTAINING = 2                                       # InsertFeatureTreeFolder2: around the selection
DELETE_EXACT = 4                                            # swDeleteSelectionOptions_e.swDelete_Advanced


def tree_inventory(inventory):
    """A feature inventory without folders and end tags: folders change no geometry, so a folder made by hand or by
    model.folder does not stop an edit (EXTERNAL_FEATURE_CHANGE compares this)."""
    return {name: kind for name, kind in (inventory or {}).items() if kind != FOLDER_TYPE}


def owners(ownership):
    """{feature name: component} of the features and support features the record gives each component."""
    found = {}
    for component, owned in (ownership or {}).items():
        for name in list(owned.get('features') or []) + list(owned.get('support') or []):
            found.setdefault(name, component)
    return found


class TreeModel:
    """The top-level entries of the tree in order, which of them are folder rows and absorbed sketches, and which
    component owns each; kept up to date while an edit builds components in place, without walking the tree again."""

    def __init__(self, names, rows, absorbed, owner):
        self.names = list(names)
        self.rows = set(rows)            # folder heads and end tags
        self.absorbed = set(absorbed)    # sketches a feature absorbed (never an anchor of the rollback bar)
        self.owner = dict(owner)

    @classmethod
    def read(cls, automation, doc, ownership):
        from .feature_index import tree_entries
        entries = list(tree_entries(automation, doc, include_sub=True))
        top = [entry for entry in entries if entry.parent is None]
        absorbed = {entry.name for entry in entries if entry.parent is not None}
        rows = {entry.name for entry in top if entry.type == FOLDER_TYPE}
        return cls([entry.name for entry in top], rows, absorbed, owners(ownership))

    def is_tag(self, name):
        return name in self.rows and is_end_tag(name)

    def is_head(self, name):
        return name in self.rows and not is_end_tag(name)

    def path_before(self, gap):
        """The folder heads open at a gap (the place before names[gap]), outermost first."""
        stack = []
        for name in self.names[:gap]:
            if self.is_head(name):
                stack.append(name)
            elif self.is_tag(name) and stack:
                stack.pop()
        return stack

    def entries_of(self, component):
        return [index for index, name in enumerate(self.names) if self.owner.get(name) == component]

    def in_program_order(self, order):
        """Whether the components in the tree come in program order (by their first entries)."""
        first = {}
        for index, name in enumerate(self.names):
            component = self.owner.get(name)
            if component is not None and component not in first:
                first[component] = index
        seen = [first[name] for name in order if name in first]
        return all(a < b for a, b in zip(seen, seen[1:]))

    def gap_for(self, component, order, wanted):
        """The gap where a component goes: right after the last entry of the component before it in the program
        (before the first entry of the program for the first one), then out of the folders that end there and are
        not on its folder path, and into the folders of its path whose heads follow. Only folder rows are passed."""
        place = order.index(component)
        gap = None
        for previous in reversed(order[:place]):
            found = self.entries_of(previous)
            if found:
                gap = found[-1] + 1
                break
        if gap is None:
            owned = [index for index, name in enumerate(self.names) if name in self.owner]
            gap = min(owned) if owned else len(self.names)
            while gap > 0 and self.is_head(self.names[gap - 1]):
                gap -= 1
        wanted = list(wanted or ())
        path = self.path_before(gap)
        while gap < len(self.names) and self.is_tag(self.names[gap]) and path and path != wanted[:len(path)]:
            gap += 1
            path = path[:-1]
        while (gap < len(self.names) and self.is_head(self.names[gap]) and len(path) < len(wanted)
               and path == wanted[:len(path)] and self.names[gap] == wanted[len(path)]):
            path = path + [self.names[gap]]
            gap += 1
        return gap

    def rollback_for(self, gap):
        """(code, name) of EditRollback for a gap: before the next entry (a feature, an absorbed sketch, a folder head
        or an end tag: all measured), or the end of the tree. 'After the entry before it' is the fallback:
        SolidWorks refused EditRollback(4, 'Origin') for the first component of a program without parameters."""
        if gap >= len(self.names):
            return ROLLBACK_END, ''
        return ROLLBACK_BEFORE, self.names[gap]

    def fallback_for(self, gap):
        """The other way to name the same gap: after the entry before it (None at the top or after an absorbed
        sketch)."""
        if 0 < gap <= len(self.names) and self.names[gap - 1] not in self.absorbed:
            return ROLLBACK_AFTER, self.names[gap - 1]
        return None

    def insert(self, gap, component, names, last):
        """The entries a component made at a gap: the last one (GetLastFeatureAdded) closes them."""
        made = [name for name in names if name != last and name not in self.owner] + ([last] if last else [])
        self.names[gap:gap] = made
        for name in made:
            self.owner[name] = component
        return gap + len(made)


class InPlaceBuild:
    """Builds the components of a topological edit where a fresh create of the program puts them.

    Off with SOLIDWORKS_MCP_BUILD_IN_PLACE=off, and for a tree that is not in program order (a part that edits of
    6.46.0rc65 and earlier changed: they built at the end of the tree): then every component goes to the end of the
    tree as before, and create with replace=true puts the tree in program order again."""

    def __init__(self, automation, doc, compiler, program, order):
        self.a, self.doc, self.compiler, self.order = automation, doc, compiler, list(order)
        from ..shape_folders import piece_paths
        self.paths = piece_paths(program)
        self.model = None
        self.rolled = False
        self.gap = None            # where the next entry lands while the bar is moved
        self.rollbacks = 0
        self.stats = {'components': 0, 'rollback_ms': 0, 'roll_forward_ms': 0}
        self.mode, self.reason = 'in_place', None
        if str(os.environ.get('SOLIDWORKS_MCP_BUILD_IN_PLACE', '')).strip().lower() in ('0', 'off', 'false', 'no'):
            self.mode, self.reason = 'end_of_tree', 'SOLIDWORKS_MCP_BUILD_IN_PLACE=off'

    def _manager(self):
        from .feature_index import _manager
        return _manager(self.doc)

    def start(self):
        """Reads the tree once, after the obsolete features are deleted and before the first component is built."""
        if self.mode != 'in_place':
            return
        self.model = TreeModel.read(self.a, self.doc, self.compiler.ownership)
        if not self.model.in_program_order(self.order):
            self.mode, self.reason = 'end_of_tree', ('the tree is not in program order (an earlier edit built at the '
                                                     'end of the tree): create with replace=true restores it')
            self.model = None

    def before(self, spec):
        """Moves the rollback bar to the place of the component, unless it is there already."""
        if self.mode != 'in_place':
            return
        component = spec['id']
        gap = self.model.gap_for(component, self.order, self.paths.get(component))
        if gap == self.gap or (not self.rolled and gap >= len(self.model.names)):
            self.gap = gap if self.rolled else None
            return
        code, name = self.model.rollback_for(gap)
        started = time.perf_counter()
        moved = bool(self._manager().EditRollback(code, name))
        if not moved and code != ROLLBACK_END and self.model.fallback_for(gap):
            code, name = self.model.fallback_for(gap)
            moved = bool(self._manager().EditRollback(code, name))
        self.stats['rollback_ms'] += round((time.perf_counter() - started) * 1000)
        if not moved:
            # The bar stays where it was: build at the end, as an edit did before (the tree order is then not kept).
            logger.warning('EditRollback(%s, %s) refused before %s; building at the end of the tree', code, name,
                           component)
            self._to_end()
            self.mode, self.reason = 'end_of_tree', f'EditRollback({code}, {name}) refused before {component}'
            self.model = None
            return
        self.rollbacks += 1
        self.rolled = code != ROLLBACK_END
        self.compiler.inserting = self.rolled
        self.gap = gap

    def after(self, spec):
        """Puts the entries the component made into the model of the tree."""
        if self.mode != 'in_place' or self.model is None:
            return
        component = spec['id']
        owned = (self.compiler.ownership or {}).get(component) or {}
        names = list(owned.get('features') or []) + list(owned.get('support') or [])
        extension = typed(typed(self.doc, 'IModelDoc2').Extension, 'IModelDocExtension')
        last = com_get(extension, 'GetLastFeatureAdded', default=None)
        last = str(com_get(last, 'Name', default='') or '') if last is not None else ''
        self.stats['components'] += 1
        gap = self.gap if self.gap is not None else len(self.model.names)
        if last not in names:
            # Not the component's own feature: read the tree again rather than guess where the entries went.
            self.model = TreeModel.read(self.a, self.doc, self.compiler.ownership)
            self.gap = None
            return
        self.gap = self.model.insert(gap, component, names, last) if self.rolled else None
        if not self.rolled:
            self.model.insert(len(self.model.names), component, names, last)

    def _to_end(self):
        if self.rolled:
            started = time.perf_counter()
            self._manager().EditRollback(ROLLBACK_END, '')
            self.stats['roll_forward_ms'] += round((time.perf_counter() - started) * 1000)
        self.rolled = False
        self.compiler.inserting = False
        self.gap = None

    def finish(self):
        """The bar back at the end: SolidWorks rebuilds what follows the places it built at."""
        self._to_end()

    def summary(self):
        return {'mode': self.mode, **({'reason': self.reason} if self.reason else {}),
                'rollbacks': self.rollbacks, **self.stats}


@contextmanager
def tree_refresh(doc):
    """The FeatureManager tree on while folders are deleted and made (build_scope switches it off for speed)."""
    restore = []
    try:
        manager = doc.FeatureManager
    except Exception:
        manager = None
    for name in ('EnableFeatureTree', 'EnableFeatureTreeWindow'):
        try:
            if manager is not None and not bool(getattr(manager, name)):
                setattr(manager, name, True)
                restore.append(name)
        except Exception:
            pass
    try:
        yield
    finally:
        for name in reversed(restore):
            try:
                setattr(manager, name, False)
            except Exception:
                pass


def _walk(automation, doc):
    from .feature_index import tree_entries
    entries = list(tree_entries(automation, doc, include_sub=True))
    top = [entry for entry in entries if entry.parent is None]
    return top, {entry.name for entry in entries if entry.parent is not None}


def _spans(top):
    """{folder: (start, end)} of the folders in a walk (heads paired with end tags, nested)."""
    return {name: (item['start'], item['end']) for name, item in folder_spans(top).items()}


def _parent_of(spans, index):
    """The innermost folder holding a position of the walk, or None."""
    best = None
    for name, (start, end) in spans.items():
        if start < index < end and (best is None or start > spans[best][0]):
            best = name
    return best


def grow_run(low, high, spans, names, absorbed, rows, belongs):
    """The run [low, high] of a piece, grown over every folder it cuts whose entries all belong to the piece.

    A subfolder kept from before (Front of Wheels, when Wheels is made again because a component joined it) begins
    with its head before the first entry of the piece: without this the run cut that folder and the piece was
    refused (FOLDER_NOT_CONTIGUOUS, MCP check of 6.46.0rc66). belongs(name) says whether an entry is the piece's.
    Absorbed sketches and folder rows do not count as entries."""
    grown = True
    while grown:
        grown = False
        for start, end in spans.values():
            if (low <= start <= high) == (low <= end <= high):
                continue            # inside the run, around it or apart from it
            contents = [names[index] for index in range(start + 1, end)
                        if names[index] not in absorbed and names[index] not in rows]
            if contents and all(belongs(item) for item in contents):
                low, high = min(low, start), max(high, end)
                grown = True
    return low, high


def _subtree(pieces, name):
    """Components of a piece and of the pieces inside it."""
    found = list(pieces[name]['components'])
    for piece in pieces.values():
        if piece['parent'] == name:
            found += _subtree(pieces, piece['name'])
    return found


def sync_folders(automation, doc, program, native):
    """The folders of the program in the tree; moves no feature.

    A program folder (one the last sync made, or one with the name of a folder of the program) that holds exactly the
    components of its piece in the right parent stays; the others are deleted (their features stay where they are).
    The missing pieces are made around the features of their components, outer pieces first. Records the pieces made
    (native['folders']) and the inventory. Answers None for a part without folders, else a summary."""
    pieces = ((program or {}).get('folders') or {}).get('pieces') or []
    recorded = native.get('folders') or []
    if not pieces and not recorded:
        return None
    started = time.perf_counter()
    summary = {'kept': [], 'made': [], 'deleted': [], 'warnings': []}
    if not native.get('ownership'):
        summary['warnings'].append({'code': 'FOLDERS_NEED_OWNERSHIP',
                                    'action': 'this part was built before compiler v3: create with replace=true '
                                              'builds it again with its folders'})
        return summary
    owner = owners(native['ownership'])
    by_name = {piece['name']: piece for piece in pieces}
    ours = {item['name'] for item in recorded} | set(by_name)
    support = set(native.get('support_features') or [])
    extension = typed(typed(doc, 'IModelDoc2').Extension, 'IModelDocExtension')
    manager = typed(com_get(doc, 'FeatureManager'), 'IFeatureManager')

    def delete(name):
        feature = automation._find_feature(doc, name)
        doc.ClearSelection2(True)
        ok = feature is not None and bool(feature.Select2(False, 0)) and bool(extension.DeleteSelection2(DELETE_EXACT))
        doc.ClearSelection2(True)
        return ok

    _sync(automation, doc, pieces, by_name, ours, owner, support, summary, delete, manager)
    # 3. What the tree holds now: the record of the next sync and the inventory.
    from .shape_parametric import feature_inventory
    top, absorbed = _walk(automation, doc)
    present = {entry.name for entry in top if entry.type == FOLDER_TYPE}
    _report_state(top, absorbed, pieces, by_name, owner, summary)
    native['folders'] = [{'name': piece['name'], 'parent': piece['parent'], 'components': list(piece['components'])}
                         for piece in pieces if piece['name'] in present]
    native['feature_inventory'] = feature_inventory(automation, doc)
    summary['elapsed_ms'] = round((time.perf_counter() - started) * 1000)
    if not summary['warnings']:
        del summary['warnings']
    return summary


def _report_state(top, absorbed, pieces, by_name, owner, summary):
    """What the folders hold now, read back from the tree: a program folder without some of its components, or with
    those of another one, and empty folders the program does not name (an edit of 6.46.0rc67 and earlier could leave
    one; they keep their name taken and may be the user's, so they are named, not deleted)."""
    spans, named = _spans(top), {item.get('folder') for item in summary['warnings']}
    for piece in pieces:
        name = piece['name']
        if name not in spans or name in named:
            continue
        start, end = spans[name]
        wanted = set(_subtree(by_name, name))
        shown = {owner[entry.name] for entry in top if entry.name not in absorbed and owner.get(entry.name) in wanted}
        inside = {owner[entry.name] for entry in top[start + 1:end] if entry.name not in absorbed
                  and entry.name in owner}
        if inside != shown:
            summary['warnings'].append({'code': 'FOLDER_CONTENTS_DIFFER', 'folder': name,
                                        **({'missing': sorted(shown - inside)[:12]} if shown - inside else {}),
                                        **({'foreign': sorted(inside - shown)[:12]} if inside - shown else {})})
    empty = [name for name, (start, end) in spans.items() if end == start + 1 and name not in by_name]
    if empty:
        summary['empty_folders'] = {'folders': sorted(empty)[:24],
                                    'action': 'not in the program and without features: expert_tools delete_features '
                                              'with these names removes them'}


def _sync(automation, doc, pieces, by_name, ours, owner, support, summary, delete, manager):
    """Steps 1 and 2 of sync_folders: delete the program folders that are wrong, make the missing ones. The tree
    is switched on (tree_refresh) only when a folder changes."""
    # 1. Program folders that do not hold exactly their components (or are no longer in the program) go; their
    #    features stay.
    top, absorbed = _walk(automation, doc)
    spans = _spans(top)
    names = [entry.name for entry in top]
    wrong, grow = [], []
    # An absorbed sketch is shown under its feature wherever the walk lists it (the walk put the absorbed path sketch
    # of a fan of a large part before the head of the folder its feature is in): only the other entries count.
    visible = [(index, item) for index, item in enumerate(names) if item not in absorbed]
    for name in sorted((n for n in spans if n in ours), key=lambda n: spans[n][0]):
        start, end = spans[name]
        piece = by_name.get(name)
        inside = {owner[item] for index, item in visible if start < index < end and item in owner}
        keep = False
        if piece is not None:
            wanted = set(_subtree(by_name, name))
            entries = [index for index, item in visible if owner.get(item) in wanted]
            shown = {owner[item] for index, item in visible if owner.get(item) in wanted}
            placed = _parent_of(spans, start) == piece['parent']
            keep = inside == shown and all(start < index < end for index in entries) and placed
            if not keep and placed and inside and inside <= wanted:
                # The folder holds only its own components and some of them are elsewhere (built at the end of
                # a tree that is not in program order): they go in, the folder is not made again around a gap.
                outside = [names[index] for index in entries if not start < index < end]
                members = [item for index, item in visible if start < index < end and top[index].type != FOLDER_TYPE
                           and _parent_of(spans, index) == name]
                if members:
                    grow.append((name, outside, members[-1]))
                    continue
        (summary['kept'] if keep else wrong).append(name)
    growing = {name for name, _, _ in grow}
    missing = [piece for piece in pieces if piece['name'] not in summary['kept'] and piece['name'] not in growing]
    if not wrong and not missing and not grow:
        return
    with tree_refresh(doc):
        for name, outside, last in grow:
            from .tree_edits import move_into_folder
            left = move_into_folder(automation, doc, outside, last)
            summary['kept'].append(name)
            if len(left) < len(outside):
                summary.setdefault('grown', []).append(name)
            if left:
                summary['warnings'].append({'code': 'FOLDER_INCOMPLETE', 'folder': name, 'outside': left[:12],
                                            'action': 'SolidWorks did not move these features into the folder (they '
                                                      'depend on features after it): create with replace=true builds '
                                                      'the part in program order with its folders'})
        for name in wrong:
            if delete(name):
                summary['deleted'].append(name)
            else:
                summary['warnings'].append({'code': 'FOLDER_NOT_DELETED', 'folder': name})
        _make(automation, doc, pieces, missing, by_name, owner, support, summary, delete, manager)


def _make(automation, doc, pieces, missing, by_name, owner, support, summary, delete, manager):
    """Step 2 of sync_folders: the missing pieces, outer ones first, each a folder around the features of its
    components. The tree is walked once and kept up to date: a folder made puts its head before and its end tag after
    the entries it holds and moves nothing (a walk of a thousand features takes about a second)."""
    from .feature_index import TreeEntry
    from .tree_edits import select_features
    depth = {}
    for piece in pieces:
        depth[piece['name']] = 0 if piece['parent'] is None else depth.get(piece['parent'], 0) + 1
    top, absorbed = _walk(automation, doc) if missing else ([], set())
    for piece in sorted(missing, key=lambda p: depth[p['name']]):
        name = piece['name']
        spans = _spans(top)
        names = [entry.name for entry in top]
        if name in spans:
            continue
        wanted = set(_subtree(by_name, name))
        indexes = [index for index, item in enumerate(names) if owner.get(item) in wanted and item not in absorbed]
        if not indexes:
            continue
        low, high = min(indexes), max(indexes)
        rows = {entry.name for entry in top if entry.type == FOLDER_TYPE}
        low, high = grow_run(low, high, spans, names, absorbed, rows,
                             lambda item: owner.get(item) in wanted or item in support)
        # Every entry between the first and the last feature of the piece must belong to it: its components, their
        # folders, absorbed sketches or support features of the program. Anything else means the tree is not in
        # program order, and a folder around it would take that entry in.
        foreign = [item for index, item in enumerate(names[low:high + 1], start=low)
                   if item not in absorbed and item not in support and top[index].type != FOLDER_TYPE
                   and owner.get(item) not in wanted]
        folders_inside = [n for n, (s, e) in spans.items() if low <= s <= high or low <= e <= high]
        broken = [n for n in folders_inside if not (low <= spans[n][0] and spans[n][1] <= high)]
        parent = _parent_of(spans, low)
        if foreign or broken or parent != piece['parent']:
            summary['warnings'].append({'code': 'FOLDER_NOT_CONTIGUOUS', 'folder': name,
                                        'components': sorted(wanted)[:12],
                                        **({'foreign': foreign[:8]} if foreign else {}),
                                        'action': 'the features of these components do not follow one another in the '
                                                  'tree (an edit before 6.46.0rc66 built at its end): create with '
                                                  'replace=true builds the part in program order with its folders'})
            continue
        selection = [item for index, item in enumerate(names[low:high + 1], start=low)
                     if item not in absorbed and not is_end_tag(item, top[index].type)
                     and _parent_of(spans, index) == parent]
        chosen = select_features(automation, doc, selection)
        made = manager.InsertFeatureTreeFolder2(FOLDER_CONTAINING) if chosen else None
        doc.ClearSelection2(True)
        if made is None:
            summary['warnings'].append({'code': 'FOLDER_NOT_MADE', 'folder': name, 'components': sorted(wanted)[:12]})
            top, absorbed = _walk(automation, doc)
            continue
        made = typed(made, 'IFeature')
        if automation._find_feature(doc, name) is not None:
            taken = True
        else:
            try:
                made.Name = name
            except Exception:
                pass
            taken = str(com_get(made, 'Name', default='')) != name
        if taken:
            default = str(com_get(made, 'Name', default=''))
            delete(default)
            summary['warnings'].append({'code': 'FOLDER_NAME_TAKEN', 'folder': name,
                                        'action': 'another feature of the part has this name: name the folder '
                                                  'differently in model.folder'})
            top, absorbed = _walk(automation, doc)
            continue
        summary['made'].append(name)
        top[high + 1:high + 1] = [TreeEntry(name + '___EndTag___', FOLDER_TYPE)]
        top[low:low] = [TreeEntry(name, FOLDER_TYPE)]
