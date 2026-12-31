"""Which part, and which version of it, lies in a print file.

In the night of 19.12 nobody could say which version of an arm was on the printer: a project of the slicer names its
objects, not their versions. A mesh is known by numbers of its own: volume, surface, second and third moments about its
centre. The third ones tell a left part from its mirrored right one, which agree in all the others. export_print_set
keeps these numbers of every version it wrote in print_set.json; other STL files are measured. No SolidWorks.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import zipfile
from collections import OrderedDict
from itertools import chain
from pathlib import Path
from xml.etree import ElementTree

import numpy as np

from .shape_program import ProgramError

MANIFEST = 'print_set.json'
SCHEMA = 'solidworks-mcp/print-set/v1'
SAME = 2e-6                  # share of volume, surface and moments: one mesh written by two programs
TURNED = 1e-3                # the same in the main axes of the mesh, which noise turns a little
CLEARLY = 10.                # a turned mesh agrees this much better in its main axes than in its own coordinates
NEAR = .03                   # further apart it is another part
MAX_FILES, MAX_BYTES, DEPTH = 500, 2_000_000_000, 3
LISTED = 150
UNITS_MM = {'micron': .001, 'millimeter': 1., 'centimeter': 10., 'inch': 25.4, 'foot': 304.8, 'meter': 1000.}
SECOND = ((0, 0), (1, 1), (2, 2), (0, 1), (0, 2), (1, 2))
THIRD = ((0, 0, 0), (1, 1, 1), (2, 2, 2), (0, 0, 1), (0, 0, 2), (0, 1, 1), (1, 1, 2), (0, 2, 2), (1, 2, 2), (0, 1, 2))
SIGNS = [(x, y, z) for x in (1, -1) for y in (1, -1) for z in (1, -1)]
OBJECT = re.compile(rb'<object\b([^>]*)>(.*?)</object>', re.S)
ROWS = {'vertex': (b'x', b'y', b'z'), 'triangle': (b'v1', b'v2', b'v3')}
COMPONENT = re.compile(rb'<component\b([^>]*?)/?>')
ITEM = re.compile(rb'<item\b([^>]*?)/?>')
_measured = OrderedDict()    # {(path, size, time): Shape} of STL files


def _signed(value, digits=10):
    return float(f'{float(value):.{digits}g}')


class Shape:
    """The numbers a closed mesh is known by, in the coordinates it is written in."""

    def __init__(self, triangles):
        triangles = np.asarray(triangles, float).reshape(-1, 3, 3)
        points = triangles.reshape(-1, 3)
        self.triangles, self.count = triangles, len(triangles)
        low, high = points.min(axis=0), points.max(axis=0)
        self.size, middle = high - low, (low + high) / 2.
        a, b, c = (triangles[:, i] - middle for i in range(3))
        six = np.einsum('ij,ij->i', a, np.cross(b, c))
        volume = float(six.sum()) / 6.
        self.area = float(np.linalg.norm(np.cross(b - a, c - a), axis=1).sum()) / 2.
        if volume < 0:                          # wound inside out: a mirroring transform
            six, volume = -six, -volume
        self.volume, self._six, self._moments = volume, six, None
        self.centre = middle + ((six[:, None] * (a + b + c)).sum(axis=0) / (24. * volume) if volume > 1e-9 else 0.)

    @classmethod
    def recorded(cls, record):
        """The shape a print set wrote down; its mesh is not needed."""
        shape = cls.__new__(cls)
        shape.triangles, shape.count = None, int(record.get('triangles') or 0)
        shape.volume, shape.area = float(record['volume_mm3']), float(record['area_mm2'])
        shape.size = np.array(record['size_mm'], float)
        second, third = np.zeros((3, 3)), np.zeros((3, 3, 3))
        for (i, j), value in zip(SECOND, record['second']):
            second[i, j] = second[j, i] = value
        for (i, j, k), value in zip(THIRD, record['third']):
            for place in {(i, j, k), (i, k, j), (j, i, k), (j, k, i), (k, i, j), (k, j, i)}:
                third[place] = value
        shape._moments = second, third
        return shape

    @property
    def moments(self):
        """(second, third): the integrals of x_i x_j and of x_i x_j x_k over the solid about its centre."""
        if self._moments is None:
            corners = self.triangles - self.centre
            volume = np.einsum('ij,ij->i', corners[:, 0], np.cross(corners[:, 1], corners[:, 2])) / 6.
            if volume.sum() < 0:
                volume = -volume
            total = corners.sum(axis=1)
            square = np.einsum('nai,naj->nij', corners, corners)
            second = np.einsum('n,nij->ij', volume, square + np.einsum('ni,nj->nij', total, total)) / 20.
            weighted = volume[:, None] * total
            cube = np.einsum('nij,nk->ijk', np.einsum('ni,nj->nij', weighted, total), total)
            mixed = np.einsum('ni,njk->ijk', weighted, square)
            cube += mixed + mixed.transpose(1, 0, 2) + mixed.transpose(1, 2, 0)
            for corner in range(3):
                own = corners[:, corner]
                cube += 2. * np.einsum('nij,nk->ijk', np.einsum('n,ni,nj->nij', volume, own, own), own)
            self._moments = second, cube / 120.
        return self._moments

    def record(self):
        second, third = self.moments
        return {'volume_mm3': _signed(self.volume), 'area_mm2': _signed(self.area),
                'size_mm': [round(float(v), 4) for v in self.size], 'triangles': self.count,
                'second': [_signed(second[place]) for place in SECOND], 'third': [_signed(third[place]) for place in THIRD]}


def _framed(shape):
    """(principal second moments, third moments in the main axes, whether the axes are certain) of a shape."""
    second, third = shape.moments
    values, axes = np.linalg.eigh(second)
    if np.linalg.det(axes) < 0:
        axes = axes * np.array([1., 1., -1.])
    certain = min(values[1] - values[0], values[2] - values[1]) > 2e-3 * max(values[2], 1e-12)
    return values, np.einsum('ijk,ia,jb,kc->abc', third, axes, axes, axes), certain


def compare(shape, other):
    """(state, largest difference as a share): 'same', 'turned' (the mesh itself stands another way), 'mirrored', 'near'
    (another version or another tessellation) or None for another part."""
    if min(shape.volume, other.volume) <= 1e-9:
        return None, 1.
    coarse = max(abs(shape.volume - other.volume) / other.volume, abs(shape.area - other.area) / max(other.area, 1e-12))
    if coarse > NEAR:
        return None, coarse
    (second, third), (second_other, third_other) = shape.moments, other.moments
    spread = max(float(np.trace(second_other)), 1e-12)
    cubed = other.volume * (spread / other.volume) ** 1.5
    here = max(coarse, float(np.abs(second - second_other).max()) / spread, float(np.abs(third - third_other).max()) / cubed)
    if here <= SAME:
        return 'same', here
    values, turned, certain = _framed(shape)
    values_other, turned_other, certain_other = _framed(other)
    about = max(coarse, float(np.abs(values - values_other).max()) / spread)
    found = {}
    for signs in SIGNS:
        flipped = turned * np.einsum('i,j,k->ijk', signs, signs, signs)
        off = max(about, float(np.abs(flipped - turned_other).max()) / cubed)
        proper = signs[0] * signs[1] * signs[2] > 0
        found[proper] = min(off, found.get(proper, math.inf))
    if coarse <= 5 * SAME and min(found.values()) <= min(TURNED, here / CLEARLY):
        return ('turned', found[True]) if found[True] <= found[False] else ('mirrored', found[False])
    if about <= 5 * SAME and not (certain and certain_other):
        return 'turned', about                 # a square or round part: its main axes are nobody's choice
    return ('near', min(here, *found.values())) if min(here, *found.values()) <= NEAR else (None, here)


def _matrix(text, scale):
    """4 x 4 (points as columns) of a transform of a 3MF, its shift in mm."""
    matrix = np.eye(4)
    if text:
        values = [float(v) for v in text.split()]
        if len(values) == 12:
            matrix[:3, :3] = np.array(values[:9]).reshape(3, 3).T
            matrix[:3, 3] = np.array(values[9:]) * scale
    return matrix


def _attributes(text):
    return {key.decode(): value.decode('utf-8', 'replace') for key, value in
            re.findall(rb'([\w:.-]+)\s*=\s*"([^"]*)"', text)}


def _rows(content, tag, kind):
    """The three numbers of every vertex or triangle of a mesh, as an array of three columns."""
    count = len(re.findall(rb'<%s\s' % tag.encode(), content))
    block = re.search(rb'<%s\b[^>]*>(.*?)</' % (b'vertices' if tag == 'vertex' else b'triangles'), content, re.S)
    if not count or block is None:
        return np.zeros((0, 3), kind)
    plain = block.group(1).replace(b'<' + tag.encode(), b' ')
    for name in ROWS[tag]:
        plain = plain.replace(name + b'="', b' ')
    if re.search(rb'[a-df-zA-DF-Z_]', plain) is None:
        found = np.fromstring(plain.translate(bytes.maketrans(b'"/<>\r\n\t', b'       ')), dtype=float, sep=' ')
        if len(found) == 3 * count:
            return found.reshape(-1, 3).astype(kind)
    # Painted supports, seams and colours stand in the same tags.
    pattern = rb'<%s\s[^>]*?' % tag.encode() + rb'[^>]*?'.join(rb'\b%s="([^"]+)"' % name for name in ROWS[tag])
    return np.array(b' '.join(chain.from_iterable(re.findall(pattern, content))).split(), dtype=float).reshape(
        -1, 3).astype(kind)


def _model(data):
    """{'objects': {id: {'name', 'mesh': (vertices, faces) | 'parts': [(path, id, matrix)]}}, 'items': [(id, matrix)]}."""
    head = re.search(rb'<model\b[^>]*>', data)
    scale = UNITS_MM.get(_attributes(head.group(0)).get('unit', 'millimeter') if head else 'millimeter', 1.)
    objects = {}
    for match in OBJECT.finditer(data):
        given, content = _attributes(match.group(1)), match.group(2)
        entry = {'name': given.get('name')}
        if b'<mesh' in content:
            entry['mesh'] = _rows(content, 'vertex', float) * scale, _rows(content, 'triangle', np.int64)
        else:
            entry['parts'] = [(item.get('p:path'), item.get('objectid'), _matrix(item.get('transform'), scale))
                              for item in map(_attributes, COMPONENT.findall(content))]
        objects[given.get('id')] = entry
    build = re.search(rb'<build\b[^>]*>(.*?)</build>', data, re.S)
    items = [(item.get('objectid'), _matrix(item.get('transform'), scale))
             for item in map(_attributes, ITEM.findall(build.group(1) if build else b''))]
    return {'objects': objects, 'items': items}


def _settings(archive, names):
    """({object id: name}, {object id: {part id: (name, kind)}}, {object id: [plate numbers]}) of a Bambu or Orca project."""
    called, parts, plates = {}, {}, {}
    if 'Metadata/model_settings.config' not in names:
        return called, parts, plates
    try:
        root = ElementTree.fromstring(archive.read('Metadata/model_settings.config'))
    except ElementTree.ParseError:
        return called, parts, plates
    meta = lambda item, key: next((entry.get('value') for entry in item.findall('metadata') if entry.get('key') == key), None)
    for item in root.iterfind('object'):
        called[item.get('id')] = meta(item, 'name')
        parts[item.get('id')] = {part.get('id'): (meta(part, 'name'), part.get('subtype') or 'normal_part')
                                 for part in item.findall('part')}
    for number, plate in enumerate(root.iterfind('plate')):
        for instance in plate.findall('model_instance'):
            plates.setdefault(meta(instance, 'object_id'), []).append(int(meta(plate, 'plater_id') or number + 1))
    return called, parts, plates


def read_3mf(path):
    """[{'object', 'copies', 'plates', 'scale', 'mirrored', 'parts': [{'part', 'triangles', 'placed'}]}] of a 3MF: every mesh
    in its own coordinates (triangles) and as it sits in its object (placed)."""
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        main = '3D/3dmodel.model' if '3D/3dmodel.model' in names else next(
            (name for name in names if name.lower().endswith('.model')), None)
        if main is None:
            raise ProgramError('MESH_EMPTY', f'{Path(path).name} holds no 3D model', path=str(path))
        models = {main: _model(archive.read(main))}
        called, listed, plates = _settings(archive, set(names))

        def meshes(where, ident, matrix, depth=0):
            if where not in models:
                models[where] = _model(archive.read(where))
            entry = models[where]['objects'].get(ident)
            if entry is None or depth > 8:
                return []
            if 'mesh' in entry:
                return [(ident, entry['name'], *entry['mesh'], matrix)]
            return [found for child_where, child, local in entry['parts'] for found in
                    meshes((child_where or where).lstrip('/'), child, matrix @ local, depth + 1)]
        placed = OrderedDict()
        for ident, matrix in models[main]['items']:
            placed.setdefault(ident, []).append(matrix)
        objects = []
        for ident, matrices in placed.items():
            known, parts = listed.get(ident) or {}, []
            for part, name, vertices, faces, local in meshes(main, ident, np.eye(4)):
                label, kind = known.get(part, (name, 'normal_part'))
                if kind != 'normal_part' or not len(faces):
                    continue                    # modifiers, blockers and negative volumes are no printed parts
                parts.append({'part': label or name or part, 'triangles': vertices[faces],
                              'placed': (vertices @ local[:3, :3].T + local[:3, 3])[faces]})
            if not parts:
                continue
            linear = matrices[0][:3, :3]
            scale = [round(float(v), 4) for v in np.linalg.norm(linear, axis=0)]
            entry = models[main]['objects'].get(ident) or {}
            objects.append({'object': called.get(ident) or entry.get('name') or parts[0]['part'], 'copies': len(matrices),
                            'plates': sorted(set(plates.get(ident) or [])), 'parts': parts,
                            **({'scale': scale} if max(abs(v - 1.) for v in scale) > 1e-3 else {}),
                            **({'mirrored': True} if np.linalg.det(linear) < 0 else {})})
    return objects


def _mesh_shape(path):
    """The shape of an STL file, kept while the file stays as it is."""
    from .automation.mesh_import import load_triangles
    facts = path.stat()
    key = (str(path).lower(), facts.st_size, facts.st_mtime_ns)
    if key not in _measured:
        _measured[key] = Shape(load_triangles(path))
        _measured[key].moments
        _measured[key].triangles = None
        while len(_measured) > MAX_FILES:
            _measured.popitem(last=False)
    _measured.move_to_end(key)
    return _measured[key]


def read_set(folder):
    """The print set of a folder, or None; PRINT_SET_UNREADABLE when print_set.json is something else."""
    file = Path(folder) / MANIFEST
    if not file.is_file():
        return None
    try:
        found = json.loads(file.read_text(encoding='utf-8'))
        if found['schema'] != SCHEMA or not all(isinstance(found.get(key), list) for key in ('files', 'retired')):
            raise ValueError('another schema')
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ProgramError('PRINT_SET_UNREADABLE', f'{file} is not a print set of this server: {exc}'[:300],
                           path=str(file)) from None
    return found


def file_sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _walk(folder, depth):
    """Files of a folder and its subfolders; the ones that begin with a dot are left out, and folders that may not be
    read."""
    try:
        items = sorted(folder.iterdir())
    except OSError:
        return
    for item in items:
        if item.name.startswith('.'):
            continue
        if item.is_dir():
            if depth > 1:
                yield from _walk(item, depth - 1)
        elif item.is_file():
            yield item


def library(directories):
    """([{'name', 'file', 'state', 'shape', …}], sets) of the STL files below some folders: the ones of print sets with what
    is written about them, versions whose file is gone as well, others by their own mesh."""
    known, sets, files = [], [], []
    for folder in directories:
        for item in _walk(folder, DEPTH):
            if item.name == MANIFEST:
                found = read_set(item.parent)
                sets.append((item.parent, found))
            elif item.suffix.lower() == '.stl':
                files.append(item)
    files = list(OrderedDict((str(item).lower(), item) for item in files).values())
    size = sum(item.stat().st_size for item in files)
    if len(files) > MAX_FILES or size > MAX_BYTES:
        raise ProgramError('TOO_MANY_FILES', f'{len(files)} STL files of {size / 1e9:.1f} GB lie there: name the folders of the '
                           'parts in directories', files=len(files))
    listed = set()
    for folder, found in sets:
        for state, entries in (('current', found['files']), ('retired', reversed(found['retired']))):
            for entry in entries:
                path = folder / entry['file']
                there = path.is_file()
                if there and file_sha(path) != entry['sha256']:
                    continue                    # changed since by another program: measured like any other file
                listed.add(str(path).lower())
                known.append({'name': entry['name'], 'file': str(path), 'state': state, 'shape': Shape.recorded(entry['shape']),
                              **({} if there else {'file_gone': True}),
                              **{key: entry[key] for key in ('exported_at', 'revision', 'document_path', 'quantity')
                                 if entry.get(key) is not None}})
    unread = []
    for item in files:
        if str(item).lower() in listed:
            continue
        try:
            known.append({'name': item.stem, 'file': str(item), 'state': 'file', 'shape': _mesh_shape(item)})
        except ProgramError as exc:
            unread.append({'file': str(item), 'reason': exc.code})
    return known, sets, unread


def _difference(shape, other):
    return {'volume_mm3': round(shape.volume - other.volume, 3),
            'size_mm': [round(float(a - b), 3) for a, b in zip(shape.size, other.size)]}


def find(shape, known):
    """The entry of the library a mesh is, or the nearest one: {'state', 'name', 'file', …}."""
    ranks = {'same': 0, 'turned': 1, 'mirrored': 2, 'near': 3}
    states = {'current': 0, 'retired': 1, 'file': 2}
    found = []
    for index, entry in enumerate(known):
        how, off = compare(shape, entry['shape'])
        if how is not None:
            found.append((ranks[how], off if how == 'near' else states[entry['state']], index, how, off, entry))
    if not found:
        return {'state': 'unknown'}
    _, _, _, how, off, entry = min(found, key=lambda item: item[:3])
    answer = {'state': entry['state'], **{key: entry[key] for key in
              ('name', 'file', 'exported_at', 'revision', 'document_path', 'file_gone') if key in entry}}
    if how == 'mirrored':
        answer = {'state': 'unknown', 'mirror_image_of': entry['name'], 'file': entry['file']}
    elif how == 'near':
        # Not this version: another state of the part or another tessellation of it.
        answer = {'state': 'unknown', 'nearest': entry['name'], 'nearest_state': entry['state'], 'file': entry['file'],
                  'differs_by': _difference(shape, entry['shape'])}
    elif how == 'turned':
        answer['mesh_turned'] = True
    others = [item[5]['name'] if item[5]['state'] != 'retired' else Path(item[5]['file']).stem for item in found
              if item[3] == 'same' and item[5] is not entry]
    if how == 'same' and others:
        answer['also'] = sorted(set(others))[:6]
    return answer


def _objects(file):
    if file.suffix.lower() == '.3mf':
        try:
            objects = read_3mf(file)
        except (zipfile.BadZipFile, KeyError, ValueError) as exc:
            raise ProgramError('MESH_READ_FAILED', f'{file.name} could not be read as a 3MF: {exc}'[:300],
                               path=str(file)) from None
        if not objects:
            raise ProgramError('MESH_EMPTY', f'{file.name} holds no meshes: a sliced file keeps the tool paths only, give the '
                               'project it was sliced from', path=str(file))
        return objects
    from .automation.mesh_import import load_triangles
    triangles = load_triangles(file)
    return [{'object': file.stem, 'copies': 1, 'plates': [], 'parts': [{'part': file.stem, 'triangles': triangles,
                                                                       'placed': triangles}]}]


def _home(file):
    """Where to look when no folder is named: the folder of the file, or the print set that moved the file aside."""
    if not (file.parent / MANIFEST).is_file():
        try:
            retired = (read_set(file.parent.parent) or {}).get('retired') or ()
        except ProgramError:
            retired = ()
        if any(entry['file'].lower() == f'{file.parent.name}/{file.name}'.lower() for entry in retired):
            return file.parent.parent
    return file.parent


def identify_print(file, directories=None):
    """(data, message): which parts and which versions of them lie in a project of the slicer, a 3MF or an STL."""
    file = Path(str(file))
    if not file.is_absolute() or not file.is_file():
        raise ProgramError('INVALID_PATH', f'file: an absolute path of a file that exists, not {str(file)!r}')
    if file.suffix.lower() not in ('.3mf', '.stl'):
        raise ProgramError('INVALID_ARGUMENT', 'file is a .3mf (a project of the slicer too) or an .stl', argument='file')
    folders = [Path(str(item)) for item in directories or [_home(file)]]
    for folder in folders:
        if not folder.is_absolute() or not folder.is_dir():
            raise ProgramError('INVALID_PATH', f'directories: absolute paths of folders that exist, not {str(folder)!r}')
    objects = _objects(file)
    known, sets, unread = library(folders)
    # An STL is no answer to the question what it is; one of a print set is, with what the set wrote about it.
    known = [entry for entry in known if entry['state'] != 'file' or Path(entry['file']) != file]
    project = file.suffix.lower() == '.3mf'
    rows, printed = [], {}
    for item in objects:
        head = {'object': item['object'], **({'copies': item['copies']} if item['copies'] > 1 else {}),
                **{key: item[key] for key in ('plates', 'scale', 'mirrored') if item.get(key)}}
        parts, found = item['parts'], []
        if len(parts) > 1:                      # one STL of several bodies, taken apart by the slicer
            whole = Shape(np.concatenate([part['placed'] for part in parts]))
            together = find(whole, known)
            if together['state'] != 'unknown':
                found = [(head, whole, together)]
        for part in parts if not found else ():
            shape = Shape(part['triangles'])
            found.append(({**head, **({'part': part['part']} if len(parts) > 1 else {})}, shape, find(shape, known)))
        for row, shape, answer in found:
            rows.append({**row, 'volume_mm3': round(shape.volume, 3), 'size_mm': [round(float(v), 3) for v in shape.size],
                         **answer})
            if answer['state'] == 'current':
                printed[answer['file'].lower()] = printed.get(answer['file'].lower(), 0) + item['copies']
    counts = {state: sum(row['state'] == state for row in rows) for state in ('current', 'retired', 'file', 'unknown')}
    compared = []
    for folder, found in sets if project else ():       # one part is not a set with parts missing
        here = {entry['name']: printed.get(str(folder / entry['file']).lower(), 0) for entry in found['files']}
        if not any(here.values()) and len(sets) > 1:
            continue
        missing = [name for name, count in here.items() if not count]
        other = [{'name': entry['name'], 'in_file': here[entry['name']], 'wanted': entry['quantity']} for entry in found['files']
                 if here[entry['name']] and here[entry['name']] != entry.get('quantity', 1)]
        compared.append({'directory': str(folder), 'files': len(here), **({'not_in_file': missing[:LISTED]} if missing else {}),
                         **({'quantity_differs': other[:LISTED]} if other else {})})
    old = [f"{row['name']} of {row['exported_at'][:16].replace('T', ' ')}" if row.get('exported_at') else row['name']
           for row in rows if row['state'] == 'retired']
    words = [f'{counts[key]} {label}' for key, label in (('current', 'as they are now'), ('file', 'as in an STL file'),
                                                         ('unknown', 'not known')) if counts[key]]
    if old:
        words.append(f"{len(old)} old version(s): {', '.join(old[:6])}")
    seen = {str(row.get('file')).lower() for row in rows if row['state'] != 'unknown'}
    others = [Path(entry['file']).name for entry in known if entry['state'] == 'file' and entry['file'].lower() not in seen] \
        if project else []
    data = {'file': str(file), 'objects': rows[:LISTED], 'object_count': len(rows),
            'counts': {key: value for key, value in counts.items() if value},
            'directories': [str(folder) for folder in folders], 'versions_known': len(known),
            **({'print_sets': compared} if compared else {}), **({'other_stl_files': others[:LISTED]} if others else {}),
            **({'unread': unread[:20]} if unread else {})}
    return data, f"{len(rows)} mesh(es): {', '.join(words)}"
