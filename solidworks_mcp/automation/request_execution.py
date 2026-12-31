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


# Argument files whose text decides the result. Their content hash joins
# the request identity: the same path with another text is another request (a create from an edited code_path was
# answered from the receipt of the old program, replayed: true, and nothing was built).
CONTENT_ARGUMENTS = {'code_path': 'code_sha256', 'script_path': 'script_sha256'}


def file_text_sha256(path):
    """SHA-256 of a program or script file as the server reads it (UTF-8, LF line ends), the same value as
    source_sha256 of the answer; None when the file cannot be read (the call itself then names the problem)."""
    try:
        candidate = Path(path)
        if not candidate.is_absolute() or not candidate.is_file() or candidate.stat().st_size > 4 * 1024 * 1024:
            return None
        text = candidate.read_bytes().decode('utf-8-sig')
    except (OSError, TypeError, ValueError):
        return None
    return hashlib.sha256(text.replace('\r\n', '\n').replace('\r', '\n').encode('utf-8')).hexdigest()


def content_hashes(args):
    """{code_sha256: ..., script_sha256: ...} of the argument files that exist."""
    found = {}
    for argument, field in CONTENT_ARGUMENTS.items():
        value = args.get(argument)
        if isinstance(value, str) and value:
            checksum = file_text_sha256(value)
            if checksum:
                found[field] = checksum
    return found


def request_spec(name, arguments):
    args = copy.deepcopy(arguments)
    key = args.pop('idempotency_key', None)
    # H-05: the text of code_path and script_path is part of the request, not only their path.
    args.update(content_hashes(args))
    if name == 'execute_model_code':
        # And so are the files its programs name (model.include, part_from_program).
        from ..program_include import request_files
        args.update(request_files(args))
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


def may_run_again(prior, current):
    """The repeat of a failed request that is a new attempt: the document is where that attempt found it, and it was
    stopped by cancel_operation or refused before SolidWorks changed anything. Such a reason may lie outside the document
    and be gone by now (28.12.2026: the document in the way was closed as the refusal asked, and the same edit answered
    with the old refusal). A failure of the native work itself stays: its repeat takes a new idempotency_key.
    """
    if prior['status'] != 'FAILED' or current is None or current != (prior.get('before') or prior.get('after')):
        return False
    error = ((prior.get('result') or {}).get('data') or {}).get('error') or {}
    details = error.get('details') or {}
    return error.get('code') == 'OPERATION_CANCELLED' or (
        details.get('native_mutation_started') is False and details.get('phase') == 'preflight')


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
            # Say why the assembly is changed. After an edit of one of its
            # parts it is dirty only because that part was rebuilt (execute_request then saves it by itself).
            from .assembly_build import dirty_reason
            try:
                reason, facts = dirty_reason(automation, doc, target)
            except Exception as exc:
                reason, facts = 'unknown', {'read_error': str(exc)[:200]}
            raise RequestConflict('DOCUMENT_DIRTY', 'Save the assembly before an idempotent mutation: ' +
                                  ASSEMBLY_DIRTY_REASONS.get(reason, 'it has unsaved changes'),
                                  dirty_reason=reason, current_revision=revision, **facts,
                                  recommended_actions=dirty_actions(target, assembly=True,
                                                                    unsaved=facts.get('unsaved_documents') or ()))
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


def dirty_actions(document, assembly=False, unsaved=()):
    """Save keeps the changes; the revision of the saved state is read again afterwards.

    save_document with document_path saves THIS document in place. The
    former filepath=document saved the ACTIVE document as that path: with a part active, a part under the path of
    the assembly (H-01).
    """
    from ..error_actions import action, expert
    what = 'assembly' if assembly else 'part'
    # A save of the assembly does not keep the changes of its parts: each is named.
    return [*[expert('save_document', 'Keeps the unsaved changes of a part of the assembly', document_path=str(path))
              for path in list(unsaved)[:8]],
            expert('save_document', f'Keeps the unsaved changes in the {what}', document_path=document),
            action('get_model_context', f'Read data.revision of the saved {what} and repeat the call with it',
                   document_path=document)]


# H-02: the reasons dirty_reason gives, as the refusal says them.
ASSEMBLY_DIRTY_REASONS = {
    'referenced_parts_rebuilt': 'only parts it uses were rebuilt (saved by execute_model_code itself)',
    'unsaved_parts': 'a part it uses has unsaved changes of its own (unsaved_components)',
    'manual_changes': 'its components, placements, mates or features differ from its program record',
    'no_program_record': 'it has no program record to compare with',
}


def target_state(automation, name, target, auto_saved):
    """native_state of the target. H-02: an assembly changed only because parts it uses were rebuilt (an edit of a
    part program while the assembly is open) is saved first for execute_model_code, like a part with display changes
    only; auto_saved (a dict) then receives the note for the answer."""
    try:
        return native_state(automation, target)
    except RequestConflict as exc:
        if not (exc.code == 'DOCUMENT_DIRTY' and exc.details.get('dirty_reason') == 'referenced_parts_rebuilt'
                and name == 'execute_model_code'):
            raise
        from .documents import save_in_place
        doc, _ = automation.get_active_doc()
        outcome = save_in_place(doc)
        if not outcome.get('ok'):
            raise RequestConflict('DOCUMENT_DIRTY', 'The assembly is changed only by rebuilt parts, but saving it '
                                  'failed', dirty_reason='referenced_parts_rebuilt',
                                  save_errors=outcome.get('errors'), save_warnings=outcome.get('warnings'),
                                  recommended_actions=dirty_actions(target, assembly=True)) from exc
        try:
            from .document_refresh import keep_assembly_identity
            keep_assembly_identity(automation, doc, target)
        except Exception:
            pass                        # the record then names the earlier file: the revision still is that of the state
        revision, before = native_state(automation, target)
        auto_saved.update({'reason': 'referenced_parts_rebuilt',
                           'revision_unchanged': revision == exc.details.get('current_revision')})
        return revision, before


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
        # H-02: filled when an assembly changed only by rebuilt parts is saved before the mutation.
        assembly_saved = {}
        if prior and create_left_nothing(prior, spec):
            retried, prior = prior, None
        if prior:
            if prior['status'] == 'RUNNING':
                return journal.replay(prior, None)
            state = target_state(automation, name, spec['target'], assembly_saved)
            if not outcome_undone(prior, state[1]) and not may_run_again(prior, state[1]):
                result = journal.replay(prior, state[1])
                return result
            retried, prior = prior, None
        auto_saved = None
        if spec['creating']:
            # replace=true rebuilds a part a shape program made in place.
            if Path(spec['document']).exists() and arguments.get('replace') is not True:
                raise RequestConflict('OUTPUT_EXISTS', 'Create requires a new path without a previous matching receipt')
            before = None
        else:
            revision, before = state or target_state(automation, name, spec['target'], assembly_saved)
            if assembly_saved:
                auto_saved = dict(assembly_saved)
            if revision != arguments.get('expected_revision'):
                # One diagnosis: the revision and whether the document is also unsaved.
                message = 'The requested starting revision changed'
                details = {'current_revision': revision, 'document_dirty': before is None}
                # An edited part changes the revision of its assembly: say which.
                from .document_refresh import stale_details
                words, changed = stale_details(arguments.get('expected_revision'), revision)
                message += f' ({words})' if words else ''
                details.update(changed)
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
