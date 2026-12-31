"""create with replace=true while an open assembly or drawing holds the part.

An open visualisation assembly is the usual state of work, and it kept the part loaded: replace answered
REPLACE_REFUSED without naming the holder. The new part is now built and saved under another name, closed, and its file
put in place of the held one as a revert does (held_parts.put_back): the holder reads the part again.
"""

from __future__ import annotations

import logging
import os
import shutil
import tempfile
import uuid
from pathlib import Path

from ..shape_program import ProgramError
from .com_utils import com_get, typed

logger = logging.getLogger(__name__)


def _key(path):
    return os.path.normcase(os.path.abspath(str(path)))


def _same(a, b):
    return _key(a) == _key(b)


def _uses(doc, path):
    """Whether an open document refers to the file, at any depth."""
    model = typed(doc, 'IModelDoc2') or doc
    if int(com_get(model, 'GetType', default=0) or 0) == 2:
        parts = (typed(doc, 'IAssemblyDoc') or doc).GetComponents(False) or []
        return any(_same(com_get(part, 'GetPathName', default='') or 'x', path) for part in parts)
    names = model.GetDependencies2(True, True, False) or ()
    return any(_same(name, path) for name in list(names)[1::2] if name)


def holders_of(automation, path):
    """Paths (titles of unsaved ones) of the open documents with a window that use the file."""
    found = []
    for doc in list(com_get(automation.app, 'GetDocuments', default=None) or []):
        try:
            own = str(com_get(doc, 'GetPathName', default='') or '')
            if not bool(com_get(doc, 'Visible', default=False)) or (own and _same(own, path)) or not _uses(doc, path):
                continue
            found.append(own or str(com_get(doc, 'GetTitle', default='') or '?'))
        except Exception:
            continue
    return found


def temporary_path(path):
    """Where a part that replaces a held one is saved first: another name, SolidWorks opens no two of one name."""
    folder = Path(tempfile.gettempdir()) / 'SolidworksMCP'
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f'{Path(path).stem}-new-{uuid.uuid4().hex[:8]}.SLDPRT'


def put_in_place(automation, path, built, revision):
    """The file built in place of the held one; the part is opened again. Answers its document."""
    from .documents import close_name
    from .held_parts import put_back
    from .shape_parametric import read_record
    # By its path: the user may have activated another document while the part was built.
    doc = automation.open_document_at(str(built))
    if doc is not None:
        automation.app.CloseDoc(close_name(doc))
    try:
        how = put_back(automation, path, built)
    except (OSError, ProgramError) as exc:
        raise ProgramError('REPLACE_REFUSED', f'The new part was built, but its file did not take the place of the held '
                           f'one: {exc}', output_path=str(path), held_by=holders_of(automation, path),
                           built_file=str(built)) from exc
    opened = automation.open_document(str(path))
    if not opened.get('success'):
        raise ProgramError('REPLACE_REFUSED', opened.get('message') or 'The replaced part did not open',
                           output_path=str(path), held_by=holders_of(automation, path), built_file=str(built))
    doc = automation.open_document_at(str(path)) or automation.app.ActiveDoc
    record = read_record(doc)
    if not record or record.get('revision') != revision:
        raise ProgramError('REPLACE_REFUSED', 'The open documents still show the old part: close them and create again',
                           output_path=str(path), held_by=holders_of(automation, path), built_file=str(built), read=how)
    try:
        os.unlink(built)
    except OSError:
        pass
    return doc


def put_old_back(automation, path, parked):
    """After a failed replacement of a held part: the old file again where it was (it never left when the build
    failed before the exchange) and its history entry gone. True when the file is the old one."""
    from .held_parts import _sha, put_back
    entry = Path(parked['history'])
    try:
        if _sha(path) != parked['previous_sha256']:
            put_back(automation, path, entry)
        record = entry.with_suffix('.shape.json')
        sidecar = Path(path).with_suffix('.shape.json')
        if not sidecar.is_file():
            shutil.copyfile(record, sidecar)
        restored = _sha(path) == parked['previous_sha256']
        if restored:
            for stale in (entry, record):
                stale.unlink(missing_ok=True)
        return restored
    except (OSError, ProgramError):
        return False


def clean_holders(automation, paths):
    """The open assemblies among paths without unsaved changes of their own: only those are saved after their mates
    were made again."""
    from .assembly_build import dirty_reason
    clean = set()
    for path in paths:
        try:
            doc = automation.open_document_at(path)
            if not bool(com_get(doc, 'GetSaveFlag', default=True)) or \
                    dirty_reason(automation, doc, path)[0] == 'referenced_parts_rebuilt':
                clean.add(_key(path))
        except Exception:
            continue
    return clean


def mend_holders(automation, changed, paths, clean=()):
    """The open assemblies after the file of a part they use was exchanged: rebuilt, and the mates of their programs on
    entities of the old part made again on those of the same name. A part built anew has new entities even from an equal
    program (live 27.12.2026: the mate of two ports broke with error 48, that of two standard planes held).

    {'mates_made_again': {assembly: [names]}, 'mates_with_errors': {assembly: [names]}, 'mates_lost': {assembly: [names]}
    (deleted for the new part, where they do not hold: the next edit of the assembly makes them)}, empty keys left out;
    an assembly that was clean before and lost no mate is saved."""
    again, broken, gone = {}, {}, {}
    for path in paths:
        if not str(path).lower().endswith('.sldasm'):
            continue
        try:
            doc = automation.open_document_at(path)
            (typed(doc, 'IModelDoc2') or doc).EditRebuild3()
            made, lost = _mend(automation, doc, path, changed)
            if made:
                again[str(path)] = made
            if lost:
                gone[str(path)] = lost
            from .assembly_mates import tree_order
            bad = [name for name, _, error in tree_order(automation, doc)[1] if error and error[0]]
            if bad:
                broken[str(path)] = bad[:20]
            if made and not lost and _key(path) in clean:
                _save_mended(automation, doc, path)
        except Exception as exc:
            logger.debug('%s was not mended: %s', path, exc)
    return {**({'mates_made_again': again} if again else {}), **({'mates_with_errors': broken} if broken else {}),
            **({'mates_lost': gone} if gone else {})}


def _mend(automation, doc, path, changed):
    """(names of the mates of the assembly program made again on the exchanged part, names of those that are gone because
    they did not hold there); one whose entity the new part does not have stays as it is, broken."""
    from .assembly_build import _make_mates, _mate_spec, _recheck_mates
    from .assembly_mates import MateError, _resolved_sides, delete_mate
    from .assembly_program import read_assembly_record, write_assembly_record
    record = read_assembly_record(path)
    if not record or not (record.get('program') or {}).get('mates'):
        return [], []
    program, names, made, plan = record['program'], record['names'], dict(record.get('mates') or {}), {}
    _recheck_mates(automation, doc, program, plan, made, {_key(changed)})
    by_name = {mate['name']: mate for mate in program.get('mates') or []}
    done, lost = [], []
    # Every mate that is off, and one an earlier exchange lost (it is in the program and not in the record).
    for name in plan.get('mates_add', []):
        try:
            _resolved_sides(automation, doc, by_name[name]['kind'], _mate_spec(by_name[name], names))
        except MateError:
            if name not in made:
                lost.append(name)
            continue
        if name in made and not delete_mate(doc, made[name]['native']):
            continue
        made.pop(name, None)
        try:
            _make_mates(automation, doc, program, names, {name}, made)
            done.append(name)
        except ProgramError as exc:
            logger.debug('%s was not made again: %s', name, exc)
            lost.append(name)
    record['mates'] = made
    write_assembly_record(path, record)
    return done, lost


def _save_mended(automation, doc, path):
    """Save the assembly whose mates were made again; its record names the file just saved."""
    from .assembly_build import _observed
    from .assembly_program import read_assembly_record, write_assembly_record
    from .assembly_reading import assembly_revision
    from .documents import save_in_place
    if not save_in_place(doc).get('ok'):
        return
    record = read_assembly_record(path)
    record['revision'] = assembly_revision(automation, doc)
    record.update(_observed(automation, doc, path))
    write_assembly_record(path, record)
