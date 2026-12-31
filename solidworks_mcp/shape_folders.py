"""Feature tree folders declared by a shape program (model.folder, 6.46.0rc66): pure planning, no COM.

A program says which components go into which folder of the FeatureManager tree:

- model.folder('Body') puts every component made after that line into the folder Body, until the next model.folder;
  model.folder(None) ends it;
- model.folder('Wheels/Front') is the subfolder Front of Wheels;
- model.folder('Lamps', [lamp_l, lamp_r]) puts the listed components into Lamps wherever they were made.

A component the program does not place follows the components that use it when all of them are in one folder (the
plane and the outlines of a listed extrude). The tree keeps the program order, so the components of one folder that do
not follow one another in the program make several folders, its pieces: Name, Name (2), ... (FOLDER_SPLIT).

Folders change no geometry: they are not part of the program hash, an edit that only changes them rebuilds nothing.
Measured on SW2026 SP2.1: a folder around features that follow one
another moves nothing; deleting a folder keeps its features; a folder made around features inside a folder nests;
a folder made around another folder and the features after it holds both.
"""

from __future__ import annotations

import dataclasses
import re

from .shape_program import ProgramError

MAX_DEPTH = 6
MAX_NAME = 64
SEPARATOR = '/'
# Names of the tree that are not ours to take (compared in lower case).
RESERVED = frozenset(name.lower() for name in (
    'Annotations', 'Comments', 'Design Binder', 'Equations', 'Favorites', 'History', 'Lights, Cameras and Scene',
    'Markups', 'Material', 'Origin', 'Front Plane', 'Top Plane', 'Right Plane',
    'Selection Sets', 'Sensors', 'Solid Bodies', 'Surface Bodies', 'Tables', 'ShapeParameters'))
PIECE = re.compile(r'^(?P<folder>.+) \((?P<index>\d+)\)$')
END_TAG_NAME = re.compile(r'___EndTag___\d*$')      # as automation.feature_folders.END_TAG_NAME (this module is COM-free)
BAD_CHARACTERS = re.compile(r'[/\\@"<>|:*?\x00-\x1f]')


def parse_path(path):
    """('Wheels', 'Front') from 'Wheels/Front' (or a list of names); None from None. INVALID_FOLDER otherwise."""
    if path is None:
        return None
    if isinstance(path, str):
        parts = path.split(SEPARATOR)
    elif isinstance(path, (list, tuple)) and all(isinstance(item, str) for item in path):
        parts = list(path)
    else:
        raise ProgramError('INVALID_FOLDER', "model.folder takes a folder name such as 'Body' or a path such as "
                           "'Wheels/Front', or None to end the folder")
    names = tuple(part.strip() for part in parts)
    if not names or len(names) > MAX_DEPTH:
        raise ProgramError('INVALID_FOLDER', f'A folder path has 1 to {MAX_DEPTH} levels: ' + str(path))
    for name in names:
        if not name or len(name) > MAX_NAME:
            raise ProgramError('INVALID_FOLDER', f'A folder name has 1 to {MAX_NAME} characters: {path!r}')
        if BAD_CHARACTERS.search(name):
            raise ProgramError('INVALID_FOLDER', 'A folder name has no / \\ @ " < > | : * ? or control characters: '
                               + repr(name))
        if PIECE.match(name) or END_TAG_NAME.search(name):
            raise ProgramError('INVALID_FOLDER', f'{name!r} looks like a piece of a split folder (Name (2)) or an '
                               'end tag: choose another name')
    return names


def references(value, names, found=None):
    """The component names in names that a stored geometry value refers to (strings in dicts, lists, tuples and
    dataclasses; expressions hold parameters, never components, and are skipped)."""
    found = set() if found is None else found
    if isinstance(value, str):
        if value in names:
            found.add(value)
    elif isinstance(value, dict):
        for item in value.values():
            references(item, names, found)
    elif isinstance(value, (list, tuple)):
        for item in value:
            references(item, names, found)
    elif dataclasses.is_dataclass(value) and not isinstance(value, type):
        for field in dataclasses.fields(value):
            references(getattr(value, field.name), names, found)
    return found


def plan_folders(nodes, placed, listed, lines=None):
    """The 'folders' entry of a compiled program, or None without folders.

    nodes: the program nodes in program order ({'id', 'geometry'}); placed: {component: path} of the components made
    inside a model.folder(name) section; listed: [(path, [components], line)] of model.folder(name, components);
    lines: {folder name: program line of the model.folder that named it first}, for the errors.
    Answers {'components': {component: [folder, subfolder, ...]}, 'pieces': [{name, folder, parent, components}]}.
    """
    order = [node['id'] for node in nodes]
    known = set(order)
    paths = {name: tuple(path) for name, path in placed.items() if path}
    explicit = {}
    for path, components, line in listed:
        for name in components:
            if name not in known:
                raise ProgramError('UNKNOWN_COMPONENT', f'model.folder names no component: {name}',
                                   components=[name], **({'line': line} if line else {}))
            if name in explicit and explicit[name] != path:
                raise ProgramError('FOLDER_CONFLICT', f'{name} is listed in two folders: '
                                   f'{SEPARATOR.join(explicit[name])} and {SEPARATOR.join(path)}', component=name,
                                   **({'line': line} if line else {}))
            explicit[name] = tuple(path)
    paths.update(explicit)
    if not paths:
        return None
    inherit_inputs(nodes, paths)
    check_names(paths, known, lines or {})
    pieces, _ = materialize(order, paths)
    return {'components': {name: list(paths[name]) for name in order if name in paths}, 'pieces': pieces}


def inherit_inputs(nodes, paths):
    """A component without a folder takes the folder of the components that use it, when they all share one (the
    plane and outlines of an extrude listed in a folder). Changes paths in place."""
    known = {node['id'] for node in nodes}
    users = {name: set() for name in known}
    for node in nodes:
        for name in references(node.get('geometry'), known - {node['id']}):
            users[name].add(node['id'])
    changed = True
    while changed:
        changed = False
        for node in reversed(nodes):
            name = node['id']
            if name in paths or not users[name]:
                continue
            found = {paths.get(user) for user in users[name]}
            if len(found) == 1 and None not in found:
                paths[name] = found.pop()
                changed = True
    return paths


def check_names(paths, components, lines=None):
    """Folder names are unique in a part (a name under two parents is two features of one name) and are not the name
    of a component or of a tree item of SolidWorks."""
    parents = {}
    lowered = {name.lower(): name for name in components}
    lines = lines or {}
    for path in sorted(set(paths.values())):
        for depth, name in enumerate(path):
            parent = path[:depth]
            where = {'folder': name, **({'line': lines[name]} if lines.get(name) else {})}
            if name in parents and parents[name] != parent:
                raise ProgramError('FOLDER_NAME_TAKEN', f'The folder name {name!r} is used under two parents: '
                                   f"{SEPARATOR.join(parents[name]) or 'the top level'} and "
                                   f"{SEPARATOR.join(parent) or 'the top level'}; a part holds one feature of a name",
                                   **where)
            parents[name] = parent
            if name.lower() in lowered:
                raise ProgramError('FOLDER_NAME_TAKEN', f'The folder {name!r} has the name of the component '
                                   f'{lowered[name.lower()]}: folders and features share one name space',
                                   component=lowered[name.lower()], **where)
            if name.lower() in RESERVED:
                raise ProgramError('FOLDER_NAME_TAKEN', f'{name!r} is a name of the SolidWorks tree', **where)


def materialize(order, paths):
    """The folders of the tree in program order: ([{name, folder, parent, components}], {component: [piece, ...]}).

    A folder opened again after another folder or a component without one gets the next piece name: Name (2), ...
    components lists the components directly in a piece; parent is the piece it lies in (None at the top level).
    """
    pieces, index, counts, stack, piece_of = [], {}, {}, [], {}
    for name in order:
        path = tuple(paths.get(name) or ())
        depth = 0
        while depth < len(stack) and depth < len(path) and stack[depth][0] == path[depth]:
            depth += 1
        del stack[depth:]
        for level in range(depth, len(path)):
            folder = path[level]
            counts[folder] = counts.get(folder, 0) + 1
            piece = folder if counts[folder] == 1 else f'{folder} ({counts[folder]})'
            pieces.append({'name': piece, 'folder': folder, 'parent': stack[-1][1] if stack else None,
                           'components': []})
            index[piece] = len(pieces) - 1
            stack.append((folder, piece))
        if stack:
            pieces[index[stack[-1][1]]]['components'].append(name)
            piece_of[name] = [piece for _, piece in stack]
    return pieces, piece_of


def piece_paths(program):
    """{component: (piece, subpiece, ...)} of a compiled program; components outside every folder are left out."""
    folders = (program or {}).get('folders') or {}
    order = [node['id'] for node in (program or {}).get('nodes') or []]
    paths = {name: tuple(path) for name, path in (folders.get('components') or {}).items()}
    return {name: tuple(path) for name, path in materialize(order, paths)[1].items()}


def folder_warnings(program):
    """FOLDER_SPLIT: a folder whose components do not follow one another in the program became several pieces."""
    pieces = ((program or {}).get('folders') or {}).get('pieces') or []
    by_folder = {}
    for piece in pieces:
        by_folder.setdefault(piece['folder'], []).append(piece)
    lines = (program or {}).get('component_lines') or {}
    warnings = []
    children = {}
    for piece in pieces:
        children.setdefault(piece['parent'], []).append(piece['name'])
    by_name = {piece['name']: piece for piece in pieces}

    def first(name):
        # The first component of a piece or of the pieces inside it.
        piece = by_name[name]
        if piece['components']:
            return piece['components'][0]
        for child in children.get(name, []):
            found = first(child)
            if found:
                return found
        return None

    for folder, items in by_folder.items():
        if len(items) < 2:
            continue
        firsts = [name for name in (first(item['name']) for item in items) if name]
        warnings.append({'code': 'FOLDER_SPLIT', 'folder': folder, 'pieces': [item['name'] for item in items],
                         'components': firsts, **({'line': lines[firsts[1]]} if len(firsts) > 1 and firsts[1] in lines
                                                  else {}),
                         'action': 'the tree follows the program: put the components of one folder one after another '
                                   'in the program (other folders and components without one split it), or accept '
                                   'the pieces'})
    return warnings


def order_moves(old_order, new_order):
    """Components both programs have whose place in the program order changed: the ones outside a longest common
    subsequence of the two orders. A component moved in the program is built again at its new place, so the tree
    keeps the program order (in-place edits, 6.46.0rc66)."""
    new_set = set(new_order)
    old = [name for name in old_order if name in new_set]
    old_set = set(old)
    new = [name for name in new_order if name in old_set]
    if old == new:
        return set()
    size = len(old)
    # Longest common subsequence by patience sorting on the positions in old: O(n log n).
    position = {name: index for index, name in enumerate(old)}
    sequence = [position[name] for name in new]
    import bisect
    tails, tails_at, previous = [], [], [None] * len(sequence)
    for index, value in enumerate(sequence):
        place = bisect.bisect_left(tails, value)
        if place:
            previous[index] = tails_at[place - 1]
        if place == len(tails):
            tails.append(value)
            tails_at.append(index)
        else:
            tails[place] = value
            tails_at[place] = index
    keep = set()
    index = tails_at[-1] if tails_at else None
    while index is not None:
        keep.add(new[index])
        index = previous[index]
    assert len(keep) <= size
    return {name for name in new if name not in keep}
