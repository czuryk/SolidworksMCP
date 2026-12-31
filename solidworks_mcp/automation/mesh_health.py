"""Is the mesh of a body just built closed? The check export_model does, right after create and edit.

A cutter corner on a groove crossing, or two cutter corners 0.0002 mm apart, build a
body the kernel accepts and whose mesh keeps an edge of four facets. The answer said success and the export refused the
part minutes later. The check writes the meshes the export writes, tries the tessellations the export tries, and
reports only what all of them leave broken, with the place and the components there."""

from __future__ import annotations

import time

from ..mesh_places import defect_places, name_places, topology_defects
from .com_utils import com_get

DEVIATION_MM = .02           # The chord deviation of export_model.


def _settings(automation, deviation_mm):
    return automation._resolve_stl_settings({'quality': 'custom', 'binary': True, 'preserve_origin': True,
                                             'deviation_mm': deviation_mm, 'angle_tolerance_deg': 10,
                                             'max_triangles': 1000000}, 'mm')


def body_topology(triangles):
    """The topology defects of one mesh, {} when it is closed: inspect_mesh without the native volume and extents."""
    import numpy as np
    from ..mesh_acceptance import inspect_mesh
    flat = np.asarray(triangles, float).reshape(-1, 3)
    box = {'min': flat.min(axis=0).tolist(), 'max': flat.max(axis=0).tolist()}
    checked = inspect_mesh(triangles, 0., box, DEVIATION_MM)
    return {**topology_defects(checked), **({'split_edges': checked['split_edges']} if checked.get('split_edges')
                                            else {})}


def open_bodies(automation, doc, bodies, deviation_mm=DEVIATION_MM):
    """[{'body', the defect counts, 'places', 'place_count'}] of the bodies {name: IBody2} no tessellation closes.

    A part an assembly has loaded is tried again in a window of its own (part_window)."""
    from .part_window import another_mesh, in_front, rebuilt, window_of
    settings = _settings(automation, deviation_mm)

    def still_open(some):
        """The rows of some {name: (body, its first mesh, the defects of it)} that every other tessellation leaves."""
        rows = []
        for name, (body, first, defects) in some.items():
            mesh, trial, error = another_mesh(automation, doc, body, settings, deviation_mm,
                                              lambda triangles: not body_topology(triangles))
            if trial is not None:
                continue
            if first is None:
                if mesh is None:
                    raise error
                first, defects = mesh, body_topology(mesh)
            places, count = defect_places(first)
            rows.append({'body': name, **defects, 'places': places, 'place_count': count})
        return rows
    here, wrong = in_front(automation, doc), {}
    with automation._stl_export_scope(doc, settings, bodies=bodies) as session:
        for name, body in bodies.items():
            # A body the 3MF of the part does not hold is written from its faces, which takes the window of the part.
            first = automation._body_stl_triangles(doc, body, settings) \
                if here or session.cached(name, settings) is not None else None
            defects = body_topology(first) if first is not None else None
            if defects is None or defects:
                wrong[name] = (body, first, defects)
        if here:
            return still_open(wrong)
    if not wrong:
        return []
    with window_of(automation, doc, bodies) as living:
        if rebuilt(living, bodies):
            return open_bodies(automation, doc, living, deviation_mm)       # another shape: all of it again
        with automation._stl_export_scope(doc, settings):
            return still_open(wrong)


def owner_of(native, body):
    """The component a native body belongs to."""
    for name, item in ((native or {}).get('components') or {}).items():
        if body in (item.get('bodies') or []) and not item.get('consumed_by'):
            return name
    return None


def mesh_warning(item, native=None, drafted=None):
    """MESH_NOT_MANIFOLD of one body of open_bodies."""
    component = owner_of(native, item['body'])
    if drafted is not None and component in drafted:
        try:
            name_places(item['places'], drafted[component], drafted.meta.get('owners') or {})
        except Exception:
            pass                    # names are a help; the places stand without them
    first = item['places'][0] if item['places'] else {}
    names = first.get('components') or []
    counts = {key: value for key, value in item.items() if key not in ('body', 'places', 'place_count', 'split_edges')}
    split = item.get('split_edges') and item['split_edges'] == item.get('nonmanifold_edges') and \
        not set(counts) - {'nonmanifold_edges', 'nonmanifold_vertices'}
    where = f"at {first['at_mm']}" if first else ''
    return {'code': 'MESH_NOT_MANIFOLD', 'component': component or item['body'], 'body': item['body'], **counts,
            **({'at_mm': first['at_mm']} if first else {}), **({'components': names} if names else {}),
            'places': item['places'], 'place_count': item['place_count'],
            'action': (f"the part is built, but its mesh is not closed {where}"
                       + (f" beside {' and '.join(names[:3])}" if names else '')
                       + ': export_model refuses it (STL_VALIDATION_FAILED). Move the edges that meet there 0.05 mm '
                         'apart or let them overlap by 0.05 mm'
                       + ('; export_model mesh_cleanup="bounded" splits such an edge' if split else ''))}


def named_places(triangles, record, body, limit=5):
    """(places, count) of defect_places with the components of the program beside them; record: the part record."""
    places, count = defect_places(triangles, limit)
    program = (record or {}).get('program')
    if places and program:
        try:
            from .shape_service import draft_for_checks
            drafted = draft_for_checks(program)
            component = owner_of((record or {}).get('native'), body)
            if drafted is not None and component in drafted:
                name_places(places, drafted[component], drafted.meta.get('owners') or {})
        except Exception:
            pass                    # names are a help; the places stand without them
    return places, count


def assembly_meshes(automation, doc, names=None, deviation_mm=DEVIATION_MM):
    """The mesh check of every part of an assembly in one call, each part once whatever its instances are.

    names: only the parts of these components. The parts are read in their own documents, as the export of an
    assembly checks a part of several bodies (assembly_delivery.per_body_mesh)."""
    from .assembly_reading import component_record, components
    from .cancellation import check
    from .com_utils import read_scope, typed
    from .shape_parametric import read_record
    parts = {}
    with read_scope(automation):
        for item in components(automation, doc, recursive=True):
            if list(com_get(item, 'GetChildren', default=None) or []):
                continue
            record = component_record(item, full=True)
            key = (str(record['path']).lower(), record['configuration'])
            part = parts.setdefault(key, {'part': record['file'], 'configuration': record['configuration'],
                                          'components': [], 'item': item})
            part['components'].append(record['name'])
    if names:
        from .assembly_reading import known_names
        names = known_names(doc, names, {name for part in parts.values() for name in part['components']})
        unknown = sorted(set(names) - {name for part in parts.values() for name in part['components']})
        if unknown:
            from ..shape_program import ProgramError
            raise ProgramError('UNKNOWN_COMPONENT', 'The assembly has no component ' + ', '.join(unknown),
                               unknown=unknown)
        parts = {key: part for key, part in parts.items() if set(part['components']) & set(names)}
    rows = []
    for number, part in enumerate(parts.values()):
        check(f"the mesh check of {part['part']}")
        automation._runtime.record_progress('tessellation_check', part=part['part'], index=number, total=len(parts))
        item = part.pop('item')
        row = {'part': part['part'], 'component': part['components'][0], 'instances': len(part['components'])}
        started = time.perf_counter()
        try:
            with read_scope(automation):
                model = com_get(item, 'GetModelDoc2', default=None)
                bodies = {str(com_get(body, 'Name')): typed(body, 'IBody2') or body for body in
                          list(com_get(model, 'GetBodies2', 0, True, default=None) or [])} if model is not None else {}
            if not bodies:
                row.update(passed=None, note='no solid body: a mesh part or an unloaded component')
            else:
                found = open_bodies(automation, model, bodies, deviation_mm)
                row.update(bodies=len(bodies), passed=not found)
                if found:
                    record = read_record(model) if model is not None else None
                    native = (record or {}).get('native')
                    from .shape_service import draft_for_checks
                    drafted = draft_for_checks((record or {}).get('program')) if record else None
                    row['failing'] = [{key: value for key, value in mesh_warning(entry, native, drafted).items()
                                       if key != 'code'} for entry in found]
        except Exception as exc:
            from .com_utils import is_rpc_disconnect
            if is_rpc_disconnect(exc) or getattr(exc, 'code', None) == 'OPERATION_CANCELLED':
                raise
            row.update(passed=None, error=f'{type(exc).__name__}: {exc}'[:300])
        row['elapsed_ms'] = int(round((time.perf_counter() - started) * 1000))
        rows.append(row)
    rows.sort(key=lambda row: (row['passed'] is True, row['part'].lower()))
    return {'parts': rows, 'failing': [row['part'] for row in rows if row['passed'] is False],
            'passed': all(row['passed'] is not False for row in rows) and any(row['passed'] for row in rows),
            'deviation_mm': deviation_mm}


def mesh_warnings(automation, doc, native, drafted=None, names=None, report=None):
    """MESH_NOT_MANIFOLD warnings of the bodies of a part just built. names: only these bodies.

    report: a dict that receives what was checked ('checked': the body names, which shape_service.settled_warnings
    takes out of the answer). A check that cannot run says so there and warns about nothing."""
    report = {} if report is None else report
    started = time.perf_counter()
    try:
        bodies = {str(com_get(body, 'Name')): body for body in automation._get_solid_bodies(doc) or []}
        if names is not None:
            bodies = {name: body for name, body in bodies.items() if name in names}
        found = open_bodies(automation, doc, bodies) if bodies else []
        report.update(bodies=len(bodies), closed=not found, checked=sorted(bodies))
        return [mesh_warning(item, native, drafted) for item in found]
    except Exception as exc:
        report.update(skipped=f'{type(exc).__name__}: {exc}'[:300])
        return []
    finally:
        report['elapsed_ms'] = int(round((time.perf_counter() - started) * 1000))
