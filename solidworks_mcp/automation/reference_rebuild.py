"""rebuild_references: the documents that use a part follow a change of it.

A mirrored part inserted by reference, and every assembly on the disk that is not open, keeps the old geometry until
somebody opens and rebuilds it; a script did that by hand. The files that refer to the document are found without
opening them (ISldWorks.GetDocumentDependencies2), then opened, rebuilt and saved one by one, parts before the
assemblies that use them.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

from ..shape_program import ProgramError
from .com_utils import com_get, typed

FILES_LIMIT = 400
KINDS = {'.sldprt': 'part', '.sldasm': 'assembly', '.slddrw': 'drawing'}


def _key(path):
    return os.path.normcase(os.path.abspath(str(path)))


def candidates(folder, own, limit=FILES_LIMIT):
    """(files that may refer to the document, how many were left out): SolidWorks files under the folder, without
    histories and the lock files of open documents."""
    found = []
    for root, folders, names in os.walk(folder):
        folders[:] = [name for name in folders if not name.startswith('.')]
        for name in names:
            path = os.path.join(root, name)
            if os.path.splitext(name)[1].lower() in KINDS and not name.startswith('~$') and _key(path) != _key(own):
                found.append(path)
    found.sort(key=lambda path: (os.path.dirname(path).lower(), path.lower()))
    return found[:limit], max(0, len(found) - limit)


def dependencies(app, path):
    """The files a closed or open document refers to, at every depth; None when SolidWorks does not say."""
    try:
        answer = (typed(app, 'ISldWorks') or app).GetDocumentDependencies2(str(path), True, True, False)
    except Exception:
        return None
    return [str(name) for name in list(answer or ())[1::2] if name]


def in_order(uses):
    """Documents before those that use them: {path: [files it refers to]} -> paths."""
    known = {_key(path): path for path in uses}
    done, order = set(), []

    def visit(key, above=()):
        if key in done or key in above:
            return
        for name in uses[known[key]]:
            if _key(name) in known:
                visit(_key(name), (*above, key))
        done.add(key)
        order.append(known[key])
    for path in sorted(uses, key=lambda path: (list(KINDS).index(os.path.splitext(path)[1].lower()), path.lower())):
        visit(_key(path))
    return order


def _rebuild_one(automation, path):
    """Open (unless it is), rebuild and save one document; its report."""
    from .documents import save_in_place
    report = {'document_path': path, 'kind': KINDS[os.path.splitext(path)[1].lower()]}
    doc = automation.open_document_at(path)
    was_open = doc is not None and bool(com_get(doc, 'Visible', default=False))
    if doc is not None and bool(com_get(doc, 'GetSaveFlag', default=False)) and report['kind'] != 'assembly':
        return {**report, 'action': 'skipped', 'reason': 'open with unsaved changes'}
    if was_open and report['kind'] == 'assembly' and bool(com_get(doc, 'GetSaveFlag', default=False)):
        from .assembly_build import dirty_reason
        if dirty_reason(automation, doc, path)[0] != 'referenced_parts_rebuilt':
            return {**report, 'action': 'skipped', 'reason': 'open with unsaved changes'}
    if not was_open:
        opened = automation.open_document(path)
        if not opened.get('success'):
            return {**report, 'action': 'failed', 'reason': str(opened.get('message'))[:300]}
        doc = automation.open_document_at(path)
    model = typed(doc, 'IModelDoc2') or doc
    try:
        started = time.monotonic()
        rebuilt = bool(model.EditRebuild3())
        report['rebuild_ms'] = round((time.monotonic() - started) * 1000)
        if not rebuilt:
            report['rebuild_errors'] = True
        changed = bool(com_get(model, 'GetSaveFlag', default=False))
        report['changed'] = changed
        if changed:
            from .document_refresh import keep_assembly_identity
            saved = save_in_place(model)
            if not saved.get('ok'):
                return {**report, 'action': 'failed', 'reason': 'not saved', 'errors': saved.get('errors')}
            if report['kind'] == 'assembly':
                keep_assembly_identity(automation, model, path)
        report['action'] = 'rebuilt'
        return report
    finally:
        if not was_open:
            automation.close_document(document_path=path)


class ReferenceRebuildOperations:
    """rebuild_references (expert tool)."""

    def rebuild_references(self, document_path, directory=None, dry_run=False):
        try:
            if not isinstance(document_path, str) or not Path(document_path).is_absolute() or \
                    not Path(document_path).is_file():
                raise ProgramError('INVALID_PATH', 'document_path is the absolute path of the changed document',
                                   argument='document_path')
            folder = Path(directory) if directory is not None else Path(document_path).parent
            if not folder.is_absolute() or not folder.is_dir():
                raise ProgramError('INVALID_PATH', 'directory is an absolute existing folder', argument='directory')
            if not self.is_connected:
                connected = self.connect()
                if not connected.get('success'):
                    return connected
            files, left_out = candidates(folder, document_path)
            uses, unread = {}, []
            for path in files:
                found = dependencies(self.app, path)
                if found is None:
                    unread.append(path)
                elif any(_key(name) == _key(document_path) for name in found):
                    uses[path] = found
            order = in_order(uses)
            data = {'document': document_path, 'searched_files': len(files), 'references': len(order),
                    **({'files_left_out': left_out} if left_out else {}), **({'unread': unread[:20]} if unread else {})}
            if dry_run:
                return self._result(True, f'{len(order)} document(s) use it; nothing was changed',
                                    data={**data, 'documents': order})
            reports, record = [], getattr(getattr(self, '_runtime', None), 'record_progress', None)
            from .cancellation import check as stop_here
            for index, path in enumerate(order):
                stop_here('the next document')
                if record is not None:
                    record('rebuild_references', completed=index, total=len(order), document=os.path.basename(path))
                reports.append(_rebuild_one(self, path))
            failed = [item for item in reports if item['action'] != 'rebuilt' or item.get('rebuild_errors')]
            message = f"{sum(item['action'] == 'rebuilt' for item in reports)} of {len(order)} documents rebuilt"
            if failed:
                message += ', ' + ', '.join(os.path.basename(item['document_path']) for item in failed[:5]) + \
                    ' need a look'
            return self._result(True, message, data={**data, 'documents': reports, 'complete': not failed})
        except ProgramError as exc:
            return self._error(exc.code, str(exc), details=exc.details or None)
