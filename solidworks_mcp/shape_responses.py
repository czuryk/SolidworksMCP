"""Compact public answers for the shape tools; pure and COM-free.

The services keep producing their complete results. This module selects what
the caller needs for the next step: revision, parameters, bodies, what was
rebuilt and the warnings. verbose=True at the MCP boundary skips it.
"""

import collections
import math

# Component records are attached to a mutation answer only for a small change.
MAX_CHANGED_RECORDS = 12
# analyze lists every component name only for a small program.
MAX_LISTED_COMPONENTS = 40
PAIR_SHARED = ('volume_method', 'distance_method', 'intersection_method', 'coverage',
               'contact_threshold_mm')


def rounded(value, digits=6):
    """Round every float in a JSON-like value; 1e-6 mm is below native tolerance."""
    if isinstance(value, bool):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            return value
        result = round(value, digits)
        return int(result) if result == int(result) and abs(result) < 1e15 else result
    if isinstance(value, dict):
        return {key: rounded(item, digits) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [rounded(item, digits) for item in value]
    return value


def compact_bodies(body_state):
    bodies = []
    for body in (body_state or {}).get('bodies', []):
        item = {'name': body.get('name'), 'face_count': body.get('face_count'),
                'bbox': rounded(body.get('bbox'), 4)}
        if body.get('visible') is False:
            item['visible'] = False
        bodies.append(item)
    return bodies


def _bbox_method(body_state):
    """How the boxes were measured; with the tessellation check, how far a true extent may still exceed them."""
    state = body_state or {}
    result = {'bbox_method': state['bbox_method']} if state.get('bbox_method') else {}
    if state.get('bbox_uncertainty_mm') is not None:
        result['bbox_uncertainty_mm'] = rounded(state['bbox_uncertainty_mm'], 6)
    return result


def compact_context(data, components=None):
    """Summary of get_model_context; the component map is opt-in."""
    keep = ('mcp_version', 'document', 'revision', 'parameters', 'native_rebuild_state',
            'document_editable', 'document_edit_scope', 'activated', 'source', 'source_sha256', 'source_path',
            'source_bytes', 'source_parameters', 'reconciliation')
    result = {key: data[key] for key in keep if key in data}
    if (data.get('memory') or {}).get('warning'):
        result['memory'] = data['memory']
    if (data.get('server') or {}).get('code_changed_since_start'):
        # Worth the space only when it matters: the running process is older than its source.
        result['server'] = data['server']
    result['bodies'] = compact_bodies(data.get('body_state'))
    result.update(_bbox_method(data.get('body_state')))
    corrected = [item for item in (data.get('body_state') or {}).get('extent_disagreements') or []
                 if float(item.get('delta_mm') or 0) > .02]
    if corrected:
        # The boxes carry the corrected values; this says where GetExtremePoint alone was wrong.
        result['extent_corrections'] = rounded(corrected, 4)
    mapping = data.get('components')
    if mapping is not None:
        result['component_count'] = len(mapping)
        if components:
            result['components'] = {name: mapping[name] for name in components if name in mapping}
            unknown = [name for name in components if name not in mapping]
            if unknown:
                result['unknown_components'] = unknown
    compatibility = data.get('edit_compatibility')
    if compatibility is not None:
        checked = compatibility.get('inventory_checked')
        # An explicit inventory check is a requested answer; keep it whole.
        result['edit_compatibility'] = compatibility if checked else {'status': compatibility.get('status')}
    result['detail'] = 'summary'
    return result


def compact_images(images):
    return [{'view': item.get('view'), 'path': item.get('path')} for item in images or []]


def compact_working_view(view):
    if not isinstance(view, dict):
        return view
    return {'verified': True} if view.get('verified') else view


def compact_mutation(data):
    """Answer of create/edit: what changed and what the next call needs."""
    mapping = data.get('components') or {}
    keep = ('status', 'document', 'committed_document', 'revision', 'program_hash', 'source_sha256', 'code_path',
            'edit_strategy', 'updated_curve_count', 'changed_source_lines', 'patch_applied', 'history_depth',
            'rebuild_mode', 'accepted_warnings', 'memory',
            'acceptance', 'timings_ms', 'elapsed_sec', 'activated', 'native_mutation_started')
    result = {key: data[key] for key in keep if key in data}
    parameters = data.get('parameters')
    if parameters is None and data.get('program_parameters'):
        parameters = {name: item['value'] for name, item in data['program_parameters'].items()}
    result['parameters'] = parameters
    result['bodies'] = compact_bodies(data.get('body_state'))
    result.update(_bbox_method(data.get('body_state')))
    created = data.get('status') == 'NATIVE_GEOMETRY_CREATED'
    rebuilt = list(data.get('rebuilt_components') or [])
    added = list(mapping) if created else list(data.get('added_components') or [])
    result.update(rebuilt_components=[] if created else rebuilt, added_components=added,
                  removed_components=list(data.get('removed_components') or []),
                  preserved_count=(0 if created else
                                   len(data['preserved_components']) if 'preserved_components' in data
                                   else len(mapping)),
                  component_count=len(mapping))
    if 'updated_components' in data:
        # Definition edits rebuild nothing yet change these components and their dependents.
        result['updated_components'] = list(data['updated_components'])
    if 'changed_bodies' in data:
        result['changed_bodies'] = rounded(data['changed_bodies'], 4)
    if data.get('auto_saved'):
        result['auto_saved'] = data['auto_saved']
    if data.get('appearance'):
        report = data['appearance']
        result['appearance'] = {key: report[key] for key in ('faces_painted', 'faces_total', 'mirror_copied',
                                                            'mirror_unmatched', 'write_failed_count',
                                                            'rules_without_faces', 'error') if report.get(key)}
    if data.get('added_parameters'):
        result['added_parameters'] = data['added_parameters']
    if data.get('obsolete_features_removed'):
        result['obsolete_features_removed_count'] = len(data['obsolete_features_removed'])
    changed = [name for name in dict.fromkeys(rebuilt + ([] if created else added)) if name in mapping]
    if changed and len(changed) <= MAX_CHANGED_RECORDS:
        result['components'] = {name: compact_component(mapping[name]) for name in changed[:MAX_COMPONENT_RECORDS]}
        if len(changed) > MAX_COMPONENT_RECORDS:
            result['components_not_listed'] = len(changed) - MAX_COMPONENT_RECORDS
    if not created and data.get('changed_bodies') is not None and len(result['bodies']) > MAX_LISTED_BODIES:
        # An edit lists the bodies it changed; get_model_context has the others.
        names = {item.get('body') for item in data['changed_bodies']}
        result['body_count'] = len(result['bodies'])
        result['bodies'] = [body for body in result['bodies'] if body['name'] in names]
    if isinstance(result.get('timings_ms'), dict):
        result['timings_ms'] = compact_timings(result['timings_ms'])
    result['warnings'] = data.get('warnings') or []
    result['images'] = compact_images(data.get('images'))
    result['working_view'] = compact_working_view(data.get('working_view'))
    return result


MAX_COMPONENT_RECORDS = 4
MAX_LISTED_BODIES = 6
COMPONENT_KEYS = ('kind', 'bodies', 'consumed_by', 'face_count', 'split_at', 'recipe', 'status')


def compact_component(record):
    if not isinstance(record, dict):
        return record
    return {key: record[key] for key in COMPONENT_KEYS if key in record}


def compact_timings(timings, top=4):
    """Total and the slowest phases; per-component timings stay in the full answer."""
    phases = {key: value for key, value in timings.items() if isinstance(value, (int, float)) and key != 'total'}
    slowest = dict(sorted(phases.items(), key=lambda item: -item[1])[:top])
    return {'total': timings.get('total', sum(phases.values())), **slowest}


def compact_analysis(data):
    nodes = data.get('nodes') or []
    counts = collections.Counter(node['kind'] for node in nodes)
    result = {'status': data.get('status'),
              'parameters': {name: item['value'] for name, item in (data.get('parameters') or {}).items()},
              'node_count': len(nodes), 'nodes_by_kind': dict(counts.most_common()),
              'program_hash': data.get('program_hash'), 'stdout': data.get('stdout', '')}
    if len(nodes) <= MAX_LISTED_COMPONENTS:
        result['components'] = [node['id'] for node in nodes]
    else:
        # A large program lists its final components (those no later component consumes), not every name.
        consumed = {seed for node in nodes for seed in (node.get('geometry') or {}).get('seeds') or []
                    if node.get('kind') not in {'mirror', 'pattern'}}
        final = [node['id'] for node in nodes if node['id'] not in consumed]
        result['components'] = final[:MAX_LISTED_COMPONENTS]
        result['components_listed'] = (f'final components only ({min(len(final), MAX_LISTED_COMPONENTS)} of '
                                        f'{len(nodes)}); get_model_context(components=[...]) for any other')
    if data.get('appearances'):
        result['appearance_rules'] = len(data['appearances'])
    for key in ('plan', 'changed_source_lines', 'patch_applied', 'document', 'source_sha256',
                'embedded_source_sha256', 'code_path', 'source_diff', 'changed_components', 'accepted_warnings',
                'draft', 'component_count', 'max_components', 'remaining_components', 'expanded_complexity'):
        if key in data:
            result[key] = data[key]
    if 'expanded_complexity' in result:
        from .shape_limits import EXPANSION_WARNING
        estimate = result.pop('expanded_complexity')['estimated_created_body_instances']
        if estimate > EXPANSION_WARNING:
            result['expanded_complexity'] = {'estimated_created_body_instances': estimate}
    if data.get('warnings'):
        result['warnings'] = data['warnings']
    if data.get('images'):
        result['images'] = [{key: item[key] for key in ('view', 'path', 'px_per_mm', 'origin_px') if key in item}
                            for item in data['images']]
    estimated = (data.get('draft') or {}).get('estimated') or []
    if estimated:
        # The draft only bounds these bodies: a native preview of just them settles the doubt in seconds.
        result['preview_hint'] = {'tool': 'execute_model_code',
                                  'arguments': {'mode': 'preview', 'components': list(estimated)[:16]},
                                  'why': 'estimated bodies are upper bounds in the draft; preview builds them natively '
                                         'in a temporary part (pass the same code, code_path or document_path)'}
    return result


BODY_KEYS = ('name', 'bbox', 'dimensions_mm', 'volume', 'surface_area', 'face_count', 'surface_types', 'visible')
MAX_THIN_SPOTS = 3


def compact_body(body):
    result = {key: body[key] for key in BODY_KEYS if key in body and body[key] is not None}
    components = [item.get('name') for item in body.get('components') or [] if isinstance(item, dict)]
    if components:
        result['components'] = components[:8]
    if isinstance(body.get('kernel_health'), dict):
        result['kernel_passed'] = body['kernel_health'].get('passed')
    return rounded(result, 4)


def compact_printability(facts):
    """Support in full; walls in full only where a body fails or has thin places, the rest as names."""
    result = {key: facts[key] for key in ('min_wall_mm', 'walls_passed', 'print_scale', 'accept') if key in facts}
    support = dict(facts.get('support') or {})
    if isinstance(support.get('near_resting_bodies'), list):
        support['near_resting_bodies'] = support['near_resting_bodies'][:6]
    result['support'] = support
    walls, passed = [], []
    for wall in facts.get('walls') or []:
        if wall.get('passed') is True and not wall.get('thin_spots'):
            passed.append(wall.get('body'))
            continue
        item = {key: wall[key] for key in ('body', 'passed', 'min_thickness_mm', 'min_thickness_print_mm', 'at_mm',
                                           'thin_area_mm2', 'sharp_edge_area_mm2', 'error') if key in wall}
        spots = wall.get('thin_spots') or []
        if spots:
            item['thin_spots'] = spots[:MAX_THIN_SPOTS]
            if len(spots) > MAX_THIN_SPOTS or wall.get('thin_spot_count'):
                item['thin_spot_count'] = wall.get('thin_spot_count', len(spots))
        if wall.get('accepted_spots'):
            item['accepted_spot_count'] = wall.get('accepted_spot_count', len(wall['accepted_spots']))
        walls.append(item)
    result['walls'] = walls
    result['bodies_passed'] = passed
    return result


def compact_inspection(data, arguments=None):
    """Only what was asked: the checks requested, body facts on demand (bodies=[...] or no check).

    Without the call arguments (a direct call, not a tool answer) the body facts stay as measured.
    """
    result = dict(data)
    if arguments is not None:
        checks = (bool(data.get('body_pairs')) or 'printability' in data or bool(data.get('sections'))
                  or 'tessellation' in data or 'delivery_check' in data)
        bodies = data.get('bodies') or []
        wanted = arguments.get('bodies')
        if wanted is not None or checks:
            chosen = set(wanted or [])
            result['bodies'] = [compact_body(body) for body in bodies if body.get('name') in chosen]
            result['body_count'] = len(bodies)
            if not wanted:
                result['note'] = 'bodies=[names] adds body facts; verbose=true returns everything'
        else:
            result['bodies'] = [compact_body(body) for body in bodies]
    if 'printability' in data:
        result['printability'] = compact_printability(data['printability'])
    for key in ('sections', 'body_pairs'):
        if not result.get(key):
            result.pop(key, None)
    pairs = [dict(pair) for pair in data.get('body_pairs') or []]
    shared = {}
    for key in PAIR_SHARED:
        values = [pair[key] for pair in pairs if key in pair]
        # State a method once only when every pair that reports it agrees.
        if values and all(value == values[0] for value in values):
            shared[key] = values[0]
            for pair in pairs:
                pair.pop(key, None)
    slack = [pair['clearance_check'].get('numeric_slack_mm') for pair in pairs if pair.get('clearance_check')]
    if slack and all(value == slack[0] for value in slack):
        shared['numeric_slack_mm'] = slack[0]
        for pair in pairs:
            if pair.get('clearance_check'):
                pair['clearance_check'] = {k: v for k, v in pair['clearance_check'].items()
                                           if k != 'numeric_slack_mm'}
    for pair in pairs:
        if pair.get('errors') == []:
            del pair['errors']
    if pairs:
        result['body_pairs'] = pairs
        result['body_pair_methods'] = shared
    return rounded(result)


def compact_export(data):
    """Delivery answer: where the files are and what was accepted; protocols stay in the manifest."""
    keep = ('status', 'directory', 'manifest', 'manifest_sha256', 'acceptance', 'document_path', 'revision',
            'source_preserved', 'replaced_previous_delivery', 'timings_ms', 'preflight_cache', 'activated')
    result = {key: data[key] for key in keep if key in data}
    files = []
    for item in data.get('files') or []:
        entry = {key: item[key] for key in ('path', 'kind', 'body', 'size_bytes') if key in item}
        triangles = (item.get('inspection') or {}).get('triangles')
        if triangles is not None:
            entry['triangles'] = triangles
        if item.get('cleanup'):
            entry['mesh_cleanup'] = bool(item['cleanup'].get('repair_performed', True))
        files.append(entry)
    result['files'] = files
    # Not "details": the server reads data.details as the dictionary of a failed call.
    result['note'] = 'manifest.json holds every inspection protocol; verbose=true returns them here'
    return result


def compact_observation(data):
    """Observation answer: the images and the few body facts worth reading beside them."""
    keep = ('document', 'revision', 'directory', 'components', 'bbox_method', 'acceptance', 'activated')
    result = {key: data[key] for key in keep if key in data}
    result['bbox_mm'] = rounded(data.get('bbox_mm'), 1)
    result['bodies'] = [{'name': body.get('name'), 'face_count': body.get('face_count'),
                         'bbox': rounded(body.get('bbox'), 1),
                         **({'surface_types': body['surface_types']} if body.get('surface_types') else {})}
                        for body in data.get('bodies') or []]
    result['images'] = [{key: item[key] for key in ('view', 'path', 'sha256', 'direction', 'up', 'crop_px', 'kind')
                         if key in item}
                        for item in data.get('images') or []]
    if data.get('sections'):
        result['sections'] = rounded(data['sections'], 4)
    for key in ('highlight_not_found', 'highlight_note'):
        if data.get(key):
            result[key] = data[key]
    return result


FINDING_KEYS = ('number', 'kind', 'status', 'center_mm', 'bbox_mm', 'area_mm2', 'mean_angle_deg', 'distance_mean_mm',
                'within_tolerance_share', 'turn_deg', 'hint', 'mean_signed_mm', 'mean_shift_mm', 'max_shift_mm',
                'matched_share', 'sliced_along', 'body', 'surface_components')
COMPACT_FINDINGS = 8
COMPACT_CLUSTERS = 6


def _compact_finding(item):
    result = {key: item[key] for key in FINDING_KEYS if key in item and item[key] not in (None, [], '')}
    nearby = item.get('nearby_components') or []
    if nearby:
        result['nearby_components'] = [entry['component'] for entry in nearby[:3]]
    profile = (item.get('profile') or {}).get('rows')
    if profile:
        rows = profile if len(profile) <= 4 else [profile[i] for i in (0, len(profile) // 3,
                                                                       2 * len(profile) // 3, -1)]
        result['profile'] = {'axes': item['profile']['axes'], 'rows': rows}
    return rounded(result, 3)


def _compact_cluster(item):
    keys = ('number', 'kind', 'center_mm', 'bbox_mm', 'area_mm2', 'max_depth_mm', 'mean_depth_mm', 'body',
            'surface_components', 'threshold_mm')
    result = {key: item[key] for key in keys if key in item and item[key] not in (None, [])}
    nearby = item.get('nearby_components') or []
    if nearby:
        result['nearby_components'] = [entry['component'] for entry in nearby[:3]]
    return rounded(result, 3)


def compact_mesh_comparison(data):
    """compare_mesh answer: statistics, the worst findings and clusters, images and the details file."""
    keep = ('document_path', 'revision', 'tolerance_mm', 'within_tolerance_share', 'model_to_reference',
            'reference_to_model', 'normal', 'cluster_counts', 'finding_counts', 'accepted', 'delta_vs_baseline',
            'fitted_alignment', 'details_path', 'details_error', 'activated')
    result = {key: data[key] for key in keep if key in data}
    if data.get('creases'):
        result['creases'] = {key: data['creases'][key] for key in
                             ('matched_share', 'mean_shift_mm', 'p95_shift_mm', 'lines', 'lines_by_status',
                              'extra_lines', 'shift_threshold_mm') if key in data['creases']}
    if data.get('max_location'):
        result['max_location'] = {side: {key: value for key, value in item.items()
                                         if key in ('at_mm', 'deviation_mm', 'body', 'surface_components')}
                                  for side, item in data['max_location'].items()}
    result['findings'] = [_compact_finding(item) for item in (data.get('findings') or [])[:COMPACT_FINDINGS]]
    result['clusters'] = [_compact_cluster(item) for item in (data.get('clusters') or [])[:COMPACT_CLUSTERS]]
    if data.get('sections'):
        result['sections'] = {'note': 'station table in details_path (sections)',
                              'stations': len(data['sections'].get('stations') or [])}
    delta = result.get('delta_vs_baseline')
    if isinstance(delta, dict):
        result['delta_vs_baseline'] = {key: (value[:3] if isinstance(value, list) else value)
                                       for key, value in delta.items()}
    result['images'] = compact_images(data.get('images'))
    if data.get('extra_images'):
        result['extra_images'] = compact_images(data['extra_images'])
    timings = data.get('timings_ms') or {}
    result['timings_ms'] = {'total': timings.get('total')}
    result['note'] = 'details_path holds every cluster, finding, crease line and section; verbose=true returns them here'
    return rounded(result, 4)


def compact_response(name, arguments, result):
    """Apply the compact form of one shape tool to a complete service result."""
    data = result.get('data')
    if not isinstance(data, dict):
        return result
    arguments = arguments or {}
    if name == 'get_model_context' and result.get('success'):
        if arguments.get('detail', 'summary') == 'full':
            return result
        compact = compact_context(data, arguments.get('components'))
    elif name == 'execute_model_code' and result.get('success'):
        if data.get('status') == 'PROGRAM_VALIDATED':
            compact = compact_analysis(data)
        elif data.get('status') in {'NATIVE_GEOMETRY_CREATED', 'NATIVE_GEOMETRY_UPDATED',
                                    'NATIVE_GEOMETRY_REVERTED'}:
            compact = compact_mutation(data)
        else:
            return result
    elif name == 'inspect_model' and result.get('success'):
        compact = compact_inspection(data, arguments)
    elif name == 'export_model' and result.get('success'):
        compact = compact_export(data)
    elif name == 'observe_model' and result.get('success'):
        compact = compact_observation(data)
    elif name == 'compare_mesh' and result.get('success'):
        compact = compact_mesh_comparison(data)
    else:
        return result
    return {**result, 'data': compact}
