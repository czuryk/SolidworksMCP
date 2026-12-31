"""Document-bound native observations with consistent geometry and framing."""

import hashlib
import json
import math
import os
import re
import uuid
import time
import copy
from pathlib import Path

from PIL import Image

from ..shape_program import ProgramError
from .com_utils import (com_get, typed, array_r8, resolve_solidworks_constant, command_scope, read_scope,
                        transform_point)
from .shape_parametric import read_record, observed_revision


def canonical_path(value):
    return os.path.normcase(os.path.abspath(value))


def true_case(path):
    """The spelling of a path as the file system stores it; a path that differs in more than case is kept.

    SolidWorks reports a document under the spelling it was opened with. The
    same saved part must not get another revision because a caller wrote
    d:\\parts\\a.sldprt for D:\\Parts\\A.SLDPRT.
    """
    if not path:
        return path
    try:
        real = os.path.realpath(path)
    except OSError:
        return path
    return real if os.path.normcase(real) == os.path.normcase(os.path.abspath(path)) else path


def activate_target(automation, document_path):
    """Make the requested saved document the active one; others are left untouched.

    An already open document is activated, a closed one is opened. Returns
    whether the active document had to change.
    """
    active, _ = automation.get_active_doc()
    if active is not None and getattr(automation, '_previous_active', None) is None:
        # D5: the document the call found active, the target too; read-only tools, edits and reverts activate it
        # again when they are done. Noted only at the first switch, an assembly edit that rebuilt its parts gave a
        # part back instead of its assembly: it closes the assembly first and SolidWorks makes another open part
        # active (6.46.0rc60, through MCP). Noting it must never stop the activation itself.
        try:
            title = getattr(automation, '_get_doc_title', None)
            automation._previous_active = {'path': str(automation._get_doc_path(active) or ''),
                                           'title': str(title(active) or '') if callable(title) else ''}
        except Exception:
            automation._previous_active = None
    if active is not None and canonical_path(automation._get_doc_path(active) or '') == canonical_path(document_path):
        if getattr(automation, '_target_activated', None) is None:
            automation._target_activated = False
        return False
    if not Path(document_path).is_file():
        raise ProgramError('DOCUMENT_NOT_FOUND', 'The requested document does not exist: ' + str(document_path))
    opened = automation.open_document(str(document_path))
    if not opened.get('success'):
        error = (opened.get('data') or {}).get('error') or {}
        named = error.get('code') == 'DOCUMENT_NAME_TAKEN'
        raise ProgramError('DOCUMENT_NAME_TAKEN' if named else 'DOCUMENT_ACTIVATION_FAILED',
                           opened.get('message', 'Cannot activate the requested document'),
                           document_path=str(document_path), **((error.get('details') or {}) if named else {}))
    automation._target_activated = True
    return True


def restore_previous_active(automation):
    """Activate again the document that was active before this call switched to its target (D5): in the car body
    session compare_mesh left another part active and the next context read described the wrong part. Returns the
    facts for the answer, or None when nothing was switched."""
    previous = getattr(automation, '_previous_active', None)
    automation._previous_active = None
    if not previous or not getattr(automation, '_target_activated', None):
        return None
    path, title = previous.get('path') or '', previous.get('title') or ''
    if not path and not title:
        return None
    try:
        app = automation.app
        typed(app, 'ISldWorks').ActivateDoc3(path or title, False, resolve_solidworks_constant('swDontRebuildActiveDoc'), 0)
        active = app.ActiveDoc
        now_path = str(automation._get_doc_path(active) or '') if active is not None else ''
        now_title = str(automation._get_doc_title(active) or '') if active is not None else ''
        if (canonical_path(now_path) == canonical_path(path)) if path else (now_title == title):
            return {'active_restored': path or title}
        return {'active_restore_error': 'SolidWorks kept another document active',
                'active_document': now_path or now_title}
    except Exception as exc:
        return {'active_restore_error': str(exc)[:200]}


def geometry_state(doc):
    """The SW stamp covers rebuilds/configuration, not color or camera changes."""
    return {'path': true_case(str(com_get(doc, 'GetPathName'))),
            'configuration': str(com_get(doc.ConfigurationManager.ActiveConfiguration, 'Name')),
            'update_stamp': int(com_get(doc, 'GetUpdateStamp'))}


FINGERPRINT_CACHE_SIZE = 16
_fingerprints = {}


def body_fingerprints(doc):
    """{body name: [faces, exact extents, volume, area]} of every solid body, rounded below noise.

    None when the document offers no bodies to read (a test double, an empty part): the caller
    then falls back to the native update stamp.
    """
    from .model_inspection import exact_bbox
    try:
        bodies = doc.GetBodies2(0, False)
    except Exception:
        return None
    result = {}
    for body in list(bodies or []):
        native = typed(body, 'IBody2')
        props = native.GetMassProperties(1000.0)
        box = exact_bbox(body)
        # Seven significant digits sit far above the round-off of a regenerated B-rep.
        result[str(com_get(body, 'Name'))] = [
            int(com_get(body, 'GetFaceCount')), [round(v, 4) for v in box['min'] + box['max']],
            float('%.7g' % (float(props[3]) * 1e9)), float('%.7g' % (float(props[4]) * 1e6)),
            [round(float(v) * 1000, 4) for v in props[:3]]]
    return result


def fingerprint_key(doc, state=None, feature_count=None):
    """What the measured solids of a part are kept under."""
    state = state or geometry_state(doc)
    path = Path(state['path'])
    # The saved bytes only key the cache: a part replaced on disk and reopened is measured again.
    saved = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
    return (state['path'].lower(), state['configuration'], state['update_stamp'],
            com_get(doc, 'GetFeatureCount') if feature_count is None else feature_count,
            bool(com_get(doc, 'GetSaveFlag', default=False)), saved)


def carry_fingerprints(doc, before):
    """After a save that rebuilt nothing the solids measured before it still stand: their key changes with the bytes
    of the file, and the next call measured a large part again."""
    if before in _fingerprints:
        now = fingerprint_key(doc)
        if now != before and now[:4] == before[:4]:
            _fingerprints.setdefault(now, _fingerprints[before])


def content_state(doc):
    """What a revision describes: path, configuration, feature count and the solids themselves.

    Without readable bodies the native update stamp stands for the geometry.
    """
    state = geometry_state(doc)
    content = {'path': state['path'], 'configuration': state['configuration'],
               'feature_count': com_get(doc, 'GetFeatureCount')}
    key = fingerprint_key(doc, state, content['feature_count'])
    fingerprints = _fingerprints.get(key)
    if fingerprints is None:
        try:
            fingerprints = body_fingerprints(doc)
        except Exception:
            fingerprints = None
        if fingerprints is not None:
            _fingerprints[key] = fingerprints
            while len(_fingerprints) > FINGERPRINT_CACHE_SIZE:
                del _fingerprints[next(iter(_fingerprints))]
    if fingerprints is None:
        content['update_stamp'] = state['update_stamp']
    else:
        content['bodies'] = fingerprints
    return content


def document_revision(doc, record=None):
    if record:
        return observed_revision(doc, record)
    from .revision_state import stable_revision
    return stable_revision(content_state(doc))


# A read-only tool may take the revision the part has now instead of a fresh
# get_model_context (45-70 s on a large part); a delivery stays bound to an exact revision.
CURRENT_REVISION = 'current'


def require_target(automation, document_path, expected_revision, allow_current=True, assembly=False):
    """(doc, record, revision) of the part a tool is addressed to, activated and checked against the revision.
    assembly=True (observe_model, export_model) also takes an assembly: its
    revision hashes its components and mates (assembly_reading.assembly_revision) and the record is None."""
    if not document_path or not Path(document_path).is_absolute() or not expected_revision:
        raise ProgramError('OBSERVATION_TARGET_REQUIRED', 'Use absolute document_path and fresh expected_revision from '
                           'get_model_context' + (' (or "current")' if allow_current else ''))
    if expected_revision == CURRENT_REVISION and not allow_current:
        # argument/refused mark this refusal for its recovery action (the review of 6.46.0rc30).
        raise ProgramError('INVALID_ARGUMENT', 'expected_revision "current" is for read-only tools: this call needs '
                           'the revision from get_model_context', argument='expected_revision',
                           refused=CURRENT_REVISION)
    activate_target(automation, document_path)
    doc, error = automation.get_active_doc()
    if error:
        raise ProgramError('NO_ACTIVE_DOCUMENT', error.get('message', 'No active document'))
    # The reads are batched: outside a command scope each costs 0.1-0.4 s on a large part.
    with read_scope(automation):
        if canonical_path(automation._get_doc_path(doc)) != canonical_path(document_path):
            raise ProgramError('DOCUMENT_MISMATCH', 'The active document does not match the requested path')
        kind = int(com_get(doc, 'GetType'))
        if kind == 2 and assembly:
            from .assembly_reading import assembly_revision
            from .document_refresh import refresh_assembly, stale_details
            # Marked as changed only by the parts this server rebuilt, it is rebuilt and saved first.
            refresh_assembly(automation, doc, document_path)
            revision = assembly_revision(automation, doc)
            if expected_revision != CURRENT_REVISION and revision != expected_revision:
                words, details = stale_details(expected_revision, revision)
                error = stale_revision(doc, None, 'The assembly changed' + (f' ({words})' if words else '') +
                                       '; retrieve a fresh get_model_context', current=revision)
                error.details.update(details)
                raise error
            return doc, None, revision
        if kind != 1:
            raise ProgramError('PART_REQUIRED', 'Shape observation currently supports native part documents' +
                               ('; observe_model and export_model also take an assembly' if kind == 2 else ''))
        record = read_record(doc)
        revision = document_revision(doc, record)
        if expected_revision != CURRENT_REVISION and revision != expected_revision:
            raise stale_revision(doc, record, 'The model changed; retrieve a fresh get_model_context', current=revision)
        if record:
            from .shape_placement import require_placement_ready
            require_placement_ready(doc,record['native'].get('placement_features',{}))
            from .shape_anchor import validate_anchors
            if any(c.get('native_anchor') for c in record['native']['components'].values()):
                validate_anchors(automation,doc,record['native']['components'])
    return doc, record, revision


def stale_revision(doc, record, message, current=None):
    """STALE_REVISION that also says whether the live document is unsaved: one diagnosis, not two.

    current: the revision the part has now, when the caller computed it: the error then
    carries it, and the repeat of a read-only call needs no get_model_context.
    """
    details = {}
    if current:
        details['current_revision'] = current
        message += f' (current revision: {current})'
    try:
        dirty = bool(com_get(doc, 'GetSaveFlag'))
        details['document_dirty'] = dirty
        if dirty:
            message += '; the document also has unsaved changes'
    except Exception:
        pass
    return ProgramError('STALE_REVISION', message, **details)


def ensure_unchanged(automation, doc, state):
    active = automation.app.ActiveDoc
    # Configuration changes increment the native stamp. Avoid rereading the
    # configuration manager and name through COM twice for every frame.
    # state['path'] is the file-system spelling (true_case) while SolidWorks reports the spelling
    # the part was opened with (d:\ for D:\): the paths compare case-insensitively.
    if (active is None or canonical_path(str(com_get(active, 'GetPathName'))) != canonical_path(state['path']) or
            int(com_get(active, 'GetUpdateStamp')) != state['update_stamp'] or
            int(com_get(doc, 'GetUpdateStamp')) != state['update_stamp']):
        raise ProgramError('OBSERVATION_STATE_CHANGED', 'Document, configuration or native geometry changed during observation')


def body_signature(bodies):
    return [(str(com_get(b, 'Name')), bool(com_get(b, 'Visible'))) for b in bodies]


def require_full_model_view(doc):
    manager = typed(com_get(doc, 'ModelViewManager'), 'IModelViewManager')
    if manager is None:
        raise ProgramError('VIEW_STATE_UNAVAILABLE', 'Cannot inspect the native section-view state')
    if manager.GetSectionViewData('') is not None:
        raise ProgramError('ACTIVE_SECTION_VIEW', 'Full-model observation requires the current section view to be turned off')
    if com_get(doc, 'GetActiveSketch2') is not None:
        raise ProgramError('ACTIVE_SKETCH', 'Close the active sketch before observing the solid model')


SURFACE_TYPE_FACE_LIMIT = 5000


def collect_facts(automation, doc, record, components=None, revision=None, body_names=None, max_bodies=64,
                  full_facts=None):
    """(facts, bbox, signature) of the observed bodies: those of the components, the named bodies (any part, D1) or
    every visible body. Up to max_bodies; beyond full_facts bodies only name and extents are read (no mass
    properties or surface families), so a large part is framed in seconds."""
    bodies = automation._get_solid_bodies(doc)
    by_name = {str(com_get(b, 'Name')): b for b in bodies}
    mapping = record['native']['components'] if record else {}
    full_facts = max_bodies if full_facts is None else full_facts
    if components is not None and body_names is not None:
        raise ProgramError('INVALID_ARGUMENT', 'Give components or bodies, not both')
    if body_names is not None:
        if (not isinstance(body_names, list) or not 1 <= len(body_names) <= max_bodies or
                any(not isinstance(x, str) for x in body_names) or len(set(body_names)) != len(body_names)):
            raise ProgramError('INVALID_ARGUMENT', f'bodies is a list of 1-{max_bodies} unique body names')
        unknown = [name for name in body_names if name not in by_name]
        if unknown:
            raise ProgramError('UNKNOWN_BODY', 'No solid body named ' + ', '.join(unknown), bodies=unknown,
                               known=sorted(by_name)[:64])
        names = list(body_names)
    elif components is not None:
        if (not isinstance(components, list) or not 1 <= len(components) <= 32 or
                any(not isinstance(x, str) for x in components) or len(set(components)) != len(components)):
            raise ProgramError('INVALID_COMPONENTS', 'Supply one to 32 unique component names')
        if not record:
            raise ProgramError('COMPONENT_MAPPING_REQUIRED', 'This part has no shape program; omit components to inspect its bodies')
        selected = []
        for name in components:
            if name not in mapping:
                raise ProgramError('UNKNOWN_COMPONENT', f'Unknown component {name}')
            item = mapping[name]
            if item.get('output') in {'plane', 'outline', 'curve'} and not item.get('consumed_by'):
                raise ProgramError('INVALID_COMPONENT_TYPE', f'{name} is a {item["output"]}: it has no body to inspect; '
                                   'name the component built from it', component=name, output=item['output'])
            if item.get('consumed_by') or not item.get('bodies'):
                raise ProgramError('COMPONENT_CONSUMED', f'{name} is consumed by {item.get("consumed_by")}; inspect the resulting component',
                                   component=name, consumed_by=item.get('consumed_by'))
            selected.extend(item['bodies'])
        names = list(dict.fromkeys(selected))
    else:
        names = [name for name, b in by_name.items() if bool(com_get(b, 'Visible'))]
    if not names or len(names) > max_bodies:
        raise ProgramError('INVALID_BODY_SCOPE', f'Observation requires one to {max_bodies} visible bodies; select '
                                                 'components or bodies for a smaller scope')
    facts = []
    signature = body_signature(bodies)
    cache_key = (revision, tuple(signature)) if revision else None
    cache = getattr(automation, '_shape_observation_cache', {})
    if not isinstance(cache, dict): cache = {}
    cached = cache.get(cache_key, {}) if cache_key else {}
    surface_names = {resolve_solidworks_constant(enum): label for enum, label in (
        ('PLANE_TYPE', 'plane'), ('CYLINDER_TYPE', 'cylinder'), ('CONE_TYPE', 'cone'),
        ('SPHERE_TYPE', 'sphere'), ('TORUS_TYPE', 'torus'), ('BSURF_TYPE', 'bspline'))}
    for position, name in enumerate(names):
        body = by_name.get(name)
        if body is None:
            raise ProgramError('NATIVE_MAPPING_STALE', f'Component body {name} is missing')
        if not bool(com_get(body, 'Visible')):
            raise ProgramError('HIDDEN_TARGET', f'Target body {name} is hidden')
        if name in cached:
            facts.append(copy.deepcopy(cached[name]))
            continue
        info = automation._body_info(body, 'mm')
        if position >= full_facts:
            # A large part: the frame needs extents only.
            if not info.get('bbox'):
                raise ProgramError('NATIVE_MEASUREMENT_FAILED', f'Cannot read native body {name}')
            facts.append({'name': name, 'bbox': info['bbox'], 'light': True})
            continue
        props = automation._body_mass_props(body, 'mm')
        if not info.get('bbox') or not props:
            raise ProgramError('NATIVE_MEASUREMENT_FAILED', f'Cannot read native body {name}')
        info.update(props)
        info['dimensions_mm'] = [round(b-a, 4) for a, b in zip(info['bbox']['min'], info['bbox']['max'])]
        owners = [key for key, value in mapping.items() if name in value.get('bodies', []) and not value.get('consumed_by')]
        info['components'] = []
        for owner in owners:
            feature = automation._find_feature(doc, mapping[owner]['feature'])
            if feature is None:
                raise ProgramError('NATIVE_MAPPING_STALE', f'Feature for {owner} is missing')
            info['components'].append({'name': owner, 'id': record['model_id']+':'+owner,
                                      'declared_recipe': mapping[owner]['kind'],
                                      'native_feature_type': str(com_get(feature, 'GetTypeName2')),
                                      **{key:mapping[owner][key] for key in
                                         ('geometry_fidelity','continuous_error_bound_mm','analytic_surface_anchor')
                                         if key in mapping[owner]}})
        # Surface families give direct evidence of flat vs rounded geometry.
        # This is diagnostic evidence, not an automatic likeness verdict.
        surfaces = {}
        faces = com_get(body, 'GetFaces') or []
        if len(faces) <= SURFACE_TYPE_FACE_LIMIT:
            # Two reads per face; inside the command scope of the callers a 1200-face body takes ~1 s.
            for face in faces:
                surface = com_get(face, 'GetSurface')
                kind = surface_names.get(int(com_get(surface, 'Identity')), 'other')
                surfaces[kind] = surfaces.get(kind, 0)+1
            info['surface_types'] = surfaces
        else:
            info['surface_types'] = {'status': 'SKIPPED_FACE_BUDGET', 'limit': SURFACE_TYPE_FACE_LIMIT}
        facts.append(info)
        cached[name] = copy.deepcopy(info)
    if cache_key:
        cache[cache_key] = cached
        while len(cache)>8: del cache[next(iter(cache))]
        automation._shape_observation_cache = cache
    bbox = {'min': [min(b['bbox']['min'][i] for b in facts) for i in range(3)],
            'max': [max(b['bbox']['max'][i] for b in facts) for i in range(3)]}
    return facts, bbox, signature


def framed_extents(automation, doc, facts, bbox):
    """Facts and frame box with exact extents (robust_bbox) instead of the approximate GetBodyBox.

    The approximate box of a loft overstated it by up to 7 mm (+-17.3 instead of +-9.8), and the
    views came out small. When an extent cannot be read the approximate box stays, marked as such.
    """
    try:
        from .model_inspection import body_extents, overall_method
        by_name = {str(com_get(b, 'Name')): b for b in automation._get_solid_bodies(doc)}
        wanted = {fact['name']: by_name[fact['name']] for fact in facts if fact.get('name') in by_name}
        extents = body_extents(automation, doc, wanted)
        if not facts or any(fact.get('name') not in extents for fact in facts):
            return facts, bbox, 'native_approximate_GetBodyBox'
        framed = []
        for fact in facts:
            box = extents[fact['name']][0]
            framed.append({**fact, 'bbox': {k: [round(v, 4) for v in box[k]] for k in ('min', 'max')},
                           'dimensions_mm': [round(b - a, 4) for a, b in zip(box['min'], box['max'])]})
        overall = {'min': [min(f['bbox']['min'][i] for f in framed) for i in range(3)],
                   'max': [max(f['bbox']['max'][i] for f in framed) for i in range(3)]}
        return framed, overall, overall_method([extents[fact['name']][1] for fact in facts])
    except Exception as exc:
        from .com_utils import is_rpc_disconnect
        if is_rpc_disconnect(exc):
            raise
        return facts, bbox, 'native_approximate_GetBodyBox'


STANDARD_VIEWS = ('front', 'back', 'left', 'right', 'top', 'bottom', 'isometric')
MAX_OBSERVED_BODIES = 256       # bodies a whole-part view frames (D1); 64 of them with full facts
FULL_FACT_BODIES = 64
IMAGE_WIDTHS = (256, 2000)      # the call's width and a camera's own width (D1)
# observe_model(display=...) and swViewDisplayMode_e (swconst.tlb): the user's mode is restored after the capture.
DISPLAY_MODES = {'shaded': 'swViewDisplayMode_Shaded', 'shaded_edges': 'swViewDisplayMode_ShadedWithEdges'}
DISPLAY_NAMES = {1: 'wireframe', 2: 'hidden_lines_removed', 3: 'hidden_lines_grayed', 4: 'shaded', 5: 'shaded_edges'}


def display_mode(view):
    """IModelView.DisplayMode (swViewDisplayMode_e), or None when the view does not tell."""
    value = com_get(view, 'DisplayMode', default=None)
    return None if value is None or isinstance(value, bool) else int(value)


def display_name(mode):
    return 'unknown' if mode is None else DISPLAY_NAMES.get(mode, f'mode {mode}')


def image_width(value, what='width'):
    if isinstance(value, bool) or not isinstance(value, int) or not IMAGE_WIDTHS[0] <= value <= IMAGE_WIDTHS[1]:
        raise ProgramError('INVALID_IMAGE_SIZE', f'{what} must be an integer from {IMAGE_WIDTHS[0]} to '
                                                 f'{IMAGE_WIDTHS[1]}')
    return value


def _camera_framing(view):
    """{'framing': {'box_mm': [[min], [max]]} | {'fit': 'all' | [bodies]}} of a custom camera that frames its own
    region (D1), or {} for the shared frame of the observation."""
    if 'box_mm' in view and 'fit' in view:
        raise ProgramError('INVALID_VIEWS', 'A camera frames box_mm or fit, not both')
    if 'box_mm' in view:
        box = view['box_mm']
        if (not isinstance(box, (list, tuple)) or len(box) != 2 or
                any(not isinstance(p, (list, tuple)) or len(p) != 3 for p in box) or
                any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v)
                    for p in box for v in p)):
            raise ProgramError('INVALID_VIEWS', 'box_mm is [[min x, y, z], [max x, y, z]] in model mm')
        low = [float(min(a, b)) for a, b in zip(*box)]
        high = [float(max(a, b)) for a, b in zip(*box)]
        if math.dist(low, high) < 1e-6:
            raise ProgramError('INVALID_VIEWS', 'box_mm has no extent')
        return {'framing': {'box_mm': [low, high]}}
    if 'fit' in view:
        fit = view['fit']
        if fit != 'all' and (not isinstance(fit, list) or not 1 <= len(fit) <= MAX_OBSERVED_BODIES or
                             any(not isinstance(name, str) or not name for name in fit)):
            raise ProgramError('INVALID_VIEWS', 'fit is "all" or a list of body names')
        return {'framing': {'fit': fit if fit == 'all' else list(dict.fromkeys(fit))}}
    return {}


def view_transform(view):
    """IModelView.Transform as 16 numbers (model metres to view pixels), or None when the view offers none."""
    try:
        data = list(view.Transform.ArrayData)
        return data if len(data) >= 13 else None
    except Exception:
        return None


def frame_mapping(transform, centre_m, reference_px, image_size, source_size=None):
    """How a model point lands in the image file of a frame (D1): px = centre_px + px_per_mm * [(p - centre_mm) .
    right, (p - centre_mm) . down]. Measured on SW2026 (outputs/mcp643/probe_d1/probe_native.py): SaveAs3 writes
    the graphics area in the pixels of IModelView.Transform, the framed centre where the calibration put it (the
    image centre) and the cube edges where the transform predicts them, within a pixel; take_screenshot then scales
    the image to its size (source_size -> image_size)."""
    ratio = float(image_size[0]) / float(source_size[0]) if source_size and source_size[0] else 1.
    position = transform_point(transform, centre_m)
    scale = float(transform[12]) / 1000. * ratio
    return {'centre_mm': [round(v * 1000., 4) for v in centre_m],
            'centre_px': [round(image_size[0] / 2. + (position[0] - reference_px[0]) * ratio, 2),
                          round(image_size[1] / 2. + (position[1] - reference_px[1]) * ratio, 2)],
            'px_per_mm': round(scale, 6),
            'right': [round(float(transform[i]), 6) for i in (0, 3, 6)],
            'down': [round(float(transform[i]), 6) for i in (1, 4, 7)],
            'formula': 'px = centre_px + px_per_mm * [(p - centre_mm) . right, (p - centre_mm) . down] '
                       '(orthographic; the file at path, after any crop)'}


def normalize_views(views):
    """Standard view names and custom {name, direction, up} cameras as one list of records."""
    views = ['front', 'right', 'isometric'] if views is None else views
    if not isinstance(views, list) or not 1 <= len(views) <= 6:
        raise ProgramError('INVALID_VIEWS', 'Use one to six views')
    result = []
    for view in views:
        if isinstance(view, str):
            if view not in STANDARD_VIEWS:
                raise ProgramError('INVALID_VIEWS', 'Standard views are ' + ', '.join(STANDARD_VIEWS))
            result.append({'name': view})
            continue
        if (not isinstance(view, dict) or set(view) - {'name', 'direction', 'up', 'box_mm', 'fit', 'width'} or
                not {'name', 'direction'} <= set(view)):
            raise ProgramError('INVALID_VIEWS', 'A custom view is {name, direction:[x,y,z], up:[x,y,z], box_mm or fit, '
                                                'width}')
        name = view['name']
        if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,39}', name):
            raise ProgramError('INVALID_VIEWS', 'A custom view name uses 1-40 letters, digits, _ or -')
        asked = {}
        if name.lower() in STANDARD_VIEWS:
            # A camera called top is no mistake worth a refused call; its picture gets a name of its own.
            asked = {'asked_name': name}
            name += '_cam'
        vectors = {}
        for key, default in (('direction', None), ('up', [0, 1, 0])):
            value = view.get(key, default)
            if (not isinstance(value, (list, tuple)) or len(value) != 3 or
                    any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in value)):
                raise ProgramError('INVALID_VIEWS', key + ' must contain three finite numbers')
            length = math.sqrt(sum(v*v for v in value))
            if length < 1e-9:
                raise ProgramError('INVALID_VIEWS', key + ' must be nonzero')
            vectors[key] = [v/length for v in value]
        # The camera looks along direction; up fixes the roll and cannot be parallel to it.
        if abs(sum(a*b for a, b in zip(vectors['direction'], vectors['up']))) > 1 - 1e-6:
            raise ProgramError('INVALID_VIEWS', 'up must not be parallel to direction')
        # A camera's own image width (D1): a close-up larger than the overview, or the other way round.
        own = {'width': image_width(view['width'], 'A camera width')} if 'width' in view else {}
        result.append({'name': name, **asked, **vectors, **_camera_framing(view), **own})
    names = [view['name'].lower() for view in result]
    if len(set(names)) != len(names):
        raise ProgramError('INVALID_VIEWS', 'View names must be unique')
    return result


def assembly_view_facts(automation, doc, components=None, without=None):
    """(facts, bbox, signature) of an assembly for observe_model (AS1): one fact per component in view (name, file,
    bodies, box in assembly mm of copies of its bodies), the frame box, and the signature of the top level (name,
    visibility, placement). components names the ones to frame (a close-up); default every visible one.
    Parts without a body copy (a mesh imported as graphics, lightweight ones) are
    framed by IComponent2.GetBox and named in shown_by_box; those without a box go into without (a list) with the
    reason."""
    from .assembly_reading import components as listed
    from .graphics_mesh import bodiless_leaves, joined_box, shown_box
    from .build_assembly import _box, _placed_copies
    items = {str(com_get(item, 'Name2')): item for item in listed(automation, doc)}
    if components is not None:
        if (not isinstance(components, list) or not 1 <= len(components) <= 32 or
                any(not isinstance(x, str) for x in components) or len(set(components)) != len(components)):
            raise ProgramError('INVALID_COMPONENTS', 'Supply one to 32 unique component names of the assembly')
        from .assembly_reading import known_names
        components = known_names(doc, components, items)
        unknown = [name for name in components if name not in items]
        if unknown:
            raise ProgramError('UNKNOWN_COMPONENT', 'No component named ' + ', '.join(unknown),
                               known=sorted(items)[:64])
        names = list(components)
    else:
        names = [name for name, item in items.items() if int(com_get(item, 'Visible', default=1) or 0) != 0]
    facts = []
    for name in names:
        copies = _placed_copies(items[name])
        boxes = [_box([copy for _, copy in copies])] if copies else []
        by_box = []
        for leaf, reason in bodiless_leaves(items[name]):
            found = shown_box(leaf) if reason != 'suppressed' else None
            label = str(com_get(leaf, 'Name2'))
            if found is not None:
                boxes.append(found)
                by_box.append({'component': label, 'reason': reason})
            elif without is not None:
                without.append({'component': label, 'reason': reason})
        if not boxes:
            if components is not None:
                raise ProgramError('HIDDEN_TARGET', f'Component {name} has no bodies to show (suppressed, lightweight '
                                                    'or empty)', component=name)
            continue
        box = joined_box(boxes)
        facts.append({'name': name, 'file': Path(str(com_get(items[name], 'GetPathName', default='') or '')).name,
                      'bodies': len(copies), 'bbox': {'min': [round(v, 4) for v in box[:3]],
                                                      'max': [round(v, 4) for v in box[3:]]},
                      **({'shown_by_box': by_box} if by_box else {})})
        copies = None
    if not facts:
        raise ProgramError('INVALID_BODY_SCOPE', 'The assembly shows no component with bodies')
    bbox = {'min': [min(f['bbox']['min'][i] for f in facts) for i in range(3)],
            'max': [max(f['bbox']['max'][i] for f in facts) for i in range(3)]}
    return facts, bbox, assembly_signature(automation, doc)


def assembly_signature(automation, doc):
    """[(component, visible, placement)] of the top level of an assembly."""
    from .assembly_reading import components as listed, transform_array
    signature = []
    for item in listed(automation, doc):
        try:
            placement = tuple(round(v, 10) for v in transform_array(item)[:12])
        except Exception:
            placement = None
        signature.append((str(com_get(item, 'Name2')), int(com_get(item, 'Visible', default=1) or 0), placement))
    return signature


def united(boxes):
    """{'min', 'max'} around boxes of that kind."""
    boxes = list(boxes)
    return {'min': [min(box['min'][i] for box in boxes) for i in range(3)],
            'max': [max(box['max'][i] for box in boxes) for i in range(3)]}


def framing_box(automation, doc, framing, assembly=False, arranged=None):
    """{'min', 'max'} (mm) a camera with its own framing shows: box_mm, or the exact extents of the bodies of fit
    (of an assembly: the components of fit, or every visible one with 'all'; where arranged shows them)."""
    if 'box_mm' in framing:
        low, high = framing['box_mm']
        return {'min': list(low), 'max': list(high)}
    if assembly:
        facts, box, _ = assembly_view_facts(automation, doc, None if framing['fit'] == 'all' else framing['fit'])
        return box if arranged is None else united(fact['bbox'] for fact in arranged.frame(facts))
    from .model_inspection import body_extents
    by_name = {str(com_get(b, 'Name')): b for b in automation._get_solid_bodies(doc)}
    names = ([name for name, body in by_name.items() if bool(com_get(body, 'Visible'))] if framing['fit'] == 'all'
             else framing['fit'])
    unknown = [name for name in names if name not in by_name]
    if unknown:
        raise ProgramError('UNKNOWN_BODY', 'fit names no solid body ' + ', '.join(unknown), bodies=unknown)
    extents = body_extents(automation, doc, {name: by_name[name] for name in names})
    boxes = [extents[name][0] for name in names if name in extents]
    if not boxes:
        raise ProgramError('NATIVE_MEASUREMENT_FAILED', 'Cannot read the extents of the bodies to fit')
    return {'min': [min(box['min'][i] for box in boxes) for i in range(3)],
            'max': [max(box['max'][i] for box in boxes) for i in range(3)]}


def observe(automation, directory, document_path, expected_revision, components=None,
            views=None, width=1000, sections=None, flat=False, overwrite=False, bodies=None, display='current',
            arrange=None, moves=None, frame_box=None, crop=None):
    """arrange: the options of arranged_view.arrangement; moves: {component: ArrayData} it is shown moved by;
    frame_box: {'min', 'max'} mm the shared frame holds as well; crop: a function applied to a frame before its labels."""
    started = time.monotonic()
    from .shape_sections import validate_sections
    sections = validate_sections(sections)
    views = normalize_views(views)
    image_width(width)
    if display != 'current' and display not in DISPLAY_MODES:
        raise ProgramError('INVALID_ARGUMENT', 'display is current (the mode of the view), shaded or shaded_edges')
    if not isinstance(flat, bool) or not isinstance(overwrite, bool):
        raise ProgramError('INVALID_ARGUMENT', 'flat and overwrite are booleans')
    target = Path(directory)
    if not target.is_absolute():
        raise ProgramError('INVALID_PATH', 'Observation directory must be absolute')
    if flat and not overwrite:
        existing = [view['name'] + '.png' for view in views if (target / (view['name'] + '.png')).exists()]
        if existing:
            raise ProgramError('OUTPUT_EXISTS', 'flat=true never replaces files without overwrite=true',
                               directory=str(target), existing=existing)
    doc, record, revision = require_target(automation, document_path, expected_revision, assembly=True)
    from .assembly_reading import is_assembly
    assembly = is_assembly(doc)
    if assembly and (sections or bodies is not None):
        raise ProgramError('ASSEMBLY_NOT_SUPPORTED', 'sections and bodies of observe_model measure the bodies of a '
                           'part; on an assembly frame components (components=[names]) or open the part')
    def capture():
        with command_scope(automation.app):
            return _observe_bound(automation, target, doc, record, revision, components,
                                  views, width, sections, started, flat, bodies, display, assembly,
                                  arrange, moves, frame_box, crop)

    from .document_refresh import settle, take_note
    if assembly:
        settle(doc)
    try:
        return {**capture(), **take_note(automation)}
    except ProgramError as exc:
        if exc.code not in REPEATED:
            raise
        # SolidWorks finished a rebuild during the first capture; the content
        # is the same, so the capture is repeated once. Another content stays a refusal.
        try:
            doc, record, _ = require_target(automation, document_path, revision, assembly=True)
        except ProgramError as changed:
            current = (getattr(changed, 'details', None) or {}).get('current_revision')
            exc.details = {**(getattr(exc, 'details', None) or {}), **({'current_revision': current} if current else {})}
            raise exc from changed
        settle(doc)
        return {**capture(), **take_note(automation), 'retried': {'count': 1, 'reason': exc.code, 'message': str(exc)}}


REPEATED = {'OBSERVATION_STATE_CHANGED'}


def look_direction(spec):
    """The direction a view looks along, from the eye into the model."""
    if 'direction' in spec:
        return list(spec['direction'])
    from ..reference_probe import VIEW_DIRECTIONS
    return list(VIEW_DIRECTIONS[spec['name']][0])


def _frame_ready(automation, frames, total, flat):
    """The frames taken so far stand in the progress of the call, so a long one shows them before the last."""
    runtime = getattr(automation, '_runtime', None)
    try:
        runtime.record_progress('views', completed=len(frames), total=total, unit='views', view=frames[-1]['view'],
                                **({} if flat else {'ready': [frame['path'] for frame in frames]}))
    except Exception:
        pass                    # Telemetry never stops a capture.


def _observe_bound(automation, target, doc, record, revision, components,
                   views, width, sections, started, flat=False, bodies=None, display='current', assembly=False,
                   arrange=None, moves=None, frame_box=None, crop=None):
    """Capture real native views within a restoring external command scope.

    display (D1): shaded or shaded_edges sets IModelView.DisplayMode for the frames and puts the user's mode back
    with the camera; current captures the view as the user shows it. An assembly (AS1) is framed by the boxes of
    copies of its component bodies in assembly coordinates, and its components stand for the bodies of a part."""
    from .shape_sections import measure_sections
    state = geometry_state(doc)
    require_full_model_view(doc)
    bodiless = []
    if assembly:
        facts, bbox, signature = assembly_view_facts(automation, doc, components, bodiless)
        bbox_method = 'approximate_GetBodyBox'
        section_facts = []
    else:
        facts, bbox, signature = collect_facts(automation, doc, record, components, revision, body_names=bodies,
                                               max_bodies=MAX_OBSERVED_BODIES, full_facts=FULL_FACT_BODIES)
        facts, bbox, bbox_method = framed_extents(automation, doc, facts, bbox)
        section_facts = measure_sections(automation, doc, record, sections)
    arranged = None
    if arrange or moves:
        from .arranged_view import Arranged
        arranged = Arranged(automation, doc, arrange, state['path'], assembly, moves)
        if assembly:
            facts = arranged.frame(facts)
            bbox = united(fact['bbox'] for fact in facts)
    if frame_box is not None:
        bbox = united([bbox, frame_box])
    # Cameras that frame their own region (D1): the boxes are read before the camera moves.
    framed = [framing_box(automation, doc, spec['framing'], assembly, arranged) if spec.get('framing') else None
              for spec in views]
    ensure_unchanged(automation, doc, state)
    facts_done = time.monotonic()
    view = doc.ActiveView
    if view is None:
        raise ProgramError('NO_ACTIVE_VIEW', 'Cannot capture a native model view')
    original = {'orientation': view.Orientation3, 'translation': view.Translation3,
                'scale': float(view.Scale2), 'perspective': bool(com_get(view, 'HasPerspective')),
                'display': display_mode(view)}
    if original['perspective']:
        original['distance'] = view.ObjectSizesAway
    wanted_mode = resolve_solidworks_constant(DISPLAY_MODES[display]) if display in DISPLAY_MODES else None
    hide_enum = resolve_solidworks_constant('swViewDisplayHideAllTypes')
    option = resolve_solidworks_constant('swDetailingNoOptionSpecified')
    hide_original = doc.Extension.GetUserPreferenceToggle(hide_enum, option)
    run_dir = target / uuid.uuid4().hex
    frames = []; saved = []; cleanup_errors = []; retaken = []
    failed = None
    try:
        doc.ClearSelection2(True)
        doc.Extension.SetUserPreferenceToggle(hide_enum, option, True)
        if not doc.Extension.GetUserPreferenceToggle(hide_enum, option):
            raise ProgramError('VIEW_STATE_UNAVAILABLE', 'Cannot hide construction geometry for capture')
        com_get(view, 'RemovePerspective')
        if com_get(view, 'HasPerspective'):
            raise ProgramError('CAMERA_FAILED', 'Cannot disable perspective for metric views')
        if wanted_mode is not None and wanted_mode != original['display']:
            view.DisplayMode = wanted_mode
            if display_mode(view) != wanted_mode:
                raise ProgramError('VIEW_STATE_UNAVAILABLE', f'Cannot show the view {display} for the capture')
        # ViewZoomTo2 in SW2026 can retain the Front translation after a named
        # view rotation. Calibrate one Front frame, then center each orientation
        # explicitly. A sphere enclosing the target bbox fits every rotation.
        math_util = typed(com_get(automation.app, 'GetMathUtility'), 'IMathUtility')
        if arranged is not None:
            arranged.start()

        def calibrate(box):
            """Scale, viewport bias and the pixel of the centre (the image centre) of a Front frame of box."""
            oriented = automation.set_view_orientation('front', zoom_to_fit=False)
            if not oriented.get('success'):
                raise ProgramError('CAMERA_FAILED', 'Cannot initialize the Front frame')
            centre = [(a+b)/2000 for a,b in zip(box['min'],box['max'])]
            sphere = math.dist(box['min'],box['max'])/2000
            automation._apply_zoom_bbox_m(doc, [x-sphere for x in centre],
                                         [x+sphere for x in centre], margin=.12)
            scale = float(view.Scale2)
            if not math.isfinite(scale) or scale <= 0:
                raise ProgramError('CAMERA_FAILED', 'Invalid native camera scale')
            rotated = math_util.CreatePoint(array_r8(centre)).MultiplyTransform(view.Orientation3).ArrayData
            # Preserve native viewport bias (e.g. the feature-tree panel offset).
            calibrated = view_transform(view)
            return {'centre': centre, 'radius': sphere, 'scale': scale,
                    'bias': [t+p*scale for t,p in zip(view.Translation3.ArrayData,rotated)],
                    'reference_px': transform_point(calibrated, centre)[:2] if calibrated else None}

        shared = calibrate(bbox)
        center, radius, common_scale = shared['centre'], shared['radius'], shared['scale']
        calibrations = {}
        for box in framed:
            if box is not None and json.dumps(box) not in calibrations:
                calibrations[json.dumps(box)] = calibrate(box)
        run_dir.mkdir(parents=True)

        def shoot(spec, box):
            name = spec['name']
            frame_cal = shared if box is None else calibrations[json.dumps(box)]
            ensure_unchanged(automation, doc, state)
            if 'direction' in spec:
                oriented = automation.set_view_orientation(view_direction=spec['direction'],
                                                           up_direction=spec['up'], zoom_to_fit=False)
            else:
                oriented = automation.set_view_orientation(name, zoom_to_fit=False)
            if not oriented.get('success'):
                raise ProgramError('CAMERA_FAILED', f'Cannot orient {name}')
            cut = arranged.cut(look_direction(spec)) if arranged is not None else None
            scale = frame_cal['scale']
            view.Scale2 = scale
            rotated = math_util.CreatePoint(array_r8(frame_cal['centre'])).MultiplyTransform(view.Orientation3).ArrayData
            view.Translation3 = math_util.CreateVector(array_r8([b-p*scale for b,p in zip(frame_cal['bias'],rotated)]))
            transform = view_transform(view)
            path = run_dir / (name+'.png'); saved.append(path)
            frame_width = spec.get('width', width)
            result = automation.take_screenshot(str(path), zoom_to_fit=False,
                                                width=frame_width, height=frame_width, compress=False)
            ensure_unchanged(automation, doc, state)
            detail = result.get('data', {})
            if not result.get('success') or detail.get('frame_unreadable') or not path.is_file():
                raise ProgramError('FRAME_INVALID', f'Native {name} capture failed or is unreadable', capture=result)
            if abs(float(view.Scale2)-scale) > max(1e-9, scale*1e-6):
                raise ProgramError('CAMERA_CHANGED', 'Native camera scale changed during capture')
            with Image.open(path) as img:
                size = list(img.size)
            source = [detail.get('source_width'), detail.get('source_height')]
            return {'view': name, **({'asked_name': spec['asked_name']} if 'asked_name' in spec else {}),
                    'path': str(path), 'document': state['path'],
                    'revision': revision, 'configuration': state['configuration'],
                    'size_px': size, 'sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
                    'native_scale': scale, 'perspective': False,
                    **({'mapping': frame_mapping(transform, frame_cal['centre'], frame_cal['reference_px'],
                                                 size, source if source[0] else None)}
                       if transform and frame_cal['reference_px'] else {}),
                    **({'section': cut} if cut else {}),
                    **({'direction': spec['direction'], 'up': spec['up']} if 'direction' in spec else {}),
                    **({'own_framing': spec['framing'],
                        'frame_box_mm': {k: [round(v, 4) for v in box[k]] for k in ('min', 'max')}}
                       if box is not None else {})}

        meshes = None
        for spec, box in zip(views, framed):
            try:
                frames.append(shoot(spec, box))
            except ProgramError as exc:
                if exc.code != 'CAMERA_CHANGED':
                    raise
                # One view is taken again, not the whole set lost.
                frames.append(shoot(spec, box))
                retaken.append(spec['name'])
            if crop is not None:
                crop(frames[-1])
            if arranged is not None and arranged.texts:
                meshes = arranged.meshes() if meshes is None else meshes
                arranged.label(frames[-1], look_direction(spec), meshes)
            _frame_ready(automation, frames, len(views), flat)
        if assembly:
            from .assembly_reading import assembly_revision
            if signature != assembly_signature(automation, doc):
                raise ProgramError('OBSERVATION_STATE_CHANGED', 'Components, their visibility or placement changed '
                                                                'during capture')
            if assembly_revision(automation, doc) != revision:
                raise ProgramError('OBSERVATION_STATE_CHANGED', 'The assembly changed during capture')
        elif signature != body_signature(automation._get_solid_bodies(doc)):
            raise ProgramError('OBSERVATION_STATE_CHANGED', 'Body names or visibility changed during capture')
        elif document_revision(doc, read_record(doc)) != revision:
            raise ProgramError('OBSERVATION_STATE_CHANGED', 'Native revision changed during capture')
    except Exception as exc:
        failed = exc
    finally:
        if arranged is not None:
            cleanup_errors += arranged.stop()
        # Restore the captured document's camera, never a newly active document.
        for label, action in [
                ('orientation', lambda: setattr(view, 'Orientation3', original['orientation'])),
                ('scale', lambda: setattr(view, 'Scale2', original['scale'])),
                ('translation', lambda: setattr(view, 'Translation3', original['translation'])),
                ('display', lambda: (setattr(view, 'DisplayMode', original['display'])
                                     if original['display'] is not None and display_mode(view) != original['display']
                                     else None)),
                ('helpers', lambda: doc.Extension.SetUserPreferenceToggle(hide_enum, option, hide_original))]:
            try: action()
            except Exception as exc: cleanup_errors.append({'property': label, 'error': str(exc)})
        try:
            if original['perspective']:
                com_get(view, 'AddPerspective'); view.ObjectSizesAway = original['distance']
            doc.GraphicsRedraw2()
            if (bool(com_get(view, 'HasPerspective')) != original['perspective'] or
                    doc.Extension.GetUserPreferenceToggle(hide_enum, option) != hide_original or
                    (original['display'] is not None and display_mode(view) != original['display']) or
                    abs(float(view.Scale2)-original['scale']) > max(1e-9, original['scale']*1e-6)):
                raise RuntimeError('Restored camera/helper state did not round-trip')
        except Exception as exc:
            cleanup_errors.append({'property': 'perspective_redraw', 'error': str(exc)})
    if failed or cleanup_errors:
        for path in saved:
            if path.is_file(): path.unlink()
        if run_dir.is_dir(): run_dir.rmdir()
        if failed: raise failed
        raise ProgramError('CAMERA_RESTORE_FAILED', 'Failed to restore view state', cleanup_errors=cleanup_errors)
    if flat:
        # Predictable paths: <directory>/<view>.png. The capture ran in a private folder first.
        for frame in frames:
            final = target / (frame['view'] + '.png')
            os.replace(frame['path'], final)
            frame['path'] = str(final)
        run_dir.rmdir()
    return {'document': state['path'], 'revision': revision, 'configuration': state['configuration'],
            'update_stamp': state['update_stamp'], 'components': components,
            **({'assembly_components': facts} if assembly else {'bodies': facts}),
            **({'components_without_bodies': bodiless} if bodiless else {}),
            'directory': str(target if flat else run_dir),
            'bbox_mm': bbox, 'bbox_method': bbox_method,
            'images': frames, 'sections': section_facts, 'camera_restored': True,
            **({'arranged': arranged.summary()} if arranged is not None else {}),
            **({'retried': {'count': len(retaken), 'reason': 'CAMERA_CHANGED', 'views': retaken}} if retaken else {}),
            'display': display_name(wanted_mode or original['display']),
            'timings_sec': {'target_and_facts': round(facts_done-started,3),
                            'camera_capture_restore': round(time.monotonic()-facts_done,3)},
            'framing': 'shared_native_scale_bounding_sphere_with_context',
            'frame_sphere_mm': {'center': [x*1000 for x in center], 'radius': radius*1000, 'margin': .12},
            'acceptance': 'OBSERVED_NOT_SHAPE_ACCEPTED'}
