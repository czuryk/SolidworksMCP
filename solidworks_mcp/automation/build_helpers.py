"""Helpers of execute_python for a part without a shape program: features, bodies, measures, state, bodies by copy and
move with their names (F6) and tree operations (F7).

The car body agent (2-6.12.2026) wrote this layer itself: solid 255 calls in 65 scripts, exists 147, vol 141, solids
105, feat_obj 105 (its own because a lookup by walking the tree cost 5 s on 1500 features), rename_last 84. Units are mm
and degrees; entities are objects or names. A helper that creates something takes name= and refuses a name already in
use (NAME_TAKEN) instead of silently reusing the old feature.
"""

from __future__ import annotations

import math

from .com_utils import com_get, create_select_data, typed
from .feature_health import error_name, native, wrap
from .script_helpers import _context, as_feature, error_code, rename_body

SOLID, SHEET = 0, 1                     # swBodyType_e
KINDS = {'solid': (SOLID,), 'sheet': (SHEET,), 'any': (SOLID, SHEET)}
DOC_INTERFACES = {1: 'IPartDoc', 2: 'IAssemblyDoc', 3: 'IDrawingDoc'}


# ---------------------------------------------------------------------------------------------
# F1: features
# ---------------------------------------------------------------------------------------------

def feature(name, doc=None):
    """The feature named name (IFeature) in one FeatureByName call, or None; never walks the tree (a walk cost 5 s
    on 1500 features)."""
    automation, doc = _context(doc)
    interface = DOC_INTERFACES.get(int(com_get(doc, 'GetType', default=0) or 0))
    if interface is None:
        return None
    try:
        found = typed(doc, interface).FeatureByName(str(name))
    except Exception:
        return None
    if found is None or str(com_get(found, 'Name', default='')) != str(name):
        return None
    return found


def exists(name, doc=None):
    """Whether a feature of that name exists (one FeatureByName call)."""
    return feature(name, doc) is not None


def last_feature(doc=None):
    """The feature added last (IModelDocExtension.GetLastFeatureAdded): right also while the rollback bar is moved,
    where FeatureByPositionReverse(0) is the end of the tree."""
    automation, doc = _context(doc)
    extension = typed(typed(doc, 'IModelDoc2').Extension, 'IModelDocExtension')
    return com_get(extension, 'GetLastFeatureAdded', default=None)


def rename_feature(target, new_name, doc=None):
    """Rename a feature and read the name back: {name, previous, requested, refused, reason}."""
    automation, doc = _context(doc)
    item = target if not isinstance(target, str) else feature(target, doc)
    if item is None:
        return {'name': None, 'previous': target, 'requested': new_name, 'refused': True,
                'reason': 'FEATURE_NOT_FOUND'}
    item = native(item, 'IFeature')
    previous = str(com_get(item, 'Name'))
    if previous == new_name:
        return {'name': previous, 'previous': previous, 'requested': new_name, 'refused': False}
    if exists(new_name, doc):
        return {'name': previous, 'previous': previous, 'requested': new_name, 'refused': True,
                'reason': 'NAME_TAKEN'}
    error = None
    try:
        item.Name = str(new_name)
    except Exception as exc:
        error = str(exc)[:200]
    actual = str(com_get(item, 'Name'))
    answer = {'name': actual, 'previous': previous, 'requested': new_name, 'refused': actual != new_name}
    if answer['refused']:
        answer['reason'] = error or 'SolidWorks kept the old name'
    return answer


def rename_last(new_name, doc=None):
    """Rename the feature added last (last_feature) and read the name back."""
    item = last_feature(doc)
    if item is None:
        return {'name': None, 'requested': new_name, 'refused': True, 'reason': 'NO_FEATURE_ADDED'}
    return rename_feature(item, new_name, doc)


# ---------------------------------------------------------------------------------------------
# F1: bodies and measures
# ---------------------------------------------------------------------------------------------

def bodies(kind='solid', visible=None, doc=None):
    """Bodies of the part: kind 'solid', 'sheet' or 'any'; visible True (shown only), False (hidden only) or None
    (all)."""
    if kind not in KINDS:
        raise ValueError("kind is 'solid', 'sheet' or 'any'")
    automation, doc = _context(doc)
    part = typed(doc, 'IPartDoc')
    found = []
    for code in KINDS[kind]:
        found.extend(list(part.GetBodies2(code, bool(visible)) or []))
    if visible is False:
        found = [item for item in found if not bool(com_get(item, 'Visible', default=True))]
    return [wrap(item) for item in found]


def body(name, kind='any', doc=None):
    """The body named name (solid first, then sheet with kind 'any'), or None."""
    for item in bodies(kind, None, doc):
        if str(com_get(item, 'Name')) == name:
            return item
    return None


def _as_any_body(target, doc=None):
    if isinstance(target, str):
        found = body(target, 'any', doc)
        if found is None:
            raise ValueError(f'No body named {target!r}')
        return found
    return wrap(target)


def volume(target, doc=None):
    """Volume of a solid body in mm3 (IBody2.GetMassProperties)."""
    props = list(com_get(typed(_as_any_body(target, doc), 'IBody2'), 'GetMassProperties', 1.0) or [])
    if len(props) < 4:
        raise ValueError('GetMassProperties gave no volume')
    return float(props[3]) * 1e9


def area(target, doc=None):
    """Area in mm2 of a face (IFace2.GetArea) or of every face of a body."""
    item = _as_any_body(target, doc) if isinstance(target, str) else wrap(target)
    face = None
    try:
        from .script_helpers import cast
        face = cast(item, 'IFace2')
    except Exception:
        face = None
    if face is not None:
        return float(com_get(face, 'GetArea')) * 1e6
    return sum(float(com_get(typed(each, 'IFace2'), 'GetArea')) for each in
               list(com_get(typed(item, 'IBody2'), 'GetFaces', default=None) or [])) * 1e6


def bbox(target, precise=False, doc=None):
    """{'min': [x, y, z], 'max': [x, y, z]} in mm: GetBodyBox (fast, may be loose) or, with precise=True, robust_bbox
    (extremes checked against the tessellation). A dict, not robust_bbox's tuple."""
    item = _as_any_body(target, doc)
    if precise:
        from .model_inspection import robust_bbox
        box, report = robust_bbox(item)
        return {'min': list(box['min']), 'max': list(box['max']),
                'uncertainty_mm': report.get('uncertainty_mm')}
    values = [float(v) * 1000. for v in (com_get(item, 'GetBodyBox', default=None) or [])[:6]]
    if len(values) < 6:
        raise ValueError('GetBodyBox gave no box')
    return {'min': values[:3], 'max': values[3:6]}


def faults(target, doc=None):
    """Kernel fault count of a body (IBody2.Check3); body_faults(body) describes them."""
    report = com_get(typed(_as_any_body(target, doc), 'IBody2'), 'Check3')
    return int(com_get(typed(report, 'IFaultEntity'), 'Count')) if report is not None else 0


def snapshot(doc=None):
    """The state the server compares after a script (features, bodies with faces and box, update stamp, the last
    24 feature names) for diff() inside a script."""
    from .. import server
    automation, doc = _context(doc)
    state = server._tree_state()
    if state is None:
        raise RuntimeError('No active document to take a snapshot of')
    return state


def diff(before, doc=None):
    """What changed since snapshot(): the server's changes (bodies added, removed, renamed, changed, sheets the same
    way and bodies that changed kind; features added and removed), or None."""
    from .. import server
    return server._tree_changes(before, snapshot(doc))


# ---------------------------------------------------------------------------------------------
# F6: bodies copied and moved with their names
# ---------------------------------------------------------------------------------------------

def _select_bodies(doc, items, mark=1):
    doc.ClearSelection2(True)
    for index, item in enumerate(items):
        if not native(item, 'IBody2').Select2(index > 0, create_select_data(doc, mark)):
            doc.ClearSelection2(True)
            raise ValueError(f'Body {com_get(item, "Name")!r} could not be selected')


def _body_names(doc):
    return {str(com_get(item, 'Name')) for item in bodies('any', None, doc)}


def body_names_now(doc=None):
    """The names of every body of the part (solid and sheet), for keep_body_names."""
    automation, doc = _context(doc)
    return _body_names(doc)


def keep_body_names(before, doc=None):
    """Give back the name a body lost to the feature that changed it. A body without a name of its own is called
    after the last feature that changed it (6.45.0rc8 through MCP: fillet 'FAR_FILLET' renamed the body 'Far' to
    'FAR_FILLET'). When exactly one name went and one came, the body gets its old name again (rename_body); the
    answer says what happened, or None when no name changed."""
    automation, doc = _context(doc)
    after = _body_names(doc)
    lost, new = sorted(set(before) - after), sorted(after - set(before))
    if not lost and not new:
        return None
    if len(lost) == 1 and len(new) == 1:
        answer = rename_body(new[0], lost[0], doc)
        return {'from': new[0], 'to': answer['name'], **({'refused': True, 'reason': answer.get('reason')}
                                                          if answer.get('refused') else {})}
    return {'lost': lost, 'new': new, 'note': 'several names changed: rename_body gives each its name'}


def move_body(target, translate=(0., 0., 0.), rotate=None, copy=False, name=None, doc=None):
    """Move (or with copy=True copy) one body: translate [dx, dy, dz] mm, rotate {'point': [x, y, z] mm, 'angles':
    [ax, ay, az] degrees} about the axes through point. One InsertMoveCopyBody2 feature; a copy is named after its
    feature (Body-Move/Copy1) until it gets name. Answer {ok, feature, body, bodies_added, rename, part_changed}."""
    automation, doc = _context(doc)
    item = _as_any_body(target, doc)
    source = str(com_get(item, 'Name'))
    if name is not None and name in _body_names(doc):
        return {'ok': False, 'reason': 'NAME_TAKEN', 'name': name, 'part_changed': False}
    dx, dy, dz = [float(v) / 1000. for v in translate]
    point, angles = [0., 0., 0.], [0., 0., 0.]
    if rotate:
        point = [float(v) / 1000. for v in rotate.get('point', (0, 0, 0))]
        angles = [math.radians(float(v)) for v in rotate.get('angles', (0, 0, 0))]
    before = _body_names(doc)
    _select_bodies(doc, [item], 1)
    created = native(doc.FeatureManager, 'IFeatureManager').InsertMoveCopyBody2(
        dx, dy, dz, 0., point[0], point[1], point[2], angles[0], angles[1], angles[2], bool(copy), 1)
    doc.ClearSelection2(True)
    if created is None:
        return {'ok': False, 'reason': 'NO_FEATURE', 'body': source, 'part_changed': False,
                'hint': 'SolidWorks made no Move/Copy Body feature: is the body visible and not consumed?'}
    added = sorted(_body_names(doc) - before)
    answer = {'ok': True, 'feature': str(com_get(created, 'Name')), 'body': source, 'bodies_added': added,
              'part_changed': True}
    if not copy:
        # The moved body is called after its Move/Copy feature unless it has a name of its own: it keeps its name.
        kept = keep_body_names(before, doc)
        if kept:
            answer['name_kept'] = kept
        added = []
        answer['bodies_added'] = added
    code, warning = error_code(created, doc)
    if code and not warning:
        answer.update(ok=False, reason='FEATURE_ERROR', error_code=code, code_name=error_name(code))
    result = added[0] if copy and len(added) == 1 else (None if copy else source)
    if name and result and result != name:
        answer['rename'] = rename_body(result, name, doc)
        result = answer['rename']['name']
    answer['result_body'] = result
    return answer


def copy_body(target, name, translate=(0., 0., 0.), doc=None):
    """A copy of a body in place (or moved by translate mm) under name: move_body(copy=True)."""
    return move_body(target, translate=translate, copy=True, name=name, doc=doc)


MIRROR_BODY_MARK, MIRROR_PLANE_MARK = 256, 2        # InsertMirrorFeature2 marks (more_features, shape_sheets)
MIRROR_VOLUME_SHARE = 1e-6                          # a mirror has its source's volume to this share
MIRROR_CENTROID_MM = 0.01                           # ... and its centroid where the source's mirrors to


def _centroid_volume(item):
    props = list(com_get(typed(item, 'IBody2'), 'GetMassProperties', 1.0) or [])
    if len(props) < 4:
        raise ValueError('GetMassProperties gave no centroid')
    return [float(v) * 1000. for v in props[:3]], float(props[3]) * 1e9


def mirror_bodies(targets, plane, merge=False, names=None, name=None, doc=None):
    """Mirror solid bodies about a plane (Front, Top, Right in any language, a plane name or object) or a planar
    face (object or ray hit): one InsertMirrorFeature2 with the bodies on mark 256 and the plane on mark 2
    (6.46.0rc44). Without merge every mirror is a new body under names[i] (default '<source>_mirror'; a name in use
    is refused before anything is built) and is checked against its source: the same volume and the centroid where
    the source's mirrors to. merge=True joins each mirror to its source, which keeps its name (probe f6b: a block
    touching the plane doubled under its name; a mirror that would not touch its source made no feature at all:
    NO_FEATURE says so). A failed check deletes the mirror again. {ok, feature, mirrors [{source, body,
    volume_mm3}], merged, volumes_mm3, part_changed}."""
    from .build_surfaces import _base_frame, _base_of, _compiler, _select_base
    automation, doc = _context(doc)
    items = [_as_any_body(item, doc) for item in (targets if isinstance(targets, (list, tuple)) else [targets])]
    if not items:
        raise ValueError('mirror_bodies needs at least one body')
    sources = [str(com_get(item, 'Name')) for item in items]
    wanted = list(names) if names is not None else [source + '_mirror' for source in sources]
    if len(wanted) != len(sources) or len(set(wanted)) != len(wanted):
        raise ValueError('names gives one distinct name per body')
    existing = _body_names(doc)
    if name is not None and exists(name, doc):
        return {'ok': False, 'reason': 'NAME_TAKEN', 'feature': name, 'part_changed': False}
    if not merge:
        taken = sorted(set(wanted) & existing)
        if taken:
            return {'ok': False, 'reason': 'NAME_TAKEN', 'names': taken, 'part_changed': False}
    _, _, compiler = _compiler(doc)
    kind, base, label = _base_of(plane, doc, compiler)
    origin, normal = _base_frame(kind, base)
    facts = {source: _centroid_volume(item) for source, item in zip(sources, items)}
    expected = {}
    for source, (centre, _) in facts.items():
        distance = sum((centre[i] - origin[i]) * normal[i] for i in range(3))
        expected[source] = [centre[i] - 2. * distance * normal[i] for i in range(3)]
    before = existing
    count = int(com_get(doc, 'GetFeatureCount', default=0) or 0)
    doc.ClearSelection2(True)
    _select_bodies(doc, items, MIRROR_BODY_MARK)
    if not _select_base(doc, kind, base, MIRROR_PLANE_MARK, append=True):
        doc.ClearSelection2(True)
        return {'ok': False, 'reason': 'SELECTION_FAILED', 'plane': label, 'part_changed': False}
    created = native(doc.FeatureManager, 'IFeatureManager').InsertMirrorFeature2(True, False, bool(merge), False, 0)
    doc.ClearSelection2(True)
    if created is None or int(com_get(doc, 'GetFeatureCount', default=0) or 0) <= count:
        return {'ok': False, 'reason': 'NO_FEATURE', 'plane': label, 'part_changed': False,
                'hint': 'SolidWorks made no mirror: give solid bodies and a plane or a planar face' +
                        ('; with merge=True every mirror must touch its source (SolidWorks makes no feature otherwise: '
                         'mirror without merge)' if merge else '')}
    from .build_edges import _delete
    code, warning = error_code(created, doc)
    if code and not warning:
        deleted = _delete(doc, created)
        return {'ok': False, 'reason': 'FEATURE_ERROR', 'error_code': code, 'code_name': error_name(code),
                'deleted': deleted, 'part_changed': not deleted}
    answer = {'ok': True, 'feature': str(com_get(created, 'Name')), 'plane': label, 'part_changed': True}
    if name is not None:
        renamed = rename_feature(created, name, doc)
        answer['feature'] = renamed['name']
        if renamed.get('refused'):
            answer['rename'] = renamed
    # Sources merged with their mirrors are called after the feature: they get their names back first.
    kept = keep_body_names(before, doc) if merge else None
    new = sorted(_body_names(doc) - before)
    mirrors, problems = [], []
    pending = {source: target for source, target in zip(sources, wanted)}
    for body_name in new:
        centre, volume_now = _centroid_volume(body(body_name, 'solid', doc))
        source = min(pending, key=lambda key: math.dist(expected[key], centre), default=None)
        if source is None:
            problems.append({'body': body_name, 'problem': 'no source'})
            continue
        source_volume = facts[source][1]
        if abs(volume_now - source_volume) > MIRROR_VOLUME_SHARE * max(source_volume, 1.) or \
                math.dist(expected[source], centre) > MIRROR_CENTROID_MM:
            problems.append({'body': body_name, 'source': source, 'volume_mm3': round(volume_now, 4),
                             'source_volume_mm3': round(source_volume, 4),
                             'centroid_off_mm': round(math.dist(expected[source], centre), 4)})
            continue
        target = pending.pop(source)
        renamed = rename_body(body_name, target, doc)
        mirrors.append({'source': source, 'body': renamed['name'], 'volume_mm3': round(volume_now, 4),
                        **({'rename': renamed} if renamed.get('refused') else {})})
    if not merge and pending and not problems:
        problems.append({'missing': sorted(pending)})
    if problems:
        deleted = _delete(doc, created)
        return {'ok': False, 'reason': 'MIRROR_CHECK_FAILED', 'problems': problems, 'deleted': deleted,
                'part_changed': not deleted}
    answer['mirrors'] = mirrors
    if merge:
        answer['merged'] = sorted(pending)
        answer['volumes_mm3'] = {source: round(volume(source, doc), 4) for source in pending
                                 if source in _body_names(doc)}
        if kept:
            answer['name_kept'] = kept
    return answer


def delete_bodies(targets, doc=None):
    """Delete bodies with one Delete/Keep Body feature (InsertDeleteBody2, keep=False): {ok, feature, deleted}."""
    automation, doc = _context(doc)
    items = [_as_any_body(item, doc) for item in (targets if isinstance(targets, (list, tuple)) else [targets])]
    names = [str(com_get(item, 'Name')) for item in items]
    before = _body_names(doc)
    _select_bodies(doc, items, 1)
    created = native(doc.FeatureManager, 'IFeatureManager').InsertDeleteBody2(False)
    doc.ClearSelection2(True)
    gone = sorted(before - _body_names(doc))
    if created is None or not gone:
        return {'ok': False, 'reason': 'NO_FEATURE', 'bodies': names, 'part_changed': created is not None}
    return {'ok': set(gone) == set(names), 'feature': str(com_get(created, 'Name')), 'deleted': gone,
            'part_changed': True, **({'reason': 'OTHER_BODIES_DELETED'} if set(gone) != set(names) else {})}


# ---------------------------------------------------------------------------------------------
# F7: tree operations
# ---------------------------------------------------------------------------------------------
# Measured on SW2026 SP2.1 (13.12.2026, probes p3-p5 and p8 in %TEMP%\sw-mcp-f4f7\probes):
# - EditSuppress2 on a feature suppresses its dependents as well; EditUnsuppress2 brings back the selected features
#   only, EditUnsuppressDependent2 their dependents too; one call takes every selected feature;
# - a body whose feature is suppressed and unsuppressed comes back under the default name (BlockA came back as BossA,
#   then CutA when the cut came back): the names are given back by geometry and by what a suppression took away;
# - IModelDocExtension.ReorderFeature takes the NAMES (feature objects answered False): swMoveLocation_e end 1, before
#   2, after 3, top 4, into a folder 5 (at its start); a move before a parent answers False and moves nothing, a
#   sketch absorbed by a feature does not move alone; "after the last member" and "before the first member" of a
#   folder stay inside it;
# - InsertFeatureTreeFolder2(swFeatureTreeFolder_Containing = 2) groups selected features that follow one another
#   (no folder for features with others between them); IFeatureManager.MoveToFolder answered False in every form;
# - ChangeSketchPlane(2, None) put a sketch whose plane was deleted onto a plane at the same place (its error and that
#   of its boss gone, the body the same); onto a plane 5 mm higher the body moved with the same volume.

MOVE_LOCATIONS = {'end': 1, 'before': 2, 'after': 3, 'top': 4, 'folder': 5}     # swMoveLocation_e
FOLDER_CONTAINING = 2                       # swFeatureTreeFolderType_e.swFeatureTreeFolder_Containing
from .feature_folders import END_TAG, FOLDER_TYPE  # noqa: E402,F401  (one definition for every reader)
STANDARD_PLANES = {'front': 'Front', 'top': 'Top', 'right': 'Right'}
# Bodies a suppression took away in this server process, per document: {document: {body name: state}}.
_GONE_WITH_SUPPRESSION = {}


def _tree(automation, doc, members=(), include_sub=False):
    """The feature walk of feature_index (one command scope, Invoke reads)."""
    from .feature_index import tree_entries
    return tree_entries(automation, doc, include_sub=include_sub, members=members)


def _document_key(automation, doc):
    try:
        return str(automation._get_doc_path(doc) or automation._get_doc_title(doc) or '')
    except Exception:
        return ''


def _body_states(automation, doc):
    from .body_guard import read_states
    return read_states(automation, doc)


def _resolve(target, doc):
    return feature(target, doc) if isinstance(target, str) else wrap(target)


def restore_body_names(before, after, remembered=None, doc=None):
    """Give bodies their names back after a tree operation: a body that kept its geometry under another name, the one
    body that changed and was renamed, and bodies that come back from an earlier suppression (remembered states:
    the same geometry, else the one left against the one added). [{from, to, refused?}]."""
    from .body_guard import compare, differences
    result = compare(before, after)
    pairs = [(item['from'], item['to']) for item in result['renamed']]
    pairs += [(item['body'], item['now']) for item in result['changed'] if item.get('now')]
    remembered = {name: state for name, state in (remembered or {}).items() if name not in after}
    added = list(result['added'])
    for name in list(added):
        matches = [old for old, state in remembered.items() if not differences(state, after[name])]
        if len(matches) == 1:
            pairs.append((matches[0], name))
            remembered.pop(matches[0])
            added.remove(name)
    if len(added) == 1 and len(remembered) == 1:
        pairs.append((next(iter(remembered)), added[0]))
    renames = []
    for old, new in pairs:
        if old == new or old in after:
            continue
        answer = rename_body(new, old, doc)
        renames.append({'from': new, 'to': answer.get('name'),
                        **({'refused': True, 'reason': answer.get('reason')} if answer.get('refused') else {})})
    return renames


def _suppression(automation, doc):
    return {entry.name: bool((entry.values or {}).get('IsSuppressed'))
            for entry in _tree(automation, doc, members=('IsSuppressed',))}


def _held_by_folders(automation, doc, labels, names):
    """(held, features) (6.46.0rc55): held are the names among names that a folder among labels holds, or that are
    feature folders or end tags themselves (EditSuppress2 of a folder suppresses its members, their sketches and its
    end tag); features are those of them the folders list, without absorbed sketches and end tags."""
    from .feature_folders import is_end_tag, spans
    entries = _tree(automation, doc, include_sub=True)
    absorbed = {entry.name for entry in entries if entry.parent is not None}
    kinds = {entry.name: entry.type for entry in entries if entry.parent is None}
    inside = set()
    for folder, span in spans(entries).items():
        if folder in labels:
            inside.update(span['contents'])
            inside.add(span['end_tag'])
    held = [name for name in names if name in inside or kinds.get(name) == FOLDER_TYPE]
    return held, [name for name in held if name not in absorbed and not is_end_tag(name, kinds.get(name))]


def suppress(targets, state=True, doc=None, dependents=False):
    """Suppress (state=True) or unsuppress features by name or object, all in one call: EditSuppress2 (the
    dependents of a suppressed feature go with it), EditUnsuppress2 or with dependents=True EditUnsuppressDependent2
    (what was suppressed with them comes back too). Bodies get their names back (a body comes back from a
    suppression under its default name). A folder takes what it holds along: in_folders (its features, their sketches,
    its end tag) and folder_features (its features), apart from also_changed (dependents). {ok, state, changed,
    unchanged, also_changed, in_folders, folder_features, not_found, failed, bodies, names_kept, part_changed}."""
    automation, doc = _context(doc)
    names = targets if isinstance(targets, (list, tuple)) else [targets]
    items, missing = [], []
    for each in names:
        item = _resolve(each, doc)
        (missing.append(each) if item is None else items.append(item))
    labels = [str(com_get(item, 'Name')) for item in items]
    answer = {'state': 'suppressed' if state else 'unsuppressed', 'not_found': missing}
    if not items:
        return {'ok': False, **answer, 'changed': [], 'failed': [], 'part_changed': False}
    before = _suppression(automation, doc)
    states_before = _body_states(automation, doc)
    wanted = [label for label in labels if before.get(label) != bool(state)]
    selected, failed = [], []
    doc.ClearSelection2(True)
    for item, label in zip(items, labels):
        if label not in wanted:
            continue
        if native(item, 'IFeature').Select2(bool(selected), 0):
            selected.append(label)
        else:
            failed.append(label)
    done = False
    if selected:
        model = typed(doc, 'IModelDoc2')
        done = bool(model.EditSuppress2() if state else
                    (model.EditUnsuppressDependent2() if dependents else model.EditUnsuppress2()))
    doc.ClearSelection2(True)
    after = _suppression(automation, doc) if selected else before
    changed = [label for label in selected if after.get(label) == bool(state)]
    failed += [label for label in selected if label not in changed]
    also = [name for name, value in after.items() if name not in labels and before.get(name, value) != value]
    in_folders, folder_features = _held_by_folders(automation, doc, labels, also) if also else ([], [])
    if in_folders:
        # 6.46.0rc55: what a suppressed folder holds (its features, their sketches, its end tag) is no dependent.
        also = [name for name in also if name not in set(in_folders)]
    states_after = _body_states(automation, doc) if selected else states_before
    key = _document_key(automation, doc)
    from .body_guard import brief, compare
    bodies = compare(states_before, states_after)
    if state:
        gone = _GONE_WITH_SUPPRESSION.setdefault(key, {})
        gone.update({name: states_before[name] for name in bodies['removed']})
    kept = restore_body_names(states_before, states_after, None if state else _GONE_WITH_SUPPRESSION.get(key), doc)
    if not state and kept:
        for item in kept:
            if not item.get('refused'):
                _GONE_WITH_SUPPRESSION.get(key, {}).pop(item['to'], None)
    answer.update(ok=bool(done or not wanted) and not missing and not failed, changed=changed,
                  unchanged=[label for label in labels if label not in wanted], failed=failed,
                  part_changed=bool(changed or also))
    if also:
        answer['also_changed'] = also[:24]
    if in_folders:
        answer['in_folders'] = in_folders[:48]
        answer['folder_features'] = folder_features[:48]
    if brief(bodies):
        answer['bodies'] = brief(bodies)
    if kept:
        answer['names_kept'] = kept
    return answer


def _plane_target(plane, doc):
    """A plane by name ('Front', 'Top', 'Right' in any language) or object, or a planar face object."""
    if not isinstance(plane, str):
        return wrap(plane)
    if plane.lower() in STANDARD_PLANES:
        from .shape_native import NativeCompiler
        automation, doc = _context(doc)
        return NativeCompiler(automation, doc).standard_plane(STANDARD_PLANES[plane.lower()])
    return feature(plane, doc)


def sketch_planes(sketch, doc=None):
    """The names of the reference planes a sketch stands on (its RefPlane parents)."""
    automation, doc = _context(doc)
    item = _resolve(sketch, doc)
    parents = list(native(item, 'IFeature').GetParents() or []) if item is not None else []
    return [str(com_get(parent, 'Name')) for parent in parents
            if str(com_get(parent, 'GetTypeName2', default='') or '') == 'RefPlane']


def set_sketch_plane(sketch, plane, doc=None):
    """Put a sketch onto another plane ('Front', 'Top', 'Right', a plane name or object) or planar face: the sketch
    and then the plane selected (mark 0), IModelDocExtension.ChangeSketchPlane(2, None) (verified on SW2026).
    {ok, sketch, plane, previous, error_code}: previous are the planes it stood on."""
    automation, doc = _context(doc)
    item = _resolve(sketch, doc)
    target = _plane_target(plane, doc)
    if item is None or target is None:
        return {'ok': False, 'reason': 'FEATURE_NOT_FOUND', 'part_changed': False,
                'not_found': [label for label, found in ((sketch, item), (plane, target)) if found is None]}
    previous = sketch_planes(item, doc)
    doc.ClearSelection2(True)
    if not native(item, 'IFeature').Select2(False, 0):
        return {'ok': False, 'reason': 'SELECTION_FAILED', 'part_changed': False}
    selected = (native(target, 'IFeature').Select2(True, 0) if com_get(target, 'GetTypeName2', default=None)
                else typed(target, 'IEntity').Select4(True, None))
    if not selected:
        doc.ClearSelection2(True)
        return {'ok': False, 'reason': 'SELECTION_FAILED', 'part_changed': False}
    extension = typed(typed(doc, 'IModelDoc2').Extension, 'IModelDocExtension')
    done = bool(extension.ChangeSketchPlane(2, None))
    doc.ClearSelection2(True)
    code, warning = error_code(item, doc)
    return {'ok': done and (not code or warning), 'sketch': str(com_get(item, 'Name')), 'changed': done,
            'plane': str(com_get(target, 'Name', default='') or '') or None, 'previous': previous,
            'error_code': code, **({'code_name': error_name(code)} if code else {}), 'part_changed': done}


def rollback_to(before=None, doc=None):
    """Move the rollback bar before a feature (its name), or to the end of the tree with None or 'end': {ok, at}."""
    automation, doc = _context(doc)
    manager = native(doc.FeatureManager, 'IFeatureManager')
    # IFeatureManager.EditRollback(Location: swMoveRollbackBarTo_e, Feature: the feature NAME) per the SW2026 type
    # library: swMoveRollbackBarToEnd = 1, swMoveRollbackBarToBeforeFeature = 3.
    if before is None or before == 'end':
        done = bool(manager.EditRollback(1, ''))
        return {'ok': done, 'at': 'end'}
    item = _resolve(before, doc)
    if item is None:
        return {'ok': False, 'reason': 'FEATURE_NOT_FOUND', 'at': before}
    label = str(com_get(item, 'Name'))
    done = bool(manager.EditRollback(3, label))
    return {'ok': done, 'at': 'before ' + label}


def _order(automation, doc):
    """Top-level feature names in tree order (folder end tags included: they mark where a folder ends)."""
    return [entry.name for entry in _tree(automation, doc) if entry.parent is None]


def _reorder(doc, label, target, where):
    extension = typed(typed(doc, 'IModelDoc2').Extension, 'IModelDocExtension')
    return bool(extension.ReorderFeature(str(label), str(target or ''), MOVE_LOCATIONS[where]))


def reorder_feature(name, target=None, where='after', doc=None):
    """Move a feature in the tree: where 'before' | 'after' the feature target, 'folder' (into the folder target, at
    its start), 'top' or 'end' of the tree (ReorderFeature with names). SolidWorks refuses to put a feature before one
    it depends on: REFUSED and nothing moves. {ok, feature, where, target, position: [before, after]}."""
    if where not in MOVE_LOCATIONS:
        raise ValueError(f"where is one of {sorted(MOVE_LOCATIONS)}")
    if where in ('before', 'after', 'folder') and not target:
        raise ValueError(f"where='{where}' needs target (a feature name)")
    automation, doc = _context(doc)
    item = _resolve(name, doc)
    goal = _resolve(target, doc) if target else None
    if item is None or (target and goal is None):
        return {'ok': False, 'reason': 'FEATURE_NOT_FOUND', 'part_changed': False,
                'not_found': [label for label, found in ((name, item), (target, goal)) if label and found is None]}
    label = str(com_get(item, 'Name'))
    goal_label = str(com_get(goal, 'Name')) if goal is not None else ''
    if where == 'folder' and str(com_get(goal, 'GetTypeName2', default='') or '') != FOLDER_TYPE:
        return {'ok': False, 'reason': 'NOT_A_FOLDER', 'target': goal_label, 'part_changed': False}
    before = _order(automation, doc)
    done = _reorder(doc, label, goal_label, where)
    after = _order(automation, doc)
    answer = {'feature': label, 'where': where, **({'target': goal_label} if goal_label else {}),
              'position': [before.index(label) if label in before else None,
                           after.index(label) if label in after else None]}
    if not done:
        return {'ok': False, 'reason': 'REFUSED', **answer, 'part_changed': False,
                'hint': 'SolidWorks does not move a feature before one it depends on (its sketch, plane or body); a '
                        'sketch absorbed by a feature moves with that feature'}
    if before == after:
        return {'ok': False, 'reason': 'NOT_MOVED', **answer, 'part_changed': False}
    return {'ok': True, **answer, 'part_changed': True}


def folder_members(folder, doc=None):
    """The top-level features in a feature tree folder (IFeatureFolder.GetFeatures), in tree order."""
    automation, doc = _context(doc)
    item = _resolve(folder, doc)
    if item is None:
        return None
    specific = native(com_get(native(item, 'IFeature'), 'GetSpecificFeature2'), 'IFeatureFolder')
    return [str(com_get(member, 'Name')) for member in list(specific.GetFeatures() or [])]


def _owners(entries):
    """{absorbed sketch: the feature that absorbed it} from a walk with sub-features."""
    owners = {}
    for entry in entries:
        if entry.parent is not None:
            owners.setdefault(entry.name, entries[entry.parent].name)
    return owners


def _runs(order, wanted, belongs):
    """Runs of the top-level order in which every entry belongs to the group: [[wanted names of the run]]."""
    runs, current = [], []
    for name in order:
        if belongs(name):
            if name in wanted:
                current.append(name)
        elif current:
            runs.append(current)
            current = []
    if current:
        runs.append(current)
    return runs


def group_features(names, folder, doc=None):
    """Put features into the feature tree folder folder, made when it does not exist: one
    InsertFeatureTreeFolder2(Containing) around the first run of them that follow one another, the others moved in
    with ReorderFeature (before the first member or after the last, in their order). A sketch absorbed by a feature
    goes with its feature. {ok, folder, created, members, moved, not_moved [{feature, reason}], part_changed}."""
    automation, doc = _context(doc)
    names = list(names) if isinstance(names, (list, tuple)) else [names]
    if not names or not all(isinstance(item, str) and item for item in names):
        raise ValueError('names is a list of feature names')
    if not isinstance(folder, str) or not folder:
        raise ValueError('folder is the name of the folder')
    missing = [item for item in names if feature(item, doc) is None]
    if missing:
        return {'ok': False, 'reason': 'FEATURE_NOT_FOUND', 'not_found': missing, 'part_changed': False}
    existing = feature(folder, doc)
    if existing is not None and str(com_get(existing, 'GetTypeName2', default='') or '') != FOLDER_TYPE:
        return {'ok': False, 'reason': 'NAME_TAKEN', 'folder': folder, 'part_changed': False,
                'hint': f'{folder} is a feature, not a folder'}
    entries = _tree(automation, doc, include_sub=True)
    owners = _owners(entries)
    order = [entry.name for entry in entries if entry.parent is None]
    wanted = list(dict.fromkeys(owners.get(item, item) for item in names))
    wanted = [item for item in order if item in set(wanted)]          # tree order
    absorbed = {sub for sub, owner in owners.items() if owner in wanted}
    answer = {'folder': folder, 'created': False, 'moved': [], 'not_moved': []}
    members = folder_members(existing, doc) if existing is not None else []
    if existing is None:
        first = _runs(order, set(wanted), lambda name: name in wanted or name in absorbed)[0]
        doc.ClearSelection2(True)
        for index, label in enumerate(first):
            native(feature(label, doc), 'IFeature').Select2(index > 0, 0)
        made = native(doc.FeatureManager, 'IFeatureManager').InsertFeatureTreeFolder2(FOLDER_CONTAINING)
        doc.ClearSelection2(True)
        if made is None:
            return {'ok': False, 'reason': 'NO_FOLDER', **answer, 'part_changed': False,
                    'hint': 'SolidWorks made no folder around ' + ', '.join(first[:8])}
        answer['created'] = True
        renamed = rename_feature(made, folder, doc)
        answer['folder'] = renamed['name']
        if renamed.get('refused'):
            answer['folder_rename'] = renamed
        members = list(first)
    rest = [item for item in wanted if item not in members]
    position = {label: index for index, label in enumerate(order)}
    first_member = min(members, key=lambda label: position.get(label, 0)) if members else None
    earlier = [item for item in rest if first_member and position[item] < position[first_member]]
    later = [item for item in rest if item not in earlier]
    for label in reversed(earlier):
        if _reorder(doc, label, first_member, 'before'):
            answer['moved'].append(label)
            first_member = label
        else:
            answer['not_moved'].append({'feature': label, 'reason': 'REFUSED'})
    last_member = max(members, key=lambda label: position.get(label, 0)) if members else None
    for label in later:
        moved = (_reorder(doc, label, last_member, 'after') if last_member else
                 _reorder(doc, label, answer['folder'], 'folder'))
        if moved:
            answer['moved'].append(label)
            last_member = label
        else:
            answer['not_moved'].append({'feature': label, 'reason': 'REFUSED'})
    answer['members'] = folder_members(answer['folder'], doc) or []
    missing_now = [item for item in wanted if item not in answer['members']]
    answer.update(ok=not missing_now, part_changed=bool(answer['created'] or answer['moved']))
    if missing_now:
        answer['reason'] = 'NOT_ALL_GROUPED'
        answer['hint'] = ('SolidWorks did not move ' + ', '.join(missing_now[:8]) + ' into the folder: a feature does '
                          'not move before one it depends on (reorder_feature names the refusal)')
    return answer


# ---------------------------------------------------------------------------------------------
# V2, V4: interference of many bodies, distance and angle between entities
# ---------------------------------------------------------------------------------------------

def interference(targets=None, min_clearance_mm=.1, max_pairs=200, doc=None, manager=False):
    """Overlaps and clearances below min_clearance_mm among bodies (default every solid body): inspect_model
    interference inside a script. On an assembly the targets are components (default every top-level one), measured
    on copies of their bodies in assembly coordinates; manager=True also asks SolidWorks' interference manager."""
    from .body_relations import interference_scan, validate_interference
    automation, doc = _context(doc)
    from .assembly_reading import is_assembly
    if is_assembly(doc):
        from .build_assembly import component_interference
        return component_interference(automation, doc, list(targets) if targets is not None else None,
                                      min_clearance_mm, max_pairs, manager)
    options = validate_interference({**({'bodies': list(targets)} if targets is not None else {}),
                                     'min_clearance_mm': min_clearance_mm, 'max_pairs': max_pairs})
    return interference_scan(automation, doc, options)


def _is_point(value):
    return (isinstance(value, (list, tuple)) and len(value) == 3 and
            all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in value))


def distance(a, b, doc=None):
    """The shortest distance between two entities (bodies, faces, edges, vertices) with its two points, or between
    a point [x, y, z] mm and a face: {distance_mm, points_mm}."""
    automation, doc = _context(doc)
    if _is_point(a) or _is_point(b):
        point, entity = (a, b) if _is_point(a) else (b, a)
        from .com_helpers import closest_point
        on = closest_point(_as_any_body(entity, doc) if isinstance(entity, str) else entity, point)
        if on is None:
            return None
        return {'distance_mm': round(math.dist(on, [float(v) for v in point]), 6), 'points_mm': [list(point), on]}
    first = _as_any_body(a, doc) if isinstance(a, str) else wrap(a)
    second = _as_any_body(b, doc) if isinstance(b, str) else wrap(b)
    answer = typed(doc, 'IModelDoc2').ClosestDistance(first, second)
    if not isinstance(answer, tuple) or len(answer) != 3 or answer[0] is None or answer[0] < 0:
        return None
    value, p, q = answer
    return {'distance_mm': round(float(value) * 1000., 6),
            'points_mm': [[round(float(v) * 1000., 6) for v in list(point)[:3]] for point in (p, q)]}


def _direction(entity):
    """A unit direction: the normal of a planar face, the line of a straight edge, or a vector."""
    if _is_point(entity):
        values = [float(v) for v in entity]
    else:
        item = wrap(entity)
        surface = com_get(item, 'GetSurface', default=None)
        if surface is not None:
            if not bool(com_get(surface, 'IsPlane', default=False)):
                raise ValueError('angle takes planar faces, straight edges or vectors')
            values = [float(v) for v in list(com_get(typed(item, 'IFace2'), 'Normal'))[:3]]
        else:
            start = com_get(com_get(item, 'GetStartVertex'), 'GetPoint')
            end = com_get(com_get(item, 'GetEndVertex'), 'GetPoint')
            values = [float(e) - float(s) for s, e in zip(list(start)[:3], list(end)[:3])]
    length = math.sqrt(sum(v * v for v in values))
    if length < 1e-12:
        raise ValueError('a direction of zero length')
    return [v / length for v in values]


def angle(a, b):
    """The angle in degrees between two planar faces (normals), straight edges or vectors: {degrees, acute}."""
    u, v = _direction(a), _direction(b)
    cosine = max(-1., min(1., sum(x * y for x, y in zip(u, v))))
    degrees = math.degrees(math.acos(cosine))
    return {'degrees': round(degrees, 6), 'acute': round(min(degrees, 180. - degrees), 6)}


HELPERS = {'feature': feature, 'exists': exists, 'last_feature': last_feature, 'rename_feature': rename_feature,
           'rename_last': rename_last, 'bodies': bodies, 'body': body, 'volume': volume, 'area': area,
           'bbox': bbox, 'faults': faults, 'snapshot': snapshot, 'diff': diff, 'move_body': move_body,
           'copy_body': copy_body, 'mirror_bodies': mirror_bodies, 'delete_bodies': delete_bodies, 'suppress': suppress,
           'set_sketch_plane': set_sketch_plane, 'rollback_to': rollback_to, 'reorder_feature': reorder_feature,
           'group_features': group_features, 'folder_members': folder_members, 'interference': interference,
           'distance': distance, 'angle': angle, 'keep_body_names': keep_body_names, 'body_names_now': body_names_now}
