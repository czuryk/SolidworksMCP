"""inspect_model(checks=...): the checks of an assembly program run on an open assembly without an edit.

A question ("does the lid still go in", "does a screwdriver reach this screw") is not a part of the assembly, and it had
to be written into the program, edited in and taken out again. The text holds the statements an assembly program has, on
the components, joints, poses and mates of the record (their names are variables; their SolidWorks names are taken as
well); an assembly without a program offers its components under their SolidWorks names through component('wheel-1'), and
joints and poses are declared in the text itself.
"""

from __future__ import annotations

import re

from ..shape_program import ProgramError

EXAMPLE = "checks=\"asm.check.insertion('lid-1', direction=(0, -1, 0), distance=40)\""


def _tree_components(automation, doc):
    """The records of the components of an assembly without a program, under their SolidWorks names."""
    from .assembly_reading import components, transform_array
    from .assembly_transforms import placement
    from .com_utils import com_get
    found = {}
    for item in components(automation, doc):
        name = str(com_get(item, 'Name2', default='') or '')
        matrix = [float(v) for v in transform_array(item)]
        place = placement(matrix)
        found[name] = {'name': name, 'path': str(com_get(item, 'GetPathName', default='') or ''), 'matrix': matrix,
                       'at': place['at'], 'rotate': place['rotate'], 'fixed': bool(com_get(item, 'IsFixed', default=False))}
    return found


def program_for(text, record, components):
    """(program, names) of the checks in text: record is the program record of the assembly or None, components the ones
    of the tree (used without a record)."""
    from .assembly_program import AssemblyProgram, Ref, run_restricted
    if not isinstance(text, str) or not text.strip():
        raise ProgramError('INVALID_ARGUMENT', f'checks is the text of asm.check statements: {EXAMPLE}', argument='checks')
    recorded = (record or {}).get('program') or {}
    asm = AssemblyProgram(recorded.get('name') or 'checks')
    asm.components = {item['name']: item for item in recorded.get('components') or []} or dict(components)
    asm.joints = {item['name']: item for item in recorded.get('joints') or []}
    asm.poses = dict(recorded.get('poses') or {})
    asm.mates = list(recorded.get('mates') or [])
    names = dict((record or {}).get('names') or {name: name for name in components})
    asm._native = {native: name for name, native in names.items()}
    before = {'components': set(asm.components), 'mates': len(asm.mates)}

    def component(name):
        name = asm._own_name(name)
        if name not in asm.components:
            raise ProgramError('UNKNOWN_COMPONENT', f'No component named {name!r}', component=str(name),
                               known=sorted(asm.components)[:64])
        return Ref(name, asm.components[name].get('path'), True)
    variables = {name: component(name) for name in asm.components if re.fullmatch(r'[A-Za-z][A-Za-z0-9_]*', name)}
    try:
        run_restricted(text, {**variables, 'asm': asm, 'check': asm.check, 'component': component})
    except ProgramError as exc:
        exc.fix = 'code'            # the text is what has to change, as in a program
        raise
    if set(asm.components) != before['components'] or len(asm.mates) != before['mates']:
        raise ProgramError('INVALID_ARGUMENT', 'checks places no components and makes no mates: use asm.check, asm.joint and '
                           'asm.pose, and change the assembly with execute_model_code', argument='checks')
    if not asm.checks:
        raise ProgramError('INVALID_ARGUMENT', f'checks asks for nothing: write asm.check statements, {EXAMPLE}',
                           argument='checks')
    program = {**{key: value for key, value in recorded.items() if key in ('schema', 'name', 'master', 'parts')},
               'name': asm.name, 'components': list(asm.components.values()), 'checks': asm.checks,
               **({'mates': asm.mates} if asm.mates else {}), **({'joints': list(asm.joints.values())} if asm.joints else {}),
               **({'poses': asm.poses} if asm.poses else {})}
    return program, names


def run_checks(automation, doc, document_path, text, budget_sec=None):
    """{'checks': [...], 'checks_passed': bool} of the text on the open assembly."""
    from .assembly_program import native_checks, read_assembly_record
    record = read_assembly_record(document_path)
    components = {} if record else _tree_components(automation, doc)
    program, names = program_for(text, record, components)
    there = _native_names(automation, doc)
    gone = [name for name, native in names.items() if native not in there]
    if gone:
        raise ProgramError('ASSEMBLY_DRIFT', 'Components of the record are gone from the assembly: ' + ', '.join(gone[:8]),
                           missing=gone[:32])
    found = native_checks(automation, doc, program, names, budget_sec=budget_sec, previous=record, state={})
    return {'checks': found, 'checks_passed': all(item.get('passed') is True for item in found)}


def _native_names(automation, doc):
    from .assembly_reading import components
    from .com_utils import com_get
    return {str(com_get(item, 'Name2', default='') or '') for item in components(automation, doc)}
