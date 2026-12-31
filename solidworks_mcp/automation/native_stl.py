"""Per-body STL from SolidWorks' own tessellation, exported inside the CAD process.

One SaveAs of the whole part to 3MF (IModelDocExtension.SaveAs) gives the mesh of every visible
body in one call: SolidWorks writes each body as its own 3MF mesh object, tessellated with the STL
tolerances. The objects are matched to the bodies by their extents and volume and written as one
STL per body. A body without a fitting object, or whose mesh fails the strict checks, is written
by a SaveAs to STL of all its faces.

Behaviour of the SW2026 exporters this module relies on (measured on SP2.1, 29.11.2026):
- Every SaveAs tessellates the whole part: the STL of one selected body costs as much as all of
  them (0.9 s per call on a 29-body car, 2 s on a 46-body figure, whatever the body). The 3MF of
  all bodies took 2.6 s and 7.9 s, against 56 s and 134 s of per-facet ITessellation reads.
- The 3MF follows swSTLDeviation and swSTLAngleTolerance (the same triangles as the STL of the
  body), keeps model coordinates whatever swSTLDontTranslateToPositive says, and writes seven
  significant digits.
- A selected body was written without one or more of its faces (a car tyre: 5 open edges, the
  car body: 32), and with no facets at all after an export of selected faces, a resumed selection
  list or a 3MF export, until the next full STEP export. All faces of the body selected gave
  closed meshes in every state, and so did the 3MF objects. Bodies are therefore never selected.
- swSTLQuality ignores a write of Custom; writing a deviation or an angle switches it to Custom.
  Setting Fine or Coarse back recomputes deviation and angle from the model.
- The STL is written with an upper-case .STL extension; it is renamed to the requested name.

Safety:
- System options (Tools > Options > Export > STL, and the 3MF appearances, materials, decals and
  info dialog) are set once per session through a PreferenceScope: originals are journaled on disk
  before any change and restored in finally while they still hold our values; a journal left by
  an exited MCP process is replayed before options change again and on connect.
- The STL and 3MF info dialogs and the STL preview are off and SaveAs is silent: no modal dialog.
- The user's selection is recorded, cleared and selected again afterwards.
- Written files are checked here (format, facet count, limit); export_model then applies the
  unchanged strict validator to the written float32 triangles.
"""

from __future__ import annotations

import logging
import math
import os
import re
import shutil
import struct
import tempfile
import time
import uuid
import zipfile
from contextlib import ExitStack
from pathlib import Path

import numpy as np
import pythoncom
from win32com.client import VARIANT

from ..shape_program import ProgramError
from .com_utils import (com_get, command_scope, create_select_data, is_rpc_disconnect,
                        null_dispatch, out_i4, typed)
from .export_options import PreferenceScope, constant

logger = logging.getLogger(__name__)

NATIVE_BACKEND = 'solidworks_native_stl'
SELECTIONS = ('auto', 'faces')

UNIT_CONSTANTS = {'mm': 'swMM', 'cm': 'swCM', 'm': 'swMETER', 'in': 'swINCHES', 'ft': 'swFEET'}
THREE_MF_UNITS_MM = {'micron': .001, 'millimeter': 1., 'centimeter': 10., 'inch': 25.4, 'foot': 304.8,
                     'meter': 1000.}
# Options of the 3MF of all bodies: no info dialog, geometry only.
THREE_MF_OPTIONS = {'sw3MFShowInfoOnSave': False, 'sw3MFAppearances': False, 'sw3MFMaterials': False,
                    'sw3MFDecals': False}
SAVE_AS_CURRENT_VERSION = 0     # swSaveAsCurrentVersion
SAVE_AS_SILENT = 1              # swSaveAsOptions_Silent
SEL_FACES = 2                   # swSelFACES
SELECTION_RESTORE_LIMIT = 2000
# Extents measured here by GetExtremePoint alone can miss an extreme by 0.4 mm on lofted bodies.
APPROXIMATE_EXTENT_MM = .5
MATCH_VOLUME_SHARE = .02
SAVE_ERRORS = {1: 'swGenericSaveError', 2: 'swReadOnlySaveError', 4: 'swFileNameEmpty',
               8: 'swFileNameContainsAtSign', 16: 'swFileLockError', 32: 'swFileSaveFormatNotAvailable',
               64: 'swFileSaveWithRebuildError', 128: 'swFileSaveAsDoNotOverwrite',
               256: 'swFileSaveAsInvalidFileExtension', 512: 'swFileSaveAsNoSelection',
               1024: 'swFileSaveAsBadEDrawingsVersion', 2048: 'swFileSaveAsNameExceedsMaxPathLength',
               4096: 'swFileSaveAsNotSupported', 8192: 'swFileSaveRequiresSavingReferences'}
# swFileSaveWarning_e bits that mean the written geometry may not be the rebuilt model.
REBUILD_WARNINGS = {1: 'swFileSaveWarning_RebuildError', 2: 'swFileSaveWarning_NeedsRebuild'}

OBJECT = re.compile(r'<object\b([^>]*)>(.*?)</object>', re.S)
VERTEX = re.compile(r'<vertex\s+x="([^"]+)"\s+y="([^"]+)"\s+z="([^"]+)"')
TRIANGLE = re.compile(r'<triangle\s+v1="(\d+)"\s+v2="(\d+)"\s+v3="(\d+)"')
VERTEX_TAG = re.compile(r'<vertex\b')
TRIANGLE_TAG = re.compile(r'<triangle\b')
COMPONENT = re.compile(r'<component\b([^>]*?)/?>')
ITEM = re.compile(r'<item\b([^>]*?)/?>')
IDENTITY = np.vstack([np.eye(3), np.zeros(3)])


def resolve_backend(value):
    """The STL backend: SolidWorks' own export (the ITessellation reader was removed in 6.34)."""
    if value in (None, '', 'native', NATIVE_BACKEND):
        return NATIVE_BACKEND
    raise ValueError('stl backend must be native')


def decode_flags(value, names):
    """Names of the set bits of a SolidWorks error or warning code; unknown bits stay numbers."""
    value = int(value or 0)
    found = [name for bit, name in names.items() if value & bit]
    rest = value & ~sum(bit for bit in names if value & bit)
    return found + ([rest] if rest else [])


def stl_preferences(settings):
    """System STL options of one export, in the order they are set.

    SolidWorks stores the deviation in metres and the angle in radians (read back on SW2026:
    Fine holds 0.174532925 rad, 10 degrees). The quality is not in the list: writing a
    tolerance switches it to Custom (NativeStlSession checks that it did).
    """
    unit = UNIT_CONSTANTS.get(str(settings.get('unit', 'mm')))
    if unit is None:
        raise ValueError('STL unit must be mm, cm, m, in or ft')
    return {
        'swSTLShowInfoOnSave': False,
        'swSTLPreview': False,
        'swSTLCheckForInterference': False,
        'swSTLBinaryFormat': bool(settings.get('binary', True)),
        'swSTLDontTranslateToPositive': bool(settings.get('preserve_origin', True)),
        'swExportStlUnits': int(constant(unit)),
        'swSTLDeviation': float(settings['deviation_mm']) * .001,
        'swSTLAngleTolerance': math.radians(float(settings['angle_tolerance_deg'])),
    }


def tolerance_key(settings):
    return (round(float(settings['deviation_mm']), 9), round(float(settings['angle_tolerance_deg']), 9))


def retry_settings(settings, default_deviation=.02):
    """Other ways to write a body whose STL failed the strict checks, in the order to try them.

    All faces of the body with the same tolerances (a closed mesh where a body selection or a
    3MF object was not), then finer chords, the same chords with a coarser angle, coarser chords. On a bend
    of 0.3 mm an angle of 10 degrees asks for facets of 0.01 mm, which SolidWorks folds over each other; with
    a coarser angle the chord alone sets the facets there and still keeps the mesh within the deviation.
    """
    base = float(settings.get('deviation_mm', default_deviation))
    angle = float(settings.get('angle_tolerance_deg', 10.))
    trials = [{**settings, 'selection': 'faces', 'deviation_mm': base, 'angle_tolerance_deg': angle}]
    for factor, chord_angle in ((.6, 7.), (1., 20.), (1.6, 12.), (1., 30.)):
        trials.append({**settings, 'selection': 'faces', 'deviation_mm': base * factor,
                       'angle_tolerance_deg': chord_angle})
    return trials


def same_attempt(trial, attempt):
    """Whether an attempt record (selection, deviation_mm, angle_tolerance_deg) already wrote trial."""
    return (str(trial.get('selection') or 'auto') == str(attempt.get('selection') or 'auto') and
            math.isclose(float(trial['deviation_mm']), float(attempt.get('deviation_mm') or -1.), rel_tol=1e-6) and
            math.isclose(float(trial['angle_tolerance_deg']), float(attempt.get('angle_tolerance_deg') or -1.),
                         rel_tol=1e-6))


def stl_file_facts(path):
    """(facet count, 'binary' or 'ascii') of a written STL, without reading its coordinates."""
    path = Path(path)
    size = path.stat().st_size
    if size < 84:
        raise ProgramError('STL_NATIVE_EXPORT_FAILED', 'SolidWorks wrote an STL shorter than its header',
                           size_bytes=size, path=str(path))
    with open(path, 'rb') as handle:
        head = handle.read(84)
    count = struct.unpack('<I', head[80:84])[0]
    if 84 + 50 * count == size:
        return count, 'binary'
    data = path.read_bytes()
    if data.lstrip()[:5].lower() == b'solid':
        return data.lower().count(b'endfacet'), 'ascii'
    raise ProgramError('STL_NATIVE_EXPORT_FAILED', 'SolidWorks wrote a file that is neither binary nor ASCII STL',
                       size_bytes=size, path=str(path))


def write_stl(path, triangles, binary=True, name='body'):
    """Write (N, 3, 3) triangles as binary (float32) or ASCII STL with facet normals."""
    tri = np.asarray(triangles, dtype=np.float64)
    cross = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    length = np.linalg.norm(cross, axis=1, keepdims=True)
    normals = np.divide(cross, length, out=np.zeros_like(cross), where=length > 0)
    if binary:
        records = np.zeros(len(tri), dtype=[('normal', '<f4', (3,)), ('vertices', '<f4', (3, 3)),
                                             ('attribute', '<u2')])
        records['normal'] = normals
        records['vertices'] = tri
        header = f'solidworks-mcp SolidWorks mesh body={name}'.encode('ascii', errors='replace')[:80]
        Path(path).write_bytes(header.ljust(80, b'\0') + struct.pack('<I', len(records)) + records.tobytes())
        return
    safe = ''.join(char if char.isalnum() or char in '_-' else '_' for char in str(name or 'body'))
    with open(path, 'w', encoding='ascii', newline='\n') as handle:
        handle.write(f'solid {safe}\n')
        for normal, (p0, p1, p2) in zip(normals, tri):
            handle.write('  facet normal {:.9g} {:.9g} {:.9g}\n    outer loop\n'.format(*normal))
            for vertex in (p0, p1, p2):
                handle.write('      vertex {:.9g} {:.9g} {:.9g}\n'.format(*vertex))
            handle.write('    endloop\n  endfacet\n')
        handle.write(f'endsolid {safe}\n')


def _attribute(text, name):
    found = re.search(r'\b' + name + r'="([^"]*)"', text)
    return found.group(1) if found else None


def _transform(text):
    if not text:
        return IDENTITY
    values = [float(value) for value in text.split()]
    if len(values) != 12:
        raise ValueError(f'3MF transform with {len(values)} values')
    return np.asarray(values, float).reshape(4, 3)


def _compose(local, parent):
    """A point transformed by local, then by parent (3MF row vectors: p' = p M[:3] + M[3])."""
    return np.vstack([local[:3] @ parent[:3], local[3] @ parent[:3] + parent[3]])


def parse_3mf(path):
    """Mesh instances of a 3MF in mm: ([(object name, (N, 3, 3) triangles)], facts).

    Every build item is followed through its components and transforms; a mirroring transform
    reverses the winding. Counts of vertices and triangles must equal the elements in the file.
    """
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        model = next((name for name in names if name.lower().startswith('3d/') and name.lower().endswith('.model')),
                     None) or next((name for name in names if name.lower().endswith('.model')), None)
        if model is None:
            raise ValueError('The 3MF has no 3D model part')
        text = archive.read(model).decode('utf-8')
    unit = _attribute(re.search(r'<model\b[^>]*>', text).group(0), 'unit') or 'millimeter'
    scale = THREE_MF_UNITS_MM.get(unit)
    if scale is None:
        raise ValueError(f'Unknown 3MF unit {unit}')
    meshes, components = {}, {}
    for match in OBJECT.finditer(text):
        attributes, content = match.group(1), match.group(2)
        ident = _attribute(attributes, 'id')
        if '<mesh' in content:
            vertices = np.asarray(VERTEX.findall(content), dtype=float).reshape(-1, 3)
            faces = np.asarray(TRIANGLE.findall(content), dtype=np.int64).reshape(-1, 3)
            # Every element must have been read (not <vertices> or <triangles>, the containers).
            if (len(vertices) != len(VERTEX_TAG.findall(content)) or
                    len(faces) != len(TRIANGLE_TAG.findall(content))):
                raise ValueError(f'3MF object {ident}: vertices or triangles in an unexpected form')
            if len(faces) and (int(faces.max()) >= len(vertices) or int(faces.min()) < 0):
                raise ValueError(f'3MF object {ident}: triangle index out of range')
            meshes[ident] = (_attribute(attributes, 'name'), vertices * scale, faces)
        else:
            components[ident] = [(_attribute(item, 'objectid'), _transform(_attribute(item, 'transform')))
                                 for item in COMPONENT.findall(content)]
    build = re.search(r'<build\b[^>]*>(.*?)</build>', text, re.S)
    items = [(_attribute(item, 'objectid'), _transform(_attribute(item, 'transform')))
             for item in ITEM.findall(build.group(1) if build else '')]
    instances = []

    def walk(ident, matrix, depth):
        if depth > 8:
            raise ValueError('3MF components nest too deep')
        if ident in meshes:
            label, vertices, faces = meshes[ident]
            triangles = (vertices @ matrix[:3] + matrix[3])[faces]
            if np.linalg.det(matrix[:3]) < 0:
                triangles = triangles[:, ::-1]
            instances.append((label, triangles))
        elif ident in components:
            for child, local in components[ident]:
                walk(child, _compose(local, matrix), depth + 1)
        else:
            raise ValueError(f'3MF object {ident} is referenced but missing')

    for ident, matrix in items:
        walk(ident, matrix, 0)
    return instances, {'unit': unit, 'objects': len(meshes), 'instances': len(instances)}


def signed_volume(triangles):
    tri = np.asarray(triangles, dtype=np.float64)
    shifted = tri - tri.reshape(-1, 3).mean(axis=0)
    return float(np.einsum('ij,ij->i', shifted[:, 0], np.cross(shifted[:, 1], shifted[:, 2])).sum() / 6)


def body_reference(body):
    """Extents (GetExtremePoint, mm) and volume (mm3) of a body, to recognise its mesh."""
    from .model_inspection import exact_bbox
    props = (typed(body, 'IBody2') or body).GetMassProperties(1000.0)
    return {'bbox': exact_bbox(body), 'volume': float(props[3]) * 1e9, 'exact': False}


def match_meshes(instances, references, deviation_mm):
    """{body name: match} for the bodies with exactly one fitting mesh, and the report.

    A mesh fits a body when every side of its box is within the tolerance of the body's extents
    and its volume within 2 %. Exact extents (inspect_model, export_model) allow four chord
    deviations and 0.01 mm; extents measured here allow 0.5 mm more. A body with no fitting
    mesh or with more than one, and a mesh that fits more than one body, are left to the
    per-body export (identical bodies in one place have identical meshes: either is right, but
    nothing says which name belongs to which).
    """
    stats = []
    for _, tri in instances:
        flat = tri.reshape(-1, 3)
        stats.append((flat.min(axis=0), flat.max(axis=0), signed_volume(tri)))
    fits, owners = {}, {}
    for name, reference in references.items():
        tolerance = 4. * float(deviation_mm) + (.01 if reference.get('exact', True) else .01 + APPROXIMATE_EXTENT_MM)
        low = np.asarray(reference['bbox']['min'], float)
        high = np.asarray(reference['bbox']['max'], float)
        volume = float(reference.get('volume') or 0.)
        fits[name] = []
        for index, (mesh_low, mesh_high, mesh_volume) in enumerate(stats):
            box = float(max(np.abs(mesh_low - low).max(), np.abs(mesh_high - high).max()))
            if box > tolerance or (volume > 0 and abs(mesh_volume - volume) > MATCH_VOLUME_SHARE * volume):
                continue
            fits[name].append((index, box, (mesh_volume - volume) / volume if volume > 0 else None))
            owners.setdefault(index, []).append(name)
    matched, unmatched, ambiguous = {}, [], []
    for name, items in fits.items():
        if not items:
            unmatched.append(name)
        elif len(items) > 1 or len(owners[items[0][0]]) > 1:
            ambiguous.append(name)
        else:
            index, box, volume = items[0]
            matched[name] = {'index': index, 'object': instances[index][0], 'box_err_mm': round(box, 5),
                             'volume_err': None if volume is None else round(volume, 6)}
    return matched, {'meshes': len(instances), 'matched': len(matched), 'unmatched': sorted(unmatched),
                     'ambiguous': sorted(ambiguous)}


def dispatch_array(objects):
    """A SAFEARRAY of IDispatch for AddSelectionListObjects (typed wrappers give their pointer)."""
    return VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_DISPATCH,
                   [getattr(item, '_oleobj_', item) for item in objects])


def selection_manager(doc):
    """The ISelectionMgr of doc (typed when possible); None when the document offers none."""
    raw = com_get(doc, 'SelectionManager', default=None)
    return None if raw is None else (typed(raw, 'ISelectionMgr') or raw)


class UserSelection:
    """The user's selection, recorded and cleared for the export and selected again afterwards."""

    def __init__(self, doc, manager):
        self.doc = doc
        self.manager = manager
        self.items = []
        self.count = 0
        try:
            self.count = int(manager.GetSelectedObjectCount2(-1) or 0) if manager is not None else 0
            if 0 < self.count <= SELECTION_RESTORE_LIMIT:
                for index in range(1, self.count + 1):
                    item = manager.GetSelectedObject6(index, -1)
                    if item is not None:
                        self.items.append((int(manager.GetSelectedObjectMark(index) or 0), item))
            elif self.count:
                logger.info('A selection of %s items is cleared for the STL export and not restored', self.count)
        except Exception as exc:
            if is_rpc_disconnect(exc):
                raise
            logger.info('The selection could not be recorded before the STL export: %s', exc)
        doc.ClearSelection2(True)

    def restore(self):
        """Cleanup must not hide the error of the export: failures are logged."""
        try:
            self.doc.ClearSelection2(True)
        except Exception as exc:
            logger.warning('Selection could not be cleared after the STL export: %s', exc)
            return
        groups = {}
        for mark, item in self.items:
            groups.setdefault(mark, []).append(item)
        for mark, items in groups.items():
            try:
                self.manager.AddSelectionListObjects(dispatch_array(items), create_select_data(self.doc, mark))
            except Exception as exc:
                logger.warning('The selection (mark %s) could not be restored after the STL export: %s', mark, exc)


class NativeStlSession:
    """STL files of the bodies of one part: options set once, selection put aside, one command scope.

    bodies {name: IBody2} are exported together as one 3MF on entry; facts {name: {bbox, volume}}
    with exact extents (mm) make their meshes easier to recognise.
    """

    def __init__(self, automation, doc, settings, bodies=None, facts=None):
        self.automation = automation
        self.doc = doc
        self.settings = dict(settings)
        self.bodies = dict(bodies or {})
        self.facts = dict(facts or {})
        self.preferences = None
        self.selection = None
        self.manager = None
        self.files = 0
        self.prepare_sec = None
        self.restore_report = None
        self.batch = {}
        self.batch_key = None
        self.batch_report = None
        self.batch_options = {}
        self._stack = ExitStack()

    def __enter__(self):
        stack = self._stack
        started = time.perf_counter()
        try:
            # Inside the scope every small COM call costs about a millisecond instead of 0.1-0.4 s.
            stack.enter_context(command_scope(self.automation.app))
            self.preferences = PreferenceScope(self.automation.app, 'stl_export')
            stack.callback(self._restore_preferences)
            self._set_options(stl_preferences(self.settings))
            raw = com_get(self.doc, 'SelectionManager')
            self.manager = typed(raw, 'ISelectionMgr') or raw
            self.selection = UserSelection(self.doc, self.manager)
            stack.callback(self.selection.restore)
            self.prepare_sec = round(time.perf_counter() - started, 6)
            if self.bodies:
                self._prefetch()
        except BaseException:
            stack.close()
            raise
        return self

    def __exit__(self, *exc_info):
        return self._stack.__exit__(*exc_info)

    def _restore_preferences(self):
        self.restore_report = self.preferences.restore()
        if self.restore_report.get('failed') or self.restore_report.get('kept_user_change'):
            logger.warning('STL export options after the export: %s', self.restore_report)

    def _set_options(self, wanted):
        """Set the options and make sure the STL quality is Custom, so the tolerances apply."""
        custom = int(constant('swSTLQuality_Custom'))
        # Journaled before the tolerances change it, so it is restored after them: restoring Fine
        # or Coarse recomputes the tolerances, whose originals derive from it.
        self.preferences.expect('swSTLQuality', custom, derived=('swSTLDeviation', 'swSTLAngleTolerance'))
        self.preferences.apply(wanted)
        quality = self.preferences.observe('swSTLQuality', 'int')
        if quality != custom:
            # The tolerances already held these values, so no write switched the quality.
            name = 'swSTLDeviation' if 'swSTLDeviation' in wanted else 'swSTLAngleTolerance'
            value = wanted.get(name)
            if value is None:
                value = self.preferences.read(name, 'double')
            self.preferences.apply({name: float(value) * 1.001})
            self.preferences.apply({name: float(value)})
            quality = self.preferences.observe('swSTLQuality', 'int')
        if quality != custom:
            raise ProgramError('STL_SETTINGS_NOT_APPLIED',
                               f'SolidWorks kept the STL quality {quality} instead of Custom; no STL was written',
                               option='swSTLQuality', requested=custom, read_back=quality)
        self._require_applied(wanted)

    def _require_applied(self, wanted):
        """Toggles and integers must read back as set: ShowInfoOnSave left on would open a dialog."""
        for name, value in wanted.items():
            if isinstance(value, float):
                continue
            back = self.preferences.applied.get(name)
            same = back is not None and (bool(back) == value if isinstance(value, bool) else int(back) == int(value))
            if not same:
                raise ProgramError('STL_SETTINGS_NOT_APPLIED',
                                   f'SolidWorks kept {name}={back!r} instead of {value!r}; no STL was written',
                                   option=name, requested=value, read_back=back)

    def _settle(self, settings):
        """Set what this file needs when it differs from the applied options (retessellation)."""
        wanted = stl_preferences(settings)
        changed = {name: value for name, value in wanted.items() if not self.preferences.holds(name, value)}
        if changed:
            self._set_options(changed)
        return wanted

    def _count(self):
        return int(com_get(self.manager, 'GetSelectedObjectCount2', -1, default=-1))

    def _kind(self, index=1):
        value = com_get(self.manager, 'GetSelectedObjectType3', index, -1, default=None)
        return None if value is None else int(value)

    def _save_as(self, target):
        """(saved, error code, warning code, failure) of one silent SaveAs (format by extension)."""
        errors, warnings = out_i4(0), out_i4(0)
        try:
            saved = bool(self.doc.Extension.SaveAs(str(target), SAVE_AS_CURRENT_VERSION, SAVE_AS_SILENT,
                                                   null_dispatch(), errors, warnings))
            return saved, int(errors.value or 0), int(warnings.value or 0), None
        except Exception as exc:
            if is_rpc_disconnect(exc):
                raise
            failure = exc
        # The same fallback as export_file: the older call has no error output.
        try:
            saved = bool(self.doc.SaveAs3(str(target), SAVE_AS_CURRENT_VERSION, SAVE_AS_SILENT))
            return saved, 0, 0, None if saved else failure
        except Exception as exc:
            if is_rpc_disconnect(exc):
                raise
            return False, 0, 0, failure

    def _prefetch(self):
        """One 3MF of the whole part; the meshes that fit a body are kept for its STL."""
        runtime = self.automation._runtime
        started = time.perf_counter()
        report = {'bodies': len(self.bodies)}
        try:
            applied = self.preferences.apply(THREE_MF_OPTIONS)
            stuck = sorted(name for name, value in THREE_MF_OPTIONS.items() if bool(applied.get(name)) != value)
            if stuck:
                report['skipped'] = 'SolidWorks kept the 3MF options ' + ', '.join(stuck)
                return
            self.batch_options = {**{key: self.preferences.applied.get(key) for key in stl_preferences(self.settings)},
                                  'swSTLQuality': self.preferences.applied.get('swSTLQuality')}
            directory = Path(tempfile.mkdtemp(prefix='solidworks-mcp-3mf-'))
            self._stack.callback(shutil.rmtree, directory, True)
            target = directory / 'bodies.3mf'
            self.doc.ClearSelection2(True)
            runtime.record_progress('stl_batch_save', bodies=len(self.bodies))
            runtime.begin_com_read('IModelDocExtension.SaveAs(3mf)', None)
            hresult = None
            try:
                saved, error_code, warning_code, failure = self._save_as(target)
            except Exception as exc:
                hresult = getattr(exc, 'hresult', None)
                raise
            finally:
                runtime.end_com_read(time.perf_counter() - started, hresult)
            report['save_sec'] = round(time.perf_counter() - started, 3)
            if failure is not None or not saved or error_code or not target.is_file():
                report['skipped'] = (f'SaveAs to 3MF failed: {failure}' if failure is not None else
                                     f'SaveAs to 3MF wrote nothing (errors {decode_flags(error_code, SAVE_ERRORS)})')
                return
            if warning_code & sum(REBUILD_WARNINGS):
                report['skipped'] = 'SolidWorks reported a rebuild problem while writing the 3MF'
                return
            parsed = time.perf_counter()
            instances, contents = parse_3mf(target)
            report.update(contents, file_bytes=target.stat().st_size)
            references = {}
            for name, body in self.bodies.items():
                fact = self.facts.get(name) or {}
                if fact.get('bbox') and fact.get('volume'):
                    references[name] = {'bbox': fact['bbox'], 'volume': float(fact['volume']), 'exact': True}
                else:
                    references[name] = body_reference(body)
            matched, matching = match_meshes(instances, references, self.settings['deviation_mm'])
            report.update(matching)
            scale = float(self.settings.get('meters_to_unit', 1000.)) / 1000.
            for name, item in matched.items():
                self.batch[name] = (instances[item['index']][1] * scale, item)
            self.batch_key = tolerance_key(self.settings)
            report['parse_sec'] = round(time.perf_counter() - parsed, 3)
        except Exception as exc:
            if is_rpc_disconnect(exc):
                raise
            logger.warning('The 3MF of all bodies could not be used; every body is exported alone: %s', exc)
            report['skipped'] = f'{type(exc).__name__}: {exc}'[:300]
        finally:
            report['sec'] = round(time.perf_counter() - started, 3)
            self.batch_report = report

    def cached(self, name, settings):
        """The 3MF mesh of a body for these settings (unit of the settings), or None."""
        mode = str(settings.get('selection') or 'auto')
        if mode != 'auto' or self.batch_key != tolerance_key(settings):
            return None
        item = self.batch.get(name)
        return None if item is None else item[0]

    def _select_faces(self, body, name):
        """Select all faces of the body alone; returns how many are selected."""
        doc = self.doc
        doc.ClearSelection2(True)
        faces = list(com_get(typed(body, 'IBody2') or body, 'GetFaces') or [])
        added = int(self.manager.AddSelectionListObjects(dispatch_array(faces), create_select_data(doc, 0))
                    or 0) if faces else 0
        count = self._count()
        kind = self._kind() if count > 0 else None
        if not faces or added != len(faces) or count != len(faces) or (kind is not None and kind != SEL_FACES):
            doc.ClearSelection2(True)
            raise ProgramError('STL_BODY_SELECTION_FAILED',
                               f'The faces of {name} must be selected alone for its STL; SolidWorks has {count} '
                               f'selected item(s) instead of {len(faces)}', body=name, selected_count=count,
                               expected_count=len(faces), added=added, selected_type=kind)
        return count

    def _write_faces(self, body, name, target):
        """One SaveAs to STL of all faces of the body; returns the attempt facts."""
        runtime = self.automation._runtime
        # SolidWorks writes an upper-case .STL: write a temporary name, then rename to the exact one.
        temporary = target.with_name(f'{target.stem}.{uuid.uuid4().hex[:8]}.part.stl')
        started = time.perf_counter()
        selected_items = self._select_faces(body, name)
        selected = time.perf_counter()
        runtime.record_progress('stl_native_save', body=name, file_index=self.files, selection='faces')
        runtime.begin_com_read('IModelDocExtension.SaveAs(stl)', self.files)
        hresult = None
        try:
            saved, error_code, warning_code, failure = self._save_as(temporary)
        except Exception as exc:
            hresult = getattr(exc, 'hresult', None)
            raise
        finally:
            runtime.end_com_read(time.perf_counter() - selected, hresult)
            try:
                self.doc.ClearSelection2(True)
            except Exception as exc:
                logger.warning('Selection could not be cleared after SaveAs: %s', exc)
        written = time.perf_counter()
        try:
            if failure is not None:
                raise ProgramError('STL_NATIVE_EXPORT_FAILED',
                                   f'SolidWorks SaveAs to STL failed for {name}: {failure}', body=name,
                                   com_hresult=getattr(failure, 'hresult', None),
                                   com_method='IModelDocExtension.SaveAs')
            if not saved or error_code or not temporary.is_file():
                raise ProgramError('STL_NATIVE_EXPORT_FAILED', f'SolidWorks did not write the STL of {name}',
                                   body=name, saved=saved, file_written=temporary.is_file(), error_code=error_code,
                                   solidworks_errors=decode_flags(error_code, SAVE_ERRORS),
                                   warning_code=warning_code)
            if warning_code & sum(REBUILD_WARNINGS):
                raise ProgramError('STL_NATIVE_EXPORT_FAILED',
                                   f'SolidWorks reported a rebuild problem while writing the STL of {name}',
                                   body=name, warning_code=warning_code,
                                   solidworks_warnings=decode_flags(warning_code, REBUILD_WARNINGS))
            count, kind = stl_file_facts(temporary)
            os.replace(temporary, target)
        finally:
            if temporary.exists():
                try:
                    temporary.unlink()
                except OSError as exc:
                    logger.warning('Temporary STL %s could not be removed: %s', temporary, exc)
        return {'selection': 'faces', 'selected_items': selected_items, 'facet_count': count, 'format': kind,
                'warning_code': warning_code, 'select_sec': round(selected - started, 6),
                'save_sec': round(written - selected, 6)}

    def export(self, body, path, settings=None):
        """Write the STL of one body to path; returns the export record of _export_body_stl."""
        settings = dict(settings or self.settings)
        mode = str(settings.get('selection') or 'auto')
        if mode not in SELECTIONS:
            raise ValueError('STL selection must be auto or faces')
        name = str(com_get(body, 'Name', default='body'))
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            target.unlink()
        binary = bool(settings.get('binary', True))
        started = time.perf_counter()
        triangles = self.cached(name, settings)
        if triangles is not None:
            count = len(triangles)
            if count > int(settings['max_triangles']):
                raise RuntimeError(f"Tessellation has {count} facets, exceeding "
                                   f"max_triangles={settings['max_triangles']}")
            if not settings.get('preserve_origin', True):
                triangles = triangles - triangles.reshape(-1, 3).min(axis=0)
            write_stl(target, triangles, binary, name)
            self.files += 1
            finished = time.perf_counter()
            info = {'backend': NATIVE_BACKEND, 'writer': '3MF of the whole part, one mesh object per body',
                    'selection': 'batch', 'facet_count': count, 'format': 'binary' if binary else 'ascii',
                    'file_bytes': target.stat().st_size, 'deviation_mm': float(settings['deviation_mm']),
                    'angle_tolerance_deg': float(settings['angle_tolerance_deg']),
                    'applied_options': dict(self.batch_options), 'match': self.batch[name][1],
                    'write_sec': round(finished - started, 6), 'elapsed_sec': round(finished - started, 6),
                    'batch_sec': (self.batch_report or {}).get('sec'), 'command_in_progress': True}
            return {'ok': True, 'errors': 0, 'warnings': 0, 'backend': NATIVE_BACKEND, 'triangles': count,
                    'tessellation': info}
        wanted = self._settle(settings)
        attempt = self._write_faces(body, name, target)
        count = attempt['facet_count']
        if (attempt['format'] == 'binary') != binary:
            raise ProgramError('STL_SETTINGS_NOT_APPLIED',
                               f"SolidWorks wrote {attempt['format']} STL for {name} although binary={binary} was set",
                               body=name, format=attempt['format'])
        if count <= 0:
            raise ProgramError('STL_NATIVE_EXPORT_FAILED', f'The STL of {name} has no facets', body=name,
                               selection=attempt['selection'])
        if count > int(settings['max_triangles']):
            raise RuntimeError(f"Tessellation has {count} facets, exceeding max_triangles={settings['max_triangles']}")
        self.files += 1
        finished = time.perf_counter()
        reason = ('requested' if mode == 'faces' else 'not in the 3MF of all bodies' if self.batch_report
                  else 'exported alone')
        info = {'backend': NATIVE_BACKEND, 'writer': 'IModelDocExtension.SaveAs of all faces of the body',
                'selection': 'faces', 'reason': reason, 'selected_items': attempt['selected_items'],
                'facet_count': count, 'format': attempt['format'], 'file_bytes': target.stat().st_size,
                'deviation_mm': float(settings['deviation_mm']),
                'angle_tolerance_deg': float(settings['angle_tolerance_deg']),
                'applied_options': {key: self.preferences.applied.get(key) for key in (*wanted, 'swSTLQuality')},
                'select_sec': attempt['select_sec'], 'save_sec': attempt['save_sec'],
                'elapsed_sec': round(finished - started, 6), 'session_prepare_sec': self.prepare_sec,
                'solidworks_warnings': attempt['warning_code'], 'command_in_progress': True}
        return {'ok': True, 'errors': 0, 'warnings': attempt['warning_code'], 'backend': NATIVE_BACKEND,
                'triangles': count, 'tessellation': info}
