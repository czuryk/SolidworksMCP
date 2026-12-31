"""Face colours: program appearance rules, expert face rules and a guarded material write.

A face colour is IFace2.MaterialPropertyValues: [r, g, b, ambient, diffuse, specular, shininess,
transparency, emission]. On SW2026 a write of a plain Python list or tuple silently stores
garbage ([0, r, 0, 0, g, 0, 0, b, 0]); only a VARIANT(VT_ARRAY | VT_R8) is stored as given. Every
write here goes through that VARIANT and is read back.

Rules pick faces by the program component that made them (the feature of the face, mapped by
the ownership record; a component also covers the components it consumed), by body, feature,
surface kind and box. Later rules win. Bodies made by a mirror take the colour of the mirror
image face on the seed side unless a rule names them.
"""

from __future__ import annotations

import ast
import math
import re

import numpy as np

from ..colour_rules import DEFAULT_NORMAL_MIN_SHARE, DEFAULT_NORMAL_TOLERANCE_DEG, normal_share
from ..shape_program import ProgramError
from .com_utils import array_r8, com_get, typed

PROPERTIES = (1.0, 1.0, .45, .35)        # ambient, diffuse, specular, shininess
MIRROR_AXIS = {'Right': 0, 'Top': 1, 'Front': 2}
SURFACE_KINDS = {'plane', 'cylinder', 'cone', 'sphere', 'torus', 'bspline', 'other'}
NORMAL_KEYS = {'normal_dir', 'normal_tolerance_deg', 'normal_min_share'}
RULE_KEYS = {'component', 'region', 'body', 'feature', 'surface_kind', 'bbox', 'rgb', 'transparency', 'label',
             # D6 (colour_rules.py): the outward normal of the face, the faces seen through an outline.
             'inside_outline', *NORMAL_KEYS}


def rgb_unit(value):
    """(r, g, b) in 0..1 from [r, g, b] (0..255, or 0..1 when every channel is at most 1) or '#rrggbb'."""
    if isinstance(value, str):
        match = re.fullmatch(r'#?([0-9a-fA-F]{6})', value.strip())
        if not match:
            raise ProgramError('INVALID_COLOR', 'A colour is [r, g, b] or "#rrggbb"')
        text = match.group(1)
        return tuple(int(text[i:i + 2], 16) / 255. for i in (0, 2, 4))
    if (not isinstance(value, (list, tuple)) or len(value) != 3 or
            any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0 for v in value)):
        raise ProgramError('INVALID_COLOR', 'A colour is [r, g, b] (0-255) or "#rrggbb"')
    scale = 1. if max(value) <= 1 else 255.
    return tuple(min(1., float(v) / scale) for v in value)


def hex_color(rgb):
    return '#' + ''.join(f'{int(round(v * 255)):02x}' for v in rgb_unit(rgb))


def whole_step(value):
    """A colour channel (0..1) as the whole step of 255 it means, a quarter of a step above it: SolidWorks cuts what is
    written down to a step, so 0.4941 (126 of 255 read back and rounded) became 125 (125 of the 256 steps lost one that
    way)."""
    step = round(float(value) * 255.)
    return min(1., (step + .25) / 255.) if step > 0 else 0.


def material_values(rgb, transparency=0.):
    r, g, b = (whole_step(v) for v in rgb_unit(rgb))
    transparency = 0. if transparency is None else max(0., min(1., float(transparency)))
    return [r, g, b, *PROPERTIES, transparency, 0.]


def _verified(read_back, values):
    try:
        back = [float(v) for v in list(read_back or [])]
    except (TypeError, ValueError):
        return False
    # SolidWorks keeps 8 bits per channel: 0.79 reads back as 201/255.
    return len(back) >= 3 and all(abs(back[i] - values[i]) < .006 for i in range(3))


# Counts colour writes through the server (faces, bodies, features, script assignments): a checkpoint of an
# unsaved part is reused only while no colour was written since.
APPEARANCE_WRITES = [0]


def write_face(face, values):
    """Colour one face through a VT_R8 array; True when the read-back agrees."""
    APPEARANCE_WRITES[0] += 1
    face = typed(face, 'IFace2') or face
    face.MaterialPropertyValues = array_r8(values)
    return _verified(com_get(face, 'MaterialPropertyValues', default=None), values)


def paint_body_faces(body, values):
    """Give every face of a body the body colour; returns how many faces kept it.

    In SolidWorks a face colour (model.appearance, set_face_colors) wins over the colour of
    its body: without this a recoloured body keeps showing its old face colours.
    """
    count = 0
    for face in com_get(body, 'GetFaces') or []:
        if write_face(face, values):
            count += 1
    return count


def set_material_values(target, values, attribute='MaterialPropertyValues'):
    """What `obj.MaterialPropertyValues = values` should do: a VT_R8 array write, read back.

    execute_python rewrites such assignments to this call, so a list or tuple never reaches
    COM unmarshalled. Raises with a clear message when SolidWorks does not keep the values.
    """
    from win32com.client import VARIANT
    values = list(values.value) if isinstance(values, VARIANT) else [float(v) for v in values]
    values = [whole_step(v) if index < 3 and 0. <= v <= 1. else v for index, v in enumerate(values)]
    APPEARANCE_WRITES[0] += 1
    setattr(target, attribute, array_r8(values))
    back = com_get(target, attribute, default=None)
    if back is None:
        raise ProgramError('MATERIAL_WRITE_UNVERIFIED',
                           f'{attribute} reads back None on this object: for a body use set_rgb(body, rgb) or '
                           'expert_tools set_body_color; IBody2.MaterialPropertyValues is obsolete')
    if not _verified(back, values):
        raise ProgramError('MATERIAL_WRITE_MISMATCH', f'{attribute} did not keep the written values',
                           written=[round(v, 4) for v in values], read_back=[round(float(v), 4) for v in back])
    return [round(float(v), 4) for v in back]


def set_rgb(target, rgb, transparency=None, automation=None):
    """Colour a face, body or feature: picks the right member and verifies the write."""
    values = material_values(rgb, transparency or 0.)
    face = typed(target, 'IFace2')
    if face is not None and com_get(face, 'GetFeature', default=_NONE) is not _NONE and \
            com_get(face, 'GetArea', default=None) is not None:
        if not write_face(face, values):
            raise ProgramError('MATERIAL_WRITE_MISMATCH', 'The face colour did not verify')
        return {'kind': 'face', 'rgb': hex_color(rgb)}
    body = typed(target, 'IBody2')
    if body is not None and com_get(body, 'GetFaces', default=None) is not None:
        if automation is None:
            from .. import server
            automation = server.sw_automation
        doc = automation.app.ActiveDoc
        info = automation._write_material_props(doc, body, values)
        if not info.get('verified'):
            raise ProgramError('MATERIAL_WRITE_MISMATCH', 'The body colour did not verify', **info)
        return {'kind': 'body', 'rgb': hex_color(rgb), 'faces': paint_body_faces(body, values)}
    feature = typed(target, 'IFeature')
    if feature is not None:
        # swThisConfiguration = 1; no configuration names.
        feature.SetMaterialPropertyValues2(array_r8(values), 1, None)
        back = com_get(feature, 'GetMaterialPropertyValues2', 1, None, default=None)
        if not _verified(back, values):
            raise ProgramError('MATERIAL_WRITE_MISMATCH', 'The feature colour did not verify')
        return {'kind': 'feature', 'rgb': hex_color(rgb)}
    raise ProgramError('INVALID_ARGUMENT', 'set_rgb colours an IFace2, IBody2 or IFeature')


_NONE = object()


class MaterialWriteRewriter(ast.NodeTransformer):
    """`x.MaterialPropertyValues = v` becomes `set_material_values(x, v, 'MaterialPropertyValues')`."""

    ATTRIBUTES = {'MaterialPropertyValues', 'MaterialPropertyValues2'}

    def __init__(self):
        self.rewritten = 0

    def visit_Assign(self, node):
        self.generic_visit(node)
        if len(node.targets) == 1 and isinstance(node.targets[0], ast.Attribute) and \
                node.targets[0].attr in self.ATTRIBUTES:
            self.rewritten += 1
            call = ast.Call(func=ast.Name(id='set_material_values', ctx=ast.Load()),
                            args=[node.targets[0].value, node.value, ast.Constant(node.targets[0].attr)],
                            keywords=[])
            return ast.copy_location(ast.Expr(value=call), node)
        return node


def guard_material_writes(code, filename='<mcp-execute-python>'):
    """Compiled code with every MaterialPropertyValues assignment routed through set_material_values."""
    tree = ast.parse(code, filename=filename, mode='exec')
    rewriter = MaterialWriteRewriter()
    tree = ast.fix_missing_locations(rewriter.visit(tree))
    return compile(tree, filename, 'exec'), rewriter.rewritten


# ---------------------------------------------------------------------------------------------
# Face rules
# ---------------------------------------------------------------------------------------------

def validate_rules(rules, name='rules'):
    if not isinstance(rules, list) or not 1 <= len(rules) <= 256:
        raise ProgramError('INVALID_ARGUMENT', f'{name} is a list of 1-256 colour rules')
    result = []
    for index, rule in enumerate(rules):
        if not isinstance(rule, dict) or set(rule) - RULE_KEYS or 'rgb' not in rule:
            raise ProgramError('INVALID_ARGUMENT', f'{name}[{index}] is {{rgb, component | region | body | '
                                                   'feature, surface_kind, bbox, normal_dir (normal_tolerance_deg, '
                                                   'normal_min_share), inside_outline, transparency, label}')
        if 'region' in rule and 'inside_outline' in rule:
            raise ProgramError('INVALID_ARGUMENT', f'{name}[{index}]: region or inside_outline, not both')
        item = dict(rule)
        item['rgb'] = hex_color(rule['rgb'])
        from ..colour_rules import validate_selectors
        validate_selectors(item, f'{name}[{index}]')
        if 'surface_kind' in item and item['surface_kind'] not in SURFACE_KINDS:
            raise ProgramError('INVALID_ARGUMENT', 'surface_kind is one of ' + ', '.join(sorted(SURFACE_KINDS)))
        if 'bbox' in item:
            box = item['bbox']
            if (not isinstance(box, list) or len(box) != 2 or
                    any(not isinstance(p, list) or len(p) != 3 for p in box)):
                raise ProgramError('INVALID_ARGUMENT', f'{name}[{index}].bbox is [[min x,y,z],[max x,y,z]]')
            item['bbox'] = [[min(a, b) for a, b in zip(*box)], [max(a, b) for a, b in zip(*box)]]
        result.append(item)
    return result


def _component_scopes(record):
    """{component: every component whose result ends in it (itself included)}."""
    components = ((record or {}).get('native') or {}).get('components') or {}
    scopes = {name: {name} for name in components}
    for name, item in components.items():
        owner, seen = item.get('consumed_by'), {name}
        while owner and owner not in seen:
            scopes.setdefault(owner, {owner}).add(name)
            seen.add(owner)
            owner = (components.get(owner) or {}).get('consumed_by')
    # The pieces a split region cut out of the faces of its host belong to the split feature: they are still faces
    # of the host (and of whatever consumed it).
    for region, host in _region_hosts(record).items():
        for scope in scopes.values():
            if host in scope:
                scope.add(region)
    return scopes


def _region_hosts(record):
    """{split region: the component whose faces it divides}."""
    hosts = {}
    for node in ((record or {}).get('program') or {}).get('nodes') or []:
        if node.get('kind') == 'split_region':
            geometry = node.get('geometry') or {}
            hosts[node['id']] = (geometry.get('seeds') or [None])[(geometry.get('roles') or {}).get('host', 0)]
    return hosts


def _in_reach(rule, record, bodies):
    """Whether the faces a rule is about lie on bodies: a repaint of the bodies an edit changed says nothing of the
    rules of the others, and its answer named every one of them in rules_without_faces."""
    if bodies is None:
        return True
    if rule.get('body'):
        return rule['body'] in bodies
    components = ((record or {}).get('native') or {}).get('components') or {}
    name, seen = rule.get('component') or _region_hosts(record).get(rule.get('region')), set()
    while name not in seen and (components.get(name) or {}).get('consumed_by'):
        seen.add(name)
        name = components[name]['consumed_by']
    own = (components.get(name) or {}).get('bodies')
    return not own or bool(set(own) & set(bodies))


def _mirror_planes(record):
    """{mirror component: the 3x4 reflection (mm) that takes its faces to those of its seeds}."""
    from ..shape_motions import mirror_motion
    planes = {}
    for node in ((record or {}).get('program') or {}).get('nodes') or []:
        geometry = {'plane': 'Right', **(node.get('geometry') or {})}
        if node.get('kind') == 'mirror' and (geometry.get('frame') or geometry['plane'] in MIRROR_AXIS):
            planes[node['id']] = mirror_motion(geometry)
    return planes


def _mirror_seeds(record):
    """{mirror component: the components it copies}."""
    return {node['id']: set((node.get('geometry') or {}).get('seeds') or [])
            for node in ((record or {}).get('program') or {}).get('nodes') or [] if node.get('kind') == 'mirror'}


def face_facets(face):
    """{sample, normal, facet_normals, facet_areas} of a face from its display tessellation, None where unknown.

    sample is an interior point in mm: the centroid of the largest facet moved onto the face (shape_regions.face_sample
    measured why); normal is the outward unit normal there. facet_normals and facet_areas (mm2) give every facet: its
    normal is the mean of its vertex normals, which point out of the solid (native_mesh.body_mesh); normal_dir rules
    weigh them by area. Without vertex normals the facet winding is not trusted and no normal is given.
    """
    result = {'sample': None, 'normal': None, 'facet_normals': None, 'facet_areas': None}
    try:
        face = typed(face, 'IFace2') or face
        points = np.asarray(face.GetTessTriangles(True) or (), float).reshape(-1, 3, 3)
        if not len(points):
            return result
        vertex = np.asarray(face.GetTessNorms() or (), float).reshape(-1, 3, 3)
        areas = np.linalg.norm(np.cross(points[:, 1] - points[:, 0], points[:, 2] - points[:, 0]), axis=1) * .5e6
        k = int(np.argmax(areas))
        centre = points[k].mean(axis=0)
        closest = list(face.GetClosestPointOn(*[float(v) for v in centre]) or [])
        result['sample'] = (np.asarray(closest[:3], float) if len(closest) >= 3 else centre) * 1000.
        if vertex.shape == points.shape:
            total = vertex.sum(axis=1)
            length = np.linalg.norm(total, axis=1)
            usable = length > 1e-12
            normals = np.divide(total, length[:, None], out=np.zeros_like(total), where=usable[:, None])
            result.update(facet_normals=normals, facet_areas=np.where(usable, areas, 0.),
                          normal=normals[k] if usable[k] else None)
        return result
    except Exception:
        return result


def face_point_normal(face):
    """(interior point mm, outward unit normal) of a face, or (None, None): see face_facets."""
    sample = face_facets(face)
    return sample['sample'], sample['normal']


def face_normal_share(face, rule):
    """The share of the area of a collected face whose normal lies within the rule's normal_tolerance_deg of its
    normal_dir, or None without normals. Facets weigh by area; a face known by one normal counts as a whole."""
    tolerance = float(rule.get('normal_tolerance_deg', DEFAULT_NORMAL_TOLERANCE_DEG))
    if face.get('facet_normals') is not None and face.get('facet_areas') is not None:
        share = normal_share(face['facet_normals'], face['facet_areas'], rule['normal_dir'], tolerance)
        if share is not None:
            return share
    normal = face.get('normal')
    if normal is None:
        return None
    return 1. if float(np.dot(normal, rule['normal_dir'])) >= math.cos(math.radians(tolerance)) - 1e-9 else 0.


# What the colour rules read and write of a face.
FACE_MEMBERS = ('GetFeature', 'GetSurface', 'GetBox', 'GetArea', 'GetTessTriangles', 'GetTessNorms', 'GetClosestPointOn',
                'MaterialPropertyValues')


def collect_faces(automation, doc, record, need_geometry=True, need_kind=False, need_sample=False, bodies=None):
    """Faces of every solid body with the feature and component that made them; need_sample adds an interior point,
    the outward normal there and the normals and areas of the facets (normal_dir and inside_outline rules).
    bodies: names of the bodies to read (the bodies a change touched), None for all."""
    from .com_helpers import surface_kind
    from .com_lists import raw_array, typed_list
    from .shape_parametric import feature_owners
    owners = feature_owners(((record or {}).get('native') or {}).get('ownership'))
    faces = []
    wanted = set(bodies) if bodies is not None else None
    for body in automation._get_solid_bodies(doc) or []:
        body_name = str(com_get(body, 'Name'))
        if wanted is not None and body_name not in wanted:
            continue
        found = list(raw_array(body, 'GetFaces') or [])
        # 10 325 faces of a car body asked one by one for their interface took half a minute (com_lists).
        for index, (face, wrapped) in enumerate(zip(found, typed_list(found, 'IFace2', FACE_MEMBERS, typed))):
            face = wrapped or face
            feature = com_get(face, 'GetFeature', default=None)
            feature_name = str(com_get(feature, 'Name', default='')) if feature is not None else ''
            item = {'body': body_name, 'index': index, 'face': face, 'feature': feature_name,
                    'feature_ref': feature, 'component': owners.get(feature_name, feature_name)}
            if need_kind:
                try:
                    item['kind'] = surface_kind(face)
                except Exception:
                    item['kind'] = 'other'
            if need_sample:
                item.update(face_facets(face))
            if need_geometry:
                box = [float(v) * 1000. for v in list(com_get(face, 'GetBox', default=None) or [])]
                if len(box) >= 6:
                    item['box'] = (box[:3], box[3:6])
                    item['centre'] = [(a + b) / 2 for a, b in zip(box[:3], box[3:6])]
                item['area'] = float(com_get(face, 'GetArea', default=0.) or 0.) * 1e6
            faces.append(item)
    return faces


def outline_zone(automation, doc, faces, rule):
    """({(body, face index)} seen through the outline of an inside_outline rule, the direction used): rays from the
    feet of the face points on the outline plane against the rule's body (else every visible solid body: a hidden
    body is neither seen nor hides anything, as in the native views); without a direction the plane normal is tried
    first, then its opposite."""
    from ..colour_rules import first_seen, outline_candidates, outline_plan
    from .native_mesh import visible
    from .shape_regions import cast_rays
    plan = outline_plan(rule['inside_outline'])
    hidden = set()
    if 'body' in rule:
        body = automation._find_body(doc, rule['body'])
        bodies = [body] if body is not None else []
    else:
        every = list(automation._get_solid_bodies(doc) or [])
        bodies = [body for body in every if visible(body)]
        hidden = {str(com_get(body, 'Name')) for body in every if not visible(body)}
    positions = [i for i, face in enumerate(faces) if face.get('sample') is not None and
                 ('body' not in rule or face['body'] == rule['body']) and face['body'] not in hidden]
    if not positions or not bodies:
        return set(), None
    samples = np.array([faces[i]['sample'] for i in positions], float)
    normal = np.asarray(plan['frame']['normal'], float)
    for direction in ([plan['direction']] if plan['direction'] is not None else [normal, -normal]):
        chosen, feet, t = outline_candidates(plan, samples, direction)
        if not len(chosen):
            continue
        hits = cast_rays(doc, bodies, feet[chosen], direction)
        seen = first_seen(t[chosen], [None if hit is None else float(hit['distance']) for hit in hits])
        members = {(faces[positions[i]]['body'], faces[positions[i]]['index']) for i in chosen[seen]}
        if members:
            return members, [round(float(v), 6) + 0. for v in direction]      # + 0. turns -0.0 into 0.0
    return set(), None


def _matches(face, rule, scopes, zone=None):
    if 'component' in rule and face['component'] not in scopes.get(rule['component'], {rule['component']}):
        return False
    if ('region' in rule or 'inside_outline' in rule) and (face['body'], face['index']) not in (zone or ()):
        return False
    if 'normal_dir' in rule:
        share = face_normal_share(face, rule)
        if share is None or share < float(rule.get('normal_min_share', DEFAULT_NORMAL_MIN_SHARE)) - 1e-9:
            return False
    if 'body' in rule and face['body'] != rule['body']:
        return False
    if 'feature' in rule and face['feature'] != rule['feature']:
        return False
    if 'surface_kind' in rule and face.get('kind') != rule['surface_kind']:
        return False
    if 'bbox' in rule:
        centre = face.get('centre')
        low, high = rule['bbox']
        if centre is None or any(not low[i] <= centre[i] <= high[i] for i in range(3)):
            return False
    return True


DRAFT_BOX_MARGIN_MM = .05


def _consumers(components, name):
    """The components that took name in, nearest first (Slot -> Base -> BaseRim)."""
    chain, owner, seen = [], (components.get(name) or {}).get('consumed_by'), {name}
    while owner and owner not in seen:
        chain.append(owner)
        seen.add(owner)
        owner = (components.get(owner) or {}).get('consumed_by')
    return chain


def _consumed_rules(record, rules, faces, scopes):
    """{rule number: (consumers, low, high)} for rules on a component that owns no face.

    A component a Boolean consumed (a cutter, a tool body) leaves faces that belong to the
    combine feature: its slot walls are faces of Base. Such a rule takes the faces of the
    consuming components that lie inside the drafted box of the component.
    """
    components = ((record or {}).get('native') or {}).get('components') or {}
    wanted = [number for number, rule in enumerate(rules) if 'component' in rule and
              _consumers(components, rule['component']) and
              not any(face['component'] in scopes.get(rule['component'], {rule['component']}) for face in faces)]
    if not wanted:
        return {}
    from .mesh_reference import _draft_boxes
    _, boxes = _draft_boxes(record)
    result = {}
    for number in wanted:
        name = rules[number]['component']
        entry = (boxes or {}).get(name)
        if entry is None:
            continue
        low, high = (np.asarray(v, float) for v in entry['box'])
        result[number] = (set(_consumers(components, name)), low - DRAFT_BOX_MARGIN_MM, high + DRAFT_BOX_MARGIN_MM)
    return result


def _inside_draft_box(face, rule, scope, scopes):
    consumers, low, high = scope
    box = face.get('box')
    if face['component'] not in consumers or box is None:
        return False
    if np.any(np.asarray(box[0], float) < low) or np.any(np.asarray(box[1], float) > high):
        return False
    return _matches(face, {key: value for key, value in rule.items() if key != 'component'}, scopes)


# The instances of a mirror or a pattern take the colours of their seed faces again
# at every rebuild while the feature propagates visual properties (PropagateVisualProperty, on by default). Probe e1 on
# SW2026 SP2.1: a mirrored box written green turned red with its seed at the next rebuild; with the property off it kept
# green. The data the instance faces read back always matched the display.
INSTANCE_FEATURES = {'MirrorSolid': 'IMirrorSolidFeatureData', 'MirrorPattern': 'IMirrorPatternFeatureData',
                     'LPattern': 'ILinearPatternFeatureData', 'CirPattern': 'ICircularPatternFeatureData',
                     'CurvePattern': 'ICurveDrivenPatternFeatureData', 'SketchPattern': 'ISketchPatternFeatureData',
                     'TablePattern': 'ITablePatternFeatureData', 'FillPattern': 'IFillPatternFeatureData'}
INSTANCE_NOTE = ('SolidWorks gives the faces of these mirror or pattern instances the colours of their seed faces '
                 'again at every rebuild (PropagateVisualProperty of the feature): colour the seed, or call again with '
                 'keep_instance_colours=true to switch the propagation off and keep the colours written here')


def instance_features(faces, positions):
    """{feature name: {feature, type, interface, bodies, faces}} of the mirror and pattern features that made the faces
    at positions and propagate the visual properties of their seed."""
    found, checked = {}, {}
    for position in positions:
        face = faces[position]
        name, feature = face.get('feature'), face.get('feature_ref')
        if not name or feature is None:
            continue
        if name not in checked:
            kind = str(com_get(feature, 'GetTypeName2', default='') or '')
            interface = INSTANCE_FEATURES.get(kind)
            propagates = False
            if interface:
                data = typed(com_get(feature, 'GetDefinition', default=None), interface)
                propagates = bool(com_get(data, 'PropagateVisualProperty', default=False)) if data is not None \
                    else False
            checked[name] = (kind, interface) if propagates else None
        if checked[name] is None:
            continue
        entry = found.setdefault(name, {'feature': feature, 'type': checked[name][0], 'interface': checked[name][1],
                                        'bodies': set(), 'faces': 0})
        entry['bodies'].add(face['body'])
        entry['faces'] += 1
    return found


def stop_propagation(doc, feature, interface):
    """Switch PropagateVisualProperty off on a mirror or pattern feature (ModifyDefinition); True when it is off. The
    answers of AccessSelections and ModifyDefinition are read, and the selection access is released whenever the
    definition was not modified (the review of 6.46.0rc22)."""
    from .com_utils import is_rpc_disconnect
    data = typed(com_get(feature, 'GetDefinition', default=None), interface)
    if data is None:
        return False
    accessed = modified = False
    try:
        accessed = bool(data.AccessSelections(doc, None))
        if accessed:
            data.PropagateVisualProperty = False
            modified = bool(typed(feature, 'IFeature').ModifyDefinition(data, doc, None))
    except Exception as exc:
        if is_rpc_disconnect(exc):
            raise
        modified = False
    if not modified:
        if accessed:
            try:
                data.ReleaseSelectionAccess()
            except Exception as exc:
                if is_rpc_disconnect(exc):
                    raise
        return False
    check = typed(com_get(feature, 'GetDefinition', default=None), interface)
    return check is not None and not bool(com_get(check, 'PropagateVisualProperty', default=True))


def paint_faces(automation, doc, record, rules, propagate_mirror=True, bodies=None, keep_instance_colours=False):
    """Apply colour rules to the faces of the open part; returns a report of what got which colour.

    bodies: only the faces of these bodies (the others keep the colours they have). A face that already has the
    colour of its rule is not written again (unchanged in the report). keep_instance_colours: switch the propagation of
    visual properties off on the mirror and pattern features whose instance faces a rule colours, so that the colours
    written here stay after a rebuild (otherwise listed in instance_colours).
    """
    rules = validate_rules(rules)
    need_kind = any('surface_kind' in rule for rule in rules)
    need_sample = any('normal_dir' in rule or 'inside_outline' in rule for rule in rules)
    from ..shape_motions import points as moved_points
    planes = _mirror_planes(record) if propagate_mirror and bodies is None else {}
    need_geometry = bool(planes) or any('bbox' in rule for rule in rules) or any('component' in rule for rule in rules)
    faces = collect_faces(automation, doc, record, need_geometry=need_geometry, need_kind=need_kind,
                          need_sample=need_sample, bodies=bodies)
    scopes = _component_scopes(record)
    consumed = _consumed_rules(record, rules, faces, scopes)
    zones, outlines = {}, []
    for number, rule in enumerate(rules):
        if 'region' in rule:
            # A zone is found again from the geometry each time (shape_regions): rebuilt faces keep the colour.
            from .shape_regions import resolve_zone
            zones[number] = set(resolve_zone(automation, doc, record, rule['region']))
        elif 'inside_outline' in rule:
            # So are the faces seen through an outline (D6): a split line or a cut that makes new faces keeps them.
            zones[number], direction = outline_zone(automation, doc, faces, rule)
            outlines.append({'rule': rule.get('label') or number, 'faces': len(zones[number]),
                             'direction': direction})
    decided = {}
    used = [0] * len(rules)
    # normal_dir rules report the faces they took and those facing that way over less than normal_min_share of
    # their area (a rounded edge, the side of a knob): the rule without its normal keys would have taken them.
    facing = {number: {'rule': rule.get('label') or number, 'faces': 0, 'partly_facing': 0}
              for number, rule in enumerate(rules) if 'normal_dir' in rule}
    loose = {number: {key: value for key, value in rules[number].items() if key not in NORMAL_KEYS}
             for number in facing}
    for position, face in enumerate(faces):
        for number, rule in enumerate(rules):
            if _matches(face, rule, scopes, zones.get(number)) or (
                    number in consumed and _inside_draft_box(face, rule, consumed[number], scopes)):
                decided[position] = number
                if number in facing:
                    facing[number]['faces'] += 1
            elif number in facing and _matches(face, loose[number], scopes, zones.get(number)):
                if (face_normal_share(face, rule) or 0.) > 0.:
                    facing[number]['partly_facing'] += 1
        if position in decided:
            used[decided[position]] += 1
    copied, unmatched = 0, 0
    if planes:
        # A mirrored face takes the colour of its mirror image on the seed side; a mirror whose
        # seeds got no colour in this call is left alone (and not counted as unmatched).
        sources = [(position, face) for position, face in enumerate(faces)
                   if position in decided and face['component'] not in planes and face.get('centre')]
        seeds = _mirror_seeds(record)
        coloured = {face['component'] for _, face in sources}
        for position, face in enumerate(faces):
            reflection = planes.get(face['component'])
            if reflection is None or position in decided or not face.get('centre'):
                continue
            seed_scope = set().union(*(scopes.get(seed, {seed}) for seed in seeds.get(face['component'], ())))
            if seed_scope and not (seed_scope & coloured):
                continue
            image = moved_points(reflection, [face['centre']])[0]
            best, best_score = None, None
            for source_position, source in sources:
                score = (sum(abs(a - b) for a, b in zip(image, source['centre'])) +
                         .01 * abs(source['area'] - face['area']))
                if best_score is None or score < best_score:
                    best, best_score = source_position, score
            if best is not None and best_score < 1.:
                decided[position] = decided[best]
                copied += 1
            else:
                unmatched += 1
    instances = instance_features(faces, decided)
    if keep_instance_colours and instances:
        kept = [name for name, item in instances.items() if stop_propagation(doc, item['feature'], item['interface'])]
        if kept:
            # The changed definitions rebuilt the instances: their faces are new objects, so read and paint again.
            report = paint_faces(automation, doc, record, rules, propagate_mirror, bodies, keep_instance_colours=False)
            report['instance_colours_kept'] = kept
            return report
    painted, failed, unchanged = 0, [], 0
    per_body = {}
    for position, number in decided.items():
        face, rule = faces[position], rules[number]
        values = material_values(rule['rgb'], rule.get('transparency'))
        current = com_get(typed(face['face'], 'IFace2') or face['face'], 'MaterialPropertyValues', default=None)
        if _verified(current, values) and (len(list(current or [])) < 8 or
                                           abs(float(list(current)[7]) - values[7]) < .006):
            # P2: one read instead of a write and its read-back for a face that has its colour already.
            unchanged += 1
            painted += 1
            per_body.setdefault(face['body'], {}).setdefault(rule['rgb'], 0)
            per_body[face['body']][rule['rgb']] += 1
            continue
        if write_face(face['face'], values):
            painted += 1
            per_body.setdefault(face['body'], {}).setdefault(rule['rgb'], 0)
            per_body[face['body']][rule['rgb']] += 1
        else:
            failed.append({'body': face['body'], 'face': face['index']})
    try:
        doc.GraphicsRedraw2()
    except Exception:
        pass
    return {'faces_total': len(faces), 'faces_painted': painted, 'faces_unchanged': unchanged,
            **({'bodies': sorted(set(bodies))} if bodies is not None else {}), 'mirror_copied': copied,
            'mirror_unmatched': unmatched, 'write_failed': failed[:10], 'write_failed_count': len(failed),
            'per_body': per_body,
            'rules_without_faces': [rule.get('label') or rule.get('component') or rule.get('region') or
                                    rule.get('body') or rule.get('feature') or index for index, (rule, count) in
                                    enumerate(zip(rules, used)) if not count and _in_reach(rule, record, bodies)],
            **({'matched_in_draft_box': sorted({rules[number]['component'] for number in consumed})}
               if consumed else {}),
            **({'inside_outline': outlines} if outlines else {}),
            **({'normal_dir': list(facing.values())} if facing else {}),
            **({'instance_colours': [{'feature': name, 'type': item['type'], 'bodies': sorted(item['bodies']),
                                      'faces': item['faces']} for name, item in instances.items()],
                'instance_colours_note': INSTANCE_NOTE} if instances else {}),
            'method': 'IFace2.MaterialPropertyValues as VT_R8 arrays, read back'}


def program_rules(record):
    """The appearance rules of the embedded program (model.appearance), as face rules."""
    rules = []
    program = (record or {}).get('program') or {}
    regions = {node['id'] for node in program.get('nodes') or [] if node.get('kind') == 'split_region'}
    for item in program.get('appearances') or []:
        key = 'region' if item['component'] in regions else 'component'
        rule = {key: item['component'], 'rgb': item['rgb']}
        for key in ('surface_kind', 'bbox', 'transparency'):
            if item.get(key) is not None:
                rule[key] = item[key]
        rules.append(rule)
    return rules


def apply_program_appearance(automation, doc, record, bodies=None):
    """Re-apply model.appearance rules after a build; never fails the build. bodies: only the faces of these bodies
    (the bodies an edit changed)."""
    rules = program_rules(record)
    if not rules:
        return None
    try:
        return paint_faces(automation, doc, record, rules, bodies=bodies)
    except Exception as exc:
        return {'error': f'{type(exc).__name__}: {exc}', 'code': getattr(exc, 'code', 'APPEARANCE_NOT_APPLIED')}
