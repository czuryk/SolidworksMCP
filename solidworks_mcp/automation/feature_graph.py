"""Deleting features without a cascade.

Measured on SW2026 SP2.1 (6.36) with IModelDocExtension.DeleteSelection2 on a body feature B whose
body is mirrored, combined, filleted and used by extrudes "up to body" and "up to surface":
- options 0: B and every feature that uses its body go; only a sketch on one of its faces stays,
  broken;
- swDelete_Children (1): B and all its children; swDelete_Absorbed (2): its sketch as well. The
  car body scripts that lost the glass mirrors and their combines passed 1 for "absorbed";
- swDelete_Advanced (4): exactly the selection; every dependent stays in the tree with an error.

delete_features deletes the named features (and the sketches only they use) in one
DeleteSelection2(swDelete_Advanced) call. Their dependents are found before anything changes
(IFeature.GetChildren, transitively) and refuse the call unless allow_cascade=true, which accepts
that they stay in the tree broken. A checkpoint (A2) comes first; when other features disappear
than those planned, the part is put back from it (DELETE_UNEXPECTED_LOSS).
"""

from __future__ import annotations

import logging
import time

from ..constants import SwDeleteSelectionOptions
from ..shape_program import ProgramError
from .com_utils import com_get, read_scope, typed
from .feature_folders import FOLDER_TYPE, is_end_tag
from .feature_folders import members as folder_members
from .feature_folders import spans as folder_spans
from .feature_health import body_names, feature_health, limited, native, summary, whats_wrong, wrap
from .feature_index import tree_entries

logger = logging.getLogger(__name__)

MAX_NAMES = 200
DELETE_EXACT = int(SwDeleteSelectionOptions.swDelete_Advanced)
SW_ROLLBACK_END = 1          # swMoveRollbackBarTo_e.swMoveRollbackBarToEnd
SW_ROLLBACK_BEFORE = 3       # swMoveRollbackBarTo_e.swMoveRollbackBarToBeforeFeature


def tree_rolled_back(automation, doc):
    """Whether the rollback bar is already above the end of the tree (then it is left where it is).

    The last feature of the tree is FeatureByPositionReverse(0), also while the bar is rolled back: one read instead
    of a walk (0.67 s over 819 features inside a command scope, and this runs outside one)."""
    last = com_get(doc, 'FeatureByPositionReverse', 0, default=None)
    if last is None:
        entries = tree_entries(automation, doc, include_sub=False, members=('IsRolledBack',))
        return bool(entries[-1].values['IsRolledBack']) if entries else False
    try:
        return bool(native(last, 'IFeature').IsRolledBack())
    except Exception:
        return False


def feature_name(feature):
    return str(com_get(feature, 'Name'))


def children(feature):
    """[(name, feature)] of the features that depend on this one (IFeature.GetChildren)."""
    found = []
    for child in native(feature, 'IFeature').GetChildren() or []:
        child = wrap(child)
        if child is not None:
            found.append((feature_name(child), child))
    return found


def sub_features(feature):
    found = []
    sub = com_get(feature, 'GetFirstSubFeature', default=None)
    while sub is not None:
        found.append((feature_name(sub), sub))
        sub = com_get(sub, 'GetNextSubFeature', default=None)
    return found


def all_names(automation, doc):
    """Feature names in tree order, once each: an absorbed sketch is both a top-level feature and a
    sub-feature of the feature that absorbed it in the API traversal."""
    return list(dict.fromkeys(entry.name for entry in tree_entries(automation, doc)))


def plan_deletion(automation, doc, names, delete_absorbed=True):
    """What deleting names takes along and what it breaks; nothing is changed.

    {'requested': [...], 'features': {name: feature}, 'absorbed': [...], 'kept_shared_sketches':
     [{sketch, used_by}], 'would_break': [{feature, type, depends_on}]}
    """
    found, missing = {}, []
    for name in names:
        feature = automation._find_feature(doc, name)
        if feature is None:
            missing.append(name)
        else:
            found[name] = feature
    if missing:
        raise ProgramError('FEATURE_NOT_FOUND', 'No feature named ' + ', '.join(missing), missing=missing)
    folders = plan_folders(automation, doc, found)
    selected = dict(found)
    absorbed, shared = [], []
    owned = {name: [sub_name for sub_name, _ in sub_features(feature)] for name, feature in found.items()}
    # Requested names that are sketches absorbed by another requested feature.
    subs = {sub for owner, items in owned.items() for sub in items if sub in found and sub != owner}
    if delete_absorbed:
        for name, feature in list(found.items()):
            for sub_name, sub in sub_features(feature):
                if sub_name in selected:
                    continue
                users = [child for child, _ in children(sub)]
                others = [user for user in users if user not in selected]
                if others:
                    # A sketch another feature still uses stays; deleting it would break that feature.
                    shared.append({'sketch': sub_name, 'used_by': others})
                else:
                    selected[sub_name] = sub
                    absorbed.append(sub_name)
    broken, queue, seen = [], list(selected.items()), set(selected)
    while queue:
        parent, feature = queue.pop(0)
        for child_name, child in children(feature):
            if child_name in seen:
                continue
            seen.add(child_name)
            broken.append({'feature': child_name, 'type': str(com_get(child, 'GetTypeName2', default='') or ''),
                           'depends_on': parent})
            queue.append((child_name, child))
    return {'requested': list(names), 'features': selected, 'absorbed': absorbed, 'subs': subs | set(absorbed),
            'kept_shared_sketches': shared, 'would_break': broken, 'folders': folders}


def plan_folders(automation, doc, found):
    """{folder: {'end_tag', 'members'}} of the requested feature folders (6.46.0rc55). SolidWorks deletes a folder
    with its end tag and keeps its features; an end tag asked for on its own is refused before anything changes."""
    names = [name for name, feature in found.items()
             if str(com_get(feature, 'GetTypeName2', default='') or '') == FOLDER_TYPE]
    if not names:
        return {}
    found_spans = folder_spans(tree_entries(automation, doc, include_sub=False))
    closes = {span['end_tag']: folder for folder, span in found_spans.items()}
    tags = [name for name in names if is_end_tag(name)]
    if tags:
        owners = [closes[tag] for tag in tags if closes.get(tag)]
        raise ProgramError('FOLDER_END_TAG', ', '.join(tags) + ' only marks where a folder ends' +
                           (' (folder ' + ', '.join(owners) + ')' if owners else '') +
                           ': name the folder to delete it, its features stay; nothing was changed',
                           end_tags=tags, folders=owners)
    return {name: {'end_tag': (found_spans.get(name) or {}).get('end_tag'), 'members': folder_members(found[name])}
            for name in names}


def public_plan(plan):
    public = {'requested': plan['requested'], 'absorbed': plan['absorbed'],
              'kept_shared_sketches': plan['kept_shared_sketches'],
              'would_break': limited(plan['would_break']), 'would_break_count': len(plan['would_break'])}
    if plan.get('folders'):
        selected = set(plan['features'])
        public['folders'] = [{'folder': name, 'end_tag': item['end_tag'],
                              'members_kept': [member for member in item['members'] if member not in selected]}
                             for name, item in plan['folders'].items()]
    return public


def restore_action(checkpoint_id):
    from ..error_actions import expert
    return expert('restore_checkpoint', 'Puts the part back as it was before the deletion',
                  checkpoint_id=checkpoint_id, discard_unsaved=True)


def check_names(names):
    if not isinstance(names, list) or not names or len(names) > MAX_NAMES:
        raise ProgramError('INVALID_ARGUMENT', f'names is a list of 1 to {MAX_NAMES} feature names')
    if not all(isinstance(name, str) and name for name in names):
        raise ProgramError('INVALID_ARGUMENT', 'every name is the non-empty name of a feature')
    if len(set(names)) != len(names):
        raise ProgramError('INVALID_ARGUMENT', 'names repeat: ' + ', '.join(sorted({n for n in names if names.count(n) > 1})))


def delete_selected(doc):
    try:
        return bool(native(doc.Extension, 'IModelDocExtension').DeleteSelection2(DELETE_EXACT))
    finally:
        doc.ClearSelection2(True)


def feature_by_name(automation, doc, name):
    """A feature by name in one FeatureByName call, or None; never a walk of the tree.

    _find_feature walks the whole tree when FeatureByName finds nothing, and after a
    deletion every name is gone: the check after a batch walked the tree once per deleted name (and per absorbed
    sketch of the second pass), minutes on a large part."""
    try:
        interface = {1: 'IPartDoc', 2: 'IAssemblyDoc'}.get(int(com_get(doc, 'GetType', default=0) or 0))
        found = typed(doc, interface).FeatureByName(name) if interface else None
    except Exception:
        return automation._find_feature(doc, name)
    if found is None or str(com_get(found, 'Name', default='')) != name:
        return None
    return found


def select_and_delete(automation, doc, names, required):
    """Delete exactly these features, the last in the tree first; True when SolidWorks agreed.

    One call deletes the whole selection; when a feature and the features that depend on it are
    selected together, SW2026 deleted only the first and dropped the rest of the selection
    (measured), so whatever is left is then deleted one at a time, the last in the tree first.
    required: every name must be selectable (the first pass, before anything changed); in the
    second pass a sketch SolidWorks already removed is simply gone.
    """
    doc.ClearSelection2(True)
    selected, unselected = 0, []
    for name in names:
        feature = feature_by_name(automation, doc, name)
        if feature is not None and feature.Select2(True, 0):
            selected += 1
        elif feature is not None or required:
            unselected.append(name)
    if unselected and required:
        doc.ClearSelection2(True)
        raise ProgramError('DELETE_SELECTION_FAILED', 'Could not select ' + ', '.join(unselected) +
                           '; nothing was deleted', unselected=unselected)
    if not selected:
        return True
    agreed = delete_selected(doc)
    for name in names:
        feature = feature_by_name(automation, doc, name)
        if feature is None:
            continue
        doc.ClearSelection2(True)
        if feature.Select2(False, 0):
            agreed = delete_selected(doc) or agreed
    return agreed


def restore_after(automation, checkpoint_id):
    """Put the part back from the checkpoint of this deletion; True when it worked."""
    if not checkpoint_id:
        return False
    try:
        from .checkpoints import restore_checkpoint
        restore_checkpoint(automation, checkpoint_id, discard_unsaved=True)
        return True
    except Exception as exc:
        logger.error('The part could not be restored from checkpoint %s: %s', checkpoint_id, exc)
        return False


def body_states(automation, doc):
    """{body: (faces, box mm)} of the solid bodies: what the colour rules repaint after a deletion (P2)."""
    states = {}
    for body in automation._get_solid_bodies(doc) or []:
        box = com_get(body, 'GetBodyBox', default=None)
        states[str(com_get(body, 'Name'))] = (int(com_get(body, 'GetFaceCount', default=0) or 0),
                                              tuple(round(float(v) * 1000., 3) for v in box) if box else None)
    return states


def delete_features(automation, names, dry_run=False, allow_cascade=False, delete_absorbed=True, checkpoint=True,
                    document_path=None, colour_rules='changed'):
    started = time.perf_counter()
    check_names(names)
    from .colour_rules import COLOUR_MODES
    if colour_rules not in COLOUR_MODES:
        raise ProgramError('INVALID_ARGUMENT', 'colour_rules is ' + ', '.join(COLOUR_MODES))
    if document_path is not None:
        if not isinstance(document_path, str):
            raise ProgramError('INVALID_PATH', 'document_path must be an absolute path of a part')
        from .shape_observation import activate_target
        activate_target(automation, document_path)
    doc, error = automation.get_active_doc()
    if error:
        raise ProgramError('NO_ACTIVE_DOCUMENT', (error.get('message') if isinstance(error, dict) else None) or
                           'No active document')
    if int(com_get(doc, 'GetType', default=0) or 0) != 1:
        raise ProgramError('PART_REQUIRED', 'delete_features works on part documents (.SLDPRT)')
    with read_scope(automation):
        plan = plan_deletion(automation, doc, names, bool(delete_absorbed))
        before_names = all_names(automation, doc)
        before_bodies = body_names(automation, doc)
        before_states = body_states(automation, doc) if not dry_run else None
        before_problems = {item['feature'] for item in whats_wrong(automation, doc)}
    report = public_plan(plan)
    report['planning_ms'] = round((time.perf_counter() - started) * 1000)
    refused = bool(plan['would_break']) and not allow_cascade
    if dry_run:
        report.update(dry_run=True, would_refuse=refused)
        return report
    if refused:
        dependents = [item['feature'] for item in plan['would_break']]
        raise ProgramError('DELETE_CASCADE_REFUSED',
                           f"{len(dependents)} other feature(s) depend on these and would stay broken: "
                           + ', '.join(dependents[:8]) + ('...' if len(dependents) > 8 else '')
                           + '. Add them to names to delete them too, or pass allow_cascade=true to keep them '
                             'broken; nothing was changed',
                           dependent_names=dependents[:MAX_NAMES - len(names)], **report)
    record = None
    if checkpoint:
        from .checkpoints import make_checkpoint
        try:
            record = make_checkpoint(automation, label='before delete_features ' + ', '.join(names[:3])
                                     + ('...' if len(names) > 3 else ''))
        except ProgramError as exc:
            raise ProgramError('CHECKPOINT_FAILED', 'No checkpoint, nothing was deleted: ' + str(exc)
                               + ' (checkpoint=false deletes without one)', **(exc.details or {})) from exc
    mark = time.perf_counter()
    doc = automation.app.ActiveDoc
    # Two passes: a sketch selected together with the feature that absorbed it survives the
    # deletion as a sketch of its own (SW2026), so the features go first and their sketches,
    # now at the top of the tree, second. The rebuild after a deletion that leaves dependents
    # broken must not open What's Wrong (A3), also when this runs outside a server call.
    from .rebuild_dialogs import rebuild_dialogs_suppressed
    position = {name: index for index, name in enumerate(before_names)}
    leaves_first = sorted(plan['features'], key=lambda name: position.get(name, -1), reverse=True)
    first = [name for name in leaves_first if name not in plan['subs']]
    second = [name for name in leaves_first if name in plan['subs']]
    # Every deletion rebuilds the tree below it (20 s each on the 1490-feature car body): with the
    # rollback bar before the first of them nothing rebuilds until the bar returns to the end.
    earliest = leaves_first[-1] if leaves_first else None
    manager = native(com_get(doc, 'FeatureManager', default=None), 'IFeatureManager')
    rolled = False
    timings = {}
    with rebuild_dialogs_suppressed(automation):
        if earliest is not None and manager is not None and not tree_rolled_back(automation, doc):
            try:
                rolled = bool(manager.EditRollback(SW_ROLLBACK_BEFORE, earliest))
            except Exception as exc:
                logger.info('Rollback before %s failed, deleting without it: %s', earliest, exc)
        try:
            deleted_ok = select_and_delete(automation, doc, first, required=True)
            if second:
                deleted_ok = select_and_delete(automation, doc, second, required=False) and deleted_ok
        finally:
            if rolled:
                timings['delete'] = round((time.perf_counter() - mark) * 1000)
                forward = time.perf_counter()
                try:
                    restored_bar = bool(manager.EditRollback(SW_ROLLBACK_END, ''))
                except Exception as exc:
                    logger.warning('The rollback bar did not go back to the end: %s', exc)
                    restored_bar = False
                timings['roll_forward'] = round((time.perf_counter() - forward) * 1000)
    delete_ms = round((time.perf_counter() - mark) * 1000)
    checkpoint_id = record['checkpoint_id'] if record else None
    with read_scope(automation):
        after_names = set(all_names(automation, doc))
    planned = set(plan['features'])
    # A folder goes with its end tag (6.46.0rc55: the tag read as an unexpected loss and the part was put back).
    expected = planned | {item['end_tag'] for item in (plan.get('folders') or {}).values() if item.get('end_tag')}
    lost = list(dict.fromkeys(name for name in before_names if name not in after_names))
    unexpected = [name for name in lost if name not in expected]
    remaining = [name for name in plan['features'] if name in after_names]
    if unexpected or remaining:
        # All or nothing: a partial deletion is undone as well.
        restored = restore_after(automation, checkpoint_id) if lost else None
        code = 'DELETE_UNEXPECTED_LOSS' if unexpected else 'DELETE_FAILED'
        text = ('SolidWorks deleted more than planned: ' + ', '.join(unexpected[:8]) if unexpected else
                'SolidWorks did not delete ' + ', '.join(remaining[:8]) + f' (DeleteSelection2 answered {deleted_ok})')
        if not lost:
            text += '; nothing was deleted'
        elif restored:
            text += '; the part was restored from checkpoint ' + checkpoint_id
        else:
            text += '; the part could not be restored' if checkpoint_id else '; there was no checkpoint to restore'
        raise ProgramError(code, text, unexpected_loss=unexpected, not_deleted=remaining, document_restored=restored,
                           checkpoint_id=checkpoint_id)
    health = feature_health(automation, doc, bodies_before=before_bodies)
    # R6: new are the problems the deletion brought, against those read for the plan (not the last report).
    for key, source in (('new_errors', 'errors'), ('new_warnings', 'warnings')):
        brought = [item for item in health.get(source) or [] if item.get('feature') not in before_problems]
        if brought:
            health[key] = brought
        else:
            health.pop(key, None)
    health['new_count'] = len(health.get('new_errors') or []) + len(health.get('new_warnings') or [])
    health['healthy'] = not health['error_count'] and not health['missing_refs'] and not health.get('new_warnings')
    health.pop('first_report', None)
    forecast = {item['feature'] for item in plan['would_break']}
    broken = [item['feature'] for item in health['errors'] if item['feature'] not in before_problems]
    if rolled and not restored_bar:
        # P5: said in the answer, not only in the log: the tree below the bar is not rebuilt.
        report['rollback_restored'] = False
    report.update(
        deleted=[name for name in before_names if name in planned],
        broken=limited(broken), broken_count=len(broken),
        unexpected_breaks=[name for name in broken if name not in forecast],
        bodies_removed=health['bodies'].get('removed', []), bodies_added=health['bodies'].get('added', []),
        health=summary(health), document_dirty=True,
        timings_ms={'planning': report.pop('planning_ms'), 'delete': timings.get('delete', delete_ms),
                    **({'roll_forward': timings['roll_forward']} if 'roll_forward' in timings else {}),
                    'total': round((time.perf_counter() - started) * 1000)})
    if record:
        report['checkpoint'] = {key: record[key] for key in ('checkpoint_id', 'method', 'elapsed_ms')}
        report['undo'] = restore_action(checkpoint_id)
    # D6: faces the deletion rebuilt get the colours of the rules the part keeps. Only those
    # of the bodies the deletion changed (every face of the part took 60-120 s on the car body), or later (defer).
    from .colour_rules import apply_kept, defer, read_rules
    from .shape_parametric import read_record
    try:
        program = read_record(doc)
    except Exception:
        program = None
    colours = None
    mark = time.perf_counter()
    if colour_rules == 'defer':
        if read_rules(doc):
            defer(str(automation._get_doc_path(doc) or automation._get_doc_title(doc)), 'delete_features')
            colours = {'deferred': True, 'apply': 'save_document or apply_colour_rules paints the kept rules'}
    else:
        bodies = None
        if colour_rules == 'changed':
            with read_scope(automation):
                after_states = body_states(automation, doc)
            # P2 p. 4: also the bodies under the outline of an inside_outline rule a changed or removed body reaches.
            from ..colour_rules import changed_bodies
            try:
                kept = read_rules(doc)
            except Exception:
                kept = []       # apply_kept reports unreadable rules itself
            bodies = sorted(changed_bodies(before_states, after_states, kept))
        if bodies is None or bodies:
            colours = apply_kept(automation, doc, program, reason='delete_features', bodies=bodies)
    report['timings_ms']['colour_rules'] = round((time.perf_counter() - mark) * 1000)
    report['timings_ms']['total'] = round((time.perf_counter() - started) * 1000)
    if colours:
        report['colour_rules'] = colours
    return report


class FeatureGraphOperations:
    """delete_features (expert tool)."""

    def delete_features(self, names, dry_run=False, allow_cascade=False, delete_absorbed=True, checkpoint=True,
                        document_path=None, colour_rules='changed'):
        try:
            data = delete_features(self, names, bool(dry_run), bool(allow_cascade), bool(delete_absorbed),
                                   bool(checkpoint), document_path, colour_rules)
        except ProgramError as exc:
            details = dict(exc.details or {})
            restored = details.pop('document_restored', None)
            actions = None
            if exc.code == 'DELETE_CASCADE_REFUSED':
                from ..error_actions import expert
                dependents = details.pop('dependent_names', [])
                actions = [expert('delete_features', 'Deletes the dependents as well (each is named)',
                                  names=list(names) + dependents),
                           expert('delete_features', 'Deletes only these; the dependents stay, with errors',
                                  names=list(names), allow_cascade=True)]
            return self._error(exc.code, str(exc), details=details or None, document_restored=restored,
                               recommended_actions=actions,
                               fix='code' if exc.code in {'DELETE_CASCADE_REFUSED', 'FEATURE_NOT_FOUND',
                                                          'FOLDER_END_TAG'} else None)
        folders = '; '.join(f"folder {item['folder']} goes with its end tag, its {len(item['members_kept'])} "
                            f"feature(s) stay" for item in data.get('folders') or [])
        if data.get('dry_run'):
            text = (f"Dry run: deleting {', '.join(names[:4])} takes {len(data['absorbed'])} sketch(es) along and "
                    f"leaves {data['would_break_count']} dependent feature(s) broken"
                    + (' (refused without allow_cascade=true)' if data['would_refuse'] else '')
                    + (f"; {folders}" if folders else ''))
        else:
            from .feature_health import describe_new
            novel = describe_new(data.get('health') or {})
            text = (f"Deleted {len(data['deleted'])} feature(s)" + (f" ({folders})" if folders else '') +
                    f"; {data['broken_count']} other feature(s) now have "
                    f"errors" + (f"; {novel}" if novel else '') +
                    "; not saved (save_document keeps it, restore_checkpoint undoes it)")
        return self._result(True, text, data=data)
