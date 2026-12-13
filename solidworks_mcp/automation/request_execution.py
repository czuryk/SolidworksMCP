"""Document-bound idempotency at the public MCP mutation boundary."""

import copy
import hashlib
import os
import time
from pathlib import Path

from .com_utils import com_get, read_scope
from .request_journal import RequestConflict, RequestJournal, digest
from .shape_observation import (canonical_path, geometry_state, document_revision,
                                activate_target)
from ..shape_program import ProgramError
from .shape_parametric import read_record
from .sta_executor import failure


def request_spec(name, arguments):
    args = copy.deepcopy(arguments)
    key = args.pop('idempotency_key', None)
    if name == 'export_model' and key is not None:
        raise RequestConflict('INVALID_ARGUMENT','export_model protects a new directory; native-only receipt replay is not valid for external files')
    shape = name == 'execute_model_code' and args.get('mode', 'analyze') in {'create','edit','revert'}
    if name == 'execute_cad_plan':
        key = key or args.get('plan_id')
    if key is not None and (not isinstance(key, str) or not key.strip() or len(key) > 256):
        raise RequestConflict('INVALID_ARGUMENT', 'idempotency_key must contain 1–256 characters')
    if key is None and not shape:
        return None
    creating = shape and args.get('mode') == 'create'
    target = args.get('output_path') if creating else args.get('document_path')
    if not target or not Path(target).is_absolute():
        raise RequestConflict('DOCUMENT_TARGET_REQUIRED', 'Idempotent mutations require an absolute document_path (output_path for create)')
    if not creating and not args.get('expected_revision'):
        raise RequestConflict('REVISION_REQUIRED', 'Idempotent mutations require expected_revision from get_model_context')
    document = canonical_path(target)
    args['output_path' if creating else 'document_path'] = document
    # Observation is a response preference. It must not change mutation identity.
    args.pop('observe', None)
    request = {'tool':name, 'arguments':args, 'document':document}
    # document identifies the target in keys and receipts; target is the spelling a document is opened under.
    return {'key':key or 'auto:'+digest(request), 'request':request,
            'document':document, 'target':os.path.abspath(target), 'creating':creating}


def create_left_nothing(prior, spec):
    """A finished create whose output file does not exist: its repeat is a new attempt, not a duplicate write.

    Either it failed before saving, or the part it saved has been deleted since.
    """
    return spec['creating'] and prior['status'] != 'RUNNING' and not Path(spec['document']).exists()


def outcome_undone(prior, current):
    """The document is back at the exact saved state a completed request started from.

    That is what mode="revert" leaves behind. The effect of the request is gone, so the
    same request is a new one: replaying its receipt would refuse a legitimate edit.
    """
    return (prior['status'] == 'COMPLETED' and current is not None and prior.get('before') is not None
            and current == prior['before'] and current != prior.get('after'))


def native_state(automation, target):
    """Revision and saved-state fingerprint of the target, opened under the spelling the caller used.

    Opening it under the normalised lower-case path would make SolidWorks report
    the document under that spelling for the rest of the session.
    """
    try:
        activate_target(automation, target)
    except ProgramError as exc:
        raise RequestConflict(exc.code, str(exc)) from exc
    doc, error = automation.get_active_doc()
    if error:
        raise RequestConflict('NO_ACTIVE_DOCUMENT', error.get('message','No active document'))
    if canonical_path(automation._get_doc_path(doc)) != canonical_path(target):
        raise RequestConflict('DOCUMENT_MISMATCH', 'The active document is not the requested target')
    kind = int(com_get(doc, 'GetType'))
    if kind == 2:
        # An assembly program is a durable mutation as well.
        from .assembly_reading import active_configuration, assembly_revision
        path = Path(target)
        with read_scope(automation):
            revision = assembly_revision(automation, doc)
            dirty = bool(com_get(doc, 'GetSaveFlag'))
            configuration = active_configuration(doc)
        if dirty:
            raise RequestConflict('DOCUMENT_DIRTY', 'Save the assembly before an idempotent mutation')
        return revision, {'document': canonical_path(target), 'configuration': configuration, 'model_id': None,
                          'saved_file_sha256': hashlib.sha256(path.read_bytes()).hexdigest()}
    if kind != 1:
        raise RequestConflict('PART_REQUIRED', 'Durable mutation receipts currently support saved native parts')
    path = Path(target)
    if not path.is_file():
        raise RequestConflict('DOCUMENT_UNSAVED', 'Durable mutation receipts require a saved part')
    # One command scope: outside it every COM read of a large part costs 0.1-0.4 s.
    with read_scope(automation):
        record = read_record(doc)
        state = geometry_state(doc)
        revision = document_revision(doc, record)
        dirty = bool(com_get(doc, 'GetSaveFlag'))
    # Persisted bytes + clean native state survive SW/MCP restart. A dirty part
    # cannot prove that the saved bytes represent its live geometry.
    fingerprint = None if dirty else {
        'document':canonical_path(target), 'configuration':state['configuration'],
        'model_id':record.get('model_id') if record else None,
        'saved_file_sha256':hashlib.sha256(path.read_bytes()).hexdigest()}
    return revision, fingerprint


def unsaved_changes(automation, target):
    """Why the active target is dirty: (reason, facts). COM reads in one command scope.

    UNSAVED_DISPLAY_CHANGES: the program, its parameters, the feature inventory and every solid
    are those of the saved state the revision describes; only view, display or appearance can
    differ, and saving keeps them. FEATURE_INVENTORY_CHANGED: features were added, removed or
    changed type by hand. NO_PROGRAM_RECORD: a part without a shape program.
    """
    from .shape_edit_compatibility import edit_compatibility
    doc, _ = automation.get_active_doc()
    with read_scope(automation):
        record = read_record(doc)
        if not record:
            return 'NO_PROGRAM_RECORD', {}
        inventory = edit_compatibility(automation, doc, record, True)
    if inventory.get('status') != 'INVENTORY_MATCH':
        return 'FEATURE_INVENTORY_CHANGED', {key: inventory[key] for key in ('status', 'added', 'removed', 'type_changes')
                                             if inventory.get(key)}
    return 'UNSAVED_DISPLAY_CHANGES', {'inventory': 'INVENTORY_MATCH'}


def dirty_actions(document):
    """Save keeps the changes; the revision of the saved state is read again afterwards."""
    from ..error_actions import action, expert
    return [expert('save_document', 'Keeps the unsaved changes in the part', filepath=document),
            action('get_model_context', 'Read data.revision of the saved part and repeat the call with it')]


def execute_request(automation, name, arguments, callback, journal=None):
    receipt = None
    result = None
    started = time.perf_counter()
    try:
        spec = request_spec(name, arguments)
        if spec is None:
            return callback()
        # A receipt miss/replay may need native reads. Check UI before those reads.
        blocked = automation.ui_preflight(name, arguments, mutating=True) if automation else None
        if blocked:
            return blocked
        journal = journal or RequestJournal()
        prior = journal.lookup(spec['key'], spec['request'])
        retried = state = None
        if prior and create_left_nothing(prior, spec):
            retried, prior = prior, None
        if prior:
            if prior['status'] == 'RUNNING':
                return journal.replay(prior, None)
            state = native_state(automation, spec['target'])
            if not outcome_undone(prior, state[1]):
                result = journal.replay(prior, state[1])
                return result
            retried, prior = prior, None
        auto_saved = None
        if spec['creating']:
            if Path(spec['document']).exists():
                raise RequestConflict('OUTPUT_EXISTS', 'Create requires a new path without a previous matching receipt')
            before = None
        else:
            revision, before = state or native_state(automation, spec['target'])
            if revision != arguments.get('expected_revision'):
                # One diagnosis: the revision and whether the document is also unsaved.
                message = 'The requested starting revision changed'
                details = {'current_revision': revision, 'document_dirty': before is None}
                if before is None:
                    # The revision describes the program, parameters, features and solids: when it moved
                    # while the part is unsaved, the unsaved changes are more than view or display.
                    message += '; the document also has unsaved changes'
                    reason, facts = unsaved_changes(automation, spec['target'])
                    details['reason'] = ('FEATURE_INVENTORY_CHANGED' if reason == 'FEATURE_INVENTORY_CHANGED'
                                         else 'UNSAVED_MODEL_CHANGES')
                    details.update({key: value for key, value in facts.items() if key != 'inventory'})
                raise RequestConflict('STALE_REVISION', message, **details)
            if before is None:
                reason, facts = unsaved_changes(automation, spec['target'])
                if reason == 'UNSAVED_DISPLAY_CHANGES' and name == 'execute_model_code':
                    # Program, parameters, features and solids are unchanged: only the view or the
                    # display differs. The mutation saves the part anyway; save first and say so.
                    saved = automation.save_document(spec['target'])
                    revision, before = native_state(automation, spec['target'])
                    if not saved.get('success') or before is None or revision != arguments.get('expected_revision'):
                        raise RequestConflict('DOCUMENT_DIRTY', 'Unsaved display changes could not be saved before '
                                              'the mutation', reason=reason, save=saved.get('message'),
                                              recommended_actions=dirty_actions(spec['target']))
                    auto_saved = {'reason': reason, **facts, 'revision_unchanged': True}
                else:
                    raise RequestConflict('DOCUMENT_DIRTY', 'Save native manual changes before an idempotent mutation: '
                                          + {'FEATURE_INVENTORY_CHANGED': 'features were changed by hand',
                                             'NO_PROGRAM_RECORD': 'the part has no shape program'}.get(reason, reason),
                                          reason=reason, **facts, recommended_actions=dirty_actions(spec['target']))
        receipt = journal.begin(spec['key'], spec['request'], spec['document'], before, previous=retried)
        receipt_sec = time.perf_counter() - started
        result = callback()
        if (result.get('data') or {}).get('native_outcome_unknown'):
            return result
        started = time.perf_counter()
        try:
            _, after = native_state(automation, spec['target'])
        except Exception:
            after = None
        if auto_saved is not None and isinstance(result.get('data'), dict):
            result['data']['auto_saved'] = auto_saved
        payload = result.get('data') or {}
        details = (payload.get('error') or {}).get('details') or {}
        mutation_started = payload.get('native_mutation_started', details.get('native_mutation_started'))
        source_preserved = (before == after) if before is not None and after is not None else None
        journal.finish(receipt, result, after)
        timings = (result.get('data') or {}).get('timings_ms')
        if isinstance(timings, dict):
            # Document-bound receipts hash the saved file before and after the callback.
            spent = round((receipt_sec + time.perf_counter() - started) * 1000)
            timings['receipt'] = spent
            timings['total'] = timings.get('total', 0) + spent
        result.setdefault('data', {})['request_receipt'] = {
            'key':spec['key'], 'replayed':False,
            # cad_executed is retained as the legacy callback-entry flag.
            'cad_executed':True, 'callback_invoked':True,
            'native_mutation_started':mutation_started, 'source_preserved':source_preserved,
            'status':'COMPLETED' if result.get('success') else 'FAILED',
            'post_state_verified':after is not None,
            **({'attempt':receipt['attempt']} if receipt.get('attempt') else {})}
        return result
    except RequestConflict as exc:
        return failure(exc.code, str(exc), **exc.details)
    except Exception as exc:
        # If execution has begun, never turn a journal write failure into a
        # safe-to-retry ordinary error. The RUNNING receipt remains durable.
        return failure('REQUEST_OUTCOME_UNKNOWN' if receipt else 'REQUEST_JOURNAL_FAILED',
                       str(exc), original_result=result,
                       request_key=receipt['key'] if receipt else None,
                       retry_allowed=False)
