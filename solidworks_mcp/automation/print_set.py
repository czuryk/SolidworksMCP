"""One folder of print files for a set of parts.

The user prints from one folder. export_model makes a folder per part, with STEP, 3MF and plates, 24 s each, so twelve
times the STL were turned, put on the table, checked and sorted by hand. Here: one STL per printed object, turned,
standing on the table and checked, and print_set.json, which says of every file what it is. A repeated call writes what
changed since and keeps the old versions in a subfolder; what it did not write itself is never touched.
"""

from __future__ import annotations

import datetime
import json
import logging
import math
import os
import re
import shutil
import time
import uuid
from collections import OrderedDict
from pathlib import Path

import numpy as np

from ..print_identity import MANIFEST, SCHEMA, Shape, compare, file_sha, read_set
from ..shape_program import ProgramError
from .com_utils import com_get, read_scope

logger = logging.getLogger(__name__)
AXES = {'X': (1., 0., 0.), 'Y': (0., 1., 0.), 'Z': (0., 0., 1.), '-X': (-1., 0., 0.), '-Y': (0., -1., 0.), '-Z': (0., 0., -1.)}
FRAMES = ('print', 'part')
MAX_ITEMS, MAX_RETIRED, LISTED = 400, 1000, 80
MANY, WARNED = 24, 12       # files of a call: more than that are told without what is usual; files named by a warning
SMALL_CONTACT_MM2, SUPPORTED_MM2 = 25., 25.
BAD_LEAF = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
BRIEF = ('triangles', 'boundary_edges', 'nonmanifold_edges', 'inconsistent_edges', 'nonmanifold_vertices',
         'degenerate_triangles', 'duplicate_triangles', 'relative_volume_error', 'bbox_max_delta_mm')


def _direction(up):
    if up is None:
        return None
    if isinstance(up, str) and up.upper() in AXES:
        return list(AXES[up.upper()])
    if isinstance(up, (list, tuple)) and len(up) == 3 and all(
            isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in up) and any(up):
        length = math.sqrt(sum(float(v) ** 2 for v in up))
        return [round(float(v) / length, 9) for v in up]
    raise ProgramError('INVALID_ARGUMENT', 'up is X, Y, Z, -X, -Y, -Z or a direction [x, y, z] of the part', argument='up')


def leaf_of(name):
    """A name as a file name: what Windows refuses becomes _."""
    return BAD_LEAF.sub('_', str(name)).strip(' .')[:120] or 'part'


def _requests(items):
    """The items of a call, checked: [{'path', 'bodies', 'up', 'name', 'quantity', 'model'}]."""
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_ITEMS:
        raise ProgramError('INVALID_ARGUMENT', f'items: 1 to {MAX_ITEMS} of {{document_path, body, up, name, quantity}}',
                           argument='items')
    allowed, requests = {'document_path', 'body', 'bodies', 'up', 'name', 'quantity'}, []
    for index, item in enumerate(items):
        where = f'items[{index}]'
        if not isinstance(item, dict) or set(item) - allowed:
            raise ProgramError('INVALID_ARGUMENT', f'{where} is {{{", ".join(sorted(allowed))}}}', argument=where)
        path = item.get('document_path')
        if not isinstance(path, str) or not os.path.isabs(path) or not path.lower().endswith('.sldprt') or \
                not os.path.isfile(path):
            raise ProgramError('INVALID_PATH', f'{where}.document_path is the absolute path of a .SLDPRT that exists',
                               argument=where, document_path=path)
        bodies = item.get('bodies') if item.get('bodies') is not None else [item['body']] if item.get('body') else None
        name, quantity = item.get('name'), item.get('quantity', 1)
        if item.get('body') is not None and item.get('bodies') is not None or bodies is not None and (
                not isinstance(bodies, list) or not bodies or not all(isinstance(body, str) and body for body in bodies)):
            raise ProgramError('INVALID_ARGUMENT', f'{where}: body names one body, bodies several for one file', argument=where)
        if name is not None and (not isinstance(name, str) or leaf_of(name) != name):
            raise ProgramError('INVALID_ARGUMENT', f'{where}.name is a file name without its ending', argument=where)
        if isinstance(quantity, bool) or not isinstance(quantity, int) or not 1 <= quantity <= 1000:
            raise ProgramError('INVALID_ARGUMENT', f'{where}.quantity is a whole number from 1', argument=where)
        requests.append({'path': str(Path(path)), 'bodies': sorted(set(bodies)) if bodies else None,
                         'up': _direction(item.get('up')), 'name': name, 'quantity': quantity, 'model': None})
    return requests


def _of_assembly(automation, assembly, parts, exclude, opened):
    """(requests, left out) of the parts of an assembly, as often as they stand in it."""
    from .assembly_parts_state import chosen_parts
    from .part_color import _open
    top = _open(automation, str(assembly), opened)
    chosen, left = chosen_parts(automation, top, parts, exclude)
    requests = []
    for path, model, names in chosen:
        if model is None:
            left.append({'part': Path(path).stem, 'reason': 'not loaded (suppressed or lightweight)'})
        elif not len(automation._get_solid_bodies(model) or []):
            left.append({'part': Path(path).stem, 'reason': 'no solid body'})
        else:
            requests.append({'path': path, 'bodies': None, 'up': None, 'name': None, 'quantity': len(names), 'model': model})
    return requests, left


def table_of(value):
    """{'size_mm': [x, y, z or None], 'printer'} of the printer: given, or the one Bambu Studio has chosen; None without."""
    if value is not None:
        if not isinstance(value, (list, tuple)) or len(value) not in (2, 3) or not all(
                isinstance(v, (int, float)) and not isinstance(v, bool) and 10 <= v <= 5000 for v in value):
            raise ProgramError('INVALID_ARGUMENT', 'table is [x, y] or [x, y, height] in mm', argument='table')
        return {'size_mm': [float(v) for v in value] + [None] * (3 - len(value))}
    try:
        from ..print_project import _bed, bambu
        found = bambu.installation()
        if found.get('missing'):
            return None
        bundled = bambu.templates()
        template = bundled.get(found['machine']) or bambu.derived_template(found['machine'], bundled, bambu.Presets(found['system']))
        config = template['config']
        x0, y0, x1, y1 = _bed(config).usable
        height = config.get('printable_height')
        height = height[0] if isinstance(height, (list, tuple)) and height else height
        return {'size_mm': [x1 - x0, y1 - y0, float(height) if height else None], 'printer': config.get('printer_settings_id')}
    except Exception as exc:
        logger.debug('The table of the printer is not known: %s', exc)
        return None


def fits(points, height, table):
    """Whether a footprint (x, y points) and a height go on the table, turned about the vertical as needed."""
    from ..print_project.geometry import hull2d, turn2d
    width, depth, tall = table['size_mm']
    if tall is not None and height > tall:
        return False
    hull = hull2d(points)
    for angle in range(0, 180, 3):
        size = np.ptp(turn2d(hull, angle), axis=0)
        if size[0] <= width and size[1] <= depth:
            return True
    return False


def _state(automation, path, model, record_of, written=None):
    """{'sha', 'revision', 'rules', 'dirty'} of a part: from its record when the file is the last commit, else read.
    written: {sha of the part file: its revision} of the print files earlier calls made of it."""
    from .revision_state import sidecar_of
    model = model if model is not None else automation.open_document_at(path)
    if model is not None and bool(com_get(model, 'GetSaveFlag', default=False)):
        return {'dirty': True}
    sha, sidecar = file_sha(path), sidecar_of(path) or {}
    # A part last edited before 6.46.0rc68 has no revision beside it: 54 of them were read anew at every call, 20 s.
    known = (sidecar.get('observed') or {}).get('revision') or (written or {}).get(sha)
    if sidecar.get('native_file_sha256') == sha and known:
        return {'sha': sha, 'revision': known, 'rules': (sidecar.get('program') or {}).get('print')}
    from .shape_observation import document_revision
    model, record = record_of(path, model)
    with read_scope(automation):
        return {'sha': sha, 'revision': document_revision(model, record), 'rules': ((record or {}).get('program') or {}).get('print')}


def _planned(automation, request, model, record):
    """[{'bodies', 'suffix', 'down', 'print'}]: the files one item gives, by the print rules of the program of the part."""
    from ..print_project import plan_objects
    from .native_mesh import visible
    with read_scope(automation):
        bodies = {str(com_get(body, 'Name')): body for body in automation._get_solid_bodies(model) or []}
        shown = [name for name, body in bodies.items() if visible(body)]
    rules = ((record or {}).get('program') or {}).get('print') or {}
    of_component = {name: item.get('bodies') or [] for name, item in
                    (((record or {}).get('native') or {}).get('components') or {}).items()}
    if request['bodies']:
        unknown = [name for name in request['bodies'] if name not in bodies]
        if unknown:
            raise ProgramError('UNKNOWN_BODY', f"{Path(request['path']).name} has no solid body named {', '.join(unknown)}",
                               unknown=unknown, bodies=sorted(bodies)[:40], document_path=request['path'])
        planned = plan_objects([{'name': name} for name in request['bodies']], {'settings': rules.get('settings')}, of_component)
        planned = [{'name': '+'.join(request['bodies']), 'bodies': list(request['bodies']),
                    'down': next((item['down'] for item in planned if item.get('down')), None)}]
        alone = len(shown) == 1 and request['bodies'] == shown
    else:
        if not shown:
            raise ProgramError('INVALID_BODY_SET', f"{Path(request['path']).name} has no visible solid body",
                               document_path=request['path'])
        planned = plan_objects([{'name': name} for name in shown], rules, of_component)
        alone = len(planned) == 1
    settings, found = rules.get('settings') or {}, []
    for item in planned:
        rule = {}
        for component, given in settings.items():
            if set(of_component.get(component) or [component]) & set(item['bodies']):
                rule.update({key: given[key] for key in ('supports', 'brim_mm') if given.get(key) is not None})
        found.append({'bodies': item['bodies'], 'suffix': None if alone else item['name'].removeprefix('OPTION '),
                      'down': [-v for v in request['up']] if request['up'] else item.get('down'), 'print': rule,
                      'solids': {name: bodies[name] for name in item['bodies']}})
    return found


def _meshes(automation, path, model, record, bodies, deviation_mm, scratch, notes):
    """({body: triangles in part coordinates}, {body: why not}) of some bodies, each closed and as large as its solid."""
    from ..mesh_acceptance import inspect_mesh
    from .model_delivery import excused_extent
    from .model_inspection import robust_bbox
    from .native_stl import retry_settings
    settings = automation._resolve_stl_settings({'quality': 'custom', 'binary': True, 'preserve_origin': True, 'deviation_mm':
                                                 deviation_mm, 'angle_tolerance_deg': 10, 'max_triangles': 1000000}, 'mm')
    facts, found, again, noted = {}, {}, {}, len(notes)
    with read_scope(automation):
        for name, body in bodies.items():
            props = list(com_get(body, 'GetMassProperties', 1.) or [])
            facts[name] = {'volume': float(props[3]) * 1e9 if len(props) > 3 else 0., 'bbox': robust_bbox(body)[0]}

    def checked(name, triangles):
        mesh = inspect_mesh(triangles, facts[name]['volume'], facts[name]['bbox'], deviation_mm)
        sides = excused_extent(automation, bodies[name], mesh, triangles, facts[name]['bbox'])
        if sides:
            from ..extent_excuse import accept
            notes.append(accept(mesh, sides, name))
        return mesh
    with automation._stl_export_scope(model, settings, bodies=bodies, facts=facts) as session:
        for name in bodies:
            triangles = session.cached(name, settings)
            mesh = checked(name, triangles) if triangles is not None else None
            if mesh is not None and mesh['passed']:
                found[name] = np.asarray(triangles, float)
            else:
                again[name] = (triangles, mesh)
    if not again:
        return found, {}
    from .part_window import rebuilt, window_of
    failed = {}
    # SolidWorks writes the STL of a selection from the active document.
    with window_of(automation, model, bodies) as living:
        if rebuilt(living, bodies):
            # What was read before the rebuild is the old shape of the part: all of it again, now that it is in front.
            notes[noted:] = [{'code': 'PART_REBUILT', 'part': os.path.basename(path),
                              'action': 'it follows another part that has changed: SolidWorks rebuilt it when its window '
                                        'opened, and its files hold the new shape. Open the part and save it'}]
            return _meshes(automation, path, model, record, living, deviation_mm, scratch, notes)
        for name, (triangles, mesh) in again.items():
            error = None
            for number, trial in enumerate([settings, *retry_settings(settings, deviation_mm)]):
                if number == 0 and mesh is not None:
                    continue
                target = scratch / f'{uuid.uuid4().hex}.stl'
                try:
                    automation._export_body_stl(model, bodies[name], str(target), trial)
                    tried = np.asarray(automation._load_stl_triangles(str(target), 1000000), float)
                    seen = checked(name, tried)
                except Exception as exc:
                    from .com_utils import is_rpc_disconnect
                    if is_rpc_disconnect(exc) or getattr(exc, 'code', None) == 'OPERATION_CANCELLED':
                        raise
                    error = str(exc)[:200]
                    continue
                if seen['passed']:
                    found[name] = tried
                    break
                if mesh is None:
                    triangles, mesh = tried, seen
            else:
                failed[name] = {'part': os.path.basename(path), 'body': name,
                                **({'inspection': {key: mesh[key] for key in BRIEF if mesh.get(key)}} if mesh else {}),
                                **({'error': error} if error else {}), **_places(triangles, record, name)}
    return found, failed


def _places(triangles, record, name):
    """Where the mesh is open and which components of the program meet there."""
    if triangles is None:
        return {}
    try:
        from .mesh_health import named_places
        places, count = named_places(triangles, record, name)
        return {'places': places[:3], 'place_count': count} if places else {}
    except Exception:
        return {}


def _stand(triangles, down, frame):
    """(triangles as the file holds them, facts): turned onto the print face and put in the middle of the table, or as they
    are in the part."""
    from ..print_project.geometry import orientation, score
    if frame == 'part':
        facts = score(triangles, np.eye(3))
        return triangles, {'height_mm': round(facts['height_mm'], 3)}
    rotation, report = orientation(triangles, down)
    turned = triangles @ rotation.T
    points = turned.reshape(-1, 3)
    low, high = points.min(axis=0), points.max(axis=0)
    return turned - [(low[0] + high[0]) / 2., (low[1] + high[1]) / 2., low[2]], {
        'up': [round(-v, 4) + 0. for v in report['down']], 'up_from': 'given' if down is not None else 'auto',
        'rotation': [[round(float(v), 6) for v in row] for row in rotation],
        **{key: round(float(report[key]), 1) for key in ('contact_mm2', 'overhang_mm2')}}


def _stamp(entry):
    """'2026-12-19_0142' of the version a file was."""
    text = str(entry.get('exported_at') or '')
    return re.sub(r'[T ]', '_', text[:16]).replace(':', '') or 'old'


def _apply(moves, sleep=time.sleep):
    """Carry out renames in order; all of them or none."""
    from .publish import PATIENCE_SEC, busy, rename
    done = []
    try:
        for source, target in moves:
            target.parent.mkdir(parents=True, exist_ok=True)
            rename(source, target, sleep=sleep)
            done.append((source, target))
    except BaseException as exc:
        stuck = []
        for source, target in reversed(done):
            try:
                # The way back of a call that was cancelled: it must not stop for the same request.
                rename(target, source, sleep=sleep, stops=False)
            except Exception:
                stuck.append(str(target))
        if isinstance(exc, OSError) and busy(exc):
            raise ProgramError('PUBLISH_BLOCKED', f'Another program (a slicer, a cloud client) holds {source.name} or its folder '
                               f'and it could not be moved for {PATIENCE_SEC:.0f} s; the folder is as it was. Close the file '
                               'there and call again', held=str(source), os_error=str(exc)[:300],
                               **({'not_moved_back': stuck} if stuck else {})) from exc
        raise


class PrintSet:
    """The folder: what earlier calls wrote, and what this one puts beside or in place of it."""

    def __init__(self, folder, retire):
        self.folder, self.retire = folder, folder / retire
        self.before = (read_set(folder) if folder.is_dir() else None) or {'files': [], 'retired': []}
        self.mine = {entry['file'].lower(): entry for entry in self.before['files']}
        self.taken = set()                      # names of this call, lower case

    def intact(self, entry):
        path = self.folder / entry['file']
        return path.is_file() and path.stat().st_size == entry['size_bytes'] and file_sha(path) == entry['sha256']

    def recorded(self, path, asked):
        """The files an earlier call wrote for the same item of the same part."""
        same = os.path.normcase(path)
        return [entry for entry in self.before['files']
                if os.path.normcase(entry['document_path']) == same and entry.get('asked') == asked]

    def name(self, request, suffix, bodies, frame):
        """The name of a file: given, the one the same bodies had before, or that of the part."""
        same = os.path.normcase(request['path'])
        known = [entry['name'] for entry in self.before['files'] if os.path.normcase(entry['document_path']) == same and
                 entry['bodies'] == sorted(bodies) and entry['frame'] == frame]
        base = request['name'] or Path(request['path']).stem
        plain = leaf_of(base if suffix is None else f'{base}_{suffix}')
        return plain if request['name'] or not known or plain in known else known[0]

    def take(self, name, request, adopt):
        """Reserve a file name; FOREIGN_FILE when something else stands there."""
        if name.lower() in self.taken:
            raise ProgramError('DUPLICATE_NAME', f'Two files of this call would be {name}.stl: give items a name',
                               name=name, document_path=request['path'])
        self.taken.add(name.lower())
        path = self.folder / f'{name}.stl'
        if path.exists() and path.name.lower() not in self.mine and not adopt:
            raise ProgramError('FOREIGN_FILE', f'{path} was not written by export_print_set. adopt=true moves such files to '
                               f'{self.retire.name} like old versions; or give the item another name', path=str(path))

    def away(self, path, entry, why, now):
        """((from, to), record) of an old version on its way to the retire folder."""
        stamp = _stamp(entry) if entry else datetime.datetime.fromtimestamp(path.stat().st_mtime).strftime('%Y-%m-%d_%H%M')
        target, number = self.retire / f'{path.stem}_{stamp}.stl', 2
        while target.exists() or str(target).lower() in self.taken:
            target, number = self.retire / f'{path.stem}_{stamp}_{number}.stl', number + 1
        self.taken.add(str(target).lower())
        kept = {key: entry[key] for key in ('name', 'document_path', 'bodies', 'revision', 'native_sha256', 'sha256', 'size_bytes',
                                            'exported_at', 'frame', 'shape', 'quantity') if key in entry} if entry else {
            'name': path.stem, 'sha256': file_sha(path), 'size_bytes': path.stat().st_size, 'written_by': 'another program'}
        if entry and not self.intact(entry):
            kept.update(sha256=file_sha(path), size_bytes=path.stat().st_size, changed_by='another program')
        return (path, target), {**kept, 'file': f'{self.retire.name}/{target.name}', 'retired_at': now, 'why': why}

    def foreign(self, written):
        ours = {*self.mine, *(f'{name.lower()}.stl' for name in written), MANIFEST}
        return [item.name for item in sorted(self.folder.iterdir()) if item.is_file() and item.name.lower() not in ours]


def _write_set(folder, files, retired):
    from .. import __version__
    from .runtime import atomic_json_write
    atomic_json_write(str(folder / MANIFEST), {
        'schema': SCHEMA, 'mcp_version': __version__, 'updated_at': datetime.datetime.now().isoformat(timespec='seconds'),
        'unit': 'mm', 'frame': 'print: turned onto its print face, the long side along X, the lowest point at z = 0, the middle '
                               'at x = y = 0; part: as in the part', 'files': files, 'retired': retired[-MAX_RETIRED:]})


def _short(rows):
    """The rows of a large set without what is the same in nearly all of them (98 files of a real one took 24 KB)."""
    if len(rows) <= MANY:
        return rows, {}
    usual = {'quantity': 1, 'fits_table': True}
    return [{key: value for key, value in row.items() if not (key in usual and value == usual[key]) and
             not (key == 'part' and value == row['name'])} for row in rows], \
        {'left_out_of_files': 'quantity 1, fits_table true, a part of the same name as the file'}


def _advice(rows, table):
    """The warnings of the files of a call, one of each kind with the files it is about, the worst first."""
    found = []
    rows = sorted(rows, key=lambda row: -(row.get('overhang_mm2') or 0.))
    small = [{'name': row['name'], 'contact_mm2': row['contact_mm2']} for row in rows
             if row.get('contact_mm2') is not None and row['contact_mm2'] < SMALL_CONTACT_MM2]
    small.sort(key=lambda row: row['contact_mm2'])
    hanging = [{'name': row['name'], 'overhang_mm2': row['overhang_mm2'], **({'supports': row['print']['supports']} if
                (row.get('print') or {}).get('supports') else {})} for row in rows
               if (row.get('overhang_mm2') or 0.) >= SUPPORTED_MM2]
    large = [{'name': row['name'], 'size_mm': row['size_mm']} for row in rows if row.get('fits_table') is False]
    for code, items, action in (
            ('SMALL_CONTACT', small, f'less than {SMALL_CONTACT_MM2:.0f} mm2 stand on the table: another up, or a brim'),
            ('NEEDS_SUPPORT', hanging, 'faces lean out more than 45 degrees: print with supports, or another up '
                                       '(model.print_settings keeps both in the program)'),
            ('LARGER_THAN_TABLE', large, 'larger than the table ' + ' x '.join(
                f'{v:g}' for v in (table or {}).get('size_mm') or [] if v) + ' mm however it is turned')):
        if items:
            found.append({'code': code, 'files': items[:WARNED], **({'count': len(items)} if len(items) > WARNED else {}),
                          'action': action})
    return found


def export_print_set(automation, directory, items=None, assembly=None, parts=None, exclude=None, frame='print', table=None,
                     deviation_mm=.02, retire='Obsolete', retire_others=False, adopt=False, skip_failed=False, dry_run=False):
    """(data, message) of the tool export_print_set."""
    from .cancellation import check as stop_here
    from .part_color import _open
    from .shape_parametric import read_record
    folder = Path(str(directory))
    if not folder.is_absolute() or folder.exists() and not folder.is_dir():
        raise ProgramError('INVALID_PATH', 'directory is the absolute path of a folder', argument='directory')
    if (items is None) == (assembly is None):
        raise ProgramError('INVALID_ARGUMENT', 'give items ([{document_path, body, up, name, quantity}]) or assembly')
    if assembly is not None and (not os.path.isabs(str(assembly)) or not str(assembly).lower().endswith('.sldasm') or
                                 not os.path.isfile(assembly)):
        raise ProgramError('INVALID_PATH', 'assembly is the absolute path of a .SLDASM that exists', argument='assembly')
    if assembly is None and (parts or exclude):
        raise ProgramError('INVALID_ARGUMENT', 'parts and exclude choose among the parts of assembly')
    if frame not in FRAMES:
        raise ProgramError('INVALID_ARGUMENT', 'frame is print or part', argument='frame')
    if isinstance(deviation_mm, bool) or not isinstance(deviation_mm, (int, float)) or not .001 <= deviation_mm <= .5:
        raise ProgramError('INVALID_ARGUMENT', 'deviation_mm is 0.001 to 0.5', argument='deviation_mm')
    if not isinstance(retire, str) or not retire or leaf_of(retire) != retire or retire.startswith('.'):
        raise ProgramError('INVALID_ARGUMENT', 'retire is the name of a folder inside directory', argument='retire')
    table = table_of(table)
    shelf, now = PrintSet(folder, retire), datetime.datetime.now().isoformat(timespec='seconds')
    progress = getattr(getattr(automation, '_runtime', None), 'record_progress', None)
    say = lambda phase, **facts: progress(phase, **facts) if progress is not None else None
    opened, records, notes = [], {}, []
    active = automation.app.ActiveDoc if automation.app is not None else None
    active = str(automation._get_doc_path(active) or '') if active is not None else ''
    scratch = None

    def record_of(path, model):
        key = os.path.normcase(path)
        if key not in records:
            model = model if model is not None else _open(automation, path, opened)
            records[key] = (model, read_record(model))
        return records[key]
    try:
        requests, left = (_requests(items), []) if assembly is None else _of_assembly(automation, assembly, parts, exclude, opened)
        documents = OrderedDict()
        for request in requests:
            documents.setdefault(os.path.normcase(request['path']), []).append(request)
        states, dirty, written = {}, [], {}
        for entry in shelf.before['files']:
            written.setdefault(os.path.normcase(entry['document_path']), {})[entry['native_sha256']] = entry['revision']
        for index, (key, group) in enumerate(documents.items()):
            stop_here('the next part')
            say('print_set_state', completed=index, total=len(documents), part=os.path.basename(group[0]['path']))
            states[key] = _state(automation, group[0]['path'], group[0]['model'], record_of, written.get(key))
            if states[key].get('dirty'):
                dirty.append(group[0]['path'])
        if dirty:
            raise ProgramError('DOCUMENT_DIRTY', 'Save these parts first, the print files would not be what they hold: ' +
                               ', '.join(os.path.basename(path) for path in dirty[:12]), documents=dirty,
                               recommended_actions=[{'tool': 'expert_tools', 'arguments': {
                                   'action': 'call', 'name': 'save_document', 'arguments': {'document_path': path}}}
                                   for path in dirty[:6]])
        keep, todo = [], []
        for key, group in documents.items():
            state = states[key]
            for request in group:
                asked = {'bodies': request['bodies'], 'up': request['up'], 'name': request['name'], 'frame': frame,
                         'deviation_mm': deviation_mm, 'rules': state['rules'] if frame == 'print' else
                         (state['rules'] or {}).get('groups')}
                asked = json.loads(json.dumps(asked))
                found = shelf.recorded(request['path'], asked)
                same = [entry for entry in found if state['revision'] == entry['revision'] or state['sha'] == entry['native_sha256']]
                if found and len(same) == len(found) and all(shelf.intact(entry) for entry in found):
                    for entry in found:
                        shelf.take(entry['name'], request, True)
                        keep.append({**entry, 'quantity': request['quantity'], 'native_sha256': state['sha']})
                else:
                    of_part = [entry for entry in shelf.before['files'] if os.path.normcase(entry['document_path']) == key]
                    todo.append((request, asked, state, 'not in the folder yet' if not of_part else 'the part changed' if all(
                        entry['revision'] != state['revision'] for entry in of_part) else 'asked for in another way' if not found
                        else 'its file was changed or is gone'))
        if dry_run:
            return ({'directory': str(folder), 'to_write': [{'part': Path(request['path']).stem, 'reason': reason,
                                                             'quantity': request['quantity']} for request, _, _, reason in todo],
                     'unchanged': [entry['name'] for entry in keep], **({'left_out': left[:LISTED]} if left else {})},
                    f'{len(todo)} part(s) to write, {len(keep)} file(s) as they are now; nothing was written')
        planned = []
        for request, asked, state, _ in todo:   # every name is known before the first mesh is made
            model, record = record_of(request['path'], request['model'])
            for item in _planned(automation, request, model, record):
                name = shelf.name(request, item['suffix'], item['bodies'], frame)
                shelf.take(name, request, adopt)
                planned.append({**item, 'name': name, 'request': request, 'asked': asked, 'state': state, 'model': model,
                                'record': record})
        if planned:
            folder.mkdir(parents=True, exist_ok=True)
            scratch = folder / f'.solidworks-mcp-print-{uuid.uuid4().hex[:8]}'
            scratch.mkdir()
        made, failed = _make(automation, planned, frame, deviation_mm, table, scratch, now, notes, stop_here, say, opened)
        if failed and not skip_failed:
            raise ProgramError('STL_VALIDATION_FAILED', 'Nothing was written: the mesh of ' + ', '.join(
                f"{item['part']}:{item['body']}" for item in failed[:8]) + ' is not closed or not as large as its solid. '
                'skip_failed=true writes the others', failed=failed[:20])
        return _publish(shelf, made, keep, failed, left, retire_others, table, now, notes)
    finally:
        if scratch is not None:
            shutil.rmtree(scratch, ignore_errors=True)
        for path in reversed(opened):
            doc = automation.open_document_at(path)
            if doc is not None and not bool(com_get(doc, 'GetSaveFlag', default=False)):
                automation.close_document(document_path=path)
        if active and os.path.isfile(active):
            automation._keep_active(active, os.path.basename(active))


def _make(automation, planned, frame, deviation_mm, table, scratch, now, notes, stop_here, say, opened):
    """(entries with the staged file of each, failures) of the files a call writes."""
    from .. import __version__
    from ..mesh_cleanup import write_binary_stl
    from .hand_edits import before_delivery
    made, failed, documents, changed = [], [], OrderedDict(), []
    for item in planned:
        documents.setdefault(os.path.normcase(item['request']['path']), []).append(item)
    for index, group in enumerate(documents.values()):
        path, model, record = group[0]['request']['path'], group[0]['model'], group[0]['record']
        stop_here(f'the print files of {os.path.basename(path)}')
        say('print_set', completed=index, total=len(documents), part=os.path.basename(path))
        changed += [{'part': Path(path).stem, **{key: value for key, value in told.items() if key not in ('code', 'message')}}
                    for told in before_delivery(automation, model, path, group[0]['state'].get('sha'), record)]
        solids = {name: body for item in group for name, body in item['solids'].items()}
        meshes, bad = _meshes(automation, path, model, record, solids, deviation_mm, scratch, notes)
        failed += bad.values()
        for item in group:
            if any(name not in meshes for name in item['bodies']):
                continue
            standing, facts = _stand(np.concatenate([meshes[name] for name in item['bodies']]), item['down'], frame)
            written = np.asarray(standing, np.float32).astype(float)
            shape, staged = Shape(written), scratch / f'{len(made):04d}.stl'
            write_binary_stl(staged, written)
            entry = {'name': item['name'], 'file': f"{item['name']}.stl", 'quantity': item['request']['quantity'],
                     'document_path': path, 'bodies': sorted(item['bodies']), 'revision': item['state']['revision'],
                     'native_sha256': item['state']['sha'], 'sha256': file_sha(staged), 'size_bytes': staged.stat().st_size,
                     'exported_at': now, 'mcp_version': __version__, 'frame': frame, **facts,
                     'size_mm': [round(float(v), 3) for v in shape.size], 'volume_mm3': round(shape.volume, 3),
                     **({'print': item['print']} if item['print'] else {}), 'asked': item['asked'], 'shape': shape.record()}
            if frame == 'print' and table is not None:
                entry['fits_table'] = fits(written.reshape(-1, 3)[:, :2], shape.size[2], table)
            made.append((entry, staged))
        if path in opened:                      # one part at a time, not all of a large set
            doc = automation.open_document_at(path)
            if doc is not None and not bool(com_get(doc, 'GetSaveFlag', default=False)):
                automation.close_document(document_path=path)
                opened.remove(path)
    if changed:
        notes.append({'code': 'PART_CHANGED_BY_HAND', 'parts': changed[:WARNED],
                      **({'count': len(changed)} if len(changed) > WARNED else {}),
                      'action': 'the files are these parts as they stand, which is not what their shape programs say: the next edit '
                                'of a program stops at the changes or takes them back'})
    return made, failed


def _publish(shelf, made, keep, failed, left, retire_others, table, now, notes):
    """Put the staged files in place, the versions they replace into the retire folder, and answer."""
    moves, retired, files, rows = [], [], list(keep), []
    held = {entry['file'].lower() for entry in keep}
    failing = {(item['part'].lower(), item['body']) for item in failed}
    for entry, staged in made:
        old, target = shelf.mine.get(entry['file'].lower()), shelf.folder / entry['file']
        row = {key: entry[key] for key in ('name', 'quantity', 'size_mm', 'volume_mm3', 'contact_mm2', 'overhang_mm2', 'print',
                                           'fits_table') if key in entry}
        row['part'] = Path(entry['document_path']).stem
        held.add(entry['file'].lower())
        if old and shelf.intact(old) and old.get('asked', {}).get('up') == entry['asked']['up'] and \
                compare(Shape.recorded(entry['shape']), Shape.recorded(old['shape']))[0] == 'same':
            # The part was saved or rebuilt, its shape is what lies there: the file and its time stay.
            files.append({**entry, **{key: old[key] for key in ('sha256', 'size_bytes', 'exported_at', 'shape', 'rotation',
                                                                'size_mm', 'volume_mm3') if key in old}})
            rows.append({**row, 'status': 'unchanged'})
            continue
        if target.exists():
            move, gone = shelf.away(target, old, 'replaced' if old else 'adopted', now)
            moves.append(move)
            retired.append(gone)
        moves.append((staged, target))
        files.append(entry)
        rows.append({**row, 'status': 'replaced' if old else 'new', **({'before': {
            'exported_at': old['exported_at'], 'volume_mm3': old['volume_mm3'], 'size_mm': old['size_mm']}} if old else {})})
    written_bodies = {(os.path.normcase(entry['document_path']), tuple(entry['bodies'])) for entry in files}
    waiting = []
    for entry in shelf.before['files']:
        if entry['file'].lower() in held:
            continue
        path = shelf.folder / entry['file']
        same = (os.path.normcase(entry['document_path']), tuple(entry['bodies'])) in written_bodies
        broken = any((os.path.basename(entry['document_path']).lower(), body) in failing for body in entry['bodies'])
        if not path.exists():
            continue                            # taken away by someone: it is no file of the set any more
        if (same or retire_others) and not broken:
            move, gone = shelf.away(path, entry, 'the same bodies under another name' if same else 'not in this call', now)
            moves.append(move)
            retired.append(gone)
        else:
            files.append(entry)
            waiting.append({'name': entry['name'], **({'outdated': True} if broken else {})})
    _apply(moves)
    files.sort(key=lambda entry: entry['name'].lower())
    if moves or files != shelf.before['files']:
        _write_set(shelf.folder, files, shelf.before['retired'] + retired)
    unchanged = [entry['name'] for entry in keep] + [row['name'] for row in rows if row['status'] == 'unchanged']
    rows = [row for row in rows if row['status'] != 'unchanged']
    foreign = shelf.foreign([entry['name'] for entry in files])
    counts = {status: sum(row['status'] == status for row in rows) for status in ('new', 'replaced')}
    warnings = [*([{'code': 'NOT_WRITTEN', 'files': failed[:20], 'action': 'their meshes failed the checks; an older version that '
                    'stays in the folder is marked outdated'}] if failed else []), *notes, *_advice(rows, table)]
    listed, note = _short(rows)
    data = {'directory': str(shelf.folder), 'manifest': str(shelf.folder / MANIFEST), 'files': listed[:LISTED], **note,
            'counts': {**{key: value for key, value in counts.items() if value}, 'unchanged': len(unchanged)},
            **({'unchanged': unchanged[:LISTED]} if unchanged else {}),
            'set': {'files': len(files), 'pieces': sum(int(entry.get('quantity') or 1) for entry in files)},
            **({'retired': [{key: item[key] for key in ('name', 'file', 'why')} for item in retired][:LISTED]} if retired else {}),
            **({'also_in_the_set': waiting[:LISTED]} if waiting else {}), **({'left_out': left[:LISTED]} if left else {}),
            **({'foreign_files': {'count': len(foreign), 'names': foreign[:12]}} if foreign else {}),
            **({'table': table} if table else {}), **({'warnings': warnings} if warnings else {})}
    words = [f"{counts['new']} new", f"{counts['replaced']} replaced", f'{len(unchanged)} unchanged']
    return data, f"{', '.join(words)} in {shelf.folder.name}" + (f', {len(failed)} not written' if failed else '')
