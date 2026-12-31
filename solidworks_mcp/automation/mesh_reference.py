"""Built bodies against a reference 3D mesh: deviation clusters, heat maps and sections.

The native bodies are tessellated on the STA inside one command scope; everything else is
numpy (mesh_compare). Each cluster names the program components there: the owners of the
model faces it lies on (from the native feature of each face) and, from the draft of the
embedded program, the components whose solids are nearest to it, cutters and consumed
components included.
"""

from __future__ import annotations

import time
from collections import Counter
from pathlib import Path

import numpy as np

from ..shape_program import ProgramError
from .com_utils import com_get, read_scope, typed

PRIMITIVES = {'revolve', 'prism', 'rounded_prism', 'tube', 'dome', 'ellipsoid', 'sectioned_solid', 'loft',
              'variable_tube', 'anchored_extrude', 'surface_patch', 'surface_panel', 'extrude',
              # Surfaces define the faces of a knit or a thickened solid; knit and cut_with_surface rank as Booleans.
              'boundary_surface', 'loft_surface', 'planar_surface', 'offset_surface', 'thicken',
              'revolve_outline', 'sweep', 'loft_outlines'}


def _target(automation, document_path, expected_revision, assembly=False):
    """Active document, record and revision; expected_revision is checked when given. assembly=True also takes an
    assembly: its record is None, its revision that of get_model_context."""
    from .shape_observation import activate_target, canonical_path, document_revision, require_target
    from .shape_parametric import read_record
    if not isinstance(document_path, str) or not Path(document_path).is_absolute():
        raise ProgramError('INVALID_PATH', 'document_path must be an absolute saved part path')
    if expected_revision:
        return require_target(automation, document_path, expected_revision, assembly=assembly)
    activate_target(automation, document_path)
    doc, error = automation.get_active_doc()
    if error or canonical_path(automation._get_doc_path(doc)) != canonical_path(document_path):
        raise ProgramError('DOCUMENT_MISMATCH', 'The requested part could not be activated')
    with read_scope(automation):
        if assembly and is_assembly(doc):
            from .assembly_reading import assembly_revision
            return doc, None, assembly_revision(automation, doc)
        record = read_record(doc)
        return doc, record, document_revision(doc, record)


def is_assembly(doc):
    try:
        return int(com_get(doc, 'GetType', default=0) or 0) == 2
    except Exception:
        return False


def assembled(meshes, bodies=None):
    """capture() of labelled meshes ('<component>:<body>' of an assembly, '<part file>:<body>' of documents)."""
    if bodies:
        unknown = sorted(set(bodies) - set(meshes))
        if unknown:
            raise ProgramError('UNKNOWN_BODY', 'No body labelled ' + ', '.join(unknown) + ' (labels: '
                               + ', '.join(sorted(meshes)[:12]) + ')', bodies=unknown)
        meshes = {name: meshes[name] for name in bodies}
    names = sorted(meshes)
    return {'triangles': np.vstack([meshes[name]['triangles'] for name in names]),
            'body': np.concatenate([np.full(len(meshes[name]['triangles']), i) for i, name in enumerate(names)]),
            'faces': np.concatenate([meshes[name]['faces'] for name in names]), 'bodies': names, 'hidden': [],
            'normals': np.vstack([meshes[name]['normals'] for name in names]), 'labelled': True}


def label_boxes(model):
    """{component: {'box': (low, high)}} of a labelled model: the box of the bodies of each component (or part)."""
    boxes = {}
    for index, name in enumerate(model['bodies']):
        points = model['triangles'][model['body'] == index].reshape(-1, 3)
        if not len(points):
            continue
        owner = name.rsplit(':', 1)[0]
        low, high = points.min(axis=0), points.max(axis=0)
        if owner in boxes:
            low, high = np.minimum(low, boxes[owner]['box'][0]), np.maximum(high, boxes[owner]['box'][1])
        boxes[owner] = {'box': (low, high)}
    return {name: {'box': (low.tolist(), high.tolist())} for name, entry in boxes.items()
            for low, high in [entry['box']]}


def compared_model(automation, document_path, expected_revision, bodies=None, documents=None):
    """(doc, record, revision, model, scope) of a comparison (R-07): the bodies of a part, of the visible components
    of an assembly in its coordinates (labelled '<component>:<body>', record None) or of the part at document_path
    with the parts of documents in one coordinate system ('<part file>:<body>'). scope {kind, documents?}."""
    from .native_mesh import assembly_meshes, documents_meshes
    from .shape_observation import canonical_path
    doc, record, revision = _target(automation, document_path, expected_revision, assembly=not documents)
    if is_assembly(doc):
        with read_scope(automation):
            model = assembled(assembly_meshes(automation, doc, detail=True), bodies)
        return doc, None, revision, model, {'kind': 'assembly'}
    if documents:
        if not isinstance(documents, list) or not all(isinstance(path, str) for path in documents):
            raise ProgramError('INVALID_ARGUMENT', 'documents is a list of absolute part paths')
        paths = [document_path] + [path for path in documents if canonical_path(path) != canonical_path(document_path)]
        meshes, revisions = documents_meshes(automation, paths, detail=True)
        return doc, None, revision, assembled(meshes, bodies), {
            'kind': 'documents', 'documents': [{'path': path, 'revision': revisions[path]} for path in paths]}
    return doc, record, revision, capture(automation, doc, revision, bodies), {'kind': 'part'}


def component_places(automation, doc, scope, model):
    """{component: {'part': file name, 'matrix': 3x4 rows (mm) or None}} of the compared model, for reference_meshes
    that name a component; None for one part."""
    if scope['kind'] == 'documents':
        return {name.rsplit(':', 1)[0]: {'part': name.rsplit(':', 1)[0], 'matrix': None} for name in model['bodies']}
    if scope['kind'] != 'assembly':
        return None
    from .assembly_reading import components as tree_components, transform_array
    from .motion_rules import affine
    places = {}
    from .assembly_reading import program_names
    written = {native: name for name, native in program_names(doc).items()}
    with read_scope(automation):
        for item in tree_components(automation, doc, recursive=True):
            try:
                name = str(com_get(item, 'Name2', default='') or '')
                part = Path(str(com_get(item, 'GetPathName', default='') or '')).stem
                places[name] = {'part': part, 'matrix': affine(transform_array(item)),
                                **({'name': written[name]} if name in written else {})}
            except Exception:
                continue                    # A suppressed component has no transform.
    return places


def _references(result, entries, labelled, model):
    """The coverage of every mesh of reference_meshes, with its name."""
    from ..reference_set import report
    components = sorted({name.rsplit(':', 1)[0] for name in model['bodies']}) if labelled else None
    result['references'] = report(entries, result.get('references') or {}, components)


def capture(automation, doc, revision, bodies=None):
    """Tessellated bodies: concatenated triangles with body and face index per triangle and the normals of the faces at
    their corners. Without bodies the visible ones; 'hidden' names the hidden bodies left out (a named body counts even
    when hidden)."""
    from .native_mesh import document_meshes, hidden_solid_names, mesh_cache_key
    with read_scope(automation):
        meshes = document_meshes(automation, doc, set(bodies) if bodies else None, detail=True,
                                 cache_key=mesh_cache_key(doc, revision))
        hidden = [] if bodies else hidden_solid_names(automation, doc)
    if bodies:
        unknown = sorted(set(bodies) - set(meshes))
        if unknown:
            raise ProgramError('UNKNOWN_BODY', 'No solid body named ' + ', '.join(unknown), bodies=unknown)
    names = sorted(meshes)
    triangles = np.vstack([meshes[name]['triangles'] for name in names])
    body = np.concatenate([np.full(len(meshes[name]['triangles']), i) for i, name in enumerate(names)])
    faces = np.concatenate([meshes[name]['faces'] for name in names])
    return {'triangles': triangles, 'body': body, 'faces': faces, 'bodies': names, 'hidden': hidden,
            'normals': np.vstack([meshes[name]['normals'] for name in names])}


def hidden_note(model):
    """{'hidden_bodies_left_out': [...]} for an answer whose model left hidden bodies out, else {}."""
    return {'hidden_bodies_left_out': model['hidden']} if model.get('hidden') else {}


def face_owners(automation, doc, record, wanted):
    """{(body name, face index): component} for a few faces, from the feature that made each face."""
    from .shape_parametric import feature_owners
    owners = feature_owners(((record or {}).get('native') or {}).get('ownership'))
    result = {}
    if not wanted:
        return result
    with read_scope(automation):
        by_name = {str(com_get(b, 'Name')): b for b in automation._get_solid_bodies(doc)}
        cache = {}
        for body_name, face_index in wanted:
            body = by_name.get(body_name)
            if body is None:
                continue
            if body_name not in cache:
                cache[body_name] = list(com_get(body, 'GetFaces') or [])
            faces = cache[body_name]
            if not 0 <= face_index < len(faces):
                continue
            try:
                feature = com_get(typed(faces[face_index], 'IFace2'), 'GetFeature')
                name = str(com_get(feature, 'Name')) if feature is not None else None
            except Exception:
                name = None
            if name:
                result[(body_name, face_index)] = owners.get(name, name)
    return result


def _chain(drafted, name):
    """The components a component's result passes through, in order, up to the final one."""
    chain, owner, seen = [], (drafted.get(name) or {}).get('consumed_by'), set()
    while owner and owner not in seen:
        seen.add(owner)
        chain.append(owner)
        owner = (drafted.get(owner) or {}).get('consumed_by')
    return chain


def _moved_bounds(item, steps):
    """Bounds of a drafted component after the given steps: ('place' | 'mirror' | 'scale', geometry)."""
    from ..shape_draft import _rotation, item_bounds
    from ..shape_motions import mirror_motion, mirror_plane, points as moved_points, scaling
    from ..shape_solids import mirrored_solid, solid_bounds
    if not steps:
        return item_bounds(item)
    if item.get('solid') is not None:
        solid = item['solid']
        for kind, value in steps:
            if kind == 'place':
                solid = solid.transform(np.column_stack([_rotation(value['rotation']),
                                                         np.asarray(value['origin'], float)]))
            elif kind == 'scale':
                solid = solid.transform(scaling(value['factors'], value['about']))
            else:
                solid = mirrored_solid(solid, *mirror_plane(value))
        return solid_bounds(solid)
    if not item['pieces']:
        return None
    points = np.vstack(item['pieces'])
    for kind, value in steps:
        if kind == 'place':
            points = points @ _rotation(value['rotation']).T + np.asarray(value['origin'], float)
        else:
            points = moved_points(scaling(value['factors'], value['about']) if kind == 'scale' else mirror_motion(value),
                                  points)
    return points.min(axis=0), points.max(axis=0)


def world_boxes(drafted, nodes):
    """{entry: {'box': (low, high), 'component', 'body'}} of every drafted component in model coordinates.

    A component inside a place() or a scale() is drafted in its local frame; those its result passes
    through (consumed_by chain) move it to where the built body is. 'body' is the final component
    that holds it. A mirror copies its seeds: every component of a mirrored seed also gets an
    entry '<component> (mirror <name>)' where the copy is, so a defect on a mirrored leg names the
    components it was built from.
    """
    geometry = {node['id']: node for node in nodes}
    places = {name: (node['kind'], node['geometry']) for name, node in geometry.items()
              if node['kind'] in ('place', 'scale')}
    result = {}
    for name, item in drafted.items():
        chain = _chain(drafted, name)
        steps = [places[owner] for owner in chain if owner in places]
        bounds = _moved_bounds(item, steps)
        if bounds is not None:
            result[name] = {'box': (np.asarray(bounds[0], float), np.asarray(bounds[1], float)),
                            'component': name, 'body': chain[-1] if chain else name}
    for mirror, node in geometry.items():
        if node['kind'] != 'mirror':
            continue
        seeds = set(node['geometry'].get('seeds') or [])
        after = _chain(drafted, mirror)
        tail = [places[owner] for owner in after if owner in places]
        body = after[-1] if after else mirror
        for name, item in drafted.items():
            chain = [name] + _chain(drafted, name)
            if not seeds & set(chain):
                continue
            upto = chain[:min(chain.index(seed) for seed in seeds & set(chain)) + 1]
            steps = [places[owner] for owner in upto[1:] if owner in places]
            bounds = _moved_bounds(item, steps + [('mirror', node['geometry'])] + tail)
            if bounds is not None:
                result[f'{name} (mirror {mirror})'] = {
                    'box': (np.asarray(bounds[0], float), np.asarray(bounds[1], float)),
                    'component': name, 'body': body, 'mirror': mirror}
    return result


def nearby_components(drafted, cluster, limit=5, reach=1.5, boxes=None, body=None):
    """Program components whose draft solids come within reach of a cluster box.

    Components of the cluster's own body come first, then primitives before Booleans, then the
    nearest and the smallest. boxes: world_boxes(...); without it the draft boxes are used as
    they are. body: the final component (body) the cluster lies on.
    """
    from ..shape_draft import item_bounds
    low = np.asarray(cluster['bbox_mm'][0]) - reach
    high = np.asarray(cluster['bbox_mm'][1]) + reach
    center = np.asarray(cluster['center_mm'])
    entries = boxes if boxes is not None else {
        name: {'box': item_bounds(item), 'component': name, 'body': None} for name, item in drafted.items()}
    found = []
    for label, entry in entries.items():
        bounds = entry['box']
        if bounds is None:
            continue
        item = drafted[entry['component']]
        a, b = np.asarray(bounds[0]), np.asarray(bounds[1])
        if np.any(b < low) or np.any(a > high):
            continue
        gap = float(np.linalg.norm(np.maximum(0, np.maximum(a - center, center - b))))
        size = float(np.prod(np.maximum(b - a, 1e-3)))
        other_body = body is not None and entry.get('body') is not None and entry['body'] != body
        found.append((other_body, item['kind'] not in PRIMITIVES, gap, size, label, entry, item))
    found.sort(key=lambda entry: entry[:4])
    return [{'component': label, 'kind': item['kind'], 'distance_mm': round(gap, 2),
             **({'body': entry['body']} if entry.get('body') else {}),
             **({'consumed_by': item['consumed_by']} if item.get('consumed_by') else {})}
            for _, _, gap, _, label, entry, item in found[:limit]]


def _draft_boxes(record):
    """(drafted components, world boxes) of the embedded program, or (None, None)."""
    try:
        from ..shape_draft import draft_components
        drafted = draft_components(record['program'])
        return drafted, world_boxes(drafted, record['program']['nodes'])
    except Exception:
        return None, None


def resolve_zones(items, model, boxes, hidden_triangles=None):
    """Component zones get the drafted box of the component, body zones the box of the body.

    A hidden body is not in the compared model but its zone still marks its place: hidden_triangles(name) gives
    its tessellation."""
    if not items:
        return items
    resolved = []
    for index, item in enumerate(items):
        if isinstance(item, dict) and 'component' in item:
            entry = (boxes or {}).get(item['component'])
            if entry is None:
                raise ProgramError('UNKNOWN_COMPONENT', 'No drafted component ' + str(item['component']) +
                                   ' (a component zone needs a part with a shape program)', zone=index)
            low, high = entry['box']
            resolved.append({**item, 'bbox': [[float(v) - .05 for v in low], [float(v) + .05 for v in high]]})
        elif isinstance(item, dict) and 'body' in item:
            names = list(model['bodies'])
            if item['body'] in names:
                chosen = model['triangles'][model['body'] == names.index(item['body'])].reshape(-1, 3)
            elif item['body'] in (model.get('hidden') or []) and hidden_triangles is not None:
                chosen = np.asarray(hidden_triangles(item['body']), float).reshape(-1, 3)
            else:
                raise ProgramError('UNKNOWN_BODY', 'No solid body named ' + str(item['body']), zone=index)
            resolved.append({**item, 'bbox': [chosen.min(axis=0).tolist(), chosen.max(axis=0).tolist()]})
        else:
            resolved.append(item)
    return resolved


def _signature(reference_info, bodies, include, exclude, accept, tolerance_mm):
    """What makes two runs comparable: the same reference placement, region and tolerance."""
    import hashlib
    import json
    payload = {'reference': reference_info.get('path'), 'transform': reference_info.get('transform'),
               'bodies': sorted(bodies or []), 'include': include, 'exclude': exclude, 'accept': accept,
               'tolerance_mm': tolerance_mm}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()[:16]


def _load_baseline(baseline, directory, signature):
    """(field, details path) of a previous run: a details file path, or 'last' for the newest comparable run."""
    import json
    if baseline is None:
        return None, None
    if not isinstance(baseline, str) or not baseline:
        raise ProgramError('INVALID_ARGUMENT', "baseline is 'last' or the details_path of an earlier compare_mesh")
    if baseline == 'last':
        candidates = sorted(Path(directory).glob('compare_mesh_*.json'), key=lambda p: p.stat().st_mtime,
                            reverse=True) if Path(directory).is_dir() else []
        for path in candidates:
            try:
                details = json.loads(path.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                continue
            if details.get('signature') == signature and details.get('field'):
                return details['field'], str(path)
        return None, None
    path = Path(baseline)
    if not path.is_absolute() or not path.is_file():
        raise ProgramError('BASELINE_NOT_FOUND', 'baseline must be an existing absolute details_path or last')
    try:
        details = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        raise ProgramError('BASELINE_UNREADABLE', f'{path} is not a compare_mesh details file') from exc
    if not details.get('field'):
        raise ProgramError('BASELINE_UNREADABLE', f'{path} has no deviation field (written by an older server)')
    return details['field'], str(path)


def _write_details(target, stamp, payload):
    import json
    path = Path(target) / f'compare_mesh_{stamp}.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, separators=(',', ':'), default=_json_default), encoding='utf-8')
    return str(path)


def _json_default(value):
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, (np.floating, np.integer)):
        return value.item()
    if isinstance(value, np.bool_):
        return bool(value)
    return str(value)


def compare_mesh(automation, document_path, reference_mesh=None, expected_revision=None, transform=None,
                 align='none', tolerance_mm=.3, bodies=None, exclude=None, views=None, directory=None,
                 sample_spacing_mm=None, max_clusters=None, include=None, visible_only=False,
                 ignore_interfaces=False, metrics=None, normal_threshold_deg=8., crease_angle_deg=25.,
                 crease_step_mm=None, accept=None, sections=None, baseline=None, feature_images=None,
                 documents=None, reference_meshes=None, ignore_inside=False, clusters='significant'):
    from .. import reference_set
    from ..mesh_compare import (MAX_CLUSTERS, angle_map, compare_meshes, crease_overlay,
                                fit_translation, heat_map, load_reference, triangle_deviation)
    from ..mesh_features import field_delta
    started = time.perf_counter()
    timings = {}
    if align not in {'none', 'translation'}:
        raise ProgramError('INVALID_ARGUMENT', "align is 'none' or 'translation'")
    views = ['front', 'right', 'top'] if views is None else views
    allowed_views = {'front', 'back', 'right', 'left', 'top', 'bottom'}
    if not isinstance(views, list) or len(views) > 6 or any(v not in allowed_views for v in views):
        raise ProgramError('INVALID_VIEWS', 'views is a list of up to six of front, back, right, left, top, bottom')
    feature_images = ([] if feature_images is None else feature_images)
    if not isinstance(feature_images, list) or any(v not in {'normal', 'creases'} for v in feature_images):
        raise ProgramError('INVALID_ARGUMENT', "feature_images is a list of 'normal' and 'creases'")
    if clusters not in {'significant', 'all'}:
        raise ProgramError('INVALID_ARGUMENT', "clusters is 'significant' or 'all' (no area threshold)")
    if isinstance(reference_mesh, (list, dict)):
        reference_mesh, reference_meshes = None, reference_mesh
    if (reference_mesh is None) == (reference_meshes is None):
        raise ProgramError('INVALID_ARGUMENT', 'Give reference_mesh (one path) or reference_meshes (a list of {path, '
                                               'transform, component})')
    # Files are read before SolidWorks is touched: a wrong path costs nothing.
    loaded = parts = entries = None
    if reference_meshes is None:
        reference, reference_info = load_reference(reference_mesh, transform)
    else:
        loaded = reference_set.load(reference_meshes, transform)
    mark = time.perf_counter()
    # R-07: an assembly, or the part with documents=[...], is compared as one model.
    doc, record, revision, model, scope = compared_model(automation, document_path, expected_revision, bodies,
                                                         documents)
    if loaded is not None:
        wanted = any(item['component'] for item in loaded)
        reference, reference_info, parts, entries = reference_set.join(
            loaded, component_places(automation, doc, scope, model) if wanted else None)
    labelled = bool(model.get('labelled'))
    timings['tessellation'] = round((time.perf_counter() - mark) * 1000)
    mark = time.perf_counter()
    fitted = None
    if align == 'translation':
        shift, rms = fit_translation(model['triangles'], reference)
        reference = reference + shift
        fitted = {'translate_mm': [round(float(v), 4) for v in shift], 'rms_mm': round(rms, 4),
                  'note': 'add translate_mm to the transform translation to reuse it without align'}
        timings['align'] = round((time.perf_counter() - mark) * 1000)
        mark = time.perf_counter()
    drafted = boxes = None
    zone_items = list(exclude or []) + list(include or []) + list(accept or [])
    if record and any(isinstance(item, dict) and 'component' in item for item in zone_items):
        drafted, boxes = _draft_boxes(record)
    elif labelled:
        # R-07: a component zone of an assembly (or a part of documents) is the box of its bodies.
        boxes = label_boxes(model)

    def hidden_triangles(name):
        """A zone may name a hidden body that the compared model left out."""
        from .native_mesh import document_meshes, mesh_cache_key
        with read_scope(automation):
            return document_meshes(automation, doc, {name}, cache_key=mesh_cache_key(doc, revision))[name]

    exclude, include, accept = (resolve_zones(items, model, boxes, None if labelled else hidden_triangles)
                                for items in (exclude, include, accept))
    if directory is None:
        directory = str(Path(document_path).parent / (Path(document_path).stem + '_views'))
    target = Path(directory)
    if not target.is_absolute():
        raise ProgramError('INVALID_PATH', 'directory must be absolute')
    signature = _signature(reference_info, bodies, include, exclude, accept, tolerance_mm)
    baseline_field, baseline_path = _load_baseline(baseline, target, signature)
    result = compare_meshes(model, reference, tolerance_mm, exclude, sample_spacing_mm,
                            max_clusters or (100 if clusters == 'all' else MAX_CLUSTERS), include, visible_only,
                            ignore_interfaces, reference_parts=parts, ignore_inside=bool(ignore_inside),
                            every_cluster=clusters == 'all',
                            metrics=metrics, normal_threshold_deg=normal_threshold_deg,
                            crease_angle_deg=crease_angle_deg, crease_step_mm=crease_step_mm, accept=accept,
                            sections=sections, reference_oriented=bool(reference_info.get('watertight')))
    if entries is not None:
        _references(result, entries, labelled, model)
    timings['compare'] = round((time.perf_counter() - mark) * 1000)
    mark = time.perf_counter()
    # Name the components at every cluster and finding: the owners of its model faces, then nearby draft solids.
    wanted = set()
    named = list(result['clusters']) + [item for item in result.get('findings', []) if '_triangles' in item]
    for cluster in named:
        counts = Counter(zip(model['body'][cluster['_triangles']].tolist(), model['faces'][cluster['_triangles']].tolist()))
        cluster['_faces'] = [(model['bodies'][b], int(f)) for (b, f), _ in counts.most_common(3)]
        wanted.update(cluster['_faces'])
    locations = result.get('max_location') or {}
    for location in locations.values():
        triangle = location.get('_triangle')
        if triangle is not None:
            location['_face'] = (model['bodies'][int(model['body'][triangle])], int(model['faces'][triangle]))
            wanted.add(location['_face'])
    owners = {} if labelled else face_owners(automation, doc, record, wanted)
    if record and drafted is None:
        drafted, boxes = _draft_boxes(record)
    for location in locations.values():
        face = location.pop('_face', None)
        location.pop('_triangle', None)
        if face is not None:
            location['body'] = face[0]
            if labelled:
                location['component'] = face[0].rsplit(':', 1)[0]
            if face in owners:
                location['surface_components'] = [owners[face]]
        if drafted is not None:
            spot = {'bbox_mm': [location['at_mm'], location['at_mm']], 'center_mm': location['at_mm']}
            location['nearby_components'] = nearby_components(drafted, spot, limit=3, boxes=boxes,
                                                              body=location.get('body'))
    native_components = (record or {}).get('native', {}).get('components') or {}
    for number, cluster in enumerate(result['clusters'], 1):
        cluster['number'] = number
    for cluster in named:
        body_index = Counter(model['body'][cluster['_triangles']].tolist()).most_common(1)[0][0]
        cluster['body'] = model['bodies'][body_index]
        if labelled:
            # R-07: '<component>:<body>' of an assembly, '<part file>:<body>' of documents.
            cluster['component'] = cluster['body'].rsplit(':', 1)[0]
        surface = [owners[key] for key in cluster['_faces'] if key in owners]
        cluster['surface_components'] = list(dict.fromkeys(surface))
        if drafted is not None:
            owner = next((name for name, item in native_components.items()
                          if not item.get('consumed_by') and cluster['body'] in (item.get('bodies') or [])), None)
            cluster['nearby_components'] = nearby_components(drafted, cluster, boxes=boxes, body=owner)
        for key in ('_members', '_triangles', '_faces'):
            cluster.pop(key, None)
    for number, finding in enumerate(result.get('findings', []), 1):
        finding['number'] = f'F{number}'
        finding.pop('severity', None)
        for key in ('_members', '_triangles', '_faces'):
            finding.pop(key, None)
    timings['naming'] = round((time.perf_counter() - mark) * 1000)
    result.pop('_model_samples')
    result.pop('_reference_samples', None)
    creases = result.pop('_creases', None)
    field = result.pop('_field', None)
    images, extra_images = [], []
    stamp = time.strftime('%Y%m%d-%H%M%S')
    if views or feature_images:
        mark = time.perf_counter()
        per_triangle, per_angle = triangle_deviation(model['triangles'], reference, with_angles=True,
                                                     reference_oriented=bool(reference_info.get('watertight')))
        # Full colour at four tolerances; below the tolerance a pale tint shows broad offsets.
        span = max(1., 4 * tolerance_mm)
        for view in views:
            images.append(heat_map(model['triangles'], per_triangle, view,
                                   target / f'mesh_deviation_{view}_{stamp}.png', tolerance_mm, round(span, 2),
                                   result['clusters']))
        for view in views or ['front']:
            if 'normal' in feature_images:
                extra_images.append(angle_map(model['triangles'], per_angle, view,
                                              target / f'normal_angle_{view}_{stamp}.png', normal_threshold_deg,
                                              [f for f in result.get('findings', []) if f['kind'] == 'ORIENTATION']))
            if 'creases' in feature_images and creases is not None:
                extra_images.append(crease_overlay(model['triangles'], creases['reference']['point'],
                                                   creases['model']['point'], view,
                                                   target / f'creases_{view}_{stamp}.png'))
        timings['images'] = round((time.perf_counter() - mark) * 1000)
    if baseline is not None:
        if baseline_field is None:
            result['delta_vs_baseline'] = {'status': 'NO_COMPARABLE_BASELINE',
                                           'note': 'no earlier run with the same reference, region and tolerance'}
        else:
            delta = field_delta(baseline_field, field,
                                distance_step_mm=max(.1 * result.get('detail_scale_mm', 1.), .2 * tolerance_mm),
                                angle_step_deg=3.)
            result['delta_vs_baseline'] = {'baseline': baseline_path, **(delta or {'status': 'NOT_COMPARABLE'})}
    timings['total'] = round((time.perf_counter() - started) * 1000)
    data = {'document_path': document_path, 'revision': revision, 'reference': reference_info,
            **({'model_scope': scope} if scope['kind'] != 'part' else {}),
            **({'fitted_alignment': fitted} if fitted else {}), 'bodies': model['bodies'], **hidden_note(model),
            'model_triangles': int(len(model['triangles'])), **result, 'images': images,
            **({'extra_images': [{k: item[k] for k in ('view', 'path', 'kind', 'legend')} for item in extra_images]}
               if extra_images else {}),
            'timings_ms': timings,
            'method': ('area-uniform samples on both surfaces; exact point-to-triangle distance, signed by the '
                       'normal of the nearest triangle; MODEL_OUTSIDE_REFERENCE: model samples outside the '
                       'reference (extra material), REFERENCE_NOT_COVERED: reference samples outside the model '
                       '(a missing detail); clusters join samples within 2.5 spacings. normal: angle between each '
                       'reference face and the nearest model face; creases: tangent turns on sections along X, Y '
                       'and Z, placed at the middle of the turn, matched in the same section plane'),
            'acceptance': 'MEASURED_NOT_DELIVERY_VALIDATED', 'cad_entities_created': 0}
    try:
        data['details_path'] = _write_details(target, stamp, {**data, 'signature': signature, 'field': field})
    except OSError as exc:
        data['details_error'] = str(exc)
    return data


def section_reference(automation, document_path, reference_mesh, plane, expected_revision=None, transform=None,
                      bodies=None, directory=None, zone=None):
    from ..mesh_compare import load_reference, section_compare
    reference, reference_info = load_reference(reference_mesh, transform)
    doc, record, revision = _target(automation, document_path, expected_revision)
    model = capture(automation, doc, revision, bodies)
    if directory is None:
        directory = str(Path(document_path).parent / (Path(document_path).stem + '_views'))
    result = section_compare(model['triangles'], reference, plane, directory, zone=zone)
    return {'document_path': document_path, 'revision': revision, 'reference': reference_info,
            'bodies': model['bodies'], **hidden_note(model), **result, 'cad_entities_created': 0}
