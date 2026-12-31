"""Every part file of an assembly in one answer.

feature_health of an assembly read the features of the assembly only (43 of them, "healthy") and said nothing about
the 34 parts it is made of; errors, revisions and face counts were asked part by part or by a script (45 documents:
52 s, a rebuild of all of them 140 s). SolidWorks holds the document of every resolved component, so all parts are
read here in one command scope without opening or activating any of them.
"""

from __future__ import annotations

import logging
import os
import time
from collections import OrderedDict

from .com_utils import com_get, read_scope, typed

logger = logging.getLogger(__name__)
PART_DOC = 1
LISTED_PROBLEMS = 6
SAME_VOLUME = 1e-6           # share of the volume a rebuild may change without being named


def part_documents(automation, doc):
    """[(path, model, [component names])] of every part file of an assembly, all levels, in tree order; the model is
    None for a component that is not resolved."""
    from .assembly_reading import named_components
    found = OrderedDict()
    for name, item in named_components(automation, doc, recursive=True):
        path = str(com_get(item, 'GetPathName', default='') or '')
        if not path or path.lower().endswith('.sldasm'):
            continue
        entry = found.setdefault(os.path.normcase(path), [path, None, []])
        entry[2].append(name)
        if entry[1] is None:
            try:
                model = com_get(item, 'GetModelDoc2', default=None)
            except Exception:
                model = None
            entry[1] = model
    return [tuple(entry) for entry in found.values()]


def chosen_parts(automation, doc, parts=None, exclude=None):
    """([(path, model, [component names])], [{'part', 'reason'}] left out): the part files of an assembly, all or the ones
    named by file, component or name in the program of the assembly. UNKNOWN_COMPONENT for a name of nothing."""
    from pathlib import Path
    from ..shape_program import ProgramError
    from .assembly_reading import program_names
    wanted = {str(name).lower() for name in parts or ()}
    unwanted = {str(name).lower() for name in exclude or ()}
    unknown, given = wanted | unwanted, {}
    for name, component in program_names(doc).items():
        given.setdefault(str(component).lower(), str(name).lower())
    chosen, left = [], []
    for path, model, names in part_documents(automation, doc):
        called = {Path(path).stem.lower(), Path(path).name.lower(), *(str(name).lower() for name in names)}
        called |= {given[name] for name in called if name in given}
        unknown -= called
        if called & unwanted:
            left.append({'part': Path(path).stem, 'reason': 'excluded'})
        elif not wanted or called & wanted:
            chosen.append((path, model, names))
    if unknown:
        raise ProgramError('UNKNOWN_COMPONENT', 'No part or component of the assembly is named ' + ', '.join(sorted(unknown)),
                           unknown=sorted(unknown))
    return chosen, left


def solids(model):
    """{'bodies', 'faces', 'volume_mm3'} of the solid bodies of a part."""
    faces = volume = count = 0
    for body in list((typed(model, 'IPartDoc') or model).GetBodies2(0, False) or []):
        native = typed(body, 'IBody2') or body
        count += 1
        faces += int(com_get(body, 'GetFaceCount'))
        volume += abs(float(list(native.GetMassProperties(1.))[3])) * 1e9
    return {'bodies': count, 'faces': faces, 'volume_mm3': round(volume, 3)}


def _problems(automation, model):
    from .feature_health import whats_wrong
    brief = lambda item: {key: item[key] for key in ('feature', 'code', 'code_name') if key in item}
    found = whats_wrong(automation, model)
    errors = [brief(item) for item in found if not item['warning']]
    warnings = [brief(item) for item in found if item['warning']]
    return {**({'errors': errors[:LISTED_PROBLEMS], 'error_count': len(errors)} if errors else {}),
            **({'warnings': warnings[:LISTED_PROBLEMS], 'warning_count': len(warnings)} if warnings else {})}


def _differs(before, after):
    return (before['bodies'], before['faces']) != (after['bodies'], after['faces']) or \
        abs(before['volume_mm3'] - after['volume_mm3']) > SAME_VOLUME * max(before['volume_mm3'], 1.)


def parts_health(automation, doc, rebuild=False):
    """The section parts of feature_health(parts=true): errors, warnings, bodies, faces and volume of every part of
    an assembly; with rebuild each part is rebuilt completely first and what that changed is named."""
    from .rebuild_dialogs import rebuild_dialogs_suppressed
    started = time.perf_counter()
    items, not_read, now_unsaved = [], [], []
    documents = part_documents(automation, doc)
    for path, model, names in documents:
        record = {'file': os.path.basename(path), 'path': path, 'components': len(names), 'first': names[0]}
        if model is None:
            not_read.append({**record, 'reason': 'the component is suppressed, lightweight or its file is missing'})
            continue
        try:
            with read_scope(automation):
                before = solids(model)
            if rebuild:
                clean = not bool(com_get(model, 'GetSaveFlag', default=False))
                with rebuild_dialogs_suppressed(automation):
                    answer = bool((typed(model, 'IModelDoc2') or model).ForceRebuild3(False))
                with read_scope(automation):
                    after = solids(model)
                if not answer:
                    record['rebuild_failed'] = True
                if _differs(before, after):
                    record['before_rebuild'] = before
                before = after
                if clean and bool(com_get(model, 'GetSaveFlag', default=False)):
                    now_unsaved.append(path)
            with read_scope(automation):
                record.update(before, **_problems(automation, model))
            items.append(record)
        except Exception as exc:
            logger.info('Part %s was not read: %s', path, exc)
            not_read.append({**record, 'reason': str(exc)[:200]})
    failing = [item['file'] for item in items if item.get('errors') or item.get('rebuild_failed')]
    changed = [item['file'] for item in items if item.get('before_rebuild')]
    return {'count': len(documents), 'healthy': not failing and not not_read,
            **({'with_errors': failing} if failing else {}),
            **({'with_warnings': [item['file'] for item in items if item.get('warnings')]}
               if any(item.get('warnings') for item in items) else {}),
            **({'changed_by_rebuild': changed} if changed else {}),
            **({'not_read': not_read} if not_read else {}),
            **({'rebuilt': True} if rebuild else {}),
            **({'unsaved_now': now_unsaved, 'unsaved_note': 'SolidWorks marks a rebuilt part as changed: '
                'save_document(document_path=...) of each, or close the assembly without saving'}
               if now_unsaved else {}),
            'items': items, 'elapsed_ms': round((time.perf_counter() - started) * 1000)}


def parts_message(section):
    """'34 parts, 1 with errors (Arm.SLDPRT)' for the message of feature_health."""
    words = [f"{section['count']} part file{'' if section['count'] == 1 else 's'}"]
    for key, label in (('with_errors', 'with errors'), ('changed_by_rebuild', 'changed by the rebuild')):
        if section.get(key):
            words.append(f"{len(section[key])} {label} ({', '.join(section[key][:6])})")
    if section.get('not_read'):
        words.append(f"{len(section['not_read'])} not read "
                     f"({', '.join(item['file'] for item in section['not_read'][:6])})")
    if len(words) == 1:
        words.append('all without errors')
    return ', '.join(words)


def part_revisions(automation, doc):
    """[{'file', 'path', 'revision', 'editable', 'components', 'unsaved'}] of every part of an assembly: the revision
    get_model_context gives for the part itself."""
    from .revision_state import committed_bytes, sidecar_of
    from .shape_observation import document_revision
    from .shape_parametric import read_record
    found = []
    for path, model, names in part_documents(automation, doc):
        entry = {'file': os.path.basename(path), 'path': path, 'components': len(names)}
        try:
            if model is None:
                raise ValueError('the component is not resolved')
            with read_scope(automation):
                unsaved = bool(com_get(model, 'GetSaveFlag', default=False))
                observed = (sidecar_of(path) or {}).get('observed') or {}
                if observed.get('revision') and not unsaved and committed_bytes(path):
                    # The file is the last commit of this server: its revision is in the sidecar already.
                    entry.update(revision=observed['revision'], editable=True)
                else:
                    record = read_record(model)
                    entry.update(revision=document_revision(model, record), editable=record is not None)
            if unsaved:
                entry['unsaved'] = True
        except Exception as exc:
            entry.update(revision=None, reason=str(exc)[:200])
        found.append(entry)
    return found
