"""Results of the last run of the checks of an assembly that still stand.

An edit of a comment measured 21 clearances again, and one changed part of forty measured all 138 pairs. What a pair
measures depends on the geometry of its two components and where they stand, so the record of the assembly keeps, for
every component, a key of both (the content of its file and of every file inside it, configuration, suppression,
placement), and the result of every pair measured. A later run takes the pairs of components whose keys have not
changed and says how many (reused_pairs, reused: true); everything else is measured. A component with unsaved changes
has no key and is always measured. asm.check.no_interference(changed_only=False) measures every pair again.
"""

from __future__ import annotations

import hashlib
import json

METHOD = 2                  # raised when a pair is measured in another way: the results kept before are then dropped
LIMIT_SLACK_MM = 1e-9


def geometry_key(item, mesh=None):
    """A key of the geometry of a component and of where it stands, or None when it cannot be told (a file that does
    not read, unsaved changes)."""
    from .assembly_reading import _placed, _read, descendants, file_fingerprint, part_stamp
    from .com_utils import com_get
    content = []
    for part in [item, *descendants(item)]:
        path = str(com_get(part, 'GetPathName', default='') or '')
        stamp, placed = part_stamp(part), _placed(part)
        fingerprint = file_fingerprint(path) if path else None
        if placed is None or not isinstance(fingerprint, str) or (stamp is not None and stamp[2]):
            return None
        content.append([str(com_get(part, 'Name2', default='') or ''), fingerprint,
                        _read(part, 'ReferencedConfiguration', str), _read(part, 'GetSuppression2', int), list(placed)])
    if mesh:
        content.append(['mesh', file_fingerprint(str(mesh))])
    return hashlib.sha256(json.dumps(content, sort_keys=True).encode('utf-8')).hexdigest()


def component_keys(items, meshes=None):
    """{SolidWorks name: key or None} of the top-level components items {name: IComponent2}."""
    keys = {}
    for name, item in items.items():
        try:
            keys[name] = geometry_key(item, (meshes or {}).get(name))
        except Exception:
            keys[name] = None
    return keys


class CheckReuse:
    """The kept results of the last run (record) for the components as they are now (keys)."""

    def __init__(self, record, keys):
        kept = (record or {}).get('check_state') or {}
        usable = kept.get('method') == METHOD
        known = kept.get('keys') or {}
        self.keys = keys
        self.same = {name for name, key in keys.items() if usable and key is not None and known.get(name) == key}
        self._pairs = {tuple(sorted((entry['a'], entry['b']))): entry for entry in kept.get('pairs') or []} \
            if usable else {}
        self._names = (record or {}).get('names') or {}
        self._program = (record or {}).get('program') or {}
        self._checks = list((record or {}).get('checks') or []) if usable else []

    def pair(self, a, b, limit_mm):
        """The kept entry of a pair of components for an interference check with this limit, or None. A clearance is
        the least one only below the limit it was searched to."""
        entry = self._pairs.get(tuple(sorted((a, b)))) if a in self.same and b in self.same else None
        return None if entry is None or entry.get('limit_mm', 0.) + LIMIT_SLACK_MM < limit_mm else entry

    def clearance(self, check, names):
        """The kept item of a clearance check of the same two unchanged components, or None."""
        a, b = names.get(check['a']), names.get(check['b'])
        if a not in self.same or b not in self.same:
            return None
        for item in self._checks:
            if item.get('kind') == 'clearance' and {item.get('a'), item.get('b')} == {check['a'], check['b']} and \
                    item.get('clearance_mm') is not None and not item.get('reason') and \
                    {self._names.get(item['a']), self._names.get(item['b'])} == {a, b}:
                return item
        return None

    def motion(self, check, program, names):
        """The kept item of the same motion check when no component it measures has changed, or None."""
        if any(native not in self.same for name, native in names.items() if name not in (check.get('exclude') or ())):
            return None
        if set(names.values()) != set(self._names.values()):
            return None                 # a component came or went
        joints = [next((joint for joint in source.get('joints') or [] if joint['name'] == check['joint']), None)
                  for source in (self._program, program)]
        if joints[0] is None or json.dumps(joints[0], sort_keys=True) != json.dumps(joints[1], sort_keys=True):
            return None
        wanted = [item for item in self._program.get('checks') or [] if item.get('kind') == 'motion' and
                  json.dumps(item, sort_keys=True) == json.dumps(check, sort_keys=True)]
        if not wanted:
            return None
        for item in self._checks:
            if item.get('kind') == 'motion' and item.get('joint') == check['joint'] and not item.get('reason') and \
                    not item.get('partial') and not item.get('skipped') and \
                    item.get('min_clearance_mm') == check.get('min_clearance_mm') and \
                    (item.get('positions') or {}).get('count') == len(check['positions']):
                return item
        return None


    def mate_motion(self, check, program, names):
        """The kept item of the same check of a mechanism driven by a mate when no component and no mate has changed."""
        if any(native not in self.same for name, native in names.items() if name not in (check.get('exclude') or ())) or \
                set(names.values()) != set(self._names.values()):
            return None
        same = lambda a, b: json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)
        if not same(self._program.get('mates'), program.get('mates')):
            return None
        for wanted, item in zip(self._program.get('checks') or [], self._checks):
            if wanted.get('kind') == item.get('kind') == 'mate_motion' and same(wanted, check) and \
                    not item.get('reason') and not item.get('partial') and not item.get('skipped'):
                return item
        return None


def state_of(keys, pairs):
    """What the record of the assembly keeps for the next run: every pair once, with the largest limit it was searched
    to, and only for components a later run can recognise."""
    kept = {}
    for entry in pairs:
        pair = tuple(sorted((entry['a'], entry['b'])))
        if any(keys.get(name) is None for name in pair):
            continue
        if pair not in kept or entry.get('limit_mm', 0.) > kept[pair].get('limit_mm', 0.):
            kept[pair] = entry
    return {'method': METHOD, 'keys': {name: key for name, key in keys.items() if key is not None},
            'pairs': list(kept.values())}
