"""The tool print_check: thin walls, narrow slots, rows of cut-outs and printability of a built part, a draft or a mesh
file, and the fine mesh of a built part."""

from __future__ import annotations

from pathlib import Path

import numpy as np

from ..shape_program import ProgramError

MODES = ('thickness', 'narrow_slots', 'row', 'printability')
CHORD_MM = .01


def fine_meshes(automation, doc, names=None, chord_mm=CHORD_MM):
    """({body: triangles in mm}, bodies read from the display mesh instead): the visible (or named) bodies of a built part
    with chords of chord_mm, as one 3MF of SolidWorks gives them."""
    from .com_utils import com_get
    from .native_mesh import body_triangles, visible
    from .native_stl import NativeStlSession
    bodies = {str(com_get(body, 'Name')): body for body in automation._get_solid_bodies(doc) or []}
    if names:
        unknown = sorted(set(names) - set(bodies))
        if unknown:
            raise ProgramError('UNKNOWN_BODY', 'No solid body named ' + ', '.join(unknown), bodies=unknown)
        bodies = {name: bodies[name] for name in names}
    else:
        bodies = {name: body for name, body in bodies.items() if visible(body)}
    if not bodies:
        raise ProgramError('MESH_EMPTY', 'The part has no visible solid body')
    settings = {'unit': 'mm', 'deviation_mm': chord_mm, 'angle_tolerance_deg': 10.}
    meshes, coarse = {}, []
    with NativeStlSession(automation, doc, settings, bodies=bodies) as session:
        for name in bodies:
            found = session.cached(name, settings)
            if found is not None:
                meshes[name] = np.asarray(found, float)
    for name, body in bodies.items():
        if name not in meshes:
            meshes[name] = body_triangles(body)
            coarse.append(name)
    return {name: meshes[name] for name in bodies}, coarse


def draft_program(service, document_path=None, code=None, code_path=None, parameters=None):
    """The compiled program of a call: its own code, or the one embedded in a saved part."""
    from .shape_service import edited_program, program_text, run_program
    code = program_text(code, code_path)
    if (code is None) == (document_path is None):
        raise ProgramError('INVALID_ARGUMENT', 'A draft takes code, code_path or document_path (the program of the saved part)')
    if code is not None:
        return run_program(code, parameters)
    record = service._sidecar_record(Path(document_path))
    current = {k: v['value'] for k, v in record['program']['parameters'].items()}
    return edited_program(record, None, None, parameters, lambda: current)[1]


def _draft_boxes(program):
    """{component: {'bbox'}} of everything a program drafts, the cutters too: they name the place of a thin wall."""
    from ..shape_draft import draft_components, item_bounds
    boxes = {}
    for name, item in draft_components(program).items():
        bounds = item_bounds(item)
        if bounds is not None and not item.get('helper'):
            boxes[name] = {'bbox': [list(map(float, side)) for side in bounds]}
    return boxes


def print_check(service, mode, document_path=None, source=None, code=None, code_path=None, parameters=None, mesh_path=None,
                units='mm', bodies=None, zone=None, min_mm=None, path=None, depth_mm=.2, printability=None,
                expected_revision=None):
    """(data, message) of the tool print_check."""
    from ..print_measures import MIN_SLOT_MM, MIN_WALL_MM, Rays, narrow_slots, row, thin_walls
    from ..reference_probe import _zone
    if mode not in MODES:
        raise ProgramError('INVALID_ARGUMENT', 'mode is one of ' + ', '.join(MODES), argument='mode')
    if mode == 'row' and path is None:
        raise ProgramError('INVALID_ARGUMENT', 'mode=row needs path: {from, to} on the surface, with mid for an arc',
                           argument='path')
    data, boxes = {'mode': mode}, {}
    if source not in (None, 'native', 'draft'):
        raise ProgramError('INVALID_ARGUMENT', "source is 'native' (the built part) or 'draft' (its program)", argument='source')
    if mesh_path is not None:
        from .mesh_import import load_triangles
        from .scene_meshes import file_of
        if document_path is not None or code is not None or code_path is not None:
            raise ProgramError('INVALID_ARGUMENT', 'give one of document_path, code, code_path and mesh_path')
        file = file_of(mesh_path, 'mesh_path')
        meshes = [(file.stem, load_triangles(file, units))]
        data.update(source='mesh', mesh_path=str(file))
    elif source == 'draft' or code is not None or code_path is not None:
        from .model_probe import draft_meshes
        program = draft_program(service, document_path, code, code_path, parameters)
        meshes, estimated, without = draft_meshes(program, bodies)
        boxes = _draft_boxes(program)
        data.update(source='draft', **({'document_path': document_path} if document_path else {}),
                    **({'estimated': estimated} if estimated else {}), **({'without_draft_solid': without} if without else {}))
    else:
        if document_path is None:
            raise ProgramError('INVALID_ARGUMENT', "give document_path (the built part, or its program with source='draft'), "
                               'code, code_path or mesh_path', argument='document_path')
        from .com_utils import read_scope
        from .mesh_reference import _target
        from .workshop import connected
        connected(service)
        doc, record, revision = _target(service, document_path, expected_revision)
        with read_scope(service):
            found, coarse = fine_meshes(service, doc, bodies)
        meshes = list(found.items())
        if record:
            boxes = _draft_boxes(record['program'])
        data.update(source='native', document_path=document_path, revision=revision, chord_mm=CHORD_MM,
                    **({'display_mesh': coarse} if coarse else {}))
    box = _zone(zone)
    if mode == 'row':
        rays = Rays(np.concatenate([np.asarray(triangles, float) for _, triangles in meshes]))
        data.update(row(rays, path, depth_mm))
        pieces = data['pieces']
        return data, (f"{len(pieces)} pieces" + (f", {data['length_mm'][0]:g} to {data['length_mm'][1]:g} mm long" if pieces else
                                                 f' deeper than {depth_mm:g} mm'))
    if mode == 'printability':
        from ..mesh_checks import printability as check
        from ..shape_responses import compact_printability
        from .model_inspection import model_print_options, printability_options, with_print_scale
        options = printability_options(printability or {})
        facts = check(dict(meshes), components=boxes, **model_print_options(options))
        data['printability'] = compact_printability(with_print_scale(facts, options.get('scale', 1.)))
        return data, 'Printability of ' + ('the draft' if data['source'] == 'draft' else 'the mesh')
    results, measured = [], thin_walls if mode == 'thickness' else narrow_slots
    limit = float(min_mm) if min_mm is not None else MIN_WALL_MM if mode == 'thickness' else MIN_SLOT_MM
    if not 0 < limit <= 50:
        raise ProgramError('INVALID_ARGUMENT', 'min_mm is above 0 and at most 50', argument='min_mm')
    for name, triangles in meshes:
        try:
            results.append(measured(Rays(triangles), limit, box, name, boxes))
        except ProgramError as exc:
            if exc.code != 'ZONE_EMPTY':
                raise
    if not results:
        raise ProgramError('ZONE_EMPTY', 'The zone holds no surface of these bodies', argument='zone')
    found = [item for item in results if item['spots']]
    data.update(min_mm=limit, bodies=found, bodies_without=[item['body'] for item in results if not item['spots']])
    if mode == 'thickness':
        known = [item for item in results if 'min_thickness_mm' in item]
        if known:
            thinnest = min(known, key=lambda item: item['min_thickness_mm'])
            data['thinnest'] = {key: thinnest[key] for key in ('body', 'min_thickness_mm', 'at_mm')}
    count = sum(len(item['spots']) for item in found)
    return data, f"{count} {'thin walls' if mode == 'thickness' else 'narrow slots'} under {limit:g} mm"
