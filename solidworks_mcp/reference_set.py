"""Several meshes as one reference of compare_mesh; COM-free.

A part glued from the halves of a kit had to be compared with a joined STL made by a script, and an assembly with one
more; the faces where the halves meet were then reported as differences. reference_meshes takes the meshes as they are,
each with its own transform and, in an assembly, with the component it belongs to.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np

from .shape_program import ProgramError

ITEM_KEYS = frozenset({'path', 'transform', 'component'})
MAX_MESHES = 64
ABSENT_SHARE = .1            # of a mesh covered by the model: below it the part is not in the model
FULL_SHARE = .995
MAX_LISTED = 12


def as_items(value):
    """reference_meshes of the shapes a caller writes: a list of paths or items, or {component: path | item}."""
    if isinstance(value, dict):
        return [{**(item if isinstance(item, dict) else {'path': item}), 'component': name}
                for name, item in value.items()]
    if isinstance(value, (list, tuple)):
        return [item if isinstance(item, dict) else {'path': item} for item in value]
    return value


def load(items, transform=None):
    """[{'triangles', 'info', 'component'}] of reference_meshes; the call's transform serves every item without one of
    its own. Every path is read before SolidWorks is touched."""
    from .mesh_compare import load_reference
    items = as_items(items)
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_MESHES:
        raise ProgramError('INVALID_ARGUMENT', f'reference_meshes is a list of 1-{MAX_MESHES} items {{path, transform, '
                                               'component}')
    loaded = []
    for index, item in enumerate(items):
        unknown = set(item) - ITEM_KEYS
        if unknown or not isinstance(item.get('path'), str):
            raise ProgramError('INVALID_ARGUMENT', f'reference_meshes[{index}] is {{path, transform, component}}'
                               + (f'; unknown: {sorted(unknown)}' if unknown else '; path is missing'), item=index)
        component = item.get('component')
        if component is not None and (not isinstance(component, str) or not component):
            raise ProgramError('INVALID_ARGUMENT', f'reference_meshes[{index}].component is the name of a component',
                               item=index)
        triangles, info = load_reference(item['path'], item.get('transform', transform))
        loaded.append({'triangles': triangles, 'info': info, 'component': component})
    return loaded


def matching(name, places):
    """Component names an item means: the component itself (its name in the assembly or in its program), or every
    component of the part of that file name."""
    if name in places:
        return [name]
    called = [component for component, place in places.items() if place.get('name') == name]
    if called:
        return called
    wanted = name.lower()
    for text in (wanted, Path(wanted).stem):
        found = [component for component, place in places.items()
                 if text in (component.lower(), str(place.get('part') or '').lower())]
        if found:
            return found
    return []


def join(loaded, places=None):
    """(triangles, info, parts, entries) of one reference made of the loaded meshes.

    places: {component: {'part': file name, 'matrix': 3x4 rows (mm) or None}} of the compared model; an item with a
    component goes where that component stands (once per component of the part it names). parts: the entry each triangle
    belongs to; entries: [{'path', 'component'?, 'triangles', 'watertight', 'placed'}]."""
    triangles, parts, entries = [], [], []
    for item in loaded:
        entry = {'path': item['info']['path'], 'triangles': item['info']['triangles'],
                 'watertight': item['info']['watertight'], 'transform': item['info']['transform']}
        name = item['component']
        if name is None:
            targets = [(None, None)]
        else:
            if places is None:
                raise ProgramError('INVALID_ARGUMENT', 'reference_meshes[].component places a mesh of an assembly; this '
                                                       'document is one part: leave it out')
            targets = [(found, places[found].get('matrix')) for found in matching(name, places)]
            if not targets:
                entries.append({**entry, 'component': name, 'placed': False})
                continue
        for component, matrix in targets:
            placed = item['triangles']
            if matrix is not None:
                matrix = np.asarray(matrix, float)
                placed = placed @ matrix[:3, :3].T + matrix[:3, 3]
                if np.linalg.det(matrix[:3, :3]) < 0:
                    placed = placed[:, ::-1]
            parts.append(np.full(len(placed), len(entries)))
            triangles.append(placed)
            entries.append({**entry, **({'component': component} if component else {}), 'placed': True})
    if not triangles:
        raise ProgramError('REFERENCE_NOT_PLACED', 'No reference mesh belongs to the model: no component is named '
                           + ', '.join(sorted({entry['component'] for entry in entries})),
                           components=sorted(places or {})[:40])
    info = {'path': [entry['path'] for entry in entries], 'transform': [entry['transform'] for entry in entries],
            'components': [entry.get('component') for entry in entries],
            'triangles': int(sum(len(item) for item in triangles)),
            'watertight': all(entry['watertight'] for entry in entries)}
    return np.vstack(triangles), info, np.concatenate(parts), entries


def coverage(parts, keep, to_model, area, tolerance):
    """{entry index: {'samples', 'covered_share', 'max_mm', 'missing_area_mm2'}}: how much of every mesh the model
    covers. A sample counts as missing when it lies outside the model by more than the tolerance."""
    result = {}
    for index in np.unique(parts):
        values = to_model[keep & (parts == index)]
        if not len(values):
            result[int(index)] = {'samples': 0}
            continue
        missing = values > tolerance
        result[int(index)] = {'samples': int(len(values)), 'covered_share': round(float(1. - missing.mean()), 4),
                              'max_mm': round(float(np.abs(values).max()), 3),
                              'missing_area_mm2': round(float(missing.sum()) * area, 2)}
    return result


def label(entry):
    return entry.get('component') or Path(entry['path']).name


def report(entries, covered, components=None):
    """{'meshes', 'not_in_model', 'incomplete', 'without_reference'?}: what of the reference is not in the model, the
    least covered first. components: the names of the model when every mesh names its own."""
    absent, incomplete, listed = [], [], []
    for index, entry in enumerate(entries):
        numbers = covered.get(index) or {}
        record = {'reference': label(entry), 'path': entry['path'], **numbers}
        listed.append(record)
        if not entry['placed']:
            absent.append({**record, 'reason': 'the model has no such component'})
        elif numbers.get('samples') and numbers['covered_share'] < ABSENT_SHARE:
            absent.append(record)
        elif numbers.get('samples') and numbers['covered_share'] < FULL_SHARE:
            incomplete.append(record)
    incomplete.sort(key=lambda item: item['covered_share'])
    result = {'meshes': len(entries), 'not_in_model': absent, 'incomplete': incomplete, 'all': listed}
    if components is not None and all(entry.get('component') for entry in entries):
        named = {entry['component'] for entry in entries if entry['placed']}
        result['without_reference'] = sorted(set(components) - named)
    return result


def compact(result):
    """report() for the short answer."""
    keys = ('reference', 'covered_share', 'max_mm', 'missing_area_mm2', 'reason')
    short = {'meshes': result['meshes']}
    for name in ('not_in_model', 'incomplete'):
        if result.get(name):
            short[name] = [{key: item[key] for key in keys if key in item} for item in result[name][:MAX_LISTED]]
            if len(result[name]) > MAX_LISTED:
                short[f'{name}_count'] = len(result[name])
    if result.get('without_reference'):
        short['without_reference'] = result['without_reference'][:MAX_LISTED]
        if len(result['without_reference']) > MAX_LISTED:
            short['without_reference_count'] = len(result['without_reference'])
    return short
