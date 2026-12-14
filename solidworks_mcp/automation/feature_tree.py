"""Tree commands of expert_tools: suppress_features, set_sketch_plane,
group_features, reorder_feature and rollback_to.

Each runs the execute_python helper of the same work (build_helpers: suppress, set_sketch_plane, group_features,
reorder_feature, rollback_to) after a checkpoint and answers like delete_features (R6): the bodies compared before and
after (body_guard: volume within 1e-5, faces, box), what the server sees changed (changes), the health of the tree
with the problems the command brought named (new_errors, new_warnings), and the call that undoes it.

set_sketch_plane keeps the geometry by default: when a body changed (the car body agent fixed a sketch whose plane was
gone and judged the result by a volume noise of 2 mm3 in 766 000) the sketch goes back onto its previous plane, or
the part back to the checkpoint, and the answer is GEOMETRY_CHANGED with the differences. group_features never
changes the geometry: a move into the folder that does is undone the same way. Measured on SW2026 SP2.1 (13.12.2026,
probes p3-p5 and p8 in %TEMP%\\sw-mcp-f4f7\\probes): see build_helpers, F7.
"""

from __future__ import annotations

import time

from ..shape_program import ProgramError
from . import body_guard
from .com_utils import com_get, read_scope

MAX_NAMES = 200
STATES = {'suppressed': True, 'unsuppressed': False, True: True, False: False}
WHERE = ('before', 'after', 'folder', 'top', 'end')
UNSAVED_NOTE = 'not saved (save_document keeps it, restore_checkpoint undoes it)'


def check_names(names, what='names'):
    if not isinstance(names, list) or not names or len(names) > MAX_NAMES:
        raise ProgramError('INVALID_ARGUMENT', f'{what} is a list of 1 to {MAX_NAMES} feature names')
    if not all(isinstance(name, str) and name for name in names):
        raise ProgramError('INVALID_ARGUMENT', f'every entry of {what} is the non-empty name of a feature')
    if len(set(names)) != len(names):
        raise ProgramError('INVALID_ARGUMENT', f'{what} repeat: ' + ', '.join(sorted({n for n in names
                                                                                     if names.count(n) > 1})))


def check_name(value, what):
    if not isinstance(value, str) or not value:
        raise ProgramError('INVALID_ARGUMENT', f'{what} is the name of a feature')


def active_part(automation, document_path, command):
    """The part the command works on: document_path activated or opened, else the active document."""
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
        raise ProgramError('PART_REQUIRED', f'{command} works on part documents (.SLDPRT)')
    return doc


def _server():
    from .. import server
    return server


def restore_action(checkpoint_id, why):
    from ..error_actions import expert
    return expert('restore_checkpoint', why, checkpoint_id=checkpoint_id, discard_unsaved=True)


def _states(automation, doc):
    with read_scope(automation):
        return body_guard.read_states(automation, doc)


def _put_back(automation, record):
    """The part back from the checkpoint of the command: True when it worked."""
    if not record:
        return False
    from .feature_graph import restore_after
    return restore_after(automation, record['checkpoint_id'])


def run(automation, command, document_path, checkpoint, action, label, keep_geometry=False, revert=None, undo=None):
    """One tree command: the part, the problems before, a checkpoint, the helper (action(doc) -> its answer), the
    bodies compared; with keep_geometry a change of a body is undone (revert(doc, data) first, else the checkpoint)
    and refused with GEOMETRY_CHANGED. undo: the call that undoes the command (default restore_checkpoint). Returns
    the data of the answer (ok, reason, ... changes, health, bodies, checkpoint, undo, timings_ms)."""
    started = time.perf_counter()
    doc = active_part(automation, document_path, command)
    from .feature_health import feature_health, seed_problems, summary
    seed_problems(automation, doc)
    server = _server()
    tree_before = server._tree_state()
    states_before = _states(automation, doc)
    record = None
    if checkpoint:
        from .checkpoints import make_checkpoint
        try:
            record = make_checkpoint(automation, label=label[:120])
        except ProgramError as exc:
            raise ProgramError('CHECKPOINT_FAILED', 'No checkpoint, nothing was changed: ' + str(exc) +
                               ' (checkpoint=false works without one)', **(exc.details or {})) from exc
        doc = automation.app.ActiveDoc
    mark = time.perf_counter()
    from .rebuild_dialogs import rebuild_dialogs_suppressed
    try:
        with rebuild_dialogs_suppressed(automation):
            data = dict(action(doc) or {})
    except (ProgramError, ValueError):
        raise
    except Exception as exc:
        # The part may have changed before the failure: the answer keeps the way back.
        details = {'exception_type': type(exc).__name__}
        if record:
            details.update(checkpoint_id=record['checkpoint_id'],
                           undo=restore_action(record['checkpoint_id'], 'Puts the part back as it was before '
                                               + command))
        raise ProgramError('TREE_COMMAND_FAILED', f'{command} failed: {exc}'[:400], **details) from exc
    timings = {'command': round((time.perf_counter() - mark) * 1000)}
    states_after = _states(automation, doc)
    comparison = body_guard.compare(states_before, states_after)
    data.pop('bodies', None)
    if body_guard.brief(comparison):
        data['bodies'] = body_guard.brief(comparison)
    if keep_geometry and data.get('part_changed') and not body_guard.same_geometry(comparison):
        data.update(ok=False, reason='GEOMETRY_CHANGED', geometry_changed=body_guard.brief(comparison))
        reverted = None
        if revert is not None:
            try:
                reverted = revert(doc, data)
            except Exception as exc:
                data['revert_error'] = str(exc)[:200]
            if reverted:
                states_now = _states(automation, doc)
                if body_guard.same_geometry(body_guard.compare(states_before, states_now)):
                    data.update(reverted=reverted, part_changed=False)
                    from .build_helpers import restore_body_names
                    restore_body_names(states_before, states_now, doc=doc)
                else:
                    reverted = None
        if not reverted:
            restored = _put_back(automation, record)
            data.update(document_restored=restored, part_changed=not restored)
            doc = automation.app.ActiveDoc
    tree_after = server._tree_state()
    changes = server._tree_changes(tree_before, tree_after)
    if changes:
        data['changes'] = changes
    mark = time.perf_counter()
    try:
        health = feature_health(automation, doc)
        health.pop('first_report', None)
        data['health'] = summary(health)
    except Exception as exc:
        data['health'] = {'unavailable': str(exc)[:200]}
    timings['health'] = round((time.perf_counter() - mark) * 1000)
    if record:
        data['checkpoint'] = {key: record[key] for key in ('checkpoint_id', 'method', 'elapsed_ms')}
    if data.get('part_changed'):
        if undo is not None:
            data['undo'] = undo
        elif record:
            data['undo'] = restore_action(record['checkpoint_id'], 'Puts the part back as it was before ' + command)
    timings['total'] = round((time.perf_counter() - started) * 1000)
    data['timings_ms'] = timings
    return data


def describe(data, text):
    """The message of an answer: what was done, the new problems, the save note."""
    from .feature_health import describe_new
    novel = describe_new(data.get('health') or {})
    parts = [text] + ([novel] if novel else [])
    if data.get('part_changed'):
        parts.append(UNSAVED_NOTE)
    return '; '.join(parts)


class FeatureTreeOperations:
    """suppress_features, set_sketch_plane, group_features, reorder_feature, rollback_to (expert tools)."""

    def _tree_answer(self, data, text):
        if data.get('ok'):
            return self._result(True, describe(data, text), data=data)
        reason = data.get('reason') or 'TREE_COMMAND_FAILED'
        hint = data.get('hint')
        message = describe(data, text + (f': {hint}' if hint else ''))
        actions = [data['undo']] if data.get('undo') else None
        # The error envelope says whether the part was put back from the checkpoint, as delete_features does (through
        # MCP on 6.46.0rc19 it read null for GEOMETRY_CHANGED while data had true).
        return self._error(reason, message, data=data, recommended_actions=actions,
                           document_restored=data.get('document_restored'),
                           fix='code' if reason in {'FEATURE_NOT_FOUND', 'NOT_A_FOLDER', 'NAME_TAKEN'} else None)

    def _tree_command(self, command, call):
        try:
            return call()
        except ProgramError as exc:
            details = dict(exc.details or {})
            return self._error(exc.code, str(exc), details=details or None,
                               recommended_actions=[details['undo']] if details.get('undo') else None,
                               fix='code' if exc.code in {'INVALID_ARGUMENT', 'FEATURE_NOT_FOUND'} else None)
        except ValueError as exc:
            return self._error('INVALID_ARGUMENT', f'{command}: {exc}', fix='code')

    def suppress_features(self, names, state='suppressed', dependents=False, checkpoint=True, document_path=None):
        def call():
            check_names(names)
            if state not in STATES:
                raise ProgramError('INVALID_ARGUMENT', "state is 'suppressed' or 'unsuppressed'")
            wanted = STATES[state]
            from .build_helpers import suppress

            def action(doc):
                return suppress(list(names), state=wanted, doc=doc, dependents=bool(dependents))
            data = run(self, 'suppress_features', document_path, checkpoint, action,
                       f"before suppress_features {'' if wanted else 'un'}suppress " + ', '.join(names[:3]))
            verb = 'Suppressed' if wanted else 'Unsuppressed'
            # 6.46.0rc55: what a folder holds is named apart from dependents (in_folders); counted as the folder does.
            held = data.get('folder_features') or []
            text = (f"{verb} {len(data.get('changed') or [])} feature(s)" +
                    (f" with the {len(held)} feature(s) of the folder(s)" if held else '') +
                    (f" and {len(data['also_changed'])} dependent(s)" if data.get('also_changed') else '') +
                    (f"; {len(data['unchanged'])} already {data['state']}" if data.get('unchanged') else ''))
            if data.get('not_found'):
                data.setdefault('reason', 'FEATURE_NOT_FOUND')
                text += '; not found: ' + ', '.join(data['not_found'][:8])
            elif data.get('failed'):
                data.setdefault('reason', 'NOT_CHANGED')
                text += '; SolidWorks did not change ' + ', '.join(data['failed'][:8])
            return self._tree_answer(data, text)
        return self._tree_command('suppress_features', call)

    def set_sketch_plane(self, sketch, plane, keep_geometry=True, checkpoint=True, document_path=None):
        def call():
            check_name(sketch, 'sketch')
            check_name(plane, 'plane')
            from .build_helpers import set_sketch_plane as change

            def action(doc):
                return change(sketch, plane, doc=doc)

            def revert(doc, data):
                previous = data.get('previous') or []
                if len(previous) != 1 or previous[0] == data.get('plane'):
                    return None
                back = change(sketch, previous[0], doc=doc)
                return f'the sketch is on {previous[0]} again' if back.get('changed') else None
            data = run(self, 'set_sketch_plane', document_path, checkpoint, action,
                       f'before set_sketch_plane {sketch} onto {plane}', keep_geometry=bool(keep_geometry),
                       revert=revert)
            if data.get('reason') == 'GEOMETRY_CHANGED':
                undone = data.get('reverted') or ('the part was restored from the checkpoint'
                                                  if data.get('document_restored') else 'it could not be undone')
                data['hint'] = (f"the bodies changed ({undone}); keep_geometry=false moves the sketch and keeps the "
                                f"change")
                text = f'{sketch} onto {plane} changes the geometry'
            elif data.get('ok'):
                text = f"{sketch} is on {data.get('plane') or plane}" + (
                    f" (was {', '.join(data['previous'])})" if data.get('previous') else '')
            else:
                data.setdefault('reason', 'NOT_CHANGED')
                text = f'{sketch} could not be put onto {plane}'
                if data.get('error_code'):
                    text += f" (error {data.get('code_name') or data['error_code']})"
            return self._tree_answer(data, text)
        return self._tree_command('set_sketch_plane', call)

    def group_features(self, names, folder, checkpoint=True, document_path=None):
        def call():
            check_names(names)
            check_name(folder, 'folder')
            from .build_helpers import group_features as group

            def action(doc):
                return group(list(names), folder, doc=doc)
            data = run(self, 'group_features', document_path, checkpoint, action,
                       f'before group_features {folder}', keep_geometry=True)
            if data.get('reason') == 'GEOMETRY_CHANGED':
                data['hint'] = ('moving the features into the folder changed the bodies (the part was ' +
                                ('restored from the checkpoint' if data.get('document_restored') else
                                 'not restored: there was no checkpoint') + '); group features that follow one '
                                'another, or reorder_feature them first')
                text = f'Grouping into {folder} changes the geometry'
            else:
                text = (f"{'Made' if data.get('created') else 'Filled'} folder {data.get('folder') or folder} with "
                        f"{len(data.get('members') or [])} feature(s)" +
                        (f", {len(data['moved'])} moved into it" if data.get('moved') else ''))
            return self._tree_answer(data, text)
        return self._tree_command('group_features', call)

    def reorder_feature(self, name, target=None, where='after', keep_geometry=False, checkpoint=True,
                        document_path=None):
        def call():
            check_name(name, 'name')
            if where not in WHERE:
                raise ProgramError('INVALID_ARGUMENT', 'where is ' + ', '.join(WHERE))
            if where in ('before', 'after', 'folder'):
                check_name(target, 'target')
            from .build_helpers import reorder_feature as move

            def action(doc):
                return move(name, target, where, doc=doc)
            data = run(self, 'reorder_feature', document_path, checkpoint, action,
                       f'before reorder_feature {name}', keep_geometry=bool(keep_geometry))
            place = {'before': f'before {target}', 'after': f'after {target}', 'folder': f'into folder {target}',
                     'top': 'to the top of the tree', 'end': 'to the end of the tree'}[where]
            if data.get('reason') == 'GEOMETRY_CHANGED':
                data['hint'] = ('the bodies changed (' + ('the part was restored from the checkpoint'
                                                          if data.get('document_restored') else 'not restored') +
                                '); keep_geometry=false keeps a move that changes the geometry')
                text = f'Moving {name} {place} changes the geometry'
            elif data.get('ok'):
                text = f'Moved {name} {place}' + ('; the bodies changed' if data.get('bodies') else '')
            else:
                text = f'{name} was not moved {place}'
            return self._tree_answer(data, text)
        return self._tree_command('reorder_feature', call)

    def rollback_to(self, feature='end', checkpoint=True, document_path=None):
        def call():
            check_name(feature, 'feature')
            from .build_helpers import rollback_to as roll

            def action(doc):
                answer = roll(None if feature == 'end' else feature, doc=doc)
                answer['part_changed'] = bool(answer.get('ok'))
                return answer
            from ..error_actions import expert
            back = expert('rollback_to', 'Moves the rollback bar back to the end', feature='end')
            data = run(self, 'rollback_to', document_path, checkpoint, action, f'before rollback_to {feature}',
                       undo=None if feature == 'end' else back)
            if data.get('ok') and feature != 'end':
                data['note'] = ('features made now go in at the bar; rollback_to("end") rebuilds the rest of the '
                                'tree')
            text = (f"The rollback bar is {data.get('at')}" if data.get('ok') else
                    f'The rollback bar could not move before {feature}')
            return self._tree_answer(data, text)
        return self._tree_command('rollback_to', call)
