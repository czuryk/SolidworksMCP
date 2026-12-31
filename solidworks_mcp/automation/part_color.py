"""The colour of a whole part.

42 printed parts from white to one brown took a script and half an hour: model.appearance and set_body_color paint
faces, a thousand of them on one hull. The colour of a part is one value, IModelDoc2.MaterialPropertyValues: every face
without a colour of its own shows it, an edit keeps it, 42 parts take three seconds.

What hides it: colours of bodies and faces (a part that shows its own nearly everywhere is left alone in an assembly),
and the appearance an assembly gives a component. The screen shows the render material of the assembly there: the user
saw IComponent2.MaterialPropertyValues take a new colour and read it back while the roof stayed white, and here a
material alone, given to the assembly again, kept the colour of its file (28.12.2026). Both are written, and the render
material is read again.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

from ..shape_program import LOOKS, ProgramError
from .com_utils import array_r8, com_get, read_scope, typed

logger = logging.getLogger(__name__)
SAME_STEPS = 3               # of 255: colours read back and written again lose a step here and there
SAMPLED_FACES = 160          # of a part, looked at for colours of their own
OWN_SHARE = .5               # of its faces with colours of their own: the part shows those, not its colour
LISTED = 60


def _nine(values):
    """The nine numbers of a colour, None for 'no colour of its own' (they are -1 then)."""
    try:
        values = [float(v) for v in list(values or [])]
    except (TypeError, ValueError):
        return None
    return values if len(values) == 9 and values[0] >= 0. else None


def values_of(item):
    return _nine(com_get(item, 'MaterialPropertyValues', default=None))


def facts(values):
    """{'rgb': '#7d6556', 'transparency': .75}: a colour as an answer shows it; None without one."""
    from .appearance import hex_color
    if values is None:
        return None
    return {'rgb': hex_color([round(v * 255.) for v in values[:3]] if max(values[:3]) > 0 else [0, 0, 0]),
            **({'transparency': round(values[7], 3)} if values[7] > 1e-6 else {})}


def colour_facts(doc):
    """The colour of an open part for get_model_context and the record beside it; None when it cannot be read."""
    try:
        return facts(values_of(typed(doc, 'IModelDoc2') or doc))
    except Exception:
        return None


def mixed(now, rgb, transparency=None, look=None):
    """The nine numbers of a new colour: what is not given stays as it is now."""
    from .appearance import PROPERTIES, rgb_unit, whole_step
    now = now or [0., 0., 0., *PROPERTIES, 0., 0.]
    shine = LOOKS[look] if look is not None else now[3:7]
    clear = now[7] if transparency is None else float(transparency)
    return [*(whole_step(v) for v in rgb_unit(rgb)), *shine, clear, now[8]]


def write(item, values):
    """Give a part (or a component without a render material) its colour; whether it reads back."""
    from .appearance import APPEARANCE_WRITES, _verified
    APPEARANCE_WRITES[0] += 1
    item.MaterialPropertyValues = array_r8(values)
    back = _nine(com_get(item, 'MaterialPropertyValues', default=None))
    return _verified(back, values) and abs(back[7] - values[7]) < .02


def paint_part(doc, rgb, transparency=None, look=None):
    """Colour an open part; the colour it had. MATERIAL_WRITE_MISMATCH when SolidWorks does not keep the new one."""
    model = typed(doc, 'IModelDoc2') or doc
    before = values_of(model)
    values = mixed(before, rgb, transparency, look)
    if not write(model, values):
        raise ProgramError('MATERIAL_WRITE_MISMATCH', 'SolidWorks did not keep the colour of the part',
                           written=[round(v, 4) for v in values], read_back=values_of(model))
    return before


def apply_program_color(doc, program, kept=None):
    """model.part_color after a build or an edit, else the colour of the part a create replaced (kept: from its record);
    never fails the build. {'rgb', ...} for the answer, None when there is nothing to do."""
    wanted = program.get('part_color')
    source = {} if wanted else {'from': 'replaced_part'}
    wanted = wanted or kept
    if not wanted:
        return None
    try:
        paint_part(doc, wanted['rgb'], wanted.get('transparency') if source == {} else wanted.get('transparency', 0.),
                   wanted.get('look'))
        return {**colour_facts(doc), **source}
    except Exception as exc:
        return {'error': f'{type(exc).__name__}: {exc}', 'code': getattr(exc, 'code', 'APPEARANCE_NOT_APPLIED')}


def own_share(doc):
    """The share (0..1) of the faces of a part that show a colour of their own or of their body, from a sample."""
    from .com_lists import raw_array, typed_list
    bodies = [typed(body, 'IBody2') or body for body in list((typed(doc, 'IPartDoc') or doc).GetBodies2(0, False) or [])]
    each = max(1, SAMPLED_FACES // max(len(bodies), 1))
    total = own = 0.
    for body in bodies:
        faces = list(raw_array(body, 'GetFaces') or [])
        total += len(faces)
        if _nine(com_get(body, 'MaterialPropertyValues2', default=None)):
            own += len(faces)
        elif faces:
            picked = faces[::max(1, -(-len(faces) // each))]
            shown = typed_list(picked, 'IFace2', ('MaterialPropertyValues',), typed)
            own += len(faces) * sum(values_of(item or face) is not None for item, face in zip(shown, picked)) / len(picked)
    return own / total if total else 0.


def near(first, second):
    """Whether two colours ([r, g, b, ...] in 0..1) are one, up to the steps lost by writing them again."""
    return first is not None and second is not None and \
        max(abs(a - b) for a, b in zip(first[:3], second[:3])) * 255. <= SAME_STEPS


# ---------------------------------------------------------------------------------------------
# Appearances an assembly gives its components
# ---------------------------------------------------------------------------------------------

def component_looks(automation, doc):
    """[{'items': {Name2: component}, 'values': nine numbers, 'material': render material or None}] of the components an
    assembly document shows in a colour of their own."""
    from .assembly_reading import named_components
    looks, seen = [], set()
    extension = com_get(typed(doc, 'IModelDoc2') or doc, 'Extension')
    for item in list((typed(extension, 'IModelDocExtension') or extension).GetRenderMaterials2(1, None) or []):
        material = typed(item, 'IRenderMaterial') or item
        found = {}
        for entity in list(com_get(material, 'GetEntities', default=None) or []):
            component = typed(entity, 'IComponent2') or entity
            name = com_get(component, 'Name2', default=None)               # a face, a body or a feature has none
            if name:
                found[str(name)] = component
        if not found:
            continue
        colour = int(com_get(material, 'PrimaryColor'))
        channels = [(colour >> shift & 255) / 255. for shift in (0, 8, 16)]
        looks.append({'items': found, 'material': material,
                      'values': [*channels, 1., 1., float(com_get(material, 'Specular', default=0.) or 0.), .3,
                                 float(com_get(material, 'Transparency', default=0.) or 0.), 0.]})
        seen.update(found)
    for name, item in named_components(automation, doc, recursive=False):
        if str(name) in seen:
            continue
        component = typed(item, 'IComponent2') or item
        values = _nine(component.GetMaterialPropertyValues2(1, None))
        if values:
            looks.append({'items': {str(name): component}, 'material': None, 'values': values})
    return looks


def paint_component(automation, doc, look, rgb, transparency=None, shine=None):
    """Colour what component_looks found; its transparency stays unless one is given. Whether the assembly shows it."""
    from .appearance import APPEARANCE_WRITES, rgb_unit
    values, material = mixed(look['values'], rgb, transparency, shine), look['material']
    if material is not None:
        APPEARANCE_WRITES[0] += 1
        steps = [int(round(v * 255.)) for v in rgb_unit(rgb)]
        material.PrimaryColor = steps[0] | steps[1] << 8 | steps[2] << 16
        if transparency is not None:
            material.Transparency = float(transparency)
        if shine is not None:
            material.Specular = LOOKS[shine][2]
        extension = com_get(typed(doc, 'IModelDoc2') or doc, 'Extension')
        (typed(extension, 'IModelDocExtension') or extension).AddDisplayStateSpecificRenderMaterial(
            material, 1, None, 0, 0)
    for component in look['items'].values():
        now = _nine(component.GetMaterialPropertyValues2(1, None))
        component.SetMaterialPropertyValues2(array_r8(
            [*values[:3], *(now[3:7] if now and shine is None else values[3:7]), values[7], 0.]), 1, None)
    left = set(look['items'])
    for item in component_looks(automation, doc):
        if near(item['values'], values) and abs(item['values'][7] - values[7]) < .02:
            left -= set(item['items'])
    return not left


# ---------------------------------------------------------------------------------------------
# The tool
# ---------------------------------------------------------------------------------------------

def _check(rgb, transparency, parts, assembly, look, exclude, components, dry_run):
    from .appearance import rgb_unit
    if (parts is None) == (assembly is None):
        raise ProgramError('INVALID_ARGUMENT', 'Give parts (absolute .SLDPRT paths) or assembly (an absolute .SLDASM path)',
                           argument='parts')
    if rgb is None and not dry_run:
        raise ProgramError('INVALID_COLOR', 'rgb is [r, g, b] (0-255) or "#rrggbb"; dry_run=true only reads the colours',
                           argument='rgb')
    if rgb is not None:
        rgb_unit(rgb)
    if transparency is not None and not (isinstance(transparency, (int, float)) and 0 <= transparency <= 1):
        raise ProgramError('INVALID_COLOR', 'transparency is 0 (opaque) to 1', argument='transparency')
    if look is not None and look not in LOOKS:
        raise ProgramError('INVALID_COLOR', 'look is ' + ', '.join(LOOKS), argument='look')
    if components not in ('same', 'all', 'keep'):
        raise ProgramError('INVALID_ARGUMENT', "components is 'same', 'all' or 'keep'", argument='components')
    if exclude is not None and (assembly is None or not isinstance(exclude, list) or
                                not all(isinstance(name, str) for name in exclude)):
        raise ProgramError('INVALID_ARGUMENT', 'exclude lists parts or components of assembly by name', argument='exclude')
    files = [assembly] if assembly is not None else parts
    if not isinstance(files, list) or not files or len(files) > 400:
        raise ProgramError('INVALID_ARGUMENT', 'parts lists 1 to 400 absolute .SLDPRT paths', argument='parts')
    for path in files:
        if not isinstance(path, str) or not Path(path).is_absolute() or \
                Path(path).suffix.lower() != ('.sldasm' if assembly is not None else '.sldprt'):
            raise ProgramError('INVALID_PATH', f'Not an absolute {"assembly" if assembly is not None else "part"} path: '
                               f'{path!r}', argument='assembly' if assembly is not None else 'parts')
        if not Path(path).is_file():
            raise ProgramError('DOCUMENT_NOT_FOUND', f'The document does not exist: {path}', document_path=path)


def _open(automation, path, opened):
    doc = automation.open_document_at(path)
    if doc is None:
        answer = automation.open_document(path)
        if not answer.get('success'):
            raise ProgramError('DOCUMENT_ACTIVATION_FAILED', answer.get('message') or f'Cannot open {path}',
                               document_path=path)
        opened.append(path)
        doc = automation.open_document_at(path)
    return doc


def _program_color(path):
    """model.part_color of the program beside a part: its next edit paints that again."""
    from .revision_state import sidecar_of
    return ((sidecar_of(path) or {}).get('program') or {}).get('part_color')


def _save(automation, doc, path, prior):
    """Save a document whose only change is its colour; its record names the new bytes. None, or why not."""
    from .document_refresh import after_save, keep_assembly_identity
    from .documents import save_in_place
    saved = save_in_place(doc)
    if not saved.get('ok'):
        return 'not saved'
    if path.lower().endswith('.sldasm'):
        keep_assembly_identity(automation, doc, path)
    else:
        after_save(doc, prior)                  # a record without a revision: the part was its commit until now
        note_color(path, colour_facts(doc))
    return None


def note_color(path, colour):
    """Keep the colour of a part in the .shape.json beside it: a create with replace=true gives it to the new part."""
    from .document_refresh import _write_identity
    try:
        if colour and Path(path).with_suffix('.shape.json').is_file():
            _write_identity(path, part_color=colour)
    except Exception as exc:
        logger.debug('The colour of %s was not noted: %s', path, exc)


def set_part_color(automation, rgb=None, transparency=None, parts=None, assembly=None, look=None, exclude=None,
                   components='same', save=True, dry_run=False):
    """(data, message): one colour for whole parts, named or all of an assembly, and for the components the assembly shows
    in the colour these parts had."""
    from .assembly_parts_state import chosen_parts
    from .document_refresh import before_save
    from .cancellation import check as stop_here
    _check(rgb, transparency, parts, assembly, look, exclude, components, dry_run)
    from .appearance import rgb_unit
    target = None if rgb is None else [*rgb_unit(rgb)]
    dirty = lambda doc: bool(com_get(doc, 'GetSaveFlag', default=False))
    progress = getattr(getattr(automation, '_runtime', None), 'record_progress', None)
    opened, painted, kept, before, after, unsaved, warnings = [], [], [], {}, {}, [], []
    before_of, tasks, documents, saved = {}, [], [], 0
    active = automation.app.ActiveDoc if automation.app is not None else None
    active = str(automation._get_doc_path(active) or '') if active is not None else ''
    try:
        if assembly is not None:
            top = _open(automation, assembly, opened)
            with read_scope(automation):
                chosen, kept = chosen_parts(automation, top, exclude=exclude)
                documents = _assembly_documents(automation, top, assembly)
            for path, model, _ in chosen:
                if model is None:
                    kept.append({'part': Path(path).stem, 'reason': 'not loaded (suppressed or lightweight)'})
                else:
                    tasks.append((path, model))
        else:
            tasks = [(path, None) for path in dict.fromkeys(parts)]
        with read_scope(automation):
            looks = [(path, doc, dirty(doc), item) for path, doc in documents for item in component_looks(automation, doc)]
        for index, (path, model) in enumerate(tasks):
            stop_here('the next part')
            if progress is not None and len(tasks) > 1:
                progress('set_part_color', completed=index, total=len(tasks), document=os.path.basename(path))
            here = list(opened)
            model = model if model is not None else _open(automation, path, opened)
            model = typed(model, 'IModelDoc2') or model
            # Beside a large open assembly a read outside a command costs 0.1 s: 55 parts took five minutes (29.12.2026).
            with read_scope(automation):
                name, now, share = Path(path).stem, values_of(model), own_share(model)
            shown = (facts(now) or {}).get('rgb')
            before.setdefault(shown, []).append(name)
            before_of[os.path.normcase(path)] = now
            if dry_run:
                if share:
                    kept.append({'part': name, 'own_colours': round(share, 2)})
                continue
            if assembly is not None and share >= OWN_SHARE:
                kept.append({'part': name, 'reason': 'shows colours of its own', 'own_colours': round(share, 2)})
                continue
            was_dirty, prior = dirty(model), before_save(model)
            paint_part(model, rgb, transparency, look)
            painted.append(name)
            after.setdefault(facts(values_of(model))['rgb'], []).append(name)
            if share >= OWN_SHARE:
                warnings.append({'code': 'OWN_COLOURS_STAY', 'part': name, 'own_colours': round(share, 2),
                                 'action': 'faces and bodies with colours of their own hide the colour of the part; change '
                                           'them with model.appearance, set_body_color or set_face_colors'})
            stated = _program_color(path)
            if stated and not near([v / 255. for v in stated['rgb']], target):
                warnings.append({'code': 'PROGRAM_PART_COLOR', 'part': name, 'program_rgb': stated['rgb'],
                                 'action': 'the program of the part says model.part_color: its next edit paints it that '
                                           'way again; change the program too'})
            if save and was_dirty:
                unsaved.append({'document_path': path, 'reason': 'it had unsaved changes before'})
            elif save:
                why = _save(automation, model, path, prior)
                saved += why is None
                if why:
                    unsaved.append({'document_path': path, 'reason': why})
            if opened != here and (save and not dirty(model)):
                automation.close_document(document_path=path)
                opened.remove(path)
        with read_scope(automation):
            shown = _paint_looks(automation, looks, before_of, target, rgb, transparency, look, components, dry_run,
                                 warnings)
        for path, doc in reversed(documents):
            was_dirty = next((flag for name, _, flag, _ in looks if name == path), None)
            if not save or dry_run or not dirty(doc) or not shown['changed'].get(path):
                continue
            why = 'it had unsaved changes before' if was_dirty else _save(automation, doc, path, None)
            saved += why is None
            if why:
                unsaved.append({'document_path': path, 'reason': why})
        if not dry_run and automation.app is not None and automation.app.ActiveDoc is not None:
            (typed(automation.app.ActiveDoc, 'IModelDoc2') or automation.app.ActiveDoc).GraphicsRedraw2()
    finally:
        for path in reversed(opened):
            doc = automation.open_document_at(path)
            if doc is not None and not dirty(doc):
                automation.close_document(document_path=path)
        if opened and active and os.path.isfile(active):
            automation._keep_active(active, os.path.basename(active))
    brief = lambda groups: {str(key): names if len(names) <= LISTED else names[:LISTED] + [f'+{len(names) - LISTED}']
                            for key, names in groups.items()}
    data = {**({} if dry_run else {'rgb': facts([*target, 1, 1, 0, 0, 0, 0])['rgb'], 'painted': len(painted)}),
            'colours_before' if not dry_run else 'colours': brief(before),
            **({'colours_after': brief(after)} if after else {}),
            **({'kept' if not dry_run else 'own_colours': kept[:LISTED]} if kept else {}),
            **({'components': shown['listed'][:LISTED]} if shown['listed'] else {}),
            **({} if dry_run else {'saved': saved}), **({'unsaved': unsaved} if unsaved else {}),
            **({'left_open': opened} if any(automation.open_document_at(path) is not None for path in opened) else {}),
            **({'warnings': warnings} if warnings else {})}
    if dry_run:
        return data, f'{len(tasks)} part(s) in {len(before)} colour(s); nothing was changed'
    changed = sum(len(item['components']) for item in shown['listed'] if item.get('painted'))
    return data, (f"{len(painted)} part(s) painted {data['rgb']}" +
                  (f', {changed} component(s) in the assembly' if changed else '') +
                  (f', {len(kept)} left as they are' if kept else '') +
                  (f', {len(unsaved)} not saved' if unsaved else ''))


def _assembly_documents(automation, top, path):
    """[(path, document)] of an assembly and the assemblies in it."""
    from .assembly_reading import named_components
    found = {os.path.normcase(path): (path, top)}
    for _, item in named_components(automation, top, recursive=True):
        own = str(com_get(item, 'GetPathName', default='') or '')
        if own.lower().endswith('.sldasm') and os.path.normcase(own) not in found:
            model = com_get(item, 'GetModelDoc2', default=None)
            if model is not None:
                found[os.path.normcase(own)] = (own, model)
    return list(found.values())


def _paint_looks(automation, looks, before_of, target, rgb, transparency, look, components, dry_run, warnings):
    """The components with an appearance in an assembly: those in the colour their part had get the new one."""
    listed, changed = [], {}
    for path, doc, _, item in looks:
        first = next(iter(item['items'].values()))
        part = os.path.normcase(str(com_get(first, 'GetPathName', default='') or ''))
        entry = {'assembly': Path(path).stem, 'components': list(item['items'])[:LISTED], **facts(item['values'])}
        wanted = components == 'all' or components == 'same' and near(before_of.get(part), item['values'])
        if not dry_run and wanted and part in before_of:
            changed[path] = True
            if paint_component(automation, doc, item, rgb, transparency, look):
                entry.update(facts([*target, 0, 0, 0, 0, item['values'][7] if transparency is None else transparency, 0]),
                             painted=True)
            else:
                warnings.append({'code': 'COMPONENT_COLOUR_KEPT', 'components': entry['components'],
                                 'action': 'SolidWorks did not take the new appearance of the component: change it in the '
                                           'assembly by hand'})
        listed.append(entry)
    return {'listed': listed, 'changed': changed}
