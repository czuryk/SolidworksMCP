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


def _component_bodies(item):
    got = item.GetBodies3(0, None)
    return [typed(body, 'IBody2') or body for body in list((got[0] if isinstance(got, tuple) else got) or [])]


def _part_facts(item):
    """(volume mm3, exact box in part coordinates, body count) of the bodies of a component."""
    from .model_inspection import robust_bbox
    bodies = _component_bodies(item)
    volume, boxes = 0., []
    for body in bodies:
        props = list(com_get(body, 'GetMassProperties', 1.0) or [])
        volume += float(props[3]) * 1e9 if len(props) > 3 else 0.
        # GetExtremePoint alone missed the extreme of a spline ring by 0.04 mm.
        boxes.append(robust_bbox(body)[0])
    if not boxes:
        return 0., None, 0
    box = {'min': [min(b['min'][i] for b in boxes) for i in range(3)],
           'max': [max(b['max'][i] for b in boxes) for i in range(3)]}
    return volume, box, len(bodies)


def excused_extent(automation, doc, part, mesh, triangles):
    """The sides where the mesh of a part reaches beyond the native box although it is right, or None."""
    from ..extent_excuse import excuse, only_the_box
    from .build_assembly import find_component
    from .model_inspection import nearest_face
    if not only_the_box(mesh):
        return None
    with read_scope(automation):
        found = find_component(doc, part['first'])
        bodies = _component_bodies(found) if found is not None else []

        def distance(point):
            measured = [answer['distance_mm'] for answer in (nearest_face(body, point) for body in bodies) if answer]
            return min(measured) if measured else None
        return excuse(mesh, triangles, part['bbox_mm'], distance)


def source_changed(file):
    """EXPORT_SOURCE_CHANGED of a part its own window has rebuilt."""
    return ProgramError('EXPORT_SOURCE_CHANGED', f'{file} follows another part that has changed: SolidWorks rebuilt it during '
                        'the export; delivery was not published. Save that part and export again', part=file)


def per_body_mesh(automation, doc, part, settings, scratch, deviation_mm, files=None):
    """The STL of a part of several bodies checked body by body: (triangles of every body in part coordinates,
    inspection) or None when the bodies cannot be read or written.

    The STL SolidWorks writes for a component holds all its bodies in one mesh. Bodies that touch (an inlay flush in its
    pocket, the stripes of pattern_inlay) share edges and faces there, which the check of one closed mesh rejects
    although every body is closed: the export of the option parts of a game model (6.46.0rc61) found 291 shared edges
    and 6 coincident facets between stripes and arm. Each body comes from one 3MF of the part document
    (NativeStlSession) and is checked against its own volume and exact box; one that fails gets the other tessellations
    export_model tries for a part, in the window of the part.

    files: a dict that gets {part path: {body: its STL in scratch}} of these meshes, for the print project."""
    from .build_assembly import find_component
    from .model_inspection import robust_bbox
    from .native_stl import NativeStlSession
    from .part_window import another_mesh, rebuilt, told, window_of
    with read_scope(automation):
        found = find_component(doc, part['first'])
        model = com_get(found, 'GetModelDoc2', default=None) if found is not None else None
        bodies = {}
        for body in list(com_get(model, 'GetBodies2', 0, True, default=None) or []) if model is not None else []:
            body = typed(body, 'IBody2') or body
            bodies[str(com_get(body, 'Name'))] = body
    if model is None or not bodies:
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

    def checked(body, mesh):
        props = list(com_get(body, 'GetMassProperties', 1.0) or [])
        volume = float(props[3]) * 1e9 if len(props) > 3 else 0.
        return inspect_mesh(mesh, volume, robust_bbox(body)[0], deviation_mm)
    meshes, checks = {}, {}
    with read_scope(automation):
        for name, body in bodies.items():
            meshes[name] = automation._load_stl_triangles(str(written[name]), 1000000)
            checks[name] = checked(body, meshes[name])
    wrong = {name: bodies[name] for name, check in checks.items() if not check['passed']}
    if wrong:
        with window_of(automation, model, wrong) as living, automation._stl_export_scope(model, settings):
            if rebuilt(living, wrong):
                raise source_changed(part.get('file'))
            for name, body in living.items():
                mesh, trial, _ = another_mesh(automation, model, body, settings, deviation_mm,
                                              lambda found, body=body: checked(body, found)['passed'])
                if trial is not None:
                    meshes[name], checks[name] = mesh, {**checked(body, mesh), 'retessellated': told(trial)}
                    write_binary_stl(written[name], mesh)
    if files is not None:
        files[part['path']] = written
    triangles = [triangle for name in bodies for triangle in meshes[name]]
    keys = ('passed', 'triangles', 'boundary_edges', 'nonmanifold_edges', 'duplicate_triangles',
            'relative_volume_error', 'retessellated')
    return triangles, {'passed': all(check['passed'] for check in checks.values()), 'validated': 'per_body',
                       'triangles': len(triangles),
                       'bodies': {name: {key: check.get(key) for key in keys if key in check or key != 'retessellated'}
                                  for name, check in checks.items()}}


def part_places(automation, doc, part, triangles):
    """{'places', 'place_count'} where the mesh of a part is open, with the components of its program there."""
    try:
        from .build_assembly import find_component
        from .mesh_health import named_places
        from .shape_parametric import read_record
        with read_scope(automation):
            found = find_component(doc, part['first'])
            model = com_get(found, 'GetModelDoc2', default=None) if found is not None else None
            record = read_record(model) if model is not None else None
        bodies = [name for item in ((record or {}).get('native') or {}).get('components', {}).values()
                  if not item.get('consumed_by') for name in item.get('bodies') or []]
        places, count = named_places(triangles, record, bodies[0] if len(bodies) == 1 else None)
        return {'places': places, 'place_count': count} if places else {}
    except Exception:
        return {}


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


def write_step(automation, staging, progress, checked_file, appearance, solids, expected_instances):
    """model.step of the assembly in staging, checked: the bodies of every part once and an instance per component."""
    from .export_options import STEP_APPEARANCE, export_with_preferences, step_colours
    from .model_delivery import verify_step_units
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


def not_written(automation, part, written, saved):
    """STL_EXPORT_FAILED of a part SolidWorks wrote neither with the assembly nor alone, with the state of its memory:
    SaveAs3 answered success and wrote nothing with 45 documents open and 8.2 GB held; a restart helped."""
    try:
        from .session_identity import solidworks_memory
        memory = {key: value for key, value in (solidworks_memory() or {}).items()
                  if key in ('solidworks_private_gb', 'open_documents', 'commit_available_gb', 'warning')}
    except Exception:
        memory = {}
    held = f" (it holds {memory['solidworks_private_gb']:g} GB)" if memory.get('solidworks_private_gb') else ''
    return ProgramError('STL_EXPORT_FAILED', f"SolidWorks wrote no STL for {part['first']}, neither with the assembly "
                        f'nor from the part alone, although it reported success. It does that when it runs short of '
                        f'memory{held}: restart SolidWorks and export again', part=part['file'],
                        component=part['first'], written=sorted(written)[:24], saveas=str(saved), memory=memory,
                        memory_suspected=True)


def export_assembly(automation, doc, source, revision, target, staging, progress, checked_file, files,
                    deviation_mm, appearance, expected_bodies, step=True, warnings=None, body_folder=None, body_files=None):
    """Write the delivery of an assembly into staging; answers what export_model publishes.

    body_folder, body_files: where the meshes of parts checked body by body stay, and a dict that says which is where
    ({part path: {body: file}}), for the print project."""
    from ..extent_excuse import accept
    from .export_options import THREE_MF_APPEARANCE, export_with_preferences, user_preferences
    from .model_delivery import DELIVERY_SCHEMA, file_hash
    from .native_stl import stl_preferences
    if expected_bodies is not None:
        raise ProgramError('INVALID_ARGUMENT', 'expected_bodies names the bodies of a part; an assembly delivers its '
                           'components (get_model_context lists them)')
    if not source.is_file():
        raise ProgramError('DOCUMENT_DIRTY', 'Save the assembly before exporting it', document=str(source))
    from .document_refresh import refuse_unsaved
    refuse_unsaved(automation, doc, source, 'Save the assembly before exporting it')
    from .same_name import refuse_mixed
    refuse_mixed(doc, source)
    with read_scope(automation):
        if int(com_get(com_get(doc, 'Extension'), 'NeedsRebuild2')) != 0:
            # Only a rebuild of parts was done and saved by refuse_unsaved: something of its own waits here, a
            # component a script moved (that leaves no save flag) or a feature.
            from .assembly_build import dirty_reason
            try:
                reason, facts = dirty_reason(automation, doc, str(source))
            except Exception:
                reason, facts = 'unknown', {}
            moved = facts.get('components_moved') or []
            raise ProgramError('REBUILD_REQUIRED', 'Rebuild and save the assembly before delivery' +
                               (f" (moved since its program placed them: {', '.join(moved[:6])})" if moved else ''),
                               document=str(source), dirty_reason=reason, **facts)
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
        refused = []
        used = set()
        for key, part in sorted(parts.items(), key=lambda entry: entry[1]['file'].lower()):
            name = stl_name(part['first'])
            progress('stl_validation', part=part['file'])
            per_body = None
            if name in written:
                raw = automation._load_stl_triangles(str(written[name]), 1000000)
                # The STL of a component of several bodies carried one extra triangle whose three corners are one point
                # (measured on SW2026): it holds no geometry and is dropped; any other degenerate triangle stays a
                # defect.
                kept = [triangle for triangle in raw
                        if not (tuple(map(float, triangle[0])) == tuple(map(float, triangle[1])) ==
                                tuple(map(float, triangle[2])))]
                triangles = _part_coordinates(kept, part['array'])
                mesh = inspect_mesh(triangles, part['volume_mm3'], part['bbox_mm'], deviation_mm)
                if len(kept) != len(raw):
                    mesh['point_triangles_dropped'] = len(raw) - len(kept)
                sides = excused_extent(automation, doc, part, mesh, triangles)
                if sides:
                    (warnings if warnings is not None else []).append(accept(mesh, sides, part['file']))
            else:
                # SaveAs3 answered success and wrote no file; the part alone, body by body, before giving up.
                alone = per_body_mesh(automation, doc, part, settings, body_folder or scratch, deviation_mm, body_files)
                if alone is None:
                    raise not_written(automation, part, written, saved)
                per_body = alone
                triangles, mesh = alone[0], {**alone[1], 'written_alone': True}
            if not mesh['passed'] and per_body is None:
                # Bodies that touch fail the check of one mesh; every body closed on its own is a valid part STL.
                per_body = per_body_mesh(automation, doc, part, settings, body_folder or scratch, deviation_mm,
                                         body_files)
                if per_body is not None and per_body[1]['passed']:
                    merged = {key: mesh.get(key) for key in ('nonmanifold_edges', 'split_edges', 'nonmanifold_vertices',
                                                             'duplicate_triangles')}
                    triangles, mesh = per_body[0], {**per_body[1], 'merged_mesh': merged}
            leaf = _leaf(Path(part['file']).stem, used)
            relative = f'stl/{leaf}.stl'
            (staging / 'stl').mkdir(exist_ok=True)
            write_binary_stl(staging / relative, triangles)
            if not mesh['passed']:
                # Every bad part with its places, not the first one alone.
                refused.append({'part': part['file'], 'component': part['first'], 'inspection': mesh,
                                **part_places(automation, doc, part, triangles),
                                **({'per_body': per_body[1]} if per_body is not None else {})})
                continue
            checked_file(relative, 'stl', mesh)
            files[-1]['part'] = part['file']
            part['stl'] = relative
        if refused:
            names = ', '.join(item['part'] for item in refused)
            raise ProgramError('STL_VALIDATION_FAILED', f'The mesh of {names} failed structural checks',
                               **refused[0], **({'parts': refused} if len(refused) > 1 else {}))
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    # The STL come first. A STEP of 200 MB was written before the STL failed, and was lost with it.
    if step:
        write_step(automation, staging, progress, checked_file, appearance, solids, expected_instances)
    if appearance:
        progress('3mf_export')
        three = staging / 'model.3mf'
        result, applied3 = export_with_preferences(automation, three, THREE_MF_APPEARANCE)
        if not result.get('success') or not three.is_file():
            raise ProgramError('3MF_EXPORT_FAILED', result.get('message', '3MF export failed'))
        checked_file('model.3mf', '3mf', {'options': applied3})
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
                               'interference': 'NOT_CHECKED', 'shape_likeness': 'NOT_CHECKED',
                               **({} if step else {'step': 'NOT_REQUESTED'})},
                **({'warnings': warnings} if warnings else {})}
    (staging / 'manifest.json').write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding='utf-8')
    return manifest, [{key: part[key] for key in ('file', 'stl')} | {'instances': len(part['instances'])}
                      for part in sorted(parts.values(), key=lambda entry: entry['file'].lower())]
