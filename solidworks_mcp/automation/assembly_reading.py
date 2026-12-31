"""Reading an assembly: its components and mates.

Measured on SolidWorks 2026 SP2.1 (12.12.2026, probes in %TEMP%\\sw-mcp-asm\\probes):

- IAssemblyDoc.GetComponents(True) gave the same three components in another order after every reopen; the
  FeatureManager tree keeps the order they were inserted in, so the components are listed in tree order (the
  top-level features of type "Reference").
- IComponent2.GetSuppression2: 0 suppressed, 1 lightweight, 2 fully resolved, 3 resolved, 4 fully lightweight
  (swComponentSuppressionState_e); GetConstrainedStatus: 2 under defined, 3 fully defined (a fixed component), 4
  over defined, 5 no solution (swConstrainedStatus_e). A coincident mate that contradicts another one left the
  component over defined, the new mate with error 47 (swFeatureErrorMateIlldefined) and the old one with warning
  46 (swFeatureErrorMateOverdefined); What's Wrong names both.
- Mates are the sub-features of the "MateGroup" feature (types MateCoincident, MateConcentric, MateDistanceDim...);
  IMate2.MateEntity(i).ReferenceComponent names the components a mate ties.
- IComponent2.Transform2.ArrayData reads back exactly what AddComponents3 or a Transform2 write put in
  (assembly_transforms); IComponent2.GetModelDoc2() is the part (or subassembly) document, loaded invisibly, whose
  update stamp changes with every rebuild of that part (AS1).
- The update stamp is saved with the part and comes back when it is opened again (probe p35: 148 before and after
  reopening; one edit of a shape program parameter added 23), so two different edits from one saved state end on
  the same stamp: through MCP on 6.46.0rc11 an edit reverted and another edit of the same part gave the assembly the
  revision of the reverted state. The revision also hashes the content of every component file (all levels; a
  file is read again only when its size or time changed).
"""

from __future__ import annotations

import hashlib
import json
import os

from .assembly_transforms import placement
from .com_utils import com_get, read_scope, typed

ASSEMBLY_DOC = 2
COMPONENT_TYPES = ('Reference',)          # GetTypeName2 of a component feature in the tree
MATE_GROUP = 'MateGroup'
SUPPRESSION = {0: 'suppressed', 1: 'lightweight', 2: 'resolved', 3: 'resolved', 4: 'lightweight',
               5: 'id_mismatch'}
CONSTRAINED = {1: 'unknown', 2: 'under_defined', 3: 'fully_defined', 4: 'over_defined', 5: 'no_solution'}
LISTED = 24
_FILE_HASHES = {}                         # (path, size, mtime_ns) -> sha256 of the file


def is_assembly(doc):
    try:
        return int(com_get(doc, 'GetType', default=0) or 0) == ASSEMBLY_DOC
    except Exception:
        return False


def _component(item):
    return (typed(item, 'IComponent2') or item) if item is not None else None


def tree_order(automation, doc):
    """{component feature name: position} of the top-level tree and [(mate name, type, error)] of the mate folder,
    in one walk (feature_index.tree_entries)."""
    from .feature_index import tree_entries
    entries = tree_entries(automation, doc, include_sub=True, errors=True)
    order, mates, groups = {}, [], set()
    for position, entry in enumerate(entries):
        if entry.parent is None:
            if entry.type in COMPONENT_TYPES:
                order.setdefault(entry.name, position)
            elif entry.type == MATE_GROUP:
                groups.add(position)
        elif entry.parent in groups:
            mates.append((entry.name, entry.type, entry.error or (0, False)))
    return order, mates


def components(automation, doc, recursive=False, order=None):
    """IComponent2 objects of the assembly in tree order: the top level, or every level with recursive (a nested
    component follows its top-level ancestor; its Name2 is 'sub-1/part-1')."""
    return [item for _, item in named_components(automation, doc, recursive, order)]


def named_components(automation, doc, recursive=False, order=None):
    """[(Name2, IComponent2)] in tree order (components): the name read once, for the sort and for the caller (the
    assembly snapshot read every name twice, 6.46.0rc49)."""
    assembly = typed(doc, 'IAssemblyDoc') or doc
    items = [_component(item) for item in list(assembly.GetComponents(not recursive) or [])]
    if order is None:
        order = tree_order(automation, doc)[0]
    last = len(order) + 1
    named = [(str(com_get(item, 'Name2', default='') or ''), item) for item in items]
    return sorted(named, key=lambda pair: (order.get(pair[0].split('/')[0], last), pair[0].count('/'), pair[0]))


def program_names(doc):
    """{name in the assembly program: name of its component ('Pin': 'pin-1')} of an open assembly a program made; {}
    of any other. A caller who wrote the program knows its names, SolidWorks and the answers use the others."""
    try:
        from .assembly_program import read_assembly_record
        record = read_assembly_record(str(com_get(doc, 'GetPathName', default='') or ''))
        names = (record or {}).get('names')
        return dict(names) if isinstance(names, dict) else {}
    except Exception:
        return {}


def known_names(doc, names, known):
    """names with every one the assembly does not know replaced by the component its program calls so."""
    if not names or all(name in known for name in names):
        return names
    written = program_names(doc)
    return list(dict.fromkeys(name if name in known or written.get(name) not in known else written[name]
                              for name in names))


def component_state(item):
    """{name, path, suppression, fixed, constrained, file_exists} of one component (few reads; no geometry)."""
    name = str(com_get(item, 'Name2', default='') or '')
    path = str(com_get(item, 'GetPathName', default='') or '')
    state = {'name': name, 'path': path}
    try:
        state['suppression'] = SUPPRESSION.get(int(com_get(item, 'GetSuppression2')), 'unknown')
    except Exception:
        state['suppression'] = 'unknown'
    try:
        state['fixed'] = bool(com_get(item, 'IsFixed'))
    except Exception:
        state['fixed'] = None
    try:
        state['constrained'] = CONSTRAINED.get(int(com_get(item, 'GetConstrainedStatus')), 'unknown')
    except Exception:
        state['constrained'] = 'unknown'
    state['file_exists'] = bool(path) and os.path.exists(path)
    return state


def mate_components(automation, doc, name):
    """Names of the components a mate ties (IMate2.MateEntity(i).ReferenceComponent), [] when unreadable."""
    from .script_helpers import cast
    try:
        found = (typed(doc, 'IAssemblyDoc') or doc).FeatureByName(name)
        feature = cast(found, 'IFeature') or found
        specific = com_get(feature, 'GetSpecificFeature2')
        mate = cast(specific, 'IMate2') or specific
        names = []
        for index in range(int(com_get(mate, 'GetMateEntityCount'))):
            raw = mate.MateEntity(index)
            entity = typed(raw, 'IMateEntity2') or raw
            reference = com_get(entity, 'ReferenceComponent', default=None)
            names.append(str(com_get(_component(reference), 'Name2')) if reference is not None else None)
        return names
    except Exception:
        return []


def assembly_health(automation, doc):
    """The assembly section of feature_health (AS0): components that are missing, suppressed, lightweight, over
    defined or without a solution, and the mates with errors with the components they tie."""
    from .feature_health import error_name
    with read_scope(automation):
        order, mates = tree_order(automation, doc)
        items = components(automation, doc, recursive=True, order=order)
        states = [component_state(item) for item in items]
        items = None
        failing = []
        for name, kind, error in mates:
            code, warning = (int(error[0] or 0), bool(error[1])) if error else (0, False)
            if code:
                entry = {'mate': name, 'type': kind, 'code': code, 'warning': warning,
                         'components': mate_components(automation, doc, name)}
                named = error_name(code)
                if named:
                    entry['code_name'] = named
                failing.append(entry)
    top = [state for state in states if '/' not in state['name']]
    fixed = [state['name'] for state in top if state['fixed']]
    section = {'components': len(top), 'nested_components': len(states) - len(top),
               'fixed_count': len(fixed), 'fixed': fixed[:LISTED], 'mates': len(mates)}
    for key, test in (('missing_files', lambda s: not s['file_exists']),
                      ('suppressed', lambda s: s['suppression'] == 'suppressed'),
                      ('lightweight', lambda s: s['suppression'] == 'lightweight'),
                      ('over_defined', lambda s: s['constrained'] == 'over_defined'),
                      ('no_solution', lambda s: s['constrained'] == 'no_solution')):
        found = [state for state in states if test(state)]
        if found:
            section[key] = ([{'component': s['name'], 'path': s['path']} for s in found][:LISTED]
                            if key == 'missing_files' else [s['name'] for s in found][:LISTED])
    if failing:
        section['mates_with_errors'] = failing[:LISTED]
    section['healthy'] = not any(section.get(key) for key in ('missing_files', 'over_defined', 'no_solution'))
    return section


def assembly_message(section):
    """'3 components (1 fixed), 2 mates' with what is wrong first."""
    parts = []
    for key, label in (('missing_files', 'missing file'), ('over_defined', 'over defined'),
                       ('no_solution', 'without a solution'), ('suppressed', 'suppressed'),
                       ('lightweight', 'lightweight')):
        found = section.get(key)
        if found:
            names = ', '.join(item['component'] if isinstance(item, dict) else item for item in found[:4])
            parts.append(f'{len(found)} component(s) {label} ({names})')
    if section.get('mates_with_errors'):
        names = ', '.join(item['mate'] for item in section['mates_with_errors'][:4])
        parts.append(f"{len(section['mates_with_errors'])} mate(s) with errors ({names})")
    counts = (f"{plural(section['components'], 'component')} ({section['fixed_count']} fixed), "
              f"{plural(section['mates'], 'mate')}" +
              (f", {plural(section['nested_components'], 'nested component')}"
               if section['nested_components'] else ''))
    return '; '.join(parts + [counts])


def plural(count, word):
    return f"{count} {word}{'' if count == 1 else 's'}"


# ---------------------------------------------------------------------------------------------
# AS1: components with their placement, mates, the revision of an assembly
# ---------------------------------------------------------------------------------------------

SUMMARY_COMPONENTS = 64          # components listed by the get_model_context summary
TRANSFORM_DIGITS = 10            # metres and axis components: 1e-7 mm


def transform_array(item):
    """The 16 numbers of IComponent2.Transform2 (IMathTransform.ArrayData)."""
    return [float(v) for v in list(com_get(com_get(item, 'Transform2'), 'ArrayData'))]


def _read(item, member, convert, fallback=None):
    try:
        return convert(com_get(item, member))
    except Exception:
        return fallback


def part_stamp(item):
    """(update stamp, feature count, unsaved[, solids]) of the document of a component, None when it is not loaded."""
    try:
        model = com_get(item, 'GetModelDoc2', default=None)
        if model is None:
            return None
        stamp = (int(com_get(model, 'GetUpdateStamp', default=0) or 0),
                 int(com_get(model, 'GetFeatureCount', default=0) or 0),
                 bool(com_get(model, 'GetSaveFlag', default=False)))
    except Exception:
        return None
    if not stamp[2]:
        return stamp
    # What an unsaved part is, for a revision that a mere rebuild does not change.
    from .assembly_identity import solids_token
    token = solids_token(model, stamp)
    return stamp if token is None else (*stamp, token)


def component_record(item, full=False):
    """One component for get_model_context and the helpers: name, file, placement (at mm, rotate degrees), fixed;
    the suppression and visibility only when unusual. full adds path, configuration, axes, constrained state."""
    name = str(com_get(item, 'Name2', default='') or '')
    path = str(com_get(item, 'GetPathName', default='') or '')
    record = {'name': name, 'file': os.path.basename(path)}
    try:
        place = placement(transform_array(item))
        record.update(at=place['at'], rotate=place['rotate'])
    except Exception:
        place = None
        record['placement'] = 'unreadable'
    record['fixed'] = _read(item, 'IsFixed', bool)
    suppression = SUPPRESSION.get(_read(item, 'GetSuppression2', int), 'unknown')
    visible = _read(item, 'Visible', lambda v: int(v) != 0, True)
    if full:
        record.update(path=path, configuration=_read(item, 'ReferencedConfiguration', str),
                      suppression=suppression, visible=visible,
                      constrained=CONSTRAINED.get(_read(item, 'GetConstrainedStatus', int), 'unknown'))
        if place is not None:
            record['axes'] = place['axes']
    else:
        if suppression != 'resolved':
            record['suppression'] = suppression
        if not visible:
            record['visible'] = False
    return record


def active_configuration(doc):
    try:
        return str(com_get(com_get(com_get(doc, 'ConfigurationManager'), 'ActiveConfiguration'), 'Name'))
    except Exception:
        return None


def descendants(item):
    """Every component inside a subassembly component, depth first (their Name2 is 'sub-1/part-1', their
    Transform2 in the frame of the root assembly: probe p31); [] for a part."""
    found = []
    for child in list(com_get(item, 'GetChildren', default=None) or []):
        child = _component(child)
        found.append(child)
        found.extend(descendants(child))
    return found


def _placed(item):
    try:
        return tuple(round(v, TRANSFORM_DIGITS) + 0. for v in transform_array(item)[:12])
    except Exception:
        return None


def component_key(item):
    """What a component is for a revision and for the changes of a script: path, configuration, transform rounded to
    1e-7 mm, fixed, suppression, visibility and the state of its document. A flexible subassembly adds 'flexible' and
    the placement of every component inside it, which the mates of this assembly move (the review of 6.46.0rc33: the
    revision ignored both, probe p2 in %TEMP%\\sw-mcp-fixes: the same revision before and after set_flexible); a
    rigid one keeps the key it had, so the revisions of rigid assemblies stay as they were."""
    path = str(com_get(item, 'GetPathName', default='') or '')
    key = (path, _read(item, 'ReferencedConfiguration', str), _placed(item), _read(item, 'IsFixed', bool),
           _read(item, 'GetSuppression2', int), _read(item, 'Visible', int), part_stamp(item))
    if path.lower().endswith('.sldasm') and _read(item, 'Solving', int) == 1:
        # Sorted by name: GetChildren gave the parts of one subassembly in another order between two reads (probe p5
        # of the review fixes: export_model then saw the assembly change during the export).
        key += ('flexible', tuple(sorted((str(com_get(child, 'Name2', default='') or ''), _placed(child))
                                         for child in descendants(item))))
    return key


def assembly_state(automation, doc, records=False, full=False):
    """{'components': {name: key}, 'mates': [[name, type, code, warning]], 'feature_count', 'configuration'} of the
    top level, read in one command scope; records=True adds 'records' (component_record of each, in tree order)."""
    with read_scope(automation):
        order, mates = tree_order(automation, doc)
        named = named_components(automation, doc, order=order)
        items = [item for _, item in named]
        state = {'configuration': active_configuration(doc),
                 'feature_count': int(com_get(doc, 'GetFeatureCount', default=0) or 0),
                 'components': {}, 'mates': [[name, kind, int((error or (0,))[0] or 0), bool((error or (0, 0))[1])]
                                             for name, kind, error in mates]}
        listed = []
        for name, item in named:
            state['components'][name] = component_key(item)
            if records:
                record = component_record(item, full)
                nested = descendants(item)
                if nested:
                    # AS5: a subassembly lists what is inside it, placed in the frame of this assembly.
                    record['children'] = [component_record(child) for child in nested[:SUMMARY_COMPONENTS]]
                    record['solving'] = 'flexible' if _read(item, 'Solving', int) == 1 else 'rigid'
                    if len(nested) > SUMMARY_COMPONENTS:
                        record['children_not_listed'] = len(nested) - SUMMARY_COMPONENTS
                listed.append(record)
        every = list((typed(doc, 'IAssemblyDoc') or doc).GetComponents(False) or [])
        nested = len(every) - len(items)
        paths = {str(com_get(item, 'GetPathName', default='') or '') for item in every}
        items = every = named = None
    state['nested_components'] = max(0, nested)
    state['files'] = sorted([path, file_fingerprint(path)] for path in paths if path)
    if records:
        state['records'] = listed
    return state


def file_fingerprint(path):
    """sha256 of the content of a component file, read again only when its size or modification time changed; the
    size and time alone when it cannot be read; None for a missing file."""
    try:
        stat = os.stat(path)
    except OSError:
        return None
    key = (os.path.normcase(path), stat.st_size, stat.st_mtime_ns)
    if key not in _FILE_HASHES:
        try:
            digest = hashlib.sha256()
            with open(path, 'rb') as stream:
                for block in iter(lambda: stream.read(1 << 20), b''):
                    digest.update(block)
            _FILE_HASHES[key] = digest.hexdigest()
        except OSError:
            return [stat.st_size, stat.st_mtime_ns]
        while len(_FILE_HASHES) > 1024:
            _FILE_HASHES.pop(next(iter(_FILE_HASHES)))
    return _FILE_HASHES[key]


def state_revision(path, state):
    """sha256 of everything read of an assembly, update stamps included: its path, configuration, feature count,
    components, mates and the content of its component files (6.46.0rc12: update stamps alone repeat after a part is
    reopened). The revision of the answers is assembly_revision."""
    content = {'path': str(path or '').lower(), 'configuration': state.get('configuration'),
               'feature_count': state.get('feature_count'),
               'components': sorted([name, str(key[0]).lower(), *[list(v) if isinstance(v, tuple) else v
                                                                   for v in key[1:]]]
                                    for name, key in state['components'].items()),
               'mates': state.get('mates'),
               **({'files': sorted([str(path).lower(), value] for path, value in state['files'])}
                  if state.get('files') else {})}
    return hashlib.sha256(json.dumps(content, sort_keys=True, default=str).encode()).hexdigest()


def assembly_revision(automation, doc, state=None):
    """The revision of an assembly, the same after a rebuild that changes nothing (assembly_identity)."""
    from .assembly_identity import revision_of
    state = state if state is not None else assembly_state(automation, doc)
    return revision_of(com_get(doc, 'GetPathName', default=''), state)


def assembly_context(automation, doc, full=False):
    """The assembly part of get_model_context: revision, components (tree order) and mates."""
    state = assembly_state(automation, doc, records=True, full=full)
    records = state.pop('records')
    mates = []
    for name, kind, code, warning in state['mates']:
        entry = {'name': name, 'type': kind}
        if code:
            from .feature_health import error_name
            entry.update(error=code, warning=warning, **({'code_name': error_name(code)} if error_name(code) else {}))
        if full:
            entry['components'] = mate_components(automation, doc, name)
        mates.append(entry)
    context = {'revision': assembly_revision(automation, doc, state),
               'component_count': len(records), 'nested_components': state['nested_components'],
               'components': records if full else records[:SUMMARY_COMPONENTS], 'mates': mates,
               'files': sorted({record['file'] for record in records if record.get('file')})}
    # AS4: components neither fixed nor fully defined (what the mates leave free to move).
    free = [record['name'] for record in records
            if record.get('fixed') is False and record.get('constrained') == 'under_defined']
    if free:
        context['free_components'] = free[:SUMMARY_COMPONENTS]
    if not full and len(records) > SUMMARY_COMPONENTS:
        context['components_not_listed'] = len(records) - SUMMARY_COMPONENTS
    from .same_name import mixed_up, needed
    path = str(com_get(doc, 'GetPathName', default='') or '')
    others = mixed_up([file for file, _ in state.get('files') or []], needed(path)) if path else []
    if others:
        context['other_files'] = others
    return context



def assembly_changes(old, new):
    """What a script changed in an assembly, from two assembly_state() results: components added, removed, moved
    ({component, moved_mm, turned_deg}), fixed, released, with another suppression or visibility, parts whose document
    rebuilt or changed, and mates added, removed or failing. {} when nothing changed."""
    from .assembly_transforms import difference, same_placement
    before, after = old.get('components') or {}, new.get('components') or {}
    changes = {}
    added = [name for name in after if name not in before]
    removed = [name for name in before if name not in after]
    moved, fixed, released, states, parts = [], [], [], [], set()
    for name in [name for name in after if name in before]:
        a, b = before[name], after[name]
        if a[2] and b[2]:
            first, second = list(a[2]) + [1., 0., 0., 0.], list(b[2]) + [1., 0., 0., 0.]
            if not same_placement(first, second):
                moved.append({'component': name, **difference(first, second)})
        if a[3] is not None and b[3] is not None and a[3] != b[3]:
            (fixed if b[3] else released).append(name)
        if a[4] != b[4] or a[5] != b[5]:
            states.append({'component': name,
                           **({'suppression': [SUPPRESSION.get(a[4], a[4]), SUPPRESSION.get(b[4], b[4])]}
                              if a[4] != b[4] else {}),
                           **({'visible': [bool(a[5]), bool(b[5])]} if a[5] != b[5] else {})})
        if a[6] is not None and b[6] is not None and a[6][:2] != b[6][:2]:
            parts.add(os.path.basename(b[0]))
        if (len(a) > 7) != (len(b) > 7):
            # A subassembly turned flexible or rigid (6.46.0rc38).
            states.append({'component': name, 'solving': ['flexible' if len(a) > 7 else 'rigid',
                                                          'flexible' if len(b) > 7 else 'rigid']})
        elif len(a) > 8 and len(b) > 8:
            # The parts of a flexible subassembly that the mates of this assembly moved.
            was = dict(a[8])
            for child, placed in b[8]:
                if placed and was.get(child) and not same_placement(list(was[child]) + [1., 0., 0., 0.],
                                                                     list(placed) + [1., 0., 0., 0.]):
                    moved.append({'component': child, **difference(list(was[child]) + [1., 0., 0., 0.],
                                                                   list(placed) + [1., 0., 0., 0.])})
    # A part file saved with another content (at any level) changed that part too.
    old_files = {os.path.normcase(path): value for path, value in old.get('files') or []}
    parts.update(os.path.basename(path) for path, value in new.get('files') or []
                 if os.path.normcase(path) in old_files and old_files[os.path.normcase(path)] != value)
    for key, value in (('components_added', added), ('components_removed', removed), ('components_moved', moved),
                       ('components_fixed', fixed), ('components_released', released),
                       ('components_state', states), ('parts_changed', sorted(parts))):
        if value:
            changes[key] = value[:24]
    old_mates = {item[0]: item for item in old.get('mates') or []}
    new_mates = {item[0]: item for item in new.get('mates') or []}
    mates_added = [name for name in new_mates if name not in old_mates]
    mates_removed = [name for name in old_mates if name not in new_mates]
    failing = [{'mate': name, 'type': item[1], 'code': item[2], 'warning': item[3]}
               for name, item in new_mates.items() if item[2] and (name not in old_mates or
                                                                     old_mates[name][2] != item[2])]
    for key, value in (('mates_added', mates_added), ('mates_removed', mates_removed), ('mates_failing', failing)):
        if value:
            changes[key] = value[:24]
    if changes:
        changes['components'] = {'before': len(before), 'after': len(after)}
    return changes


ASSEMBLY_CHANGE_KEYS = ('components_added', 'components_removed', 'components_moved', 'components_fixed',
                        'components_released', 'components_state', 'parts_changed', 'mates_added', 'mates_removed',
                        'mates_failing')


def changes_text(changes, limit=8):
    """'added: pin-2; moved: pin-1 (17 mm, 45 deg); mates added: Coincident1' of assembly changes, '' without any."""
    parts = []
    for key, label in (('components_added', 'added'), ('components_removed', 'removed'),
                       ('components_moved', 'moved'), ('components_fixed', 'fixed'),
                       ('components_released', 'released'), ('components_state', 'state changed'),
                       ('parts_changed', 'parts changed'), ('mates_added', 'mates added'),
                       ('mates_removed', 'mates removed'), ('mates_failing', 'mates failing')):
        items = changes.get(key) or []
        if not items:
            continue
        shown = []
        for item in items[:limit]:
            if key == 'components_moved':
                turn = f", {item['turned_deg']:g} deg" if item.get('turned_deg') else ''
                shown.append(f"{item['component']} ({item['moved_mm']:g} mm{turn})")
            elif key == 'components_state':
                shown.append(item['component'])
            elif key == 'mates_failing':
                shown.append(f"{item['mate']} ({item['code']})")
            else:
                shown.append(str(item))
        parts.append(f"{label}: {', '.join(shown)}")
    return '; '.join(parts)
