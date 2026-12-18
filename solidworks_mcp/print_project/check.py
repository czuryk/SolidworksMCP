"""Read a written Bambu project back and check it on its own:
well-formed parts, ids unique over the package (Bambu Studio looks sub-objects up by id alone), every object on a
plate, inside the usable area of its plate, its bottom on z = 0, the volume of every part as given (1e-4), the
assembled position as given (0.01 mm) and project settings of the right sizes."""

from __future__ import annotations

import json
import math
import zipfile
from xml.etree import ElementTree

import numpy as np

from .geometry import plate_origin

NS = {'m': 'http://schemas.microsoft.com/3dmanufacturing/core/2015/02',
      'p': 'http://schemas.microsoft.com/3dmanufacturing/production/2015/06'}
VOLUME_RELATIVE = 1e-4
POSITION_MM = .01


def matrix_of(text):
    values = [float(v) for v in text.split()]
    matrix = np.eye(4)
    matrix[:3, :3] = np.array(values[:9]).reshape(3, 3).T
    matrix[:3, 3] = values[9:12]
    return matrix


def _volume(vertices, faces):
    a, b, c = vertices[faces[:, 0]], vertices[faces[:, 1]], vertices[faces[:, 2]]
    return float(np.einsum('ij,ij->i', a, np.cross(b, c)).sum() / 6.)


def check_project(path, bed, expected=None):
    """{passed, errors [...], objects, plates, ids} of the project at path. bed: geometry.Bed of the printer;
    expected {part name: {'volume_mm3', 'assembled_box' [[x0, y0, z0], [x1, y1, z1]] (Bambu world, Z up)}}."""
    errors, expected = [], expected or {}
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        parsed = {}
        for name in names:
            if name.endswith(('.model', '.rels', '.xml')) or name == 'Metadata/model_settings.config':
                try:
                    parsed[name] = ElementTree.fromstring(archive.read(name))
                except ElementTree.ParseError as exc:
                    errors.append(f'{name} is not well formed: {exc}')
        try:
            config = json.loads(archive.read('Metadata/project_settings.config'))
        except (KeyError, ValueError) as exc:
            config = {}
            errors.append(f'project settings missing or unreadable: {exc}')
    if errors:
        return {'passed': False, 'errors': errors}
    main, settings = parsed['3D/3dmodel.model'], parsed['Metadata/model_settings.config']
    ids, meshes = [o.get('id') for o in main.iterfind('m:resources/m:object', NS)], {}
    for name, root in parsed.items():
        if not name.startswith('3D/Objects/'):
            continue
        for item in root.iterfind('.//m:object', NS):
            ids.append(item.get('id'))
            vertices = np.array([[float(v.get(a)) for a in 'xyz'] for v in item.iterfind('.//m:vertex', NS)])
            faces = np.array([[int(t.get(a)) for a in ('v1', 'v2', 'v3')] for t in item.iterfind('.//m:triangle', NS)])
            meshes[('/' + name, item.get('id'))] = (vertices, faces)
    duplicates = sorted({i for i in ids if ids.count(i) > 1}, key=lambda v: int(v))
    if duplicates:
        errors.append(f'object ids used twice (Bambu Studio would mix the meshes up): {duplicates[:12]}')
    parts_of = {}
    for item in main.iterfind('m:resources/m:object', NS):
        parts_of[item.get('id')] = [(c.get('{%s}path' % NS['p']), c.get('objectid'),
                                     matrix_of(c.get('transform')) if c.get('transform') else np.eye(4))
                                    for c in item.iterfind('.//m:component', NS)]
    placed = {item.get('objectid'): matrix_of(item.get('transform')) for item in main.iterfind('m:build/m:item', NS)}
    assembled = {item.get('object_id'): matrix_of(item.get('transform'))
                 for item in settings.iterfind('assemble/assemble_item') if item.get('instance_id') is not None}
    info = {}
    for item in settings.iterfind('object'):
        meta = {m.get('key'): m.get('value') for m in item.findall('metadata') if m.get('key')}
        info[item.get('id')] = (meta, [p.find("metadata[@key='name']").get('value') for p in item.findall('part')])
    plates = settings.findall('plate')
    seen, report = set(), []
    for index, plate in enumerate(plates):
        ox, oy = plate_origin(index, len(plates), bed.width, bed.depth)
        for instance in plate.findall('model_instance'):
            object_id = instance.find("metadata[@key='object_id']").get('value')
            seen.add(object_id)
            meta, part_names = info.get(object_id, ({}, []))
            world, problems = [], []
            for (sub, pid, local), part_name in zip(parts_of.get(object_id, []), part_names):
                if (sub, pid) not in meshes:
                    problems.append(f'part {part_name} has no mesh {sub}#{pid}')
                    continue
                vertices, faces = meshes[(sub, pid)]
                points = vertices @ local[:3, :3].T + local[:3, 3]
                volume = abs(_volume(points, faces))
                want = (expected.get(part_name) or {}).get('volume_mm3')
                if want and abs(volume - want) > VOLUME_RELATIVE * want:
                    problems.append(f'volume of {part_name} {volume:.3f} instead of {want:.3f} mm3')
                box = (expected.get(part_name) or {}).get('assembled_box')
                if box is not None and object_id in assembled:
                    a = assembled[object_id]
                    moved = points @ a[:3, :3].T + a[:3, 3]
                    shift = float(np.abs(np.array([moved.min(axis=0), moved.max(axis=0)]) - np.array(box)).max())
                    if shift > POSITION_MM:
                        problems.append(f'assembled position of {part_name} off by {shift:.3f} mm')
                t = placed.get(object_id, np.eye(4))
                world.append(points @ t[:3, :3].T + t[:3, 3])
            if world:
                points = np.vstack(world)
                low, high = points.min(axis=0) - [ox, oy, 0.], points.max(axis=0) - [ox, oy, 0.]
                x0, y0, x1, y1 = bed.usable
                if low[0] < x0 - .01 or high[0] > x1 + .01 or low[1] < y0 - .01 or high[1] > y1 + .01:
                    problems.append(f'outside the usable area: x {low[0]:.1f}..{high[0]:.1f}, '
                                    f'y {low[1]:.1f}..{high[1]:.1f}')
                if abs(low[2]) > .01:
                    problems.append(f'bottom at z {low[2]:.3f}, not on the plate')
            report.append({'plate': index + 1, 'object': meta.get('name'), 'passed': not problems,
                           **({'problems': problems} if problems else {})})
            errors.extend(f"{meta.get('name')}: {problem}" for problem in problems)
    missing = sorted(set(parts_of) - seen)
    if missing:
        errors.append(f'objects on no plate: {missing[:12]}')
    towers = len(config.get('wipe_tower_x') or [])
    if config and towers != len(plates):
        errors.append(f'wipe_tower_x has {towers} entries for {len(plates)} plates')
    return {'passed': not errors, 'errors': errors[:32], 'objects': len(parts_of), 'plates': len(plates),
            'ids_unique': not duplicates, 'checked': report}


def plate_count_columns(count):
    return max(1, int(math.ceil(math.sqrt(count) - 1e-9)))
