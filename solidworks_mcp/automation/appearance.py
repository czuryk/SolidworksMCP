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

from ..shape_program import ProgramError
from .com_utils import array_r8, com_get, typed

PROPERTIES = (1.0, 1.0, .45, .35)        # ambient, diffuse, specular, shininess
MIRROR_AXIS = {'Right': 0, 'Top': 1, 'Front': 2}
SURFACE_KINDS = {'plane', 'cylinder', 'cone', 'sphere', 'torus', 'bspline', 'other'}
RULE_KEYS = {'component', 'body', 'feature', 'surface_kind', 'bbox', 'rgb', 'transparency', 'label'}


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


def material_values(rgb, transparency=0.):
    r, g, b = rgb_unit(rgb)
    transparency = 0. if transparency is None else max(0., min(1., float(transparency)))
    return [r, g, b, *PROPERTIES, transparency, 0.]


def _verified(read_back, values):
    try:
        back = [float(v) for v in list(read_back or [])]
    except (TypeError, ValueError):
        return False
    # SolidWorks keeps 8 bits per channel: 0.79 reads back as 201/255.
    return len(back) >= 3 and all(abs(back[i] - values[i]) < .006 for i in range(3))


def write_face(face, values):
    """Colour one face through a VT_R8 array; True when the read-back agrees."""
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
            raise ProgramError('INVALID_ARGUMENT', f'{name}[{index}] is {{rgb, component | body | feature, '
                                                   'surface_kind, bbox, transparency, label}')
        item = dict(rule)
        item['rgb'] = hex_color(rule['rgb'])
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
    return scopes


def _mirror_planes(record):
    planes = {}
    for node in ((record or {}).get('program') or {}).get('nodes') or []:
        if node.get('kind') == 'mirror':
            plane = (node.get('geometry') or {}).get('plane', 'Right')
            if plane in MIRROR_AXIS:
                planes[node['id']] = MIRROR_AXIS[plane]
    return planes


def _mirror_seeds(record):
    """{mirror component: the components it copies}."""
    return {node['id']: set((node.get('geometry') or {}).get('seeds') or [])
            for node in ((record or {}).get('program') or {}).get('nodes') or [] if node.get('kind') == 'mirror'}


def collect_faces(automation, doc, record, need_geometry=True, need_kind=False):
    """Faces of every solid body with the feature and component that made them."""
    from .com_helpers import surface_kind
    from .shape_parametric import feature_owners
    owners = feature_owners(((record or {}).get('native') or {}).get('ownership'))
    faces = []
    for body in automation._get_solid_bodies(doc) or []:
        body_name = str(com_get(body, 'Name'))
        for index, face in enumerate(com_get(body, 'GetFaces') or []):
            face = typed(face, 'IFace2') or face
            feature = com_get(face, 'GetFeature', default=None)
            feature_name = str(com_get(feature, 'Name', default='')) if feature is not None else ''
            item = {'body': body_name, 'index': index, 'face': face, 'feature': feature_name,
                    'component': owners.get(feature_name, feature_name)}
            if need_kind:
                try:
                    item['kind'] = surface_kind(face)
                except Exception:
                    item['kind'] = 'other'
            if need_geometry:
                box = [float(v) * 1000. for v in list(com_get(face, 'GetBox', default=None) or [])]
                if len(box) >= 6:
                    item['box'] = (box[:3], box[3:6])
                    item['centre'] = [(a + b) / 2 for a, b in zip(box[:3], box[3:6])]
                item['area'] = float(com_get(face, 'GetArea', default=0.) or 0.) * 1e6
            faces.append(item)
    return faces


def _matches(face, rule, scopes):
    if 'component' in rule and face['component'] not in scopes.get(rule['component'], {rule['component']}):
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


def paint_faces(automation, doc, record, rules, propagate_mirror=True):
    """Apply colour rules to the faces of the open part; returns a report of what got which colour."""
    rules = validate_rules(rules)
    need_kind = any('surface_kind' in rule for rule in rules)
    planes = _mirror_planes(record) if propagate_mirror else {}
    need_geometry = bool(planes) or any('bbox' in rule for rule in rules) or any('component' in rule for rule in rules)
    faces = collect_faces(automation, doc, record, need_geometry=need_geometry, need_kind=need_kind)
    scopes = _component_scopes(record)
    consumed = _consumed_rules(record, rules, faces, scopes)
    decided = {}
    used = [0] * len(rules)
    for position, face in enumerate(faces):
        for number, rule in enumerate(rules):
            if _matches(face, rule, scopes) or (number in consumed and
                                                _inside_draft_box(face, rule, consumed[number], scopes)):
                decided[position] = number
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
            axis = planes.get(face['component'])
            if axis is None or position in decided or not face.get('centre'):
                continue
            seed_scope = set().union(*(scopes.get(seed, {seed}) for seed in seeds.get(face['component'], ())))
            if seed_scope and not (seed_scope & coloured):
                continue
            image = list(face['centre'])
            image[axis] = -image[axis]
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
    painted, failed = 0, []
    per_body = {}
    for position, number in decided.items():
        face, rule = faces[position], rules[number]
        values = material_values(rule['rgb'], rule.get('transparency'))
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
    return {'faces_total': len(faces), 'faces_painted': painted, 'mirror_copied': copied,
            'mirror_unmatched': unmatched, 'write_failed': failed[:10], 'write_failed_count': len(failed),
            'per_body': per_body,
            'rules_without_faces': [rule.get('label') or rule.get('component') or rule.get('body') or
                                    rule.get('feature') or index for index, (rule, count) in
                                    enumerate(zip(rules, used)) if not count],
            **({'matched_in_draft_box': sorted({rules[number]['component'] for number in consumed})}
               if consumed else {}),
            'method': 'IFace2.MaterialPropertyValues as VT_R8 arrays, read back'}


def program_rules(record):
    """The appearance rules of the embedded program (model.appearance), as face rules."""
    rules = []
    for item in ((record or {}).get('program') or {}).get('appearances') or []:
        rule = {'component': item['component'], 'rgb': item['rgb']}
        for key in ('surface_kind', 'bbox', 'transparency'):
            if item.get(key) is not None:
                rule[key] = item[key]
        rules.append(rule)
    return rules


def apply_program_appearance(automation, doc, record):
    """Re-apply model.appearance rules after a build; never fails the build."""
    rules = program_rules(record)
    if not rules:
        return None
    try:
        return paint_faces(automation, doc, record, rules)
    except Exception as exc:
        return {'error': f'{type(exc).__name__}: {exc}', 'code': getattr(exc, 'code', 'APPEARANCE_NOT_APPLIED')}
