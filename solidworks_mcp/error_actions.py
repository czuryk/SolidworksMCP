"""Concrete next step for frequent failures: a tool and its arguments.

Pure and COM-free. Every action names a real tool; expert operations are
reached through expert_tools, so the hint can be executed as written.
"""

import uuid

SURFACE_CODES = {'UNSUPPORTED_SURFACE_HOST', 'INVALID_SURFACE_SCOPE', 'INVALID_THICKNESS',
                 'APPROXIMATE_SURFACE_ANCHOR', 'UNSUPPORTED_SURFACE_ANCHOR'}
PATH_CODES = {'DOCUMENT_MISMATCH', 'DOCUMENT_NOT_FOUND', 'DOCUMENT_ACTIVATION_FAILED',
              'NO_ACTIVE_DOCUMENT'}


# What to change in a call of an expert tool whose files exist already (OUTPUT_EXISTS).
ANOTHER_PLACE = {
    'pack_and_go': ('What lies in that folder is preserved: name a new folder or an empty one', {'directory': '<new folder>'}),
    'import_file': ('The existing file is preserved: give save_as another name', {'save_as': '<new file>.SLDPRT'}),
    'split_part_to_assembly': ('overwrite=true replaces the files of an earlier call', {'overwrite': True}),
}


def action(tool, why, **arguments):
    return {'tool': tool, 'arguments': arguments, 'why': why}


def expert(name, why, **arguments):
    return action('expert_tools', why, action='call', name=name, arguments=arguments)


def where(details):
    """'TopBridges (line 75)': the component and program line an error names, for a hint."""
    component = details.get('component') if isinstance(details.get('component'), str) else None
    line = details.get('line') if isinstance(details.get('line'), int) else None
    text = component or ''
    if line:
        text += (' ' if text else '') + f'(line {line})'
    return text or 'the component'


def program_actions(code, arguments, details):
    """What to change in the shape program for its validation errors."""
    place = where(details)
    # The limits of a constructor name the way around them.
    if code == 'INVALID_PATH' and details.get('kind') == 'tube':
        return [action('model_api_lookup', f"{place} has {details.get('points')} path points; a tube takes 2-64. "
                       'Straight runs with round bends are model.pipe(name, points, radius, bend_radius): give it the '
                       'corners only. For a free curve drop the points of straight runs (a spline needs few), or build '
                       'a long run from several tubes joined end to end', topic='model.pipe')]
    if code == 'INVALID_PROFILE' and details.get('kind') == 'prism' and (details.get('points') or 0) > 64:
        return [action('model_api_lookup', f"{place} has {details.get('points')} outline points; a prism takes 3-64. "
                       "model.outline (up to 256 segments, arcs and splines) on a plane and model.extrude make the "
                       'same solid', topic='freeform')]
    if code == 'INVALID_OUTLINE' and details.get('segments_given'):
        return [action('model_api_lookup', f"{place} has {details.get('segments_given')} segments; an outline takes "
                       'up to 256. Split it into several outlines (one extrude each, or several loops of one outline '
                       'when they are separate regions), or draw curved runs as splines', topic='freeform')]
    if code == 'SECTION_ORDER':
        if details.get('kind') == 'revolve':
            return [action('model_api_lookup', f'In {place} station {details.get("station")} goes below the previous '
                           'height. Heights of an open revolve must not decrease; two stations at one height make a '
                           'flat step. For an outline that turns back (a ring, a collar) pass closed=True: '
                           'model.revolve(name, [(y0, r0), (y0, r1), (y1, r1), (y1, r0)], closed=True)',
                           topic='model.revolve')]
        return [action('model_api_lookup', f'In {place} section {details.get("station")} is not above the previous '
                       'one. Sections of a loft need strictly increasing heights: spread them, or build the step '
                       'from two components', topic='model.sectioned_solid')]
    if code == 'INVALID_PROFILE':
        if details.get('segments'):
            first, second = details['segments']
            return [action('model_api_lookup', f'Segments {first} and {second} of {place} cross at '
                           f'{details.get("at")}: reorder the outline points so the outline does not cross itself '
                           '(segment k runs from point k to point k+1), or split the shape into two components',
                           topic='model.' + (details.get('kind') or 'prism'))]
        return [action('model_api_lookup', f'Correct the outline of {place}', topic='model.' + (details.get('kind') or 'prism'))]
    if code == 'SECTION_MATCH_SHIFTED':
        # The message names the corners; this is where the ways out are written.
        return [action('model_api_lookup', f'SolidWorks turned the match of the sections in {place}: draw them with '
                       'straight sides and the same number of corners, or put another section between the two it names. '
                       'A gap or groove along changing walls is model.groove_run', topic='surfaces')]
    if code in {'PROGRAM_SYNTAX', 'PROGRAM_EXCEPTION'}:
        target = str(arguments.get('output_path') or arguments.get('document_path') or '')
        # The call whose arguments are wrong, or the name that was meant.
        meant = [str(name) for name in (details.get('call'), *(details.get('did_you_mean') or ())) if name]
        shape = next((name for name in meant if name.startswith('model.')), None)
        ours = target.lower().endswith('.sldasm') or any(name.startswith('asm.') for name in meant)
        topic = shape or ('assembly' if ours else 'index')
        return [action('model_api_lookup', f'Correct line {details.get("line")} of the program; ' +
                       (f'{topic} is described here' if topic.startswith('model.') else
                        'what an assembly program is written with is listed here' if topic == 'assembly' else
                        'constructors and their arguments are listed here'), topic=topic)]
    return []


# Read-only tools that take expected_revision="current" (P1): their STALE_REVISION is repeated with the new revision.
REVISION_READERS = {'observe_model', 'inspect_model', 'probe_model', 'compare_mesh', 'section_reference',
                    'probe_reference', 'compare_reference'}


def recovery_actions(code, tool=None, arguments=None, details=None):
    """Ordered actions for one error code; an empty list when there is no specific advice."""
    arguments, details = arguments or {}, details or {}
    document = arguments.get('document_path')
    program = program_actions(code, arguments, details)
    if program:
        return program
    # A quarantine error names the journalled operation, not the request it rejected.
    operation = (details.get('unresolved_operation_id') or details.get('operation_id') or
                 (details.get('journal') or {}).get('operation_id'))
    if code == 'INVALID_PATH' and details.get('suggested_output_path'):
        # Analyze of an assembly program without a folder for its files.
        call = {key: arguments[key] for key in ('code_path', 'parameters') if arguments.get(key)}
        return [action('execute_model_code', 'Name the assembly the program is for (nothing is written): its relative '
                       'files are taken from that folder' + ('' if call.get('code_path') else '. Pass the program again '
                                                             'as code or code_path'),
                       mode='analyze', output_path=details['suggested_output_path'], **call)]
    if code == 'PROGRAM_LIMIT' and details.get('passes'):
        return []                       # the message names the line and what to do about it
    if code in {'PROGRAM_LIMIT', 'DRAFT_COMPLEXITY_LIMIT'}:
        return [action('model_api_lookup', 'Read the active budget. For a component limit, consolidate repetitions '
                       'with pattern or split genuinely independent parts. For draft expansion, reduce nested '
                       'patterns. Do not repeat an unchanged over-budget program.', topic='limits')]
    if code == 'NATIVE_RECIPE_FAILED' and details.get('stage') == 'parametric_loft':
        spans = [s for s in details.get('failing_spans') or [] if isinstance(s, dict)]
        component = details.get('component') if isinstance(details.get('component'), str) else None
        where = (f"between stations {spans[0].get('stations')} (at {spans[0].get('at')})" if spans
                 else 'although every window of four neighbouring sections lofts')
        actions = [action('model_api_lookup', f'The smooth loft {component or ""} fails {where}: spread these '
                          "stations or smooth the change, use spans='linear' for the stretch, or spans='auto' to "
                          'split it there', topic='model.sectioned_solid')]
        if component:
            preview = {'mode': 'preview', 'components': [component]}
            if document:
                preview['document_path'] = document
            actions.append(action('execute_model_code', 'Build only this loft natively in a temporary part '
                                  '(seconds) after correcting it', **preview))
        return actions
    if code in {'NATIVE_BOOLEAN_FAILED', 'NATIVE_BOOLEAN_DISCONNECTED'} or (
            code == 'NATIVE_RECIPE_FAILED' and details.get('stage') == 'parametric_boolean'):
        return [action('model_api_lookup', 'Inspect input_order, resolved_order and connectivity diagnostics; '
                       'join disconnected groups with real geometry. Put the connecting platform first for '
                       'separate supports; do not change tolerances to hide a gap.', topic='combine'),
                action('get_model_context', 'Read the restored component definitions before correcting the program',
                       detail='full')]
    if code == 'RPC_CONNECTION_LOST':
        return [action('get_executor_status', 'Read process identity and quarantine state before any further CAD call'),
                expert('restart_solidworks', 'After the operation has returned, save recoverable work and restart '
                       'SolidWorks if its RPC connection is unavailable; never retry the failed mutation automatically')]
    if (code == 'INVALID_ARGUMENT' and tool == 'export_model' and details.get('argument') == 'expected_revision'
            and details.get('refused') == 'current'):
        return [action('get_model_context', 'A delivery is bound to an exact revision: read data.revision and repeat '
                       'export_model with it', detail='revision', **({'document_path': document} if document else {}))]
    if code == 'INVALID_BODY_SET' and tool == 'export_model':
        bodies, limit = details.get('bodies'), details.get('max_bodies')
        if (details.get('unique_names') and isinstance(bodies, int) and isinstance(limit, int)
                and limit < bodies <= 1000):
            return [action('export_model', f'The part has {bodies} uniquely named bodies: max_bodies={bodies} '
                           'checks and delivers them all', **{**arguments, 'max_bodies': bodies})]
        return []
    if code == 'MESH_IMPORT_NOT_SUPPORTED' and details.get('path'):
        return [action('probe_reference', 'Measure the mesh itself without SolidWorks; compare_mesh compares a '
                       'built part with it', reference_mesh=details['path'], mode='render')]
    if code == 'STALE_REVISION':
        # The error carries the revision the part has now; a read-only call is repeated with
        # it at once, and get_model_context reads the part the call named, not the active one.
        current = details.get('current_revision')
        actions = []
        if current and not details.get('document_dirty') and tool in REVISION_READERS:
            actions.append(action(tool, 'The part is at this revision now: repeat the call with it',
                                  **{**arguments, 'expected_revision': current}))
        actions.append(action('get_model_context', 'Read data.revision and repeat this call with it as expected_revision',
                              **({'document_path': document} if document else {})))
        if details.get('document_dirty') and document:
            # Keep the unsaved changes first; the revision read afterwards describes the saved part.
            # document_path saves THIS document (filepath saved the active
            # one under its path: a part as the assembly).
            actions.insert(0, expert('save_document', 'The document also has unsaved changes: save them first '
                                     '(or close it without saving to drop them)', document_path=document))
        return actions
    if code == 'OBSERVATION_STATE_CHANGED' and tool in REVISION_READERS:
        # The call has repeated itself once already; the content did change.
        return [action(tool, 'The document changed during the capture: repeat the call for the state it has now',
                       **{**arguments, 'expected_revision': 'current'})]
    if code == 'UNSAVED_DOCUMENTS' and tool == 'restart_solidworks':
        unsaved = [item for item in details.get('unsaved_documents') or [] if isinstance(item, dict)]
        if any(item.get('path') for item in unsaved):
            untitled = [item.get('title') for item in unsaved if not item.get('path')]
            why = 'Saves the unsaved documents that have a file, in place, then restarts'
            if untitled:
                why += ('; ' + ', '.join(str(t) for t in untitled[:5]) + ' never saved: save it with save_document '
                        'and a filepath first, or close it')
            return [expert('restart_solidworks', why, save_unsaved=True,
                           **({'reopen': arguments['reopen']} if isinstance(arguments.get('reopen'), bool) else {}))]
        return []
    if code == 'DOCUMENT_DIRTY':
        if details.get('recommended_actions'):
            # The refusal names its own actions already (request_execution.dirty_actions).
            return []
        # H-02: save_document with document_path saves the document of the call, whichever document is active.
        target = document or details.get('document')
        return ([expert('save_document', 'Keeps the unsaved changes in the document', document_path=target)]
                if target else []) + [
            action('get_model_context', 'Read data.revision of the saved document and repeat the call with it',
                   **({'document_path': target} if target else {}))]
    if code in ('DOCUMENT_NAME_TAKEN', 'COMPONENT_OTHER_FILE'):
        return same_name_actions(code, document or arguments.get('output_path') or arguments.get('filepath'), details)
    if code == 'REBUILD_REQUIRED' and (document or details.get('document')):
        target = document or details.get('document')
        return [expert('feature_health', 'Rebuilds the document and names every feature with an error',
                       document_path=target, rebuild=True),
                expert('save_document', 'Keeps the rebuilt document', document_path=target),
                action('get_model_context', 'Read data.revision and repeat the call with it', document_path=target)]
    if code == 'IDEMPOTENCY_STATE_CHANGED':
        return [action('get_model_context', 'This exact request ran before and the document has changed since. '
                       'data.revision is the current state; to apply the request to it pass a new idempotency_key')]
    if code in PATH_CODES:
        actions = [action('get_model_context', 'data.document.path is the active document; '
                          'document_path must be an existing saved part')]
        if document:
            actions.append(expert('open_document', 'Opens or activates the part explicitly', filepath=document))
        return actions
    if code == 'MATE_FAILED' and tool == 'execute_model_code':
        # The failing mate is deleted again; a create left no file, an edit stopped.
        mate = details.get('mate') or 'the mate'
        answer = details.get('answer') if isinstance(details.get('answer'), dict) else {}
        why = (f"{mate} was deleted again ({answer.get('cause') or 'failed'}"
               + (f", error {answer.get('error_code')}" if answer.get('error_code') else '') +
               '): change or remove it in the program (a contradicting mate, an entity of the wrong side, a value '
               'the placements cannot meet); analyze measures every mate on the placements first')
        if details.get('history') and document:
            return [action('execute_model_code', 'The edit stopped at this mate: revert puts the assembly back as it '
                           'was before the edit', mode='revert', document_path=document),
                    action('execute_model_code', why + ' (analyze with document_path and patch)', mode='analyze',
                           document_path=document)]
        return [action('model_api_lookup', why + ' (mode=analyze with the corrected code; create may use the same '
                       'output_path: the failed create left no file)', topic='assembly')]
    if code == 'MATE_NOT_HELD' and tool == 'execute_model_code':
        # The build finished but mates do not hold; no check was measured.
        items = [item for item in ((details.get('mates') or {}).get('items') or []) if isinstance(item, dict)]
        failing = ', '.join(f"{item.get('name')} ({item.get('off') or 'error'})" for item in items
                            if not item.get('holds'))[:300]
        why = (f'Mates that do not hold: {failing or "see mates.items"}. A free component on a limit mate may have '
               'moved to the other end of its range, or a part change broke the mate geometry: correct the mates '
               'or the placements in the program (analyze measures them on the placements first)')
        if details.get('history') and document:
            return [action('execute_model_code', 'revert puts the assembly back as it was before this edit',
                           mode='revert', document_path=document),
                    action('execute_model_code', why + ' (analyze with document_path and patch)', mode='analyze',
                           document_path=document)]
        return [action('model_api_lookup', why + ' (mode=analyze with the corrected code; the failed create left no '
                       'file, create may use the same output_path)', topic='assembly')]
    if code in ('PART_BUILD_FAILED', 'PART_EDIT_FAILED') and tool == 'execute_model_code':
        # The shape program of a part of an assembly program failed; the assembly and the
        # other parts are as they were.
        part = details.get('component') or 'a part'
        why = (f"The shape program of {part} failed ({details.get('part_error') or 'see message'}): fix it and "
               'analyze it on its own with the same parameters, then repeat the assembly call')
        source = details.get('code_path')
        return [action('execute_model_code', why, mode='analyze', **({'code_path': source} if source else {}))]
    if code == 'PART_EXISTS' and tool == 'execute_model_code':
        return [action('execute_model_code', 'The output file of a part program holds another shape program or other '
                       'values: give asm.part_from_program another output_path or remove the file; analyze answers '
                       'parts with the action create or edit takes for each', mode='analyze')]
    if code == 'PUBLISH_BLOCKED' and tool == 'export_model':
        # The answer of 27.12 had no advice at all, and the finished files were gone.
        return [action('export_model', f"The finished delivery waits in {details.get('staging_directory')}: rename the "
                       f"folder to {details.get('directory')} once no program reads its files, or repeat the export "
                       '(and delete that folder)', **arguments)]
    if code == 'STL_EXPORT_FAILED' and details.get('memory_suspected'):
        return [expert('restart_solidworks', 'SolidWorks reports success and writes nothing when it runs short of '
                       'memory: restart it (unsaved documents are saved first), then repeat export_model',
                       save_unsaved=True)]
    if code == 'OUTPUT_EXISTS':
        if tool == 'export_model':
            return [action('export_model', 'replace=true republishes over an earlier export_model delivery; '
                           'for any other existing directory choose a new directory',
                           **{**{k: arguments[k] for k in ('document_path', 'expected_revision', 'directory')
                                 if k in arguments}, 'replace': True})]
        if tool in ANOTHER_PLACE:
            why, change = ANOTHER_PLACE[tool]
            return [expert(tool, why, **{**{key: value for key, value in arguments.items() if value is not None}, **change})]
        return [action('execute_model_code', 'create needs an output_path that does not exist yet; '
                       'to change the existing document use mode=edit with its document_path, or (H-10) create again '
                       'with replace=true over a part or an assembly a program made: the old one stays in its history '
                       'for mode=revert')]
    if code == 'REPLACE_REFUSED' and details.get('held_by'):
        # The refusal of 26.12 named no holder and gave no advice.
        return [expert('close_document', 'It keeps the document to replace loaded: close it (save=true keeps its '
                       'changes), then repeat the create', document_path=path, save=True)
                for path in details['held_by'][:4] if str(path).lower().endswith(('.sldasm', '.sldprt', '.slddrw'))]
    if code == 'NO_HISTORY' and document:
        return [expert('history', 'Lists the kept states of the document, the pinned ones too', document_path=document)]
    if code == 'MODAL_DIALOG_BLOCKING':
        ui = details.get('ui') if isinstance(details.get('ui'), dict) else {}
        windows = [item for item in ui.get('window_details') or [] if isinstance(item, dict) and item.get('blocking')]
        if windows and all(item.get('classification') == 'rebuild_error' for item in windows):
            return [expert('recover_environment', "Closes the What's Wrong dialog with its Close button and reads the "
                           'feature errors it listed (feature_health)', dialog_policy={'rebuild_error': 'close'}),
                    expert('get_environment_status', 'modal_dialog.window_details lists the dialog and its buttons')]
        return [expert('get_environment_status', 'modal_dialog.window_details lists the blocking dialog and its '
                       "buttons. A person answers it in SolidWorks, then the call is repeated; the server closes only "
                       "What's Wrong (recover_environment with dialog_policy rebuild_error=close)")]
    if code == 'SESSION_LEASED':
        # The holder passes its token; another session waits its turn.
        return [expert('session_lease', 'Waits for the end of the other lease and of the operation that runs, then '
                       'gives a token: repeat this call with it as lease_token and release the lease at the end. The '
                       'session that already holds the lease repeats the call with its token', action='acquire',
                       label='<what this session does>', wait_sec=600),
                expert('session_lease', 'Who holds it and for how long', action='status')]
    if code == 'CAD_SESSION_BUSY' and operation:
        stage = str(details.get('stage') or '')
        if stage.startswith('post:') or stage == 'checkpoint':
            why = (f'The operation in the way is finishing (stage {stage}): its script is done and the server '
                   'checks the part; collect it, then repeat this call')
        else:
            why = 'Another operation is running; collect it, then repeat this call'
        actions = [action('wait_operation', why, operation_id=operation)]
        progress = details.get('progress') if isinstance(details.get('progress'), dict) else {}
        quiet = progress.get('seconds_without_progress')
        if (isinstance(details.get('elapsed_sec'), (int, float)) and details['elapsed_sec'] >= 300 and
                isinstance(quiet, (int, float)) and quiet >= 300):
            # R1: a call that has shown no progress for minutes may hang; the forced restart checks the window.
            actions.append(expert('restart_solidworks', f'{details.get("tool")} has shown no progress for '
                                  f'{round(quiet)} s: if SolidWorks hangs, this ends it by PID outside the queue and '
                                  'opens the saved documents again (unsaved changes are lost; NOT_STUCK otherwise)',
                                  force=True))
        return actions
    if code == 'INVALID_VIEWS':
        # E4: observe_model refused its views or cameras.
        return [action(tool or 'observe_model', 'views is a list of one to six of front, back, right, left, top, '
                       'bottom (or [] beside cameras); a camera frames box_mm or fit, not both',
                       **({'document_path': document} if document else {}), views=['front', 'right'])]
    if code == 'HELPER_NOT_FOUND':
        return [expert('register_helpers', 'A registered helper file is gone: register the list again without it '
                       '(or clear=true empties it), then repeat the script', clear=True)]
    if code == 'INTERNAL_ERROR':
        return [action('get_executor_status', 'The server raised an exception no handler expected (details name its '
                       'type and the log file); the session itself is not quarantined. Repeat the call once; if it '
                       'fails the same way, report the log lines to the user')]
    if code in {'SESSION_QUARANTINED', 'OUTCOME_UNKNOWN'}:
        actions = [action('get_executor_status', 'journal.operation_id and cause identify the unresolved operation')]
        if details.get('cause') == 'MCP_OWNER_PROCESS_EXITED' or details.get('restart_required'):
            actions.append(expert('restart_solidworks', 'The MCP process that owned the COM call exited: '
                                  'only a verified SolidWorks restart proves that call has stopped'))
        actions.append(action('reconcile_session', 'Inspects native state and lifts the quarantine; '
                              'never replays the operation',
                              **({'operation_id': operation} if operation else {})))
        return actions
    if code == 'NATIVE_REBUILD_FAILED':
        component = details.get('component') or next(
            (f.get('component') for f in details.get('features') or [] if isinstance(f, dict) and f.get('component')), None)
        actions = []
        if component:
            actions.append(action('get_model_context', 'details.features[0] is the feature that failed first; '
                                  'this shows the definition of its component', components=[component]))
        if document:
            actions.append(action('execute_model_code', 'Preview the corrected program without touching the part: '
                                  'it returns the edit plan, the draft and the program warnings',
                                  mode='analyze', document_path=document))
        return actions
    if code == 'NATIVE_REBUILD_STALE':
        # Seen once as a transient SolidWorks state; an identical failed edit is replayed unless the key is new.
        repeat = {k: arguments[k] for k in ('mode', 'document_path', 'expected_revision') if k in arguments}
        repeat['idempotency_key'] = 'retry-' + uuid.uuid4().hex[:12]
        return [action('execute_model_code', 'SolidWorks answered two rebuilds without regenerating the curves of '
                       'this part; the saved part was restored. Repeat the edit once with this new key; if it '
                       'fails again run expert_tools restart_solidworks and repeat', **repeat)]
    if code == 'NATIVE_PATH_FAILED':
        # Seen once as a transient SolidWorks state: the same request built on the next call.
        repeat = {k: arguments[k] for k in ('mode', 'output_path', 'document_path', 'expected_revision')
                  if k in arguments}
        if arguments.get('mode') != 'create':
            # An identical failed edit is replayed from its receipt; a new key makes it a new attempt.
            repeat['idempotency_key'] = 'retry-' + uuid.uuid4().hex[:12]
        where = (' of ' + details['component']) if isinstance(details.get('component'), str) else ''
        return [action('execute_model_code', 'SolidWorks rejected a path segment' + where + ' in both parameter '
                       'directions. Repeat the call once with the same code; if it fails again, move one point '
                       'of that tube by 0.01 mm', **repeat)]
    if code == 'EXTRUDE_FAILED' and tool == 'execute_model_code' and arguments.get('mode') == 'edit' and document:
        attempts = [item for item in details.get('attempts') or [] if isinstance(item, dict)]
        if attempts and all(item.get('reason') == 'NO_FEATURE' for item in attempts):
            # The program itself may be right, SolidWorks refuses the feature at this place.
            return [action('get_model_context', 'data.source is the whole program: apply the change to it for the '
                           'create below', document_path=document, include_source=True),
                    action('execute_model_code', 'SolidWorks made no feature for ' +
                           str(details.get('component') or 'the extrude') + ' in the existing tree. create with '
                           'replace=true builds the changed program (code or code_path, the whole text) in a new part '
                           'at the same path; the old part stays in the edit history for mode=revert. When it fails '
                           'there too, the extrude itself is at fault: check the direction and the end',
                           mode='create', output_path=document, replace=True)]
    if code == 'NATIVE_BODY_INVALID':
        faults = details.get('faults') or {}
        names = [n for n in faults.get('involved_components') or faults.get('components') or [] if isinstance(n, str)]
        where = '; '.join(p.get('text', '') for p in faults.get('planes') or [] if isinstance(p, dict))
        contacts = [c for c in details.get('draft_contacts') or [] if isinstance(c, dict)]
        why = ('These components meet at the faulty entities' + (f' (plane {where})' if where else '') +
               (': the draft found their faces touching in one plane (draft_contacts)' if contacts else '') +
               '; separate the faces by at least 0.01 mm or make the intersection transversal, or revert the last edit')
        actions = [action('get_model_context', why, **({'components': names} if names else {}))]
        if document:
            actions.append(action('execute_model_code', 'Undo the last edit when it produced the invalid body',
                                  mode='revert', document_path=document,
                                  **({'expected_revision': arguments['expected_revision']}
                                     if arguments.get('expected_revision') else {})))
        return actions
    if code == 'COMPONENT_CONSUMED':
        names = [n for n in (details.get('component'), details.get('consumed_by')) if isinstance(n, str)]
        why = ('A consumed component has no body; address the component that consumed it'
               + (f": {details['consumed_by']}" if details.get('consumed_by') else ' (consumed_by in its record)'))
        return [action('get_model_context', why, **({'components': names} if names else {'detail': 'full'}))]
    if code in SURFACE_CODES or details.get('stage') == 'native_surface_patch':
        return [action('model_api_lookup', 'Host, mask, offset sign and the one-connected-patch rule, with a worked example',
                       topic='surface')]
    if code in {'PATCH_NOT_FOUND', 'PATCH_NOT_UNIQUE'}:
        return [action('get_model_context', 'data.source is the embedded program the patch must match exactly',
                       include_source=True)]
    if code in {'PLAN_SOURCE_UNAVAILABLE', 'PLAN_SOURCE_STALE'}:
        edit = action('execute_model_code', 'The edit itself reports rebuilt/added/removed components', mode='edit')
        if code == 'PLAN_SOURCE_STALE' and document:
            # The file was saved since the last commit. When nothing in it changed,
            # save_document renews the record; a change made by hand stays a refusal.
            return [expert('save_document', 'Renews the record when the part is unchanged since its last commit; then '
                           'repeat the analyze call', document_path=document),
                    action('get_model_context', 'explained.changed says what differs from the last commit',
                           document_path=document, detail='revision', explain=True), edit]
        return [edit]
    if (tool == 'execute_model_code' and arguments.get('mode') == 'edit' and details.get('history')
            and str(document or '').lower().endswith('.sldasm')):
        # The edit of an assembly stopped after its history entry; its parts may be new already.
        parts = [str(item.get('file')) for item in details.get('parts_changed') or [] if isinstance(item, dict)]
        return [action('execute_model_code', 'The edit stopped after the state before it was kept: revert puts the '
                       'assembly back' + (f" with the parts this edit changed ({', '.join(parts[:8])})" if parts else ''),
                       mode='revert', document_path=document)]
    return []


def same_name_actions(code, document, details):
    """The way out when SolidWorks took, or would take, a file of the same name from another folder."""
    anew = action('execute_model_code', 'Makes the assembly anew with the files its program names (pass the program as code: '
                  'get_model_context with include_source=true gives it); mode=revert brings this one back',
                  mode='create', output_path=document, replace=True) if document else None
    if details.get('held_by_assembly'):
        return [anew] if anew else []
    if code == 'DOCUMENT_NAME_TAKEN':
        return [expert('close_document', 'Has unsaved changes: ask the user whether to keep them; save=true does'
                       if item.get('unsaved') else 'Its file has the name of one this call needs from another folder; then '
                       'repeat the call', document_path=item['document_path'], **({'save': True} if item.get('unsaved') else {}))
                for item in (details.get('close') or [])[:4]]
    if not document:
        return []
    return [expert('close_document', 'Closes the assembly without saving the files of the other folder into it',
                   document_path=document, save=False),
            expert('open_document', 'Opens it again with its own files; data.warnings says when the wrong ones were saved into '
                   'the assembly', filepath=document), anew]


def resume_actions(details, arguments):
    """A failed create kept what it had built."""
    kept = details.get('failed_build') if isinstance(details.get('failed_build'), dict) else {}
    if not kept.get('path') or not arguments.get('output_path'):
        return []
    built = f"{kept['components_built']} components are" if kept.get('components_built') else 'What was built is'
    return [action('execute_model_code', f"{built} kept in {kept['path']}: correct the program and go on from there "
                   '(code or code_path of the corrected program); equal components are not built again',
                   mode='create', output_path=arguments['output_path'], resume=True)]


def attach_recovery(tool, arguments, result):
    """Put the concrete actions first in a failed result; successful results are untouched."""
    if not isinstance(result, dict) or result.get('success'):
        return result
    data = result.get('data')
    if not isinstance(data, dict):
        data = result['data'] = {}
    error = data.get('error') if isinstance(data.get('error'), dict) else None
    code = (error or {}).get('code') or result.get('error_name')
    details = {**data, **((error or {}).get('details') or {})}
    actions = recovery_actions(code, tool, arguments, details) + resume_actions(details, arguments)
    inner = (error or {}).get('details')
    if isinstance(inner, dict) and isinstance(inner.get('recommended_actions'), list):
        # A refusal that names its own calls carries them in its details (request_execution.dirty_actions): one place
        # for the caller to look at (live 27.12.2026: the advice of an export stood in the details, the list was empty).
        actions = [item for item in inner.pop('recommended_actions') if isinstance(item, dict)] + actions
    if not actions:
        return result
    target = error if error is not None else data
    previous = [item for item in target.get('recommended_actions') or [] if isinstance(item, dict)]
    target['recommended_actions'] = actions + [item for item in previous if item not in actions]
    return result
