"""Tessellation of native solid bodies as plain triangles in mm."""

from __future__ import annotations

import numpy as np

from ..shape_program import ProgramError
from .com_utils import com_get, typed

MESH_CACHE_SIZE = 2      # Tessellated states kept per MCP process (a few MB each).


def body_mesh(body):
    """Triangles of one body with their B-rep vertex normals and source face.

    Returns {'triangles': (N, 3, 3) mm, wound counter-clockwise seen from outside,
    'normals': (N, 3, 3) unit outward surface normals at the vertices, 'faces': (N,) index
    of the B-rep face in GetFaces order}. Reads the display tessellation face by face: two
    COM calls per face. The stored vertex normals decide the winding, so volumes and inward
    rays are reliable whatever sense the face has, and they give the true surface normal
    anywhere on a triangle (a facet normal near a sharp edge can be far from it).
    """
    pieces, normals, owners = [], [], []
    for index, face in enumerate(com_get(body, 'GetFaces') or []):
        face = typed(face, 'IFace2')
        points = np.asarray(face.GetTessTriangles(True) or (), dtype=float).reshape(-1, 3, 3)
        if not len(points):
            continue
        vertex = np.asarray(face.GetTessNorms() or (), dtype=float).reshape(-1, 3, 3)
        wound = np.cross(points[:, 1] - points[:, 0], points[:, 2] - points[:, 0])
        if vertex.shape == points.shape:
            flipped = np.einsum('ij,ij->i', wound, vertex.sum(axis=1)) < 0
            points[flipped] = points[flipped][:, ::-1]
            vertex[flipped] = vertex[flipped][:, ::-1]
        else:
            # No vertex normals: the facet normal stands for the surface normal.
            vertex = np.repeat(wound[:, None, :], 3, axis=1)
        length = np.linalg.norm(vertex, axis=2, keepdims=True)
        vertex = np.divide(vertex, length, out=np.zeros_like(vertex), where=length > 1e-12)
        pieces.append(points)
        normals.append(vertex)
        owners.append(np.full(len(points), index, dtype=np.int32))
    if not pieces:
        raise ProgramError('MESH_EMPTY', 'The body has no tessellation: ' + str(com_get(body, 'Name')))
    return {'triangles': np.vstack(pieces) * 1000., 'normals': np.vstack(normals),
            'faces': np.concatenate(owners)}


def body_triangles(body):
    """(N, 3, 3) triangles of one body in mm, wound counter-clockwise seen from outside."""
    return body_mesh(body)['triangles']


def document_meshes(automation, doc, names=None, detail=False, cache_key=None):
    """{body name: triangles} of the solid bodies of a part; names limits the set.

    detail=True gives {body name: body_mesh(...)} with vertex normals and face indices.
    cache_key (document, revision, update stamp) reuses the tessellation of the same native
    state: the silhouette of three views, printability and a mesh comparison read it once.
    """
    cache = getattr(automation, '_mesh_cache', None)
    if not isinstance(cache, dict):
        cache = automation._mesh_cache = {}
    stored = cache.get(cache_key) if cache_key is not None else None
    meshes = dict(stored or {})
    for body in automation._get_solid_bodies(doc):
        name = str(com_get(body, 'Name'))
        if (names is None or name in names) and name not in meshes:
            meshes[name] = body_mesh(body)
    if cache_key is not None:
        cache.pop(cache_key, None)
        cache[cache_key] = meshes
        while len(cache) > MESH_CACHE_SIZE:
            del cache[next(iter(cache))]
    result = {name: (mesh if detail else mesh['triangles']) for name, mesh in meshes.items()
              if names is None or name in names}
    if not result:
        raise ProgramError('MESH_EMPTY', 'The part has no solid body to tessellate')
    return result


def mesh_cache_key(doc, revision):
    """Identity of the tessellated state: document, revision and native update stamp."""
    from .shape_observation import geometry_state
    state = geometry_state(doc)
    return (state['path'].lower(), revision, state['configuration'], state['update_stamp'])
