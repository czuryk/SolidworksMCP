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


def _without_face_ids(value):
    """value without the persistent face ids anywhere in it (an extrude ending at a face keeps one in its extrude
    record next to face_point)."""
    if isinstance(value, dict):
        return {key: _without_face_ids(item) for key, item in value.items() if key != 'face_id'}
    if isinstance(value, list):
        return [_without_face_ids(item) for item in value]
    return value


def _context_record(record):
    """A component record for the summary. A split region keeps the frame and the polygons of its outline for its
    colours (found in the MCP check of 6.40: about 130 points for a ring): the summary says how many loops it has,
    detail='full' returns them. An extrude ending at a face keeps the persistent id of that face in its extrude
    record, about 700 characters of base64 that no caller can use (found in the MCP check of car-body-lite, eight such
    extrudes in one part; the first fix of 6.43.0rc3 looked for it at the top of the record only): the summary leaves
    it out, face_point says where the face is."""
    if not isinstance(record, dict):
        return record
    trimmed = _without_face_ids(record)
    if record.get('output') != 'region':
        return trimmed
    trimmed = {key: value for key, value in trimmed.items() if key not in ('frame', 'polygons')}
    trimmed['outline_loops'] = len(record.get('polygons') or [])
    return trimmed


# What the summary keeps of a component of an assembly (AS1); state fields only when they say something.
ASSEMBLY_SUMMARY_FIELDS = ('name', 'file', 'at', 'rotate', 'fixed')


def compact_assembly(assembly, components=None):
    """The assembly part of a get_model_context summary: every component (at most 64) with its placement and fixed
    state, the suppression, visibility and solve state only when unusual; components=[names] adds their full
    records; mates with their errors."""
    records = []
    for record in assembly.get('components') or []:
        item = {key: record[key] for key in ASSEMBLY_SUMMARY_FIELDS if key in record}
        if record.get('suppression') not in (None, 'resolved'):
            item['suppression'] = record['suppression']
        if record.get('visible') is False:
            item['visible'] = False
        if record.get('constrained') in ('over_defined', 'no_solution'):
            item['constrained'] = record['constrained']
        if record.get('children'):
            # AS5: a subassembly names what is inside it; components=[name] gives the placements.
            item['children'] = [child['name'] for child in record['children']]
        if record.get('solving') == 'flexible':
            # 6.46.0rc33: a flexible subassembly solves its own mates here (set_flexible); rigid is the default.
            item['solving'] = 'flexible'
        records.append(item)
    result = {key: assembly[key] for key in ('revision', 'component_count', 'nested_components', 'files',
                                             'free_components') if key in assembly}
    result['components'] = records[:64]
    if len(records) > 64:
        result['components_not_listed'] = len(records) - 64
    result['mates'] = [{key: mate[key] for key in ('name', 'type', 'error', 'warning', 'code_name') if key in mate}
                       for mate in assembly.get('mates') or []][:64]
    if components:
        by_name = {record['name']: record for record in assembly.get('components') or []}
        result['component_records'] = {name: by_name[name] for name in components if name in by_name}
        unknown = [name for name in components if name not in by_name]
        if unknown:
            result['unknown_components'] = unknown
    return result


def compact_context(data, components=None):
    """Summary of get_model_context; the component map is opt-in."""
    keep = ('mcp_version', 'document', 'revision', 'parameters', 'native_rebuild_state',
            'document_editable', 'document_edit_scope', 'activated', 'source', 'source_sha256', 'source_path',
            'source_bytes', 'source_parameters', 'reconciliation', 'part_color')
    result = {key: data[key] for key in keep if key in data}
    if data.get('warnings'):
        # MCP check of 6.46.0rc58: FOOTPRINT_SOURCE_CHANGED (R-10) never reached the default summary.
        result['warnings'] = data['warnings']
        if data.get('footprint_sources_changed'):
            result['footprint_sources_changed'] = data['footprint_sources_changed']
        if data.get('includes_changed'):
            result['includes_changed'] = data['includes_changed']
    if (data.get('memory') or {}).get('warning'):
        result['memory'] = data['memory']
    if (data.get('server') or {}).get('code_changed_since_start'):
        # Worth the space only when it matters: the running process is older than its source.
        result['server'] = data['server']
    if isinstance(data.get('assembly'), dict):
        result['assembly'] = compact_assembly(data['assembly'], components)
        result['detail'] = 'summary'
        return result
    result['bodies'] = compact_bodies(data.get('body_state'))
    result.update(_bbox_method(data.get('body_state')))
    if data.get('kernel_faults'):
        # R7: a body the kernel rejects breaks every Boolean with it; name it in the summary with the repair.
        result['kernel_faults'] = data['kernel_faults'][:16]
        result['kernel_check'] = data.get('kernel_check')
    elif (data.get('kernel_check') or {}).get('error'):
        result['kernel_check'] = data['kernel_check']
    surfaces = (data.get('body_state') or {}).get('surface_bodies')
    if surfaces:
        # Sheets are no solids (not in bodies) and usually hidden: name them so they are not missed.
        result['surface_bodies'] = surfaces[:32]
    corrected = [item for item in (data.get('body_state') or {}).get('extent_disagreements') or []
                 if float(item.get('delta_mm') or 0) > .02]
    if corrected:
        # The boxes carry the corrected values; this says where GetExtremePoint alone was wrong.
        result['extent_corrections'] = rounded(corrected, 4)
    mapping = data.get('components')
    if mapping is not None:
        result['component_count'] = len(mapping)
        if components:
            result['components'] = {name: _context_record(mapping[name]) for name in components if name in mapping}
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
            'acceptance', 'timings_ms', 'elapsed_sec', 'activated', 'native_mutation_started',
            # Which validation ran and where the time went.
            'validation', 'overhead', 'mesh_check',
            # The cuts a second run built anew because the first left a crumb (automation/boolean_crumbs).
            'built_again',
            # H-10: the part a create with replace=true moved into the history. What a resumed create kept.
            'replaced', 'resumed',
            # Megabytes of the file and faces of the part, before and after.
            'file_mb', 'faces',
            # The colour of the whole part a program gives, or a replaced part had.
            'part_color')
    result = {key: data[key] for key in keep if key in data}
    if (data.get('record') or {}).get('share', 0) >= RECORD_WORTH_SAYING:
        result['record'] = data['record']            # How much of its room the record of the part takes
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
    if data.get('colour_rules'):
        result['colour_rules'] = data['colour_rules']
    # model.folder and in-place edits (6.46.0rc66): where the components were built, components moved in the program
    # order (built again at their new place), and the folders kept, made and deleted.
    if data.get('placement'):
        result['placement'] = data['placement']
    if data.get('moved_components'):
        result['moved_components'] = data['moved_components']
    if data.get('folders'):
        result['folders'] = data['folders']
    if data.get('added_parameters'):
        result['added_parameters'] = data['added_parameters']
    if data.get('removed_parameters'):
        result['removed_parameters'] = data['removed_parameters']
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
RECORD_WORTH_SAYING = .1     # the record of a part takes this share of its room: answers name it
MAX_LISTED_BODIES = 6
COMPONENT_KEYS = ('kind', 'bodies', 'sheets', 'consumed_by', 'face_count', 'split_at', 'recipe', 'status')


def compact_component(record):
    if not isinstance(record, dict):
        return record
    # Surface bodies only where a component has them (a sheet left at the end), not an empty list everywhere.
    return {key: record[key] for key in COMPONENT_KEYS if key in record and (key != 'sheets' or record[key])}


SLOW_COMPONENT_MS = 1000     # A component that took less is not worth a line.


def compact_timings(timings, top=4):
    """Total and the slowest phases; per-component timings stay in the full answer."""
    phases = {key: value for key, value in timings.items() if isinstance(value, (int, float)) and key != 'total'}
    slowest = dict(sorted(phases.items(), key=lambda item: -item[1])[:top])
    # Which components SolidWorks spent the time on, not only which phase.
    components = {name: value for name, value in (timings.get('components') or {}).items()
                  if isinstance(value, (int, float)) and value >= SLOW_COMPONENT_MS}
    worst = dict(sorted(components.items(), key=lambda item: -item[1])[:5])
    return {'total': timings.get('total', sum(phases.values())), **slowest,
            **({'slowest_components': worst} if worst else {})}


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
        from .shape_freeform import HELPER_KINDS, SHEET_KINDS, SWEPT_KINDS, node_consumes
        consumed = set()
        for node in nodes:
            geometry = node.get('geometry') or {}
            seeds = geometry.get('seeds') or []
            if node.get('kind') == 'extrude' or node.get('kind') in SHEET_KINDS | SWEPT_KINDS:
                # An extrude consumes its outline and the scope of a cut or join, not its end body or face host;
                # a surface its outline, knitted or thickened sheets or cut target, never its curves.
                consumed.update(node_consumes(node))
            elif node.get('kind') not in {'mirror', 'pattern'} | HELPER_KINDS:
                consumed.update(seeds)
        final = [node['id'] for node in nodes if node['id'] not in consumed and node.get('kind') not in HELPER_KINDS]
        result['components'] = final[:MAX_LISTED_COMPONENTS]
        result['components_listed'] = (f'final components only ({min(len(final), MAX_LISTED_COMPONENTS)} of '
                                        f'{len(nodes)}); get_model_context(components=[...]) for any other')
    if data.get('appearances'):
        result['appearance_rules'] = len(data['appearances'])
    if data.get('includes'):
        result['includes'] = [item['path'] for item in data['includes']]
    if (data.get('folders') or {}).get('pieces'):
        # model.folder (6.46.0rc66): the folders of the tree in program order, with how many components each holds.
        result['folders'] = [{'name': piece['name'], **({'parent': piece['parent']} if piece['parent'] else {}),
                              'components': len(piece['components']),
                              **({'first': piece['components'][0], 'last': piece['components'][-1]}
                                 if piece['components'] else {})}
                             for piece in data['folders']['pieces']][:64]
    for key in ('plan', 'faces', 'changed_source_lines', 'patch_applied', 'parameters_applied', 'document', 'source_sha256',
                'embedded_source_sha256', 'code_path', 'source_diff', 'changed_components', 'accepted_warnings',
                'draft', 'component_count', 'max_components', 'remaining_components', 'expanded_complexity'):
        if key in data:
            result[key] = data[key]
    if (data.get('record') or {}).get('share', 0) >= RECORD_WORTH_SAYING:
        result['record'] = data['record']            # How much of its room the record of the part will take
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
    result = {key: facts[key] for key in ('min_wall_mm', 'walls_passed', 'print_scale', 'accept', 'up', 'up_others',
                                          'frame') if key in facts}

    def short(support):
        support = dict(support or {})
        if isinstance(support.get('near_resting_bodies'), list):
            support['near_resting_bodies'] = support['near_resting_bodies'][:6]
        return support

    if facts.get('support') or not isinstance(facts.get('support_by_body'), dict):
        # With up_by_body every body stands on its own (support_by_body): no empty support beside it.
        result['support'] = short(facts.get('support'))
    if isinstance(facts.get('support_by_body'), dict):
        # H-13 (MCP check of 6.46.0rc58): each body printed its own way stands on its own.
        result['support_by_body'] = {name: short(item) for name, item in facts['support_by_body'].items()}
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
    if 'overhangs' in facts:
        # V5: the bodies that need support with their largest spots; the others as names.
        hanging, free = [], []
        for item in facts.get('overhangs') or []:
            if item.get('needs_support') is False and not item.get('bridges'):
                free.append(item.get('body'))
                continue
            entry = {key: item[key] for key in ('body', 'needs_support', 'overhang_area_mm2', 'overhang_percent',
                                                'resting_on_bodies_mm2', 'undercut_area_mm2', 'spot_count', 'error')
                     if key in item}
            if item.get('bridges'):
                # H-13: spans printed as bridges, not on support.
                entry['bridges'] = item['bridges'][:3]
            if item.get('spots'):
                entry['spots'] = item['spots'][:3]
            hanging.append(entry)
        if facts.get('narrow_slots'):
            result['min_slot_mm'] = facts['min_slot_mm']
            result['narrow_slots'] = [{**item, 'spots': item['spots'][:3],
                                       **({'spot_count': item.get('spot_count', len(item['spots']))}
                                          if len(item['spots']) > 3 else {})} for item in facts['narrow_slots']]
        result['overhang_deg'] = facts.get('overhang_deg')
        result['overhangs'] = hanging
        result['no_overhang_bodies'] = free
    return result


def compact_inspection(data, arguments=None):
    """Only what was asked: the checks requested, body facts on demand (bodies=[...] or no check).

    Without the call arguments (a direct call, not a tool answer) the body facts stay as measured.
    """
    result = dict(data)
    if data.get('kind') == 'assembly':
        # AS2: an assembly answers its components, interference and body_pairs as measured. 6.46.0rc15: a motion
        # answers its summary and the span of its positions, as a motion check of a program does.
        motion = data.get('motion')
        if isinstance(motion, dict) and isinstance(motion.get('positions'), list) and motion['positions']:
            from .automation.motion_rules import span
            result['motion'] = {**motion, 'positions': span([row['position'] for row in motion['positions']]),
                                'note': 'verbose=true lists every position'}
        return result
    motion = data.get('motion')
    if isinstance(motion, dict) and isinstance(motion.get('joints'), list):
        # The joints of a part answer their summaries and the span of
        # their positions.
        from .automation.motion_rules import span
        result['motion'] = {**motion, 'joints': [{**joint, 'positions': span([row['position'] for row in joint['positions']])}
                                                if isinstance(joint.get('positions'), list) and joint['positions'] else joint
                                                for joint in motion['joints']],
                            'note': 'verbose=true lists every position'}
    if arguments is not None:
        checks = (bool(data.get('body_pairs')) or 'printability' in data or bool(data.get('sections'))
                  or 'tessellation' in data or 'delivery_check' in data or 'interference' in data
                  or 'insertion' in data or 'smoothness' in data or 'motion' in data)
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
    if isinstance(data.get('smoothness'), dict):
        from .automation.surface_checks import compact_smoothness
        result['smoothness'] = compact_smoothness(data['smoothness'])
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


COMPACT_FILES = 12
COMPACT_NAMES = 8
COMPACT_ABOVE = 64          # bodies: a delivery up to the old limit of export_model answers as before (review of rc30)


def compact_export(data):
    """Delivery answer: where the files are and what was accepted; protocols stay in the manifest."""
    keep = ('status', 'directory', 'manifest', 'manifest_sha256', 'acceptance', 'document_path', 'revision',
            'source_preserved', 'replaced_previous_delivery', 'timings_ms', 'preflight_cache', 'activated',
            'stl_backend', 'stl_batch', 'kind', 'component_count', 'parts',
            # The print files in brief.
            'print', 'publish', 'warnings')
    result = {key: data[key] for key in keep if key in data}
    files = []
    for item in data.get('files') or []:
        entry = {key: item[key] for key in ('path', 'kind', 'body', 'part', 'size_bytes') if key in item}
        triangles = (item.get('inspection') or {}).get('triangles')
        if triangles is not None:
            entry['triangles'] = triangles
        # Seconds SolidWorks (or the deprecated reader) took to write this body, every attempt
        # included: the A/B measure. A retried body says how it was finally written.
        seconds = item.get('stl_sec', (item.get('tessellation') or {}).get('elapsed_sec'))
        if seconds is not None:
            entry['stl_sec'] = round(float(seconds), 3)
        retried = (item.get('inspection') or {}).get('retessellated')
        if retried:
            entry['retessellated'] = {key: retried[key] for key in ('selection', 'deviation_mm', 'angle_tolerance_deg')
                                      if key in retried}
        if item.get('cleanup'):
            entry['mesh_cleanup'] = bool(item['cleanup'].get('repair_performed', True))
        files.append(entry)
    # R-03: the print STL are counted in print, every one is in the manifest.
    files = [entry for entry in files if entry.get('kind') != 'print_stl']
    if sum(1 for entry in files if entry.get('kind') == 'stl') > COMPACT_ABOVE:
        # A delivery of 70 bodies listed 70 STL files and 70 checked body names (6.46.0rc30): the first ones and
        # the counts here, every file in the manifest. Retried or cleaned meshes are always listed. Only above the
        # 64 bodies export_model took before max_bodies: a part of 11 bodies lists its files as before.
        listed = [entry for entry in files if entry.get('kind') != 'stl'
                  or entry.get('retessellated') or 'mesh_cleanup' in entry]
        for entry in files:
            if len(listed) >= COMPACT_FILES:
                break
            if entry not in listed:
                listed.append(entry)
        result['files_count'] = {'total': len(files), 'listed': len(listed),
                                 'stl': sum(1 for entry in files if entry.get('kind') == 'stl')}
        files = listed
    cache = result.get('preflight_cache')
    if isinstance(cache, dict):
        for key in ('kernel_checked', 'kernel_reused'):
            names = cache.get(key)
            if isinstance(names, list) and len(names) > COMPACT_ABOVE:
                cache = {**cache, key: names[:COMPACT_NAMES], key + '_count': len(names)}
        result['preflight_cache'] = cache
    result['files'] = files
    # Not "details": the server reads data.details as the dictionary of a failed call.
    result['note'] = 'manifest.json holds every inspection protocol; verbose=true returns them here'
    return result


def compact_observation(data):
    """Observation answer: the images and the few body facts worth reading beside them."""
    keep = ('document', 'revision', 'directory', 'components', 'bbox_method', 'acceptance', 'activated', 'display',
            'retried', 'auto_saved', 'components_without_bodies', 'arranged', 'compared')
    result = {key: data[key] for key in keep if key in data}
    result['bbox_mm'] = rounded(data.get('bbox_mm'), 1)
    if 'assembly_components' in data:
        # AS1: an assembly is shown by its components, each framed by copies of its bodies.
        found = data['assembly_components'] or []
        result['assembly_components'] = [{'name': item.get('name'), 'file': item.get('file'),
                                          'bbox': rounded(item.get('bbox'), 1),
                                          **({'shown_by_box': item['shown_by_box']} if item.get('shown_by_box') else {})}
                                         for item in found[:64]]
        if len(found) > 64:
            result['components_listed'] = f'64 of {len(found)}; verbose=true lists all'
    bodies = data.get('bodies') or []
    if 'bodies' in data or 'assembly_components' not in data:
        result['bodies'] = [{'name': body.get('name'), 'face_count': body.get('face_count'),
                             'bbox': rounded(body.get('bbox'), 1),
                             **({'surface_types': body['surface_types']} if body.get('surface_types') else {})}
                            for body in bodies[:64]]
    if len(bodies) > 64:
        result['bodies_listed'] = f'64 of {len(bodies)}; verbose=true lists all'
    result['images'] = []
    for item in data.get('images') or []:
        image = {key: item[key] for key in ('view', 'path', 'size_px', 'sha256', 'direction', 'up', 'crop_px', 'kind',
                                            'own_framing', 'frame_box_mm', 'asked_name', 'section', 'labels', 'labels_not_visible',
                                            'right_side') if key in item}
        if isinstance(item.get('mapping'), dict):
            # One formula for all frames (D1): px = centre_px + px_per_mm * [(p - centre_mm) . right, ... down].
            image['mapping'] = {key: value for key, value in item['mapping'].items() if key != 'formula'}
            result.setdefault('mapping_formula', item['mapping'].get('formula'))
        result['images'].append(image)
    if data.get('sections'):
        result['sections'] = rounded(data['sections'], 4)
    for key in ('highlight_not_found', 'highlight_note'):
        if data.get(key):
            result[key] = data[key]
    return result


FINDING_KEYS = ('number', 'kind', 'status', 'center_mm', 'bbox_mm', 'area_mm2', 'mean_angle_deg', 'distance_mean_mm',
                'within_tolerance_share', 'turn_deg', 'hint', 'mean_signed_mm', 'mean_shift_mm', 'max_shift_mm',
                'matched_share', 'sliced_along', 'body', 'component', 'surface_components')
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
            'component', 'surface_components', 'threshold_mm')
    result = {key: item[key] for key in keys if key in item and item[key] not in (None, [])}
    nearby = item.get('nearby_components') or []
    if nearby:
        result['nearby_components'] = [entry['component'] for entry in nearby[:3]]
    return rounded(result, 3)


def compact_mesh_comparison(data):
    """compare_mesh answer: statistics, the worst findings and clusters, images and the details file."""
    keep = ('document_path', 'revision', 'hidden_bodies_left_out', 'tolerance_mm', 'within_tolerance_share',
            'model_to_reference', 'reference_to_model', 'normal', 'cluster_counts', 'finding_counts', 'accepted',
            'delta_vs_baseline', 'fitted_alignment', 'details_path', 'details_error', 'activated',
            # An assembly or documents compared as one model.
            'model_scope')
    result = {key: data[key] for key in keep if key in data}
    if data.get('references'):
        # Several reference meshes: only what the model does not cover.
        from .reference_set import compact
        result['references'] = compact(data['references'])
    if data.get('reference_facets'):
        result['reference_facets'] = data['reference_facets']
    if data.get('model_scope'):
        result['bodies'] = data.get('bodies')
    if data.get('creases'):
        result['creases'] = {key: data['creases'][key] for key in
                             ('matched_share', 'mean_shift_mm', 'p95_shift_mm', 'lines', 'lines_by_status',
                              'extra_lines', 'shift_threshold_mm') if key in data['creases']}
    if data.get('max_location'):
        result['max_location'] = {side: {key: value for key, value in item.items()
                                         if key in ('at_mm', 'deviation_mm', 'body', 'component', 'surface_components')}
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
    if isinstance(data, dict) and data.get('kind') == 'assembly' and name == 'execute_model_code':
        # AS3: the answer of an assembly program is already compact.
        return result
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
    for key in ('foreign_activity', 'auto_saved', 'affected_assemblies'):
        # What another client changed is never compacted away. Nor what this server saved by itself or which open
        # assemblies the edit touched.
        if data.get(key) and isinstance(compact, dict):
            compact[key] = data[key]
    return {**result, 'data': compact}
