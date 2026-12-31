"""Triangles of the parts around something: documents by their drafts, meshes and boxes; COM-free."""

from __future__ import annotations

from pathlib import Path

import numpy as np

from ..shape_program import ProgramError


def file_of(path, what):
    """The file an argument names: an absolute path that exists."""
    file = Path(str(path))
    if not file.is_absolute() or not file.is_file():
        raise ProgramError('INVALID_PATH', f'{what}: an absolute path of a file that exists, not {path!r}')
    return file


def placed_components(path):
    """[(name, path, ArrayData)] of an assembly as its record says they stand."""
    from .assembly_program import read_assembly_record
    from .subassembly_draft import kept_record
    record = read_assembly_record(str(path)) or kept_record(str(path))
    if record is None:
        raise ProgramError('PROGRAM_REQUIRED', f'{Path(path).name} has no record of an assembly program: give its parts '
                           'one by one with at and rotate', document=str(path))
    placed = record.get('placed') or {}
    return [(item['name'], item.get('path') or '', placed.get(item['name']) or item['matrix'])
            for item in (record.get('program') or {}).get('components') or []]


def scene_meshes(items, argument):
    """({name: triangles in mm}, names of those without a mesh) of a list of {document_path | mesh_path | box, at,
    rotate, exclude, name}: parts and assemblies by the drafts of their programs, component by component."""
    from .assembly_program import component_draft
    from .assembly_transforms import matrix16
    from .motion_rules import affine
    from ..mesh_gap import solid_triangles
    meshes, missing = {}, []

    def add(name, triangles, array=None):
        triangles = np.asarray(triangles, float).reshape(-1, 3, 3)
        if array is not None:
            turn = np.asarray(affine(array), float)
            triangles = triangles @ turn[:, :3].T + turn[:, 3]
        label, number = name, 2
        while label in meshes:
            label, number = f'{name} ({number})', number + 1
        meshes[label] = triangles

    for index, item in enumerate(items or [], start=1):
        what = f'{argument}[{index}]'
        if not isinstance(item, dict) or sum(key in item for key in ('document_path', 'mesh_path', 'box')) != 1:
            raise ProgramError('INVALID_ARGUMENT', f'{what} is an object with one of document_path, mesh_path and box',
                               argument=argument)
        array = matrix16(item.get('at') or (0, 0, 0), item.get('rotate')) if item.get('at') or item.get('rotate') else None
        if 'box' in item:
            from manifold3d import Manifold
            box = np.asarray(item['box'], float)
            if box.shape != (6,) or not (box[3:] > box[:3]).all():
                raise ProgramError('INVALID_ARGUMENT', f'{what}.box is [x0, y0, z0, x1, y1, z1] in mm', argument=argument)
            solid = Manifold.cube((box[3:] - box[:3]).tolist()).translate(box[:3].tolist())
            add(item.get('name') or f'box {index}', solid_triangles(solid), array)
            continue
        file = file_of(item.get('document_path') or item.get('mesh_path'), what)
        name = item.get('name') or file.stem
        if 'mesh_path' in item:
            from .mesh_import import load_triangles
            add(name, load_triangles(file, item.get('units') or 'mm'), array)
        elif file.suffix.lower() == '.sldasm':
            left_out = {str(value).casefold() for value in item.get('exclude') or ()}
            for component, path, standing in placed_components(file):
                if component.casefold() in left_out:
                    continue
                drafted = component_draft(path)
                if drafted is None or drafted.get('solid') is None:
                    if drafted is None or drafted.get('box') is not None:
                        missing.append(component)
                    continue
                triangles = solid_triangles(drafted['solid'])
                turn = np.asarray(affine(standing), float)
                add(component, triangles @ turn[:, :3].T + turn[:, 3], array)
        else:
            drafted = component_draft(str(file))
            if drafted is None or drafted.get('solid') is None:
                missing.append(name)
                continue
            add(name, solid_triangles(drafted['solid']), array)
    return meshes, missing
