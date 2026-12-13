"""split_part_to_assembly: a multibody part into one part file per group of bodies and an assembly of them at the
same place (a car body print model of 60 bodies).

Probed on SolidWorks 2026 SP2.1 (12.12.2026, p12_split.py; 06.12 for the choice of the way; 13.12 P42,
p42_paths.py, for the way of link="none"):

- a new part made between ISldWorks.DocumentVisible(False, swDocPART) and DocumentVisible(True, ...) is invisible
  and leaves the active document as it was; after SaveAs3 its title is the file name, so it is closed by the title
  read after saving (closed by the title it had before, it stayed loaded, invisible);
- link="none" copies the bodies: IBody2.Copy2(True) and IPartDoc.CreateFeatureFromBody3(copy, False,
  swCreateFeatureBodyCheck) make one feature (Imported<n>, type BaseBody) and one body per copy, with no external
  reference at all; the part file holds only its own bodies (60-body source of 640 KB: 42-43 KB and 0.4-0.5 s per part
  of 6 bodies, against 486-491 KB and 3.2-4.1 s with InsertPart3; a car wheel of 6.8 MB: 1.7 MB in all instead of
  13.5 MB). The copy has no colours, but its faces come in the order of the source faces; the source shows, by precedence, the face colour, else the colour of the feature that
  made the face, else the body colour, else the part colour, and InsertPart3 with
  swInsertPartImportPropagateVisualPropertiesFromOriginalPart kept all four (the feature colour written on the
  faces), so the copy gets the same;
- SolidWorks keeps 8 bits per colour channel and truncates on write: 90/255 reads back as 0.35294117647058820, one
  ulp below, and that value written again reads 89/255, so every channel is written as exactly k/255;
- faces go through IDispatch.Invoke: a wrapper per face cost about 4 ms (12.4 s for the 1504 faces of a tyre and its
  copy, Invoke 0.06 s); IFace2.SetMaterialPropertyValues2(values, swThisConfiguration, None) wrote nothing, the
  MaterialPropertyValues property does;
- InsertPart3 with swInsertPartImportCustomProperties (128) brings no custom property and makes the part a weldment
  (Weldment and four Cut-List-Item folders): the colour rules the source keeps (McpColourRules) are copied by the
  server, for the bodies of the part;
- IPartDoc.SaveToFile3 of the selected bodies ("Insert into New Part") makes SavedExtBody features named
  Stock-<source>-<n> with live in_context references and no colours, and opens the new part visible and active;
- link="derived" keeps IPartDoc.InsertPart3(source, swInsertPartImportSolids |
  swInsertPartImportPropagateVisualPropertiesFromOriginalPart, '') without swInsertPartBreakLink: every solid body
  comes with its colours, named '<source>-<body>', and the part follows the source; the bodies of the group selected
  with IBody2.Select2(True, ISelectData) and IFeatureManager.InsertDeleteBody2(True) are kept (a Body-Delete/Keep
  feature hides the others: the file still holds the whole source) and rename_body gives each its name back.
"""

from __future__ import annotations

import bisect
import re
import time
from pathlib import Path

import pythoncom

from ..shape_program import ProgramError
from .com_utils import array_r8, com_get, read_scope, typed

SOLIDS, KEEP_LOOK = 1, 1048576                         # swInsertPartImport* of swconst
PART_DOCUMENT, SILENT = 1, 1
CHECK_BODY = 1                                         # swCreateFeatureBodyCheck
THIS_CONFIGURATION = 1                                 # swThisConfiguration
MAX_GROUPS = 64
BAD_NAME = re.compile(r'[\\/:*?"<>|]')
AREA_TOLERANCE = 1e-9                                  # relative: a copied face has the area of its source face
BOX_TOLERANCE_M = 1e-8
RULE_SCOPES = ('feature', 'component', 'region')       # selectors no face of a copied body can meet
GET = pythoncom.DISPATCH_METHOD | pythoncom.DISPATCH_PROPERTYGET


def _validate(document_path, groups, directory, assembly_path, link, overwrite):
    for value, what, suffix in ((document_path, 'document_path', '.sldprt'), (assembly_path, 'assembly_path', '.sldasm')):
        if not isinstance(value, str) or not Path(value).is_absolute() or Path(value).suffix.lower() != suffix:
            raise ProgramError('INVALID_PATH', f'{what} is an absolute {suffix.upper()[1:]} path')
    if not isinstance(directory, str) or not Path(directory).is_absolute():
        raise ProgramError('INVALID_PATH', 'directory is an absolute folder for the part files')
    if link not in ('none', 'derived'):
        raise ProgramError('INVALID_ARGUMENT', 'link is none (the default: no part follows the source) or derived')
    if not isinstance(groups, dict) or not 1 <= len(groups) <= MAX_GROUPS:
        raise ProgramError('INVALID_ARGUMENT', f'groups is {{part name: [body names]}} with 1 to {MAX_GROUPS} parts')
    seen_parts, owners = set(), {}
    for name, members in groups.items():
        if not isinstance(name, str) or not name.strip() or BAD_NAME.search(name) or name.casefold() in seen_parts:
            raise ProgramError('INVALID_ARGUMENT', f'part name {name!r} is no unique file name')
        seen_parts.add(name.casefold())
        if (not isinstance(members, list) or not members or
                not all(isinstance(body, str) and body for body in members)):
            raise ProgramError('INVALID_ARGUMENT', f'groups[{name!r}] is a list of body names')
        for body in members:
            if body in owners:
                raise ProgramError('INVALID_ARGUMENT', f'body {body!r} is in two groups: {owners[body]} and {name}')
            owners[body] = name
    targets = [Path(directory) / f'{name}.SLDPRT' for name in groups] + [Path(assembly_path)]
    existing = [str(path) for path in targets if path.exists()]
    if existing and not overwrite:
        raise ProgramError('OUTPUT_EXISTS', 'Files exist already; overwrite=true replaces them', existing=existing[:16])
    return owners


def _solids(model):
    """{name: (IBody2, volume mm3, box mm)} of the solid bodies of a part document."""
    found = {}
    for raw in list((typed(model, 'IPartDoc') or model).GetBodies2(0, False) or []):
        body = typed(raw, 'IBody2') or raw
        props = list(com_get(body, 'GetMassProperties', 1.0) or [])
        box = [float(v) * 1000. for v in list(com_get(body, 'GetBodyBox'))[:6]]
        found[str(com_get(body, 'Name'))] = (body, float(props[3]) * 1e9 if len(props) > 3 else 0., box)
    return found


def _names(model):
    """{name: IBody2} of the solid bodies of a part document, without measuring them."""
    found = {}
    for raw in list((typed(model, 'IPartDoc') or model).GetBodies2(0, False) or []):
        body = typed(raw, 'IBody2') or raw
        found[str(com_get(body, 'Name'))] = body
    return found


def _new_part(app, template):
    app.DocumentVisible(False, PART_DOCUMENT)
    try:
        doc = app.NewDocument(template, 0, 0.0, 0.0)
    finally:
        app.DocumentVisible(True, PART_DOCUMENT)
    if doc is None:
        raise ProgramError('COM_MEMBER_MISMATCH', 'SolidWorks made no new part from the template', template=template)
    return typed(doc, 'IModelDoc2') or doc


def _has_colour(values):
    """A colour is set: an unset one reads None, an empty array or negative channels (a feature without one)."""
    values = list(values or [])
    return len(values) >= 3 and min(float(v) for v in values[:3]) >= 0


def _channels(values):
    return [int(round(float(v) * 255)) for v in list(values or [])[:3]]


def _exact(values):
    """Material values to write, every colour channel exactly k/255 (written as read, 90/255 came back 89/255)."""
    values = [float(v) for v in values]
    return [round(v * 255) / 255. for v in values[:3]] + values[3:]


class _Access:
    """Reads and writes of faces, features and bodies through IDispatch.Invoke with the DISPIDs looked up once per
    interface. A typed or dynamic wrapper per face cost about 4 ms (P42: 12.4 s for the 3008 faces of a tyre and its
    copy, Invoke 0.06 s). A test double without a COM object is read and written as attributes."""

    def __init__(self):
        self.dispids = {}

    @staticmethod
    def raw(obj):
        if type(obj).__name__ == 'PyIDispatch':
            return obj
        raw = getattr(obj, '_oleobj_', None)
        return raw if type(raw).__name__ == 'PyIDispatch' else None

    def _dispid(self, raw, kind, member):
        table = self.dispids.setdefault(kind, {})
        if member not in table:
            table[member] = raw.GetIDsOfNames(member)
        return table[member]

    def get(self, obj, kind, member, *args):
        raw = self.raw(obj)
        if raw is None:
            return com_get(obj, member, *args, default=None)
        return raw.Invoke(self._dispid(raw, kind, member), 0, GET, True, *args)

    def put(self, obj, kind, member, value):
        raw = self.raw(obj)
        if raw is None:
            setattr(obj, member, value)
        else:
            raw.Invoke(self._dispid(raw, kind, member), 0, pythoncom.DISPATCH_PROPERTYPUT, False, value)


def _faces(body, access):
    return list(access.get(body, 'body', 'GetFaces') or [])


def _face_key(face, access):
    return (float(access.get(face, 'face', 'GetArea')),
            [float(v) for v in list(access.get(face, 'face', 'GetBox') or [])[:6]])


def _same_face(a, b):
    (area_a, box_a), (area_b, box_b) = a, b
    return (abs(area_a - area_b) <= AREA_TOLERANCE * max(abs(area_a), 1e-6) and len(box_a) == len(box_b) == 6 and
            max(abs(x - y) for x, y in zip(box_a, box_b)) <= BOX_TOLERANCE_M)


def _face_pairs(source_faces, copy_faces, access=None):
    """[(source face, face of the copy)]: the copy keeps the order of the faces (P42); otherwise each source face pairs
    with the one face of the copy of the same area and box. None when the faces do not pair off."""
    access = access or _Access()
    if len(source_faces) != len(copy_faces):
        return None
    keys = [_face_key(face, access) for face in source_faces]
    others = [_face_key(face, access) for face in copy_faces]
    if all(_same_face(a, b) for a, b in zip(keys, others)):
        return list(zip(source_faces, copy_faces))
    # Candidates by area through a sorted list: a body of thousands of faces is not compared face by face.
    order = sorted(range(len(others)), key=lambda index: others[index][0])
    areas = [others[index][0] for index in order]
    pairs, used = [], set()
    for face, key in zip(source_faces, keys):
        tolerance = AREA_TOLERANCE * max(abs(key[0]), 1e-6)
        window = order[bisect.bisect_left(areas, key[0] - tolerance):bisect.bisect_right(areas, key[0] + tolerance)]
        matches = [index for index in window if index not in used and _same_face(key, others[index])]
        if len(matches) != 1:
            return None
        used.add(matches[0])
        pairs.append((face, copy_faces[matches[0]]))
    return pairs


def _feature_colour(face, cache, access):
    """The colour of the feature that made the face (read once per feature), or None."""
    feature = access.get(face, 'face', 'GetFeature')
    if feature is None:
        return None
    name = str(access.get(feature, 'feature', 'Name') or '')
    if name not in cache:
        cache[name] = access.get(feature, 'feature', 'GetMaterialPropertyValues2', THIS_CONFIGURATION, None)
    return cache[name]


def _write_face(face, values, access):
    """A face colour written as a VT_R8 array (a plain list is stored as garbage) and read back."""
    from .appearance import APPEARANCE_WRITES, _verified
    APPEARANCE_WRITES[0] += 1
    access.put(face, 'face', 'MaterialPropertyValues', array_r8(values))
    return _verified(access.get(face, 'face', 'MaterialPropertyValues'), values)


def _write(target, values, attribute):
    """A colour written and read back: True when it agrees."""
    from .appearance import set_material_values
    try:
        set_material_values(target, _exact(values), attribute)
    except ProgramError:
        return False
    return True


def _copy_look(source_body, body, cache, access):
    """Colours of a copied body as the source shows them: the face colour, else the colour of the feature that made
    the face (written on the face), and the body colour. The number of colours that did not read back; None when
    the faces do not pair off."""
    values = com_get(source_body, 'MaterialPropertyValues2', default=None)
    failed = 0 if not _has_colour(values) or _write(body, values, 'MaterialPropertyValues2') else 1
    pairs = _face_pairs(_faces(source_body, access), _faces(body, access), access)
    if pairs is None:
        return None
    for source_face, face in pairs:
        values = access.get(source_face, 'face', 'MaterialPropertyValues')
        if not _has_colour(values):
            values = _feature_colour(source_face, cache, access)
        if _has_colour(values) and not _write_face(face, _exact(values), access):
            failed += 1
    return failed


def _copy_part_colour(source_doc, model):
    """The part colour of the source on the new part when it differs from the template's: False when it did not
    read back."""
    values = com_get(source_doc, 'MaterialPropertyValues', default=None)
    if _has_colour(values) and _channels(values) != _channels(com_get(model, 'MaterialPropertyValues', default=None)):
        return _write(model, values, 'MaterialPropertyValues')
    return True


def _rules_for(rules, members):
    """The colour rules of the source that can still meet faces of a part of these bodies: on one of them or on no
    body, without feature, component or region selectors."""
    return [rule for rule in rules
            if rule.get('body', members[0]) in members and not set(RULE_SCOPES) & set(rule)]


def _feature_body(feature, access):
    """The body a CreateFeatureFromBody3 feature made (through its first face: a name may repeat one a renamed body
    took), or None."""
    faces = list(access.get(feature, 'feature', 'GetFaces') or []) if feature is not None else []
    body = access.get(faces[0], 'face', 'GetBody') if faces else None
    return None if body is None else (typed(body, 'IBody2') or body)


def _rename(body, name, model):
    """True when SolidWorks refused the name: set and read back; rename_body (a temporary name first) only when the
    plain write did not hold (it reads every body name of the part)."""
    from .script_helpers import rename_body
    try:
        body.Name = name
    except Exception:
        pass
    if str(com_get(body, 'Name', default='')) == name:
        return False
    return bool(rename_body(body, name, doc=model).get('refused'))


def _copy_bodies(model, name, members, source_bodies):
    """Copies of the bodies of a group as features of the new part, coloured like the source and renamed:
    (refused names, bodies whose faces did not pair off, face colours that did not read back)."""
    part = typed(model, 'IPartDoc') or model
    access, cache, refused, unpaired, failed = _Access(), {}, [], [], 0
    for body_name in members:
        source_body = source_bodies[body_name][0]
        copy = com_get(source_body, 'Copy2', True, default=None)
        feature = None if copy is None else part.CreateFeatureFromBody3(typed(copy, 'IBody2') or copy, False,
                                                                       CHECK_BODY)
        body = _feature_body(feature, access)
        if body is None:
            raise ProgramError('INSERT_PART_FAILED', f'SolidWorks made no copy of {body_name} in {name}', part=name,
                               body=body_name)
        painted = _copy_look(source_body, body, cache, access)
        if painted is None:
            unpaired.append(body_name)
        else:
            failed += painted
        if _rename(body, body_name, model):
            refused.append(body_name)
    return refused, unpaired, failed


def _insert_bodies(model, source, stem, name, members):
    """link="derived": InsertPart3 of the whole source with a live link, the group kept, the names given back:
    the refused names."""
    from .script_helpers import rename_body
    part = typed(model, 'IPartDoc') or model
    if part.InsertPart3(str(source), SOLIDS | KEEP_LOOK, '') is None:
        raise ProgramError('INSERT_PART_FAILED', f'InsertPart3 brought nothing for {name}', part=name)
    inserted = _names(model)
    wanted = {f'<{stem}>-<{body}>': body for body in members}
    missing = [body for key, body in wanted.items() if key not in inserted]
    if missing:
        raise ProgramError('BODY_NOT_FOUND', f'The inserted part lacks {", ".join(missing)}', part=name,
                           inserted=sorted(inserted)[:32])
    if len(wanted) < len(inserted):
        model.ClearSelection2(True)
        data = com_get(com_get(model, 'SelectionManager'), 'CreateSelectData', default=None)
        for key in wanted:
            inserted[key].Select2(True, data)
        feature = (typed(com_get(model, 'FeatureManager'), 'IFeatureManager') or
                   com_get(model, 'FeatureManager')).InsertDeleteBody2(True)
        model.ClearSelection2(True)
        if feature is None:
            raise ProgramError('KEEP_BODIES_FAILED', f'SolidWorks kept no bodies for {name}', part=name)
    kept = _names(model)
    if sorted(kept) != sorted(wanted):
        raise ProgramError('KEEP_BODIES_FAILED', f'{name} holds {sorted(kept)} instead of its group', part=name)
    return [body for key, body in wanted.items() if rename_body(kept[key], body, doc=model).get('refused')]


def _make_part(automation, app, template, source, stem, name, members, link, target, source_bodies, source_doc=None,
               rules=()):
    """One part file of a group: its record."""
    from .colour_rules import write_rules
    from .external_refs import references
    started = time.perf_counter()
    model = _new_part(app, template)
    title = str(com_get(model, 'GetTitle'))
    try:
        unpaired, failed = [], 0
        if link == 'derived':
            refused = _insert_bodies(model, source, stem, name, members)
        else:
            failed = 0 if source_doc is None or _copy_part_colour(source_doc, model) else 1
            refused, unpaired, body_failed = _copy_bodies(model, name, members, source_bodies)
            failed += body_failed
            kept_rules = _rules_for(rules, members)
            if kept_rules:
                write_rules(model, kept_rules)
        final = _solids(model)
        mismatch = [body for body in members if body not in final or
                    abs(final[body][1] - source_bodies[body][1]) > max(1e-6 * source_bodies[body][1], 1e-6)]
        if refused or mismatch or unpaired or failed or len(final) != len(members):
            raise ProgramError('BODY_MISMATCH', f'{name}: bodies renamed, measured or coloured otherwise than the '
                               'source', part=name, refused=refused, mismatch=mismatch, colours_not_copied=unpaired,
                               colour_writes_failed=failed, bodies=sorted(final)[:32])
        saved = (typed(com_get(model, 'Extension'), 'IModelDocExtension') or
                 com_get(model, 'Extension')).SaveAs3(str(target), 0, SILENT, None, None, 0, 0)
        result, errors = (saved[0], saved[1]) if isinstance(saved, tuple) else (saved, 0)
        if not result or errors or not target.is_file():
            raise ProgramError('SAVE_FAILED', f'{name} was not saved', part=name, path=str(target), errors=errors)
        links = references(model)
        record = {'name': name, 'file': str(target), 'bodies': list(members),
                  'volume_mm3': round(sum(final[body][1] for body in members), 6),
                  'external_references': {'count': len(links),
                                          'live': sum(1 for item in links if item.get('status') != 'broken')},
                  'seconds': round(time.perf_counter() - started, 3)}
        return record
    finally:
        # Saved, the part is titled after its file: closed by its first title it would stay loaded, invisible.
        app.CloseDoc(str(com_get(model, 'GetTitle', default=title)))


def _source_rules(source_doc):
    """The colour rules the source keeps ([] when it keeps none or they do not read)."""
    from .colour_rules import read_rules
    try:
        return read_rules(source_doc)
    except Exception:
        return []


def split_part_to_assembly(automation, document_path, groups, directory, assembly_path, link='none',
                           overwrite=False):
    """The part files and the assembly; answers {ok, assembly, parts, left_out, checks, elapsed_ms}."""
    from .assembly_reading import is_assembly
    from .build_assembly import add_components
    from .shape_observation import activate_target, canonical_path
    started = time.perf_counter()
    owners = _validate(document_path, groups, directory, assembly_path, link, overwrite)
    activate_target(automation, document_path)
    source_doc, error = automation.get_active_doc()
    if error:
        raise ProgramError('NO_ACTIVE_DOCUMENT', error.get('message', 'No active document'))
    if canonical_path(automation._get_doc_path(source_doc)) != canonical_path(document_path):
        raise ProgramError('DOCUMENT_MISMATCH', 'The source part did not become the active document')
    if int(com_get(source_doc, 'GetType')) != PART_DOCUMENT or is_assembly(source_doc):
        raise ProgramError('PART_REQUIRED', 'split_part_to_assembly splits a multibody part')
    if bool(com_get(source_doc, 'GetSaveFlag')):
        raise ProgramError('DOCUMENT_DIRTY', 'Save the source part first: the parts are made from the saved file')
    with read_scope(automation):
        source_bodies = _solids(source_doc)
    unknown = [body for body in owners if body not in source_bodies]
    if unknown:
        raise ProgramError('BODY_NOT_FOUND', 'No solid body named ' + ', '.join(unknown[:8]), bodies=unknown[:32],
                           known=sorted(source_bodies)[:64])
    app = typed(automation.app, 'ISldWorks') or automation.app
    template, _ = automation._resolve_document_template('part')
    if not template:
        raise ProgramError('CAPABILITY_UNAVAILABLE', 'No part template is configured')
    folder = Path(directory)
    folder.mkdir(parents=True, exist_ok=True)
    stem = Path(document_path).stem
    parts, written = [], []
    try:
        # One command scope for the parts: the copies read and write thousands of faces (P42).
        with read_scope(automation):
            rules = _source_rules(source_doc) if link == 'none' else []
            try:
                for name, members in groups.items():
                    target = folder / f'{name}.SLDPRT'
                    if target.exists():
                        target.unlink()
                    parts.append(_make_part(automation, app, template, document_path, stem, name, members, link,
                                            target, source_bodies, source_doc, rules))
                    written.append(str(target))
            finally:
                # The body objects of the source are let go inside the scope (outside it a release costs more).
                source_bodies = {key: (None,) + tuple(value[1:]) for key, value in source_bodies.items()}
        made, info = automation._create_from_template('assembly')
        if made is None:
            raise ProgramError('CAPABILITY_UNAVAILABLE', 'No assembly template', details=info)
        assembly = typed(made, 'IModelDoc2') or made
        if Path(assembly_path).exists():
            Path(assembly_path).unlink()
        saved = (typed(com_get(assembly, 'Extension'), 'IModelDocExtension') or
                 com_get(assembly, 'Extension')).SaveAs3(str(assembly_path), 0, SILENT, None, None, 0, 0)
        if not (saved[0] if isinstance(saved, tuple) else saved) or not Path(assembly_path).is_file():
            raise ProgramError('SAVE_FAILED', 'The assembly was not saved', path=str(assembly_path))
        added = add_components([{'path': part['file']} for part in parts], doc=made)
        if not added.get('ok'):
            raise ProgramError('ASSEMBLY_FAILED', 'The parts were not placed', answer=added)
        for part, component in zip(parts, added['components']):
            part['component'] = component['component']
        assembly.Save3(SILENT, 0, 0)
    except ProgramError as exc:
        exc.details.update(partial_files=written)
        raise
    source_volume = sum(source_bodies[body][1] for body in owners)
    parts_volume = sum(part['volume_mm3'] for part in parts)
    left_out = sorted(body for body in source_bodies if body not in owners)
    checks = {'volume_mm3': {'source': round(source_volume, 6), 'parts': round(parts_volume, 6),
                             'delta': round(parts_volume - source_volume, 9)},
              'live_external_references': sum(part['external_references']['live'] for part in parts)}
    return {'ok': abs(parts_volume - source_volume) <= max(1e-6 * source_volume, 1e-6), 'assembly': str(assembly_path),
            'link': link, 'parts': parts, 'left_out': left_out, 'checks': checks,
            'active_document': str(assembly_path), 'elapsed_ms': round((time.perf_counter() - started) * 1000)}


class AssemblySplitOperations:
    """split_part_to_assembly (expert tool)."""

    def split_part_to_assembly(self, document_path, groups, directory, assembly_path, link='none', overwrite=False):
        try:
            data = split_part_to_assembly(self, document_path, groups, directory, assembly_path, link, overwrite)
        except ProgramError as exc:
            return self._error(exc.code, str(exc), details=exc.details or None)
        message = (f"{len(data['parts'])} part file(s) and the assembly {Path(data['assembly']).name}; volumes "
                   f"{'agree' if data['ok'] else 'DIFFER'} ({data['checks']['volume_mm3']['parts']} mm3)" +
                   (f"; {len(data['left_out'])} body(ies) in no group" if data['left_out'] else ''))
        if not data['ok']:
            return self._error('VOLUME_MISMATCH', message, details=data)
        return self._result(True, message, data=data)
