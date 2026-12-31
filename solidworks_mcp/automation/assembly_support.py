"""What every tool does while an assembly is the active document.

Measured on SolidWorks 2026 SP2.1 on 12.12.2026 with an assembly of three parts (probes in
%TEMP%\\sw-mcp-asm\\probes, p2_tools.py and p2b_tools.py): get_model_context, feature_health, list_features,
get_document_info, list_open_documents, list_external_references, list_checkpoints, take_screenshot,
section_screenshot, set_view_orientation, select_face_by_ray, export_file (STEP, STL into one file, 3MF),
save_document, close_document and open_document work on it. Tools that work on the bodies, faces, sketches or
features of a part did not: list_bodies, body_volume, check_clearance and show_body failed with an unnamed code,
probe_section returned 36 rays that all "hit" at the origin, get_feature_status called a component DEAD (0 faces),
clear_colour_rules marked the assembly changed, and by the code create_sketch and the feature tools would have
made a sketch or a feature in the assembly itself. They are refused before any SolidWorks call with
ASSEMBLY_NOT_SUPPORTED.

Tools that check the document type themselves keep their own code (PART_REQUIRED of the checkpoints,
delete_features and the observation tools), so their answers do not change.
"""

from __future__ import annotations

from .assembly_reading import ASSEMBLY_DOC

# Work while an assembly is active: checked live on SW2026, or they do not read the active document.
WORKS = frozenset({
    'connect_solidworks', 'get_solidworks_info', 'get_environment_status', 'get_capabilities', 'get_session_metrics',
    'get_session_report', 'get_executor_status', 'get_request_status', 'list_jobs', 'get_job_result',
    'wait_operation', 'reconcile_session', 'recover_environment', 'restart_solidworks', 'server_memory',
    # Kept states (files only) and the documents that use a changed one.
    'history', 'rebuild_references', 'bind_mesh',
    # A mechanism driven by a mate: a hose between two ports: photos and drawings.
    'drive_mate', 'set_part_color', 'route_hose', 'solve_camera', 'overlay_model', 'photo_to_model', 'blueprint',
    'mesh_geometry', 'print_check',
    # Print files of many parts, the versions in a slicer project, a copy with all its files.
    'export_print_set', 'identify_print', 'pack_and_go',
    'session_lease', 'set_units', 'model_api_lookup', 'measure_reference', 'probe_reference', 'section_reference',
    'register_helpers', 'reset_namespace', 'execute_python', 'execute_python_async', 'execute_model_code',
    'open_document', 'close_document', 'create_new_part', 'create_new_assembly', 'save_document',
    'get_document_info', 'list_open_documents', 'list_external_references', 'list_checkpoints',
    'restore_checkpoint', 'get_model_context', 'feature_health', 'list_features', 'rename_feature',
    'get_sketch_status', 'close_sketch', 'list_colour_rules', 'take_screenshot', 'section_screenshot',
    'set_view_orientation', 'zoom_to', 'fix_freeze_bar', 'select_face_by_ray', 'export_file', 'present_model',
    # AS1 (6.46.0rc2): the views and the delivery of an assembly; AS2 (6.46.0rc3): a part split into an assembly.
    'observe_model', 'export_model', 'split_part_to_assembly', 'inspect_model',
    # I1 (6.46.0rc28): an import opens a new part whatever document is active.
    'import_file',
    # The visible bodies of the components against a reference.
    'compare_mesh', 'compare_reference',
    # Stops a long check of an assembly between two calls of SolidWorks.
    'cancel_operation',
})

# Check the document type themselves and refuse an assembly with a code of their own.
OWN_CODE = {
    'create_checkpoint': 'PART_REQUIRED', 'delete_features': 'PART_REQUIRED',
    'probe_model': 'PART_REQUIRED',
    # The tree commands of a part.
    'suppress_features': 'PART_REQUIRED', 'set_sketch_plane': 'PART_REQUIRED', 'group_features': 'PART_REQUIRED',
    'reorder_feature': 'PART_REQUIRED', 'rollback_to': 'PART_REQUIRED',
}

# Work on the bodies, faces, sketches or features of a part.
PART_ONLY = frozenset({
    # sketches
    'create_sketch', 'create_sketch_on_face', 'draw_line', 'draw_circle', 'draw_rectangle', 'draw_arc',
    'draw_polygon', 'sketch_contour', 'normal_to_sketch', 'create_parametric_sketch', 'add_dimensions_batch',
    'analyze_sketch_dof', 'image_to_sketch', 'render_sketch_svg', 'export_sketch_geometry', 'compare_sketches',
    'compare_sketch_to_reference', 'compare_sketch_to_image',
    # features and reference geometry of a part
    'extrude_sketch', 'cut_extrude', 'advanced_extrude', 'advanced_cut', 'fillet_edges', 'chamfer_edges',
    'revolve_boss', 'shell', 'linear_pattern', 'circular_pattern', 'mirror_feature', 'create_revolved_body',
    'create_swept_member', 'create_multibody_insert', 'create_semantic_primitive', 'run_transaction',
    'execute_cad_plan', 'sync_model_graph', 'reference_plane', 'reference_axis', 'delete_feature',
    'get_feature_status', 'break_external_references',
    # bodies, their colours and measures
    'list_bodies', 'body_volume', 'rename_body', 'show_body', 'hide_body', 'set_body_color', 'set_face_colors',
    'set_body_transparency', 'apply_colour_rules', 'clear_colour_rules', 'check_clearance', 'probe_section',
    'probe_ray', 'probe_rays', 'compare_body_silhouette_to_image', 'export_bundle',
})

# Arguments that name part bodies or features: zoom_to works on an assembly with bbox only.
PART_ONLY_ARGUMENTS = {'zoom_to': ('bodies', 'feature')}

WHAT_WORKS = ('get_model_context, observe_model, export_model, inspect_model, compare_mesh, compare_reference '
              '(source=native), feature_health, export_file, take_screenshot, save_document and execute_python '
              '(model_api_lookup("assembly")) work on the assembly')


def support(name):
    """'works', 'part_only', 'own_code' or None (not classified) for a tool on an active assembly."""
    if name in PART_ONLY:
        return 'part_only'
    if name in OWN_CODE:
        return 'own_code'
    if name in WORKS:
        return 'works'
    return None


def refused(name, arguments):
    """Whether the call needs a part: the tool works on parts only, or these arguments name part bodies."""
    if name == 'image_to_sketch':
        # Only a commit makes a sketch; analyze_only and preview read the image without SolidWorks.
        mode = ((arguments or {}).get('commit') or {}).get('mode', 'commit_if_confident')
        return mode not in {'analyze_only', 'preview'}
    if name in PART_ONLY:
        return True
    return any((arguments or {}).get(key) for key in PART_ONLY_ARGUMENTS.get(name, ()))


def component_files(automation, doc, limit=8):
    """[{component, path}] of the first top-level components: the parts a refused call may have meant."""
    from .assembly_reading import components
    from .com_utils import com_get, read_scope
    try:
        with read_scope(automation):
            items = components(automation, doc)
            found = [{'component': str(com_get(item, 'Name2')), 'path': str(com_get(item, 'GetPathName'))}
                     for item in items[:limit]]
            items = None
        return found
    except Exception:
        return []


def assembly_refusal(automation, name, doc):
    title = automation._get_doc_title(doc)
    files = component_files(automation, doc)
    actions = [{'tool': 'expert_tools', 'arguments': {'action': 'call', 'name': 'open_document',
                                                      'arguments': {'filepath': files[0]['path']}},
                'why': f"Open a part of the assembly ({files[0]['component']}) to work on it"}] if files else []
    actions.append({'tool': 'get_model_context', 'arguments': {'document_path': automation._get_doc_path(doc)},
                    'why': 'Read the assembly'})
    return automation._error(
        'ASSEMBLY_NOT_SUPPORTED',
        f'{name} works on the bodies, sketches and features of a part; the active document is the assembly '
        f'{title}. Open the part (open_document) and call it there. ' + WHAT_WORKS,
        recoverable=True, stage='document_type', fix='state', recommended_actions=actions,
        details={'tool': name, 'document': {'title': title, 'path': automation._get_doc_path(doc), 'type': 2},
                 **({'components': files} if files else {})})


def assembly_gate(automation, name, arguments):
    """ASSEMBLY_NOT_SUPPORTED for a part-only call while an assembly is active, else None (one GetType read)."""
    if not refused(name, arguments):
        return None
    try:
        app = automation.app
        doc = app.ActiveDoc if app is not None else None
        if doc is None:
            return None
        from .com_utils import com_get
        if int(com_get(doc, 'GetType', default=0) or 0) != ASSEMBLY_DOC:
            return None
    except Exception:
        # The gate never blocks a call it cannot judge: the tool reports its own failure.
        return None
    return assembly_refusal(automation, name, doc)
