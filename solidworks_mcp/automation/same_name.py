"""Open documents of the same file name in another folder (found by the live tests of 6.46.0rc68, 28.12.2026).

SolidWorks looks for a file it needs among the documents in memory first, and by its name alone (probe of 28.12 on
SW2026): with only A/Part.SLDPRT open, an assembly made in B, or a good one of B that is opened, gets the part of A
without a word, and a save writes that into the file; with both parts open it gets its own. A project beside its archive
or its copy is an ordinary case, so the files an assembly program names are compared with the open documents before
components go in and before an assembly is opened, and with the loaded components before an edit.
"""

from __future__ import annotations

import logging
import os

from ..shape_program import ProgramError
from .com_utils import com_get, read_scope, typed

logger = logging.getLogger(__name__)
LISTED = 12             # files an answer names
DEEPEST = 8             # levels of subassemblies followed


def key(path):
    return os.path.normcase(os.path.abspath(str(path)))


def same_file(a, b):
    """Whether two paths are one file: by their spelling, else by the file system (a junction, a mapped drive)."""
    if key(a) == key(b):
        return True
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def taken(automation, paths, reopened=False, leaving=()):
    """[{'file', 'wanted', 'open'}]: documents in memory, in a window or loaded by an assembly, that have the file name of
    one of paths and lie elsewhere. A wanted file that is in memory itself is found by SolidWorks and is not listed;
    reopened: it will be closed on the way (an edit that rebuilds parts closes the assembly), so that does not help.
    leaving: documents that go before the files are needed (going_with)."""
    wanted, gone = {}, {key(path) for path in leaving}
    for path in paths:
        wanted.setdefault(os.path.basename(str(path)).lower(), {})[key(path)] = str(path)
    if not wanted:
        return []
    with read_scope(automation):
        loaded = [path for path in (str(com_get(doc, 'GetPathName', default='') or '') for doc in
                                    list(com_get(automation.app, 'GetDocuments', default=None) or []))
                  if path and key(path) not in gone]
    found = []
    for path in loaded:
        for other in wanted.get(os.path.basename(path).lower(), {}).values():
            if not same_file(path, other) and (reopened or not any(same_file(entry, other) for entry in loaded)):
                found.append({'file': os.path.basename(path), 'wanted': other, 'open': path})
    return found


def needed(path, depth=0, state=None):
    """The files on disk that an assembly made by a program needs, those of its subassemblies too. [] without a program:
    what a file refers to cannot be read while a document of that name is open. state: an earlier state of the assembly in
    its history, whose record is read instead."""
    from .assembly_program import read_assembly_record
    try:
        record = read_assembly_record(state or path) or {}
    except (OSError, ValueError):
        return []
    found = []
    for component in (record.get('program') or {}).get('components') or []:
        # As the program wrote it: a project that moved has its files beside the assembly, not at the stored paths.
        file = os.path.normpath(os.path.join(os.path.dirname(str(path)), str(component.get('file') or '')))
        if component.get('file') and os.path.isfile(file):
            found.append(file)
            if depth < DEEPEST and file.lower().endswith('.sldasm'):
                found += needed(file, depth + 1)
    return list(dict.fromkeys(found))


def program_files(program):
    """The files of a resolved assembly program, those inside its subassemblies too."""
    found = []
    for path in (component.get('path') for component in program.get('components') or []):
        if path:
            found += [path, *(needed(path) if path.lower().endswith('.sldasm') else ())]
    return list(dict.fromkeys(found))


def taken_by_open(automation, path):
    """taken() for an assembly about to be opened; [] when it is open already. A check must never keep a file closed by
    failing itself."""
    try:
        if not str(path).lower().endswith('.sldasm') or automation.open_document_at(path) is not None or \
                not list(com_get(automation.app, 'GetDocuments', default=None) or []):
            return []
        return taken(automation, needed(path))
    except Exception as exc:
        logger.debug('The names of the open documents were not compared: %s', exc)
        return []


def going_with(doc):
    """The files an open assembly holds without a window of their own: they leave the memory when it is closed."""
    found = []
    try:
        for item in list((typed(doc, 'IAssemblyDoc') or doc).GetComponents(False) or []):
            path, model = str(com_get(item, 'GetPathName', default='') or ''), com_get(item, 'GetModelDoc2', default=None)
            if path and model is not None and not bool(com_get(model, 'Visible', default=True)):
                found.append(path)
    except Exception:
        return []
    return list(dict.fromkeys(found))


def refuse_twins(paths):
    """FILE_NAME_TWICE: an assembly cannot hold two files of one name, the second component would show the first file."""
    by_name = {}
    for path in paths:
        by_name.setdefault(os.path.basename(path).lower(), []).append(path)
    for several in by_name.values():
        for path in several[1:]:
            if not same_file(several[0], path):
                raise ProgramError('FILE_NAME_TWICE', f'Two components name different files called '
                                   f'{os.path.basename(path)}: {several[0]} and {path}. SolidWorks tells the documents it '
                                   'holds apart by the file name alone, so both would show the first one: rename one file',
                                   files=[several[0], path])


def to_close(automation, found):
    """[{'document_path', 'unsaved'}]: the open documents to close so that none of found stays in memory: a document with
    a window itself, one that is only loaded the assemblies and drawings that hold it."""
    from .held_replacement import holders_of
    paths = []
    for entry in found:
        try:
            doc = automation.open_document_at(entry['open'])
            if doc is not None and bool(com_get(doc, 'Visible', default=True)):
                paths.append(entry['open'])
            paths += holders_of(automation, entry['open'])
        except Exception:
            paths.append(entry['open'])
    answer = []
    for path in list(dict.fromkeys(paths))[:LISTED]:
        doc = automation.open_document_at(path)
        answer.append({'document_path': path, 'unsaved': doc is not None and bool(com_get(doc, 'GetSaveFlag', default=False))})
    return answer


def refusal(automation, found, what):
    """(message, details) of DOCUMENT_NAME_TAKEN: what would get which file, and the documents to close."""
    close = to_close(automation, found)
    names = ', '.join(list(dict.fromkeys(entry['file'] for entry in found))[:6])
    more = f' and {len(found) - 6} more' if len(found) > 6 else ''
    return (f'{names}{more} of another folder {"is" if len(found) == 1 else "are"} open ({found[0]["open"]}), and SolidWorks '
            f'takes an open document by its name alone: {what} would get that file instead of its own '
            f'({found[0]["wanted"]}). Close ' +
            (', '.join(item['document_path'] for item in close[:3]) + (' and the others in close' if len(close) > 3 else '')
             if close else 'it') + ' first, then repeat the call'), {'documents': found[:LISTED], 'close': close}


def refuse_taken(automation, paths, what, reopened=False, leaving=(), held=()):
    """DOCUMENT_NAME_TAKEN before anything changes. held: the files the assembly of an edit shows now: a component cannot
    be exchanged for a file of the same name while the assembly is open."""
    refuse_twins(paths)
    found = taken(automation, paths, reopened, leaving)
    if not found:
        return
    own = {key(path) for path in held}
    inside = [entry for entry in found if key(entry['open']) in own]
    if inside and len(inside) == len(found):
        raise ProgramError('DOCUMENT_NAME_TAKEN', f'The assembly holds {inside[0]["open"]}: an edit cannot put '
                           f'{inside[0]["wanted"]} in its place, SolidWorks takes a loaded document by its name alone. '
                           'mode=create with replace=true makes the assembly anew (revert brings this one back)',
                           documents=found[:LISTED], held_by_assembly=True)
    message, details = refusal(automation, found, what)
    raise ProgramError('DOCUMENT_NAME_TAKEN', message, **details)


def loaded_files(doc):
    """The files of every component an open assembly holds, nested ones too."""
    try:
        return [path for path in (str(com_get(item, 'GetPathName', default='') or '') for item in
                                  list((typed(doc, 'IAssemblyDoc') or doc).GetComponents(False) or [])) if path]
    except Exception:
        return []


def mixed_up(loaded, wanted):
    """[{'file', 'wanted', 'loaded'}]: wanted files of which an assembly holds another one of the same name."""
    by_name = {}
    for path in dict.fromkeys(loaded):
        by_name.setdefault(os.path.basename(path).lower(), []).append(path)
    found = []
    for path in dict.fromkeys(wanted):
        others = by_name.get(os.path.basename(path).lower()) or []
        if others and not any(same_file(path, other) for other in others):
            found.append({'file': os.path.basename(path), 'wanted': path, 'loaded': others[0]})
    return found


def mixed_text(found):
    first, more = found[0], f' and {len(found) - 1} more' if len(found) > 1 else ''
    return (f'The assembly shows {first["loaded"]}{more}, its program names {first["wanted"]}: SolidWorks took a file of the '
            'same name from another folder, one that was open when the assembly was opened or made')


def refuse_mixed(doc, path):
    """COMPONENT_OTHER_FILE for an open assembly that shows files of another folder: an edit would keep them for good."""
    found = mixed_up(loaded_files(doc), needed(path))
    if found:
        raise ProgramError('COMPONENT_OTHER_FILE', mixed_text(found) + '. Nothing was changed', documents=found[:LISTED])
