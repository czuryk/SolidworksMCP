"""probe_model (S8): the native side and the modes. The built bodies are measured with native rays
(IModelDocExtension.RayIntersections through script_helpers.ray_cast, 1000 rays per call: exact on the B-rep) and
cut through their tessellation (sections); with source='draft' the drafted meshes of the program stand in for them
without SolidWorks. Frames, grids, summaries, images and files are pure (solidworks_mcp/model_probe.py)."""

from __future__ import annotations

import time
import uuid
from pathlib import Path

import numpy as np

from ..model_probe import (BASES, DEFAULT_TOLERANCE_MM, MODES, SOURCES, bodies_depths, diff_image, diff_summary,
                           frame_record, grid_record, grid_starts, height_image, height_summary, mesh_depths,
                           parse_frame, parse_grid, parse_plane, parse_rays, public, section_image, section_polylines,
                           target_directory, write_json, write_npz, _round)
from ..shape_program import ProgramError
from .com_utils import com_get, read_scope, typed

INLINE_RAYS = 100              # rays listed in the answer; all of them in the json file
FIRST_RAYS, RAYS_AT_ONCE = 500, 4000   # rays cast to see how long the rest will take, and between two reports
PRECISIONS = ('exact', 'tessellation')
INLINE_POLYLINES = 24          # section polylines with their points in the answer; all of them in the json file
ARGUMENTS = {'rays': {'rays', 'hits'},
             'height_map': {'frame', 'box', 'step_mm', 'points', 'threshold_mm', 'image', 'base', 'precision'},
             'sections': {'plane', 'image', 'box'},
             'diff_reference': {'frame', 'box', 'step_mm', 'reference_mesh', 'transform', 'tolerance_mm', 'image',
                                'precision'}}
SPECIFIC = set().union(*ARGUMENTS.values())
# The defaults the schema declares. A client may send them although the caller never chose them (the Claude desktop
# app bridge fills every declared default in), so a mode-specific argument at its default is not "given".
DEFAULTS = {'hits': 'first', 'image': True, 'tolerance_mm': DEFAULT_TOLERANCE_MM, 'base': 'plane',
            'precision': 'exact'}


def given_arguments(supplied):
    """The mode-specific arguments the caller chose: set, and not just the declared default."""
    return {key for key, value in supplied.items()
            if value is not None and not (key in DEFAULTS and type(value) is type(DEFAULTS[key])
                                          and value == DEFAULTS[key])}


def default_directory(document_path):
    if document_path is not None:
        return Path(document_path).parent / (Path(document_path).stem + '_views')
    from .runtime import default_state_dir
    return Path(default_state_dir()) / 'probe_model' / uuid.uuid4().hex[:10]


def draft_meshes(program, bodies=None):
    """[(body, triangles)] of the drafted bodies of a program and the ones only bounded (estimated)."""
    from ..shape_draft import draft_components, item_triangles
    drafted = draft_components(program)
    meshes, estimated, without = [], [], []
    for name, item in drafted.items():
        if item['consumed_by'] is not None or item.get('helper') or item.get('output') == 'sheet':
            continue
        if bodies and name not in bodies:
            continue
        triangles = item_triangles(item)
        if triangles is None:
            without.append(name)
            continue
        meshes.append((name, np.asarray(triangles, float)))
        if item.get('estimated'):
            estimated.append(name)
    if bodies:
        unknown = sorted(set(bodies) - {name for name, _ in meshes} - set(without))
        if unknown:
            raise ProgramError('UNKNOWN_BODY', 'No drafted body named ' + ', '.join(unknown), bodies=unknown)
    if not meshes:
        raise ProgramError('DRAFT_EMPTY', 'The draft has no solid body to probe' +
                           (f' (without a draft solid: {", ".join(without)})' if without else ''))
    return meshes, estimated, without


def native_meshes(automation, doc, revision, bodies=None):
    """[(body, triangles)] from the tessellation of the built bodies (as compare_mesh reads it)."""
    from .mesh_reference import capture
    model = capture(automation, doc, revision, bodies)
    return [(name, model['triangles'][model['body'] == index]) for index, name in enumerate(model['bodies'])]


def native_depths(automation, doc, frame, grid, bodies=None):
    """(depth, body index, normal, body names) of the first native hit along w from every grid node."""
    from .cancellation import check
    from .script_helpers import _resolve_bodies, ray_cast
    starts = grid_starts(frame, grid)
    # 30 369 rays took 219 s without a word. The first few tell how long all will take.
    record = getattr(getattr(automation, '_runtime', None), 'record_progress', None) or (lambda *_, **__: None)
    found, started = [], time.perf_counter()
    with read_scope(automation):
        items, names = _resolve_bodies(bodies, doc)
        while len(found) < len(starts):
            if found:
                spent = time.perf_counter() - started
                left = spent / len(found) * (len(starts) - len(found))
                record('rays', completed=len(found), total=len(starts), unit='rays', seconds_left=round(left, 1),
                       **({'hint': "precision='tessellation' answers in seconds"} if spent + left > 30. else {}))
                check('rays')
            part = starts[len(found):len(found) + (FIRST_RAYS if not found else RAYS_AT_ONCE)]
            found += ray_cast(part.tolist(), frame['w'].tolist(), bodies=items, mode='first', doc=doc)
    shape = (len(grid['b']), len(grid['a']))
    depth = np.full(len(found), np.nan)
    body = np.full(len(found), -1, dtype=np.int16)
    normal = np.full((len(found), 3), np.nan)
    index = {name: i for i, name in enumerate(names)}
    for i, hit in enumerate(found):
        if hit is not None:
            depth[i] = hit['distance']
            body[i] = index.get(hit['body'], -1)
            normal[i] = hit['normal']
    return depth.reshape(shape), body.reshape(shape), normal.reshape(shape + (3,)), names


def native_rays(automation, doc, record, origins, directions, hits, bodies=None):
    """Hits of every ray with the component whose feature made the face."""
    from .script_helpers import ray_cast
    from .shape_parametric import feature_owners
    owners = feature_owners(((record or {}).get('native') or {}).get('ownership'))
    with read_scope(automation):
        found = ray_cast(origins, directions, bodies=bodies, mode=hits, faces=True, doc=doc)
        answers = []
        for origin, direction, result in zip(origins, directions, found):
            records = []
            for hit in ([result] if hits == 'first' else result):
                if hit is None:
                    continue
                face = hit.pop('face', None)
                hit.pop('face_id', None)
                feature = None
                if face is not None:
                    try:
                        owner = com_get(typed(face, 'IFace2'), 'GetFeature')
                        feature = str(com_get(owner, 'Name')) if owner is not None else None
                    except Exception:
                        feature = None
                records.append({**hit, 'feature': feature, 'component': owners.get(feature, feature)})
            answers.append({'origin': _round(origin, 6), 'direction': _round(direction, 6),
                            **({'hit': records[0] if records else None} if hits == 'first' else {'hits': records})})
    return answers


def probe_model(automation, mode, document_path=None, expected_revision=None, source='native', program=None,
                rays=None, hits='first', frame=None, box=None, step_mm=None, points=None, threshold_mm=None,
                plane=None, reference_mesh=None, transform=None, tolerance_mm=None, bodies=None, image=True,
                directory=None, base='plane', precision='exact'):
    """One probe of the built part (source='native') or of the drafted program (source='draft', program given)."""
    started = time.perf_counter()
    if mode not in MODES:
        raise ProgramError('INVALID_ARGUMENT', 'mode is one of ' + ', '.join(MODES))
    if source not in SOURCES:
        raise ProgramError('INVALID_ARGUMENT', "source is 'native' or 'draft'")
    given = given_arguments({'rays': rays, 'hits': hits, 'frame': frame, 'box': box, 'step_mm': step_mm,
                             'points': points, 'threshold_mm': threshold_mm, 'plane': plane,
                             'reference_mesh': reference_mesh, 'transform': transform, 'tolerance_mm': tolerance_mm,
                             'image': image, 'base': base, 'precision': precision})
    stray = sorted((given & SPECIFIC) - ARGUMENTS[mode])
    if stray:
        raise ProgramError('INVALID_ARGUMENT', f'{", ".join(stray)} do not apply to mode={mode} (it takes '
                                               f'{", ".join(sorted(ARGUMENTS[mode]))})', unknown=stray)
    if base not in BASES:
        raise ProgramError('INVALID_ARGUMENT', 'base is plane (the default) or quadratic (a face curved within the box)')
    if precision not in PRECISIONS:
        raise ProgramError('INVALID_ARGUMENT', "precision is exact (native rays, the default) or tessellation (a mesh with "
                                               'chords of 0.01 mm)')
    if bodies is not None and (not isinstance(bodies, list) or not all(isinstance(b, str) for b in bodies)):
        raise ProgramError('INVALID_ARGUMENT', 'bodies is a list of body names')
    data = {'mode': mode, 'source': source}
    doc = record = revision = None
    meshes = None
    if source == 'draft':
        if mode == 'rays':
            raise ProgramError('INVALID_ARGUMENT', "mode=rays casts native rays: it needs the built part "
                                                   "(source='native')")
        meshes, estimated, without = draft_meshes(program, bodies)
        data['method'] = 'drafted meshes of the program (64 segments per circle), no SolidWorks'
        if estimated:
            data['estimated'] = estimated
        if without:
            data['without_draft_solid'] = without
    else:
        if document_path is None:
            raise ProgramError('INVALID_ARGUMENT', "document_path is required with source='native'")
        from .mesh_reference import _target
        from .native_mesh import hidden_solid_names
        doc, record, revision = _target(automation, document_path, expected_revision)
        data.update(document_path=document_path, revision=revision)
        if not bodies:
            # Rays and the tessellation both take the visible bodies unless bodies names others.
            with read_scope(automation):
                hidden = hidden_solid_names(automation, doc)
            if hidden:
                data['hidden_bodies_left_out'] = hidden
    if document_path is not None:
        data.setdefault('document_path', document_path)

    def target():
        return target_directory(directory, default_directory(document_path))

    if mode == 'rays':
        if rays is None:
            raise ProgramError('INVALID_ARGUMENT', 'mode=rays needs rays: [{"origin": [x,y,z], "direction": [x,y,z]}]')
        if hits not in ('first', 'all'):
            raise ProgramError('INVALID_ARGUMENT', "hits is 'first' or 'all'")
        origins, directions = parse_rays(rays)
        answers = native_rays(automation, doc, record, origins, directions, hits, bodies)
        listed = answers[:INLINE_RAYS]
        data.update(hits_mode=hits, rays_cast=len(answers),
                    rays_hit=sum(1 for item in answers if item.get('hit') or item.get('hits')), rays=listed)
        if len(answers) > len(listed):
            data['details_path'] = write_json(target(), 'rays', {'rays': answers})
            data['listed'] = len(listed)
    elif mode in ('height_map', 'diff_reference'):
        if frame is None or box is None:
            raise ProgramError('INVALID_ARGUMENT', f'mode={mode} needs frame {{origin, u, v, w}} and box '
                                                   '[a0, a1, b0, b1]')
        parsed = parse_frame(frame)
        grid = parse_grid(box, step_mm)
        if source == 'native' and precision == 'tessellation':
            from .print_tools import CHORD_MM, fine_meshes
            with read_scope(automation):
                fine, coarse = fine_meshes(automation, doc, bodies)
            depth, body, normal = bodies_depths(list(fine.items()), parsed, grid)
            names = list(fine)
            data['method'] = f'the mesh of the built bodies with chords of {CHORD_MM:g} mm'
            if coarse:
                data['display_mesh'] = coarse
        elif source == 'native':
            depth, body, normal, names = native_depths(automation, doc, parsed, grid, bodies)
            data['rays_cast'] = int(depth.size)
            data['method'] = 'native rays from every grid node (exact on the B-rep)'
        else:
            depth, body, normal = bodies_depths(meshes, parsed, grid)
            names = [name for name, _ in meshes]
        data.update(frame=frame_record(parsed), grid=grid_record(grid), bodies=names)
        folder = target()
        if mode == 'height_map':
            summary = height_summary(depth, grid, parsed, threshold_mm, points, names, body, base)
            arrays = {'depth': depth, 'body': body, 'bodies': np.array(names), 'normal': normal}
            data.update(public(summary), npz_path=write_npz(folder, 'height_map', parsed, grid, **arrays))
            if image and summary['nodes_hit']:
                data['images'] = [height_image(depth, summary['_residual'], summary['_threshold'], folder,
                                               'height_map')]
        else:
            if reference_mesh is None:
                raise ProgramError('INVALID_ARGUMENT', 'mode=diff_reference needs reference_mesh')
            from ..mesh_compare import load_reference
            reference, info = load_reference(reference_mesh, transform)
            reference_depth, _ = mesh_depths(reference, parsed, grid)
            # The model face decides how steep the difference is seen: native normals, facets of the draft.
            summary = diff_summary(depth, reference_depth, grid, parsed, tolerance_mm, normal)
            data.update(reference={key: info[key] for key in ('path', 'triangles', 'watertight')}, **public(summary))
            data['npz_path'] = write_npz(folder, 'difference', parsed, grid, model_depth=depth,
                                         reference_depth=reference_depth, difference=summary['_difference'],
                                         normal_difference=summary['_normal_difference'], model_normal=normal,
                                         body=body, bodies=np.array(names))
            if image:
                data['images'] = [diff_image(summary['_normal_difference'], np.isfinite(depth),
                                             np.isfinite(reference_depth), summary['tolerance_mm'], folder,
                                             'difference')]
    else:
        if plane is None:
            raise ProgramError('INVALID_ARGUMENT', 'mode=sections needs plane {axis, offset_mm} or {origin, normal}')
        origin, normal, u, v = parse_plane(plane)
        window = None
        if box is not None:
            # E5: a window [u0, u1, v0, v1] mm in the plane (a section of one detail of a large body).
            try:
                window = tuple(float(x) for x in box)
            except (TypeError, ValueError):
                window = ()
            if len(window) != 4 or not window[1] > window[0] or not window[3] > window[2]:
                raise ProgramError('INVALID_ARGUMENT', 'box of mode=sections is the window [u0, u1, v0, v1] mm along '
                                                       'the plane u and v, with u1 > u0 and v1 > v0')
        if source == 'native':
            meshes = native_meshes(automation, doc, revision, bodies)
            data['method'] = 'the tessellation of the built bodies (as compare_mesh reads it)'
        found, full = section_polylines(meshes, origin, normal, u, v, window=window)
        if not found:
            raise ProgramError('SECTION_EMPTY', 'The plane cuts none of the bodies' + (' inside the window' if window
                                                                                       else ''),
                               bodies=[name for name, _ in meshes])
        if window is not None:
            data['window_uv'] = list(window)
        shown = 0
        for body in found:
            for line in body['polylines']:
                if shown >= INLINE_POLYLINES:
                    line.pop('uv', None)
                shown += 1
        folder = target()
        data.update(plane={'origin_mm': _round(origin), 'normal': _round(normal, 6), 'u': _round(u, 6),
                           'v': _round(v, 6)},
                    bodies=found, details_path=write_json(folder, 'section', {'bodies': full}))
        if image:
            picture = section_image(full, folder, 'section')
            if picture is not None:
                data['images'] = [picture]
    data['elapsed_ms'] = round((time.perf_counter() - started) * 1000)
    data['cad_entities_created'] = 0
    return data
