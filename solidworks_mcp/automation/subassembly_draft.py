"""The draft of a subassembly without a program, and the folder an assembly program is analyzed in without output_path.

A bought unit (unit.SLDASM) has no assembly program, so analyze measured nothing to it although the parts inside it
are known. create and edit read it anyway: they keep where its parts stand, by the file of the subassembly, beside the
tessellations of parts without a program (assembly_program.part_mesh_cache), and the next analyze draws it from there.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path

from ..shape_program import ProgramError

logger = logging.getLogger(__name__)
PARENTS = 3                     # folders above the program that are tried as the folder of the assembly


def placements_file(path):
    """The .json that keeps the placements of the parts of a subassembly."""
    from .assembly_program import part_mesh_cache
    return part_mesh_cache(path)[1]


def kept_record(path):
    """{'program': {'components': [{name, path, matrix}]}, 'kept': True} of a subassembly while its file is the one its
    placements were read from, as an assembly record; None without."""
    try:
        stat, known = Path(path).stat(), json.loads(placements_file(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if (known.get('size'), known.get('mtime_ns')) != (stat.st_size, stat.st_mtime_ns) or not known.get('components'):
        return None
    return {'program': {'components': known['components']}, 'kept': True}


def inside(items):
    """{subassembly path: [{name, path, matrix}]} of the subassemblies without a program among items, [(component name,
    path, matrix in the assembly)] of a whole tree; the matrix of a part is the one in its own subassembly."""
    from .motion_rules import compose
    from .pose_checks import inverse
    found = {}
    for name, path, matrix in items:
        if not path.lower().endswith('.sldasm') or path in found or Path(path).with_suffix('.shape.json').is_file():
            continue
        back = inverse(matrix)
        found[path] = [{'name': child.rsplit('/', 1)[-1], 'path': file, 'matrix': [float(v) for v in compose(back, own)]}
                       for child, file, own in items if child.rsplit('/', 1)[0] == name and '/' in child]
    return found


def keep_subassemblies(automation, doc, limit=2000):
    """Keep the placements inside every subassembly of the open assembly that has no program. Never fails the build."""
    from .assembly_reading import components, transform_array
    from .com_utils import com_get
    try:
        items = []
        for item in components(automation, doc, recursive=True)[:limit]:
            path = str(com_get(item, 'GetPathName', default='') or '')
            if not path or bool(com_get(item, 'IsSuppressed', default=False)):
                continue
            items.append((str(com_get(item, 'Name2')), path, transform_array(item)))
        for path, inner in inside(items).items():
            if not inner:
                continue
            target, stat = placements_file(path), Path(path).stat()
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps({'path': path, 'size': stat.st_size, 'mtime_ns': stat.st_mtime_ns,
                                          'components': inner}), encoding='utf-8')
    except Exception as exc:
        logger.warning('The placements inside a subassembly were not kept: %s: %s', type(exc).__name__, exc)


def folders_to_try(code_path):
    """The folder of the program file and the ones above it."""
    folder = Path(code_path).parent
    return [str(place) for place in [folder, *list(folder.parents)[:PARENTS]]]


def compiled_in(compiled, code_path):
    """(program, folder) of an assembly program analyzed without output_path: compiled(folder) runs and resolves it. Its
    relative files are looked for beside the program file and in the folders above it; when none holds them all, the
    refusal carries the call that works."""
    try:
        return compiled(None), None
    except ProgramError as exc:
        if exc.code != 'INVALID_PATH':
            raise
        problem = exc
    tried = folders_to_try(code_path) if code_path else []
    for folder in tried:
        try:
            return compiled(folder), folder
        except ProgramError as exc:
            if exc.code not in ('INVALID_PATH', 'COMPONENT_FILE_NOT_FOUND', 'CODE_FILE_NOT_FOUND'):
                raise
    base = tried[0] if tried else r'C:\folder of the assembly'
    raise ProgramError('INVALID_PATH', f'{problem}. Pass output_path: analyze writes nothing there, it only says which '
                       'folder the files are relative to', suggested_output_path=os.path.join(base, 'Assembly.SLDASM'),
                       **({'folders_tried': tried} if tried else {}))
