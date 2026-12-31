"""create with replace=true over an assembly made by a program: the old one goes into its history with the part files
the new program rebuilds, and mode="revert" brings all of it back. A create that fails puts everything back itself.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from ..shape_program import ProgramError
from .documents import close_name


def _close_old(automation, path):
    """Close the open assembly to replace; whether it was open. Unsaved changes of its own stop it, and so does a
    document that keeps it loaded."""
    from .held_replacement import holders_of
    doc = automation.open_document_at(str(path))
    if doc is None:
        return False
    from .document_refresh import refuse_unsaved
    refuse_unsaved(automation, doc, path, 'The assembly to replace is open with unsaved changes, save or close it first '
                                          '(replace keeps the saved file for revert)')
    automation.app.CloseDoc(close_name(doc))
    if automation.open_document_at(str(path)) is not None:
        raise ProgramError('REPLACE_REFUSED', 'Another open document holds the assembly: close it, then create again',
                           output_path=str(path), held_by=holders_of(automation, path))
    return True


def _put_back(automation, path, entry, was_open):
    """The old assembly and its parts again where they were; its history entry goes. True when the file is back."""
    from .assembly_parts import drop_entry_parts, read_manifest, restore_parts
    from .assembly_program import sidecar
    try:
        shutil.copyfile(entry, path)
        if entry.with_suffix('.shape.json').is_file():
            shutil.copyfile(entry.with_suffix('.shape.json'), sidecar(path))
        restore_parts(automation, read_manifest(entry))
        for stale in (entry, entry.with_suffix('.shape.json')):
            stale.unlink(missing_ok=True)
        drop_entry_parts(entry)
        if was_open:
            automation.open_document(str(path))
        return Path(path).is_file()
    except (OSError, ProgramError):
        return False


def replace_assembly(automation, code, program, output_path, started, clock, budget_sec=None):
    from .assembly_build import _create_assembly, begins
    from .assembly_parts import refuse_conflicts, update_parts
    from .assembly_program import keep_history, part_actions, read_assembly_record, sidecar
    from .same_name import going_with, program_files, refuse_taken
    record = read_assembly_record(output_path)
    if record is None:
        raise ProgramError('REPLACE_REFUSED', 'replace=true rebuilds only an assembly a program made (a .SLDASM with '
                           'its .shape.json): this path holds something else; choose a new output_path',
                           output_path=str(output_path))
    actions = part_actions(program, record['program'], 'edit') if program.get('parts') else []
    refuse_conflicts(actions)
    files, old = program_files(program), automation.open_document_at(str(output_path))
    if old is not None:
        # The files the old assembly holds go with it, those of another folder it shows by mistake too.
        refuse_taken(automation, files, 'the new assembly', reopened=True, leaving=going_with(old))
    was_open = _close_old(automation, output_path)
    try:
        # Now without the old one: another open assembly may hold a file of the same name as well.
        refuse_taken(automation, files, 'the new assembly')
    except ProgramError:
        if was_open:
            automation.open_document(str(output_path))
        raise
    begins(automation, 'create')
    entry = keep_history(output_path)
    clock.lap('history')
    try:
        # A failure in the parts puts them back and drops the entry by itself; the assembly file was not touched yet.
        _, parts = update_parts(automation, program, actions, output_path, None, entry) if actions else (None, [])
    except BaseException:
        if was_open:
            automation.open_document(str(output_path))
        raise
    if parts:
        clock.lap('parts')
    try:
        for old in (Path(output_path), sidecar(output_path)):
            old.unlink(missing_ok=True)
        answer = _create_assembly(automation, code, program, output_path, started, clock, parts, budget_sec=budget_sec)
    except BaseException as exc:
        back = _put_back(automation, output_path, entry, was_open)
        if isinstance(exc, ProgramError):
            exc.details['replaced'] = {'history': str(entry), 'put_back': back}
        raise
    return {**answer, 'replaced': {'history': str(entry), 'closed': was_open}}
