"""The mesh of a part that holds only graphics bodies, and bind_mesh.

Parts imported as graphics before 6.46.0rc57 have no <part>.mesh.stl beside them, so no check measured them and four
reference parts of a bought unit were compared by scripts. SolidWorks gives their mesh: a silent SaveAs of the part to
3MF or STL writes the very facets of the import (probed 27.12.2026 on SW2026 SP2.1: 256 facets in, 256 out;
ITessellation and GetBodyBox of such a body fail, IPartDoc.GetPartBox and IComponent2.GetBox answer). The mesh is read
once, checked against the box of the part and kept in the part-meshes folder of the server; bind_mesh writes it, or a
file the caller names, beside the part for good.
"""

from __future__ import annotations

import json
import logging
import shutil
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

import numpy as np

from ..shape_program import ProgramError
from .com_utils import com_get, null_dispatch, out_i4, typed

logger = logging.getLogger(__name__)
SILENT = 1
DONT_REBUILD = 1                # swRebuildOnActivation_e.swDontRebuildActiveDoc
BOX_TOLERANCE_MM, BOX_TOLERANCE_SHARE = .05, 1e-4
BIND_HINT = ("it is a mesh: asm.part(..., mesh='ref_stl/part.stl') binds its STL in the program, the expert tool "
             'bind_mesh(document_path=<the part>, stl=<file>) for every assembly')


def part_box(model):
    """[x, y, z, X, Y, Z] mm of everything a part shows, graphics bodies included, or None."""
    try:
        box = [float(v) * 1000. for v in list(typed(model, 'IPartDoc').GetPartBox(True))[:6]]
        return box if len(box) == 6 and box != [0.] * 6 else None
    except Exception:
        return None


def bounds(triangles):
    points = np.asarray(triangles, dtype=float).reshape(-1, 3)
    return [*points.min(axis=0).tolist(), *points.max(axis=0).tolist()]


def box_difference(mesh_box, wanted):
    """None when the boxes agree, else {'off_mm', 'offset_mm' (a pure shift), 'scale' (a pure change of units)}."""
    a, b = np.asarray(mesh_box, float), np.asarray(wanted, float)
    size_a, size_b = a[3:] - a[:3], b[3:] - b[:3]
    limit = max(BOX_TOLERANCE_MM, BOX_TOLERANCE_SHARE * float(size_b.max()))
    off = float(np.abs(a - b).max())
    if off <= limit:
        return None
    found = {'off_mm': round(off, 4)}
    if float(np.abs(size_a - size_b).max()) <= limit:
        found['offset_mm'] = [round(float(v), 4) for v in b[:3] - a[:3]]
    else:
        ratios = size_b[size_a > 1e-9] / size_a[size_a > 1e-9]
        if len(ratios) and float(np.ptp(ratios)) <= 1e-3 * float(ratios.max()):
            found['scale'] = round(float(ratios.mean()), 5)
    return found


@contextmanager
def active_document(automation, model):
    """The document active for a while: the STL translator writes the active one, whatever document SaveAs3 is called
    on (probed 27.12.2026: a part loaded by the active assembly gave one file per component of the assembly). A part
    without a window gets one and loses it again (a hidden window keeps its 600 MB); the document that was active is
    active afterwards.

    Closing the window tells SolidWorks that a part another document holds has nothing to save although its changes stay
    in memory (probe of 30.12.2026): nothing asks before they are lost then, restart_solidworks neither. The mark is put
    back."""
    from .documents import close_name
    app = typed(automation.app, 'ISldWorks') or automation.app
    own, before = typed(model, 'IModelDoc2') or model, app.ActiveDoc
    # By the full path: of two open documents of one name the name alone takes the first (probe of 28.12.2026).
    name, path = close_name(own), str(com_get(own, 'GetPathName', default='') or '')
    before_name = close_name(before) if before is not None else None
    if before_name == name:
        yield
        return
    visible = bool(com_get(own, 'Visible', default=False))
    app.ActivateDoc3(name, False, DONT_REBUILD, 0)
    try:
        if app.ActiveDoc is None or close_name(app.ActiveDoc) != name:
            raise ProgramError('DOCUMENT_CHANGED', f'{name} did not become the active document')
        yield
    finally:
        if not visible and path:
            changed = bool(com_get(own, 'GetSaveFlag', default=False))
            app.CloseDoc(path)
            if changed:
                own.SetSaveFlag()
        if before_name:
            app.ActivateDoc3(before_name, False, DONT_REBUILD, 0)


def _saved_3mf(automation, model, folder):
    """The triangles of a 3MF of the part. The 3MF translator writes the document it is called on, active or not."""
    from .native_stl import SAVE_AS_CURRENT_VERSION, SAVE_AS_SILENT, parse_3mf
    target = folder / 'part.3mf'
    # The late-bound call: the typed one refuses the empty export data (as in NativeStlSession._save_as).
    saved = com_get(model, 'Extension').SaveAs(str(target), SAVE_AS_CURRENT_VERSION, SAVE_AS_SILENT, null_dispatch(),
                                               out_i4(0), out_i4(0))
    if not saved or not target.is_file():
        return None
    instances = [triangles for _, triangles in parse_3mf(target)[0] if len(triangles)]
    return np.concatenate(instances) if instances else None


def _saved_stl(automation, model, folder):
    """The triangles of an STL of the part, for a SolidWorks that writes no 3MF of it."""
    from .mesh_import import read_stl
    with active_document(automation, model):
        extension = typed(com_get(model, 'Extension'), 'IModelDocExtension')
        answer = extension.SaveAs3(str(folder / 'part.stl'), 0, SILENT, None, None, 0, 0)
    written = [path for path in folder.iterdir() if path.suffix.lower() == '.stl' and path.stat().st_size]
    if not (answer[0] if isinstance(answer, tuple) else answer) or not written:
        return None
    return read_stl(written[0])


def exported_mesh(automation, model):
    """(N, 3, 3) triangles (part coordinates, mm) of a graphics part written by SolidWorks itself, or None."""
    from .export_options import PreferenceScope
    from .native_stl import THREE_MF_OPTIONS, stl_preferences
    folder = Path(tempfile.mkdtemp(prefix='solidworks-mcp-graphics-'))
    scope = PreferenceScope(automation.app, 'graphics mesh')
    try:
        scope.apply({**stl_preferences({'unit': 'mm', 'deviation_mm': .1, 'angle_tolerance_deg': 10.}),
                     **THREE_MF_OPTIONS})
        box = part_box(model)
        for save in (_saved_3mf, _saved_stl):
            try:
                triangles = save(automation, model, folder)
            except Exception as exc:
                logger.warning('The mesh of a graphics part was not read (%s): %s: %s', save.__name__,
                               type(exc).__name__, exc)
                continue
            if triangles is None or not len(triangles):
                continue
            difference = box_difference(bounds(triangles), box) if box else None
            if not difference:
                return triangles
            if difference.get('offset_mm'):
                return triangles + np.asarray(difference['offset_mm'])
            logger.warning('The mesh of a graphics part does not fit its box (%s): %s', save.__name__, difference)
        return None
    except Exception as exc:
        logger.warning('The mesh of a graphics part was not read: %s: %s', type(exc).__name__, exc)
        return None
    finally:
        scope.restore()
        shutil.rmtree(folder, ignore_errors=True)


def graphics_mesh(automation, item):
    """The mesh file of a graphics component read from SolidWorks and kept for the next call (by path, size and time
    of the part), None when it cannot be read."""
    from ..mesh_cleanup import write_binary_stl
    from .assembly_program import cached_part_mesh, part_mesh_cache
    path = str(com_get(item, 'GetPathName', default='') or '')
    if not path or not Path(path).is_file():
        return None
    kept = cached_part_mesh(path)
    if kept is not None:
        return kept
    model = com_get(item, 'GetModelDoc2', default=None)
    triangles = exported_mesh(automation, model) if model is not None else None
    if triangles is None or not len(triangles):
        return None
    try:
        stl, facts = part_mesh_cache(path)
        stl.parent.mkdir(parents=True, exist_ok=True)
        write_binary_stl(stl, triangles)
        stat = Path(path).stat()
        facts.write_text(json.dumps({'path': path, 'size': stat.st_size, 'mtime_ns': stat.st_mtime_ns,
                                     'source': 'graphics bodies'}), encoding='utf-8')
        return stl
    except OSError:
        return None


def bodiless_leaves(item):
    """[(component, reason)] of the parts under a component that show no body copy: graphics, lightweight or empty.
    A subassembly is looked into."""
    from .build_assembly import LIGHTWEIGHT_STATES, SOLID, SUPPRESSED_STATE, _bodies, _graphics_only
    try:
        state = int(com_get(item, 'GetSuppression2'))
    except Exception:
        state = None
    if state == SUPPRESSED_STATE:
        return [(item, 'suppressed')]
    if state in LIGHTWEIGHT_STATES:
        return [(item, 'lightweight')]
    children = [typed(child, 'IComponent2') or child for child in list(com_get(item, 'GetChildren', default=None) or [])]
    if children:
        return [pair for child in children for pair in bodiless_leaves(child)]
    if _bodies(item, SOLID):
        return []
    return [(item, 'graphics_only' if _graphics_only(item) else 'no_bodies')]


def shown_box(item):
    """[x, y, z, X, Y, Z] mm of a component in the assembly as SolidWorks shows it, graphics included; None without."""
    try:
        box = [float(v) * 1000. for v in list(item.GetBox(False, False))[:6]]
    except Exception:
        return None
    return box if len(box) == 6 and any(high - low > 1e-9 for low, high in zip(box[:3], box[3:])) else None


def joined_box(boxes):
    return [min(box[i] for box in boxes) for i in range(3)] + [max(box[i + 3] for box in boxes) for i in range(3)]


def unmeasured_words(entries):
    """'; not measured: Module (graphics_only), Cable (lightweight)' for the message of an answer, '' without any."""
    named = [f"{item.get('component')} ({item.get('reason')})" for item in entries or [] if item.get('component')]
    if not named:
        return ''
    more = f' and {len(named) - 5} more' if len(named) > 5 else ''
    return f"; not measured by any check: {', '.join(named[:5])}{more}"


def inspection_message(data):
    """The message of an inspect_model answer: what an assembly check did not measure stands in it, not only
    deep in the data."""
    seen = {}
    for part in (data.get('interference'), data.get('motion')):
        for item in (part or {}).get('unmeasured_components') or [] if isinstance(part, dict) else []:
            seen.setdefault(item.get('component'), item)
    return 'Native model inspection' + unmeasured_words(list(seen.values()))


class MeshBindOperations:
    """bind_mesh (expert tool)."""

    def bind_mesh(self, document_path, stl=None, units='mm'):
        from .mesh_import import (_sha256, check_mesh_source, clean_triangles, load_triangles, mesh_record,
                                  mesh_sidecar, write_stl)
        try:
            if not isinstance(document_path, str) or not Path(document_path).is_absolute() or \
                    Path(document_path).suffix.lower() != '.sldprt' or not Path(document_path).is_file():
                raise ProgramError('INVALID_PATH', 'document_path is the absolute path of a saved .SLDPRT',
                                   argument='document_path')
            triangles = None
            if stl is not None:
                source, _ = check_mesh_source(stl, 'graphics', units or 'mm')
                triangles = load_triangles(source, units or 'mm')
            if not self.is_connected:
                connected = self.connect()
                if not connected.get('success'):
                    return connected
            doc = self.open_document_at(document_path)
            was_open = doc is not None
            if not was_open:
                opened = self.open_document(document_path)
                if not opened.get('success'):
                    return opened
                doc = self.open_document_at(document_path)
            try:
                box = part_box(doc)
                if triangles is None:
                    triangles = exported_mesh(self, doc)
                    if triangles is None:
                        raise ProgramError('MESH_READ_FAILED', 'SolidWorks wrote no mesh of the part: name its file '
                                           'with stl', document_path=document_path)
            finally:
                if not was_open:
                    self.close_document(document_path=document_path)
            if box is None:
                raise ProgramError('NATIVE_MEASUREMENT_FAILED', 'The part shows no body to compare the mesh with',
                                   document_path=document_path)
            difference = box_difference(bounds(triangles), box)
            if difference:
                raise ProgramError('MESH_EXTENTS_DIFFER', f"The mesh is not that of the part: its box is off by "
                                   f"{difference['off_mm']:g} mm" + (
                                       f" (shifted by {difference['offset_mm']})" if difference.get('offset_mm') else
                                       f" (scale {difference['scale']:g}: check units)" if difference.get('scale') else
                                       ''), part_box_mm=[round(v, 4) for v in box],
                                   mesh_box_mm=[round(v, 4) for v in bounds(triangles)], **difference)
            clean, report = clean_triangles(triangles)
            target = mesh_sidecar(document_path)
            write_stl(target, clean)
            record = {'schema': 1, 'source': str(stl) if stl is not None else 'SolidWorks (graphics bodies of the part)',
                      'units': units or 'mm', 'body': 'graphics', 'mesh': target.name, 'mesh_sha256': _sha256(target),
                      'cleaning': report, 'saved_at': time.time()}
            if stl is not None:
                record['source_sha256'] = _sha256(Path(stl))
            mesh_record(document_path).write_text(json.dumps(record, indent=1), encoding='utf-8')
            return self._result(True, f'{Path(document_path).name} is measured by {target.name} in every assembly',
                                data={'document': document_path, 'mesh': str(target), 'facets': report['facets_out'],
                                      'watertight': report['watertight'], 'box_mm': report['box_mm'],
                                      'source': record['source']})
        except ProgramError as exc:
            return self._error(exc.code, str(exc), details=exc.details or None)
