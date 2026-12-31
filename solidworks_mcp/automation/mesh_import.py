"""import_file of a mesh (STL, 3MF, OBJ, PLY).

An agent imported STL files with raw LoadFile4 and SolidWorks showed a "facet normal problem" dialog that held the
session for about 15 minutes; after the normals were cleaned the same import took 2 s. Here the mesh is read and
cleaned first (trimesh: vertices welded, degenerate and duplicate facets dropped, winding made consistent and the
facet normals written from it), written as a binary STL in millimetres and imported silently with the body kind
asked for: a graphics body (the default: fast, a reference for looking and for the mesh checks of assemblies), a
surface body or a solid body (each facet a face: slow, limited to MAX_SOLID_FACETS). A dialog that stays open during
the import is closed and named (neutral_import.DialogWatch); the import options are journaled and restored
(export_options.PreferenceScope).

Probed on SW2026 SP2.1 (18.12.2026, probes p1/p2 of the session): LoadFile4 of a clean STL with
swImportStlVrmlModelType = 0 opened it as a part in 0.7-4.3 s without a window; the graphics body is an IBody2 of
type 7 (swGraphicsBody) that only IPartDoc.GetBodies2(-1) returns, under the features MeshBodyFeatureFolder and
MeshFeatureContainer; IComponent2.GetBodies3 of such a part as a component returns nothing, so the checks of an
assembly measure it by the mesh this module keeps beside the saved part (<part>.mesh.stl, H-08).
"""

from __future__ import annotations

import hashlib
import json
import shutil
import tempfile
import time
import uuid
from pathlib import Path

import numpy as np

from ..shape_program import ProgramError
from .com_utils import com_get, is_rpc_disconnect, typed

MESH_FORMATS = {'.stl': 'stl', '.3mf': '3mf', '.obj': 'obj', '.ply': 'ply'}
BODY_KINDS = {'graphics': 0, 'surface': 1, 'solid': 2}          # swImportStlVrmlModelType_e
UNITS_MM = {'mm': 1., 'cm': 10., 'm': 1000., 'inch': 25.4}
MODEL_TYPE = 'swImportStlVrmlModelType'
IMPORT_UNITS = 'swImportStlVrmlUnits'                           # swLengthUnit_e: 0 = millimetres
MAX_FACETS = 2000000
FAULTY_SOLID = ('the surface of the mesh crosses itself or folds there, and a Boolean with this body fails: repair the mesh '
                "and import it again, or import it with body='graphics' (an assembly measures it by its mesh)")
MAX_SOLID_FACETS = 40000      # a solid body makes a face of every facet: minutes and a heavy part above this
GRAPHICS_BODY = 7


def mesh_sidecar(part_path):
    """The mesh kept beside a part imported from a mesh: <part>.mesh.stl (part coordinates, mm)."""
    return Path(part_path).with_suffix('.mesh.stl')


def mesh_record(part_path):
    return Path(part_path).with_suffix('.mesh.json')


def check_mesh_source(path, body, units):
    """(Path, format) of a mesh file to import, or ProgramError (the arguments before any SolidWorks call)."""
    if not isinstance(path, str) or not path or not Path(path).is_absolute():
        raise ProgramError('INVALID_PATH', 'path is the absolute path of an STL, 3MF, OBJ or PLY file')
    source = Path(path)
    kind = MESH_FORMATS.get(source.suffix.lower())
    if kind is None:
        raise ProgramError('FORMAT_NOT_SUPPORTED', 'a mesh is .stl, .3mf, .obj or .ply', path=path)
    if not source.is_file() or source.stat().st_size == 0:
        raise ProgramError('FILE_NOT_FOUND', 'No such file (or it is empty): ' + path, path=path)
    if body not in BODY_KINDS:
        raise ProgramError('INVALID_ARGUMENT', "body is 'graphics' (default), 'surface' or 'solid'", argument='body')
    if units not in UNITS_MM:
        raise ProgramError('INVALID_ARGUMENT', "units is 'mm' (default), 'cm', 'm' or 'inch'", argument='units')
    return source, kind


def load_triangles(source, units='mm'):
    """(N, 3, 3) triangles in mm of every mesh in the file (the objects of a 3MF or an OBJ placed and joined)."""
    import trimesh
    try:
        loaded = trimesh.load(str(source), force='mesh', process=False)
    except Exception as exc:
        raise ProgramError('MESH_READ_FAILED', f'{source.name} could not be read as a mesh: {exc}'[:300],
                           path=str(source)) from None
    triangles = np.asarray(getattr(loaded, 'triangles', ()), dtype=float).reshape(-1, 3, 3)
    if not len(triangles):
        raise ProgramError('MESH_EMPTY', f'{source.name} holds no facets', path=str(source))
    if len(triangles) > MAX_FACETS:
        raise ProgramError('MESH_TOO_LARGE', f'{source.name} has {len(triangles)} facets; at most {MAX_FACETS}',
                           facets=len(triangles))
    if not np.isfinite(triangles).all():
        raise ProgramError('MESH_INVALID', f'{source.name} has coordinates that are not finite numbers')
    return triangles * UNITS_MM[units]


def clean_triangles(triangles):
    """(clean triangles, report): vertices welded (1e-6 of the size), degenerate and duplicate facets dropped,
    winding made consistent and pointing out (facet_winding). Holes are never filled."""
    import trimesh
    from ..facet_winding import outward
    span = float(np.ptp(triangles.reshape(-1, 3), axis=0).max()) or 1.
    mesh = trimesh.Trimesh(vertices=triangles.reshape(-1, 3), faces=np.arange(len(triangles) * 3).reshape(-1, 3),
                           process=False)
    mesh.merge_vertices(digits_vertex=max(0, int(-np.floor(np.log10(span * 1e-6)))))
    welded = len(triangles) * 3 - len(mesh.vertices)
    degenerate = ~mesh.nondegenerate_faces(height=span * 1e-9)
    if degenerate.any():
        mesh.update_faces(~degenerate)
    unique = mesh.unique_faces()
    duplicates = int(len(mesh.faces) - int(np.count_nonzero(unique)))
    if duplicates:
        mesh.update_faces(unique)
    mesh.remove_unreferenced_vertices()
    consistent = bool(mesh.is_winding_consistent)
    before = mesh.faces.copy()
    mesh.faces = outward(mesh.vertices, mesh.faces)
    flipped = int(np.count_nonzero(np.any(before != mesh.faces, axis=1))) if before.shape == mesh.faces.shape else None
    watertight = bool(mesh.is_watertight)
    report = {'facets_in': int(len(triangles)), 'facets_out': int(len(mesh.faces)),
              'vertices_welded': int(welded), 'degenerate_removed': int(np.count_nonzero(degenerate)),
              'duplicates_removed': duplicates, 'winding_was_consistent': consistent,
              'facets_reoriented': flipped, 'watertight': watertight,
              'bodies': int(len(mesh.split(only_watertight=False))) if len(mesh.faces) < 400000 else None,
              'box_mm': [round(float(v), 4) for v in np.concatenate(mesh.bounds)],
              'normals': 'written from the winding'}
    if watertight:
        report['volume_mm3'] = round(abs(float(mesh.volume)), 4)
    else:
        report['note'] = 'the mesh is open (not watertight): a solid body cannot be made of it; graphics and ' \
                         'surface bodies work, and the checks of an assembly measure distances, not overlap volumes'
    return np.asarray(mesh.triangles, dtype=float), report


def write_stl(path, triangles):
    from ..mesh_cleanup import write_binary_stl
    write_binary_stl(path, triangles)


def import_mesh(automation, path, body='graphics', units='mm', save_as=None):
    """Clean a mesh file and open it as a new part with a graphics, surface or solid body (see the module text)."""
    from .export_options import PreferenceScope
    from .neutral_import import DialogWatch
    body = body or 'graphics'
    units = units or 'mm'
    source, kind = check_mesh_source(path, body, units)
    if save_as is not None:
        if not isinstance(save_as, str) or not Path(save_as).is_absolute() or \
                Path(save_as).suffix.lower() != '.sldprt':
            raise ProgramError('INVALID_PATH', 'save_as is a new absolute .SLDPRT path')
        if Path(save_as).exists():
            raise ProgramError('OUTPUT_EXISTS', 'save_as names an existing file: give a new path', path=save_as)
    started = time.perf_counter()
    raw = load_triangles(source, units)
    triangles, report = clean_triangles(raw)
    if body == 'solid' and not report['watertight']:
        raise ProgramError('MESH_NOT_CLOSED', f'{source.name} is not a closed mesh after cleaning: SolidWorks makes no '
                           "solid body of it; import it with body='graphics' (or 'surface')", cleaning=report)
    if body == 'solid' and report['facets_out'] > MAX_SOLID_FACETS:
        raise ProgramError('MESH_TOO_LARGE_FOR_SOLID', f'{source.name} has {report["facets_out"]} facets: a solid body '
                           f'makes a face of each (at most {MAX_SOLID_FACETS} here); import it as graphics',
                           cleaning=report)
    folder = Path(tempfile.gettempdir()) / 'SolidworksMCP' / 'mesh-import' / uuid.uuid4().hex[:12]
    folder.mkdir(parents=True, exist_ok=True)
    clean_path = folder / (source.stem + '.stl')
    write_stl(clean_path, triangles)
    cleaned_sec = round(time.perf_counter() - started, 3)
    app = typed(automation.app, 'ISldWorks')
    scope = PreferenceScope(automation.app, 'import')
    try:
        scope.apply({MODEL_TYPE: BODY_KINDS[body], IMPORT_UNITS: 0})
        data = app.GetImportFileData(str(clean_path))
        with DialogWatch() as watch:
            answer = app.LoadFile4(str(clean_path), 'r', data, 0)
    finally:
        restored = scope.restore()
    doc, errors = answer if isinstance(answer, tuple) else (answer, None)
    seconds = round(time.perf_counter() - started, 3)
    if doc is None:
        shutil.rmtree(folder, ignore_errors=True)
        raise ProgramError('IMPORT_FAILED', 'SolidWorks opened nothing from ' + str(source), path=str(source),
                           errors=errors, dialogs_closed=watch.closed)
    doc = typed(doc, 'IModelDoc2')
    try:
        answer = _describe(automation, doc, source, kind, body, units, report, cleaned_sec, seconds, errors,
                           restored, watch, save_as, clean_path)
    except ProgramError:
        raise
    except Exception as exc:
        if is_rpc_disconnect(exc):
            raise
        raise ProgramError('IMPORT_FAILED', f'{source.name} was opened, but describing or saving it failed: '
                           f'{type(exc).__name__}: {exc}'[:400], path=str(source), stage='describe',
                           hint='the imported part is open: save_document keeps it, close_document drops it') from exc
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    return answer


def _describe(automation, doc, source, kind, body, units, report, cleaned_sec, seconds, errors, restored, watch,
              save_as, clean_path):
    part = typed(doc, 'IPartDoc')
    bodies = list(part.GetBodies2(-1, False) or []) if part is not None else []
    kinds = {}
    for item in bodies:
        value = int(typed(item, 'IBody2').GetType())
        label = {0: 'solid', 1: 'sheet', GRAPHICS_BODY: 'graphics'}.get(value, f'type {value}')
        kinds[label] = kinds.get(label, 0) + 1
    answer = {'document': {'title': str(com_get(doc, 'GetTitle')), 'path': str(com_get(doc, 'GetPathName') or '')},
              'source': str(source), 'format': kind, 'body': body, 'units': units, 'bodies': kinds,
              'cleaning': report, 'cleaning_sec': cleaned_sec, 'seconds': seconds, 'errors': errors,
              'options_restored': not (restored or {}).get('failed')}
    if watch.seen:
        answer['dialogs_seen'] = watch.seen
    if watch.closed:
        answer['dialogs_closed'] = watch.closed
    if not kinds:
        answer['warning'] = 'SolidWorks made no body of the mesh'
    if kinds.get('solid'):
        # A closed mesh may still cross itself. SolidWorks makes a solid body of it all the same, one the kernel rejects
        # (29.12.2026: six faults, and the answer named none).
        from .model_inspection import kernel_fault_brief
        unreadable = []
        faults = kernel_fault_brief(automation, doc, unreadable=unreadable)
        if faults:
            answer.update(kernel_faults=faults, repair=FAULTY_SOLID)
        if unreadable:
            answer['kernel_unchecked'] = unreadable[:32]
    if save_as is not None:
        saved = automation.save_document(save_as)
        answer['saved'] = {'path': save_as, 'success': bool(saved.get('success')),
                           **({'message': saved.get('message')} if not saved.get('success') else {})}
        answer['document'] = {'title': str(com_get(doc, 'GetTitle')), 'path': str(com_get(doc, 'GetPathName') or '')}
        if saved.get('success'):
            # H-08: the checks of an assembly measure a graphics component by this mesh (part coordinates, mm).
            kept = mesh_sidecar(save_as)
            shutil.copyfile(clean_path, kept)
            record = {'schema': 1, 'source': str(source), 'source_sha256': _sha256(source), 'units': units,
                      'body': body, 'mesh': kept.name, 'mesh_sha256': _sha256(kept), 'cleaning': report,
                      'saved_at': time.time()}
            mesh_record(save_as).write_text(json.dumps(record, indent=1), encoding='utf-8')
            answer['mesh_sidecar'] = str(kept)
    return answer


def _sha256(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as stream:
        for block in iter(lambda: stream.read(1 << 20), b''):
            digest.update(block)
    return digest.hexdigest()


def read_part_mesh(part_path):
    """(N, 3, 3) triangles (part coordinates, mm) of the mesh kept beside a part imported from a mesh, or None."""
    path = mesh_sidecar(part_path)
    if not path.is_file():
        return None
    return read_stl(path)


def read_stl(path):
    """(N, 3, 3) triangles of a binary or ASCII STL (or any mesh trimesh reads) in its own units."""
    import trimesh
    loaded = trimesh.load(str(path), force='mesh', process=False)
    triangles = np.asarray(getattr(loaded, 'triangles', ()), dtype=float).reshape(-1, 3, 3)
    return triangles if len(triangles) else None
