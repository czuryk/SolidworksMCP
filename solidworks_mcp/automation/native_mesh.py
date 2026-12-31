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
    from .com_lists import body_faces
    pieces, normals, owners = [], [], []
    for index, face in enumerate(body_faces(body, ('GetTessTriangles', 'GetTessNorms'), typed)):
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


def visible(body):
    """Whether a solid body is shown (a body without the property counts as shown)."""
    try:
        return bool(com_get(body, 'Visible', default=True))
    except Exception:
        return True


def hidden_solid_names(automation, doc):
    """Names of the hidden solid bodies of a part: what comparisons, sections and silhouettes leave out."""
    return sorted(str(com_get(body, 'Name')) for body in automation._get_solid_bodies(doc) or [] if not visible(body))


def document_meshes(automation, doc, names=None, detail=False, cache_key=None):
    """{body name: triangles} of the solid bodies of a part; names limits the set.

    Without names only the visible bodies count, as for native rays and views: a hidden helper or old body is not
    part of what a comparison, section or silhouette measures (6.44.0rc1 through MCP: compare_mesh reported a
    cluster 35 mm deep and 12 extra creases on a hidden body, section_reference cut it). A body named in names
    counts even when hidden.
    detail=True gives {body name: body_mesh(...)} with vertex normals and face indices.
    cache_key (document, revision, update stamp) reuses the tessellation of the same native
    state: the silhouette of three views, printability and a mesh comparison read it once.
    """
    cache = getattr(automation, '_mesh_cache', None)
    if not isinstance(cache, dict):
        cache = automation._mesh_cache = {}
    stored = cache.get(cache_key) if cache_key is not None else None
    meshes = dict(stored or {})
    wanted = []
    for body in automation._get_solid_bodies(doc) or []:
        name = str(com_get(body, 'Name'))
        if names is not None:
            if name not in names:
                continue
        elif not visible(body):
            continue
        wanted.append(name)
        if name not in meshes:
            meshes[name] = body_mesh(body)
    if cache_key is not None:
        cache.pop(cache_key, None)
        cache[cache_key] = meshes
        while len(cache) > MESH_CACHE_SIZE:
            del cache[next(iter(cache))]
    result = {name: (meshes[name] if detail else meshes[name]['triangles']) for name in wanted}
    if not result:
        if names is None and automation._get_solid_bodies(doc):
            raise ProgramError('MESH_EMPTY', 'Every solid body of the part is hidden: show them, or name the bodies '
                                             'to measure (bodies=[...])',
                               hidden_bodies=hidden_solid_names(automation, doc)[:32])
        raise ProgramError('MESH_EMPTY', 'The part has no solid body to tessellate')
    return result


def assembly_meshes(automation, doc, detail=False):
    """{label: triangles} (detail: body_mesh dicts) of the bodies of the visible components of an assembly, in its
    coordinates (compare_mesh and compare_reference answered PART_REQUIRED,
    and an agent compared 49 bodies of five parts with one reference by a script of its own). Labels are
    '<component>:<body>' ('sub-1/part-1:Body' inside a subassembly); a component imported as graphics with a mesh
    (H-08) counts by that mesh under its own name."""
    from .assembly_reading import components as tree_components, transform_array
    from .build_assembly import _name, find_component, labelled_copies, unmeasured_components
    from .mesh_pairs import part_triangles, placed
    meshes = {}
    items = tree_components(automation, doc)
    shown = []
    for item in items:
        try:
            if int(com_get(item, 'Visible', default=1)) == 0:
                continue
        except Exception:
            pass
        shown.append(item)
        for label, copy in labelled_copies(item):
            key = label if ':' in label else f'{_name(item)}:{label}'
            mesh = body_mesh(copy)
            meshes[key] = mesh if detail else mesh['triangles']
    for entry in unmeasured_components(automation, doc, items=shown):
        if not entry.get('mesh'):
            continue
        component = find_component(doc, entry['component'])
        triangles = part_triangles(entry['mesh']) if component is not None else None
        if triangles is None or not len(triangles):
            continue
        triangles = placed(triangles, transform_array(component))
        if detail:
            normal = np.cross(triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0])
            length = np.linalg.norm(normal, axis=1, keepdims=True)
            normal = np.divide(normal, length, out=np.zeros_like(normal), where=length > 1e-12)
            meshes[entry['component']] = {'triangles': triangles, 'normals': np.repeat(normal[:, None, :], 3, axis=1),
                                          'faces': np.zeros(len(triangles), dtype=np.int32)}
        else:
            meshes[entry['component']] = triangles
    if not meshes:
        raise ProgramError('MESH_EMPTY', 'The assembly has no visible component with a solid body or a mesh')
    return meshes


def documents_meshes(automation, paths, detail=False):
    """({'<part file>:<body>': triangles}, {path: revision}) of the visible bodies of several parts in one coordinate
    system (R-07: documents=[...]); each part is opened or activated in turn (the server gives the active document
    back after a read-only call)."""
    from pathlib import Path
    from .com_utils import read_scope
    from .shape_observation import activate_target, canonical_path, document_revision
    from .shape_parametric import read_record
    if not isinstance(paths, list) or not 1 <= len(paths) <= 32 or not all(
            isinstance(path, str) and Path(path).is_absolute() for path in paths):
        raise ProgramError('INVALID_ARGUMENT', 'documents is a list of 1-32 absolute part paths')
    stems = [Path(path).stem.lower() for path in paths]
    if len(set(stems)) != len(stems):
        raise ProgramError('INVALID_ARGUMENT', 'documents name two parts of the same file name: the bodies are labelled '
                           '<file name>:<body>')
    meshes, revisions = {}, {}
    for path in paths:
        activate_target(automation, path)
        doc, error = automation.get_active_doc()
        if error or canonical_path(automation._get_doc_path(doc)) != canonical_path(path):
            raise ProgramError('DOCUMENT_MISMATCH', f'{path} could not be activated', document=path)
        with read_scope(automation):
            if int(com_get(doc, 'GetType', default=0) or 0) != 1:
                raise ProgramError('PART_REQUIRED', f'{path} is not a part: documents lists parts (an assembly is '
                                   'compared by its own document_path)', document=path)
            revisions[path] = document_revision(doc, read_record(doc))
            for name, mesh in document_meshes(automation, doc, detail=detail).items():
                meshes[f'{Path(path).stem}:{name}'] = mesh
    if not meshes:
        raise ProgramError('MESH_EMPTY', 'The documents have no visible solid body')
    return meshes, revisions


def mesh_cache_key(doc, revision):
    """Identity of the tessellated state: document, revision and native update stamp."""
    from .shape_observation import geometry_state
    state = geometry_state(doc)
    return (state['path'].lower(), revision, state['configuration'], state['update_stamp'])
