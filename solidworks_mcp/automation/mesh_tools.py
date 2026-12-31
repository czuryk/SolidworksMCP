"""The tool mesh_geometry: the arguments of a call for mesh_numbers; COM-free."""

from __future__ import annotations

import hashlib
import json

import numpy as np

from ..shape_program import ProgramError
from .scene_meshes import file_of, scene_meshes


def _stamp(meshes):
    """A key of what a call reads, so the next call on the same meshes finds the faces again: the triangles themselves
    (the file of an assembly stays as it is while a part of it changes)."""
    return tuple((name, len(triangles), hashlib.blake2b(np.ascontiguousarray(triangles), digest_size=16).hexdigest())
                 for name, triangles in meshes.items())


def mesh_geometry(mode, reference_mesh=None, transform=None, documents=None, zone=None, **asked):
    from ..mesh_numbers import mesh_geometry
    from ..reference_probe import _zone, load_meshes
    if (reference_mesh is None) == (documents is None):
        raise ProgramError('INVALID_ARGUMENT', 'give reference_mesh (with transform), or documents [{mesh_path | '
                           'document_path, at, rotate}]', argument='reference_mesh')
    missing = []
    if reference_mesh is not None:
        file = file_of(reference_mesh, 'reference_mesh')
        (_, triangles, _), = load_meshes(str(file), transform, None)
        meshes = {file.stem: triangles}
    else:
        meshes, missing = scene_meshes(documents, 'documents')
    box = _zone(zone)
    key = (_stamp(meshes), json.dumps(zone), asked.get('tolerance_mm'))
    data, message = mesh_geometry(mode, meshes, zone=box, key=key, **asked)
    if missing:
        data['without_mesh'] = missing
    return data, message
