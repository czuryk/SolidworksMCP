"""execute_model_code(mode='preview'): a few components built natively in a temporary part.

A full native build of a large program takes minutes; one risky loft, rim or fillet does not. The
dependency cone of the named components (they and every component they are built from) is
compiled into a new unsaved part, checked by the kernel (Check3 with located faults) and measured
(robust extents), then the part is closed without saving. The saved part, its revision and its
history are not touched; the previously active document is activated again.
"""

from __future__ import annotations

import time
from pathlib import Path

from ..shape_program import ProgramError, run_program
from ..shape_equations import plan_recipes
from .com_utils import com_get, command_scope, build_scope, read_scope

MAX_PREVIEW_COMPONENTS = 16


def dependency_cone(program, names):
    """Components the named ones are built from, the named ones included, in program order."""
    nodes = {node['id']: node for node in program['nodes']}
    unknown = [name for name in names if name not in nodes]
    if unknown:
        raise ProgramError('UNKNOWN_COMPONENT', 'Unknown component(s): ' + ', '.join(unknown), unknown=unknown)
    keep, pending = set(), list(names)
    while pending:
        name = pending.pop()
        if name in keep:
            continue
        keep.add(name)
        pending.extend(nodes[name]['geometry'].get('seeds') or [])
    return [node['id'] for node in program['nodes'] if node['id'] in keep]


def _program(automation, code, parameters, document_path, patch):
    if document_path:
        from .shape_service import edited_program
        record = automation._sidecar_record(Path(document_path))
        current = {k: v['value'] for k, v in record['program']['parameters'].items()}
        source, program, _ = edited_program(record, code, patch, parameters, lambda: current)
        return source, program
    if code is None:
        raise ProgramError('INVALID_ARGUMENT', 'preview needs code, code_path or document_path')
    return code, run_program(code, parameters)


def preview_program(automation, code, parameters, document_path, patch, components, accept=None, code_path=None):
    started = time.perf_counter()
    if (not isinstance(components, list) or not 1 <= len(components) <= MAX_PREVIEW_COMPONENTS or
            any(not isinstance(name, str) for name in components) or len(set(components)) != len(components)):
        raise ProgramError('INVALID_ARGUMENT',
                           f'preview needs components: 1-{MAX_PREVIEW_COMPONENTS} unique component names')
    source, program = _program(automation, code, parameters, document_path, patch)
    names = dependency_cone(program, components)
    from .shape_reconcile import reduced_program
    reduced = reduced_program(program, set(names))
    plan_recipes(reduced, {k: f'D{i+1}@ShapeParameters' for i, k in enumerate(reduced['parameters'])})
    if not automation.is_connected:
        connected = automation.connect()
        if not connected.get('success'):
            raise ProgramError('NOT_CONNECTED', connected.get('message', 'SolidWorks is not connected'))
    blocked = automation.ui_preflight('execute_model_code', {}, mutating=True)
    if blocked:
        raise ProgramError(blocked.get('error_name') or 'UI_BLOCKED', blocked.get('message', 'SolidWorks UI is blocked'))
    previous, _ = automation.get_active_doc()
    previous_path = automation._get_doc_path(previous) if previous is not None else None
    timings = {'prepare': round((time.perf_counter() - started) * 1000)}
    made = automation.create_new_part()
    if not made.get('success'):
        raise ProgramError('PREVIEW_FAILED', made.get('message', 'Cannot create the temporary preview part'))
    doc = automation.app.ActiveDoc
    title = automation._get_doc_title(doc)
    from .shape_parametric import ParametricCompiler
    compiler = ParametricCompiler(automation, doc)
    compiler.progress_phase = 'preview_build'
    result = {'status': 'PREVIEW_BUILT', 'components': list(components), 'cone': names,
              'component_count': len(names), 'saved': False, 'document_changed': False,
              **({'document': document_path} if document_path else {}),
              **({'code_path': code_path} if code_path else {})}
    try:
        build_started = time.perf_counter()
        try:
            with command_scope(automation.app), build_scope(doc):
                compiler.compile(reduced)
        except Exception as exc:
            from .com_utils import is_rpc_disconnect
            if is_rpc_disconnect(exc):
                raise
            # The failure is the answer: which component, why, and what was built before it.
            result['status'] = 'PREVIEW_FAILED'
            result['error'] = {'code': getattr(exc, 'code', 'NATIVE_RECIPE_FAILED'), 'message': str(exc),
                               'details': {k: v for k, v in (getattr(exc, 'details', {}) or {}).items()
                                           if k not in {'traceback'}}}
        timings['build'] = round((time.perf_counter() - build_started) * 1000)
        timings['components'] = dict(compiler.component_timings)
        checks_started = time.perf_counter()
        from .model_inspection import body_extents, kernel_faults, fault_action, extent_report
        from .preview_facts import face_counts, preview_pictures
        with read_scope(automation):
            bodies = {str(com_get(body, 'Name')): body for body in automation._get_solid_bodies(doc)}
            faults = kernel_faults(automation, doc, compiler.ownership)
            extents = body_extents(automation, doc, bodies)
            faces = face_counts(bodies)
            # The pictures and the faces a preview is made for (a rim or a mesh with 1494 faces instead of 600).
            result['images'] = preview_pictures(bodies)
        result['bodies'] = [{'name': name, **({'faces': faces[name]} if name in faces else {}),
                             **({'bbox': {k: [round(v, 4) for v in extents[name][0][k]] for k in ('min', 'max')},
                                 **extent_report(extents[name][1])} if name in extents else {})}
                            for name in sorted(bodies)]
        result['face_count'] = sum(faces.values())
        result['kernel'] = {'checked_bodies': len(bodies), 'invalid_bodies': len(faults)}
        if faults:
            result['status'] = 'PREVIEW_INVALID_BODY' if result['status'] == 'PREVIEW_BUILT' else result['status']
            result['faults'] = [{**item, 'action': fault_action(item)} for item in faults]
        timings['checks'] = round((time.perf_counter() - checks_started) * 1000)
    finally:
        try:
            automation.app.CloseDoc(title)
        except Exception as exc:
            result['close_error'] = str(exc)[:200]
        if previous_path:
            try:
                from .shape_observation import activate_target
                activate_target(automation, previous_path)
            except Exception as exc:
                result['reactivate_error'] = str(exc)[:200]
    from ..shape_checks import program_warnings
    from .shape_service import draft_for_checks, finalize_warnings, source_sha256
    warnings, accepted = finalize_warnings(program_warnings(reduced, draft_for_checks(reduced)), reduced, accept)
    result.update(warnings=warnings, **({'accepted_warnings': accepted} if accepted else {}),
                  source_sha256=source_sha256(source))
    timings['total'] = round((time.perf_counter() - started) * 1000)
    result['timings_ms'] = timings
    return result
