"""A copy of an assembly with all its parts: Pack and Go.

The archive before every large change was made by a C# script inside PowerShell, because from Python
IModelDocExtension.GetPackAndGo answers "Parameter not optional": a dispatch interface cannot return this object. The
interface itself can, so the method is called at its place in the interface table, which the type library names. The
rest of Pack and Go works as usual, for the active document only: whichever document GetPackAndGo is asked of, it packs
the one in front (29.12.2026), so the document is made active for it.

What SolidWorks does not know goes along: the records of this server (.shape.json) with their paths turned to the copy -
an edit of the copy would otherwise work on the originals - and the meshes bought parts are measured by. References are
checked by reading the copied files while the originals are closed: SolidWorks answers with an open document of the same
name instead.
"""

from __future__ import annotations

import ctypes
import json
import logging
import os
import re
import shutil
import time
from pathlib import Path

import pythoncom

from ..shape_program import ProgramError
from .com_utils import com_get, read_scope, typed

logger = logging.getLogger(__name__)
STATUS = {0: 'saved', 1: 'the name was not accepted', 2: 'the file exists already', 3: 'no name', 4: 'could not be saved'}
VIRTUAL = 1                  # swPackAndGoDocumentStatus_Virtual: a component kept inside its assembly
BESIDE = ('.shape.json', '.mesh.stl')
LISTED = 60
_places = {}                 # {name of a method: its offset in the interface table}


def _offset(interface, name):
    """(interface id, offset in bytes) of a method of a dual interface, from the type library beside SLDWORKS.exe: the
    running program does not describe its objects (TYPE_E_ELEMENTNOTFOUND)."""
    from .com_utils import _find_sldworks_tlb
    file = _find_sldworks_tlb()
    if not file:
        raise LookupError('sldworks.tlb was not found')
    library = pythoncom.LoadTypeLib(file)
    for index in range(library.GetTypeInfoCount()):
        if library.GetDocumentation(index)[0] != interface:
            continue
        info = library.GetTypeInfo(index)
        found = info.GetRefTypeInfo(info.GetRefTypeOfImplType(-1))      # the interface behind the dispatch one
        facts = found.GetTypeAttr()
        for number in range(facts.cFuncs):
            described = found.GetFuncDesc(number)
            if found.GetNames(described.memid)[0] == name:
                return facts.iid, described.oVft
    raise LookupError(f'{interface}.{name}')


def _call_table(item, interface, name):
    """The object a method without arguments returns, called through the interface itself."""
    if name not in _places:
        _places[name] = _offset(interface, name)
    iid, offset = _places[name]
    held = item._oleobj_.QueryInterface(iid, pythoncom.IID_IUnknown)
    where = int(re.search(r'with obj at 0x([0-9A-Fa-f]+)', repr(held)).group(1), 16)
    pointer = ctypes.POINTER(ctypes.c_void_p)
    entry = lambda table, place: ctypes.cast(ctypes.cast(table, pointer)[0] + place, pointer)[0]
    answer = ctypes.c_void_p()
    result = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, pointer)(entry(where, offset))(where, ctypes.byref(answer))
    if result < 0 or not answer.value:
        return None
    found = pythoncom.ObjectFromAddress(answer.value, pythoncom.IID_IDispatch)
    ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(entry(answer.value, 2 * ctypes.sizeof(ctypes.c_void_p)))(answer.value)
    return found


def pack_object(doc):
    """(extension, IPackAndGo) of an open document."""
    extension = typed(com_get(typed(doc, 'IModelDoc2') or doc, 'Extension'), 'IModelDocExtension')
    try:
        raw = _call_table(extension, 'IModelDocExtension', 'GetPackAndGo')
    except Exception as exc:
        raise ProgramError('PACK_NOT_AVAILABLE', f'Pack and Go of this SolidWorks cannot be reached: {exc}'[:300]) from None
    if raw is None:
        raise ProgramError('PACK_NOT_AVAILABLE', 'SolidWorks gave no Pack and Go for this document')
    return extension, typed(raw, 'IPackAndGo')


def _same(path):
    return os.path.normcase(os.path.abspath(str(path)))


def below(path, folder):
    path, folder = _same(path), _same(folder).rstrip('\\/')
    return path.startswith(folder + os.sep)


def targets(names, directory, keep_folders=True, root=None):
    """({document: its copy}, root): the folders below root kept, or all files in one folder."""
    directory = Path(directory)
    if root is None:
        try:
            root = os.path.commonpath([str(Path(name).parent) for name in names])
        except ValueError:                      # on several drives
            root = str(Path(names[0]).parent)
    found, used = {}, {}
    for name in names:
        inside = keep_folders and below(name, root)
        relative = Path(os.path.relpath(name, root)) if inside else Path(name).name if not keep_folders else \
            Path('_outside') / Path(name).name
        target = directory / relative
        if _same(target) in used:
            raise ProgramError('DUPLICATE_NAME', f'{name} and {used[_same(target)]} would both become {relative}: '
                               'keep_folders=true, or a root above both', documents=[used[_same(target)], name])
        used[_same(target)] = name
        found[name] = str(target)
    return found, str(root)


def turned(value, mapping, folders):
    """A record with every path of a packed file turned to its copy; folders: [(root, directory)] for other files there."""
    if isinstance(value, dict):
        return {turned(key, mapping, folders): turned(item, mapping, folders) for key, item in value.items()}
    if isinstance(value, list):
        return [turned(item, mapping, folders) for item in value]
    if not isinstance(value, str) or len(value) > 1024 or not re.match(r'[A-Za-z]:[\\/]|[\\/]{2}', value) or '\n' in value:
        return value
    if _same(value) in mapping:
        return mapping[_same(value)]
    for root, directory in folders:
        if below(value, root):
            copied = os.path.join(directory, os.path.relpath(value, root))
            if os.path.exists(copied):
                return copied
    return value


def _records(mapping, root, directory):
    """Copy what lies beside the documents: ({'records', 'meshes'}, records whose program names absolute paths)."""
    from ..print_identity import file_sha
    from .document_refresh import _write_identity
    by_key, counts, absolute = {_same(old): new for old, new in mapping.items()}, {'records': 0, 'meshes': 0}, []
    for old, new in mapping.items():
        mesh = Path(old).with_suffix('.mesh.stl')
        if mesh.is_file():
            shutil.copy2(mesh, Path(new).with_suffix('.mesh.stl'))
            by_key[_same(mesh)] = str(Path(new).with_suffix('.mesh.stl'))
            counts['meshes'] += 1
    for old, new in mapping.items():
        file = Path(old).with_suffix('.shape.json')
        if not file.is_file():
            continue
        try:
            record = json.loads(file.read_text(encoding='utf-8'))
            named = record.get('native_file_sha256')
            current = named is not None and named == file_sha(old)
            record = turned(record, by_key, [(root, directory)])
            if named is not None:
                # Only a record that described the original as it is describes its copy.
                record['native_file_sha256'] = file_sha(new) if current else named
            source = record.get('source') if isinstance(record.get('source'), str) else ''
            if re.search(r'''['"][A-Za-z]:[\\/]''', source):
                absolute.append(os.path.basename(new))
            Path(new).with_suffix('.shape.json').write_text('{}', encoding='utf-8')
            _write_identity(new, **record)
            counts['records'] += 1
        except (OSError, ValueError) as exc:
            logger.warning('The record beside %s was not copied: %s', old, exc)
    return {key: value for key, value in counts.items() if value}, absolute


def _along(also, root, directory):
    """{copy: file} of the files and folders below root that go along as they are."""
    found = {}
    for item in also or ():
        path = Path(item) if os.path.isabs(str(item)) else Path(root) / str(item)
        if not path.exists() or not below(path, root):
            raise ProgramError('INVALID_PATH', f'also names files and folders below {root}, not {item!r}', argument='also')
        if below(directory, path) or _same(directory) == _same(path):
            raise ProgramError('INVALID_PATH', f'{path} holds the folder of the copy', argument='also')
        for file in [path] if path.is_file() else [entry for entry in path.rglob('*') if entry.is_file()]:
            if not file.name.startswith('~$'):          # what SolidWorks keeps beside an open document, locked
                found[Path(directory) / file.relative_to(root)] = file
    return found


def _undo(directory, made, copies):
    """Remove what a failed call wrote: the folders it made, and its files in a folder that was there before (empty)."""
    for copy in copies:
        for file in (Path(copy), *(Path(copy).with_suffix(suffix) for suffix in BESIDE)):
            try:
                file.unlink(missing_ok=True)
            except OSError as exc:
                logger.warning('The copy %s could not be removed: %s', file, exc)
    for folder in sorted(made, key=lambda item: -len(str(item))):
        shutil.rmtree(folder, ignore_errors=True)


def references(automation, copies, directory, originals):
    """What the copied files refer to: {'checked', 'outside'} or {'not_checked', 'open'}: an open document of the same name
    answers instead of the file."""
    opened = []
    for doc in list(com_get(automation.app, 'GetDocuments', default=None) or []):
        path = str(com_get(doc, 'GetPathName', default='') or '')
        if path and os.path.basename(path).lower() in {os.path.basename(name).lower() for name in originals}:
            opened.append(path)
    if opened:
        return {'not_checked': 'documents of the same names are open and SolidWorks would answer with them; close them and '
                'read the references of the copy with rebuild_references(dry_run=true)', 'open': sorted(opened)[:12]}
    app, outside, read, unread = typed(automation.app, 'ISldWorks') or automation.app, {}, 0, []
    for path in copies:
        if not path.lower().endswith('.sldasm'):
            continue
        found = app.GetDocumentDependencies2(path, True, False, False)
        if found is None:
            unread.append(os.path.basename(path))
            continue
        read += 1
        away = sorted({name for name in map(str, list(found)[1::2]) if not below(name, directory)})
        if away:
            outside[os.path.basename(path)] = away[:12]
    return {'checked': read, **({'outside': outside} if outside else {}), **({'unread': unread} if unread else {})}


def _asked(names, source, doc):
    """The name of the document itself among the ones SolidWorks would copy; PACK_FAILED when it packs something else."""
    own = {_same(source), _same(str(com_get(doc, 'GetPathName', default='') or '') or source)}
    found = next((name for name in names if _same(name) in own), None)
    if found is None:
        raise ProgramError('PACK_FAILED', f'SolidWorks would copy {os.path.basename(names[0]) if names else "nothing"} instead '
                           f'of {source.name}; nothing was written', documents=names[:20])
    return found


def pack_and_go(automation, document_path, directory, keep_folders=True, root=None, drawings=False, also=None, dry_run=False):
    """(data, message) of the tool pack_and_go."""
    from ..print_identity import file_sha
    from .document_refresh import refuse_unsaved
    from .graphics_mesh import active_document
    from .part_color import _open
    source, directory = Path(str(document_path)), Path(str(directory))
    if not source.is_absolute() or not source.is_file() or source.suffix.lower() not in ('.sldasm', '.sldprt', '.slddrw'):
        raise ProgramError('INVALID_PATH', 'document_path is the absolute path of an assembly, a part or a drawing',
                           argument='document_path')
    if not directory.is_absolute():
        raise ProgramError('INVALID_PATH', 'directory is an absolute path', argument='directory')
    if directory.exists() and (not directory.is_dir() or any(directory.iterdir())):
        raise ProgramError('OUTPUT_EXISTS', f'{directory} is not empty: name a new folder', directory=str(directory))
    if root is not None and (not os.path.isabs(str(root)) or not os.path.isdir(root)):
        raise ProgramError('INVALID_PATH', 'root is an absolute path of a folder that exists', argument='root')
    started, opened, made = time.perf_counter(), [], []
    active = automation.app.ActiveDoc if automation.app is not None else None
    active = str(automation._get_doc_path(active) or '') if active is not None else ''
    done, mapping, along = False, {}, {}
    try:
        doc = _open(automation, str(source), opened)
        if source.suffix.lower() == '.sldasm':
            refuse_unsaved(automation, doc, source, 'Save the assembly before packing it')
        with active_document(automation, doc):
            extension, pack = pack_object(doc)
            pack.IncludeDrawings, pack.IncludeSimulationResults = bool(drawings), False
            pack.IncludeToolboxComponents, pack.IncludeSuppressed = True, True
            pack.FlattenToSingleFolder = not keep_folders
            with read_scope(automation):
                listed = pack.GetDocumentSaveToNames()
            names = pack.GetDocumentNames()
            names, states = [str(name) for name in names[1] or []], [int(state) for state in (listed[2] or [])]
            top = _asked(names, source, doc)
            real = [name for index, name in enumerate(names) if index >= len(states) or states[index] != VIRTUAL]
            missing = [name for name in real if not os.path.isfile(name)]
            if missing:
                raise ProgramError('REFERENCE_MISSING', 'Files the document refers to are not on disk: ' +
                                   ', '.join(os.path.basename(name) for name in missing[:12]), missing=missing[:40])
            dirty = [name for name in real for found in [automation.open_document_at(name)]
                     if found is not None and bool(com_get(found, 'GetSaveFlag', default=False))]
            if dirty:
                raise ProgramError('DOCUMENT_DIRTY', 'Save these documents first, their changes would not be in the copy: ' +
                                   ', '.join(os.path.basename(name) for name in dirty[:12]), documents=dirty)
            copies, base = targets(real, directory, keep_folders, root)
            packed = {_same(copy) for copy in copies.values()}
            extra = {copy: file for copy, file in _along(also, base, directory).items() if _same(copy) not in packed}
            rows = [{'document': os.path.relpath(name, base) if below(name, base) else name,
                     'copy': os.path.relpath(copy, directory)} for name, copy in copies.items()]
            data = {'directory': str(directory), 'root': base, 'copy': copies.get(top, str(directory / source.name)),
                    'count': len(rows), 'documents': [row['copy'] if row['document'] == row['copy'] else row for row in rows][:LISTED]}
            if dry_run:
                return {**data, **({'also': len(extra)} if extra else {})}, \
                    f'{len(rows)} document(s) would be copied; nothing was written'
            before = {name: file_sha(name) for name in real}
            mapping, along = copies, extra
            for folder in sorted({Path(copy).parent for copy in [*mapping.values(), *along]} | {directory}):
                if not folder.exists():
                    made.append(folder)
                folder.mkdir(parents=True, exist_ok=True)
            proposed = [str(name) for name in (listed[1] or [])]
            wanted = [mapping.get(name) or (proposed[index] if index < len(proposed) else '') for index, name in enumerate(names)]
            from win32com.client import VARIANT
            if not pack.SetDocumentSaveToNames(VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_BSTR, wanted)):
                raise ProgramError('PACK_FAILED', 'SolidWorks did not take the names of the copies', documents=wanted[:20])
            answered = [int(value) for value in extension.SavePackAndGo(pack) or []]
        bad = [{'document': name, 'reason': STATUS.get(status, status)} for name, status in zip(names, answered) if status] + [
            {'document': name, 'reason': 'no file was written'} for name, copy in mapping.items() if not os.path.isfile(copy)]
        if bad:
            raise ProgramError('PACK_FAILED', f'{len(bad)} document(s) were not copied: ' + ', '.join(
                f"{os.path.basename(item['document'])} ({item['reason']})" for item in bad[:6]), documents=bad[:20])
        beside, absolute = _records(mapping, base, str(directory))
        data.update(beside)
        taken = 0
        for copy, file in along.items():
            if not copy.exists():               # the records and meshes of the documents are there already
                shutil.copy2(file, copy)
                taken += 1
        done = True
        if taken:
            data['also'] = taken
        changed = [name for name in real if file_sha(name) != before[name]]
        data['originals_unchanged'] = not changed
        warnings = []
        if changed:
            warnings.append({'code': 'ORIGINALS_CHANGED', 'documents': changed, 'action': 'packing saved these originals again; '
                             'their content did not change'})
        if absolute:
            warnings.append({'code': 'ABSOLUTE_PATHS', 'records': absolute[:LISTED], 'action': 'the program text of these '
                             'assemblies names absolute paths: an edit of the copy would use the originals; write paths relative '
                             'to the assembly'})
        for path in reversed(opened):
            found = automation.open_document_at(path)
            if found is not None and not bool(com_get(found, 'GetSaveFlag', default=False)):
                automation.close_document(document_path=path)
        data['references'] = references(automation, list(mapping.values()), directory, real)
        if data['references'].get('outside'):
            warnings.append({'code': 'REFERENCES_OUTSIDE', 'documents': data['references']['outside'],
                             'action': 'these copies still refer to files outside the new folder'})
        data.update(elapsed_sec=round(time.perf_counter() - started, 1), **({'warnings': warnings} if warnings else {}))
        checked = 'references checked' if 'checked' in data['references'] else 'references not checked (originals open)'
        return data, f'{len(rows)} document(s) copied to {directory.name}, {checked}'
    finally:
        for path in reversed(opened):
            found = automation.open_document_at(path)
            if found is not None and not bool(com_get(found, 'GetSaveFlag', default=False)):
                automation.close_document(document_path=path)
        if active and os.path.isfile(active):
            automation._keep_active(active, os.path.basename(active))
        if not done:                            # only what this call made: the folder was new or empty
            _undo(directory, made, [*mapping.values(), *along])
