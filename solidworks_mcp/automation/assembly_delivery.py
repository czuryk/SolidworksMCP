"""export_model of an assembly: STEP of the assembly, one STL per part in
the coordinates of that part (the frame it is printed in), a 3MF of the assembly with colours on request, and a
manifest with the components and parts, published into a new directory in one rename like a part delivery.

Measured on SolidWorks 2026 SP2.1 (12.12.2026, probe p8_export.py): with the system option "save all components of
an assembly in a single file" off, IModelDocExtension.SaveAs3 of an assembly writes one STL per component instance,
"<file> - <component>.STL", in assembly coordinates (40 ms for three parts); the STL of a part loaded invisibly as a
component, saved through its own SaveAs3, wrote the active assembly instead, so a part STL is the STL of its first
instance moved back by the inverse of the component transform. The 3MF of an assembly keeps every part once and
its instances as components with their transforms and the part colours.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from pathlib import Path

from .. import __version__
from ..mesh_acceptance import inspect_mesh
from ..mesh_cleanup import write_binary_stl
from ..shape_program import ProgramError
from .assembly_reading import assembly_health, assembly_revision, component_record, components, transform_array
from .com_utils import com_get, read_scope, typed

STL_PREFIX = 'components'


def _part_coordinates(triangles, array):
    """Triangles of a component STL (assembly mm) in the coordinates of its part: p = R (q - t)."""
    rows = [array[0:3], array[3:6], array[6:9]]
    offset = [v * 1000. for v in array[9:12]]
    moved = []
    for triangle in triangles:
        moved.append(tuple(tuple(sum(rows[i][k] * (point[k] - offset[k]) for k in range(3)) for i in range(3))
                           for point in triangle))
    return moved


def _part_facts(item):
    """(volume mm3, exact box in part coordinates, body count) of the bodies of a component."""
    from .model_inspection import exact_bbox
    got = item.GetBodies3(0, None)
    bodies = [typed(body, 'IBody2') or body for body in list((got[0] if isinstance(got, tuple) else got) or [])]
    volume, boxes = 0., []
    for body in bodies:
        props = list(com_get(body, 'GetMassProperties', 1.0) or [])
        volume += float(props[3]) * 1e9 if len(props) > 3 else 0.
        boxes.append(exact_bbox(body))
    if not boxes:
        return 0., None, 0
    box = {'min': [min(b['min'][i] for b in boxes) for i in range(3)],
           'max': [max(b['max'][i] for b in boxes) for i in range(3)]}
    return volume, box, len(bodies)


def per_body_mesh(automation, doc, part, settings, scratch, deviation_mm):
    """The STL of a part of several bodies checked body by body: (triangles of every body in part coordinates,
    inspection) or None when the bodies cannot be read or written.

    The STL SolidWorks writes for a component holds all its bodies in one mesh. Bodies that touch (an inlay flush in its
    pocket, the stripes of pattern_inlay) share edges and faces there, which the check of one closed mesh rejects
    although every body is closed: the export of the option parts of a game model (6.46.0rc61) found 291 shared edges
    and 6 coincident facets between stripes and arm. Each body comes from one 3MF of the part document
    (NativeStlSession) and is checked against its own volume and exact box."""
    from .build_assembly import find_component
    from .model_inspection import exact_bbox
    from .native_stl import NativeStlSession
    with read_scope(automation):
        found = find_component(doc, part['first'])
        model = com_get(found, 'GetModelDoc2', default=None) if found is not None else None
        bodies = {}
        for body in list(com_get(model, 'GetBodies2', 0, True, default=None) or []) if model is not None else []:
            body = typed(body, 'IBody2') or body
            bodies[str(com_get(body, 'Name'))] = body
    if model is None or len(bodies) < 2:
        return None
    folder = Path(tempfile.mkdtemp(prefix='bodies-', dir=str(scratch)))
    written = {}
    with NativeStlSession(automation, model, settings, bodies=bodies) as session:
        for number, (name, body) in enumerate(bodies.items()):
            target = folder / f'{number:03d}.stl'
            result = session.export(body, str(target))
            if result.get('ok') and target.is_file():
                written[name] = target
    if set(written) != set(bodies):
        return None
    triangles, checks = [], {}
    with read_scope(automation):
        for name, body in bodies.items():
            props = list(com_get(body, 'GetMassProperties', 1.0) or [])
            volume = float(props[3]) * 1e9 if len(props) > 3 else 0.
            mesh = automation._load_stl_triangles(str(written[name]), 1000000)
            checks[name] = inspect_mesh(mesh, volume, exact_bbox(body), deviation_mm)
            triangles.extend(mesh)
    keys = ('passed', 'triangles', 'boundary_edges', 'nonmanifold_edges', 'duplicate_triangles',
            'relative_volume_error')
    return triangles, {'passed': all(check['passed'] for check in checks.values()), 'validated': 'per_body',
                       'triangles': len(triangles),
                       'bodies': {name: {key: check.get(key) for key in keys} for name, check in checks.items()}}


def step_instances(path):
    """Component instances of an assembly STEP: its NEXT_ASSEMBLY_USAGE_OCCURRENCE records."""
    import re
    return len(re.findall(rb'NEXT_ASSEMBLY_USAGE_OCCURRENCE\s*\(', Path(path).read_bytes()))


def step_instances_expected(tree):
    """The NEXT_ASSEMBLY_USAGE_OCCURRENCE records an assembly STEP holds: one per component of the top level and one
    per child of every distinct subassembly (a subassembly used twice is written once: probe a1, a block and two
    instances of a two-part subassembly gave 5). A flexible instance is a definition of its own (the review of
    6.46.0rc33, probe p2 in %TEMP%\\sw-mcp-fixes: with one of the two instances flexible the STEP held 7 records and 6
    product definitions). tree: [(name, key of its document and configuration, children)]."""
    count, seen = 0, set()

    def walk(items, top):
        nonlocal count
        for name, key, children in items:
            if top:
                count += 1
            if children and key not in seen:
                seen.add(key)
                count += len(children)
                walk(children, False)
    walk(tree, True)
    return count


def stl_name(component):
    """The file SaveAs3 writes for one component instance: 'components - <Name2>.STL', a nested 'sub-1/part-1' as
    'sub-1 part-1' (probe a1)."""
    return f"{STL_PREFIX} - {component.replace('/', ' ')}.stl".lower()


def _leaf(stem, used):
    import re
    base = re.sub(r'[^A-Za-z0-9_-]+', '_', stem).strip('_')[:60] or 'Part'
    leaf, suffix = base, 2
    while leaf.casefold() in used:
        leaf, suffix = f'{base}_{suffix}', suffix + 1
    used.add(leaf.casefold())
    return leaf


def _solving(item):
    try:
        return int(com_get(item, 'Solving', default=0) or 0)
    except Exception:
        return 0


def _tree(items):
    """[(name, (path, configuration), children)] of components and what is inside them."""
    tree = []
    for item in items:
        children = [typed(child, 'IComponent2') or child for child in list(com_get(item, 'GetChildren', default=None)
                                                                             or [])]
        name = str(com_get(item, 'Name2', default='') or '')
        key = (str(com_get(item, 'GetPathName', default='') or '').lower(),
               str(com_get(item, 'ReferencedConfiguration', default='') or ''))
        if children and _solving(item) == 1:
            key += ('flexible', name)          # a definition of its own in the STEP
        tree.append((name, key, _tree(children) if children else []))
    return tree


def export_assembly(automation, doc, source, revision, target, staging, progress, checked_file, files,
                    deviation_mm, appearance, expected_bodies):
    """Write the delivery of an assembly into staging; answers what export_model publishes."""
    from .export_options import STEP_APPEARANCE, THREE_MF_APPEARANCE, export_with_preferences, step_colours, \
        user_preferences
    from .model_delivery import DELIVERY_SCHEMA, file_hash, verify_step_units
    from .native_stl import stl_preferences
    if expected_bodies is not None:
        raise ProgramError('INVALID_ARGUMENT', 'expected_bodies names the bodies of a part; an assembly delivers its '
                           'components (get_model_context lists them)')
    with read_scope(automation):
        if not source.is_file() or bool(com_get(doc, 'GetSaveFlag')):
            raise ProgramError('DOCUMENT_DIRTY', 'Save the assembly before exporting it', document=str(source))
        if int(com_get(com_get(doc, 'Extension'), 'NeedsRebuild2')) != 0:
            raise ProgramError('REBUILD_REQUIRED', 'Rebuild and save the assembly before delivery')
        health = assembly_health(automation, doc)
        problems = {key: health[key] for key in ('missing_files', 'suppressed', 'lightweight') if health.get(key)}
        if problems:
            raise ProgramError('ASSEMBLY_NOT_READY', 'Every component must be resolved and its file present before '
                               'export: ' + ', '.join(f'{key} {len(value)}' for key, value in problems.items()),
                               **problems)
        top = components(automation, doc)
        if not top:
            raise ProgramError('ASSEMBLY_NOT_SUPPORTED', 'export_model takes an assembly with at least one component')
        # 6.46.0rc33: subassemblies too. Their parts are delivered once each like the parts of the top level (the
        # nested Transform2 is in the frame of the root: probe p31), the STEP holds a record per top-level component
        # and per child of every distinct subassembly.
        tree = _tree(top)
        expected_instances = step_instances_expected(tree)
        items = [item for item in components(automation, doc, recursive=True)
                 if not list(com_get(item, 'GetChildren', default=None) or [])]
        source_sha = file_hash(source)
        records, parts, by_path = [], {}, {}
        for item in items:
            record = component_record(item, full=True)
            path = record['path']
            key = path.lower()
            if key not in parts:
                volume, box, count = _part_facts(item)
                if not count:
                    raise ProgramError('INVALID_BODY_SET', f"Component {record['name']} has no solid body",
                                       component=record['name'])
                parts[key] = {'file': record['file'], 'path': path, 'configuration': record['configuration'],
                              'instances': [], 'bodies': count, 'volume_mm3': round(volume, 6), 'bbox_mm': box,
                              'first': record['name'], 'array': transform_array(item)}
            parts[key]['instances'].append(record['name'])
            records.append({key_: record[key_] for key_ in ('name', 'file', 'path', 'configuration', 'at', 'rotate',
                                                           'axes', 'fixed') if key_ in record})
            by_path[record['name']] = key
        items = top = None
        # The STEP of an assembly holds every part once and an instance record per component (measured).
        solids = sum(part['bodies'] for part in parts.values())
    progress('step_export')
    if appearance:
        result, applied = export_with_preferences(automation, staging / 'model.step', STEP_APPEARANCE)
    else:
        result, applied = automation.export_file(str(staging / 'model.step')), None
    if not result.get('success'):
        raise ProgramError('STEP_EXPORT_FAILED', result.get('message', 'STEP failed'))
    step = automation._inspect_step(str(staging / 'model.step'))
    step['instances'] = step_instances(staging / 'model.step')
    if step['solid_body_count'] != solids or step['instances'] != expected_instances:
        raise ProgramError('STEP_BODY_MISMATCH', 'The STEP does not hold the bodies of every part once and an '
                           'instance per component', inspection=step, expected_solids=solids,
                           expected_instances=expected_instances)
    if appearance:
        step['appearance'] = {**step_colours(staging / 'model.step'), 'options': applied}
    step['unit'] = verify_step_units(staging / 'model.step')
    checked_file('model.step', 'step', step)
    if appearance:
        progress('3mf_export')
        three = staging / 'model.3mf'
        result, applied3 = export_with_preferences(automation, three, THREE_MF_APPEARANCE)
        if not result.get('success') or not three.is_file():
            raise ProgramError('3MF_EXPORT_FAILED', result.get('message', '3MF export failed'))
        checked_file('model.3mf', '3mf', {'options': applied3})
    progress('stl_components', components=len(records))
    settings = automation._resolve_stl_settings({'quality': 'custom', 'binary': True, 'preserve_origin': True,
                                                 'deviation_mm': deviation_mm, 'angle_tolerance_deg': 10,
                                                 'max_triangles': 1000000}, 'mm')
    scratch = Path(tempfile.mkdtemp(prefix='.solidworks-mcp-assembly-stl-', dir=str(staging.parent)))
    try:
        with user_preferences(automation.app, {**stl_preferences(settings), 'swSTLComponentsIntoOneFile': False}):
            saved = (typed(doc, 'IModelDoc2') or doc).Extension.SaveAs3(
                str(scratch / f'{STL_PREFIX}.stl'), 0, 1, None, None, 0, 0)
        written = {path.name.lower(): path for path in scratch.iterdir()}
        used = set()
        for key, part in sorted(parts.items(), key=lambda entry: entry[1]['file'].lower()):
            name = stl_name(part['first'])
            if name not in written:
                raise ProgramError('STL_EXPORT_FAILED', f"SolidWorks wrote no STL for {part['first']}",
                                   written=sorted(written)[:24], saveas=str(saved))
            progress('stl_validation', part=part['file'])
            raw = automation._load_stl_triangles(str(written[name]), 1000000)
            # The STL of a component of several bodies carried one extra triangle whose three corners are one point
            # (measured on SW2026): it holds no geometry and is dropped; any other degenerate triangle stays a defect.
            kept = [triangle for triangle in raw
                    if not (tuple(map(float, triangle[0])) == tuple(map(float, triangle[1])) ==
                            tuple(map(float, triangle[2])))]
            triangles = _part_coordinates(kept, part['array'])
            mesh = inspect_mesh(triangles, part['volume_mm3'], part['bbox_mm'], deviation_mm)
            if len(kept) != len(raw):
                mesh['point_triangles_dropped'] = len(raw) - len(kept)
            per_body = None
            if not mesh['passed'] and part['bodies'] > 1:
                # Bodies that touch fail the check of one mesh; every body closed on its own is a valid part STL.
                per_body = per_body_mesh(automation, doc, part, settings, scratch, deviation_mm)
                if per_body is not None and per_body[1]['passed']:
                    merged = {key: mesh.get(key) for key in ('nonmanifold_edges', 'split_edges', 'nonmanifold_vertices',
                                                             'duplicate_triangles')}
                    triangles, mesh = per_body[0], {**per_body[1], 'merged_mesh': merged}
            leaf = _leaf(Path(part['file']).stem, used)
            relative = f'stl/{leaf}.stl'
            (staging / 'stl').mkdir(exist_ok=True)
            write_binary_stl(staging / relative, triangles)
            if not mesh['passed']:
                raise ProgramError('STL_VALIDATION_FAILED', f"The mesh of {part['file']} failed structural checks",
                                   part=part['file'], inspection=mesh,
                                   **({'per_body': per_body[1]} if per_body is not None else {}))
            checked_file(relative, 'stl', mesh)
            files[-1]['part'] = part['file']
            part['stl'] = relative
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    if assembly_revision(automation, doc) != revision or file_hash(source) != source_sha:
        raise ProgramError('EXPORT_SOURCE_CHANGED', 'The assembly changed during export; delivery was not published')
    table = [{key: part[key] for key in ('file', 'path', 'configuration', 'bodies', 'volume_mm3', 'stl')}
             | {'instances': len(part['instances']), 'components': part['instances']}
             for part in sorted(parts.values(), key=lambda entry: entry['file'].lower())]
    manifest = {'schema': DELIVERY_SCHEMA, 'kind': 'assembly', 'mcp_version': __version__,
                'source': {'path': str(source), 'sha256': source_sha, 'revision': revision},
                'unit': 'mm', 'files': files, 'components': records, 'parts': table, 'stl_settings': settings,
                'stl_frame': 'part: every STL lies in the coordinates of its part, the frame it is printed in; '
                             'components give the placement of each instance',
                'acceptance': {'status': 'EXPORT_VALIDATED', 'mesh_structure': 'PASS',
                               'interference': 'NOT_CHECKED', 'shape_likeness': 'NOT_CHECKED'}}
    (staging / 'manifest.json').write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding='utf-8')
    return manifest, [{key: part[key] for key in ('file', 'stl')} | {'instances': len(part['instances'])}
                      for part in sorted(parts.values(), key=lambda entry: entry['file'].lower())]
