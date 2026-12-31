"""Publish a checked saved-part bundle into a new directory in one rename."""
import hashlib
import json
import logging
import re
import shutil
import tempfile
import uuid
from pathlib import Path

from .. import __version__
from ..mesh_acceptance import inspect_mesh
from ..mesh_cleanup import bounded_cleanup, mesh_diagnostics, write_binary_stl
from ..shape_program import ProgramError
from .com_utils import com_get, read_scope, typed
from .model_inspection import inspect_model
from .shape_observation import require_target, geometry_state, ensure_unchanged, document_revision
from .runtime import PhaseTimer

logger = logging.getLogger(__name__)

DELIVERY_SCHEMA = 'solidworks-mcp/model-delivery/v1'


def stl_leaves(names):
    """Stable STL file name per body: derived from the body name, never from body order."""
    leaves, used = {}, set()
    for name in sorted(names):
        base = re.sub(r'[^A-Za-z0-9_-]+', '_', name).strip('_')[:60] or 'Body'
        leaf, suffix = base, 2
        # Names that differ only in stripped characters or case share one file system name.
        while leaf.casefold() in used:
            leaf, suffix = f'{base}_{suffix}', suffix + 1
        used.add(leaf.casefold())
        leaves[name] = leaf
    return leaves


def own_delivery(target):
    """Whether a directory is exactly a delivery this tool published earlier."""
    try:
        manifest = json.loads((target / 'manifest.json').read_text(encoding='utf-8'))
        if manifest.get('schema') != DELIVERY_SCHEMA:
            return False, ['manifest.json has another schema']
        expected = {'manifest.json'} | {str(item['path']).replace('\\', '/') for item in manifest['files']}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False, ['no readable delivery manifest']
    actual = {path.relative_to(target).as_posix() for path in target.rglob('*') if path.is_file()}
    foreign = sorted(actual - expected)
    return not foreign, foreign[:20]


def file_hash(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def verify_step_units(path):
    # This exporter promises millimetres and never changes global SW options.
    # Reject an ambiguous/different native exporter configuration.
    text = Path(path).read_text(encoding='ascii', errors='replace').upper()
    units = re.findall(r'SI_UNIT\s*\(\s*([^,]+)\s*,\s*\.METRE\.\s*\)', text)
    if not units or any(unit.strip() != '.MILLI.' for unit in units):
        raise ProgramError('STEP_UNITS_UNVERIFIED', 'STEP must declare millimetres for every SI length unit')
    if 'CONVERSION_BASED_UNIT' in text and 'LENGTH_UNIT' in text:
        raise ProgramError('STEP_UNITS_UNVERIFIED', 'Mixed conversion-based units require expert inspection')
    return 'mm'


def bbox_location(automation, body, inspection, record):
    """Where a bbox rejection happens: the worst side, the faces and components at the STL and native points.

    Reads the body (one closest-point query per face) only on this failure path.
    """
    worst = (inspection or {}).get('bbox_worst')
    if not worst:
        return None
    location = {key: worst[key] for key in ('axis', 'side', 'delta_mm', 'outward_mm', 'stl_value', 'native_value',
                                            'stl_point', 'native_point') if key in worst}
    location['deltas_mm'] = inspection.get('bbox_deltas_mm')
    on_body = None
    if body is not None:
        try:
            from .model_inspection import nearest_face
            from .shape_parametric import feature_owners
            owners = feature_owners(((record or {}).get('native') or {}).get('ownership'))
            with read_scope(automation):
                at_stl = nearest_face(body, worst['stl_point'], owners)
                at_native = nearest_face(body, worst['native_point'], owners) if worst.get('native_point') else None
            if at_stl:
                location['stl_point_face'] = at_stl
                on_body = at_stl['distance_mm']
                if at_stl.get('component'):
                    location['component'] = at_stl['component']
            if at_native:
                location['native_point_face'] = at_native
                location.setdefault('component', at_native.get('component'))
        except Exception as exc:
            location['face_lookup_error'] = str(exc)[:200]
    from ..mesh_acceptance import classify_bbox_failure
    cause = classify_bbox_failure(worst, inspection.get('bbox_tolerance_mm', .04), on_body)
    if cause:
        location.update(cause)
    return location


def excused_extent(automation, body, mesh, triangles, bbox):
    """The sides where the STL of a body reaches beyond the native box although it is right, or None."""
    from ..extent_excuse import excuse, only_the_box
    from .model_inspection import nearest_face
    if not only_the_box(mesh):
        return None
    try:
        with read_scope(automation):
            def distance(point):
                found = nearest_face(body, point)
                return found['distance_mm'] if found else None
            return excuse(mesh, triangles, bbox, distance)
    except Exception as exc:
        from .com_utils import is_rpc_disconnect
        if is_rpc_disconnect(exc):
            raise
        return None


def stl_attempt(settings, export, mesh):
    """One write of a body STL: how it was written, how long it took, whether it passed."""
    tessellation = (export or {}).get('tessellation') or {}
    return {'selection': tessellation.get('selection', settings.get('selection')),
            'deviation_mm': round(float(settings.get('deviation_mm') or 0.), 5),
            'angle_tolerance_deg': settings.get('angle_tolerance_deg'),
            'facets': tessellation.get('facet_count'),
            'sec': round(float(tessellation.get('elapsed_sec') or 0.), 3),
            'passed': None if mesh is None else bool(mesh.get('passed'))}


def draft_contacts(record, fault):
    """COPLANAR_UNION_CONTACT warnings of the embedded program's draft that involve the faulty components."""
    program = (record or {}).get('program')
    if not program:
        return []
    try:
        from ..shape_checks import program_warnings
        from ..shape_draft import draft_components
        warnings = program_warnings(program, draft_components(program, time_budget=20.))
    except Exception:
        return []
    involved = set(fault.get('involved_components') or fault.get('components') or [])
    contacts = [w for w in warnings if w.get('code') == 'COPLANAR_UNION_CONTACT']
    related = [w for w in contacts if involved & set(w.get('components') or [])]
    return (related or contacts)[:4]


def body_colour(body, fallback=None):
    """'#RRGGBB' most of the surface of a body shows (face colours weighted by area), else fallback (R-03)."""
    totals = {}
    for face in list(com_get(body, 'GetFaces', default=None) or [])[:400]:
        face = typed(face, 'IFace2') or face
        values = list(com_get(face, 'MaterialPropertyValues', default=None) or [])
        if len(values) < 3 or min(float(v) for v in values[:3]) < 0:
            continue
        key = '#%02X%02X%02X' % tuple(int(round(float(v) * 255)) for v in values[:3])
        totals[key] = totals.get(key, 0.) + float(com_get(face, 'GetArea', default=0.) or 0.)
    return max(totals, key=totals.get) if totals else fallback


def delivery_colours(doc, record, bodies, names):
    """{body: '#RRGGBB'} for the print project: the appearance rule of the component that made the body (the program
    record), else the colour of its faces, else the colour of the part."""
    from .appearance import hex_color
    components = ((record or {}).get('native') or {}).get('components') or {}
    by_rule = {}
    for rule in ((record or {}).get('program') or {}).get('appearances') or []:
        if rule.get('bbox') or rule.get('surface_kind'):
            continue
        for name in (components.get(rule['component']) or {}).get('bodies') or [rule['component']]:
            if name in names and (name not in by_rule or rule['component'] == name):
                by_rule[name] = hex_color(rule['rgb']).upper()
    part = list(com_get(doc, 'MaterialPropertyValues', default=None) or [])
    fallback = ('#%02X%02X%02X' % tuple(int(round(float(v) * 255)) for v in part[:3])
                if len(part) >= 3 and min(float(v) for v in part[:3]) >= 0 else None)
    return {name: by_rule.get(name) or body_colour(body, fallback) for name, body in zip(names, bodies)}


def print_request_options(value):
    from ..print_project import PrintError, print_options
    try:
        return print_options(value)
    except PrintError as exc:
        raise ProgramError(exc.code, str(exc), **exc.details) from None


def instance_rules(prefix, rules, components):
    """The print rules and the component map of a part program for one component instance of an assembly: every
    component and body name prefixed (<component>:<name>) so that the instances of a part and the parts stay apart
    in one print project (R-03, the leftover of 6.46.0rc58)."""
    rules = rules or {}
    named = lambda name: f'{prefix}:{name}'
    local = set(components or {}) | {body for members in (components or {}).values() for body in members}
    found = {'settings': {named(name): dict(rule) for name, rule in (rules.get('settings') or {}).items()},
             'groups': [{**rule, 'name': f"{prefix} {rule['name']}",
                         'components': [named(name) for name in rule.get('components') or []]}
                        for rule in rules.get('groups') or []],
             # A replaced body of another part keeps its name here; resolve_replaces names its object.
             'options': [{**rule, 'name': f"{prefix} {rule['name']}",
                          'components': [named(name) for name in rule.get('components') or []],
                          'replaces': [named(name) if name in local else name for name in rule.get('replaces') or []],
                          **({'plate': f"{prefix} {rule['plate']}"} if rule.get('plate') else {})}
                         for rule in rules.get('options') or []]}
    return found, {named(name): [named(body) for body in members] for name, members in (components or {}).items()}


def resolve_replaces(rules, bodies):
    """An option's replaced body of another part (a plain name) as the object of the assembly print it names: the one
    body of that name among the instances, else the name as given."""
    names = [body['name'] for body in bodies]
    for rule in rules.get('options') or []:
        resolved = []
        for name in rule.get('replaces') or []:
            found = [full for full in names if ':' not in name and full.split(':', 1)[-1] == name]
            resolved.append(found[0] if len(found) == 1 else name)
        rule['replaces'] = resolved
    return rules


def placement_matrix(component):
    """Part -> assembly (mm) of a component, a 4x4 array."""
    import numpy as np
    from .assembly_reading import transform_array
    array = transform_array(component)
    placement = np.eye(4)
    placement[:3, :3] = np.array(array[:9]).reshape(3, 3).T
    placement[:3, 3] = np.array(array[9:12]) * 1000.
    return placement


def print_meshes(automation, model, solids, part, delivered, known, folder, settings):
    """({body: STL file}, {body: defects of a mesh nothing closes}) of one part for the print project of an assembly.

    The meshes the delivery has checked are taken as they are: known {body: file} of a part checked body by body,
    delivered, the STL of a part of one body. Written a second time the two side panels of a machine were open in the
    project although the delivery had closed them with a wider angle (acceptance of 6.46.0rc68), and it took three
    minutes more. A part of several bodies whose STL passed as one mesh is written here body by body and checked."""
    from ..mesh_cleanup import write_binary_stl
    from .assembly_delivery import source_changed
    from .mesh_health import body_topology
    from .native_stl import NativeStlSession
    from .part_window import another_mesh, rebuilt, window_of
    if known and set(solids) <= set(known):
        return {name: known[name] for name in solids}, {}
    if len(solids) == 1 and part['bodies'] == 1:
        return {name: delivered for name in solids}, {}
    written = {}
    with NativeStlSession(automation, model, settings, bodies=solids) as session:
        for number, (name, body) in enumerate(solids.items()):
            target = folder / f'{number:03d}.stl'
            result = session.export(body, str(target))
            if result.get('ok') and target.is_file():
                written[name] = target
    missing = sorted(set(solids) - set(written))
    if missing:
        raise ProgramError('STL_EXPORT_FAILED', f"No STL for the bodies {', '.join(missing[:6])} of "
                           f"{part['file']}", part=part['file'], bodies=missing)
    defects = {name: body_topology(automation._load_stl_triangles(str(path), 1000000)) for name, path in written.items()}
    wrong = {name: found for name, found in defects.items() if found}
    if wrong:
        bodies = {name: solids[name] for name in wrong}
        with window_of(automation, model, bodies) as living, automation._stl_export_scope(model, settings):
            if rebuilt(living, bodies):
                raise source_changed(part['file'])
            for name, body in living.items():
                mesh, trial, _ = another_mesh(automation, model, body, settings, settings['deviation_mm'],
                                              lambda triangles: not body_topology(triangles))
                if trial is not None:
                    write_binary_stl(written[name], mesh)
                    del wrong[name]
    return written, wrong


def assembly_print(automation, doc, staging, manifest, options, register, progress, scratch, body_files):
    """R-03 for an assembly, by bodies: every body of every part an object (a print_group of a part program one
    object of its bodies), coloured and ruled by that part's program, once per component instance and placed as it
    for the Assembly view. The meshes lie in part coordinates (print_meshes); scratch is a folder for them, body_files
    the ones export_assembly left there. Before 6.46.0rc60 an assembly gave one object per part, so its multi-colour
    parts had to be delivered one by one."""
    from ..print_project import build_print, safe_leaf
    from .build_assembly import find_component
    from .shape_parametric import read_record
    bodies, rules, components_of, still_open = [], {'settings': {}, 'groups': [], 'options': []}, {}, {}
    for index, part in enumerate(manifest['parts']):
        instances = [name for name in part.get('components') or [] if name]
        with read_scope(automation):
            first = find_component(doc, instances[0]) if instances else None
            model = com_get(first, 'GetModelDoc2', default=None) if first is not None else None
            solids = {}
            for body in list(com_get(model, 'GetBodies2', 0, True, default=None) or []) if model is not None else []:
                body = typed(body, 'IBody2') or body
                solids[str(com_get(body, 'Name'))] = body
            record = read_record(model) if model is not None and solids else None
            colours = delivery_colours(model, record, list(solids.values()), list(solids)) if solids else {}
            placements = {name: placement_matrix(found) for name in instances
                          for found in [find_component(doc, name)] if found is not None}
        if not solids:
            continue
        if progress:
            progress('print_bodies', part=part['file'], bodies=len(solids))
        folder = scratch / f'{index:03d}_{safe_leaf(Path(part["file"]).stem)}'
        written, open_here = print_meshes(automation, model, solids, part, staging / part['stl'], body_files.get(part['path']),
                                          folder, manifest['stl_settings'])
        still_open.update({f"{part['file']}:{name}": found for name, found in open_here.items()})
        program = (record or {}).get('program') or {}
        members = {name: item.get('bodies') or [] for name, item in
                   (((record or {}).get('native') or {}).get('components') or {}).items()}
        for instance in instances:
            if instance not in placements:
                continue
            found, mapped = instance_rules(instance, program.get('print'), members)
            rules['settings'].update(found['settings'])
            rules['groups'] += found['groups']
            rules['options'] += found['options']
            components_of.update(mapped)
            for name in solids:
                bodies.append({'name': f'{instance}:{name}', 'stl': str(written[name]),
                               'colour': colours.get(name), 'placement': placements[instance]})
    resolve_replaces(rules, bodies)
    section = build_print(staging, bodies, options, rules, components_of, Path(manifest['source']['path']).stem,
                          register, progress)
    return {**section, **({'open_meshes': still_open} if still_open else {})}


def export_assembly_delivery(automation, doc, source, revision, target, replacing, deviation_mm, appearance,
                             expected_bodies, timer, print_options=None, step=True):
    """The delivery of an assembly (assembly_delivery.export_assembly) staged and published like a part delivery."""
    from .assembly_delivery import export_assembly
    from .publish import discard, publish
    target.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix='.solidworks-mcp-delivery-', dir=target.parent))
    scratch = Path(tempfile.mkdtemp(prefix='.solidworks-mcp-print-bodies-', dir=target.parent))
    files, committed, stage, warnings, failure, body_files = [], False, 'preflight', [], None, {}

    def progress(label, **details):
        nonlocal stage
        from .cancellation import check
        check(f'the export stage {label}')      # The staging folder goes, the target stays as it was
        stage = label
        timer.start(label)
        automation._runtime.record_progress(label, **details)

    def checked_file(relative, kind, inspection=None):
        path = staging / relative
        entry = {'path': relative, 'kind': kind, 'sha256': file_hash(path), 'size_bytes': path.stat().st_size}
        if inspection is not None:
            entry['inspection'] = inspection
        files.append(entry)

    try:
        manifest, parts = export_assembly(automation, doc, source, revision, target, staging, progress,
                                          checked_file, files, deviation_mm, appearance, expected_bodies, step,
                                          warnings, scratch, body_files)
        if print_options is not None:
            # Print STL of every part and the Bambu Studio project.
            progress('print_project')
            try:
                manifest['print'] = assembly_print(automation, doc, staging, manifest, print_options,
                                                   lambda relative, kind, body: checked_file(relative, kind), progress,
                                                   scratch, body_files)
            except Exception as exc:
                # The print files never block the delivery itself.
                manifest['print'] = {'error': f'{type(exc).__name__}: {exc}'[:300]}
            manifest['files'] = files
            (staging / 'manifest.json').write_text(json.dumps(manifest, indent=2, ensure_ascii=False),
                                                   encoding='utf-8')
        manifest_sha = file_hash(staging / 'manifest.json')
        for item in files:
            if file_hash(staging / item['path']) != item['sha256']:
                raise ProgramError('ARTIFACT_CHANGED', 'A staged file changed')
        progress('atomic_publish')
        told = publish(staging, target, own_delivery if replacing else None)
        committed = True
        automation._runtime.increment('cad_result_files', len(files) + 1)
        return {'status': 'EXPORT_VALIDATED', 'directory': str(target), 'manifest': str(target / 'manifest.json'),
                'manifest_sha256': manifest_sha, 'files': files, 'acceptance': manifest['acceptance'],
                'kind': 'assembly', 'component_count': len(manifest['components']), 'parts': parts,
                **({'print': print_summary(manifest['print'])} if manifest.get('print') else {}),
                'document_path': str(source), 'revision': revision, 'source_preserved': True,
                'replaced_previous_delivery': replacing, 'timings_ms': timer.result(),
                **({'publish': told} if told else {}), **({'warnings': warnings} if warnings else {})}
    except ProgramError as exc:
        failure = exc
        exc.details.update(delivery_committed=committed, partial_files=[item['path'] for item in files],
                           timings_ms=timer.result())
        exc.details.setdefault('stage', stage)
        raise
    except Exception as exc:
        from .com_utils import is_rpc_disconnect
        failure = ProgramError('RPC_CONNECTION_LOST' if is_rpc_disconnect(exc) else 'EXPORT_FAILED', str(exc),
                               com_hresult=getattr(exc, 'hresult', None), stage=stage, delivery_committed=committed,
                               partial_files=[item['path'] for item in files], timings_ms=timer.result())
        raise failure from exc
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
        if not committed and staging.parent == target.parent:
            discard(staging, failure)


DEFAULT_MAX_BODIES, MAX_BODIES_LIMIT = 64, 1000


def print_summary(section):
    """The print section of a delivery answer: the STL count and the project in brief."""
    if section.get('error'):
        return {'error': section['error']}
    project = section.get('project') or {}
    brief = {key: project[key] for key in ('path', 'printer', 'process', 'preview', 'notes', 'skipped', 'code',
                                           'bambu_check') if key in project}
    if project.get('plates'):
        brief['plates'] = [f"{plate['number']}: {plate['name']}" for plate in project['plates']]
        brief['filaments'] = [item['colour'] for item in project.get('filaments') or []]
        if project.get('colours_merged'):
            brief['colours_merged'] = project['colours_merged']
        brief['check'] = project.get('check')
    return {'stl': len(section.get('stl') or []), 'stl_directory': 'print/stl', 'project': brief,
            **({'open_meshes': section['open_meshes']} if section.get('open_meshes') else {})}


def export_model(automation, document_path, expected_revision, directory,
                 expected_bodies=None, deviation_mm=.02, mesh_cleanup='none', diagnostics_directory=None,
                 replace=False, appearance=False, max_bodies=None, print_request=True, step=True):
    """Checked SLDPRT, STEP, per-body STL and manifest published in one rename.

    The STL meshes come from SolidWorks itself: one 3MF of all bodies, split per body, with the
    system STL options set once and restored (native_stl.py). max_bodies (finishing pass, 6.46.0rc27): a part of more
    than 64 bodies is refused as before unless the call raises the limit explicitly (up to 1000): every body is still
    checked and written, the call takes longer. step=False writes no STEP: a delivery for printing.
    """
    from .publish import discard, publish
    if max_bodies is None:
        max_bodies = DEFAULT_MAX_BODIES
    # Print files by default; print=False turns them off.
    print_opts = print_request_options(print_request)
    if isinstance(max_bodies, bool) or not isinstance(max_bodies, int) or not 1 <= max_bodies <= MAX_BODIES_LIMIT:
        raise ProgramError('INVALID_ARGUMENT', f'max_bodies is a whole number 1..{MAX_BODIES_LIMIT}')
    timer = PhaseTimer()
    timer.start('preflight')
    automation._runtime.record_progress('preflight')
    if not isinstance(directory,str) or not Path(directory).is_absolute():
        raise ProgramError('INVALID_PATH','Use a new absolute delivery directory')
    target = Path(directory).resolve()
    replacing = False
    if target.exists():
        if not replace:
            raise ProgramError('OUTPUT_EXISTS','Delivery directory already exists; existing files are preserved',
                               directory=str(target))
        owned, foreign = own_delivery(target) if target.is_dir() else (False, ['not a directory'])
        if not owned:
            raise ProgramError('OUTPUT_EXISTS',
                'replace=true only replaces a delivery published by export_model; this directory is preserved',
                directory=str(target), foreign=foreign)
        replacing = True
    if mesh_cleanup not in {'none', 'bounded'}:
        raise ProgramError('INVALID_ARGUMENT', 'mesh_cleanup must be none or bounded')
    diagnostic_target = None
    if diagnostics_directory is not None:
        if not isinstance(diagnostics_directory, str) or not Path(diagnostics_directory).is_absolute():
            raise ProgramError('INVALID_PATH', 'Use a new absolute diagnostics_directory')
        diagnostic_target = Path(diagnostics_directory).resolve()
        if diagnostic_target.exists():
            raise ProgramError('OUTPUT_EXISTS', 'Diagnostics directory already exists')
        if (diagnostic_target == target or target in diagnostic_target.parents or
                diagnostic_target in target.parents):
            raise ProgramError('INVALID_PATH', 'Delivery and diagnostics directories must be separate')
    else:
        # A rejected STL is kept by default in a new temporary folder; the answer gives its path.
        diagnostic_target = (Path(tempfile.gettempdir()) / 'SolidworksMCP' / 'export-diagnostics' /
                             f"{Path(str(document_path)).stem[:40]}-{uuid.uuid4().hex[:10]}")
    if not isinstance(deviation_mm,(int,float)) or isinstance(deviation_mm,bool) or not .001<=deviation_mm<=.1:
        raise ProgramError('INVALID_ARGUMENT','deviation_mm must be in [.001,.1]')
    if expected_bodies is not None and (not isinstance(expected_bodies,list) or not expected_bodies or
        any(not isinstance(n,str) or not n for n in expected_bodies) or len(set(expected_bodies))!=len(expected_bodies)):
        raise ProgramError('INVALID_ARGUMENT','expected_bodies must contain unique exact body names')
    doc, record, revision = require_target(automation,document_path,expected_revision,allow_current=False,
                                           assembly=True)
    from .assembly_reading import is_assembly
    if is_assembly(doc):
        # STEP, STL per part, 3MF and the table of components and parts.
        return export_assembly_delivery(automation, doc, Path(document_path), revision, target, replacing,
                                        deviation_mm, appearance, expected_bodies, timer, print_opts, step)
    source = Path(document_path)
    # The preflight reads run in one command scope: outside it every COM read of a large part costs
    # 0.1-0.4 s, and this check made 90 % of an export. Its result is cached per revision.
    with read_scope(automation):
        if not source.is_file() or bool(com_get(doc,'GetSaveFlag')):
            raise ProgramError('DOCUMENT_DIRTY','Save manual edits before exporting the native part',
                               document=str(source))
        if int(com_get(doc.Extension,'NeedsRebuild2')) != 0:
            raise ProgramError('REBUILD_REQUIRED','Rebuild and save the source before delivery',
                               document=str(source))
        if com_get(doc,'GetActiveSketch2') is not None:
            raise ProgramError('ACTIVE_SKETCH','Close the active sketch before export')
        state = geometry_state(doc); source_sha=file_hash(source)
        bodies=automation._get_solid_bodies(doc)
        names=[str(com_get(b,'Name')) for b in bodies]
        if not bodies or len(bodies)>max_bodies or len(set(names))!=len(names):
            raise ProgramError('INVALID_BODY_SET',f'Delivery requires 1–{max_bodies} uniquely named solid bodies'
                               + (f' (this part has {len(bodies)}: max_bodies={len(bodies)} delivers them all)'
                                  if len(bodies) > max_bodies and len(bodies) <= MAX_BODIES_LIMIT
                                  and len(set(names)) == len(names) else ''),
                               bodies=len(bodies), max_bodies=max_bodies,
                               unique_names=len(set(names)) == len(names))
        if any(not bool(com_get(b,'Visible')) for b in bodies):
            raise ProgramError('HIDDEN_BODY','Show all intended delivery bodies before export')
        # Measured on SW2026 SP2.1: while a surface body is visible, the STEP holds every body as one
        # shell-based surface model (no MANIFOLD_SOLID_BREP); hidden, the solids are written as solids.
        part=typed(doc,'IPartDoc')
        sheets=[str(com_get(b,'Name')) for b in (part.GetBodies2(1,True) or [])] if part is not None else []
        if sheets:
            raise ProgramError('VISIBLE_SURFACE_BODIES','A visible surface body makes SolidWorks write every '
                               'body of the STEP as one surface model, no solid: hide the surface bodies '
                               '(expert_tools hide_body) and save the part before export',surface_bodies=sheets[:16])
        if expected_bodies is not None and set(names)!=set(expected_bodies):
            raise ProgramError('BODY_SET_MISMATCH','Native body set differs from expected_bodies',actual=names)
        colours = delivery_colours(doc, record, bodies, names) if print_opts is not None else {}
    facts=inspect_model(automation,document_path,revision,precision='delivery',
                        full_facts=max_bodies if max_bodies > DEFAULT_MAX_BODIES else None)
    by_name={b['name']:b for b in facts['bodies']}
    for fact in facts['bodies']:
        if not fact['kernel_health']['passed'] or not fact.get('volume',0)>0:
            from .model_inspection import kernel_faults, fault_action
            with read_scope(automation):
                faulty=[item for item in kernel_faults(automation,doc,(record or {}).get('native',{}).get('ownership'))
                        if item['body']==fact['name']]
            details={'body':fact['name']}
            if faulty:
                details.update(faults=faulty[0], action=fault_action(faulty[0]))
                contacts=draft_contacts(record, faulty[0])
                if contacts:
                    from .model_inspection import prefer_contact_pairs
                    prefer_contact_pairs(faulty[0], contacts)
                    details.update(faults=faulty[0], action=faulty[0]['action'], draft_contacts=contacts)
            raise ProgramError('NATIVE_BODY_INVALID','Native body failed kernel/volume checks: '+fact['name']+
                               (' (faulty faces of '+', '.join(faulty[0]['components'])+')'
                                if faulty and faulty[0]['components'] else ''),**details)
    # A part somebody saved since its last edit is compared whole here.
    from .hand_edits import before_delivery
    timer.start('program_check')
    changed=before_delivery(automation,doc,source,source_sha,record)
    target.parent.mkdir(parents=True,exist_ok=True)
    staging=Path(tempfile.mkdtemp(prefix='.solidworks-mcp-delivery-',dir=target.parent))
    stage='native_copy'; committed=False; failure=None
    files=[]; warnings=changed
    def progress(label,**details):
        nonlocal stage
        from .cancellation import check
        check(f'the export stage {label}')      # The staging folder goes, the target stays as it was
        stage=label;timer.start(label);automation._runtime.record_progress(label,**details)
    leaves=stl_leaves(names)
    def checked_file(relative,kind,inspection=None,body=None):
        path=staging/relative
        entry={'path':relative,'kind':kind,'sha256':file_hash(path),'size_bytes':path.stat().st_size}
        if inspection is not None:entry['inspection']=inspection
        if body is not None:entry['body']=body
        files.append(entry)
    def unchanged():
        with read_scope(automation):
            ensure_unchanged(automation,doc,state)
            if bool(com_get(doc,'GetSaveFlag')) or file_hash(source)!=source_sha or document_revision(doc,record)!=revision:
                raise ProgramError('EXPORT_SOURCE_CHANGED','Source changed during export; delivery was not published')
    def failed_mesh(path, name, triangles, inspection, cleanup_error=None, body=None):
        details = {'body':name, 'inspection':inspection, 'raw_sha256':file_hash(path),
                   'mesh_cleanup':mesh_cleanup, 'diagnostics':mesh_diagnostics(triangles)}
        location = bbox_location(automation, body, inspection, record)
        if location:
            details['location'] = location
        try:
            # Where the mesh is open and which components meet there.
            from .mesh_health import named_places
            places, count = named_places(triangles, record, name)
            if places:
                details['places'], details['place_count'] = places, count
        except Exception:
            pass
        if cleanup_error is not None:
            details['cleanup_error'] = {'code':getattr(cleanup_error,'code','MESH_CLEANUP_FAILED'),
                                        'message':str(cleanup_error),
                                        'details':getattr(cleanup_error,'details',{})}
        if diagnostic_target is not None:
            # Publish a separate failure bundle, never a partial delivery.
            diagnostic_target.parent.mkdir(parents=True, exist_ok=True)
            temporary = Path(tempfile.mkdtemp(prefix='.solidworks-mcp-diagnostics-', dir=diagnostic_target.parent))
            try:
                shutil.copyfile(path, temporary/'raw.stl')
                (temporary/'diagnostics.json').write_text(json.dumps({
                    'status':'EXPORT_REJECTED', 'source_sha256':source_sha, **details}, indent=2), encoding='utf-8')
                if diagnostic_target.exists():
                    raise ProgramError('OUTPUT_EXISTS', 'Diagnostics directory appeared during export')
                temporary.rename(diagnostic_target)
                details['diagnostics_directory'] = str(diagnostic_target)
            except Exception as exc:
                details['diagnostics_write_error'] = str(exc)
            finally:
                if temporary.is_dir() and temporary.parent == diagnostic_target.parent:
                    shutil.rmtree(temporary, ignore_errors=True)
        raise ProgramError('STL_VALIDATION_FAILED', 'Exported mesh failed structural checks', **details)
    user_selection=None
    try:
        progress('native_copy')
        shutil.copyfile(source,staging/'model.SLDPRT')
        checked_file('model.SLDPRT','sldprt',automation._inspect_sldprt(str(staging/'model.SLDPRT')))
        if files[-1]['sha256']!=source_sha:raise ProgramError('NATIVE_COPY_MISMATCH','Native copy differs from source')
        unchanged()
        # STEP, 3MF and STL are written from the whole part with nothing selected: the user's
        # selection is recorded and cleared here and selected again when the export ends.
        from .native_stl import UserSelection, selection_manager
        with read_scope(automation):
            user_selection=UserSelection(doc,selection_manager(doc))
        if step:
            progress('step_export')
            applied=None
            if appearance:
                # AP214 with face/edge properties and appearances: the colours travel with the STEP.
                from .export_options import STEP_APPEARANCE, export_with_preferences
                result,applied=export_with_preferences(automation,staging/'model.step',STEP_APPEARANCE)
            else:
                result=automation.export_file(str(staging/'model.step'))
            if not result.get('success'):raise ProgramError('STEP_EXPORT_FAILED',result.get('message','STEP failed'))
            unchanged()
            found=automation._inspect_step(str(staging/'model.step'))
            if found['solid_body_count']!=len(bodies) or found['closed_shell_count']<len(bodies):
                raise ProgramError('STEP_BODY_MISMATCH','STEP solid/shell count differs from native bodies',
                                   inspection=found)
            if appearance:
                from .export_options import step_colours
                found['appearance']={**step_colours(staging/'model.step'),'options':applied}
            found['unit']=verify_step_units(staging/'model.step');checked_file('model.step','step',found)
        if appearance:
            # 3MF keeps colours per face; its objects are renamed after the bodies they hold.
            progress('3mf_export')
            from .export_options import THREE_MF_APPEARANCE, export_with_preferences, rename_3mf_objects
            three=staging/'model.3mf'
            result,applied3=export_with_preferences(automation,three,THREE_MF_APPEARANCE)
            unchanged()
            if not result.get('success') or not three.is_file():
                raise ProgramError('3MF_EXPORT_FAILED',result.get('message','3MF export failed'))
            naming=rename_3mf_objects(three,{fact['name']:fact['bbox'] for fact in facts['bodies']})
            checked_file('model.3mf','3mf',{'options':applied3,**naming})
        settings=automation._resolve_stl_settings({'quality':'custom','binary':True,'preserve_origin':True,
            'deviation_mm':deviation_mm,'angle_tolerance_deg':10,'max_triangles':1000000},'mm')
        # One native STL session for all bodies: one 3MF of the whole part gives every mesh, the
        # system STL options are set once and restored, the selection is put aside and given back.
        progress('stl_batch',bodies=len(bodies))
        with automation._stl_export_scope(doc, settings, bodies=dict(zip(names,bodies)),
                                          facts={name:{'bbox':by_name[name]['bbox'],'volume':by_name[name].get('volume')}
                                                 for name in names if name in by_name}) as session:
            batch=getattr(session,'batch_report',None)
            cached=getattr(session,'cached',None)
            # The meshes of the 3MF of all bodies belong to the checked part: checked once here.
            # A body that SolidWorks writes in the loop is checked before its SaveAs; every file is
            # checked again before the manifest and the publish. (The check reads the source file
            # and the revision: 0.05-0.13 s per body, more than writing a mesh from the 3MF.)
            unchanged()
            # Name order, not feature-tree order: a rebuild may reorder bodies.
            for i,(name,body) in enumerate(sorted(zip(names,bodies),key=lambda item:item[0])):
                progress('body_stl',body=name,index=i,total=len(bodies))
                if cached is None or cached(name,settings) is None:
                    unchanged()
                leaf=leaves[name]
                relative=f'stl/{leaf}.stl';path=staging/relative
                export=automation._export_body_stl(doc,body,str(path),settings)
                progress('stl_validation',body=name,index=i,total=len(bodies))
                triangles=automation._load_stl_triangles(str(path),1000000)
                native_points=by_name[name].get('extreme_points_mm')
                mesh=inspect_mesh(triangles,by_name[name]['volume'],by_name[name]['bbox'],deviation_mm,native_points)
                sides=excused_extent(automation,body,mesh,triangles,by_name[name]['bbox'])
                if sides:
                    from ..extent_excuse import accept
                    warnings.append(accept(mesh,sides,name))
                cleanup = None
                attempts = [stl_attempt(settings, export, mesh)]
                if not mesh['passed']:
                    # Defects where tangent fillets meet often belong to one tessellation, and the native
                    # exporter can drop a face of a selected body: write the faces of the body, then finer
                    # and coarser chords, before refusing or cleaning up.
                    first_triangles, first_mesh = triangles, mesh
                    from .native_stl import retry_settings, same_attempt
                    for trial in retry_settings(settings, deviation_mm):
                        if any(same_attempt(trial, item) for item in attempts):
                            continue
                        progress('stl_retessellation', body=name, index=i, total=len(bodies))
                        try:
                            retry = automation._export_body_stl(doc, body, str(path), trial)
                            retried = automation._load_stl_triangles(str(path), 1000000)
                            checked = inspect_mesh(retried, by_name[name]['volume'], by_name[name]['bbox'],
                                                   deviation_mm, native_points)
                        except Exception as exc:
                            from .com_utils import is_rpc_disconnect
                            if is_rpc_disconnect(exc):
                                raise
                            attempts.append({**stl_attempt(trial, None, None), 'error': str(exc)[:200]})
                            # A failed retry is only a missed chance: the first tessellation stays the answer.
                            continue
                        attempts.append(stl_attempt(trial, retry, checked))
                        if checked['passed']:
                            triangles, mesh, export = retried, checked, retry
                            mesh['retessellated'] = {'deviation_mm': round(trial['deviation_mm'], 5),
                                                     'angle_tolerance_deg': trial['angle_tolerance_deg'],
                                                     **({'selection': trial['selection']}
                                                        if trial.get('selection') else {}),
                                                     'first_attempt': {k: first_mesh.get(k) for k in (
                                                         'boundary_edges', 'nonmanifold_edges', 'degenerate_triangles',
                                                         'duplicate_triangles', 'inconsistent_edges')}}
                            break
                    else:
                        # Keep the first tessellation for the diagnostics and the bounded cleanup.
                        write_binary_stl(path, first_triangles)
                        triangles, mesh = first_triangles, first_mesh
                if not mesh['passed']:
                    if mesh_cleanup == 'none':
                        failed_mesh(path, name, triangles, mesh, body=body)
                    raw_sha = file_hash(path)
                    try:
                        cleaned, cleanup = bounded_cleanup(triangles, by_name[name]['volume'], by_name[name]['bbox'], deviation_mm)
                    except Exception as exc:
                        failed_mesh(path, name, triangles, mesh, exc, body=body)
                    raw_relative = f'diagnostics/{leaf}_raw.stl'
                    raw_path = staging/raw_relative
                    raw_path.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(path, raw_path)
                    checked_file(raw_relative, 'raw_stl_diagnostic', mesh, name)
                    write_binary_stl(path, cleaned)
                    reread = automation._load_stl_triangles(str(path), 1000000)
                    verified = inspect_mesh(reread, by_name[name]['volume'], by_name[name]['bbox'], deviation_mm,
                                            native_points,
                                            allow_split_edges=bool(cleanup.get('split_nonmanifold_edges')))
                    if not verified['passed']:
                        failed_mesh(raw_path, name, triangles, mesh,
                                    ProgramError('MESH_CLEANUP_FAILED', 'Written STL failed read-back validation', inspection=verified),
                                    body=body)
                    cleanup.update(raw_sha256=raw_sha, output_sha256=file_hash(path), raw_artifact=raw_relative,
                                   raw_inspection=mesh)
                    mesh = {**verified, 'repair_performed':cleanup['repair_performed']}
                checked_file(relative,'stl',mesh,name)
                files[-1]['tessellation']=(export or {}).get('tessellation',{})
                # Every write of this body, the rejected ones included: the time STL took for it.
                files[-1]['stl_sec']=round(sum(item.get('sec') or 0. for item in attempts),3)
                if len(attempts)>1:
                    files[-1]['stl_attempts']=attempts
                if cleanup is not None:
                    files[-1]['cleanup'] = cleanup
        print_section = None
        if print_opts is not None:
            # R-03: print/stl/<body>.stl in print orientation and, with Bambu Studio installed, the project.
            from ..print_project import build_print
            progress('print_project')
            components_of = {name: item.get('bodies') or [] for name, item in
                             (((record or {}).get('native') or {}).get('components') or {}).items()}
            try:
                print_section = build_print(
                    staging, [{'name': name, 'stl': f'stl/{leaves[name]}.stl', 'colour': colours.get(name)}
                              for name in names], print_opts, ((record or {}).get('program') or {}).get('print'),
                    components_of, source.stem, lambda relative, kind, body: checked_file(relative, kind, None, body),
                    progress)
            except Exception as exc:
                # The print files never block the delivery itself.
                print_section = {'error': f'{type(exc).__name__}: {exc}'[:300]}
        unchanged();progress('manifest')
        manifest={'schema':DELIVERY_SCHEMA,'mcp_version':__version__,
            'source':{'path':str(source),'sha256':source_sha,'revision':revision,'configuration':state['configuration']},
            'unit':'mm','files':files,'native_inspection':facts,'stl_settings':settings,'mesh_cleanup':mesh_cleanup,
            **({'stl_batch':batch} if batch else {}),
            'acceptance':{'status':'EXPORT_VALIDATED','native_kernel':'PASS','mesh_structure':'PASS',
                'shape_likeness':'NOT_CHECKED','native_parameter_cycle':'NOT_CHECKED',
                'manufacturing_clearances':'NOT_CHECKED','wall_thickness':'NOT_CHECKED',
                'mesh_self_intersections':'NOT_CHECKED','unity_rig':'NOT_CHECKED',
                **({} if step else {'step':'NOT_REQUESTED'})},
            **({'warnings':warnings} if warnings else {}),
            'native_copy':'identical_saved_bytes',
            **({'print': print_section} if print_section is not None else {}),
            'commit_method':'replace_own_delivery_rename' if replacing else 'new_directory_rename'}
        (staging/'manifest.json').write_text(json.dumps(manifest,indent=2,ensure_ascii=False),encoding='utf-8')
        manifest_sha=file_hash(staging/'manifest.json')
        for item in files:
            if file_hash(staging/item['path'])!=item['sha256']:raise ProgramError('ARTIFACT_CHANGED','A staged file changed')
        unchanged();progress('atomic_publish')
        # Windows rename fails when the destination exists; it never replaces
        # an existing delivery directory. Staging is on the same volume.
        told=publish(staging,target,own_delivery if replacing else None);committed=True
        automation._runtime.increment('cad_result_files',len(files)+1)
        return {'status':'EXPORT_VALIDATED','directory':str(target),'manifest':str(target/'manifest.json'),
                'manifest_sha256':manifest_sha,'files':files,'acceptance':manifest['acceptance'],
                'stl_backend':settings.get('backend'),**({'stl_batch':batch} if batch else {}),
                'document_path':str(source),'revision':revision,'source_preserved':True,
                'replaced_previous_delivery':replacing,'timings_ms':timer.result(),
                **({'print': print_summary(print_section)} if print_section is not None else {}),
                **({'publish':told} if told else {}),**({'warnings':warnings} if warnings else {}),
                **({'preflight_cache':facts['delivery_check']} if facts.get('delivery_check') else {})}
    except ProgramError as exc:
        failure = exc
        exc.details.update(delivery_committed=committed, partial_files=[item['path'] for item in files],
                           staging_directory=str(staging), partial_delivery_published=committed,
                           timings_ms=timer.result(), runtime=automation._runtime.reader_snapshot())
        exc.details.setdefault('stage', stage)
        from .session_identity import solidworks_processes, process_private_bytes, OWN_PROCESS
        try:
            processes = solidworks_processes()
            exc.details['processes'] = {'mcp': {**OWN_PROCESS, 'private_bytes': process_private_bytes(OWN_PROCESS['pid'])},
                                       'solidworks': [{**p, 'private_bytes': process_private_bytes(p['pid'])} for p in processes]}
        except OSError as probe_error:
            exc.details['process_probe_error'] = str(probe_error)
        raise
    except Exception as exc:
        from .com_utils import is_rpc_disconnect
        failure = ProgramError('RPC_CONNECTION_LOST' if is_rpc_disconnect(exc) else 'EXPORT_FAILED', str(exc),
                               com_hresult=getattr(exc, 'hresult', None), stage=stage, delivery_committed=committed,
                               partial_files=[item['path'] for item in files], staging_directory=str(staging),
                               timings_ms=timer.result(), runtime=automation._runtime.reader_snapshot())
        raise failure from exc
    finally:
        if user_selection is not None:
            # Cleanup must not hide the outcome of the export (a lost RPC fails here too).
            try:
                with read_scope(automation):
                    user_selection.restore()
            except Exception as exc:
                logger.warning('The selection could not be restored after the export: %s', exc)
        # Only remove the unique directory allocated by this call.
        if not committed and staging.parent==target.parent:
            discard(staging,failure)
