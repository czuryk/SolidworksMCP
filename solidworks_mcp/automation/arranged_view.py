"""Pictures of an assembly arranged for the one who looks at them: components hidden, moved apart or in a pose, shown
opaque, cut by a plane, named.

Hiding a component leaves the assembly changed, so nearly every picture for the user came from a script that closed the
document without saving it. Here the components move in the view only. Probed on 27.12.2026 (SW2026 SP2.1):
IComponent2.PresentationTransform is applied after Transform2, in the space of the assembly; neither it nor a section
view changes Transform2, the update stamp or the save flag, and a component moved a kilometre away is hidden. Only
opaque has to change an appearance: it is put back, and an assembly that had nothing to save is saved again.
"""

from __future__ import annotations

import math

import numpy as np

from ..shape_program import ProgramError
from .com_utils import array_r8, com_get, typed
from .motion_rules import affine

# Out of every frame whatever the look direction: no camera looks along this odd vector (metres).
AWAY = [1., 0., 0., 0., 1., 0., 0., 0., 1., 1234.5, 2718.2, -577.2, 1., 0., 0., 0.]
PLANES = {'X': 'Right Plane', 'Y': 'Top Plane', 'Z': 'Front Plane'}
NORMALS = {'X': (1., 0., 0.), 'Y': (0., 1., 0.), 'Z': (0., 0., 1.)}
MAX_NAMES = 64
ALL = '*'
CAP = 240 + 173 * 256 + 107 * 65536                     # COLORREF of the cut of a part, a light orange


# ---------------------------------------------------------------------------------------------
# What is asked
# ---------------------------------------------------------------------------------------------

def _names(value, what):
    if not isinstance(value, (list, tuple)) or not 1 <= len(value) <= MAX_NAMES or \
            any(not isinstance(name, str) or not name for name in value):
        raise ProgramError('INVALID_ARGUMENT', f'{what} is a list of 1 to {MAX_NAMES} component names', argument=what)
    return list(dict.fromkeys(value))


def _finite(value):
    return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)


def _section(value):
    if not isinstance(value, dict) or set(value) - {'axis', 'offset_mm', 'plane', 'remove'} or \
            ('axis' in value) == ('plane' in value):
        raise ProgramError('INVALID_ARGUMENT', "section is {'axis': 'X' | 'Y' | 'Z', 'offset_mm': 0} or {'plane': name of a "
                           "plane, 'offset_mm': 0}, with 'remove': '+' or '-' (the side cut away; default the one towards "
                           'the eye)', argument='section')
    if 'axis' in value and str(value['axis']).upper() not in PLANES:
        raise ProgramError('INVALID_ARGUMENT', 'section: axis is X, Y or Z', argument='section')
    if 'plane' in value and (not isinstance(value['plane'], str) or not value['plane'].strip()):
        raise ProgramError('INVALID_ARGUMENT', 'section: plane is the name of a plane', argument='section')
    if not _finite(value.get('offset_mm', 0.)):
        raise ProgramError('INVALID_ARGUMENT', 'section: offset_mm is a number', argument='section')
    if value.get('remove') not in (None, '+', '-'):
        raise ProgramError('INVALID_ARGUMENT', "section: remove is '+' or '-' (the side of the plane cut away)",
                           argument='section')
    return {**({'axis': str(value['axis']).upper()} if 'axis' in value else {'plane': value['plane']}),
            'offset_mm': float(value.get('offset_mm') or 0.),
            **({'remove': value['remove']} if value.get('remove') else {})}


def arrangement(hide=None, opaque=None, explode=None, section=None, labels=None, pose=None, highlight=None):
    """The checked options of observe_model, {} when none is given."""
    asked = {}
    if highlight:
        asked['highlight'] = _names(highlight, 'highlight')
    if hide:
        asked['hide'] = _names(hide, 'hide')
    if opaque:
        asked['opaque'] = _names(opaque, 'opaque')
    if explode:
        if not isinstance(explode, dict) or len(explode) > MAX_NAMES or any(
                not isinstance(step, (list, tuple)) or len(step) != 3 or not all(_finite(v) for v in step)
                for step in explode.values()):
            raise ProgramError('INVALID_ARGUMENT', 'explode is {component: [dx, dy, dz]} in mm', argument='explode')
        asked['explode'] = {str(name): [float(v) for v in step] for name, step in explode.items()}
    if section:
        asked['section'] = _section(section)
    if labels:
        if isinstance(labels, list) and all(isinstance(item, dict) and 'component' in item for item in labels):
            labels = {item['component']: item.get('text') or '' for item in labels}
        if not isinstance(labels, dict) or len(labels) > MAX_NAMES or any(
                not isinstance(text, str) or len(text) > 120 for text in labels.values()):
            raise ProgramError('INVALID_ARGUMENT', "labels is {component: text of at most 120 characters}; {'*': ''} names "
                               'every component in view', argument='labels')
        asked['labels'] = {str(name): ' '.join(text.split()) for name, text in labels.items()}
    if pose:
        named = pose.get('name') if isinstance(pose, dict) and len(pose) == 1 else None
        if not isinstance(named, str) and (not isinstance(pose, dict) or not all(_finite(v) for v in pose.values())):
            raise ProgramError('INVALID_ARGUMENT', "pose is {joint: degrees or mm} or {'name': a pose of the program "
                               '(asm.pose)}', argument='pose')
        asked['pose'] = named if isinstance(named, str) else {str(key): float(value) for key, value in pose.items()}
    return asked


# ---------------------------------------------------------------------------------------------
# One arranged view
# ---------------------------------------------------------------------------------------------

def moved_box(box, delta):
    """[x, y, z, X, Y, Z] of a box moved by an ArrayData (its corners, so a turned one is wider than the part)."""
    m = np.asarray(affine(delta), float)
    corners = np.array([[box[i], box[j], box[k]] for i in (0, 3) for j in (1, 4) for k in (2, 5)], float)
    points = corners @ m[:, :3].T + m[:, 3]
    return [*points.min(axis=0).tolist(), *points.max(axis=0).tolist()]


def section_side(section, normal, forward):
    """True when the side the normal points away from is cut (FirstReverseDirection): the asked one, or the half between
    the eye and the plane."""
    if section.get('remove'):
        return section['remove'] == '-'
    return float(np.dot(normal, forward)) > 1e-6


class Arranged:
    """The arrangement of one capture: start() after the frame is known, cut(forward) before each frame, stop() always."""

    def __init__(self, automation, doc, asked, path, assembly=True, moves=None):
        self.automation, self.doc, self.asked, self.path = automation, doc, dict(asked or {}), str(path or '')
        self.assembly, self.items, self.deltas, self.hidden, self.texts = assembly, {}, {}, [], {}
        self._shown, self._painted, self._sectioned, self._was, self._clean = [], [], False, None, None
        self.facts, self.saved_again, self._every, self.opaque, self.highlight = {}, None, False, [], []
        if not assembly:
            wrong = sorted(set(self.asked) - {'section'})
            if wrong or moves:
                raise ProgramError('ASSEMBLY_REQUIRED', f"{', '.join(wrong) or 'moves'} of observe_model arrange the components "
                                   'of an assembly; document_path names a part (section cuts a part too)',
                                   document=self.path, option=(wrong or ['moves'])[0])
            return
        from .assembly_reading import components, known_names
        self.items = {str(com_get(item, 'Name2')): item for item in components(automation, doc)}
        named = lambda names, what: self._known(known_names(doc, list(names), self.items), names, what)
        self.hidden = named(self.asked.get('hide') or (), 'hide')
        self.opaque = named(self.asked.get('opaque') or (), 'opaque')
        self.highlight = named(self.asked.get('highlight') or (), 'highlight')
        self.deltas = {name: list(delta) for name, delta in (moves or {}).items()}
        if 'pose' in self.asked:
            from .pose_program import pose_deltas
            found, self.facts['pose'] = pose_deltas(automation, doc, self.path, self.asked['pose'])
            self.deltas.update(found)
        for name, step in zip(named(self.asked.get('explode') or {}, 'explode'), (self.asked.get('explode') or {}).values()):
            from .motion_rules import compose
            shift = [1., 0., 0., 0., 1., 0., 0., 0., 1.] + [v / 1000. for v in step] + [1., 0., 0., 0.]
            self.deltas[name] = compose(shift, self.deltas[name]) if name in self.deltas else shift
        wanted = dict(self.asked.get('labels') or {})
        self._every = ALL in wanted
        wanted.pop(ALL, None)
        self.texts = {name: text or key for name, (key, text) in zip(named(wanted, 'labels'), wanted.items())}

    def _known(self, found, asked, what):
        unknown = [name for name in found if name not in self.items]
        if unknown or len(found) != len(asked):
            raise ProgramError('UNKNOWN_COMPONENT', f'{what} names no component of the assembly: ' + ', '.join(
                unknown or list(asked)), argument=what, known=sorted(self.items)[:64])
        return found

    # -- the frame ---------------------------------------------------------------------------
    def frame(self, facts):
        """The facts of the components in view, with their boxes where the arrangement shows them."""
        hidden = set(self.hidden)
        kept = [dict(fact) for fact in facts if fact.get('name') not in hidden]
        if not kept and facts:
            raise ProgramError('INVALID_BODY_SCOPE', 'hide leaves no component in view', hidden=self.hidden)
        for fact in kept:
            delta = self.deltas.get(fact.get('name'))
            if delta is not None:
                box = moved_box([*fact['bbox']['min'], *fact['bbox']['max']], delta)
                fact['bbox'] = {'min': [round(v, 4) for v in box[:3]], 'max': [round(v, 4) for v in box[3:]]}
        if self._every:
            names = self._program_names()
            for fact in kept:
                self.texts.setdefault(fact['name'], names.get(fact['name'], fact['name']))
        return kept

    def _program_names(self):
        from .assembly_program import read_assembly_record
        record = read_assembly_record(self.path) or {}
        return {native: name for name, native in (record.get('names') or {}).items()}

    # -- the view ----------------------------------------------------------------------------
    def start(self):
        """Move, hide and paint; the camera is the caller's."""
        if not self.assembly:
            return
        moves = {**self.deltas, **{name: AWAY for name in self.hidden}}
        if moves:
            assembly = typed(self.doc, 'IAssemblyDoc') or self.doc
            raw = com_get(self.automation.app, 'GetMathUtility')
            utility = typed(raw, 'IMathUtility') or raw
            self._was = bool(assembly.EnablePresentation)
            assembly.EnablePresentation = True
            for name, delta in moves.items():
                item = typed(self.items[name], 'IComponent2') or self.items[name]
                self._shown.append(item)
                item.PresentationTransform = utility.CreateTransform(array_r8(delta))
        if self.opaque:
            self._clean = not bool(com_get(self.doc, 'GetSaveFlag'))
            for name in self.opaque:
                self._paint(typed(self.items[name], 'IComponent2') or self.items[name])
        (typed(self.doc, 'IModelDoc2') or self.doc).GraphicsRedraw2()

    def _paint(self, item):
        own = [float(v) for v in item.GetMaterialPropertyValues2(1, None) or ()]
        own = own if len(own) == 9 and own[0] >= 0 else None
        base = own
        if base is None:
            model = com_get(item, 'GetModelDoc2')
            shown = [list(com_get(body, 'MaterialPropertyValues2', default=None) or ()) for body in
                     (typed(item, 'IComponent2').GetBodies2(0) or ())] if model is not None else []
            glass = [values for values in shown if len(values) == 9 and values[0] >= 0 and values[7] > 0]
            base = (glass or [list(com_get(model, 'MaterialPropertyValues', default=None) or ())])[0]
            if len(base) != 9:
                return
        self._painted.append((item, own))
        item.SetMaterialPropertyValues2(array_r8([float(v) for v in base[:7]] + [0., float(base[8])]), 1, None)

    def plane(self):
        """(feature, unit normal, point mm) of the plane of the section."""
        section = self.asked['section']
        name = PLANES[section['axis']] if 'axis' in section else section['plane']
        feature = self.automation._find_feature(self.doc, name)
        if feature is None:
            raise ProgramError('ENTITY_NOT_FOUND', f'section: the document has no plane named {name!r}', name=name)
        if 'axis' in section:
            return feature, NORMALS[section['axis']], (0., 0., 0.)
        plane = typed(com_get(typed(feature, 'IFeature') or feature, 'GetSpecificFeature2'), 'IRefPlane')
        if plane is None:
            raise ProgramError('ENTITY_NOT_FOUND', f'section: {name!r} is not a plane', name=name)
        values = [float(v) for v in list(com_get(com_get(plane, 'Transform'), 'ArrayData'))]
        return feature, tuple(values[6:9]), tuple(v * 1000. for v in values[9:12])

    def cut(self, forward):
        """The section view of one frame; answers {normal, offset_mm, removed} or None."""
        if 'section' not in self.asked:
            return None
        section = self.asked['section']
        feature, normal, point = self.plane()
        reverse = section_side(section, normal, forward)
        manager = typed(com_get(self.doc, 'ModelViewManager'), 'IModelViewManager')
        data = manager.CreateSectionViewData()
        data = typed(data, 'ISectionViewData') or data
        data.FirstPlane = feature
        data.FirstOffset = section['offset_mm'] / 1000.
        data.FirstReverseDirection = reverse
        data.ShowSectionCap = True
        # The cut of an assembly has the colours of its parts and their outlines; that of a part of one colour would look
        # like any other face (probed: KeepCapColor paints the cap with FirstColor, black unless one is given).
        for key, value in (('GraphicsOnlySection', False), ('KeepCapColor', not self.assembly), ('FirstColor', CAP)):
            try:
                setattr(data, key, value)
            except Exception:
                pass
        self._sectioned = True
        if not manager.CreateSectionView(data):
            raise ProgramError('SECTION_VIEW_FAILED', 'SolidWorks did not make the section view', section=section)
        self._clip = self._half(normal, point, section, reverse)
        return {**{key: section[key] for key in ('axis', 'plane') if key in section}, 'offset_mm': section['offset_mm'],
                'removed': '-' if reverse else '+'}

    _clip = None

    def stop(self):
        """Everything back as it was; [{property, error}] of what did not go."""
        errors = []

        def back(label, action):
            try:
                action()
            except Exception as exc:
                errors.append({'property': label, 'error': str(exc)[:200]})
        if self._sectioned:
            def remove():
                manager = typed(com_get(self.doc, 'ModelViewManager'), 'IModelViewManager')
                if not self.automation._remove_section_view_verified(manager, self.doc)['verified_off']:
                    raise RuntimeError('the section view is still on')
            back('section', remove)
            self._sectioned = False
        for item in self._shown:
            back('presentation', item.RemovePresentationTransform)
        if self._was is not None:
            back('presentation', lambda: setattr(typed(self.doc, 'IAssemblyDoc') or self.doc, 'EnablePresentation',
                                                 self._was))
        for item, own in self._painted:
            back('appearance', lambda item=item, own=own: item.SetMaterialPropertyValues2(array_r8(own), 1, None)
                 if own is not None else item.RemoveMaterialProperty2(1, None))
        self._shown, self._was = [], None
        if self._painted:
            self._painted = []
            if self._clean:
                from .document_refresh import save_again
                self.saved_again = save_again(self.automation, self.doc, self.path)
        return errors

    def clipping(self, forward):
        """(clip, normal) of the section for a drawn picture (see mesh_painter.paint), without touching the view."""
        if 'section' not in self.asked:
            return None, None
        section = self.asked['section']
        _, normal, point = self.plane()
        return self._half(normal, point, section, section_side(section, normal, forward)), normal

    @staticmethod
    def _half(normal, point, section, reverse):
        """points -> what the section leaves of them."""
        at = float(np.dot(normal, point)) + section['offset_mm']
        side = -1. if reverse else 1.                   # the side that is cut away
        return lambda points: (np.asarray(points, float) @ np.asarray(normal) - at) * side <= 1e-6

    # -- the labels --------------------------------------------------------------------------
    def meshes(self):
        """{component: triangles in mm where the arrangement shows them} of every component in view: also those that only
        stand in front of a named one."""
        from .mesh_pairs import component_item, placed
        found = {}
        for name, native in self.items.items():
            if name in self.hidden or int(com_get(native, 'Visible', default=1) or 0) == 0:
                continue
            item = component_item(native, name)
            if item is None:
                continue
            delta = self.deltas.get(name)
            found[name] = item.triangles if delta is None else placed(item.triangles, delta)
        return found

    def label(self, frame, forward, meshes):
        """Write the texts beside one frame (its file, size and mapping follow); [{component, text, at_px}]."""
        import hashlib
        from pathlib import Path

        from PIL import Image

        from ..view_labels import anchors, owner_map, write_labels
        mapping = frame.get('mapping')
        if not self.texts or not mapping:
            return []
        names = list(meshes)
        path = Path(frame['path'])
        with Image.open(path) as source:
            image = source.convert('RGB')
        owner, scale = owner_map([meshes[name] for name in names], mapping, forward, image.size, self._clip)
        places = {names[index]: at for index, at in anchors(owner, scale, len(names)).items()}
        points = {name: places[name] for name in self.texts if name in places}
        labelled, added = write_labels(image, points, self.texts)
        labelled.save(path)
        mapping['centre_px'] = [round(mapping['centre_px'][0] + added, 2), mapping['centre_px'][1]]
        frame.update(size_px=list(labelled.size), sha256=hashlib.sha256(path.read_bytes()).hexdigest())
        frame['labels'] = [{'component': name, 'text': self.texts[name], 'at_px': [round(at[0] + added, 1), round(at[1], 1)]}
                           for name, at in points.items()]
        unseen = [name for name in self.texts if name not in points]
        if unseen:
            frame['labels_not_visible'] = unseen
        return frame['labels']

    def summary(self):
        """What the answer says about the arrangement."""
        names = {'hidden': self.hidden, 'opaque': self.opaque,
                 'moved': sorted(name for name in self.deltas if name not in self.hidden)}
        return {**{key: value for key, value in names.items() if value}, **self.facts,
                **({'section': self.asked['section']} if 'section' in self.asked else {}),
                **({'saved_again': self.saved_again} if self.saved_again is not None else {}),
                'note': 'the arrangement was in the pictures only; the assembly is as before'}


GREY = (205, 205, 210)
ACCENTS = [(214, 69, 65), (52, 120, 198), (61, 153, 84), (235, 149, 50), (142, 88, 173), (0, 150, 160), (190, 150, 20),
           (200, 80, 140)]


def drawn_views(automation, doc, asked, path, views, width, by_component, directory):
    """Pictures of an assembly drawn from its tessellation: every component in a colour of its own, or the
    highlighted ones in colour and the others grey, arranged as asked and with its section filled by component. Nothing
    is changed in the document. The image records."""
    import hashlib
    from pathlib import Path

    from ..mesh_painter import fitted, paint
    from ..reference_probe import PALETTE, VIEW_DIRECTIONS
    from ..view_labels import anchors, write_labels
    from .shape_observation import normalize_views
    arranged = Arranged(automation, doc, {key: value for key, value in asked.items() if key != 'opaque'}, path)
    meshes = arranged.meshes()
    if not meshes:
        raise ProgramError('INVALID_BODY_SCOPE', 'The assembly shows no component with bodies')
    called = arranged._program_names()
    names = {name: called.get(name, name) for name in meshes}
    chosen = list(meshes) if by_component else arranged.highlight
    colours = {name: GREY for name in meshes}
    for index, name in enumerate(chosen):
        colours[name] = PALETTE[index % len(PALETTE)] if by_component else ACCENTS[index % len(ACCENTS)]
    texts = dict(arranged.texts)
    if arranged._every or not texts:
        # Without labels of the caller the coloured components are named: a legend that points at its parts.
        texts.update({name: texts.get(name, names[name]) for name in (list(meshes) if arranged._every else chosen)})
    every, images = np.concatenate([np.asarray(tri).reshape(-1, 3) for tri in meshes.values()]), []
    kind = 'components' if by_component else 'highlight'
    for spec in normalize_views(views):
        forward, up = (spec['direction'], spec['up']) if 'direction' in spec else VIEW_DIRECTIONS[spec['name']]
        size = spec.get('width', width)
        mapping = fitted(every, forward, up, size)
        clip, normal = arranged.clipping(forward)
        image, owner = paint(meshes, colours, mapping, forward, size, clip, normal)
        found = {list(meshes)[index]: at for index, at in anchors(owner, 1., len(meshes)).items()}
        points = {name: found[name] for name in texts if name in found}
        labelled, added = write_labels(image, points, texts)
        file = Path(directory) / f"{kind}_{spec['name']}.png"
        labelled.save(file)
        mapping['centre_px'] = [mapping['centre_px'][0] + added, mapping['centre_px'][1]]
        unseen = [name for name in texts if name not in points]
        images.append({'view': f"{kind}_{spec['name']}", 'path': str(file), 'kind': f'tessellation_{kind}',
                       'size_px': list(labelled.size), 'sha256': hashlib.sha256(file.read_bytes()).hexdigest(),
                       'mapping': {key: ([round(float(v), 6) for v in value] if isinstance(value, (list, tuple)) else
                                         round(float(value), 6)) for key, value in mapping.items()},
                       'labels': [{'component': name, 'text': texts[name], 'at_px': [round(float(at[0]) + added, 1),
                                                                                     round(float(at[1]), 1)]}
                                  for name, at in points.items()],
                       **({'labels_not_visible': unseen} if unseen else {}),
                       'legend': 'drawn from the tessellation; the colours exist only in this image'})
    return images
